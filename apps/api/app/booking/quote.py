"""
A price check, any time in the call, without booking: "How much from Heathrow to London University, one way or
return?" The places are resolved (and kept in the booking, so "go on then, book it" carries straight on), the road
miles worked out (depot -> pickup, the ride, drop-off -> depot), and the pricing service asked for both the one-way
and the return fare. With no time given, it's priced for a daytime pickup and says night pickups cost a bit more.
"""

import asyncio
import hashlib
import json
from datetime import timedelta

from . import geo, parse, pricing, session

FIELDS = ("pickup", "dropoff", "pickup_choice", "dropoff_choice", "date", "time", "passengers", "is_7_seater",
          "wait_time_mins")


def _when(slots: dict) -> tuple[str, str, bool]:
    """(date, time, assumed): the booking's time if known, else a daytime pickup soon."""
    if slots.get("date") and slots.get("time"):
        return slots["date"], slots["time"], False
    now = parse.now()
    at = (now + timedelta(minutes=45)).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    if slots.get("date"):
        return slots["date"], "12:00", True
    if not 7 <= at.hour <= 21:   # outside the day: price tomorrow mid-morning rather than at night rates
        at = (now + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    return at.date().isoformat(), at.strftime("%H:%M"), True


def key(pickup: dict, dropoff: dict) -> str:
    return hashlib.sha1(json.dumps([pickup.get("label"), dropoff.get("label")]).encode()).hexdigest()[:12]


async def quote(s: dict, args: dict) -> dict:
    """The answer, with the booking's state and what's known, so the screen and the model see the whole picture."""
    out = await _quote(s, args)
    return {"state": s["state"], "known": session.known(s),
            "missing": session.missing(s) if s["state"] == "collecting" else []} | out


async def _quote(s: dict, args: dict) -> dict:
    fields = {k: args[k] for k in FIELDS if args.get(k) not in (None, "")}
    if fields:
        await session.update(s, fields)
    slots = s["slots"]
    places = {}
    for w in ("pickup", "dropoff"):
        # a street or area without the house number is close enough for a price
        p = slots.get(w) or (s["pending"].get(w) or {}).get("partial")
        if p:
            places[w] = p
    if len(places) < 2:
        step = session.next_step(s, {})
        if step.get("slot") not in ("pickup", "dropoff"):
            gap = "where they're coming from" if "pickup" not in places else "where they're going"
            step = {"action": "ask", "slot": "pickup" if "pickup" not in places else "dropoff",
                    "say": f"To give a price, ask {gap}."}
        step["say"] += " Then call booking_quote again."
        return {"quote": None, "next": step, "screen": session.screen(s)}

    date, time, assumed = _when(slots)
    at = parse.when(date, time)
    depot = await session._depot()
    a, b = places["pickup"], places["dropoff"]
    if depot:
        ride, to_pickup, to_depot = await asyncio.gather(
            geo.drive(a, b, at), geo.drive(depot, a, at - timedelta(minutes=30)), geo.drive(b, depot, at))
    else:
        ride = await geo.drive(a, b, at)
        to_pickup = to_depot = {"miles": 0, "minutes": 0}
    leg = {"pickup": a, "dropoff": b, "date": date, "time": time, "ride": ride, "to_pickup": to_pickup, "to_depot": to_depot}
    seven = bool(args.get("is_7_seater")) or session._seven(slots)
    common = {"outbound": leg, "wait_time_mins": slots.get("wait_time_mins") or 0, "is_7_seater": seven}
    one, ret = await asyncio.gather(pricing.price(common | {"journey_type": "One Way"}),
                                    pricing.price(common | {"journey_type": "Return"}))
    session.event(s, "quote", miles=ride["miles"], one_way=one.get("total"), ret=ret.get("total"), assumed_time=assumed)
    if one["status"] != "ok":
        return {"quote": None, "next": {"action": "explain", "say": (
            "The price can't be worked out right now. Say so kindly, give the distance (about "
            f"{ride['miles']:g} miles, {ride['minutes']} minutes) and offer to take the booking; the office confirms the fare.")},
                "screen": session.screen(s)}

    money = session._money
    q = {"from": session._spoken_place(a), "to": session._spoken_place(b),
         "distance": f"about {ride['miles']:g} miles, {ride['minutes']} minutes' drive",
         "one_way": money(one["total"]),
         "return": money(ret["total"]) + " for the return trip" if ret["status"] == "ok" else None,
         "priced_for": parse.spoken_when(date, time) + (" (no time given yet)" if assumed else ""),
         "vehicle": "7-seater" if seven else "standard car, up to 4 passengers"}
    if one.get("fixed"):
        q["fixed_fare"] = f"our fixed {one['fixed']} fare"
    if one.get("extras"):
        q["includes"] = ", ".join(f"{money(v)} {k}" for k, v in one["extras"].items())
    s["quote"] = {"key": key(a, b), "one_way": one["total"], "return": ret.get("total"), "ride": ride,
                  "priced_for": parse.spoken_when(date, time) + (" (daytime, no time given)" if assumed else ""),
                  "includes": q.get("includes"), "vehicle": "7-seater" if seven else None}
    say = ("Give them the price they asked about, naturally (if they asked about both, or didn't say, give one way and "
           "return). Mention the distance only if it helps. ")
    if assumed:
        say += "It's priced for a daytime pickup: say night pickups (midnight to 6am) cost a little more. "
    say += ("Then ask, lightly, if they'd like to book it. If yes, carry on the booking with booking_update: the places "
            "are already saved, so don't ask for them again.")
    return {"quote": q, "next": {"action": "answer", "say": say}, "screen": session.screen(s)}

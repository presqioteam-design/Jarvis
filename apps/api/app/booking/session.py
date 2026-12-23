"""
The booking, held by the backend from the first word of the call to the last.

The LLM talks; this module remembers, checks and decides. Every tool call merges what was just said
into the session and returns the whole picture: what is known, what is missing, and the single next
step. So nothing said earlier is lost (it's here, not in the model's memory), any detail can come in
any order or be corrected, and the model never has to work out where the booking is.

  collecting  ->  confirming  ->  booking  ->  booked  ->  closed
       ^              |              |
       +-- a change --+              +-> uncertain (Orion failed mid-booking: never resent)
                                     +-> collecting (Orion rejected a detail: fix it, ask again)

Rules the code enforces, whatever the model does:
  * a booking is only sent from "confirming", after the read-back of exactly these details was heard
  * one session books at most once; the same trip for the same phone within a day needs an explicit "book again"
  * a booking whose outcome is unknown (5xx, timeout) is never sent again automatically
  * a correction changes only that detail; what depends on it (route, fare, read-back) is redone
  * asking the same thing again and again, or reading back without an answer, changes the approach
Every step is logged in booking_sessions/{id}.events.
"""

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import timedelta

from ..config import get_settings
from ..firebase import col
from ..services import telegram
from ..timeutil import now_utc
from . import address, client, geo, parse, pricing

log = logging.getLogger(__name__)

MAX_PASSENGERS, SALOON_SEATS, MAX_CASES = 7, 4, 10
SESSION_HOURS = 6
DUPLICATE_HOURS = 24
# the journey type comes straight after who they are: it shapes the rest (a return needs the way-back time)
ORDER = ["phone", "name", "journey_type", "pickup", "dropoff", "date", "time", "return_time", "passengers", "cases",
         "flight_number", "extras"]
QUESTIONS = {
    "phone": "What's the customer's phone number?",
    "name": "And their first name and surname?",
    "pickup": "Where should the driver pick them up?",
    "dropoff": "And where are they going?",
    "date": "Which day is the ride?",
    "time": "What time should the pickup be?",
    "journey_type": "What kind of trip is it: one way, or a return?",
    "return_time": "What time should the driver collect them for the way back?",
    "passengers": "How many passengers?",
    "cases": "Any luggage? How many cases?",
    "flight_number": "What's the flight number, so the driver can track it?",
    "extras": "Anything the driver should know, like a child seat or a wheelchair?",
}
# when the same question keeps coming back: a different way to get the answer
SECOND_TRY = {
    "phone": "Ask them to say the number slowly, in small groups of digits.",
    "name": "Ask them to spell the surname.",
    "pickup": "Ask for just the postcode, or a well-known place nearby.",
    "dropoff": "Ask for just the postcode, or the name of the place (a station, hospital, shop).",
    "date": "Offer a choice: 'today, tomorrow, or another day?'",
    "time": "Offer an example: 'something like 9:30 in the morning?'",
    "passengers": "Ask 'just one person, or more?'",
    "cases": "Ask 'no bags, or some cases?' and take 'none' as zero.",
    "flight_number": "Say it's optional and move on if they don't have it (call booking_update with flight_number 'none').",
    "extras": "Take silence or 'no' as nothing extra (call booking_update with extras 'none').",
}

_cache: dict[str, dict] = {}
_locks: dict[str, asyncio.Lock] = {}


# ── storage and the log ─────────────────────────────────────────────────────

def _new(sid: str, channel: str) -> dict:
    return {"id": sid, "channel": channel, "createdAt": now_utc().isoformat(), "state": "collecting",
            "slots": {}, "pending": {}, "trip": None, "tripKey": None, "price": None, "priceKey": None,
            "readback": None, "booking": None, "preview": None, "asked": {}, "lastNext": None, "stale": 0, "failures": {},
            "customerMemory": None, "events": []}


def load(sid: str, channel: str = "voice") -> dict:
    if sid in _cache:
        return _cache[sid]
    snap = col("booking_sessions").document(sid).get()
    s = snap.to_dict() if snap.exists else _new(sid, channel)
    _cache[sid] = s
    return s


def save(s: dict) -> None:
    s["updatedAt"] = now_utc().isoformat()
    s["events"] = s["events"][-400:]
    col("booking_sessions").document(s["id"]).set(s)


def event(s: dict, kind: str, **detail) -> None:
    s["events"].append({"t": now_utc().isoformat(), "type": kind, **detail})
    log.info("booking %s %s %s", s["id"], kind, json.dumps(detail, default=str)[:300])


def _transition(s: dict, state: str, why: str) -> None:
    if s["state"] != state:
        event(s, "state", frm=s["state"], to=state, why=why)
        s["state"] = state


def lock(sid: str) -> asyncio.Lock:
    return _locks.setdefault(sid, asyncio.Lock())


def new_id() -> str:
    return uuid.uuid4().hex[:12]


# ── the customer ────────────────────────────────────────────────────────────

def _memory_ref(phone: str):
    return col("booking_customers").document(re.sub(r"\D", "", phone) or "unknown")


async def _recognise(s: dict, phone: str) -> None:
    """Orion's lookup by phone, and what Jarvis remembers from this customer's earlier bookings.
    On the public booking page only if PUBLIC_BOOKING_RECOGNISE is on (testing): a caller there could say
    anyone's number and hear their name and home address."""
    slots = s["slots"]
    if s.get("channel") == "public" and not get_settings().public_booking_recognise:
        event(s, "lookup_skipped", why="public page")
        return
    try:
        found = await client.lookup_phone(phone)
        event(s, "api", call="customers/lookup", found=found.get("found"))
    except client.OrionError as e:
        event(s, "api_error", call="customers/lookup", error=str(e))
        _fail(s, "lookup")
        found = {"found": False}
    if found.get("found") and found.get("first_name"):
        slots["customer"] = {"found": True, "title": found.get("title"), "first_name": found["first_name"],
                             "last_name": found.get("last_name") or "", "category": found.get("customer_category") or "Private"}
    else:
        slots.pop("customer", None) if (slots.get("customer") or {}).get("found") else None
    snap = _memory_ref(phone).get()
    s["customerMemory"] = snap.to_dict() if snap.exists else None


def _remember(s: dict) -> None:
    """After a booking: the addresses used and the usual party size, for next time."""
    slots = s["slots"]
    ref = _memory_ref(slots["phone"])
    mem = s.get("customerMemory") or {"addresses": []}
    addrs = mem.get("addresses", [])
    for which in ("pickup", "dropoff"):
        p = {k: slots[which][k] for k in ("label", "lat", "lng", "precision", "said", "postcode", "airport") if k in slots[which]}
        same = next((a for a in addrs if address._km(a, p) < 0.1), None)
        if same:
            same["uses"] = same.get("uses", 1) + 1
            same["said"] = p.get("said") or same.get("said")
        else:
            addrs.append(p | {"uses": 1})
    if (slots["pickup"].get("said") or "").lower() in address.SAVED_WORDS or len(addrs) == 2:
        for a in addrs:
            a.pop("kind", None)
        first = next(a for a in addrs if address._km(a, slots["pickup"]) < 0.1)
        first["kind"] = "home"
    mem.update(addresses=sorted(addrs, key=lambda a: -a.get("uses", 1))[:10],
               usual={"passengers": slots.get("passengers"), "cases": slots.get("cases")},
               name=_name(slots), lastBookingAt=now_utc().isoformat())
    ref.set(mem)


def _name(slots: dict) -> str:
    c = slots.get("customer") or {}
    return " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x).strip()


# ── merging what was said ───────────────────────────────────────────────────

def _fail(s: dict, kind: str) -> int:
    s["failures"][kind] = s["failures"].get(kind, 0) + 1
    return s["failures"][kind]


async def _depot() -> dict | None:
    try:
        op = await client.operational()
        if op.get("depot_lat") is not None:
            return {"lat": op["depot_lat"], "lng": op["depot_lng"], "label": op.get("depot_address", "the depot"),
                    "company": op.get("company_name")}
    except client.OrionError as e:
        log.warning("No depot from Orion: %s", e)
    return None


async def _set_place(s: dict, which: str, said: str, problems: dict) -> bool:
    slots, depot = s["slots"], await _depot()
    saved = (s.get("customerMemory") or {}).get("addresses", [])
    partial = (s["pending"].get(which) or {}).get("partial")
    # "number 12" after "which number on High Street?": complete the street, don't start again
    text = said
    if partial and re.fullmatch(r"(?:number\s*)?\d+[a-z]?|[\w' ]{2,40}(?:cottage|house|farm|barn|lodge|cottages)",
                                said.strip(), re.I):
        num = re.sub(r"^number\s*", "", said.strip(), flags=re.I)
        text = f"{num}, {partial['postcode']}" if partial.get("precision") == "postcode" and partial.get("postcode") \
            else f"{num} {partial['label']}"
    res = await address.resolve(text, depot, saved)
    if partial and text != said and res["status"] != "ok":
        # the map doesn't know that house: the street is right, the driver gets the number from the address
        res = {"status": "ok", "place": partial | {"label": text if partial.get("precision") == "postcode" else f"{num} {partial['label']}",
                                                   "precision": "address", "said": text}}
    event(s, "address", which=which, said=said, status=res["status"],
          label=(res.get("place") or res.get("partial") or {}).get("label"))
    if res["status"] == "ok":
        slots[which] = res["place"]
        s["pending"].pop(which, None)
        return True
    s["pending"][which] = res | {"said": said}
    slots.pop(which, None)
    if res["status"] == "not_found" and _fail(s, f"address_{which}") >= 2:
        problems[which] = "I still can't find it. Ask for the postcode, or the nearest well-known place, and say the driver will get the exact spot from the note."
    return False


def _phone_piece(s: dict, said: str) -> str:
    """The phone number, even when it arrives in pieces: callers pause between groups of digits and each pause
    can end their turn. Pieces are joined until the number is long enough; Sophie then asks only for the rest."""
    piece = parse.digits(said)
    if not piece.strip("+"):
        raise parse.ParseError("What's the phone number?")
    sofar = s["pending"].get("phone_digits", "")
    joined = parse.join_digits(sofar, piece)
    # joined-up pieces make an ordinary-length number (10 or 11 digits, or + and a country code); anything longer
    # means a piece was misheard or they started again, so start again from this piece rather than glue on
    if len(joined) > 11 and not joined.startswith("+"):
        joined = piece
    for attempt in (piece, joined):
        try:
            p = parse.phone(attempt)
            s["pending"].pop("phone_digits", None)
            return p
        except parse.ParseError:
            continue
    s["pending"]["phone_digits"] = joined
    event(s, "phone_partial", heard=piece, sofar=joined)
    raise parse.ParseError(
        f"So far the number is {' '.join(joined[i:i + 3] for i in range(0, len(joined), 3))} ({len(joined.strip('+'))} digits). "
        "Say those back briefly and ask just for the rest, e.g. 'I've got 630 938 732, and the rest?'. "
        "Don't ask them to repeat the whole number.")


async def update(s: dict, fields: dict) -> dict:
    """Merge any details, in any order. Returns the view (see view())."""
    slots, problems, changed = s["slots"], {}, []
    if s["state"] in ("booked", "closed") and any(k in fields for k in ("pickup", "dropoff", "date", "time", "passengers")):
        problems["booked"] = (f"This ride is already booked (number {s['booking']['bookingId']}). Changing a booked ride "
                              "isn't something Jarvis can do yet: do it in Orion, or start a new booking with booking_new.")
        return view(s, problems=problems)
    if s["state"] == "uncertain":
        return view(s)

    def put(key: str, value) -> None:
        if slots.get(key) != value:
            changed.append(key)
            slots[key] = value

    for key, raw in fields.items():
        if raw is None or raw == "":
            continue
        try:
            if key == "phone":
                p = _phone_piece(s, str(raw))
                if p != slots.get("phone"):
                    put("phone", p)
                    await _recognise(s, p)
            elif key == "customer_name":
                words = [w for w in str(raw).replace(".", "").split() if w]
                title = words.pop(0).title() if words and words[0].lower() in {"mr", "mrs", "ms", "miss", "dr", "mx"} else None
                c = slots.get("customer") or {"found": False, "category": "Private"}
                if not words:
                    raise parse.ParseError("What's their first name and surname?")
                if c.get("found"):
                    continue   # Orion knows them: keep Orion's spelling
                put("customer", c | {"title": title or c.get("title"), "first_name": words[0].title(),
                                     "last_name": " ".join(w.title() for w in words[1:]) or c.get("last_name", "")})
            elif key in ("pickup", "dropoff"):
                before = (slots.get(key) or {}).get("label")
                if await _set_place(s, key, str(raw), problems) and slots[key]["label"] != before:
                    changed.append(key)
            elif key in ("pickup_choice", "dropoff_choice"):
                which = key.split("_")[0]
                options = (s["pending"].get(which) or {}).get("options") or []
                i = int(raw) - 1
                if not 0 <= i < len(options):
                    raise parse.ParseError(f"Which of the {len(options)} places did they mean?")
                slots[which] = options[i]
                s["pending"].pop(which, None)
                changed.append(which)
            elif key == "date":
                put("date", parse.day(str(raw)))
            elif key == "time":
                put("time", parse.clock(str(raw)))
            elif key == "journey_type":
                put("journey_type", parse.journey(str(raw)))
            elif key == "return_date":
                put("return_date", parse.day(str(raw)))
            elif key == "return_time":
                put("return_time", parse.clock(str(raw)))
                slots.setdefault("journey_type", "Return")
            elif key == "passengers":
                put("passengers", parse.count(raw, "passengers", 1, MAX_PASSENGERS))
            elif key == "cases":
                put("cases", parse.count(raw, "cases", 0, MAX_CASES))
            elif key == "flight_number":
                v = str(raw).strip().upper().replace(" ", "")
                put("flight_number", "" if v in ("NONE", "NO", "N/A", "UNKNOWN", "NOFLIGHT", "NOTHING") else v)
            elif key == "wait_time_mins":
                put("wait_time_mins", parse.count(raw, "minutes of waiting", 0, 240))
            elif key == "is_7_seater":
                put("is_7_seater", bool(raw) if isinstance(raw, bool) else str(raw).lower() in ("true", "yes", "1"))
            elif key == "notes":
                v = str(raw).strip()
                put("notes", "" if v.lower() in ("none", "no", "nothing") else v)
                slots["extras_done"] = True
            elif key == "extras":
                v = str(raw).strip()
                if v.lower() not in ("none", "no", "nothing", "no thanks"):
                    put("notes", (slots.get("notes", "") + "; " + v).strip("; "))
                slots["extras_done"] = True
        except (parse.ParseError, ValueError) as e:
            problems[key] = str(e)

    if changed:
        event(s, "changed", fields=changed, values={k: _short(slots.get(k)) for k in changed})
        s["stale"] = 0
    else:
        s["stale"] = s.get("stale", 0) + 1
    await _advance(s, problems)
    return view(s, problems=problems, changed=changed)


def _short(v):
    return v.get("label") if isinstance(v, dict) and "label" in v else v


# ── checking and moving forward ─────────────────────────────────────────────

def missing(s: dict) -> list[str]:
    slots, out = s["slots"], []
    c = slots.get("customer") or {}
    if not slots.get("phone"):
        out.append("phone")
    if not (c.get("first_name") and c.get("last_name")):
        out.append("name")
    if not slots.get("journey_type"):
        out.append("journey_type")
    for k in ("pickup", "dropoff", "date", "time"):
        if not slots.get(k):
            out.append(k)
    if slots.get("journey_type") == "Return" and not slots.get("return_time"):
        out.append("return_time")
    for k in ("passengers", "cases"):
        if slots.get(k) is None:
            out.append(k)
    airport = any((slots.get(w) or {}).get("airport") for w in ("pickup",))
    if airport and "flight_number" not in slots:
        out.append("flight_number")
    if not slots.get("extras_done"):
        out.append("extras")
    return out


def _trip_key(slots: dict) -> str:
    keys = ("pickup", "dropoff", "date", "time", "journey_type", "return_date", "return_time", "wait_time_mins")
    return hashlib.sha1(json.dumps({k: _short(slots.get(k)) for k in keys}, sort_keys=True).encode()).hexdigest()[:12]


def _price_key(slots: dict, trip_key: str) -> str:
    return hashlib.sha1(f"{trip_key}:{_seven(slots)}:{slots.get('wait_time_mins') or 0}".encode()).hexdigest()[:12]


def _booking_key(slots: dict) -> str:
    """What makes two bookings the same: who, where, when."""
    keys = ("phone", "date", "time", "return_date", "return_time", "journey_type", "passengers", "cases",
            "flight_number", "notes")
    body = {k: slots.get(k) for k in keys} | {w: (slots.get(w) or {}).get("label") for w in ("pickup", "dropoff")}
    return hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def _seven(slots: dict) -> bool:
    if slots.get("is_7_seater") is not None:
        return bool(slots["is_7_seater"])
    return (slots.get("passengers") or 0) > SALOON_SEATS


async def _advance(s: dict, problems: dict) -> None:
    """Re-check everything that depends on what changed, and move the state."""
    slots = s["slots"]
    if s["state"] in ("booking", "booked", "closed", "uncertain"):
        return
    # checks across details, as soon as the details they need are there
    if slots.get("date") and slots.get("time") and parse.when(slots["date"], slots["time"]) < parse.now() - timedelta(minutes=2):
        problems["time"] = f"{parse.spoken_when(slots['date'], slots['time'])} has already passed. When should it be?"
        slots.pop("time")
    if slots.get("pickup") and slots.get("dropoff") and address._km(slots["pickup"], slots["dropoff"]) < 0.15:
        problems["dropoff"] = "The pickup and drop-off are the same place. Where are they going?"
        slots.pop("dropoff")

    await _preview(s)
    if missing(s) or problems:
        _transition(s, "collecting", "details missing" if missing(s) else "a detail needs fixing")
        return

    # route: only when where or when changed
    tkey = _trip_key(slots)
    if s["tripKey"] != tkey:
        try:
            s["trip"] = await _route(slots)
            s["tripKey"] = tkey
            event(s, "route", miles=s["trip"]["outbound"]["ride"]["miles"], minutes=s["trip"]["outbound"]["ride"]["minutes"])
        except geo.GeoError as e:
            event(s, "route_error", error=str(e))
            problems["route"] = str(e)
            _transition(s, "collecting", "no route")
            return
    if slots.get("journey_type") == "Return":
        out, back = s["trip"]["outbound"], s["trip"].get("return")
        arrive = parse.when(out["date"], out["time"]) + timedelta(minutes=out["ride"]["minutes"])
        if back and parse.when(back["date"], back["time"]) <= arrive:
            problems["return_time"] = (f"The return pickup has to be after they arrive, around "
                                       f"{arrive.strftime('%-I:%M %p')}. What time for the way back?")
            slots.pop("return_time")
            _transition(s, "collecting", "return before arrival")
            return
    # fare: only when something it depends on changed
    pkey = _price_key(slots, tkey)
    if s["priceKey"] != pkey:
        s["price"] = await pricing.price(_pricing_trip(s))
        s["priceKey"] = pkey
        s["quote"] = None   # the booking's own fare now shows instead of an earlier price check
        event(s, "price", status=s["price"]["status"], total=s["price"].get("total"), reason=s["price"].get("reason"))
    if s["price"]["status"] != "ok" and get_settings().booking_require_fare:
        problems["fare"] = ("I can't get the fare from the booking system right now, and bookings need one. "
                            "Say so and offer to take the details for the team to book.")
        _transition(s, "collecting", "no fare")
        return
    _transition(s, "confirming", "all details in")


async def _preview(s: dict) -> None:
    """The road route and miles as soon as both places are known, before the rest: for the map, and so
    the caller can hear how far it is. Redone only when a place or the time changes."""
    slots = s["slots"]
    if not (slots.get("pickup") and slots.get("dropoff")):
        s["preview"] = None
        return
    key = hashlib.sha1(json.dumps([_short(slots["pickup"]), _short(slots["dropoff"]), slots.get("date"),
                                   slots.get("time")]).encode()).hexdigest()[:12]
    if (s.get("preview") or {}).get("key") == key:
        return
    at = parse.when(slots["date"], slots["time"]) if slots.get("date") and slots.get("time") else None
    try:
        ride = await geo.drive(slots["pickup"], slots["dropoff"], at)
        s["preview"] = {"key": key, "ride": ride}
        event(s, "route_preview", miles=ride["miles"], minutes=ride["minutes"])
    except geo.GeoError as e:
        s["preview"] = None
        event(s, "route_error", error=str(e))


async def _route(slots: dict) -> dict:
    depot = await _depot()
    def leg(a: dict, b: dict, d: str, t: str):
        return {"pickup": a, "dropoff": b, "date": d, "time": t}
    legs = [leg(slots["pickup"], slots["dropoff"], slots["date"], slots["time"])]
    if slots.get("journey_type") == "Return":
        legs.append(leg(slots["dropoff"], slots["pickup"], slots.get("return_date") or slots["date"], slots["return_time"]))
    async def fill(L: dict) -> None:
        # the three drives of a leg at once (they don't depend on each other): one wait instead of three
        at = parse.when(L["date"], L["time"])
        if depot:
            L["ride"], L["to_pickup"], L["to_depot"] = await asyncio.gather(
                geo.drive(L["pickup"], L["dropoff"], at), geo.drive(depot, L["pickup"], at - timedelta(minutes=30)),
                geo.drive(L["dropoff"], depot, at))
        else:
            L["ride"] = await geo.drive(L["pickup"], L["dropoff"], at)
            L["to_pickup"] = L["to_depot"] = {"miles": 0, "minutes": 0}
    await asyncio.gather(*(fill(L) for L in legs))
    return {"outbound": legs[0], "return": legs[1] if len(legs) > 1 else None}


def _pricing_trip(s: dict) -> dict:
    slots = s["slots"]
    return {"outbound": s["trip"]["outbound"], "journey_type": slots["journey_type"],
            "wait_time_mins": slots.get("wait_time_mins") or 0, "is_7_seater": _seven(slots)}


# ── what to say next ────────────────────────────────────────────────────────

def _money(v: float) -> str:
    return f"£{v:,.2f}".replace(".00", "")


def readback_text(s: dict) -> str:
    slots, trip, price = s["slots"], s["trip"], s["price"] or {}
    c = slots["customer"]
    who = " ".join(x for x in (c.get("title"), c["first_name"], c["last_name"]) if x)
    out = trip["outbound"]
    parts = [f"{who}, from {_spoken_place(slots['pickup'])} to {_spoken_place(slots['dropoff'])}, "
             f"{parse.spoken_when(out['date'], out['time'])}"]
    if trip.get("return"):
        r = trip["return"]
        parts.append(f"coming back {parse.spoken_when(r['date'], r['time'])}")
    else:
        parts.append("one way")
    p, cs = slots["passengers"], slots["cases"]
    parts.append(f"{p} passenger{'s' if p != 1 else ''}, {cs or 'no'} case{'s' if cs != 1 else ''}")
    if _seven(slots):
        parts.append("in a 7-seater")
    if slots.get("flight_number"):
        parts.append(f"flight {slots['flight_number']}")
    if slots.get("notes"):
        parts.append(f"note for the driver: {slots['notes']}")
    text = "; ".join(parts) + f". About {out['ride']['miles']:g} miles, {out['ride']['minutes']} minutes."
    if price.get("status") == "ok":
        text += f" The fare is {_money(price['total'])}" + (
            f" ({_money(price['outbound'])} there, {_money(price['return'])} back)" if price.get("return") else "")
        if price.get("fixed"):
            text += f", our fixed {price['fixed']} fare"
        if price.get("extras"):
            text += ", including " + " and ".join(f"{_money(v)} {k}" for k, v in price["extras"].items())
        text += "."
    else:
        text += " Orion sets the fare when it's booked."
    return text


def _spoken_place(p: dict) -> str:
    """Short enough to say: the place or street, then the town ("Tesco Superstore, Tenterden"). Orion gets the full label."""
    label = re.sub(r",?\s*(UK|United Kingdom)$", "", p["label"])
    parts = [x.strip() for x in label.split(",") if x.strip()]
    if len(parts) < 2:
        return label
    town = parse.POSTCODE.sub("", parts[-1]).strip() or (parts[-2] if len(parts) > 2 else "")
    first = parts[0] if not parse.POSTCODE.fullmatch(parts[0]) else label
    if not town or re.fullmatch(r"\d+[a-z]?", first, re.I):
        pc = parse.postcode(label)
        return f"{first}, {town or pc}" if (town or pc) and first != label else label
    return first if town.lower() in first.lower() else f"{first}, {town}"


def _changes_since_readback(s: dict) -> list[str]:
    rb = s.get("readback") or {}
    before, out = rb.get("snapshot") or {}, []
    now_ = _snapshot(s)
    names = {"pickup": "pickup", "dropoff": "drop-off", "when": "pickup time", "return": "return", "party": "passengers and cases",
             "seven": "vehicle", "fare": "fare", "notes": "note"}
    for k, label in names.items():
        if before.get(k) != now_.get(k):
            out.append(f"{label}: {now_.get(k)}")
    return out


def _snapshot(s: dict) -> dict:
    slots, trip, price = s["slots"], s["trip"] or {}, s["price"] or {}
    out = trip.get("outbound") or {}
    return {"pickup": _short(slots.get("pickup")), "dropoff": _short(slots.get("dropoff")),
            "when": out and parse.spoken_when(out["date"], out["time"]),
            "return": trip.get("return") and parse.spoken_when(trip["return"]["date"], trip["return"]["time"]),
            "party": f"{slots.get('passengers')} passengers, {slots.get('cases')} cases", "seven": _seven(slots),
            "fare": _money(price["total"]) if price.get("status") == "ok" else "set by Orion", "notes": slots.get("notes")}


def next_step(s: dict, problems: dict) -> dict:
    """The one thing to do now, with a suggested way to say it, and a new approach when stuck."""
    slots = s["slots"]
    st = s["state"]
    if st == "booked":
        b = s["booking"]
        return {"action": "close", "say": f"Booked. The reference is {b['bookingId']}. Ask if there's anything else; "
                f"if not, thank them, say goodbye and call end_call."}
    if st == "uncertain":
        return {"action": "explain_uncertain",
                "say": "Say the booking system had a problem confirming it, so it hasn't been sent again to avoid a "
                       "double booking, and someone will check it in Orion and confirm. Don't try to book it again."}
    if st == "booking":
        return {"action": "wait", "say": "The booking is being sent; one moment."}
    if problems:
        slot, why = next(iter(problems.items()))
        return {"action": "fix", "slot": slot, "say": why}
    for which in ("pickup", "dropoff"):
        pend = s["pending"].get(which)
        if pend and pend["status"] == "choose":
            opts = [f"{i}. {_spoken_place(o)}" for i, o in enumerate(pend["options"], 1)]
            return {"action": "choose", "slot": which, "options": opts,
                    "say": f"I found a few places for “{pend['said']}”: " + "; ".join(opts) +
                           f". Ask which one, then call booking_update with {which}_choice."}
        if pend and pend["status"] in ("need", "not_found"):
            part = (pend.get("partial") or {}).get("label")
            return {"action": "ask", "slot": which,
                    "say": f"For the {which}, I have “{part}”; ask only for {pend['need']}." if part
                           else f"I couldn't place “{pend['said']}”. Ask for {pend['need']}."}
    miss = missing(s)
    if miss:
        slot = miss[0]
        say = QUESTIONS[slot]
        if slot == "name" and slots.get("phone"):
            say = "No account for that number yet. Ask for the customer's first name and surname."
        return {"action": "ask", "slot": slot, "say": say}
    # all in: read back, but only what's new if they've already heard it
    if not s.get("readback") or s["readback"].get("key") != _booking_key(slots) + str(s["priceKey"]):
        changes = _changes_since_readback(s) if s.get("readback") else []
        return {"action": "read_back", "summary": readback_text(s), "changes": changes,
                "say": ("Say only what changed (" + "; ".join(changes) + ") and ask 'Shall I book that?'") if changes
                       else "Read the summary back once, naturally, and ask 'Shall I book that?'"}
    return {"action": "await_yes", "say": "They've heard the details. If they said yes, call booking_confirm now. "
            "Otherwise ask simply: 'Shall I go ahead and book it?' Don't read the details again."}


def view(s: dict, problems: dict | None = None, changed: list | None = None) -> dict:
    """What the model sees after every call: the whole booking, and the next step."""
    problems = problems or {}
    step = next_step(s, problems)
    key = f"{step['action']}:{step.get('slot', '')}"
    # loop detection: the same step again and again means the approach isn't working
    if key == s.get("lastNext"):
        s["asked"][key] = s["asked"].get(key, 1) + 1
    else:
        s["asked"].setdefault(key, 1)
    s["lastNext"] = key
    times = s["asked"][key]
    if step["action"] == "ask" and times >= 3:
        step["say"] += " " + SECOND_TRY.get(step.get("slot"), "Try asking a different way.")
        event(s, "loop", step=key, times=times)
    if step["action"] == "await_yes" and times >= 3:
        step["say"] = ("You've asked for confirmation several times. Ask one plain question: 'Yes to book it, or no?' "
                       "If they say anything like yes, call booking_confirm.")
        event(s, "loop", step=key, times=times)
    if s.get("stale", 0) >= 4 and step["action"] == "ask":
        step["say"] += " Nothing has moved for a while: say what you have so far in one line, then ask this one thing."
        event(s, "no_progress", stale=s["stale"])
    if step["action"] == "read_back":
        s["readback"] = {"key": _booking_key(s["slots"]) + str(s["priceKey"]), "snapshot": _snapshot(s),
                         "count": (s.get("readback") or {}).get("count", 0) + 1, "at": now_utc().isoformat()}
        event(s, "read_back", count=s["readback"]["count"], changes=step.get("changes"))
    return {"state": s["state"], "known": known(s), "missing": missing(s) if s["state"] == "collecting" else [],
            "changed": changed or [], "next": step, "screen": screen(s)}


def screen(s: dict) -> dict:
    """For the on-screen booking board only (never sent to the model): points, the road route, and the details."""
    slots, trip, price = s["slots"], s.get("trip") or {}, s.get("price") or {}
    pt = lambda p: p and {"lat": p["lat"], "lng": p["lng"], "label": _spoken_place(p)}
    out = trip.get("outbound") if s.get("tripKey") == _trip_key(slots) else None
    ride = (out or {}).get("ride") or (s.get("preview") or {}).get("ride") if slots.get("pickup") and slots.get("dropoff") else None
    pend = {w: [pt(o) for o in (s["pending"].get(w) or {}).get("options") or []] for w in ("pickup", "dropoff")}
    # a price check before the booking is complete: its route and prices, with the places it used (maybe a street)
    place = {w: slots.get(w) or (s["pending"].get(w) or {}).get("partial") for w in ("pickup", "dropoff")}
    q = s.get("quote") if s.get("quote") and all(place.values()) and \
        s["quote"].get("key") == hashlib.sha1(json.dumps([place["pickup"]["label"], place["dropoff"]["label"]]).encode()).hexdigest()[:12] else None
    if q and not ride:
        ride = q["ride"]
    if q:   # a price check on screen shows its own drive, priced for its own time
        ride = {**ride, "miles": q["ride"]["miles"], "minutes": q["ride"]["minutes"]}
    return {
        "pickup": pt(place["pickup"]), "dropoff": pt(place["dropoff"]),
        "options": {w: o for w, o in pend.items() if o},
        "path": (ride or {}).get("path") or [],
        "miles": ride["miles"] if ride else None, "minutes": ride["minutes"] if ride else None,
        "fare": (_money(price["total"]) if price.get("status") == "ok" else "Set by Orion") if out
                else _money(q["one_way"]) if q else None,
        "quote": {k: q.get(k) for k in ("one_way", "return", "priced_for", "includes", "vehicle")} if q else None,
        "fares": {"there": price.get("outbound"), "back": price.get("return")} if out and price.get("status") == "ok" else None,
        "reference": (s.get("booking") or {}).get("bookingId"),
    }


def known(s: dict) -> dict:
    slots, out = s["slots"], {}
    c = slots.get("customer") or {}
    if slots.get("phone"):
        out["phone"] = parse.spoken_phone(slots["phone"])
    if c.get("first_name"):
        out["customer"] = " ".join(x for x in (c.get("title"), c["first_name"], c.get("last_name")) if x) + \
                          (" (returning customer)" if c.get("found") else " (new customer)")
    mem = s.get("customerMemory") or {}
    if mem.get("addresses") and s["state"] == "collecting":
        out["used_before"] = [_spoken_place(a) + (" (home)" if a.get("kind") == "home" else "") for a in mem["addresses"][:3]]
    for k in ("pickup", "dropoff"):
        if slots.get(k):
            out[k] = _spoken_place(slots[k])
    if slots.get("date"):
        out["when"] = parse.spoken_when(slots["date"], slots.get("time") or "00:00") if slots.get("time") else slots["date"]
    for k in ("journey_type", "return_time", "passengers", "cases", "flight_number", "notes"):
        if slots.get(k) not in (None, ""):
            out[k] = slots[k]
    if _seven(slots):
        out["vehicle"] = "7-seater"
    ride = (s.get("preview") or {}).get("ride")
    if ride and slots.get("pickup") and slots.get("dropoff"):
        out["distance"] = f"about {ride['miles']:g} miles, {ride['minutes']} minutes' drive"
    if s.get("price") and s["state"] != "collecting":
        out["fare"] = _money(s["price"]["total"]) if s["price"].get("status") == "ok" else "set by Orion when booked"
    if s.get("booking") and s["booking"].get("bookingId"):
        out["booking_reference"] = s["booking"]["bookingId"]
    return out


# ── booking it ──────────────────────────────────────────────────────────────

def _payload(s: dict) -> list[dict]:
    slots, trip, price = s["slots"], s["trip"], s["price"] or {}
    c = slots["customer"]
    note = f"Passengers: {slots['passengers']}. Cases: {slots['cases']}" + (f". {slots['notes']}" if slots.get("notes") else "")
    airport = bool(slots["pickup"].get("airport") or slots["dropoff"].get("airport"))
    legs = []
    for i, L in enumerate([trip["outbound"], trip.get("return")]):
        if not L:
            continue
        fare = price.get("outbound" if i == 0 else "return") if price.get("status") == "ok" else None
        body = {
            "pickup": L["pickup"]["label"], "dropoff": L["dropoff"]["label"], "date": L["date"], "time": L["time"],
            "duration": str(L["ride"]["minutes"]), "customerName": _name(slots), "title": c.get("title"),
            "first_name": c["first_name"], "last_name": c["last_name"], "phone": slots["phone"],
            "customer_category": c.get("category") or "Private", "journey_type": slots["journey_type"],
            "booking_type": slots["journey_type"], "estimated_distance_miles": L["ride"]["miles"], "estimated_fare": fare,
            "base_to_src_distance_miles": L["to_pickup"]["miles"], "dest_to_base_distance_miles": L["to_depot"]["miles"],
            "est_base_to_src_duration_mins": L["to_pickup"]["minutes"], "est_dest_to_base_duration_mins": L["to_depot"]["minutes"],
            "wait_time_mins": slots.get("wait_time_mins") or 0, "is_7_seater": _seven(slots),
            "pickup_note": note, "notes": "", "flight_number": slots.get("flight_number") or None,
            "route_locations": {"pickup": {"lat": L["pickup"]["lat"], "lng": L["pickup"]["lng"]},
                                "dropoff": {"lat": L["dropoff"]["lat"], "lng": L["dropoff"]["lng"]}},
        }
        if airport:
            body |= {"tripType": "Airport", "number_of_luggages": slots["cases"]}
        legs.append({k: v for k, v in body.items() if v is not None})
    return legs


def _duplicate(slots: dict) -> dict | None:
    snap = col("booking_keys").document(_booking_key(slots)).get()
    if not snap.exists:
        return None
    d = snap.to_dict()
    from ..timeutil import parse as ts
    return d if ts(d["at"]) > now_utc() - timedelta(hours=DUPLICATE_HOURS) else None


async def confirm(s: dict, book_again: bool = False) -> dict:
    """The caller said yes. Books exactly what was read back, once."""
    slots = s["slots"]
    if s["state"] == "booked":
        event(s, "confirm_repeat", bookingId=s["booking"]["bookingId"])
        return view(s)
    if s["state"] in ("uncertain", "booking"):
        return view(s)
    if s["state"] != "confirming":
        event(s, "confirm_too_early", missing=missing(s))
        return view(s, problems={"not_ready": "Not everything is in yet: " + ", ".join(missing(s)) + "."} if missing(s) else None)
    if not s.get("readback") or s["readback"]["key"] != _booking_key(slots) + str(s["priceKey"]):
        event(s, "confirm_unheard")
        return view(s)   # -> read_back: they must hear these exact details first
    dup = None if book_again else _duplicate(slots)
    if dup:
        event(s, "duplicate_blocked", bookingId=dup.get("bookingId"))
        return view(s, problems={"duplicate": (
            f"This is the same ride as booking {dup.get('bookingId')}, made earlier. Ask if they really want a second "
            "one; only if yes, call booking_confirm with book_again true.")})

    key = _booking_key(slots)
    s["booking"] = {"key": key, "status": "sending", "at": now_utc().isoformat()}
    _transition(s, "booking", "confirmed by the caller")
    save(s)   # recorded before sending: a crash mid-request can't lead to sending it twice
    legs = _payload(s)
    started = time.monotonic()
    try:
        res = await client.create_booking(legs if len(legs) > 1 else legs[0])
        ms = round((time.monotonic() - started) * 1000)
    except client.Uncertain as e:
        s["booking"] |= {"status": "uncertain", "error": str(e), "response": str(e.body)[:500]}
        event(s, "api_error", call="POST /agent/bookings", status=e.status, error=str(e), body=str(e.body)[:300])
        _transition(s, "uncertain", "Orion failed mid-booking")
        await _alert(s, f"⚠️ Booking not confirmed: Orion answered {e.status or 'nothing'} ({e}).\n"
                        f"It was NOT resent, to avoid a double booking. Check Orion for:\n{readback_text(s)}")
        return view(s)
    except client.OrionError as e:
        s["booking"] = None
        event(s, "api_error", call="POST /agent/bookings", status=e.status, error=str(e), body=str(e.body)[:300])
        _transition(s, "collecting", "Orion rejected the booking")
        n = _fail(s, "booking_rejected")
        why = str(e) + (" Fix what it says and read back again." if n < 2 else
                        " It was rejected twice: tell them the booking couldn't be made and the team will book it in Orion.")
        if n >= 2:
            await _alert(s, f"❌ Orion rejected a booking twice: {e}\n{readback_text(s)}")
        s["readback"] = None
        return view(s, problems={"rejected": why})
    res = res[0] if isinstance(res, list) and res else res
    booking_id = res.get("bookingId") or res.get("booking_id")
    if not booking_id or res.get("success") is False:
        s["booking"] |= {"status": "uncertain", "response": res}
        event(s, "api_error", call="POST /agent/bookings", error="no booking id", body=str(res)[:300])
        _transition(s, "uncertain", "no booking id in Orion's answer")
        await _alert(s, f"⚠️ Orion answered without a booking number: {str(res)[:200]}\nNot resent. Check Orion for:\n{readback_text(s)}")
        return view(s)
    s["booking"] |= {"status": "booked", "bookingId": booking_id, "customerId": res.get("customerId"),
                     "assignmentWarning": res.get("assignmentWarning"), "journeyReferenceId": res.get("journeyReferenceId"),
                     "ms": ms}
    event(s, "api", call="POST /agent/bookings", bookingId=booking_id, ms=ms)
    _transition(s, "booked", "Orion returned a booking id")
    col("booking_keys").document(key).set({"bookingId": booking_id, "at": now_utc().isoformat(), "session": s["id"]})
    col("bookings").document(str(booking_id)).set({
        "bookingId": booking_id, "session": s["id"], "bookedAt": now_utc().isoformat(), "customer": known(s).get("customer"),
        "phone": slots["phone"], "pickup": _spoken_place(slots["pickup"]), "dropoff": _spoken_place(slots["dropoff"]),
        "date": slots["date"], "time": slots["time"], "journey": slots["journey_type"],
        "fare": (s["price"] or {}).get("total"), "warning": res.get("assignmentWarning")})
    try:
        _remember(s)
    except Exception:
        log.exception("Couldn't save the customer's addresses")
    await _alert(s, f"🚕 Booking #{booking_id}\n{readback_text(s)}" +
                 (f"\n⚠️ {res['assignmentWarning']}" if res.get("assignmentWarning") else ""))
    return view(s)


async def _alert(s: dict, text: str) -> None:
    try:
        await telegram.send(text)
    except Exception:
        log.exception("Couldn't send the booking message to Telegram")


def cancel(s: dict) -> dict:
    if s["state"] in ("booked", "booking", "uncertain"):
        return view(s, problems={"cancel": "It's already been sent to Orion, so it can't be dropped here: cancel it in Orion."})
    _transition(s, "cancelled", "the caller didn't want it")
    return {"state": "cancelled", "known": known(s), "missing": [],
            "next": {"action": "close", "say": "Nothing was booked. Ask if there's anything else."}}


def close(s: dict, reason: str) -> None:
    if s["state"] not in ("closed",):
        event(s, "call_end", reason=reason)
        if s["state"] in ("booked", "cancelled"):
            _transition(s, "closed", reason)

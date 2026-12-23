"""
Booking engine scenarios, offline: Orion, Google and Firestore are faked, so nothing is booked.

    cd apps/api && PYTHONPATH=.:../.. .venv/bin/python scripts/test_booking.py

Each scenario drives the same tools a voice call uses and checks what the backend decided.
"""

import asyncio
import json
import sys
from datetime import timedelta

from app.booking import address, client, geo, parse, pricing, session, tools

# ── fakes ───────────────────────────────────────────────────────────────────

DB: dict[str, dict] = {}
SENT: list = []
MODE = {"booking": "ok", "price": "ok"}
PRICED: list = []
PLACES = {
    "1 high street, tenterden": [("1 High St, Tenterden TN30 6AU", 51.069, 0.687, ["street_address"])],
    "maidstone hospital": [("Maidstone Hospital, Hermitage Ln, Maidstone ME16 9QQ", 51.273, 0.487, ["hospital", "point_of_interest"])],
    "tesco": [("Tesco Extra, Tenterden TN30 7LN", 51.066, 0.69, ["supermarket"]),
              ("Tesco Superstore, Ashford TN24 0SG", 51.15, 0.87, ["supermarket"])],
    "high street, tenterden": [("High St, Tenterden TN30", 51.068, 0.686, ["route"])],
    "gatwick airport": [("London Gatwick Airport, Horley RH6 0NP", 51.153, -0.182, ["airport"])],
    "ashford station": [("Ashford International, Station Rd, Ashford TN23 1EZ", 51.143, 0.876, ["train_station"])],
}


class Snap:
    def __init__(self, k): self.k = k
    @property
    def exists(self): return self.k in DB
    def to_dict(self): return json.loads(json.dumps(DB[self.k]))


class Doc:
    def __init__(self, k): self.k = k
    def get(self): return Snap(self.k)
    def set(self, d): DB[self.k] = json.loads(json.dumps(d, default=str))


def col(name):
    return type("C", (), {"document": lambda self, k: Doc(f"{name}/{k}")})()


async def lookup_phone(p):
    return {"found": True, "phone": p, "title": "Mrs", "first_name": "Amy", "last_name": "Bond",
            "customer_category": "Private"} if p == "07915902947" else {"found": False}


async def operational():
    return {"company_name": "Test Cars", "depot_address": "Tenterden, UK", "depot_lat": 51.069, "depot_lng": 0.689}


async def create_booking(body):
    SENT.append(body)
    if MODE["booking"] == "500":
        raise client.Uncertain("The booking system had an internal error.", 500, {"message": "Internal server error"})
    if MODE["booking"] == "400":
        raise client.OrionError("The booking system said: duration must be a string", 400, {})
    return {"success": True, "bookingId": 7000 + len(SENT), "customerId": 99}


async def calculate_trip(body):
    if MODE["price"] == "blocked":
        raise client.NotAllowed("no")
    PRICED.append(body)
    single = round(5 + body["est_ride_distance_miles"] * 2, 2)       # like the real service: rules on the miles
    back = round(single * 0.5, 2) if body.get("journey_type") == "Round Trip" else 0
    night = 20.0 if int(body["pickup_time"][11:13]) < 6 else 0
    return {"base_cost": single + back, "single_trip_base_cost": single, "round_trip_return_charge": back,
            "night_surcharge": night, "total_fare": single + back + night, "fare_source": "calculated"}


async def places(text, near):
    rows = PLACES.get(text.lower().strip(), [])
    return [address._place(l, la, lo, "address" if "street_address" in t else "street" if t == ["route"] else "place",
                           text, t) for l, la, lo, t in rows]


async def postcode(pc):
    return {"lat": 51.05, "lng": 0.7} if pc.startswith("TN") else None


async def drive(a, b, depart=None):
    return {"miles": round(address._km(a, b) * 0.75, 1) or 1.0, "minutes": max(3, round(address._km(a, b) * 1.6))}


async def alert(s, text):
    ALERTS.append(text)

ALERTS: list[str] = []
session.col = col
session.telegram.send = lambda t: asyncio.sleep(0)
session._alert = alert
client.lookup_phone, client.operational, client.create_booking, client.calculate_trip = lookup_phone, operational, create_booking, calculate_trip
client.configured = lambda: True
address._places, address._postcode = places, postcode
geo.drive = drive


async def geo_locate(text, country="gb"):
    raise geo.GeoError("not found")
geo.locate = geo_locate

TOMORROW = (parse.now().date() + timedelta(days=1)).isoformat()


# ── helpers ─────────────────────────────────────────────────────────────────

def reset():
    tools._seq.clear(); tools._written.clear()
    DB.clear(); SENT.clear(); ALERTS.clear(); session._cache.clear()
    MODE.update(booking="ok", price="ok")


async def step(sid, name, **args):
    out = await tools.run(sid, name, args)
    await tools.flush()
    return out["view"]


async def full(sid, **extra):
    base = dict(phone="07915902947", pickup="1 High Street, Tenterden", dropoff="Maidstone Hospital", date="tomorrow",
                time="09:30", journey_type="One Way", passengers=2, cases=1, extras="none")
    return await step(sid, "booking_update", **(base | extra))


RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  ({detail})" if detail and not cond else ""))


# ── scenarios ───────────────────────────────────────────────────────────────

async def returning_customer_all_at_once():
    print("Returning customer, everything in one sentence")
    reset()
    v = await full("t1")
    check("recognised by phone, name not asked", "Amy Bond" in v["known"].get("customer", ""), v["known"])
    check("ready to read back", v["next"]["action"] == "read_back", v["next"])
    check("fare from pricing in read-back", "£" in v["next"]["summary"], v["next"].get("summary"))
    v = await step("t1", "booking_confirm")
    check("booked with a reference", v["state"] == "booked" and v["known"].get("booking_reference"), v)
    check("exactly one request to Orion", len(SENT) == 1)
    body = SENT[0]
    check("pickup_note carries passengers and cases", body.get("pickup_note") == "Passengers: 2. Cases: 1", body.get("pickup_note"))
    check("route_locations sent", body.get("route_locations", {}).get("pickup", {}).get("lat"))
    check("no luggage field on a non-airport trip", "number_of_luggages" not in body)
    v = await step("t1", "booking_confirm")
    check("a second yes doesn't book again", len(SENT) == 1 and v["state"] == "booked")
    check("then closes the call", v["next"]["action"] == "close")


async def any_order_and_corrections():
    print("Details in any order, then corrections")
    reset()
    v = await step("t2", "booking_update", time="9:30", passengers=3)
    check("keeps details given out of order", v["known"].get("passengers") == 3 and "phone" in v["missing"])
    check("asks for one thing: the phone first", v["next"]["slot"] == "phone", v["next"])
    v = await step("t2", "booking_update", phone="+44 7915 902947", dropoff="Maidstone Hospital")
    check("+44 number recognised", "Amy" in v["known"].get("customer", ""), v["known"])
    v = await step("t2", "booking_update", pickup="1 High Street, Tenterden", date="tomorrow", journey_type="One Way", cases=0, extras="none")
    check("now reads back", v["next"]["action"] == "read_back", v["next"])
    fare1 = v["known"].get("fare")
    v = await step("t2", "booking_update", time="10:15")
    check("a time change only re-reads the change", v["next"]["action"] == "read_back" and any("pickup time" in c for c in v["next"]["changes"]), v["next"])
    check("other details kept", v["known"].get("passengers") == 3 and "Maidstone" in v["known"].get("dropoff", ""))
    v = await step("t2", "booking_update", dropoff="Ashford Station")
    check("destination change re-prices", v["known"].get("fare") != fare1 and any("fare" in c for c in v["next"]["changes"]), v["known"])
    v = await step("t2", "booking_update", passengers=6)
    check("6 passengers -> 7-seater automatically", v["known"].get("vehicle") == "7-seater")
    v = await step("t2", "booking_confirm")
    check("books the latest details", v["state"] == "booked" and SENT[-1]["dropoff"].startswith("Ashford") and SENT[-1]["time"] == "10:15")


async def confirm_rules():
    print("Confirmation rules")
    reset()
    v = await step("t3", "booking_update", phone="07915902947", pickup="1 High Street, Tenterden")
    v = await step("t3", "booking_confirm")
    check("yes before everything is in: not booked", not SENT and v["state"] == "collecting")
    v = await full("t3")
    v = await step("t3", "booking_status")
    check("asking for status again doesn't re-read", v["next"]["action"] == "await_yes", v["next"])
    for _ in range(3):
        v = await step("t3", "booking_status")
    check("repeated confirmation asks switch to a plain yes/no", "Yes to book it" in v["next"]["say"], v["next"]["say"])


async def addresses():
    print("Addresses")
    reset()
    v = await step("t4", "booking_update", phone="07915902947", pickup="Tesco")
    check("two different Tescos -> offers a choice", v["next"]["action"] == "choose" and len(v["next"]["options"]) == 2, v["next"])
    v = await step("t4", "booking_update", pickup_choice=1)
    check("choice taken", "Tenterden" in v["known"].get("pickup", ""))
    v = await step("t4", "booking_update", dropoff="High Street, Tenterden")
    check("street only -> asks just for the number", v["next"]["action"] == "ask" and "house number" in v["next"]["say"], v["next"])
    v = await step("t4", "booking_update", dropoff="12")
    check("number completes the street, not a new search", (v["known"].get("dropoff") or "").startswith("12"), v["known"])
    v = await step("t4", "booking_update", pickup="Rose Cottage, Rolvenden TN17 4AB")
    check("house name + postcode accepted", "Rose Cottage" in v["known"].get("pickup", ""), v["known"])
    v = await step("t4", "booking_update", dropoff="ZZ99 9ZZ")
    check("bad postcode -> asks for the postcode again", "postcode again" in v["next"]["say"], v["next"])
    v = await step("t4", "booking_update", dropoff="Gatwick Airport", date="tomorrow", time="06:00", journey_type="One Way",
                   passengers=1, cases=2, extras="none")
    check("airport drop-off doesn't ask for a flight", "flight_number" not in v["missing"])
    v = await step("t4", "booking_update", pickup="Gatwick Airport", dropoff="1 High Street, Tenterden")
    check("airport pickup asks for the flight number", v["next"].get("slot") == "flight_number", v["next"])
    v = await step("t4", "booking_update", flight_number="ba 2490")
    v = await step("t4", "booking_confirm")
    check("airport trip sends tripType and luggage", SENT and SENT[-1].get("tripType") == "Airport" and SENT[-1].get("number_of_luggages") == 2)


async def saved_addresses():
    print("Returning customer's saved addresses")
    reset()
    await full("t5")
    await step("t5", "booking_confirm")
    session._cache.clear()
    v = await step("t6", "booking_update", phone="07915902947")
    check("previous addresses offered", v["known"].get("used_before"), v["known"])
    v = await step("t6", "booking_update", pickup="home", dropoff="the hospital" if False else "Maidstone Hospital")
    check("'home' = their saved pickup", "Tenterden" in v["known"].get("pickup", ""), v["known"])


async def failures():
    print("Orion failures")
    reset()
    MODE["booking"] = "500"
    await full("t7")
    v = await step("t7", "booking_confirm")
    check("500 -> uncertain, not booked", v["state"] == "uncertain")
    v = await step("t7", "booking_confirm")
    v = await step("t7", "booking_confirm")
    check("never resent after a 500", len(SENT) == 1, len(SENT))
    check("admin alerted to check Orion", any("NOT resent" in a for a in ALERTS))
    reset()
    MODE["booking"] = "400"
    await full("t8")
    v = await step("t8", "booking_confirm")
    check("400 -> back to fixing, says why", v["state"] == "collecting" and "duration" in v["next"]["say"], v["next"])
    reset()
    MODE["price"] = "blocked"
    v = await full("t9")
    check("no pricing access -> still bookable, says Orion sets the fare", "Orion sets the fare" in v["next"].get("summary", ""))


async def duplicates_and_new():
    print("Duplicates and a second booking in the same call")
    reset()
    await full("t10")
    await step("t10", "booking_confirm")
    v = await step("t10", "booking_new")
    sid2 = v["session_id"]
    check("new booking keeps the customer", "Amy" in v["known"].get("customer", ""))
    v = await full(sid2)
    v = await step(sid2, "booking_confirm")
    check("same ride again -> blocked as a duplicate", len(SENT) == 1 and "same ride" in v["next"]["say"], v["next"])
    v = await step(sid2, "booking_confirm", book_again=True)
    check("explicit 'book again' allowed", len(SENT) == 2)


async def validation_and_loops():
    print("Validation and loops")
    reset()
    v = await step("t11", "booking_update", phone="07915902947", date="2020-01-01", time="09:00")
    check("past time rejected", v["next"]["action"] == "fix" and "passed" in v["next"]["say"], v["next"])
    v = await step("t11", "booking_update", passengers=12)
    check("12 passengers -> says the limit", "1 to 7" in v["next"]["say"], v["next"])
    for _ in range(3):
        v = await step("t11", "booking_update", pickup="Nowhere Land")
    check("can't find an address 3 times -> different approach", "postcode" in v["next"]["say"].lower(), v["next"])
    v = await step("t11", "booking_update", pickup="1 High Street, Tenterden", dropoff="Maidstone Hospital", date="tomorrow",
                   time="09:00", journey_type="Return", return_time="09:05", passengers=1, cases=0, extras="none")
    check("return before arrival rejected", v["next"].get("slot") == "return_time", v["next"])
    v = await step("t11", "booking_update", return_time="17:00")
    check("return accepted -> two legs priced", v["next"]["action"] == "read_back" and "coming back" in v["next"]["summary"])
    v = await step("t11", "booking_confirm")
    check("return sends both legs in one request", isinstance(SENT[-1], list) and len(SENT[-1]) == 2)
    check("return priced as a Round Trip", PRICED[-1]["journey_type"] == "Round Trip", PRICED[-1].get("journey_type"))
    check("pickup time sent as local date-time", PRICED[-1]["pickup_time"].endswith("T09:00:00"), PRICED[-1]["pickup_time"])
    check("each leg carries its share of the fare", SENT[-1][1].get("estimated_fare", 0) > 0, SENT[-1][1].get("estimated_fare"))
    check("every step logged", len(DB["booking_sessions/t11"]["events"]) > 10)
    reset()
    v = await step("t12", "booking_update", phone="07915902947", pickup="1 High Street, Tenterden", dropoff="Maidstone Hospital",
                   date="tomorrow", time="04:30", journey_type="One Way", passengers=1, cases=0, extras="none")
    v = await step("t12", "booking_update", flight_number="none")
    check("no flight -> not read back as a flight", "flight" not in v["next"].get("summary", "").lower(), v["next"].get("summary"))
    check("small-hours pickup: night surcharge said in the read-back", "night surcharge" in v["next"].get("summary", ""),
          v["next"].get("summary"))
    check("all three distances sent", all(k in PRICED[-1] for k in ("base_to_src_distance_miles", "est_ride_distance_miles",
                                                                      "dest_to_base_distance_miles")))


async def phone_in_pieces():
    print("Phone numbers in pieces")
    from app.booking import parse
    check("digit words", parse.digits("oh seven nine one five, nine oh two nine four seven") == "07915902947")
    check("double and triple", parse.digits("07 double 9 triple 1") == "0799111")
    check("overlap is not doubled", parse.join_digits("630938732", "87321") == "6309387321")
    reset()
    v = await step("p1", "booking_update", phone="0791")
    check("a piece is kept, and only the rest is asked for", v["next"]["action"] == "fix" and "079 1" in v["next"]["say"]
          and "rest" in v["next"]["say"], v["next"])
    v = await step("p1", "booking_update", phone="590")
    v = await step("p1", "booking_update", phone="2947")
    check("three pieces make the number and find the customer", "Amy" in v["known"].get("customer", ""), v["known"])
    reset()
    await step("p2", "booking_update", phone="079159029")
    v = await step("p2", "booking_update", phone="02947")    # re-says the end
    check("re-said end overlaps", "Amy" in v["known"].get("customer", ""), v["known"])
    reset()
    await step("p3", "booking_update", phone="0791")
    v = await step("p3", "booking_update", phone="07915902947")   # starts again, in full
    check("starting again in full replaces the piece", "Amy" in v["known"].get("customer", ""), v["known"])
    reset()
    for piece in ("630938732", "630387321", "87321", "630"):     # the real call, misheard pieces and all
        v = await step("p5", "booking_update", phone=piece)
    check("misheard pieces never glue into a long wrong number", "phone" not in v["known"], v["known"])
    v = await step("p5", "booking_update", phone="6309387321")
    check("then the whole number is taken", v["known"].get("phone", "").replace(" ", "") == "6309387321", v["known"])
    reset()
    v = await step("o1", "booking_update", phone="07915902947")
    check("after the phone: one way or return is the next question", v["next"].get("slot") == "journey_type", v["next"])
    v = await step("o1", "booking_update", journey_type="Return")
    check("then the pickup", v["next"].get("slot") == "pickup", v["next"])
    reset()
    v = await step("p4", "booking_update", phone="oh seven nine one five nine oh two nine four seven")
    check("all in words", "Amy" in v["known"].get("customer", ""), v["known"])


async def price_check():
    print("Price check, before or during a booking")
    reset()
    v = await step("q1", "booking_quote", pickup="Maidstone Hospital", dropoff="1 High Street, Tenterden")
    q = v.get("quote") or {}
    check("no phone needed for a price", q.get("one_way", "").startswith("£"), v)
    check("one way and return both priced", q.get("return", "").startswith("£") and q["return"] != q["one_way"], q)
    check("return priced as a Round Trip", any(b.get("journey_type") == "Round Trip" for b in PRICED[-2:]))
    check("no time given: priced for daytime, says so", "no time given" in q.get("priced_for", "")
          and "night" in v["next"]["say"], q)
    check("price shown on the board", v["screen"].get("quote") and v["screen"].get("fare"), v["screen"])
    v = await step("q1", "booking_quote", date="tomorrow", time="03:00")
    check("a night time re-prices with the surcharge", "night surcharge" in (v.get("quote") or {}).get("includes", ""), v.get("quote"))
    v = await step("q1", "booking_update", phone="07915902947")
    check("then booking carries on with the places kept", v["known"].get("pickup") and v["known"].get("dropoff")
          and v["next"].get("slot") == "journey_type", v)
    reset()
    v = await step("q2", "booking_quote", pickup="Maidstone Hospital")
    check("only one place: asks for the other", v.get("quote") is None and v["next"].get("slot") == "dropoff", v["next"])


async def public_line():
    print("Public booking page")
    reset()
    from app.booking import public
    from app.config import get_settings
    get_settings().public_booking_recognise = True
    sid = tools.active_sid("w000000000009", "public")
    v = (await tools.run(sid, "booking_update", {"phone": "07915902947"}, "public"))["view"]
    check("testing switch on: /book recognises the caller", "Amy" in str(v["known"]), v["known"])
    get_settings().public_booking_recognise = False
    sid = tools.active_sid("w000000000001", "public")              # exactly as /public/booking/tool does
    v = (await tools.run(sid, "booking_update", {"phone": "07915902947"}, "public"))["view"]
    await tools.flush()
    check("public session is marked public", DB["booking_sessions/" + sid]["channel"] == "public")
    check("public caller isn't recognised from a number they say", "Amy" not in str(v["known"]), v["known"])
    check("so their name is asked", v["next"].get("slot") == "name", v["next"])
    get_settings().public_booking_recognise = True


async def main():
    for scenario in (public_line, price_check, phone_in_pieces, returning_customer_all_at_once, any_order_and_corrections, confirm_rules, addresses, saved_addresses,
                     failures, duplicates_and_new, validation_and_loops):
        await scenario()
    ok = sum(1 for _, r in RESULTS if r)
    print(f"\n{ok}/{len(RESULTS)} checks passed")
    sys.exit(0 if ok == len(RESULTS) else 1)

asyncio.run(main())

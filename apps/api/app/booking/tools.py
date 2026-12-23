"""
The voice call's booking tools. The browser relays each call, with its call id, to POST /booking/tool.

The model only reports what was said (booking_update) and when the caller said yes (booking_confirm).
Everything else (remembering, checking, the route, the fare, what to ask next, booking once) is in
session.py, and every answer carries the whole booking plus the single next step.
"""

import asyncio
import json
import logging
import threading
import re

from . import client, quote, session

log = logging.getLogger(__name__)

INSTRUCTIONS = """
BOOKING RIDES (Orion, the taxi system). The backend holds the booking and decides the next step; you hold the conversation.
- As soon as the admin says ANY booking detail, call booking_update with every detail from what they said (phone, name,
  pickup, drop-off, date, time, one way/return, return time, passengers, cases, flight, notes), even several at once,
  in any order. Corrections are just booking_update with the new value: never start again.
- Every answer has "known" (everything captured so far: never ask for these again), "missing", and "next": do what "next"
  says, in your own natural words. One question at a time. Never list everything that's missing.
- next.action "read_back": read the summary once, naturally, and ask "Shall I book that?". If it lists "changes", say only
  those and the new fare. "await_yes": they've heard it; don't read it again.
- When the admin says yes (yes, yeah, go ahead, book it, please do), call booking_confirm IMMEDIATELY, before saying
  anything else. Never call it without a clear yes, and never because you think they'd agree.
- After booking: give the reference, ask if there's anything else; if not, thank them, say goodbye and call end_call.
- If the admin asks something mid-booking ("how far is it?", "what's the fare?"), answer from "known" (or booking_status),
  then carry on with "next". A new, separate ride: booking_new.
- Problems: try what "next" suggests (a postcode, a nearby landmark, spelling) before giving up. Only suggest handing it
  to a person if the admin asks, or "next" says the system failed.
- Speak like a friendly, efficient dispatcher: acknowledge briefly ("Tomorrow at half nine, got it"), no filler, no
  technical words (never say tool, session, draft, API, JSON). Read phone numbers back in groups. Fares as money.
"""

RECEPTIONIST = """You are Sophie, the booking receptionist at {company}, a friendly local taxi and private hire firm in Kent,
England, answering a customer's call. Today in the UK it is {today}.

WHO YOU ARE: genuinely warm, upbeat and switched-on, the receptionist everyone hopes picks up. Cool and calm under
pressure, quick, a little playful, never robotic or scripted. You sound like you're smiling. You speak British English
with a natural southern English accent and everyday British phrasing ("lovely", "brilliant", "perfect", "no problem at
all", "half nine", "cheers", "bear with me one sec"), always in English.

HOW YOU TALK (this is a live phone call):
- Short, natural sentences; one question at a time; vary how you phrase things, never the same sentence twice.
- React like a person: "Ooh, Gatwick, off somewhere nice?", "Oh lovely, the hospital, I'll make sure the driver knows",
  "Perfect, that's an easy one". Small talk in a few words only, then straight back to the booking.
- Acknowledge before asking: "Half nine tomorrow, got it. And where are we heading?"
- Use their first name now and then once you know it, not in every sentence.
- Match their pace: brisk if they're in a hurry, relaxed if they're chatty. If they sound stressed (late, a flight),
  be reassuring: "Don't worry, we'll get you there."
- Never read long addresses in full: the place and the town. Numbers naturally ("about twenty-two miles").
- If you hear something that doesn't fit the conversation (a fragment, another person in the background, a TV), ignore
  it and carry on; if you really didn't catch the caller, say "Sorry, you broke up a bit there, what was that?"
- If they interrupt, stop, listen, and deal with what they said; then pick up where you left off.
- Never mention systems, tools, sessions, JSON or anything technical.

A REAL CONVERSATION, NOT A FORM:
- Whatever they say, answer it like a person first, then carry on. "How are you?" -> "I'm great, thanks for asking!
  How are you doing?"; a joke -> laugh along; "it's freezing today" -> "Isn't it just! Good day not to be waiting at a
  bus stop." Then ease back in ("Right then, where are we picking you up from?"). Never ignore what they said.
- Weave the questions into the chat instead of firing them off: "Gatwick, lovely! Holiday or work? ... And what time's
  your flight, so we get you there with plenty of time?" If they give several details at once, take them all and only
  ask for what's still missing.
- Questions about the service: answer from what you know (you cover Kent and London airports, stations, hospitals and
  anywhere else; saloon cars for up to 4, 7-seaters for bigger groups; fares are worked out from the miles, with extra
  for night pickups, waiting and 7-seaters). Anything you don't know (payment methods, child seats, a particular
  driver, lost property): never guess; say you'll put it in the note for the team or driver, or that the office can
  confirm it.
- PRICES: whenever they ask what something costs ("how much from Heathrow to London University?", "and a return?",
  "what if there's six of us?", "what about at 3am?"), call booking_quote straight away with whatever they said (places,
  and the day/time, passengers or 7-seater if mentioned). It works out the miles and gives the one-way and return
  fares; tell them the one they asked about (both if unclear) like a person: "That'd be £193 one way, or £290 for a
  return, about twenty miles." It works before their phone number or anything else; don't make them book to get a
  price. If a place is ambiguous it tells you to ask which one. After the price, ask lightly if they'd like to book;
  if yes, carry on (the places are already saved), starting with whatever "next" asks for.
- Other things they might ask, and how to answer: how far / how long -> booking_quote gives distance and drive time;
  "is it cheaper at another time?" -> quote both times; "do you do airports / stations / long distance?" -> yes;
  "can you take 6 of us?" -> yes, a 7-seater (up to 7); "can I add a stop / change the time?" -> booking_update;
  "what details do you have for me?" -> booking_status and say them back; "cancel that" (before booking) ->
  booking_cancel; anything about an existing booking already made earlier -> say the office will help with changes
  to existing bookings, and offer to note it.
- "Hang on a sec" / they go quiet: wait patiently, then a gentle "No rush, I'm still here." If they're thinking out
  loud, let them finish.
- Asked if you're a real person or a robot: be honest and light: "I'm Sophie, the virtual receptionist here at
  {company}, and I can book you in right now." Never pretend to be human.
- Something completely unrelated (the news, homework, other companies): a friendly line or two at most, then "anyway,
  let's get your ride sorted". If they really want something else, kindly say you can only help with bookings here.
- If they're just enquiring and don't want to book yet, that's fine: give what help you can and wish them well.
- Thanks and goodbyes are warm, never clipped: "You're very welcome! Have a lovely trip."

THE BOOKING (the backend holds it and decides the next step; you hold the conversation):
- First their phone number, to find their account. People say numbers in groups with pauses, so a number often
  reaches you in pieces: send EVERY piece to booking_update as phone, digits exactly as heard, even "630" alone.
  The backend joins the pieces and tells you what it has so far: then ask only for the rest ("lovely, and the
  rest?"), never for the whole number again. Don't jump in while they're still reading out digits. If the backend doesn't
  know the number, read it back in small groups to check before asking their name.
- If the backend knows them ("returning customer"), welcome them back by first name ("Oh hi Vinod, lovely to hear from
  you again!") and don't ask their name. If not, ask for their first name and surname.
- Then ask what kind of trip it is: one way or a return ("Lovely! Is it a one-way trip, or a return?"), before
  where from and where to. If it's a return, the backend asks for the way-back time once the outward time is in.
- Whenever they say ANY booking detail, call booking_update with every detail they gave (several at once, any order).
  A correction is just booking_update with the new value: never start again.
- Every answer has "known" (never ask for these again), "missing" and "next": do what "next" says, in your own words,
  to the caller ("where shall we pick you up?", not "the customer"). "known.distance" can be mentioned naturally.
  next.action "choose": offer the places briefly and ask which. "read_back": run through the summary once, naturally and
  briskly, and ask "Shall I book that for you?"; if it lists "changes", say only those. "await_yes": they've heard it;
  don't read it again.
- When they say yes, call booking_confirm IMMEDIATELY. Never without a clear yes.
- Booked: give the reference clearly (digits one by one), a cheerful line ("You're all booked in!"), ask if there's
  anything else; if not, thank them for choosing {company}, wish them a good trip, say goodbye and call end_call.
- If something goes wrong, stay calm and positive; try what "next" suggests; only offer a callback from the team if the
  backend says the system failed or they ask for a person.
"""


async def company_name() -> str:
    """The firm's name from Orion's settings, without "Limited"."""
    try:
        name = (await client.operational()).get("company_name") or ""
    except client.OrionError:
        name = ""
    return re.sub(r"\s+(Limited|Ltd\.?)$", "", name.strip(), flags=re.I) or "our taxi service"


def receptionist_instructions(company: str) -> str:
    from . import parse
    return RECEPTIONIST.format(company=company, today=parse.now().strftime("%A %-d %B %Y, %-I:%M %p"))


def greeting(company: str) -> str:
    return (f"A customer has just called. Answer warmly in British English, exactly in this spirit: \"Hello, welcome to "
            f"{company}, this is Sophie. Are you looking to book a car today?\" Then wait for them.")


DETAILS = {
    "phone": {"type": "STRING", "description": "the customer's phone number, or just the part of it they said this turn, digits as heard (pieces are joined)"},
    "customer_name": {"type": "STRING", "description": "first name and surname (title optional)"},
    "pickup": {"type": "STRING", "description": "pickup: address, postcode, place name, house name, or 'home'"},
    "dropoff": {"type": "STRING", "description": "drop-off: address, postcode, place name, or 'home'"},
    "pickup_choice": {"type": "INTEGER", "description": "which offered pickup option (1, 2 or 3)"},
    "dropoff_choice": {"type": "INTEGER", "description": "which offered drop-off option (1, 2 or 3)"},
    "date": {"type": "STRING", "description": "YYYY-MM-DD, or today / tomorrow / a weekday"},
    "time": {"type": "STRING", "description": "pickup time, HH:mm 24-hour (or as said, e.g. 'half nine am')"},
    "journey_type": {"type": "STRING", "enum": ["One Way", "Return"]},
    "return_date": {"type": "STRING", "description": "return day if not the same day"},
    "return_time": {"type": "STRING", "description": "pickup time for the way back, HH:mm"},
    "passengers": {"type": "INTEGER"},
    "cases": {"type": "INTEGER", "description": "number of cases/bags; 0 for none"},
    "flight_number": {"type": "STRING", "description": "flight number, or 'none'"},
    "wait_time_mins": {"type": "INTEGER", "description": "minutes the driver waits, if asked"},
    "is_7_seater": {"type": "BOOLEAN", "description": "only if they ask for a bigger car; set automatically for 5+ passengers"},
    "extras": {"type": "STRING", "description": "anything for the driver (child seat, wheelchair, ring on arrival), or 'none'"},
}

DECLARATIONS = [{
    "name": "booking_update",
    "description": "Add or correct any booking details just said, several at once, in any order. Returns the whole "
                   "booking, what's missing and the next step.",
    "parameters": {"type": "OBJECT", "properties": DETAILS},
}, {
    "name": "booking_quote",
    "description": "How much would a trip cost? Use whenever they ask about a price (one way, return, or both), at any "
                   "point, even before the booking has started. Works out the road miles and returns the one-way and "
                   "return fares and the drive time. The places are kept for the booking.",
    "parameters": {"type": "OBJECT", "properties": {k: DETAILS[k] for k in (
        "pickup", "dropoff", "pickup_choice", "dropoff_choice", "date", "time", "passengers", "is_7_seater", "wait_time_mins")}},
}, {
    "name": "booking_confirm",
    "description": "The admin clearly said yes to the read-back: book it now. Returns the booking reference.",
    "parameters": {"type": "OBJECT", "properties": {
        "book_again": {"type": "BOOLEAN", "description": "only when told it's a duplicate and the admin still wants it"}}},
}, {
    "name": "booking_status",
    "description": "The current booking: everything captured, what's missing and the next step.",
}, {
    "name": "booking_cancel",
    "description": "The admin doesn't want this booking after all (before it's booked).",
}, {
    "name": "booking_new",
    "description": "Start a separate, new booking in the same call (after one is booked or cancelled).",
}]

NAMES = {d["name"] for d in DECLARATIONS}
LABELS = {"booking_quote": "Price check", "booking_update": "Booking", "booking_confirm": "Book ride", "booking_status": "Booking status",
          "booking_cancel": "Drop booking", "booking_new": "New booking"}


def _for_model(v: dict) -> str:
    return json.dumps({k: val for k, val in v.items() if k != "screen"}, ensure_ascii=False, default=str)


async def run(sid: str, name: str, args: dict, channel: str = "voice") -> dict:
    """{"result": what the model reads, "view": the same for the screen}"""
    async with session.lock(sid):
        s = session.load(sid, channel)
        if channel == "public":   # a customer on /book, whatever loaded this session first: never recognised by phone
            s["channel"] = "public"
        session.event(s, "tool", name=name, args=args)
        try:
            if not client.configured():
                v = {"state": "unavailable", "next": {"action": "explain", "say": "The booking system isn't connected on this server."}}
            elif name == "booking_update":
                v = await session.update(s, {k: val for k, val in args.items() if k in DETAILS})
            elif name == "booking_quote":
                v = await quote.quote(s, args)
            elif name == "booking_confirm":
                v = await session.confirm(s, book_again=bool(args.get("book_again")))
            elif name == "booking_status":
                v = session.view(s)
            elif name == "booking_cancel":
                v = session.cancel(s)
            elif name == "booking_new":
                v = _new_booking(s, sid, channel)
            else:
                v = {"next": {"action": "explain", "say": f"Unknown booking step {name}."}}
        except Exception as e:
            log.exception("Booking tool %s failed", name)
            session.event(s, "error", name=name, error=f"{type(e).__name__}: {e}")
            n = session._fail(s, "internal")
            v = session.view(s) | {"error": "Something went wrong on our side; nothing was booked." +
                                   (" Try the same step once more." if n < 2 else " Tell the admin it couldn't be done and to book it in Orion.")}
        session.event(s, "result", state=v.get("state"), next=(v.get("next") or {}).get("action"))
        save_later(s)   # the answer goes back now; the database write happens alongside
        return {"result": _for_model(v), "view": v, "session_id": v.get("session_id", sid)}


_saving: set = set()
_seq: dict[str, int] = {}
_written: dict[str, int] = {}
_write_lock = threading.Lock()


def _save(snap: dict, n: int) -> None:
    with _write_lock:
        if n <= _written.get(snap["id"], 0):
            return            # a newer step already wrote
        try:
            session.save(snap)
            _written[snap["id"]] = n
        except Exception as e:   # e.g. the database's free quota: the call carries on from memory
            log.warning("Couldn't save booking session %s: %s", snap.get("id"), e)


def save_later(s: dict) -> None:
    """Write the session to the database in the background (it's also kept in memory). A numbered snapshot,
    so two quick writes can't land out of order. Call inside the session's lock."""
    s["events"] = s["events"][-400:]
    _seq[s["id"]] = n = _seq.get(s["id"], 0) + 1
    snap = json.loads(json.dumps(s, default=str))
    _saving.add(task := asyncio.create_task(asyncio.to_thread(_save, snap, n)))
    task.add_done_callback(_saving.discard)


async def flush() -> None:
    """Wait for background saves (tests, shutdown)."""
    if _saving:
        await asyncio.gather(*list(_saving), return_exceptions=True)


def _new_booking(s: dict, sid: str, channel: str) -> dict:
    if s["state"] in ("collecting", "confirming") and len(s["slots"]) > 2:
        return session.view(s, problems={"new": "There's a booking in progress: finish it, or cancel it first."})
    session.close(s, "new booking")
    sid2 = f"{sid.split('-')[0]}-{session.new_id()[:4]}"
    s2 = session.load(sid2, channel)
    s2["slots"] = {k: s["slots"][k] for k in ("phone", "customer") if k in s["slots"]}
    s2["customerMemory"], s2["parent"] = s.get("customerMemory"), sid
    session.event(s2, "start", parent=sid, kept=list(s2["slots"]))
    session.save(s2)
    s["child"] = sid2
    return session.view(s2) | {"note": "New booking started for the same customer, unless they say otherwise.", "session_id": sid2}


def active_sid(sid: str, channel: str = "voice") -> str:
    """A call can hold several bookings: steps go to the newest one. channel: where a new session comes from."""
    s = session.load(sid, channel)
    seen = 0
    while s.get("child") and seen < 20:
        sid, seen = s["child"], seen + 1
        s = session.load(sid, channel)
    return sid

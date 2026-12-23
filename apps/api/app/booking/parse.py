"""Turning what was said into clean values: dates, times, phone numbers, postcodes, numbers."""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ..config import get_settings
from ..timeutil import now_utc

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WORD_NUMBERS = {"no": 0, "none": 0, "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
# a full UK postcode, e.g. TN30 7AA, ME14 1AA, SW1A 1AA
POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)
JOURNEYS = {"one way": "One Way", "oneway": "One Way", "single": "One Way", "one-way": "One Way",
            "single journey": "One Way", "one way trip": "One Way", "just one way": "One Way",
            "return": "Return", "return trip": "Return", "round trip": "Return", "both ways": "Return", "two way": "Return",
            "two-way": "Return", "there and back again": "Return", "roundtrip": "Return", "there and back": "Return"}


class ParseError(ValueError):
    """The value couldn't be understood. The message is a short question to ask."""


def tz() -> ZoneInfo:
    return ZoneInfo(get_settings().booking_timezone)


def now() -> datetime:
    return now_utc().astimezone(tz())


def day(text: str | None) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    today = now().date()
    if t in ("today", "now", "asap", "tonight", "this evening", "this afternoon", "this morning"):
        return today.isoformat()
    if t in ("tomorrow", "tomorrow morning", "tomorrow evening", "tomorrow afternoon"):
        return (today + timedelta(days=1)).isoformat()
    try:
        return date.fromisoformat(t).isoformat()
    except ValueError:
        pass
    m = re.fullmatch(r"(?:this |next |on )?(" + "|".join(WEEKDAYS) + r")", t)
    if m:
        # the coming one: "Friday" or "next Friday" on a Monday is in 4 days, as most callers mean
        ahead = (WEEKDAYS.index(m[1]) - today.weekday()) % 7 or 7
        return (today + timedelta(days=ahead)).isoformat()
    raise ParseError("Which day is that for?")


def clock(text: str | None) -> str:
    t = (text or "").strip().lower().replace(".", ":")
    if t in ("now", "asap", "as soon as possible", "straight away"):
        return (now() + timedelta(minutes=20)).strftime("%H:%M")
    if t in ("noon", "midday"):
        return "12:00"
    if t == "midnight":
        return "00:00"
    m = re.fullmatch(r"half (?:past )?(\d{1,2})\s*(am|pm)?", t)
    if m:
        t = f"{m[1]}:30 {m[2] or ''}".strip()
    m = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?\s*(am|pm|a\.m|p\.m)?", t)
    if not m:
        raise ParseError("What time should the pickup be?")
    h, mins, ampm = int(m[1]), int(m[2] or 0), (m[3] or "").replace(".", "")
    if ampm == "pm" and h < 12:
        h += 12
    if ampm == "am" and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= mins < 60):
        raise ParseError("That isn't a time of day. What time should the pickup be?")
    return f"{h:02d}:{mins:02d}"


def when(d: str, t: str) -> datetime:
    return datetime.fromisoformat(f"{d}T{t}").replace(tzinfo=tz())


def spoken_when(d: str, t: str) -> str:
    w, today = when(d, t), now().date()
    name = "today" if w.date() == today else "tomorrow" if w.date() == today + timedelta(days=1) \
        else w.strftime("%A %-d %B")
    return f"{name} at {w.strftime('%-I:%M %p').replace(':00 ', ' ')}"


DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "nought": "0", "one": "1", "two": "2", "three": "3", "four": "4",
               "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def digits(text: str | None) -> str:
    """The digits in a spoken or typed number: "o seven seven double nine, 123" -> "0779912 3" without the space.
    Handles digit words, oh/nought, double and triple; a leading + is kept; any other words are ignored."""
    t = (text or "").lower().replace("-", " ")
    out, times = "+" if t.strip().startswith("+") else "", 1
    for tok in re.findall(r"[a-z]+|\d+", t):
        if tok in ("double", "triple"):
            times = 2 if tok == "double" else 3
            continue
        d = DIGIT_WORDS.get(tok) or (tok if tok.isdigit() else None)
        if d is None:
            continue
        out += d[0] * times + d[1:]   # "double 77" style: repeat only the first digit
        times = 1
    return out


def join_digits(sofar: str, piece: str) -> str:
    """Join the next piece of a number said in parts. A piece that starts the number again replaces it;
    a piece that repeats the end of what we have (caller re-said the last few digits) overlaps rather than doubles."""
    if not sofar:
        return piece
    if len(piece) >= 4 and piece[:3] == sofar.lstrip("+")[:3]:
        return piece if len(piece) >= len(sofar) else sofar
    for k in range(min(len(sofar), len(piece)), 2, -1):
        if sofar.endswith(piece[:k]):
            return sofar + piece[k:]
    return sofar + piece


def phone(text: str | None) -> str:
    """A UK number in the national form Orion stores (07…, 01…); other countries keep +code."""
    raw = digits(text)
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    if raw.startswith("+44"):
        raw = "0" + raw[3:].lstrip("0")
    elif raw.startswith("44") and len(raw) == 12:
        raw = "0" + raw[2:]
    n = len(re.sub(r"\D", "", raw))
    if n < 10 or n > 13:
        raise ParseError("Could you give me the full phone number?")
    return raw


def spoken_phone(p: str) -> str:
    d = re.sub(r"\D", "", p)
    return " ".join([d[:5], d[5:8], d[8:]]) if len(d) == 11 else " ".join(d[i:i + 3] for i in range(0, len(d), 3))


def count(value: object, what: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ParseError(f"How many {what}?")
    if isinstance(value, (int, float)):
        n = int(value)
    else:
        t = str(value or "").strip().lower()
        n = WORD_NUMBERS.get(t, int(t) if t.isdigit() else -1)
    if not low <= n <= high:
        raise ParseError(f"How many {what}?" if n < 0 else f"I can take {low} to {high} {what} in one booking.")
    return n


def journey(text: str | None) -> str:
    t = (text or "").strip().lower()
    if t not in JOURNEYS:
        raise ParseError("Is it one way or a return?")
    return JOURNEYS[t]


def postcode(text: str) -> str | None:
    m = POSTCODE.search(text or "")
    return f"{m[1].upper()} {m[2].upper()}" if m else None

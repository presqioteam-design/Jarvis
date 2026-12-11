"""
The countries Jarvis finds and emails businesses in, and each business's local time.

Every business saved from now on carries `country` (ISO code) and `tz` (IANA time zone, worked
out from where it is). Emails go out only inside the sending hours of the business's own local
time, so a business in Texas is emailed in Texas's morning, not India's.

Businesses saved before countries existed have neither field: they are in India.
"""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from ..timeutil import now_utc

MARKETS = {
    "US": "United States",
    "CA": "Canada",
    "GB": "United Kingdom",
    "AU": "Australia",
    "IN": "India",
}
ABROAD = ["US", "CA", "GB", "AU"]
DEFAULT_COUNTRIES = ABROAD
# Jarvis searches and emails only abroad now. India stays in MARKETS only to read the businesses saved
# before (their time zone, phone format); it can't be searched or switched on.
SEARCHABLE = ABROAD
LEGACY = "IN"   # businesses saved without a country
LEGACY_TZ = "Asia/Kolkata"

# every time zone a business in each country can get from tz_name()
ZONES = {
    "US": ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles",
           "America/Anchorage", "Pacific/Honolulu"],
    "CA": ["America/St_Johns", "America/Halifax", "America/Toronto", "America/Winnipeg", "America/Regina",
           "America/Edmonton", "America/Vancouver"],
    "GB": ["Europe/London"],
    "AU": ["Australia/Perth", "Australia/Darwin", "Australia/Adelaide", "Australia/Brisbane", "Australia/Sydney"],
    "IN": [LEGACY_TZ],
}
PHONE_CODES = {"US": "1", "CA": "1", "GB": "44", "AU": "61", "IN": "91"}


def tz_name(country: str, lat: float | None, lon: float | None) -> str:
    """The time zone of a place, from its country and position (close enough to pick sending hours)."""
    if country not in ZONES:
        return LEGACY_TZ
    if len(ZONES[country]) == 1 or lat is None or lon is None:
        return ZONES[country][0] if country != "US" else "America/New_York"
    if country == "US":
        if lat < 23 and lon < -150:
            return "Pacific/Honolulu"
        if lat > 51 and lon < -129:
            return "America/Anchorage"
        if 30.2 < lat < 35 and -88.5 < lon < -85:   # Alabama and the Florida panhandle's west are Central
            return "America/Chicago"
        if lon > -86.5:   # the Eastern states, Michigan and most of Indiana (Chicago, at -87.6, is Central)
            return "America/New_York"
        if lon > -102:
            return "America/Chicago"
        if 31 < lat < 37 and -114.8 < lon < -109:      # Arizona keeps standard time all year
            return "America/Phoenix"
        if lon > -114.5 or (lon > -117 and lat > 42):   # the Mountain states, Idaho's south
            return "America/Denver"
        return "America/Los_Angeles"
    if country == "CA":
        if lon > -59.5:
            return "America/St_Johns"
        if lon > -67.5:
            return "America/Halifax"
        if lon > -90:
            return "America/Toronto"
        if lon > -102:
            return "America/Winnipeg"
        if lon > -110:
            return "America/Regina"
        if lon > -120:
            return "America/Edmonton"
        return "America/Vancouver"
    # Australia
    if lon < 129:
        return "Australia/Perth"
    if lon < 138 and lat > -26:
        return "Australia/Darwin"
    if lon < 141:
        return "Australia/Adelaide"
    if lat > -28.2:
        return "Australia/Brisbane"   # Queensland keeps standard time all year
    return "Australia/Sydney"


def tz_of(row: dict) -> str:
    return row.get("tz") or LEGACY_TZ


def country_of(row: dict) -> str:
    return row.get("country") or LEGACY


def local_now(tz: str, now: datetime | None = None) -> datetime:
    return (now or now_utc()).astimezone(ZoneInfo(tz))


def in_hours(tz: str, cfg: dict, now: datetime | None = None) -> bool:
    """Is it sending time where the business is? cfg: {"from", "until", "days"} in local time."""
    local = local_now(tz, now)
    return local.weekday() in cfg["days"] and cfg["from"] <= local.strftime("%H:%M") <= cfg["until"]


def open_zones(countries: list[str], cfg: dict, now: datetime | None = None) -> list[str]:
    """The time zones of these countries where it's sending time right now."""
    return [z for c in countries for z in ZONES.get(c, []) if in_hours(z, cfg, now)]


def wanted(row: dict, countries: list[str], cfg: dict, now: datetime | None = None) -> bool:
    """A business in one of these countries, at a moment inside its sending hours."""
    return country_of(row) in countries and in_hours(tz_of(row), cfg, now)


def clean_phone(raw: str, country: str = LEGACY) -> str:
    """The first number in `raw`, in international form (+1…, +44…, +61…, +91…)."""
    first = re.split(r"[;,/]", raw or "")[0].strip()
    digits = re.sub(r"\D", "", first)
    if not digits:
        return ""
    if first.startswith("+") or first.startswith("00"):
        return f"+{digits.removeprefix('00')}"
    code = PHONE_CODES.get(country, PHONE_CODES[LEGACY])
    if code == "1":
        if len(digits) == 10:
            return f"+1{digits}"
        if len(digits) == 11 and digits.startswith("1"):
            return f"+{digits}"
    elif code == "91":
        if len(digits) == 10:
            return f"+91{digits}"
        if len(digits) == 12 and digits.startswith("91"):
            return f"+{digits}"
        if len(digits) == 11 and digits.startswith("0"):
            return f"+91{digits[1:]}"
    else:   # UK and Australia write national numbers with a leading 0
        if digits.startswith("0"):
            return f"+{code}{digits[1:]}"
        if digits.startswith(code):
            return f"+{digits}"
    return f"+{digits}"


def check_countries(countries: list[str]) -> list[str]:
    """Validate a saved list; raises ValueError with a sentence for the page."""
    out = [c for c in SEARCHABLE if c in set(countries or [])]
    if not out:
        raise ValueError("Pick at least one country.")
    return out


def names(countries: list[str]) -> str:
    short = {"US": "USA", "CA": "Canada", "GB": "UK", "AU": "Australia", "IN": "India"}
    return ", ".join(short[c] for c in countries if c in short)


def options() -> list[dict]:
    return [{"code": c, "name": MARKETS[c]} for c in SEARCHABLE]

"""
Where businesses come from: TomTom (main) and OpenStreetMap (backup), one category at a time.
Each source returns plain dicts with the Lead fields it knows about.
"""

import asyncio
import logging
import re

import httpx

from ..config import get_settings
from . import categories, markets, usage
from .categories import Category

log = logging.getLogger(__name__)

TOMTOM = "https://api.tomtom.com/search/2"
OVERPASS = ["https://maps.mail.ru/osm/tools/overpass/api/interpreter", "https://overpass-api.de/api/interpreter",
            "https://overpass.private.coffee/api/interpreter"]


async def geocode(place: str, countries: list[str] | None = None) -> dict:
    """'Austin, Texas' or 'Manchester, UK' -> {label, city, country, lat, lon, box}, searched in the
    countries Jarvis works in (the USA, Canada, the UK, Australia). Raises ValueError if not found."""
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(
            f"{TOMTOM}/geocode/{place}.json",
            params={"key": get_settings().tomtom_api_key, "countrySet": ",".join(countries or markets.SEARCHABLE), "limit": 1},
        )
        if r.status_code in (403, 429):
            raise _refusal(r)
        r.raise_for_status()
        results = r.json().get("results", [])
    if not results:
        raise ValueError(f"Couldn't find '{place}' on the map")
    top = results[0]
    bb = top.get("boundingBox") or top["viewport"]
    country = top["address"].get("countryCode", "")
    if country not in markets.SEARCHABLE:
        raise ValueError(f"'{place}' is outside the countries Jarvis searches ({markets.names(markets.SEARCHABLE)})")
    return {
        "label": top["address"]["freeformAddress"] + ("" if country == "IN" else f", {top['address'].get('country', country)}"),
        "country": country,
        "city": top["address"].get("municipality") or place.split(",")[-1].strip(),
        "lat": top["position"]["lat"],
        "lon": top["position"]["lon"],
        "box": {"n": bb["topLeftPoint"]["lat"], "w": bb["topLeftPoint"]["lon"], "s": bb["btmRightPoint"]["lat"], "e": bb["btmRightPoint"]["lon"]},
    }


class TomTomLimit(Exception):
    """No TomTom search now. `out_of_credits`: waiting won't help today, so carry on with OpenStreetMap
    alone: either TomTom has no credits left, or (`budget`) today's share of the month's free searches
    is used. Otherwise a rate limit: pause and try again later."""

    def __init__(self, reason: str = "", out_of_credits: bool = False, budget: bool = False):
        super().__init__(reason or "TomTom refused (too many searches)")
        self.reason, self.out_of_credits, self.budget = reason, out_of_credits or budget, budget


def _refusal(r: httpx.Response) -> TomTomLimit:
    try:
        err = r.json().get("detailedError") or {}
    except ValueError:
        err = {}
    code, message = err.get("code", ""), err.get("message", "")
    credits = code == "InsufficientFunds" or "credit" in message.lower()
    if credits:
        usage.mark_month_used_up()
    reason = ("TomTom account is out of search credits" if credits
              else f"TomTom refused ({r.status_code}{': ' + message if message else ''})")
    return TomTomLimit(reason, out_of_credits=credits)


# TomTom's free plan also limits searches per second. From the server (close to TomTom) back-to-back
# searches went out fast enough to be refused, and one refusal stopped a whole explorer area.
MIN_GAP_S = 0.3                      # at most ~3 searches a second, from anywhere in the app
RETRY_WAITS_S = (2, 5, 15)           # "too many requests": wait and try again, then give up
_last_search = 0.0
_pace = asyncio.Lock()


async def _tomtom_get(client: httpx.AsyncClient, url: str, params: dict) -> httpx.Response:
    """One TomTom search, paced, retried when TomTom says "too many" (429). Raises TomTomLimit
    if it keeps refusing (or 403: the daily allowance or the key)."""
    global _last_search
    if usage.map_searches_left_today() <= 0:
        raise TomTomLimit("today's share of TomTom's monthly free searches is used", budget=True)
    for wait in (*RETRY_WAITS_S, None):
        async with _pace:
            gap = MIN_GAP_S - (asyncio.get_running_loop().time() - _last_search)
            if gap > 0:
                await asyncio.sleep(gap)
            _last_search = asyncio.get_running_loop().time()
        r = await client.get(url, params=params)
        usage.count_map_searches(1)
        if r.status_code == 429 and wait is not None:
            log.warning("TomTom says too many searches; waiting %ss", wait)
            await asyncio.sleep(wait)
            continue
        if r.status_code in (403, 429):
            raise _refusal(r)
        r.raise_for_status()
        return r
    raise TomTomLimit()


async def tomtom_box(client: httpx.AsyncClient, box: dict, cat: Category, country: str = markets.LEGACY) -> tuple[list[dict], bool]:
    """One category inside one box -> (places, full). TomTom caps a search at 100 results,
    so `full` (any search came back with 100) means: split the box."""
    params = {"key": get_settings().tomtom_api_key, "countrySet": country, "limit": 100,
              "topLeft": f"{box['n']},{box['w']}", "btmRight": f"{box['s']},{box['e']}"}
    out, full = {}, False
    for word, ids in cat.tomtom:
        if ids:
            r = await _tomtom_get(client, f"{TOMTOM}/categorySearch/{word}.json", {**params, "categorySet": ids})
        else:   # no TomTom category for it: search by name inside the box
            r = await _tomtom_get(client, f"{TOMTOM}/poiSearch/{word}.json", params)
        results = r.json().get("results", [])
        full = full or len(results) >= 100
        for x in results:
            poi, addr = x.get("poi", {}), x.get("address", {})
            name = poi.get("name", "").strip()
            if cat.name_must and not re.search(cat.name_must, name, re.I):
                continue
            out[f"tomtom_{x['id']}"] = {
                "id": f"tomtom_{x['id']}",
                "source": "tomtom",
                "name": name,
                "address": addr.get("freeformAddress", ""),
                "area": addr.get("municipalitySubdivision") or addr.get("municipalitySecondarySubdivision") or addr.get("municipality") or "",
                "lat": x["position"]["lat"],
                "lon": x["position"]["lon"],
                "phone": clean_phone(poi.get("phone", ""), country),
                "website": clean_url(poi.get("url", "")),
                "emails": [],
                "category": cat.key,
                "country": country,
                # a chain (TomTom names its brand), or a hospital rather than a clinic: not a small business
                "chain": bool(poi.get("brands")),
                "big": word == "hospital",
            }
    return list(out.values()), full


OSM_BUDGET_S = 150   # public Overpass servers are often busy: give up after this


async def osm_places(box: dict, cats: list[Category], country: str = markets.LEGACY) -> list[dict]:
    """Named places of these categories from OpenStreetMap (one query for all). Failures return []."""
    rules = [(k, rx) for c in cats for k, rx in c.osm]
    if not rules:
        return []
    bbox = f"({box['s']},{box['w']},{box['n']},{box['e']})"
    query = "[out:json][timeout:90];(" + "".join(f'nwr["{k}"~"{rx}"]["name"]{bbox};' for k, rx in rules) + ");out center tags;"
    task = asyncio.ensure_future(_overpass(query))
    done, _ = await asyncio.wait({task}, timeout=OSM_BUDGET_S)   # walk away from a stuck server at once
    if task not in done or task.exception():
        task.cancel()
        log.warning("OpenStreetMap unavailable; using the map search only")
        return []

    out = []
    for e in task.result():
        tags = e.get("tags", {})
        name = tags.get("name", "").strip()
        cat = categories.from_osm_tags(tags, cats)
        if not name or not cat:
            continue
        pos = e.get("center") or e
        email = tags.get("email") or tags.get("contact:email") or ""
        address = ", ".join(p for p in (tags.get("addr:housenumber"), tags.get("addr:street"), tags.get("addr:suburb"), tags.get("addr:city")) if p)
        out.append({
            "id": f"osm_{e['type']}{e['id']}",
            "source": "osm",
            "name": name,
            "address": address,
            "area": tags.get("addr:suburb", ""),
            "lat": pos["lat"],
            "lon": pos["lon"],
            "phone": clean_phone(tags.get("phone") or tags.get("contact:phone") or "", country),
            "website": clean_url(tags.get("website") or tags.get("contact:website") or ""),
            "emails": [m.strip().lower() for m in re.split(r"[;,]", email) if "@" in m][:3],
            "category": cat.key,
            "country": country,
            # OpenStreetMap marks chain branches with their brand; hospitals and universities are institutions
            "chain": bool(tags.get("brand") or tags.get("brand:wikidata") or tags.get("operator:wikidata")),
            "big": tags.get("amenity") in ("hospital", "university") or tags.get("healthcare") == "hospital",
        })
    return out


async def _overpass(query: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=100, headers={"User-Agent": "presqio-jarvis/0.1"}) as client:
        for url in OVERPASS:
            try:
                r = await client.post(url, data={"data": query})
                if r.status_code == 200:
                    return r.json()["elements"]
            except (httpx.HTTPError, ValueError) as e:
                log.warning("Overpass %s failed: %s", url, type(e).__name__)
    raise RuntimeError("OpenStreetMap servers are busy")


def clean_phone(raw: str, country: str = markets.LEGACY) -> str:
    """Keep the first number, in international form for the business's country."""
    return markets.clean_phone(raw, country)


def clean_url(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    return raw if raw.startswith(("http://", "https://")) else f"http://{raw}"


async def note_out_of_credits(e: "TomTomLimit | None" = None) -> None:
    """Tell the admin once a day that TomTom has no credits and searches use OpenStreetMap alone.
    Today's share of the monthly searches running out is routine: no message for that."""
    if e is not None and e.budget:
        return
    from ..firebase import col
    from ..timeutil import now_local
    from . import telegram
    ref, today = col("settings").document("main"), now_local().date().isoformat()
    if (ref.get().to_dict() or {}).get("tomtomNoCreditsOn") == today:
        return
    ref.set({"tomtomNoCreditsOn": today}, merge=True)
    await telegram.send("🗺 TomTom says the account is out of search credits, so business searches and the night "
                        "explorer are using OpenStreetMap alone for now (fewer businesses, but still free). "
                        "Add credits or a plan at developer.tomtom.com to get TomTom back; nothing else needs changing.")

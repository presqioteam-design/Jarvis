"""
Understanding an address as people say it, in the UK.

  "TN30 7AA"                        postcode  -> postcodes.io (free, official data)
  "Rose Cottage, Rolvenden TN17 4XX" house name + postcode: the postcode places it, the name goes to the driver
  "Tesco Tenterden", "the hospital" landmarks and businesses -> Google Places text search, near the depot
  "12 High Street, Tenterden"       street addresses -> Google Places / Geocoding
  "High Street"                     only a street -> asks just for the number or name, keeps the rest
  "home", "same as last time"       addresses this customer used before (saved per phone number)

resolve() never asks for the whole address again: it says what is missing ("need") or offers the
two or three places it could be ("choose").
"""

import difflib
import logging
import math
import re

import httpx

from . import geo, parse

log = logging.getLogger(__name__)

PLACES = "https://places.googleapis.com/v1/places:searchText"
POSTCODES = "https://api.postcodes.io/postcodes/"
FIELDS = "places.displayName,places.formattedAddress,places.location,places.types,places.addressComponents"
BIAS_METRES = 50000          # look near the depot first
MAX_KM_FROM_DEPOT = 400      # a UK taxi firm: anything further is a wrong match
SAME_PLACE_KM = 1.5
ADDRESS_TYPES = {"street_address", "premise", "subpremise"}
AREA_TYPES = {"locality", "postal_town", "administrative_area_level_1", "administrative_area_level_2",
              "administrative_area_level_3", "sublocality", "neighborhood", "postal_code", "postal_code_prefix", "country"}
SAVED_WORDS = {"home", "my home", "their home", "the house", "house", "usual", "the usual", "same as last time",
               "same place", "same address", "my address", "home address"}


def _km(a: dict, b: dict) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a["lat"], a["lng"], b["lat"], b["lng"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def _place(label: str, lat: float, lng: float, precision: str, said: str, types: list[str] | None = None,
           pc: str | None = None, source: str = "google") -> dict:
    types = types or []
    return {"label": label, "lat": lat, "lng": lng, "precision": precision, "said": said, "source": source,
            "postcode": pc or parse.postcode(label), "types": types[:6],
            "airport": "airport" in types or bool(re.search(r"\bairport\b|\bterminal\b", label + " " + said, re.I))}


# ── sources ─────────────────────────────────────────────────────────────────

async def _postcode(pc: str) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(POSTCODES + pc.replace(" ", ""))
        if r.status_code == 200:
            res = r.json()["result"]
            return {"lat": res["latitude"], "lng": res["longitude"], "town": res.get("admin_ward") or res.get("admin_district")}
    except httpx.HTTPError as e:
        log.warning("postcodes.io failed for %s: %s", pc, e)
    return None


async def _places(text: str, near: dict | None) -> list[dict]:
    key = geo._key()
    if not key:
        return []
    body = {"textQuery": text, "regionCode": "GB", "maxResultCount": 4, "languageCode": "en-GB"}
    if near:
        body["locationBias"] = {"circle": {"center": {"latitude": near["lat"], "longitude": near["lng"]}, "radius": BIAS_METRES}}
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            r = await client.post(PLACES, json=body, headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELDS})
            r.raise_for_status()
            rows = r.json().get("places") or []
    except httpx.HTTPError as e:
        log.warning("Places search failed for %r: %s", text, e)
        return []
    out = []
    for p in rows:
        comps = p.get("addressComponents") or []
        if any("country" in c.get("types", []) and c.get("shortText") not in ("GB", "UK") for c in comps):
            continue   # only UK places
        pc = next((c.get("longText") for c in comps if "postal_code" in c.get("types", [])), None)
        name = (p.get("displayName") or {}).get("text", "")
        addr = p.get("formattedAddress", "")
        label = addr if not name or name in addr else f"{name}, {addr}"
        types = p.get("types", [])
        precision = "address" if ADDRESS_TYPES & set(types) else "area" if AREA_TYPES & set(types) or types == ["route"] \
            else "street" if "route" in types else "place"
        loc = p["location"]
        out.append(_place(label, loc["latitude"], loc["longitude"], precision, text, types, pc))
    if near:
        out = [p for p in out if _km(p, near) <= MAX_KM_FROM_DEPOT]
    return out


# ── the decision ────────────────────────────────────────────────────────────

def saved_match(said: str, saved: list[dict]) -> dict | None:
    """An address this customer used before, by "home" or by how it was said last time."""
    if not saved:
        return None
    s = said.strip().lower()
    if s in SAVED_WORDS:
        homes = [p for p in saved if p.get("kind") == "home"] or sorted(saved, key=lambda p: -p.get("uses", 1))
        return homes[0]
    best = max(saved, key=lambda p: max(difflib.SequenceMatcher(None, s, (p.get("said") or "").lower()).ratio(),
                                        difflib.SequenceMatcher(None, s, p["label"].lower()).ratio()))
    score = max(difflib.SequenceMatcher(None, s, (best.get("said") or "").lower()).ratio(),
                difflib.SequenceMatcher(None, s, best["label"].lower()).ratio())
    return best if score >= 0.85 else None


async def resolve(said: str, near: dict | None = None, saved: list[dict] | None = None) -> dict:
    """{"status": "ok", "place"} | {"status": "choose", "options"} | {"status": "need", "need", "partial"}
    | {"status": "not_found", "need"}"""
    said = (said or "").strip()
    if not said:
        return {"status": "need", "need": "the address"}
    if (hit := saved_match(said, saved or [])):
        return {"status": "ok", "place": hit | {"said": said, "source": "saved"}}
    if said.lower() in SAVED_WORDS:
        return {"status": "need", "need": "the full address (I don't have one saved for them yet)"}

    pc = parse.postcode(said)
    pc_loc = await _postcode(pc) if pc else None
    if pc and not pc_loc:
        return {"status": "need", "need": f"the postcode again (“{pc}” isn't a postcode I can find)"}

    if pc and not POSTCODE_STRIP.sub("", said).strip(" ,"):
        # only a postcode: that's a street or two, so just the house number or name is missing
        town = pc_loc.get("town")
        return {"status": "need", "need": "the house number or name",
                "partial": _place(f"{pc}{', ' + town if town else ''}", pc_loc["lat"], pc_loc["lng"], "postcode", said,
                                  pc=pc, source="postcode")}

    found = await _places(said, near)
    num = re.match(r"\s*(\d+[a-z]?)\b", said, re.I)
    if num and found:
        # "14 High Street" must not become "76 High Street": a match has to carry the number said
        has = [p for p in found if re.search(rf"\b{re.escape(num[1])}\b", p["label"], re.I)]
        found = has if has or not pc else []
    if pc:
        same_pc = [p for p in found if (p.get("postcode") or "").replace(" ", "") == pc.replace(" ", "")]
        if same_pc:
            found = same_pc
        else:
            # rural and house names: the postcode is where the car goes; the words go to the driver
            words = POSTCODE_STRIP.sub("", said).strip(" ,")
            return {"status": "ok", "place": _place(f"{words}, {pc}" if words else pc, pc_loc["lat"], pc_loc["lng"],
                                                    "address" if words else "postcode", said, pc=pc, source="postcode")}

    if not found:
        try:
            g = await geo.locate(said)
            found = [_place(g["label"], g["lat"], g["lng"], "area" if g.get("rough") else "address", said, source=g["source"])]
        except geo.GeoError:
            return {"status": "not_found", "need": "a postcode, or the town and street"}

    top = found[0]
    distinct = [top] + [p for p in found[1:] if _km(p, top) > SAME_PLACE_KM]
    exact = difflib.SequenceMatcher(None, said.lower(), top["label"].lower()[:len(said) + 10]).ratio() > 0.8
    if len(distinct) > 1 and not exact and top["precision"] in ("place", "area"):
        return {"status": "choose", "options": distinct[:3]}
    if top["precision"] == "area" and not pc:
        return {"status": "need", "need": "the street and house number or name, or the postcode", "partial": top}
    if top["precision"] == "street":
        return {"status": "need", "need": "the house number or name", "partial": top}
    return {"status": "ok", "place": top}


POSTCODE_STRIP = re.compile(parse.POSTCODE.pattern, re.I)

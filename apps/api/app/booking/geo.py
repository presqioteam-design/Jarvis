"""
Addresses to coordinates, and driving miles and minutes between them.

Google Maps first (GOOGLE_MAPS_SERVER_API_KEY: Geocoding API and Routes API), which knows UK
addresses and postcodes well and predicts traffic at the pickup time. If the key isn't set or
Google fails, OpenStreetMap's free services (Nominatim and OSRM) take over.
"""

import asyncio
import logging
from datetime import datetime, timezone

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

GOOGLE_GEOCODE = "https://maps.googleapis.com/maps/api/geocode/json"
GOOGLE_ROUTES = "https://routes.googleapis.com/directions/v2:computeRoutes"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
OSRM = "https://router.project-osrm.org/route/v1/driving"
HEADERS = {"User-Agent": "presqio-jarvis/0.1 (booking engine)"}
METRES_PER_MILE = 1609.344

_places: dict[str, dict] = {}
_nominatim_lock = asyncio.Lock()   # Nominatim asks for at most one request a second


class GeoError(Exception):
    """An address couldn't be found or a route worked out. The message is a sentence Jarvis can say."""


def _key() -> str:
    return get_settings().google_maps_server_api_key.strip()


def _not_found(address: str) -> GeoError:
    return GeoError(f"I couldn't find “{address}” on the map. Could you give a street, town or postcode?")


# ── addresses ───────────────────────────────────────────────────────────────

async def locate(address: str, country: str = "gb") -> dict:
    """{"lat", "lng", "label", "source"} for an address, place or postcode."""
    key = f"{country}:{address.strip().lower()}"
    if key in _places:
        return _places[key]
    place = None
    if _key():
        try:
            place = await _google_locate(address, country)
        except GeoError:
            raise   # Google answered and found nothing: OpenStreetMap won't do better
        except Exception as e:
            log.warning("Google geocoding failed, using OpenStreetMap: %s", e)
    if place is None:
        place = await _osm_locate(address, country)
    _places[key] = place
    return place


async def _google_locate(address: str, country: str) -> dict:
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(GOOGLE_GEOCODE, params={"address": address, "region": country,
                                                     "components": f"country:{country.upper()}", "key": _key()})
        r.raise_for_status()
        data = r.json()
    if data.get("status") == "ZERO_RESULTS":
        raise _not_found(address)
    if data.get("status") != "OK":
        raise RuntimeError(f"{data.get('status')}: {data.get('error_message', '')}")
    best = data["results"][0]
    loc = best["geometry"]["location"]
    return {"lat": loc["lat"], "lng": loc["lng"], "label": best.get("formatted_address", address), "source": "google",
            # a whole town or postcode area rather than a building: worth asking for more
            "rough": best.get("geometry", {}).get("location_type") == "APPROXIMATE"}


async def _osm_locate(address: str, country: str) -> dict:
    async with _nominatim_lock:
        try:
            async with httpx.AsyncClient(timeout=15, headers=HEADERS) as client:
                r = await client.get(NOMINATIM, params={"q": address, "format": "jsonv2", "limit": 1, "countrycodes": country})
                r.raise_for_status()
                rows = r.json()
        except httpx.HTTPError as e:
            log.warning("Geocoding %r failed: %s", address, e)
            raise GeoError("I couldn't look up addresses just now.") from e
        finally:
            await asyncio.sleep(1)
    if not rows:
        raise _not_found(address)
    return {"lat": float(rows[0]["lat"]), "lng": float(rows[0]["lon"]), "label": rows[0].get("display_name", address),
            "source": "osm", "rough": False}


# ── driving ─────────────────────────────────────────────────────────────────

async def drive(a: dict, b: dict, depart: datetime | None = None) -> dict:
    """{"miles", "minutes"} by road from a to b (each {"lat", "lng"}). With `depart`, Google allows for
    the traffic expected then."""
    if _key():
        try:
            return await _google_drive(a, b, depart)
        except Exception as e:
            log.warning("Google routing failed, using OSRM: %s", e)
    return await _osm_drive(a, b)


def _waypoint(p: dict) -> dict:
    return {"location": {"latLng": {"latitude": p["lat"], "longitude": p["lng"]}}}


async def _google_drive(a: dict, b: dict, depart: datetime | None) -> dict:
    body = {"origin": _waypoint(a), "destination": _waypoint(b), "travelMode": "DRIVE", "units": "IMPERIAL"}
    if depart and depart > datetime.now(timezone.utc):
        body |= {"routingPreference": "TRAFFIC_AWARE", "departureTime": depart.astimezone(timezone.utc).isoformat()}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(GOOGLE_ROUTES, json=body, headers={
            "X-Goog-Api-Key": _key(), "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.polyline.encodedPolyline"})
        r.raise_for_status()
        routes = r.json().get("routes") or []
    if not routes:
        raise GeoError("I couldn't find a driving route between those two places.")
    meters = routes[0].get("distanceMeters", 0)
    seconds = int(str(routes[0].get("duration", "0s")).rstrip("s") or 0)
    path = _thin(_decode((routes[0].get("polyline") or {}).get("encodedPolyline", "")))
    return {"miles": round(meters / METRES_PER_MILE, 1), "minutes": max(1, round(seconds / 60)), "path": path}


def _decode(encoded: str) -> list[dict]:
    """Google's encoded polyline -> [{"lat", "lng"}]."""
    points, i, lat, lng = [], 0, 0, 0
    while i < len(encoded):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(encoded[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lng += delta
        points.append({"lat": lat / 1e5, "lng": lng / 1e5})
    return points


def _thin(points: list[dict], keep: int = 160) -> list[dict]:
    """Enough points to draw the route on a small map."""
    if len(points) <= keep:
        return points
    step = len(points) / keep
    return [points[int(k * step)] for k in range(keep)] + [points[-1]]


async def _osm_drive(a: dict, b: dict) -> dict:
    url = f"{OSRM}/{a['lng']},{a['lat']};{b['lng']},{b['lat']}"
    try:
        async with httpx.AsyncClient(timeout=15, headers=HEADERS) as client:
            r = await client.get(url, params={"overview": "simplified", "geometries": "geojson"})
            r.raise_for_status()
            data = r.json()
    except httpx.HTTPError as e:
        log.warning("Routing failed: %s", e)
        raise GeoError("I couldn't work out the driving distance just now.") from e
    if data.get("code") != "Ok" or not data.get("routes"):
        raise GeoError("I couldn't find a driving route between those two places.")
    route = data["routes"][0]
    path = [{"lat": c[1], "lng": c[0]} for c in (route.get("geometry") or {}).get("coordinates", [])]
    return {"miles": round(route["distance"] / METRES_PER_MILE, 1), "minutes": max(1, round(route["duration"] / 60)),
            "path": _thin(path)}

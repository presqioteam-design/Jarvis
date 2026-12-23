"""
Orion's HTTP API: only the requests, nothing about when to send them (that's session.py).

What Jarvis's agent key (AGENT_BOOKING_API_TOKEN, header x-agent-api-key) opens, checked 23 Dec 2026:
  GET  /agent/customers/lookup?phone=        a caller by phone: found, title, first/last name, category
  GET  /account/profile-settings/operational company name, depot address and lat/lng
  POST /agent/bookings                       create a booking
Not opened to the key: the /dashboard routes (customer list, booking lookup) and the trip price
(/account/pricing-configuration/calculate-trip). Those raise NotAllowed, and the flow carries on without them.
"""

import logging
import time

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

TIMEOUT = 25
OPERATIONAL_SECONDS = 6 * 3600   # the depot rarely moves


class OrionError(Exception):
    """Orion refused or couldn't be reached. The message is a sentence Jarvis can say."""

    def __init__(self, message: str, status: int | None = None, body: object = None):
        super().__init__(message)
        self.status, self.body = status, body


class NotAllowed(OrionError):
    """The agent key doesn't open this route."""


class Uncertain(OrionError):
    """Orion failed in a way that doesn't say whether it acted (a 5xx or a timeout). For a booking this
    means: it may or may not exist, so it must never be sent again automatically."""


def configured() -> bool:
    s = get_settings()
    return bool(s.orion_api_url and s.agent_booking_api_token)


def _base() -> str:
    if not configured():
        raise OrionError("The booking engine isn't set up: ORION_API_URL and AGENT_BOOKING_API_TOKEN are missing.")
    return get_settings().orion_api_url.rstrip("/")


async def _request(method: str, path: str, *, params: dict | None = None, json: object = None,
                   timeout: float = TIMEOUT) -> object:
    headers = {"x-agent-api-key": get_settings().agent_booking_api_token.strip(), "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.request(method, f"{_base()}{path}", params=params, json=json, headers=headers)
    except httpx.TimeoutException as e:
        log.warning("Orion %s %s timed out", method, path)
        raise Uncertain("The booking system took too long to answer.") from e
    except httpx.HTTPError as e:
        log.warning("Orion %s %s failed: %s", method, path, e)
        raise OrionError("I couldn't reach the booking system just now.") from e
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = r.text
    if r.status_code in (401, 403):
        if path.startswith("/agent/"):
            raise OrionError("The booking system refused Jarvis's agent key.", r.status_code, body)
        raise NotAllowed("Jarvis's key doesn't open that part of the booking system.", r.status_code, body)
    if r.status_code >= 500:
        log.warning("Orion %s %s -> %s: %s", method, path, r.status_code, str(body)[:300])
        raise Uncertain("The booking system had an internal error.", r.status_code, body)
    if r.status_code >= 400:
        msg = body.get("message") or body.get("error") if isinstance(body, dict) else body
        if isinstance(msg, list):
            msg = "; ".join(map(str, msg))
        log.warning("Orion %s %s -> %s: %s", method, path, r.status_code, str(msg)[:300])
        raise OrionError(f"The booking system said: {str(msg)[:200]}", r.status_code, body)
    return body


# ── who and where ───────────────────────────────────────────────────────────

async def lookup_phone(phone: str) -> dict:
    """{"found", "phone", "title", "first_name", "last_name", "customer_category"}"""
    out = await _request("GET", "/agent/customers/lookup", params={"phone": phone})
    return out if isinstance(out, dict) else {"found": False}


_operational: tuple[float, dict] | None = None


async def operational() -> dict:
    """{"company_name", "depot_address", "depot_lat", "depot_lng"}, kept for a few hours."""
    global _operational
    if _operational and time.monotonic() - _operational[0] < OPERATIONAL_SECONDS:
        return _operational[1]
    out = await _request("GET", "/account/profile-settings/operational")
    _operational = (time.monotonic(), out if isinstance(out, dict) else {})
    return _operational[1]


# ── price and booking ───────────────────────────────────────────────────────

async def calculate_trip(body: dict) -> dict:
    """A price from the pricing service (PRICING_SERVICE_URL, key in x-api-key): the company's own fare rules
    worked out from the miles, the time, the vehicle and the journey type. Without it, Orion's calculator."""
    st = get_settings()
    url, key = st.pricing_service_url.strip(), st.pricing_service_api_key.strip()
    if not url:
        return await _request("POST", "/account/pricing-configuration/calculate-trip", json=body)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.post(url, json=body, headers={"x-api-key": key, "Accept": "application/json"})
    except httpx.HTTPError as e:
        log.warning("Pricing service failed: %s", e)
        raise OrionError("I couldn't reach the pricing service just now.") from e
    try:
        out = r.json() if r.content else {}
    except ValueError:
        out = r.text
    if r.status_code in (401, 403):
        raise NotAllowed("The pricing service refused Jarvis's key.", r.status_code, out)
    if r.status_code >= 400:
        log.warning("Pricing service -> %s: %s", r.status_code, str(out)[:300])
        raise OrionError(f"The pricing service said {r.status_code}.", r.status_code, out)
    return out


async def create_booking(body: dict | list[dict]) -> dict:
    """{"success", "bookingId", "customerId", "assignmentWarning", ...}. Never retried: see Uncertain."""
    return await _request("POST", "/agent/bookings", json=body, timeout=45)


async def booking(booking_id: int) -> dict:
    return await _request("GET", f"/dashboard/bookings/{int(booking_id)}")

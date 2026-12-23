"""
The fare. Jarvis never invents one: it comes from the pricing service (PRICING_SERVICE_URL), which applies
the company's fare rules to:
- the miles: depot -> pickup, the ride itself, drop-off -> depot (all by road, from Google);
- the journey type: one way, or "Round Trip", where the way back is charged at the company's return percentage;
- the pickup time, local clock time (night surcharge for small-hours pickups, peak times);
- a 7-seater (vehicle surcharge) and any waiting time;
- fixed published fares for known places (airports, stations), matched from the place names.

If the service can't be reached the booking still goes ahead with the fare left to Orion, unless
BOOKING_REQUIRE_FARE is on.
"""

import logging

from . import client

log = logging.getLogger(__name__)

# the breakdown lines worth saying out loud, in the service's names
EXTRAS = {"night_surcharge": "night surcharge", "peak_surcharge": "peak-time surcharge",
          "vehicle_surcharge": "7-seater surcharge", "wait_cost": "waiting time",
          "unsocial_wait_surcharge": "unsocial-hours waiting", "parking_charge": "parking",
          "congestion": "congestion charge", "other": "other charges"}


def _num(q: dict, k: str) -> float:
    try:
        return round(float(q.get(k) or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def body(trip: dict) -> dict:
    out = trip["outbound"]
    round_trip = trip["journey_type"] == "Return"
    return {
        "pickup_location": out["pickup"]["label"], "dropoff_location": out["dropoff"]["label"],
        # short names help the service match a published fare (e.g. "Gatwick Airport", "Ashford International")
        "pickup_label": out["pickup"].get("name") or out["pickup"]["label"].split(",")[0],
        "dropoff_label": out["dropoff"].get("name") or out["dropoff"]["label"].split(",")[0],
        "journey_type": "Round Trip" if round_trip else "One Way",
        "base_to_src_distance_miles": out["to_pickup"]["miles"], "est_ride_distance_miles": out["ride"]["miles"],
        "dest_to_base_distance_miles": out["to_depot"]["miles"],
        "pickup_time": f"{out['date']}T{out['time']}:00",   # local clock time: surcharges go by the clock
        "wait_time_mins": trip.get("wait_time_mins") or 0, "is_7_seater": bool(trip.get("is_7_seater")),
    }


async def price(trip: dict) -> dict:
    """trip: the session's resolved trip. -> {"status": "ok", "total", "outbound", "return", "extras", "fixed", "raw"}
    or {"status": "unavailable" | "failed", "reason"}"""
    req = body(trip)
    try:
        q = await client.calculate_trip(req)
    except client.NotAllowed as e:
        return {"status": "unavailable", "reason": str(e)}
    except client.OrionError as e:
        log.warning("Pricing failed: %s", e)
        return {"status": "failed", "reason": str(e)}
    if not isinstance(q, dict) or q.get("total_fare") is None:
        return {"status": "failed", "reason": "the pricing came back without a fare"}
    total = _num(q, "total_fare")
    back = _num(q, "round_trip_return_charge") if req["journey_type"] == "Round Trip" else None
    extras = {label: _num(q, k) for k, label in EXTRAS.items() if _num(q, k) > 0}
    fixed = q.get("published_fare_label") if q.get("fare_source", "calculated") != "calculated" else None
    return {"status": "ok", "total": total, "outbound": round(total - (back or 0), 2), "return": back,
            "extras": extras, "fixed": fixed, "miles": round(req["base_to_src_distance_miles"] + req["est_ride_distance_miles"]
                                                             + req["dest_to_base_distance_miles"], 1), "raw": q}

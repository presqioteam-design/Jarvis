"""
The night explorer: Jarvis lists the biggest cities of the countries switched on in Settings
(the USA, Canada, the UK, Australia and India), finds their areas on OpenStreetMap, then searches
a few areas every night (cron, 12:30–5 AM IST) for every business category, and saves only
businesses it can email. Each city doc carries its `country`; cities listed before countries
existed have none and are in India.

Built to stay inside the free limits:
- one small doc per city in explore/{city}: name, position, its areas and their progress
  (area["cats"] lists the categories already searched there, so new categories get
  searched in areas explored before)
- per area and category: a 4 km square on TomTom (at most MAX_SQUARES_PER_CATEGORY calls),
  website reads before saving, database writes only for businesses with an email
- EXPLORE_AREAS_PER_NIGHT areas a night (default 6); the summary goes to Telegram
  in the morning (with the first daytime cron run), not at 3 AM
"""

import asyncio
import logging
import math
import re
from collections import Counter
from datetime import datetime

import httpx
from google.cloud.firestore_v1.base_query import FieldFilter

from ..config import get_settings
from ..firebase import col, db
from ..timeutil import now_local, now_utc
from . import activity, categories, keepalive, leads, markets, prefs, scanlive, sources, telegram, usage

log = logging.getLogger(__name__)
OVERPASS = ["https://maps.mail.ru/osm/tools/overpass/api/interpreter", "https://overpass-api.de/api/interpreter",
            "https://overpass.private.coffee/api/interpreter"]
TOP_CITIES = 50
AREA_RADIUS_M = 2000          # each area search covers a 4 km square
AREA_SPACING_KM = 2.0         # areas closer than this to one already listed are skipped (they'd overlap)
MAX_AREAS_PER_CITY = 80
MAX_SQUARES_PER_CATEGORY = 6  # dense centres split into many small squares; this caps TomTom calls per category
LATIN = re.compile(r"^[A-Za-z0-9 .,'()&/-]+$")
_running: asyncio.Task | None = None


# ── OpenStreetMap ────────────────────────────────────────────────────────────

OVERPASS_BUDGET_S = 120   # give up on OpenStreetMap after this and use the fallback


async def overpass(query: str) -> list[dict]:
    """Public Overpass servers are often busy or down: try them, but never for more than two minutes.
    (wait_for would wait for a stuck connection to finish cancelling; this walks away at once.)"""
    task = asyncio.ensure_future(_overpass(query))
    done, _ = await asyncio.wait({task}, timeout=OVERPASS_BUDGET_S)
    if task in done and not task.exception():
        return task.result()
    task.cancel()
    raise RuntimeError("OpenStreetMap servers are busy")


async def _overpass(query: str, attempts: int = 2) -> list[dict]:
    async with httpx.AsyncClient(timeout=60, headers={"User-Agent": "presqio-jarvis/0.1"}) as client:
        for attempt in range(attempts):
            for url in OVERPASS:
                try:
                    r = await client.post(url, data={"data": query})
                    if r.status_code == 200:
                        return r.json()["elements"]
                except (httpx.HTTPError, ValueError):
                    pass
            await asyncio.sleep(5 * (attempt + 1))
    raise RuntimeError("OpenStreetMap servers are busy; will retry next time")


def english_name(tags: dict) -> str:
    name = (tags.get("name:en") or tags.get("name") or "").strip()
    return name if LATIN.match(name) and len(name) <= 40 else ""


def population(tags: dict) -> int:
    digits = re.sub(r"[^\d]", "", tags.get("population", ""))
    return int(digits) if digits else 0


def city_radius_km(pop: int) -> int:
    return 20 if pop > 5_000_000 else 15 if pop > 2_000_000 else 12 if pop > 1_000_000 else 8


# Used when OpenStreetMap is unreachable: India's biggest cities (name, lat, lon, population).
FALLBACK_CITIES = [
    ("Mumbai", 19.076, 72.8777, 12_400_000), ("Delhi", 28.6139, 77.209, 11_000_000), ("Bengaluru", 12.9716, 77.5946, 8_400_000),
    ("Hyderabad", 17.385, 78.4867, 6_800_000), ("Ahmedabad", 23.0225, 72.5714, 5_600_000), ("Chennai", 13.0827, 80.2707, 4_600_000),
    ("Kolkata", 22.5726, 88.3639, 4_500_000), ("Surat", 21.1702, 72.8311, 4_500_000), ("Pune", 18.5204, 73.8567, 3_100_000),
    ("Jaipur", 26.9124, 75.7873, 3_000_000), ("Lucknow", 26.8467, 80.9462, 2_800_000), ("Kanpur", 26.4499, 80.3319, 2_700_000),
    ("Nagpur", 21.1458, 79.0882, 2_400_000), ("Indore", 22.7196, 75.8577, 1_960_000), ("Thane", 19.2183, 72.9781, 1_840_000),
    ("Bhopal", 23.2599, 77.4126, 1_800_000), ("Visakhapatnam", 17.6868, 83.2185, 1_730_000), ("Patna", 25.5941, 85.1376, 1_680_000),
    ("Vadodara", 22.3072, 73.1812, 1_670_000), ("Ghaziabad", 28.6692, 77.4538, 1_640_000), ("Ludhiana", 30.901, 75.8573, 1_610_000),
    ("Agra", 27.1767, 78.0081, 1_580_000), ("Nashik", 19.9975, 73.7898, 1_480_000), ("Faridabad", 28.4089, 77.3178, 1_410_000),
    ("Meerut", 28.9845, 77.7064, 1_310_000), ("Rajkot", 22.3039, 70.8022, 1_290_000), ("Varanasi", 25.3176, 82.9739, 1_200_000),
    ("Srinagar", 34.0837, 74.7973, 1_180_000), ("Aurangabad", 19.8762, 75.3433, 1_170_000), ("Amritsar", 31.634, 74.8723, 1_130_000),
    ("Navi Mumbai", 19.033, 73.0297, 1_120_000), ("Prayagraj", 25.4358, 81.8463, 1_110_000), ("Ranchi", 23.3441, 85.3096, 1_070_000),
    ("Coimbatore", 11.0168, 76.9558, 1_060_000), ("Jabalpur", 23.1815, 79.9864, 1_050_000), ("Gwalior", 26.2183, 78.1828, 1_050_000),
    ("Vijayawada", 16.5062, 80.648, 1_040_000), ("Jodhpur", 26.2389, 73.0243, 1_030_000), ("Madurai", 9.9252, 78.1198, 1_020_000),
    ("Raipur", 21.2514, 81.6296, 1_010_000), ("Kota", 25.2138, 75.8648, 1_000_000), ("Guwahati", 26.1445, 91.7362, 960_000),
    ("Chandigarh", 30.7333, 76.7794, 960_000), ("Mysuru", 12.2958, 76.6394, 920_000), ("Bhubaneswar", 20.2961, 85.8245, 840_000),
    ("Kochi", 9.9312, 76.2673, 680_000), ("Thiruvananthapuram", 8.5241, 76.9366, 960_000), ("Dehradun", 30.3165, 78.0322, 580_000),
    ("Udaipur", 24.5854, 73.7125, 450_000), ("Goa", 15.4909, 73.8278, 400_000),
]


# The biggest cities abroad (name, lat, lon, population): fixed lists, so listing them needs no
# OpenStreetMap query. Names are unique across all lists (a city's doc id is its name).
ABROAD_CITIES = {
    "US": [
        ("New York", 40.7128, -74.006, 8_300_000), ("Los Angeles", 34.0522, -118.2437, 3_900_000),
        ("Chicago", 41.8781, -87.6298, 2_700_000), ("Houston", 29.7604, -95.3698, 2_300_000),
        ("Phoenix", 33.4484, -112.074, 1_600_000), ("Philadelphia", 39.9526, -75.1652, 1_600_000),
        ("San Antonio", 29.4241, -98.4936, 1_500_000), ("San Diego", 32.7157, -117.1611, 1_400_000),
        ("Dallas", 32.7767, -96.797, 1_300_000), ("Austin", 30.2672, -97.7431, 980_000),
        ("San Jose", 37.3382, -121.8863, 970_000), ("Jacksonville", 30.3322, -81.6557, 950_000),
        ("Fort Worth", 32.7555, -97.3308, 950_000), ("Columbus", 39.9612, -82.9988, 900_000),
        ("Charlotte", 35.2271, -80.8431, 880_000), ("Indianapolis", 39.7684, -86.1581, 880_000),
        ("San Francisco", 37.7749, -122.4194, 810_000), ("Seattle", 47.6062, -122.3321, 750_000),
        ("Denver", 39.7392, -104.9903, 710_000), ("Washington", 38.9072, -77.0369, 690_000),
        ("Nashville", 36.1627, -86.7816, 690_000), ("Boston", 42.3601, -71.0589, 650_000),
        ("Las Vegas", 36.1699, -115.1398, 650_000), ("Portland", 45.5152, -122.6784, 640_000),
        ("Detroit", 42.3314, -83.0458, 630_000), ("Atlanta", 33.749, -84.388, 500_000),
        ("Miami", 25.7617, -80.1918, 450_000),
    ],
    "CA": [
        ("Toronto", 43.6532, -79.3832, 2_800_000), ("Montreal", 45.5017, -73.5673, 1_800_000),
        ("Calgary", 51.0447, -114.0719, 1_300_000), ("Ottawa", 45.4215, -75.6972, 1_000_000),
        ("Edmonton", 53.5461, -113.4938, 1_000_000), ("Winnipeg", 49.8951, -97.1384, 750_000),
        ("Mississauga", 43.589, -79.6441, 720_000), ("Vancouver", 49.2827, -123.1207, 660_000),
        ("Brampton", 43.7315, -79.7624, 650_000), ("Surrey", 49.1913, -122.849, 570_000),
        ("Hamilton", 43.2557, -79.8711, 570_000), ("Quebec City", 46.8139, -71.208, 550_000),
        ("Halifax", 44.6488, -63.5752, 440_000), ("Saskatoon", 52.1332, -106.67, 270_000),
        ("Regina", 50.4452, -104.6189, 230_000),
    ],
    "GB": [
        ("London", 51.5074, -0.1278, 8_900_000), ("Birmingham", 52.4862, -1.8904, 1_140_000),
        ("Leeds", 53.8008, -1.5491, 790_000), ("Glasgow", 55.8642, -4.2518, 630_000),
        ("Sheffield", 53.3811, -1.4701, 580_000), ("Manchester", 53.4808, -2.2426, 550_000),
        ("Edinburgh", 55.9533, -3.1883, 520_000), ("Liverpool", 53.4084, -2.9916, 500_000),
        ("Bristol", 51.4545, -2.5879, 470_000), ("Leicester", 52.6369, -1.1398, 370_000),
        ("Coventry", 52.4068, -1.5197, 370_000), ("Cardiff", 51.4816, -3.1791, 360_000),
        ("Belfast", 54.5973, -5.9301, 340_000), ("Nottingham", 52.9548, -1.1581, 330_000),
        ("Newcastle upon Tyne", 54.9783, -1.6178, 300_000),
    ],
    "AU": [
        ("Sydney", -33.8688, 151.2093, 5_300_000), ("Melbourne", -37.8136, 144.9631, 5_100_000),
        ("Brisbane", -27.4698, 153.0251, 2_600_000), ("Perth", -31.9505, 115.8605, 2_100_000),
        ("Adelaide", -34.9285, 138.6007, 1_400_000), ("Gold Coast", -28.0167, 153.4, 700_000),
        ("Canberra", -35.2809, 149.13, 460_000), ("Newcastle", -32.9283, 151.7817, 320_000),
        ("Wollongong", -34.4278, 150.8931, 300_000), ("Geelong", -38.1499, 144.3617, 270_000),
        ("Hobart", -42.8821, 147.3272, 250_000), ("Townsville", -19.259, 146.8169, 180_000),
        ("Darwin", -12.4634, 130.8456, 150_000),
    ],
}


async def city_list() -> list[tuple[str, float, float, int]]:
    """India's cities by population from OpenStreetMap, or the built-in list if it's unreachable."""
    try:
        elements = await overpass('[out:json][timeout:80];node["place"="city"]["population"](6.5,68.0,35.7,97.5);out;')
    except RuntimeError:
        log.warning("Overpass unreachable; using the built-in city list")
        return FALLBACK_CITIES
    india = [e for e in elements if e.get("tags", {}).get("is_in:country", "India") in ("India", "IN") and english_name(e["tags"])]
    ranked = sorted(india, key=lambda e: -population(e["tags"]))
    return [(english_name(e["tags"]), e["lat"], e["lon"], population(e["tags"])) for e in ranked] or FALLBACK_CITIES


def country_of(city: dict) -> str:
    return city.get("country") or markets.LEGACY


async def build_cities(countries: list[str]) -> int:
    """List the top cities of these countries, taking turns between countries (the USA's first city, then
    Canada's, the UK's...), so every country gets explored early. Cities already scanned as a whole are
    marked done. Returns how many were added."""
    by_country = {c: (await city_list() if c == "IN" else ABROAD_CITIES.get(c, []))[:TOP_CITIES] for c in countries}
    whole_city_scans = {d.to_dict().get("city") for d in col("campaigns").stream() if d.to_dict().get("kind") == "city"}
    existing = [d.to_dict() for d in col("explore").stream()]
    listed = [(c["lat"], c["lon"]) for c in existing]
    names = {leads.slug(c["city"]) for c in existing}
    batch, added = db().batch(), 0
    longest = max((len(v) for v in by_country.values()), default=0)
    for rank in range(longest):
        for n, country in enumerate(countries):
            if rank >= len(by_country[country]):
                continue
            name, lat, lon, pop = by_country[country][rank]
            # one entry per place: "Bhubaneshwar"/"Bhubaneswar" or an old and new name sit within a few km
            if leads.slug(name) in names or any(math.hypot(lat - a, (lon - b) * math.cos(math.radians(lat))) * 111 < 8 for a, b in listed):
                continue
            listed.append((lat, lon))
            names.add(leads.slug(name))
            batch.set(col("explore").document(leads.slug(name)), {
                "city": name, "state": "", "country": country, "lat": lat, "lon": lon,
                "population": pop, "order": 1000 + rank * len(countries) + n, "priority": 0,
                "areas": [], "areasBuilt": False, "done": name in whole_city_scans, "createdAt": now_utc().isoformat(),
            })
            added += 1
    batch.commit()
    return added


def unlisted_countries(countries: list[str]) -> list[str]:
    """Countries switched on that have no city in the explorer's list yet."""
    have = {country_of(d.to_dict()) for d in col("explore").select(["country"]).stream()}
    return [c for c in countries if c not in have]


def grid_areas(city: dict, km: int) -> list[dict]:
    """Fallback when OpenStreetMap is down: cover the city with points 4 km apart, centre first.
    Hotels still get real area names from TomTom's addresses."""
    step = 4
    n = max(1, km // step)
    points = []
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            if math.hypot(i, j) * step <= km:
                ns = "North" if i > 0 else "South" if i < 0 else ""
                ew = "East" if j > 0 else "West" if j < 0 else ""
                label = f"{city['city']} {ns}{'-' if ns and ew else ''}{ew}".strip() if (ns or ew) else f"{city['city']} Centre"
                points.append((math.hypot(i, j), {
                    "name": f"{label} ({abs(i) * step}/{abs(j) * step} km)" if (ns or ew) else label,
                    "lat": round(city["lat"] + i * step / 111, 5),
                    "lon": round(city["lon"] + j * step / (111 * math.cos(math.radians(city["lat"]))), 5),
                    "status": "todo",
                }))
    return [p for _, p in sorted(points, key=lambda t: t[0])][:MAX_AREAS_PER_CITY]


async def build_areas(ref, city: dict) -> int:
    km = city_radius_km(city["population"])
    try:
        elements = await overpass(f'[out:json][timeout:80];node["place"~"^(suburb|quarter|neighbourhood)$"]["name"]'
                                  f'(around:{km * 1000},{city["lat"]},{city["lon"]});out;')
    except RuntimeError:
        log.warning("Overpass unreachable; covering %s with a grid", city["city"])
        chosen = grid_areas(city, km)
        ref.update({"areas": chosen, "areasBuilt": True})
        return len(chosen)
    rank = {"suburb": 0, "quarter": 1, "neighbourhood": 2}

    def dist(e):
        return math.hypot(e["lat"] - city["lat"], (e["lon"] - city["lon"]) * math.cos(math.radians(city["lat"]))) * 111

    chosen: list[dict] = []
    # suburbs first, then nearer the centre (where hotels cluster); skip areas overlapping one already chosen
    for e in sorted(elements, key=lambda e: (rank.get(e["tags"].get("place"), 3), dist(e))):
        name = english_name(e["tags"])
        if not name or any(math.hypot(e["lat"] - a["lat"], (e["lon"] - a["lon"]) * math.cos(math.radians(a["lat"]))) * 111 < AREA_SPACING_KM
                           for a in chosen):
            continue
        chosen.append({"name": name, "lat": round(e["lat"], 5), "lon": round(e["lon"], 5), "status": "todo"})
        if len(chosen) >= MAX_AREAS_PER_CITY:
            break
    if not chosen:   # a small city with no named areas: search its centre
        chosen = [{"name": city["city"], "lat": city["lat"], "lon": city["lon"], "status": "todo"}]
    ref.update({"areas": chosen, "areasBuilt": True})
    return len(chosen)


# ── one area ─────────────────────────────────────────────────────────────────

def pending_cats(area: dict, wanted: list[str]) -> list[str]:
    """Kinds (of those switched on) not yet searched in this area. Areas explored before categories existed did hotels."""
    done = set(area.get("cats") or (["hotels"] if area.get("status") == "done" else []))
    return [k for k in wanted if k not in done]


async def explore_area(city: str, area: dict, cats: list[str], country: str = markets.LEGACY) -> dict:
    box = leads.square_around(area["lat"], area["lon"], AREA_RADIUS_M)
    found, squares, searched, failed = {}, 0, [], []
    no_credits = False   # no TomTom searches left (credits, or today's share): OpenStreetMap alone covers the area
    credit_error = None
    async with httpx.AsyncClient(timeout=30) as client:
        live = scanlive.get()
        for n, key in enumerate(cats):
            cat = categories.get(key)
            queue, used = leads.grid(box, leads.START_SQUARE_KM), 0
            try:
                while queue and used < MAX_SQUARES_PER_CATEGORY:
                    square = queue.pop(0)
                    places, full = await sources.tomtom_box(client, square, cat, country)
                    used += 1
                    if live:
                        live.map_search(cat.label, n, len(cats), used, len(places))
                    if full and leads.width_km(square) > leads.MIN_SQUARE_KM:
                        queue.extend(leads.grid(square, leads.width_km(square) / 2))
                    for h in places:
                        found.setdefault(h["id"], h)
                searched.append(key)
            except sources.TomTomLimit as e:
                if e.out_of_credits:
                    no_credits = True   # waiting won't help: carry on with OpenStreetMap only
                    credit_error = e
                else:
                    failed.append(f"{cat.label}: {e}")
                break   # TomTom said no: the rest would be refused too
            except httpx.HTTPError as e:
                failed.append(f"{cat.label}: {type(e).__name__}")   # one kind failing doesn't lose the area
                log.warning("Explorer: %s in %s failed: %s", key, area["name"], e)
            squares += used
            if live:
                live.kinds_done(n + 1, len(cats))
    if no_credits:
        await sources.note_out_of_credits(credit_error)
        # every kind still gets OpenStreetMap below, so the area counts as searched for all of them;
        # otherwise the explorer would try the same area every night until TomTom has credits again
        searched = list(dict.fromkeys([*searched, *cats]))
        failed = []
    if not searched:
        raise RuntimeError("TomTom searches all failed: " + "; ".join(failed))
    # OpenStreetMap lists many more websites and emails than TomTom for most categories
    if live:
        live.osm()
    osm = await sources.osm_places(box, [categories.get(k) for k in cats], country)
    if live:
        live.osm(len(osm))
    for h in osm:
        found.setdefault(h["id"], h)

    usage.save_map_searches()
    counts: dict = {}
    rows = await leads.save_reachable(list(found.values()), "explore", city, area["name"], counts)
    add_to_city(city, rows)
    by_cat = dict(Counter(r["category"] for r in rows))
    return {"found": len(found), "added": len(rows), "withEmail": len(rows), "portfolio": counts.get("portfolio", 0),
            "squares": squares, "byCategory": by_cat,
            "searched": searched, "failed": failed, **({"osmOnly": True} if no_credits else {})}


def add_to_city(city: str, rows: list[dict]) -> None:
    """Add new leads to the city's totals and search list without re-reading the city."""
    if not rows:
        return
    snap = leads.city_doc(city).get()
    area_map = (snap.to_dict() or {}).get("areas", {}) if snap.exists else {}
    for r in rows:
        a = area_map.setdefault(r["areaKey"], {"city": city, "area": r["area"], "total": 0, "withEmail": 0, "withPhone": 0, "statuses": {}})
        a["total"] += 1
        a["withEmail"] += bool(r["emails"])
        a["withPhone"] += bool(r["phone"])
        a["statuses"]["new"] = a["statuses"].get("new", 0) + 1
        cats = a.setdefault("categories", {})
        cats[r["category"]] = cats.get(r["category"], 0) + 1
    leads.write_city(city, area_map)
    leads.merge_search_index(city, rows)


# ── the nightly run ──────────────────────────────────────────────────────────

def settings_ref():
    return col("settings").document("main")


def enabled() -> bool:
    snap = settings_ref().get()
    return (snap.to_dict() or {}).get("exploreEnabled", True) if snap.exists else True


def set_enabled(on: bool) -> None:
    settings_ref().set({"exploreEnabled": on}, merge=True)
    prefs.forget()


def night() -> dict:
    """Tonight's progress (reset when the date changes)."""
    today = now_local().date().isoformat()
    state = (settings_ref().get().to_dict() or {}).get("exploreNight") or {}
    if state.get("date") != today:
        state = {"date": today, "areas": 0, "added": 0, "withEmail": 0, "done": [], "summarySent": False}
    return state


def next_area(wanted: list[str] | None = None, countries: list[str] | None = None) -> tuple | None:
    """(city ref, city doc, area index) to explore next: priority cities first, then by size; skipped
    cities, and cities in countries switched off, are left out. A city is done when every area has been
    searched for every kind switched on."""
    find = prefs.finding()
    wanted = wanted if wanted is not None else find["categories"]
    countries = countries if countries is not None else find["countries"]
    cities = sorted(col("explore").stream(), key=lambda d: (-d.to_dict().get("priority", 0), d.to_dict().get("order", 999)))
    for d in cities:
        c = d.to_dict()
        if c.get("skipped") or country_of(c) not in countries:
            continue
        if not c.get("areasBuilt"):
            return d.reference, c, None
        idx = next((i for i, a in enumerate(c["areas"]) if pending_cats(a, wanted)), None)
        if idx is not None:
            return d.reference, c, idx
        if not c.get("done"):
            d.reference.update({"done": True})
    return None


def busy() -> bool:
    return _running is not None and not _running.done()


def tick() -> str:
    """Cron, every 30 min from 12:30 to 5:00 AM IST. Starts one area in the background."""
    global _running
    if not enabled():
        return "paused"
    if not (0 <= now_local().hour < 6):
        return "outside the night window"
    if busy():
        return "still exploring the previous area"
    state = night()
    if state["areas"] >= prefs.finding()["areasPerNight"]:
        return "tonight's areas are done"
    _running = asyncio.create_task(_run_one())
    return "started"


async def _run_one(on_demand: bool = False) -> None:
    """Explore the next area. `on_demand`: asked for in chat ("explore now"): it doesn't count toward
    tonight's areas, and the result goes to Telegram at once instead of in the morning summary."""
    async with keepalive.awake():
        try:
            find = prefs.finding()
            if missing := unlisted_countries(find["countries"]):
                n = await build_cities(missing)
                activity.log("lead_found", f"Explorer: listed {n} cities to explore in {markets.names(missing)}.")
            wanted = find["categories"]
            pick = next_area(wanted, find["countries"])
            if pick is None:
                return await telegram.send("🌍 Explorer: every listed city has been explored. Add a city with “explore <city> next”.")
            ref, city, idx = pick
            if idx is None:
                n = await build_areas(ref, city)
                activity.log("lead_found", f"Explorer: found {n} areas to explore in {city['city']}.")
                city = ref.get().to_dict()
                idx = 0
            area = city["areas"][idx]
            cats = pending_cats(area, wanted)
            live = scanlive.start("explorer", f"{area['name']}, {city['city']}", city["city"],
                                  ", ".join(categories.get(k).label.lower() for k in cats))
            stats = await explore_area(city["city"], area, cats, country_of(city))
            done_cats = sorted(set(area.get("cats") or (["hotels"] if area.get("status") == "done" else [])) | set(stats["searched"]))
            city["areas"][idx] |= {"status": "done", "cats": done_cats, "doneAt": now_utc().isoformat(),
                                   **{k: v for k, v in stats.items() if k not in ("byCategory", "searched", "failed")}}
            ref.update({"areas": city["areas"]})
            record(city["city"], area["name"], stats, count_tonight=not on_demand)
            live.finish(f"{stats['added']} new businesses with an email saved from {stats['found']:,} places"
                        + (f", {stats['portfolio']} for Portfolio" if stats.get("portfolio") else "")
                        + (f"; skipped {len(stats['failed'])} kinds (tried again next time)" if stats["failed"] else ""))
            if on_demand:
                detail = f" ({by_category_text(stats['byCategory'])})" if stats["byCategory"] else ""
                await telegram.send(
                    f"🌍 Explored {area['name']}, {city['city']} ({markets.MARKETS[country_of(city)]}): {stats['found']:,} places, "
                    f"{stats['added']} new Presqio leads with an email{detail}, {stats.get('portfolio', 0)} new Portfolio businesses."
                    + (f"\nSkipped for now: {'; '.join(stats['failed'])}" if stats["failed"] else "")
                    + f"\n\n{plan_text(areas=3, cities=3)}")
            if stats["failed"]:
                activity.log("error", f"Explorer, {area['name']} ({city['city']}): skipped " + "; ".join(stats["failed"]) + " (tried again next time)")
        except Exception as e:
            log.exception("Explorer run failed")
            if (run := scanlive.get()) and run.data["status"] == "running":
                run.fail(f"{type(e).__name__}: {str(e)[:200]}")
            await _report_failure(e)


def by_category_text(counts: dict) -> str:
    return ", ".join(f"{n} {categories.get(k).label.lower()}" for k, n in sorted(counts.items(), key=lambda t: -t[1]))


def record(city: str, area: str, stats: dict, count_tonight: bool = True) -> None:
    detail = f" ({by_category_text(stats['byCategory'])})" if stats["byCategory"] else ""
    pf = f", {stats['portfolio']} for Portfolio" if stats.get("portfolio") else ""
    if count_tonight:
        state = night()
        state["areas"] += 1
        state["added"] += stats["added"]
        state["withEmail"] = state.get("withEmail", 0) + stats["withEmail"]
        state["done"].append(f"{area}, {city}: +{stats['added']}{detail}{pf}")
        settings_ref().set({"exploreNight": state}, merge=True)
    activity.log("lead_found", f"Explored {area}, {city}{'' if count_tonight else ' (asked for)'}: "
                               f"{stats['added']} new businesses with an email{detail}{pf}.")


async def run_now(city: str | None = None) -> str:
    """"explore now" / "explore Austin now": explore one area right away, at any hour. The night explorer
    carries on as usual; this doesn't use up tonight's areas. TomTom's daily share still applies."""
    global _running
    if busy():
        run = scanlive.get()
        where = f" ({run.data.get('place')})" if run and run.data.get("status") == "running" else ""
        return f"🌍 The explorer is already exploring{where}. Try again in a few minutes, when it's done."
    if city:
        note = await prioritise(city)
        if note.startswith("I couldn't") or "switched off" in note:
            return note   # not found, or in a country the explorer leaves out
    _running = asyncio.create_task(_run_one(on_demand=True))
    nxt = _peek()
    target = f"{nxt[1]}, {nxt[0]}" if nxt and nxt[1] else (nxt[0] if nxt else "the next city in line")
    return (f"🌍 Exploring {target} now. It takes a few minutes; the Dashboard shows it live and I'll send "
            "the results on Telegram.")


def _peek() -> tuple[str, str | None] | None:
    """(city, next area or None if its areas aren't listed yet) the explorer takes next, without changing anything."""
    nxt = next_area()
    if nxt is None:
        return None
    _, c, i = nxt
    return c["city"], (c["areas"][i]["name"] if i is not None else None)


def plan_text(areas: int = 5, cities: int = 5) -> str:
    """What the explorer does next: the next city and its next areas, then the cities after it."""
    find = prefs.finding()
    wanted, countries = find["categories"], find["countries"]
    docs = sorted(col("explore").stream(), key=lambda d: (-d.to_dict().get("priority", 0), d.to_dict().get("order", 999)))
    queue = []
    for d in docs:
        c = d.to_dict()
        if c.get("skipped") or country_of(c) not in countries or c.get("done"):
            continue
        left = [a["name"] for a in c.get("areas", []) if pending_cats(a, wanted)]
        if c.get("areasBuilt") and not left:
            continue
        queue.append((c, left))
    if not queue:
        return ("🌍 Nothing is queued in " + markets.names(countries) + " yet: the explorer lists the biggest cities on its "
                "next run. Say “explore now” to start, or “explore Austin now” for a city of your choice.")
    (first, left), rest = queue[0], queue[1:]
    where = f"{first['city']} ({markets.MARKETS[country_of(first)]})"
    if first.get("areasBuilt"):
        lines = [f"🌍 Next: {where}, {len(left)} areas left. Next areas: {', '.join(left[:areas])}"
                 + (f" and {len(left) - areas} more" if len(left) > areas else "") + "."]
    else:
        lines = [f"🌍 Next: {where}. Its areas get listed when the explorer starts on it."]
    if rest:
        lines.append("After that: " + ", ".join(f"{c['city']} ({country_of(c)})" for c, _ in rest[:cities])
                     + (f" and {len(rest) - cities} more cities" if len(rest) > cities else "") + ".")
    lines.append(f"The night explorer does {find['areasPerNight']} areas a night (12:30–5 AM IST); "
                 "“explore now” does one more right away.")
    return "\n".join(lines)



async def _report_failure(e: Exception) -> None:
    """A failed night run used to vanish into the server log; now it's in the activity feed, and on
    Telegram once a night (not every 30 minutes)."""
    why = f"{type(e).__name__}: {str(e)[:200]}"
    activity.log("error", f"Explorer run failed: {why}")
    state = night()
    if not state.get("failureSent"):
        settings_ref().set({"exploreNight": {**state, "failureSent": True}}, merge=True)
        try:
            await telegram.send(f"⚠️ Night explorer failed: {why}\nIt tries again in 30 minutes; the area isn't lost.")
        except Exception:
            log.exception("Couldn't report the explorer failure")


async def morning_summary() -> None:
    """Called by the daytime cron: tells the admin what the explorer did overnight, once."""
    state = (settings_ref().get().to_dict() or {}).get("exploreNight") or {}
    if state.get("areas") and not state.get("summarySent"):
        settings_ref().set({"exploreNight": {"summarySent": True}}, merge=True)
        await telegram.send(summary(state))


def summary(state: dict) -> str:
    nxt = next_area()
    upcoming = ""
    if nxt and nxt[2] is not None:
        ref, c, i = nxt
        names = [a["name"] for a in c["areas"][i:i + 4]]
        upcoming = f"\nNext: {', '.join(names)} ({c['city']})"
    lines = "\n".join(f"• {d}" for d in state["done"])
    return (f"🌃 Overnight exploring: {state['areas']} areas, {state['added']} new businesses with an email.\n"
            f"{lines}{upcoming}")


def status() -> str:
    cities = [d.to_dict() for d in col("explore").stream()]
    if not cities:
        return "🌍 Explorer hasn't started yet. It runs at night (12:30–5 AM IST) and lists the top cities on its first run."
    find = prefs.finding()
    cities = [c for c in cities if country_of(c) in find["countries"]]
    done_c = sum(1 for c in cities if c.get("done"))
    areas = [a for c in cities for a in c.get("areas", [])]
    done_a = sum(1 for a in areas if not pending_cats(a, find["categories"]))
    nxt = next_area(find["categories"])
    if nxt is None:
        where = "every listed city is done"
    elif nxt[2] is None:
        where = f"{nxt[1]['city']} (its areas get listed on the next run)"
    else:
        where = f"{nxt[1]['city']}, next area {nxt[1]['areas'][nxt[2]]['name']}"
    state = night()
    return (f"🌍 Explorer is {'ON' if find['exploreEnabled'] else 'PAUSED'}: {find['areasPerNight']} areas a night, 12:30–5 AM IST, "
            f"in {markets.names(find['countries'])}.\n"
            f"Cities: {done_c} of {len(cities)} done · areas explored: {done_a} of {len(areas)} listed so far.\n"
            f"Tonight so far: {state['areas']} areas, {state['added']} new businesses with an email.\nNow on: {where}")


async def prioritise(name: str) -> str:
    """Put a city first in line; a city that isn't listed yet is looked up and added."""
    want = leads.slug(name)
    stamp = int(datetime.now().timestamp())
    for d in col("explore").stream():
        if leads.slug(d.to_dict()["city"]) == want:
            d.reference.update({"priority": stamp, "done": False, "skipped": False})
            return f"🌍 {d.to_dict()['city']} is next in line for the explorer (tonight from 12:30 AM)."
    try:
        place = await sources.geocode(name)
    except ValueError:
        return f"I couldn't find a city called {name} on the map."
    city = name.split(",")[0].strip().title()
    note = ""
    if place["country"] not in prefs.finding()["countries"]:
        note = f" Note: {markets.MARKETS[place['country']]} is switched off for the explorer in Settings, so switch it on too."
    col("explore").document(leads.slug(city)).set({
        "city": city, "state": "", "country": place["country"], "lat": place["lat"], "lon": place["lon"],
        "population": 500_000, "order": 999,
        "priority": stamp, "areas": [], "areasBuilt": False, "done": False, "createdAt": now_utc().isoformat(),
    })
    return f"🌍 Added {city} ({markets.MARKETS[place['country']]}) and put it first in line for the explorer (tonight from 12:30 AM).{note}"


# ── the Settings page ────────────────────────────────────────────────────────

def queue() -> list[dict]:
    """Every listed city of the countries switched on, in the order the explorer takes them, with its progress."""
    find = prefs.finding()
    wanted = find["categories"]
    docs = sorted(col("explore").stream(), key=lambda d: (-d.to_dict().get("priority", 0), d.to_dict().get("order", 999)))
    out = []
    for d in docs:
        c = d.to_dict()
        if country_of(c) not in find["countries"]:
            continue
        areas = c.get("areas", [])
        left = [a for a in areas if pending_cats(a, wanted)]
        out.append({
            "id": d.id, "city": c["city"], "country": country_of(c), "skipped": bool(c.get("skipped")), "prioritised": bool(c.get("priority")),
            "areasListed": c.get("areasBuilt", False), "areas": len(areas), "areasDone": len(areas) - len(left),
            "next": left[0]["name"] if left else None,
            "found": sum(a.get("added", 0) for a in areas),
        })
    return out


def set_skipped(city_id: str, skipped: bool) -> None:
    ref = col("explore").document(city_id)
    if not ref.get().exists:
        raise ValueError("That city isn't in the explorer's list.")
    ref.update({"skipped": skipped})

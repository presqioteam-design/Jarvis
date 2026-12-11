"""
The kinds of business Jarvis looks for. Each has where to find it on the map and the few
words that make the outreach email fit that business. Leads saved before categories
existed are hotels.

Where to find it:
- tomtom: (word, category id) pairs. TomTom's category search needs the category's own name
  in the URL, and one request returns one category, so each pair is one request. An empty
  id means a plain text search, kept only when the name matches `name_must`.
- osm: OpenStreetMap (tag, regex) rules. In India OpenStreetMap lists far more websites and
  emails than TomTom for hospitals, schools and restaurants, so both are searched.

Who each kind is for:
- presqio: saved as a Presqio lead (staff attendance). The Portfolio-only kinds (trades, local shops,
  dentists, lawyers...) are small businesses with few staff: they're found for the website offer only.
- small: a small business that fits the website offer. Big employers and institutions (factories,
  corporate offices, supermarkets and malls, IT companies, schools, security agencies) are left out
  of the Portfolio list. Order matters: an OpenStreetMap place gets the first kind that matches, so
  the small professional offices come before "Corporate offices".
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Category:
    key: str
    label: str          # plural, for the UI and messages: "Hospitals & clinics"
    one: str            # one of them, lower case: "hospital or clinic"
    tomtom: tuple[tuple[str, str], ...]
    osm: tuple[tuple[str, str], ...]
    name_must: str      # regex a name must match for text searches ("" = keep all)
    # email wording
    fit: str            # "...a staff attendance and payroll tool that suits {fit} in {area}"
    place: str          # "a selfie and a GPS reading at your {place}"
    shifts: str         # one sentence on their kind of shifts and staff
    branch: str         # "If you run more than one {branch}..."
    presqio: bool = True   # saved as a Presqio lead
    small: bool = True     # fits the Portfolio's website offer


CATEGORIES: list[Category] = [
    Category("hotels", "Hotels", "hotel",
             (("hotel", "7314"),),
             (("tourism", "^(hotel|guest_house|motel|hostel)$"),), "",
             "hotels like yours", "hotel",
             "It handles night and overnight shifts, and split shifts on a roster.", "property"),
    Category("hospitals", "Hospitals & clinics", "hospital or clinic",
             (("hospital", "7321"), ("health care service", "9663"), ("doctor", "9373")),
             (("amenity", "^(hospital|clinic|doctors)$"), ("healthcare", "^(hospital|clinic|centre)$")), "",
             "hospitals and clinics like yours", "hospital",
             "It handles rotating morning, evening and night shifts on a roster for doctors, nurses and support staff.", "branch or clinic"),
    Category("schools", "Schools & colleges", "school or college",
             (("school", "7372"), ("college", "7377")),
             (("amenity", "^(school|college|university)$"),), "",
             "schools and colleges like yours", "campus",
             "It covers teaching and non-teaching staff, with leave balances and term holidays that never count as absences.", "campus",
             small=False),
    Category("restaurants", "Restaurants & cafés", "restaurant or café",
             (("restaurant", "7315"), ("cafe", "9376")),
             (("amenity", "^(restaurant|cafe)$"),), "",
             "restaurants and cafés like yours", "restaurant",
             "It handles split lunch and dinner shifts, late finishes, and hourly pay with overtime.", "outlet"),
    Category("factories", "Factories & warehouses", "factory or warehouse",
             (("manufacturing company", "9352011"), ("industrial building", "9383"),
              ("manufacturing facility", "9156"), ("warehouse", "9159")),
             (("man_made", "^works$"), ("building", "^(industrial|warehouse)$"), ("industrial", ".")), "",
             "factories and warehouses like yours", "site",
             "It handles rotating shifts, a kiosk at the gate for workers without smartphones, and daily wages with overtime.", "site",
             small=False),
    Category("retail", "Supermarkets & retail", "store",
             (("supermarket", "7332005"), ("department store", "7327"), ("shopping center", "7373")),
             (("shop", "^(supermarket|department_store|mall)$"),), "",
             "stores like yours", "store",
             "It handles opening and closing shifts, each person's weekly off, and part-time staff paid by the day.", "store",
             small=False),
    Category("it", "IT & software companies", "IT company",
             (("software company", "9352005"),),
             (("office", "^(it|software|telecommunication)$"),), "",
             "IT and software companies like yours", "office",
             "It handles day and night shifts, teams across more than one office, and staff who work from home some days.", "office",
             small=False),
    # Portfolio only: small local businesses, found on OpenStreetMap (free; no TomTom searches)
    Category("pros", "Lawyers, accountants & agents", "office",
             (),
             (("office", "^(lawyer|accountant|tax_advisor|estate_agent|architect|notary|financial_advisor|insurance|travel_agent)$"),
              ("shop", "^travel_agency$")), "",
             "practices like yours", "office", "", "office", presqio=False),
    Category("trades", "Trades & home services", "tradesperson",
             (),
             (("craft", "^(plumber|electrician|carpenter|painter|roofer|hvac|gardener|builder|locksmith|tiler|glaziery|"
                        "plasterer|floorer|stonemason|window_construction|cleaning|photographer|tailor|upholsterer)$"),
              ("office", "^(construction_company|moving_company)$"), ("shop", "^(dry_cleaning|laundry)$")), "",
             "businesses like yours", "workshop", "", "branch", presqio=False),
    Category("auto", "Car repair & services", "garage",
             (),
             (("shop", "^(car_repair|tyres|car_parts|car|motorcycle)$"), ("amenity", "^(car_wash|driving_school)$")), "",
             "garages like yours", "garage", "", "garage", presqio=False),
    Category("health", "Dentists, vets & therapists", "practice",
             (),
             (("amenity", "^(dentist|veterinary)$"),
              ("healthcare", "^(dentist|physiotherapist|chiropractor|optometrist|psychotherapist|podiatrist|alternative|speech_therapist)$"),
              ("shop", "^(optician|hearing_aids)$")), "",
             "practices like yours", "practice", "", "practice", presqio=False),
    Category("shops", "Local shops", "shop",
             (),
             (("shop", "^(bakery|florist|butcher|deli|pastry|confectionery|gift|jewelry|clothes|boutique|shoes|furniture|"
                       "bicycle|books|hardware|pet|toys|sports|photo|interior_decoration|kitchen|garden_centre|wine|"
                       "tea|coffee|chocolate|cheese|music|art|craft|frame|bed|curtain|fabric|second_hand|antiques)$"),
              ("amenity", "^(bar|pub|ice_cream|fast_food)$")), "",
             "shops like yours", "shop", "", "shop", presqio=False),
    Category("offices", "Corporate offices", "company",
             (("insurance company", "9352007"), ("construction company", "9352032"), ("real estate company", "9352009"),
              ("transport company", "9352024"), ("business services", "9352039"), ("electronics company", "9352015")),
             (("office", "^(company|insurance|estate_agent|logistics|financial|consulting|construction_company|accountant|employment_agency)$"),), "",
             "companies like yours", "office",
             "It handles shifts with grace time for late arrivals, leave balances and holidays.", "office or site",
             small=False),
    Category("security", "Security agencies", "security agency",
             (("security services", ""),),
             (("office", "^security$"),), r"secur|guard|detective|facility management",
             "security agencies like yours", "site",
             "Guards check in at the site they're posted to, on day or night shifts, and each site gets its own check-in area.",
             "client site", small=False),
    Category("gyms", "Gyms, salons & spas", "gym, salon or spa",
             (("fitness club", "7320002"), ("beauty salon", "9361067"), ("hairdresser", "9361027")),
             (("leisure", "^fitness_centre$"), ("shop", "^(beauty|hairdresser)$")), "",
             "gyms, salons and spas like yours", "centre",
             "It handles morning and evening shifts and weekly offs for trainers, stylists and front-desk staff.", "centre"),
    Category("coaching", "Coaching & training centres", "coaching centre",
             (("coaching centre", ""),),
             (("amenity", "^(prep_school|training)$"),), r"coach|academy|institute|classes|tutorial|tuition|training|iit|neet",
             "coaching and training centres like yours", "centre",
             "It covers faculty and office staff, with leave balances and holidays.", "centre"),
]

BY_KEY = {c.key: c for c in CATEGORIES}
DEFAULT = "hotels"   # what leads saved before categories existed are
ALL = "all"          # a scan of every category


def get(key: str | None) -> Category:
    return BY_KEY.get((key or DEFAULT).lower(), BY_KEY[DEFAULT])


def resolve(key: str | None) -> list[Category]:
    """A scan's categories: every one for "all" (and for scans that don't say), else that one."""
    return CATEGORIES if not key or key == ALL else [get(key)]


def label_of(key: str | None) -> str:
    return "all businesses" if not key or key == ALL else get(key).label.lower()


def find(text: str) -> Category | None:
    """'schools', 'Hospitals & clinics', 'gym' -> the category; None if nothing matches."""
    t = (text or "").lower().strip()
    if not t:
        return None
    for c in CATEGORIES:
        words = {c.key, c.key.rstrip("s"), *c.label.lower().replace("&", " ").replace(",", " ").split(), *c.one.replace(",", " ").split()}
        words -= {"or", "and"}
        if t in words or t.rstrip("s") in words or t == c.label.lower():
            return c
    return None


def from_osm_tags(tags: dict, among: list["Category"]) -> "Category | None":
    """Which of these categories an OpenStreetMap place belongs to, by its tags."""
    for c in among:
        if any(re.search(rx, tags.get(k, "")) for k, rx in c.osm):
            return c
    return None

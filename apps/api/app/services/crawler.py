"""
Find emails and phone numbers on a hotel's own website.
Reads the home page plus up to two contact/about pages; nothing else.
"""

import asyncio
import re
import time
from urllib.parse import urljoin, urlparse

import httpx

from . import site_check

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
TEL_RE = re.compile(r'href=["\']tel:([^"\']+)', re.I)
LINK_RE = re.compile(r'href=["\']([^"\'#]+)', re.I)
CONTACT_WORDS = ("contact", "about", "reach", "enquiry", "inquiry", "booking")

# addresses that show up on websites but aren't the hotel's
JUNK_DOMAINS = ("example.com", "sentry.io", "wixpress.com", "domain.com", "email.com", "yourdomain", "godaddy.com", "w3.org", "company.com", "mysite.com", "website.com")
# mailboxes that reach the web designer or a robot, not the hotel
JUNK_NAMES = ("you@", "your@", "name@", "yourname@", "user@", "webmaster@", "noreply@", "no-reply@", "donotreply@", "privacy@", "abuse@", "wordpress@",
              # placeholders left in website templates ("email@gmail.com", "example@...")
              "email@", "example@", "test@", "sample@", "someone@", "username@", "youremail@", "your.email@", "abc@", "xyz@",
              "mail@mail.", "info@info.", "admin@admin.")
JUNK_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")
# chains and booking sites: their emails reach head office, not the hotel owner
AGGREGATORS = (
    "oyorooms.com", "oyohotels.com", "fabhotels.com", "treebo", "staybloom.com", "zostel.com", "goibibo.com",
    "makemytrip.com", "booking.com", "agoda.com", "airbnb.", "expedia.", "tripadvisor.", "trivago.", "cleartrip.com",
    "weddingz.in", "stanzaliving.com", "justdial.com", "sulekha.com",
    # listing sites and social pages for the other categories: the address reaches the platform
    "zomato.com", "swiggy.com", "magicpin.in", "dineout.co.in", "eazydiner.com", "practo.com", "lybrate.com",
    "shiksha.com", "collegedunia.com", "indiamart.com", "tradeindia.com", "facebook.com", "instagram.com",
    "linktr.ee", "wa.me", "whatsapp.com", "youtube.com", "twitter.com", "linkedin.com",
    # abroad: listing, booking and delivery sites
    "yelp.", "yellowpages.", "yell.com", "nextdoor.com", "houzz.", "angi.com", "thumbtack.com", "zocdoc.com",
    "healthgrades.com", "opentable.", "doordash.com", "ubereats.com", "grubhub.com", "just-eat.", "deliveroo.",
    "checkatrade.com", "truelocal.com.au", "hotfrog.", "bbb.org", "squareup.com", "toasttab.com",
)


def is_aggregator(url_or_email: str) -> bool:
    return any(a in url_or_email.lower() for a in AGGREGATORS)


def usable(email: str) -> bool:
    """False for image names, placeholders, robot mailboxes and chain/booking-site addresses."""
    e = email.lower()
    return not (e.endswith(JUNK_SUFFIXES) or any(d in e for d in JUNK_DOMAINS) or e.startswith(JUNK_NAMES) or is_aggregator(e))


HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; PresqioJarvis/0.1; +https://presqio.pages.dev)"}


def extract_emails(html: str) -> list[str]:
    found = []
    html = re.sub(r"\\?u003[ce]", " ", html, flags=re.I)   # JSON-escaped < and > glue onto addresses
    for e in EMAIL_RE.findall(html):
        e = e.lower().strip(".")
        if not usable(e) or e in found:
            continue
        found.append(e)
    return found


def contact_links(html: str, base: str) -> list[str]:
    host = urlparse(base).netloc
    links = []
    for href in LINK_RE.findall(html):
        url = urljoin(base, href)
        if urlparse(url).netloc == host and any(w in url.lower() for w in CONTACT_WORDS) and url not in links:
            links.append(url)
    return links[:2]


async def crawl(client: httpx.AsyncClient, website: str) -> dict:
    """-> {"emails": [...], "phone": the first tel: link as written ("" if none), "home": site_check.read_home(...)};
    never raises. The phone is formatted later, by whoever knows the business's country.
    "home" describes the home page (or why it didn't load), for the portfolio site check."""
    emails: list[str] = []
    phone = ""
    pages = [website]
    seen = set()
    home: dict | None = None
    while pages and len(seen) < 3:
        url = pages.pop(0)
        if url in seen:
            continue
        seen.add(url)
        started = time.monotonic()
        try:
            r = await client.get(url)
        except (httpx.HTTPError, ValueError) as e:
            if home is None:
                home = site_check.failed_home(e)
            continue
        if home is None:
            home = site_check.read_home(r, time.monotonic() - started)
        if r.status_code >= 400 or "html" not in r.headers.get("content-type", ""):
            continue
        html = r.text
        emails += [e for e in extract_emails(html) if e not in emails]
        if not phone:
            tels = TEL_RE.findall(html)
            phone = tels[0].strip()[:40] if tels else ""
        if len(seen) == 1:
            pages += contact_links(html, str(r.url))
    return {"emails": emails[:3], "phone": phone, "home": home}


async def crawl_many(websites: list[str], concurrency: int = 10, on_done=None) -> dict[str, dict]:
    """`on_done(site, result)` is called as each website finishes (for the live progress)."""
    sem = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers=HEADERS) as client:
        async def one(site: str):
            async with sem:
                result = await crawl(client, site)
                if on_done:
                    on_done(site, result)
                return site, result
        return dict(await asyncio.gather(*(one(s) for s in websites)))

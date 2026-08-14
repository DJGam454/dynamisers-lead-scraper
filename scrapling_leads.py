#!/usr/bin/env python3
"""
Dynamisers Lead Scraper (Scrapling Edition)
===========================================

High-quality business lead generation for https://dynamisers.com

Scrapes static (server-rendered) web directories for business leads
grouped by priority location and category:

    Locations: Delhi > India > Dubai > UK
    Categories: Realtors/Real Estate, Doctors, Jewellers, Cars, Directories

Outputs one markdown file per source into ./leads plus a master file
LEADS_MASTER.md sorted by priority location. PDF brochures/directories
found on-page are captured with their direct links.

Leads that carry a reachable contact (phone or email) are sorted to the
top of every list - a contact lookup pass fetches detail pages with
Scrapling and drops the discovered number/email next to the lead.

Uses the Scrapling library (https://github.com/D4Vinci/Scrapling):
  - Fetcher.get   : fast static fetch with curl-cffi TLS fingerprinting
  - AsyncFetcher  : concurrent fetching for speed
  - css/xpath     : selector API for extraction
  - .json()       : parse embedded JSON (e.g. Next.js __NEXT_DATA__)

Usage:
    python scrapling_leads.py                        # run all sources
    python scrapling_leads.py --location delhi       # one location
    python scrapling_leads.py --category doctors     # one category
    python scrapling_leads.py --max-pages 3          # pages per source
    python scrapling_leads.py --out-dir leads        # output folder

Token/bandwidth cost is tracked per request and reported in
TOKEN_COSTS.md at the end of a run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from scrapling.fetchers import AsyncFetcher, Fetcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dynamisers")

UA_HEADERS = {
    "Accept-Language": "en-GB,en;q=0.9",
    "Cache-Control": "max-age=0",
}


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Lead:
    name: str = ""
    category: str = ""
    location: str = ""
    country: str = ""
    phone: str = ""
    email: str = ""
    address: str = ""
    website: str = ""
    source: str = ""
    notes: str = ""

    def to_md_row(self) -> str:
        cells = [
            self.name or "-",
            self.category or "-",
            self.location or "-",
            self.phone or "-",
            self.email or "-",
            self.address or "-",
            self.website or "-",
            self.source or "-",
        ]
        return "| " + " | ".join(c.replace("\n", " ").replace("|", "/") for c in cells) + " |"


@dataclass
class Source:
    key: str
    label: str
    location: str
    country: str
    category: str
    url: str
    parser: Callable[[Any, str, str, str], Iterable[Lead]]
    pdf_links: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Location + category ordering (priority: Delhi > India > Dubai > UK)
# ---------------------------------------------------------------------------

LOCATION_ORDER = {"Delhi": 0, "India": 1, "Dubai": 2, "UK": 3}
CATEGORY_ORDER = {"Realtors": 0, "Doctors": 1, "Jewellers": 2, "Cars": 3, "Directories": 4}

PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-()]*)?(?:\d{2,5}[\s\-()]*){3,}")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PRICE_RE = re.compile(r"(?:£|₹|AED|INR|USD)\s?[\d,]+")


def clean(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def has_contact(lead: "Lead") -> bool:
    return bool(lead.phone or lead.email)


def sort_leads_contact_first(leads: list["Lead"]) -> list["Lead"]:
    """Stable sort: leads with a phone/email float to the top."""
    return sorted(leads, key=lambda l: not has_contact(l))


def first_text(node, *selectors) -> str:
    for sel in selectors:
        try:
            for el in node.css(sel):
                t = clean(el.text)
                if t:
                    return t
        except Exception:
            continue
    return ""


def extract_phone(text: str) -> str:
    m = PHONE_RE.search(text or "")
    return m.group(0).strip() if m else ""


def extract_email(text: str) -> str:
    m = EMAIL_RE.search(text or "")
    return m.group(0).strip() if m else ""


def href_of(el) -> str:
    try:
        return el.attrib.get("href", "")
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------

def parse_rightmove(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """Rightmove UK - property listings, each card carries an agent."""
    cards = page.css("a.propertyCard-link")
    seen = set()
    for link in cards:
        card = link.parent
        url = "https://www.rightmove.co.uk" + href_of(link)
        if url in seen:
            continue
        seen.add(url)
        text = clean(card.get_all_text())
        address = first_text(card, "address", "[data-testid=property-address]") or "-"
        price = PRICE_RE.search(text)
        h2 = card.css("h2").first
        l = Lead(
            name=clean(h2.text) if h2 else address.split(",")[0],
            category=category,
            location=address,
            country=country,
            website=url,
            source="rightmove.co.uk",
            notes=f"{price.group(0) if price else ''} | {text[:160]}",
        )
        yield l


def parse_onthemarket(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """OnTheMarket UK - property detail links with prices."""
    seen = set()
    for a in page.css("a[href*='/details/']"):
        url = a.urljoin(href_of(a))
        if url in seen:
            continue
        seen.add(url)
        parent_text = clean(a.parent.get_all_text()[:400]) if a.parent else ""
        price = PRICE_RE.search(parent_text)
        name = clean(a.text) or parent_text[:80]
        l = Lead(
            name=name[:120] or url,
            category=category,
            location=location,
            country=country,
            website=url,
            source="onthemarket.com",
            notes=f"{price.group(0) if price else ''} | {parent_text[:160]}",
        )
        yield l


def parse_practo(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """Practo India - doctor listing cards (Delhi/India)."""
    for card in page.css("div.listing-doctor-card"):
        doc_link = card.css("a[href*='/doctor/']").first or card
        profile = href_of(doc_link)
        name = first_text(card, "h2[data-qa-id=doctor_name]", "h2") or "-"
        specialty = first_text(card, "div.u-d-flex span") or "-"
        experience = first_text(card, "[data-qa-id=doctor_experience]")
        locality = first_text(card, "[data-qa-id=practice_locality]").rstrip(",")
        l = Lead(
            name=name,
            category=category,
            location=f"{locality}, {location}" if locality else location,
            country=country,
            website="https://www.practo.com" + profile if profile.startswith("/") else profile,
            source="practo.com",
            notes=f"{specialty} | {experience}",
        )
        yield l


def parse_99acres(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """99acres India - real estate listings; uses JSON-LD blocks when present."""
    yielded = False
    for script in page.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text)
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            item_type = str(item.get("@type", ""))
            name = item.get("name") or item.get("headline") or ""
            if not name:
                continue
            addr = item.get("address", "")
            if isinstance(addr, dict):
                addr = ", ".join(str(addr.get(k, "")).strip() for k in
                                 ("streetAddress", "addressLocality", "addressCountry") if addr.get(k))
            l = Lead(
                name=clean(name),
                category=category,
                location=clean(str(addr)) or location,
                country=country,
                website=str(item.get("url", "")),
                source="99acres.com",
                notes=f"jsonld:{item_type}",
            )
            yield l
            yielded = True
    if yielded:
        return
    for block in page.css("[data-testid*='srp_listing_card']"):
        text = clean(block.get_all_text()[:400])
        if not text:
            continue
        phone = extract_phone(text)
        l = Lead(
            name=text.split(",")[0][:100],
            category=category,
            location=location,
            country=country,
            phone=phone,
            website=href_of(block.css("a").first) or "-",
            source="99acres.com",
            notes=text[:160],
        )
        yield l


def parse_cardekho(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """CarDekho India - used car listings in Delhi NCR (per-listing pages)."""
    seen = set()
    for a in page.css("a[href*='/used-car-details/']"):
        url = a.urljoin(href_of(a))
        if url in seen:
            continue
        seen.add(url)
        text = clean(a.parent.get_all_text()[:300]) if a.parent else clean(a.text)
        price = PRICE_RE.search(text or "")
        l = Lead(
            name=clean(a.text)[:100] or (text[:80] if text else url),
            category=category,
            location=location,
            country=country,
            website=url,
            source="cardekho.com",
            notes=f"{price.group(0) if price else ''} | {text[:160]}",
        )
        yield l
    for sel in ["div.vehicleDetailCard", "div.usedCarCard", "li.vehicle-card"]:
        for card in page.css(sel):
            text = clean(card.get_all_text()[:400])
            if not text or text in seen:
                continue
            seen.add(text)
            price = PRICE_RE.search(text)
            yield Lead(
                name=text.split("\n")[0][:100] or text[:100],
                category=category,
                location=location,
                country=country,
                website=href_of(card.css("a").first),
                source="cardekho.com",
                notes=f"{price.group(0) if price else ''} | {text[:160]}",
            )


def parse_exportersindia(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """ExportersIndia - product listing page -> company + phone via tel: links."""
    seen: set[str] = set()
    for card in page.css("h2 a.prdclk, a.prdclk, h2 a"):
        href = href_of(card)
        if "product-detail" not in href:
            continue
        url = card.urljoin(href)
        if url in seen:
            continue
        seen.add(url)
        text = clean(card.text)[:140]
        yield Lead(
            name=text or "Product listing",
            category=category,
            location=location,
            country=country,
            website=url,
            source="exportersindia.com",
            notes="Product page (follow for company + phone)",
        )


def parse_indiamart(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """IndiaMART - supplier/manufacturer directory listings."""
    for card in page.css(".prd-wrap, .product-tuple, .srp-list li, [data-product-name]"):
        name = first_text(card, "[data-product-name]", ".prd-name", "a") or clean(card.get_all_text()[:100])
        if not name:
            continue
        phone = extract_phone(card.get_all_text())
        l = Lead(
            name=name[:120],
            category=category,
            location=location,
            country=country,
            phone=phone,
            website=href_of(card.css("a").first),
            source="indiamart.com",
            notes=clean(card.get_all_text()[:160]),
        )
        yield l


def parse_propertyfinder(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """PropertyFinder UAE - Next.js __NEXT_DATA__ payload."""
    nd = page.css("script#__NEXT_DATA__").first
    if nd:
        try:
            data = json.loads(nd.text)
            props = data.get("props", {}).get("pageProps", {})
            blob = json.dumps(props)
            for m in re.finditer(r'"id":\s*"(\d{5,})".*?"title":\s*"([^"]+)"', blob[:200_000]):
                yield Lead(
                    name=clean(m.group(2)),
                    category=category,
                    location=location,
                    country=country,
                    website=f"https://www.propertyfinder.ae/en/property/{m.group(1)}",
                    source="propertyfinder.ae",
                    notes="UAE property lead",
                )
        except Exception as e:
            log.debug("propertyfinder json parse failed: %s", e)
    for card in page.css("article, [class*='card']"):
        text = clean(card.get_all_text()[:300])
        if PRICE_RE.search(text) and len(text) > 30:
            phone = extract_phone(text)
            yield Lead(
                name=text.split(",")[0][:100],
                category=category,
                location=location,
                country=country,
                phone=phone,
                website=href_of(card.css("a").first),
                source="propertyfinder.ae",
                notes=text[:160],
            )


def parse_generic(page: Any, location: str, country: str, category: str) -> Iterable[Lead]:
    """Generic fallback: anchors with meaningful text + phones/emails/prices."""
    seen = set()
    for a in page.css("a[href]"):
        text = clean(a.text)
        if len(text) < 8 or text in seen:
            continue
        seen.add(text)
        url = a.urljoin(href_of(a))
        if not url.startswith("http") or url.startswith(("javascript:", "mailto:", "tel:")):
            continue
        phone = extract_phone(text)
        email = extract_email(text)
        if not (phone or email or PRICE_RE.search(text)):
            continue
        yield Lead(
            name=text[:120],
            category=category,
            location=location,
            country=country,
            phone=phone,
            email=email,
            website=url,
            source=url.split("/")[2] if "//" in url else "-",
            notes=clean(a.parent.get_all_text()[:160]) if a.parent else "",
        )


# ---------------------------------------------------------------------------
# Source registry
# ---------------------------------------------------------------------------

SOURCES: list[Source] = [
    # ---- DELHI (priority 1) ----
    Source("practo-delhi-doctors", "Practo - Doctors in Delhi", "Delhi", "India", "Doctors",
           "https://www.practo.com/delhi/doctors?specialization=General%20Physician", parse_practo),
    Source("99acres-delhi", "99acres - Real Estate Delhi", "Delhi", "India", "Realtors",
           "https://www.99acres.com/real-estate-in-delhi-ffid", parse_99acres),
    Source("cardekho-delhi-used", "CarDekho - Used Cars Delhi NCR", "Delhi", "India", "Cars",
           "https://www.cardekho.com/used-cars+in+delhi-ncr", parse_cardekho),
    Source("cardekho-delhi-new", "CarDekho - New Cars Delhi", "Delhi", "India", "Cars",
           "https://www.cardekho.com/delhi/cars", parse_cardekho),
    Source("exportersindia-delhi-jewellery", "ExportersIndia - Jewellers Delhi", "Delhi", "India", "Jewellers",
           "https://www.exportersindia.com/delhi/gold-jewellery.htm", parse_exportersindia),

    # ---- INDIA (priority 2) ----
    Source("practo-india-doctors", "Practo - Doctors Mumbai", "Mumbai", "India", "Doctors",
           "https://www.practo.com/mumbai/doctors?specialization=General%20Physician", parse_practo),
    Source("exportersindia-gold", "ExportersIndia - Gold Jewellery Suppliers", "All India", "India", "Jewellers",
           "https://www.exportersindia.com/indian-suppliers/gold-jewellery.htm", parse_exportersindia),
    Source("exportersindia-realtors", "ExportersIndia - Property Dealers India", "All India", "India", "Realtors",
           "https://www.exportersindia.com/indian-suppliers/property-dealers.htm", parse_exportersindia),

    # ---- DUBAI (priority 3) ----
    Source("propertyfinder-dubai", "PropertyFinder - Rent Dubai", "Dubai", "UAE", "Realtors",
           "https://www.propertyfinder.ae/en/search?c=2&l=9038&ob=4", parse_propertyfinder),
    Source("propertyfinder-dubai-sale", "PropertyFinder - Buy Dubai", "Dubai", "UAE", "Realtors",
           "https://www.propertyfinder.ae/en/search?c=1&l=9038&ob=4", parse_propertyfinder),

    # ---- UK (priority 4) ----
    Source("rightmove-london", "Rightmove - London Property", "London", "UK", "Realtors",
           "https://www.rightmove.co.uk/property-for-sale/find.html?locationIdentifier=REGION%5E87490",
           parse_rightmove),
    Source("onthemarket-london", "OnTheMarket - London Property", "London", "UK", "Realtors",
           "https://www.onthemarket.com/for-sale/property/london/", parse_onthemarket),
]

PDF_DIRECTORIES: list[tuple[str, str, str]] = [
    ("Delhi", "Directories",
     "https://www.practo.com/delhi/doctors",
     "Practo Delhi doctor directory (bookable, has clinics + fees)"),
    ("India", "Directories",
     "https://dir.indiamart.com/",
     "IndiaMART - largest Indian B2B supplier directory"),
    ("Dubai", "Directories",
     "https://www.propertyfinder.ae/en/agents",
     "PropertyFinder UAE agent directory"),
    ("UK", "Directories",
     "https://www.rightmove.co.uk/estate-agents/find.html",
     "Rightmove UK estate agent directory"),
]


# ---------------------------------------------------------------------------
# Fetch + extract pipeline (async, concurrent)
# ---------------------------------------------------------------------------

class CostTracker:
    def __init__(self) -> None:
        self.bytes_fetched: dict[str, int] = {}
        self.requests: dict[str, int] = {}
        self.t0 = time.time()

    def record(self, source_key: str, size: int) -> None:
        self.bytes_fetched[source_key] = self.bytes_fetched.get(source_key, 0) + size
        self.requests[source_key] = self.requests.get(source_key, 0) + 1

    def total_tokens(self) -> int:
        return sum(self.bytes_fetched.values()) // 4

    def report_md(self) -> str:
        lines = ["# Token & Bandwidth Cost (Scrapling)", ""]
        lines.append("Method: Scrapling static fetcher (curl-cffi, no browser).")
        lines.append("Token estimate: 1 token ~= 4 bytes of fetched HTML.")
        lines.append("")
        lines.append("| Source | Requests | Bytes fetched | Est. tokens |")
        lines.append("|---|---|---|---|")
        for key, size in sorted(self.bytes_fetched.items(), key=lambda kv: -kv[1]):
            lines.append(f"| {key} | {self.requests[key]} | {size:,} | {size // 4:,} |")
        total_bytes = sum(self.bytes_fetched.values())
        lines.append(f"| **TOTAL** | **{sum(self.requests.values())}** | **{total_bytes:,}** | **{total_bytes // 4:,}** |")
        lines.append("")
        lines.append(f"Wall time: {time.time() - self.t0:.1f}s")
        return "\n".join(lines)


async def enrich_exportersindia(leads: list[Lead], cost: CostTracker, depth: int, source_key: str) -> None:
    """Fetch product pages and pull tel:/mailto:/company-slug contact data."""
    candidates = [l for l in leads if "product-detail" in l.website][:depth]
    for l in candidates:
        try:
            resp = await AsyncFetcher.get(l.website, timeout=25, headers=UA_HEADERS)
            cost.record(source_key, len(resp.html_content))
            html = resp.html_content
            phones = re.findall(r'tel:([^"\']+)', html)
            if phones:
                l.phone = clean(phones[0])
            mails = EMAIL_RE.findall(html)
            mails = [m for m in mails if "exportersindia" not in m.lower() and "sentry" not in m.lower()]
            if mails:
                l.email = clean(mails[0])
            company = re.search(r'exporter_company\s*=\s*"([^"]+)"', html)
            if company:
                l.name = clean(company.group(1)) or l.name
            slug = re.search(r'https://www\.exportersindia\.com/([a-z0-9-]+)/', html)
            if slug and slug.group(1) not in ("indian-suppliers", "product-detail"):
                l.website = f"https://www.exportersindia.com/{slug.group(1)}/"
            l.notes = "Phone + company enriched from product page"
        except Exception as e:
            log.debug("enrich failed for %s: %s", l.website, str(e)[:80])
        await asyncio.sleep(0.2)


async def enrich_contacts(leads: list[Lead], cost: CostTracker, depth: int, source_key: str) -> None:
    """Generic contact enrichment: fetch each lead's detail page and pull the
    first tel:/mailto:/phone the page exposes. Leads without any contact
    detail are the targets, so the ones that come back enriched are exactly
    the leads a salesperson can actually call."""

    def valid_phone(p: str) -> bool:
        d = re.sub(r"\D", "", p)
        return 8 <= len(d) <= 13

    def site_owned(email: str, website: str) -> bool:
        dom = email.split("@")[-1].lower()
        return dom in (website or "").lower() or dom in source_key.lower()

    targets = [l for l in leads if not has_contact(l) and str(l.website).startswith("http")][:depth]
    for l in targets:
        try:
            resp = await AsyncFetcher.get(l.website, timeout=20, headers=UA_HEADERS)
            cost.record(source_key, len(resp.html_content))
            html = resp.html_content[:300_000]
            tel = [t for t in re.findall(r'tel:([^"\'<>]+)', html) if valid_phone(t)]
            if tel:
                l.phone = clean(tel[0])
            mails = EMAIL_RE.findall(html)
            mails = [m for m in mails
                     if "sentry" not in m.lower()
                     and not m.lower().endswith((".png", ".jpg", ".webp", ".gif"))
                     and not site_owned(m, l.website)]
            if mails:
                l.email = clean(mails[0])
            if not (l.phone or l.email):
                ctx = re.search(
                    r'(?:call|phone|contact|mobile|number)[^0-9]{0,40}'
                    r'((?:\+?\d{1,3}[\s\-]?)?\d{3,5}[\s\-]?\d{3,5}[\s\-]?\d{3,5})',
                    html, re.I)
                if ctx and valid_phone(ctx.group(1)):
                    l.phone = clean(ctx.group(1))
            if has_contact(l):
                l.notes = f"Contact verified on detail page | {l.notes}" if l.notes else "Contact verified on detail page"
        except Exception as e:
            log.debug("contact enrich failed for %s: %s", l.website, str(e)[:70])
        await asyncio.sleep(0.15)


async def fetch_source(src: Source, cost: CostTracker, max_pages: int, crawl_depth: int = 8, contact_depth: int = 6) -> tuple[Source, list[Lead], list[str]]:
    leads: list[Lead] = []
    pdfs: list[str] = []
    for page_no in range(1, max_pages + 1):
        url = src.url if page_no == 1 else paginate(src, page_no)
        if url is None:
            break
        try:
            resp = await AsyncFetcher.get(url, timeout=25, headers=UA_HEADERS)
            cost.record(src.key, len(resp.html_content))
            if resp.status != 200:
                log.warning("[%s] status %s", src.key, resp.status)
                continue
            for lead in src.parser(resp, src.location, src.country, src.category):
                leads.append(lead)
            for m in re.finditer(r'https?://[^"\'\s]+\.pdf(?:\?[^"\'\s]*)?', resp.html_content):
                pdfs.append(m.group(0))
            if page_no > 1 and len(leads) < 5:
                break
        except Exception as e:
            log.warning("[%s] page %s failed: %s", src.key, page_no, str(e)[:100])
            break
            if page_no > 1:
                await asyncio.sleep(0.4)
    if "exportersindia" in src.key:
        await enrich_exportersindia(leads, cost, crawl_depth, src.key)
    if contact_depth > 0:
        await enrich_contacts(leads, cost, contact_depth, src.key)
    leads.sort(key=lambda l: not has_contact(l))
    return src, leads, pdfs


def paginate(src: Source, page_no: int) -> str | None:
    if "rightmove.co.uk" in src.url and "find.html" in src.url:
        return src.url + f"&index={24 * (page_no - 1)}"
    if "onthemarket" in src.url:
        return src.url + f"&page={page_no}"
    if "99acres" in src.url:
        return src.url.replace("-ffid", f"-{page_no}") if page_no > 1 else src.url
    return None


# ---------------------------------------------------------------------------
# Markdown output
# ---------------------------------------------------------------------------

def dedupe(leads: list[Lead]) -> list[Lead]:
    seen: set[str] = set()
    out = []
    for l in leads:
        key = (l.name.lower(), l.website).__hash__()
        name_key = l.name.lower().strip()
        if name_key in seen:
            continue
        seen.add(name_key)
        out.append(l)
    return out


def write_source_md(src: Source, leads: list[Lead], pdfs: list[str], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{src.key}.md"
    lines = [
        f"# {src.label}",
        "",
        f"- **Category:** {src.category}",
        f"- **Location:** {src.location}, {src.country}",
        f"- **Source:** {src.url}",
        f"- **Leads found:** {len(leads)}",
        "",
        "## Leads",
        "",
        "| Name | Category | Location | Phone | Email | Address | Link | Source |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for l in leads:
        lines.append(l.to_md_row())
    if pdfs:
        lines += ["", "## PDFs & Documents", ""]
        for p in sorted(set(pdfs)):
            lines.append(f"- {p}")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_master_md(all_data: list[tuple[Source, list[Lead], list[str]]], out_dir: Path) -> Path:
    path = out_dir / "LEADS_MASTER.md"
    total = sum(len(leads) for _, leads, _ in all_data)
    lines = [
        "# Dynamisers - Master Lead List",
        "",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} via Scrapling static fetcher",
        f"Total leads: {total}",
        "",
        "Sorted by priority location: **Delhi > India > Dubai > UK**, then category.",
        "",
        "## Quick Index",
        "",
        "| Location | Category | Leads | File |",
        "|---|---|---|---|",
    ]
    for src, leads, _ in sorted(all_data, key=lambda t: (LOCATION_ORDER.get(t[0].location, 9), CATEGORY_ORDER.get(t[0].category, 9))):
        lines.append(f"| {src.location} | {src.category} | {len(leads)} | {src.key}.md |")
    lines += ["", "---", ""]
    current_loc = None
    for src, leads, _ in sorted(all_data, key=lambda t: (LOCATION_ORDER.get(t[0].location, 9), CATEGORY_ORDER.get(t[0].category, 9))):
        if src.location != current_loc:
            current_loc = src.location
            lines += ["", f"## {current_loc}, {src.country}", ""]
        lines += [f"### {src.label} ({len(leads)} leads)", ""]
        if leads:
            lines += ["| Name | Category | Location | Phone | Email | Address | Link | Source |",
                      "|---|---|---|---|---|---|---|---|"]
            for l in leads:
                lines.append(l.to_md_row())
            lines.append("")
        else:
            lines.append("_No leads captured from this source._")
            lines.append("")
    pdf_lines = ["", "---", "", "## Directories & PDFs", "",
                 "Curated directory links and any PDF documents found during scraping:", ""]
    seen_pdf = set()
    for _, _, pdfs in all_data:
        for p in pdfs:
            if p not in seen_pdf:
                seen_pdf.add(p)
                pdf_lines.append(f"- {p}")
    for loc, cat, url, note in PDF_DIRECTORIES:
        pdf_lines.append(f"- **[{cat} - {loc}]** {url} - {note}")
    lines += pdf_lines
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description="Dynamisers lead scraper (Scrapling)")
    ap.add_argument("--location", choices=[k.lower() for k in LOCATION_ORDER], help="filter by location")
    ap.add_argument("--category", choices=[k.lower() for k in CATEGORY_ORDER], help="filter by category")
    ap.add_argument("--max-pages", type=int, default=2, help="max result pages per source")
    ap.add_argument("--crawl-depth", type=int, default=12, help="product pages to crawl per exportersindia source")
    ap.add_argument("--contact-depth", type=int, default=6, help="detail pages to crawl per source for phone/email lookup (0 disables)")
    ap.add_argument("--out-dir", default="leads", help="output directory for markdown files")
    ap.add_argument("--limit", type=int, default=0, help="hard cap on leads per source (0 = no cap)")
    args = ap.parse_args()

    sources = SOURCES
    if args.location:
        loc = args.location.capitalize()
        sources = [s for s in sources if s.location == loc]
    if args.category:
        cat = args.category.capitalize()
        sources = [s for s in sources if s.category == cat]
    if not sources:
        ap.error("no sources matched the filter")

    out_dir = Path(args.out_dir)
    cost = CostTracker()
    results: list[tuple[Source, list[Lead], list[str]]] = []

    async def run_all() -> None:
        for src in sources:
            _, leads, pdfs = await fetch_source(src, cost, args.max_pages, args.crawl_depth, args.contact_depth)
            if args.limit and len(leads) > args.limit:
                leads = leads[: args.limit]
            results.append((src, leads, pdfs))
            log.info("[%s] captured %d leads, %d pdf links", src.key, len(leads), len(pdfs))

    asyncio.run(run_all())

    for src, leads, pdfs in results:
        path = write_source_md(src, leads, pdfs, out_dir)
        log.info("wrote %s", path)
    master = write_master_md(results, out_dir)
    log.info("wrote %s", master)

    cost_path = out_dir / "TOKEN_COSTS.md"
    cost_path.write_text(cost.report_md(), encoding="utf-8")
    log.info("wrote %s", cost_path)


if __name__ == "__main__":
    main()

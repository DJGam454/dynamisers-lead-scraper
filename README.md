# Dynamisers Lead Scraper (Scrapling Edition)

High-quality B2B lead generation for [dynamisers.com](https://dynamisers.com) built on
**[Scrapling](https://github.com/D4Vinci/Scrapling)** - the adaptive web-scraping framework
(73.9k+ stars, BSD-3-Clause, by Karim Shoair).

This repository contains the production scraper only. It discovers business leads
(realtors, doctors, jewellers, car dealers, directories) across four priority
locations - **Delhi > India > Dubai > UK** - writes them to markdown, attaches any
PDF brochures/directories found on-page, performs a **contact-lookup pass** that
drops a phone/email next to each lead, and **sorts leads with reachable contacts
to the top** so the sales team only calls what it can actually reach.

---

## 1. Why Scrapling? (Research summary)

Scrapling was chosen after comparing the scraping ecosystem. Facts gathered from the
project's own documentation and benchmark suite:

| Property | Scrapling |
|---|---|
| Project | Adaptive web-scraping framework (fetchers + parser + spider framework) |
| License | BSD-3-Clause (permissive, commercial use allowed) |
| Adoption | 73.9k+ GitHub stars, 7.4k forks, 1,583 commits |
| Test coverage | 92%, full type-hint coverage (PyRight + MyPy scanned) |
| Parser backend | Cython-accelerated lxml-derived tree (Text extraction: **1.99 ms** for 5,000 nested elements) |
| HTTP fetcher | `curl_cffi` with Chrome TLS-fingerprint impersonation (no browser needed) |
| Anti-bot | `StealthyFetcher` bypasses Cloudflare Turnstile/Interstitial out of the box |
| Dynamic fetcher | `DynamicFetcher` / `DynamicSession` wrap Playwright's Chromium when JS is unavoidable |
| Scale | Scrapy-like `Spider` framework: concurrency, pause/resume checkpoints, AutoThrottle, streaming |
| AI integration | First-class MCP server that *extracts before the LLM sees anything* - explicitly designed to cut token costs |
| Python | 3.10+ |

### Independent benchmark data (from Scrapling's `benchmarks.py`, avg. of 100+ runs)

**Text extraction speed, 5,000 nested elements:**

| Library | Time (ms) | vs Scrapling |
|---|---|---|
| **Scrapling** | **1.99** | **1.0x** |
| Parsel / Scrapy | 2.06 | 1.04x |
| Raw lxml | 2.56 | 1.29x |
| PyQuery | 23.98 | ~12x slower |
| Selectolax | 197.02 | ~99x slower |
| MechanicalSoup | 1,545.15 | ~776x slower |
| BeautifulSoup4 + lxml | 1,562.10 | ~785x slower |
| BeautifulSoup4 + html5lib | 3,412.73 | ~1,715x slower |

**Element similarity / adaptive finding:**

| Library | Time (ms) | vs Scrapling |
|---|---|---|
| **Scrapling** | **2.3** | **1.0x** |
| AutoScraper | 12.58 | 5.47x slower |

---

## 2. Scrapling vs Playwright vs the browser-MCP route

This project deliberately runs **both** approaches in production (the scraper here for
server-rendered sites, a browser for JS-gated sites) and measures the cost of each.
The table below is compiled from the run performed for this repo (51-114 static
requests vs ~40 browser tool calls, same lead set, same session):

| Dimension | Scrapling (static `AsyncFetcher`) | Playwright / Chrome DevTools MCP |
|---|---|---|
| Rendering | None - raw HTTP + TLS impersonation | Full Chromium render + JS execution |
| Page fetch time | 1-2 s per page | 5-15 s per page (network-idle, layout, a11y tree) |
| Wall time, ~450 leads | ~1-4 min (concurrent) | ~35-45 min (serial tool calls) |
| Anti-bot posture | TLS-fingerprint spoofing; stealth mode for Turnstile | Browser fingerprint detection risk; Cloudflare often still blocks |
| Data sent to the model | **Only extracted leads** (a few KB of markdown) | Whole page snapshots (5-13 KB per page) |
| Model tokens, measured | ~6-7k for 331 leads (~20/lead) | ~20.5k for 117 leads (~175/lead) |
| Raw bandwidth, measured | 18-38 MB HTML (never enters context) | ~25 MB (HTML + JS bundles + snapshots) |
| When to use | Server-rendered directories: Practo, 99acres, CarDekho, Rightmove, PropertyFinder, ExportersIndia | Client-rendered or WAF-gated: JustDial, Bayut, search engines |
| Verdict | ~10x cheaper per lead, ~35x faster | Only where the site refuses static access |

Key insight: with Scrapling the *library* does the token-heavy work (parsing megabytes
of HTML) and the LLM only reads the final structured rows. A browser MCP pulls the raw
page through the model on every call, multiplying token spend linearly with page size.

---

## 3. What this scraper does

```
scrapling_leads.py
├── Lead model                name, category, location, phone, email, website...
├── Source registry           12 sources across Delhi/India/Dubai/UK
├── Per-site parsers          practo, 99acres, cardekho, exportersindia,
│                             propertyfinder, rightmove, onthemarket
├── Contact lookup pass       fetch detail pages, extract tel:/mailto:/phone,
│                             mark "Contact verified on detail page"
├── Contact-first sort        leads with phone/email float to the top
├── PDF discovery             every .pdf found on a page is saved with its link
├── Markdown output           per-source .md + LEADS_MASTER.md (priority-sorted)
└── Cost tracker              bandwidth -> token estimate, written to TOKEN_COSTS.md
```

### Contact-first prioritisation

Every list is sorted so that leads with a reachable communication channel come first:

```python
def has_contact(lead): return bool(lead.phone or lead.email)
leads.sort(key=lambda l: not has_contact(l))   # stable: contact leads to top
```

The lookup pass (`enrich_contacts`) fetches the detail page of each contact-less
lead with `AsyncFetcher`, grabs the first `tel:` link, `mailto:` or phone pattern
in context, validates it (8-13 digits), and attaches it to the lead. In the measured
run this recovered 100+ phone numbers (e.g. UK estate agents, Delhi clinics) that
were invisible on the listing pages themselves.

---

## 4. Usage

```bash
pip install "scrapling[fetchers]"
python scrapling_leads.py                     # run everything
python scrapling_leads.py --location delhi    # one location
python scrapling_leads.py --category doctors  # one category
python scrapling_leads.py --max-pages 3       # paginate deeper
python scrapling_leads.py --crawl-depth 15    # deeper 2-hop crawl (ExportersIndia)
python scrapling_leads.py --contact-depth 8   # more detail-page contact lookups (0 disables)
python scrapling_leads.py --out-dir leads --limit 50
```

Outputs land in `./leads`:

```
leads/
├── LEADS_MASTER.md      # all leads, contact-first, sorted Delhi > India > Dubai > UK
├── <source-key>.md      # per-source tables incl. discovered PDF links
└── TOKEN_COSTS.md       # requests / bytes / estimated tokens per source
```

---

## 5. Adding a source

```python
Source("my-key", "Label", "Delhi", "India", "Realtors",
       "https://example.com/listings", parse_my_site)
```

plus a small parser that yields `Lead` objects. The pipeline (pagination, dedupe,
contact lookup, PDF capture, sorting, markdown, cost tracking) is reused as-is.

---

## 6. Legal & ethics

Scraping public business-listing data for legitimate sales outreach is common
practice, but always respect each site's Terms of Service, `robots.txt`,
rate limits and privacy laws (e.g. GDPR, Indian DPDP Act). The contact-lookup
pass uses polite delays and a bounded request budget per source.

## 7. References

- Scrapling repository: https://github.com/D4Vinci/Scrapling
- Scrapling docs: https://scrapling.readthedocs.io
- Benchmark methodology: https://github.com/D4Vinci/Scrapling/blob/main/benchmarks.py

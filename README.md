# Scrapling Lead Scraper

High-quality B2B lead generation for lead-sales workflows built on
**[Scrapling](https://github.com/D4Vinci/Scrapling)** - the adaptive web-scraping framework
(73.9k+ GitHub stars, BSD-3-Clause, by Karim Shoair).

This repository contains the production scraper only. It discovers business leads
(realtors, doctors, jewellers, car dealers, directories) across four priority
locations - **Delhi > India > Dubai > UK** - writes them to markdown, attaches any
PDF brochures/directories found on-page, performs a **contact-lookup pass** that
drops a phone/email next to each lead, and **sorts leads with reachable contacts
to the top** so the sales team only calls what it can actually reach.

---

## 1. What Scrapling is (and is not)

Scrapling is an **adaptive web-scraping framework**: it bundles a parsing engine, three
tiers of fetchers, and a Scrapy-style crawling framework in one library. Its own docs
stress that it is *not a wrapper* - the fetchers use engines (curl_cffi, Playwright)
only as transport, and add scraping-specific features those engines do not have.

Sources researched for this README:

- Scrapling repository and README: https://github.com/D4Vinci/Scrapling
- Official docs, "Fetchers basics": https://scrapling.readthedocs.io/en/latest/fetching/choosing.html
- Official docs, "Adaptive scraping": https://scrapling.readthedocs.io/en/latest/parsing/adaptive.html
- Official docs, "Spiders architecture" (incl. Scrapy comparison): https://scrapling.readthedocs.io/en/latest/spiders/architecture.html
- Benchmark methodology: https://github.com/D4Vinci/Scrapling/blob/main/benchmarks.py

---

## 2. How Scrapling differs from everything else (researched)

### 2.1 Three fetcher tiers - one API, one parser

Scrapling is the only library we found that serves all three workloads from the same
parser API (`Response`/`Selector`). The official docs compare the tiers as follows:

| Feature | `Fetcher` (static) | `DynamicFetcher` | `StealthyFetcher` |
|---|---|---|---|
| Relative speed | Rabbit rabbit rabbit rabbit rabbit | Rabbit rabbit rabbit | Rabbit rabbit rabbit |
| Stealth | Star star | Star star star | Star star star star star |
| Anti-bot options | Star star | Star star star | Star star star star star |
| JavaScript loading | No | Yes | Yes |
| Memory usage | Star | Star star star | Star star star |
| Best used for | HTTP-only scraping | Dynamically loaded sites, small automation | Dynamically loaded + protected sites |
| Browser / engine | None (curl_cffi HTTP) | Chromium / Chrome via Playwright | Chromium / Chrome via Playwright |

Consequences for this project:

- Server-rendered lead sources (Practo, 99acres, CarDekho, Rightmove, OnTheMarket,
  ExportersIndia, PropertyFinder) are scraped with plain `AsyncFetcher` - no browser,
  milliseconds per page, and concurrent.
- The browser tier exists when needed - `StealthyFetcher` can solve Cloudflare
  Turnstile/interstitial out of the box, and `DynamicFetcher` captures background
  XHR/fetch responses (`response.captured_xhr`), which no other Python scraping
  library offers as a first-class feature.
- Browser sessions stay open across requests (`FetcherSession`, `DynamicSession`,
  `StealthySession`) with proxy rotation, ad/domain blocking, and DNS-leak prevention.

### 2.2 Adaptive parsing - the feature nobody else has

Playwright, Selenium, Puppeteer, Scrapy and BeautifulSoup all share the same
weakness: **selectors break when the site changes its layout**. Scrapling's adaptive
feature is the only maintained solution we found that solves this without an LLM.

Mechanics (from the docs):

1. **Save phase** - select an element with `auto_save=True` (or `page.save(el, id)`).
   Scrapling fingerprints it: tag name, text, attribute names/values (order included),
   siblings, path, and the parent's tag/attributes/text - stored in SQLite, keyed by
   domain.
2. **Match phase** - when the selector later returns nothing, call the same selector
   with `adaptive=True` (or `retrieve` + `relocate`). Scrapling compares every element
   on the new page against the saved fingerprint and returns the highest-similarity
   match - no AI, no human maintenance.

The docs demonstrate this end-to-end using the Wayback Machine: a Chrome-generated
StackOverflow selector from the 2010 design still locates the same button on the
current (redesigned) site, unchanged code.

For a lead scraper this is the difference between a script that dies the day a
directory restyles and one that keeps running unattended - directly relevant to
scheduled lead refreshes.

### 2.3 Spider framework vs Scrapy (official comparison)

Scrapling's spider system is Scrapy-inspired, so the docs ship a mapping table.
Notable deltas in Scrapling's favour:

| Capability | Scrapy | Scrapling |
|---|---|---|
| Parser backend | Parsel | Scrapling parser (~2x faster text extraction, see 2.5) |
| Sessions | Single HTTP session | Multiple named sessions per spider (HTTP + stealth browser routed per request via `sid`) |
| Blocked-response handling | Custom middleware | Built-in `is_blocked()` + retry hooks |
| Streaming items | Not available | `async for item in spider.stream()` |
| Pause/resume | JOBDIR | `crawldir` checkpoints with atomic writes |
| Development mode | Via middleware | Built-in response cache - replay saved responses while iterating on parsers |
| Export | Feed exports | `to_json()`, `to_jsonl()`, `to_csv()`, `to_xml()` |
| Ready-made crawlers | General templates | `CrawlSpider`, `SitemapSpider`, `XMLFeedSpider`, `CSVFeedSpider`, **`ShopifySpider`** |

Where Scrapy still leads: its middleware/pipeline ecosystem and battle-tested
operational maturity over a decade of production use - relevant only if you already
run Scrapy at scale.

### 2.4 TLS impersonation without a browser

`Fetcher` impersonates the Chrome TLS fingerprint via curl_cffi - the same signal
anti-bot systems use to block plain `requests`/`httpx`. You get "browser-grade" TLS
negotiation at plain-HTTP speed and memory cost. This is precisely why JustDial-class
WAFs can be bypassed at the HTTP layer on some sites, while Playwright (with its
detectable browser fingerprint and automation artifacts) still gets challenged.

### 2.5 Performance benchmarks (Scrapling's own `benchmarks.py`, avg. of 100+ runs)

**Text extraction, 5,000 nested elements:**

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

**Element similarity / adaptive matching:** Scrapling 2.3 ms vs AutoScraper 12.58 ms
(~5.5x slower).

Caveat: benchmarks come from the project itself - treat as indicative, not impartial.
But they align with what we observed: parsing is never the bottleneck in this pipeline.

### 2.6 Token economics - built for AI agents

Scrapling ships an MCP server whose documented purpose is to *extract targeted
content before passing it to an LLM*, "thereby speeding up operations and reducing
costs by minimizing token usage". That design decision is the whole story of the
cost table in section 3: the library does the megabytes of parsing; the model only
sees structured rows.

---

## 3. Scrapling vs browser tooling (Playwright / DevTools MCP) - measured

This project deliberately runs both approaches (the static scraper in this repo +
a browser session for JS-gated sites) and measures each. Numbers below are from
the run documented in `TOKEN_COSTS.md`:

| Dimension | Scrapling (static `AsyncFetcher`) | Playwright / Chrome DevTools MCP |
|---|---|---|
| Rendering | None - HTTP + TLS impersonation | Full Chromium render + JS execution |
| Page fetch time | 1-2 s, concurrent | 5-15 s per page (network-idle + a11y tree) |
| Wall time, ~450 leads | ~1-4 min (all sources concurrent) | ~35-45 min (serial tool calls) |
| Anti-bot posture | TLS-fingerprint spoofing; stealth tier for Turnstile | Detectable browser; Cloudflare often still blocks (observed: yell.com 403 in-browser) |
| Data sent to the model | Only extracted leads (KB of markdown) | Whole page snapshots (5-13 KB each) |
| Model tokens, measured | ~6-7k for 331 leads (~20/lead) | ~20.5k for 117 leads (~175/lead) |
| Raw bandwidth, measured | 18-38 MB HTML (never enters model context) | ~25 MB (HTML + JS + snapshots) |
| Verified phones | `tel:`-link crawl (100+ recovered) | Only where a site renders them; Bayut gates behind clicks |
| When to use | Server-rendered directories | Client-rendered / WAF-gated sites only |

**The core insight:** with Scrapling the *library* absorbs the token-heavy work, and
the LLM reads only the final rows. A browser MCP streams raw pages through the model
on every call, multiplying token spend linearly with page size.

### Where the browser still wins

Be fair to the tooling: Playwright/Selenium/Puppeteer are *general-purpose browser
automation* (clicking, form-filling, screenshots, PDF capture, UI testing) and remain
the right tool for (a) sites that render everything client-side, (b) sites behind
interactive challenges, (c) workflows needing real user interaction. That is exactly
how this project uses them - and in that role they complement Scrapling instead of
competing with it.

---

## 4. What this scraper does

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

## 5. Usage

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

## 6. Adding a source

```python
Source("my-key", "Label", "Delhi", "India", "Realtors",
       "https://example.com/listings", parse_my_site)
```

plus a small parser that yields `Lead` objects. The pipeline (pagination, dedupe,
contact lookup, PDF capture, sorting, markdown, cost tracking) is reused as-is.

---

## 7. Legal & ethics

Scraping public business-listing data for legitimate sales outreach is common
practice, but always respect each site's Terms of Service, `robots.txt`,
rate limits and privacy laws (e.g. GDPR, Indian DPDP Act). The contact-lookup
pass uses polite delays and a bounded request budget per source.

## 8. References

- Scrapling repository: https://github.com/D4Vinci/Scrapling
- Scrapling docs: https://scrapling.readthedocs.io
- Fetchers basics (tier comparison): https://scrapling.readthedocs.io/en/latest/fetching/choosing.html
- Adaptive scraping: https://scrapling.readthedocs.io/en/latest/parsing/adaptive.html
- Spiders architecture (Scrapy comparison): https://scrapling.readthedocs.io/en/latest/spiders/architecture.html
- Benchmark methodology: https://github.com/D4Vinci/Scrapling/blob/main/benchmarks.py

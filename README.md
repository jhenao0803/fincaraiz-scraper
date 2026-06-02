# fincaraiz-scraper

Web scraper for [fincaraiz.com.co](https://www.fincaraiz.com.co) that extracts apartment listings for sale in Medellín, Colombia.

## What it extracts

| Field | Description |
|---|---|
| `titulo` | Listing title |
| `precio` | Sale price (COP) |
| `area_m2` | Area in square meters |
| `habitaciones` | Number of bedrooms |
| `banos` | Number of bathrooms |
| `ubicacion` | Full address or neighborhood |
| `latitud` | GPS latitude |
| `longitud` | GPS longitude |
| `url` | Direct link to the listing |

## How it works

The site is built with **Next.js**, so all listing data is embedded as JSON in a `<script id="__NEXT_DATA__">` tag on every page — no CSS selectors needed. The scraper reads that JSON directly, which is faster and more stable than DOM scraping.

```
props.pageProps.fetchResult.searchFast.data  →  array of listings
props.pageProps.fetchResult.searchFast.paginatorInfo  →  pagination metadata
```

If that path ever changes (site redesign), the scraper falls back to collecting property links from the rendered DOM and visiting each one individually.

## Project structure

```
fincaraiz-scraper/
├── scraper.py      — Playwright orchestration, pagination, CSV output
├── parsers.py      — __NEXT_DATA__ extraction and per-field parsers
├── utils.py        — Rotating user agents, async delays, logging
└── requirements.txt
```

## Setup

**1. Install dependencies**
```bash
pip install playwright
playwright install chromium
```

**2. Run**
```bash
python3 scraper.py
```

Output is saved to `data/apartamentos_medellin_<timestamp>.csv`.

## Configuration

Edit the constants at the top of `scraper.py`:

| Variable | Default | Description |
|---|---|---|
| `MAX_PAGES` | `600` | Upper page limit (time limit stops first) |
| `MAX_RUNTIME_HOURS` | `9.0` | Stop after this many hours |
| `CHECKPOINT_EVERY` | `20` | Save a backup CSV every N pages |
| `BASE_URL` | Medellín apartments | Change city or property type here |

## Prevent your Mac from sleeping during a long run

```bash
caffeinate -dims python3 scraper.py
```

`caffeinate` is built into macOS and keeps the system awake for as long as the scraper runs.

## Notes

- Delays of 2–5 seconds between pages to be respectful of the server
- Checkpoint file (`*_checkpoint.csv`) is saved every 20 pages as a backup
- Duplicates across pages are removed automatically before saving
- CSV is saved as UTF-8 with BOM so Excel opens it correctly on all platforms
- The site has ~10,600 listings across ~507 pages as of May 2026

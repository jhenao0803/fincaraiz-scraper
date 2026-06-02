"""
fincaraiz.com.co — Apartamentos en venta, Medellín
====================================================
Strategy
--------
1. Load each listing page with Playwright (JS-rendered via Next.js).
2. Extract __NEXT_DATA__ JSON injected by Next.js into every page.
3. Parse props.pageProps.fetchResult.searchFast.data   (fast path, no extra requests).
4. If that path is absent, collect property links from the rendered DOM and
   visit each individually to extract data from individual __NEXT_DATA__.
5. Persist results to data/apartamentos_medellin_<timestamp>.csv.

Pagination:  BASE_URL?pagina=N  (confirmed against live site)
"""

import asyncio
import csv
import json
import os
import time
from datetime import datetime
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from parsers import (
    extract_next_data,
    get_paginator_info,
    parse_listing_page,
    parse_property_page,
)
from utils import get_random_user_agent, random_delay, setup_logging

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_URL = "https://www.fincaraiz.com.co/apartamentos/venta/medellin/"
MAX_PAGES = 600          # upper bound — time limit will stop us first
MAX_RUNTIME_HOURS = 9.0  # stop gracefully after this many hours
CHECKPOINT_EVERY = 20    # write a partial CSV every N pages as backup
OUTPUT_DIR = Path("data")
CSV_FIELDS = [
    "titulo", "precio", "area_m2", "habitaciones", "banos",
    "ubicacion", "latitud", "longitud", "url",
]

# JS that collects unique property links from the current rendered DOM
_LINK_COLLECTOR_JS = """
() => {
    const seen = new Set();
    const links = [];
    for (const a of document.querySelectorAll('a[href]')) {
        const href = a.href;
        if (
            href.includes('/apartamento') ||
            href.includes('/proyectos-vivienda')
        ) {
            if (!seen.has(href)) {
                seen.add(href);
                links.push(href);
            }
        }
    }
    return links;
}
"""


# ---------------------------------------------------------------------------
# Page loading
# ---------------------------------------------------------------------------

async def _load_page(page: Page, url: str, logger) -> str:
    """Navigate to *url* and return the fully hydrated HTML."""
    try:
        await page.goto(url, wait_until="networkidle", timeout=45_000)
    except Exception:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            await page.wait_for_timeout(4_000)
        except Exception as exc:
            logger.error(f"Failed to load {url}: {exc}")
            return ""
    return await page.content()


# ---------------------------------------------------------------------------
# Per-listing-page scraping
# ---------------------------------------------------------------------------

async def scrape_listing_page(page: Page, page_num: int, logger) -> list[dict]:
    """Return all property dicts found on listing page *page_num*."""
    url = BASE_URL if page_num == 1 else f"{BASE_URL}?pagina={page_num}"
    logger.info(f"[Page {page_num}] Loading {url}")

    html = await _load_page(page, url, logger)
    if not html:
        return []

    next_data = extract_next_data(html)
    if not next_data:
        logger.warning(f"[Page {page_num}] __NEXT_DATA__ not found — skipping")
        return []

    # ── Fast path ────────────────────────────────────────────────────────
    listings = parse_listing_page(next_data)
    if listings:
        info = get_paginator_info(next_data)
        logger.info(
            f"[Page {page_num}] ✓ {len(listings)} properties extracted "
            f"(total in site: {info.get('total', '?')})"
        )
        return listings

    # Log what pageProps keys exist so failures can be diagnosed quickly
    page_props_keys = list(
        ((next_data.get("props") or {}).get("pageProps") or {}).keys()
    )
    logger.warning(
        f"[Page {page_num}] Fast-path failed. pageProps keys: {page_props_keys[:20]}"
    )
    _dump_debug_json(next_data, page_num)

    # ── Fallback: scrape each property link individually ──────────────────
    return await _fallback_scrape_links(page, page_num, logger)


async def _fallback_scrape_links(page: Page, page_num: int, logger) -> list[dict]:
    """Collect property links from the DOM and scrape each one separately."""
    try:
        links: list[str] = await page.evaluate(_LINK_COLLECTOR_JS)
    except Exception as exc:
        logger.error(f"[Page {page_num}] Link collection failed: {exc}")
        return []

    if not links:
        logger.warning(f"[Page {page_num}] No property links found in DOM")
        return []

    logger.info(
        f"[Page {page_num}] Fallback: visiting {len(links)} individual property pages"
    )

    results: list[dict] = []
    for idx, link in enumerate(links, start=1):
        await random_delay(1.5, 3.5)
        try:
            html = await _load_page(page, link, logger)
            nd = extract_next_data(html)
            if nd:
                prop = parse_property_page(nd)
                prop["url"] = link
                results.append(prop)
                logger.info(f"  [{idx}/{len(links)}] ✓ {link}")
            else:
                logger.warning(f"  [{idx}/{len(links)}] No __NEXT_DATA__ at {link}")
        except Exception as exc:
            logger.error(f"  [{idx}/{len(links)}] Error at {link}: {exc}")

    logger.info(f"[Page {page_num}] Fallback collected {len(results)} properties")
    return results


# ---------------------------------------------------------------------------
# Debug helper — writes pageProps to disk when the fast path fails
# ---------------------------------------------------------------------------

def _dump_debug_json(data: dict, page_num: int) -> None:
    debug_dir = OUTPUT_DIR / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    path = debug_dir / f"page_{page_num}_pageProps.json"
    try:
        page_props = ((data.get("props") or {}).get("pageProps") or {})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(page_props, f, ensure_ascii=False, indent=2, default=str)
        print(f"  Debug JSON → {path}")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# CSV output
# ---------------------------------------------------------------------------

def _deduplicate(records: list[dict]) -> list[dict]:
    """Remove duplicate listings (same URL across pages)."""
    seen: set[str] = set()
    out: list[dict] = []
    for rec in records:
        key = rec.get("url") or rec.get("titulo") or str(rec)
        if key not in seen:
            seen.add(key)
            out.append(rec)
    return out


def _write_csv(records: list[dict], path: Path, logger) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig writes a BOM so Excel auto-detects UTF-8 correctly on all platforms
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for rec in records:
            writer.writerow({field: rec.get(field) for field in CSV_FIELDS})
    logger.info(f"Saved {len(records)} rows → {path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    logger = setup_logging()
    OUTPUT_DIR.mkdir(exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = OUTPUT_DIR / f"apartamentos_medellin_{timestamp}.csv"

    deadline = time.time() + MAX_RUNTIME_HOURS * 3600
    checkpoint_path = OUTPUT_DIR / f"apartamentos_medellin_{timestamp}_checkpoint.csv"

    logger.info("=" * 65)
    logger.info("fincaraiz.com.co — Apartamentos en venta, Medellín")
    logger.info(f"Max runtime : {MAX_RUNTIME_HOURS:.0f} h  (~{int(MAX_RUNTIME_HOURS*3600/53)} pages at 50 s/page)")
    logger.info(f"Output      : {csv_path}")
    logger.info(f"Checkpoint  : {checkpoint_path}  (every {CHECKPOINT_EVERY} pages)")
    logger.info("=" * 65)

    all_listings: list[dict] = []

    async with async_playwright() as pw:
        browser: Browser = await pw.chromium.launch(headless=True)
        context: BrowserContext = await browser.new_context(
            user_agent=get_random_user_agent(),
            locale="es-CO",
            timezone_id="America/Bogota",
            viewport={"width": 1280, "height": 900},
            extra_http_headers={
                "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;"
                    "q=0.9,image/webp,*/*;q=0.8"
                ),
            },
        )

        # Block images / fonts to speed up loading and reduce fingerprint
        await context.route(
            "**/*.{png,jpg,jpeg,gif,webp,svg,ico,woff,woff2,ttf,eot}",
            lambda route: route.abort(),
        )

        page: Page = await context.new_page()

        for page_num in range(1, MAX_PAGES + 1):
            # ── Time limit check ─────────────────────────────────────────
            remaining = deadline - time.time()
            if remaining <= 0:
                logger.info(f"⏰ Time limit reached after page {page_num - 1}. Stopping.")
                break
            elapsed_h = (MAX_RUNTIME_HOURS * 3600 - remaining) / 3600
            logger.info(
                f"[Page {page_num}] Elapsed: {elapsed_h:.2f} h | "
                f"Remaining: {remaining/3600:.2f} h"
            )

            try:
                listings = await scrape_listing_page(page, page_num, logger)
                all_listings.extend(listings)
            except Exception as exc:
                logger.error(f"[Page {page_num}] Unhandled error: {exc}")

            # ── Checkpoint: save progress every N pages ───────────────────
            if page_num % CHECKPOINT_EVERY == 0:
                partial = _deduplicate(all_listings)
                _write_csv(partial, checkpoint_path, logger)
                logger.info(
                    f"[Checkpoint] {len(partial)} unique properties saved so far "
                    f"({page_num} pages done)"
                )

            if page_num < MAX_PAGES and time.time() < deadline:
                await _log_delay(logger)

        await browser.close()

    unique_listings = _deduplicate(all_listings)

    logger.info("-" * 65)
    logger.info(f"Total scraped     : {len(all_listings)}")
    logger.info(f"After dedup       : {len(unique_listings)}  ({len(all_listings) - len(unique_listings)} duplicates removed)")
    _write_csv(unique_listings, csv_path, logger)
    # Remove checkpoint file now that we have the final CSV
    if checkpoint_path.exists():
        checkpoint_path.unlink()
        logger.info(f"Checkpoint file removed (final CSV is the authoritative output)")
    logger.info("Done.")


async def _log_delay(logger) -> None:
    import random
    delay = random.uniform(2.0, 5.0)
    logger.info(f"Waiting {delay:.1f}s before next page…")
    await asyncio.sleep(delay)


if __name__ == "__main__":
    asyncio.run(main())

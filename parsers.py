"""
Parsers for fincaraiz.com.co — confirmed against live __NEXT_DATA__ structure.

Listing page JSON path (verified 2026-05):
  props.pageProps.fetchResult.searchFast.data   -> list of property items
  props.pageProps.fetchResult.searchFast.paginatorInfo -> pagination metadata

Per-item field map (confirmed keys):
  title          -> str
  price.amount   -> int (COP)
  currency       -> str (e.g. "$")
  m2             -> float  (total area)
  m2apto         -> float  (private area, fallback)
  bedrooms       -> int
  bathrooms      -> int
  address        -> str    (full address string)
  locations.location_main.name  -> str (neighbourhood / sector)
  locations.city[0].name        -> str
  link           -> str    (relative URL, e.g. /apartamento-en.../123)
"""

import json
import re
from typing import Any, Optional

BASE_URL = "https://www.fincaraiz.com.co"


# ---------------------------------------------------------------------------
# __NEXT_DATA__ extraction
# ---------------------------------------------------------------------------

def extract_next_data(html: str) -> Optional[dict]:
    """Pull the __NEXT_DATA__ JSON embedded in the page HTML."""
    match = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html,
        re.DOTALL,
    )
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


# ---------------------------------------------------------------------------
# Listing-page parser  (fast path)
# ---------------------------------------------------------------------------

def parse_listing_page(data: dict) -> list[dict]:
    """
    Extract all listings from a listing page's __NEXT_DATA__.

    Confirmed path: data.props.pageProps.fetchResult.searchFast.data
    Returns [] when the structure is absent so the caller can fall back.
    """
    try:
        items = (
            data["props"]["pageProps"]["fetchResult"]["searchFast"]["data"]
        )
    except (KeyError, TypeError):
        return []

    if not isinstance(items, list):
        return []

    return [_parse_item(item) for item in items]


def get_paginator_info(data: dict) -> dict:
    """Return paginatorInfo dict (currentPage, lastPage, total, etc.)."""
    try:
        return (
            data["props"]["pageProps"]["fetchResult"]["searchFast"]["paginatorInfo"]
        )
    except (KeyError, TypeError):
        return {}


def _parse_item(item: dict) -> dict:
    return {
        "titulo": _title(item),
        "precio": _price(item),
        "area_m2": _area(item),
        "habitaciones": _rooms(item),
        "banos": _bathrooms(item),
        "ubicacion": _location(item),
        "latitud": _to_float(item.get("latitude")),
        "longitud": _to_float(item.get("longitude")),
        "url": _url(item),
    }


# ── Field extractors ────────────────────────────────────────────────────────

def _title(item: dict) -> Optional[str]:
    v = item.get("title")
    return v.strip() if isinstance(v, str) and v.strip() else None


def _price(item: dict) -> Optional[str]:
    price_obj = item.get("price")
    if isinstance(price_obj, dict):
        amount = price_obj.get("amount")
        if amount is not None:
            currency = item.get("currency") or "$"
            return f"{currency} {int(amount):,}"
    # Scalar fallback
    if item.get("price") is not None and not isinstance(item["price"], dict):
        return str(item["price"])
    return None


def _area(item: dict) -> Optional[float]:
    # m2 is the main area field; m2apto is private area (fallback)
    for key in ("m2", "m2apto", "m2Built", "m2Terrain"):
        v = item.get(key)
        if v is not None:
            f = _to_float(v)
            if f and f > 0:
                return f
    return None


def _rooms(item: dict) -> Optional[int]:
    # "bedrooms" is the actual bedroom count; "rooms" is often 0 (extra rooms)
    v = item.get("bedrooms") if item.get("bedrooms") else item.get("rooms")
    return _to_int(v)


def _bathrooms(item: dict) -> Optional[int]:
    return _to_int(item.get("bathrooms"))


def _location(item: dict) -> Optional[str]:
    address = item.get("address")
    show_address = item.get("showAddress", True)

    # Use full address only when it's real (not a [PLACEHOLDER] and not hidden)
    if (
        show_address
        and isinstance(address, str)
        and address.strip()
        and "[PLACEHOLDER]" not in address
    ):
        return address.strip()

    # Fallback: build from the structured locations object
    loc: dict = item.get("locations") or {}
    parts: list[str] = []

    # location_main is the most specific zone (neighbourhood / sector)
    main = loc.get("location_main") or {}
    if isinstance(main, dict) and main.get("name"):
        parts.append(main["name"])

    for key in ("neighbourhood", "commune", "zone", "city", "state"):
        lst = loc.get(key)
        if isinstance(lst, list) and lst:
            name = lst[0].get("name") if isinstance(lst[0], dict) else None
            if name and name not in parts:
                parts.append(name)
                # Stop after city to avoid over-verbose strings
                if key == "city":
                    break

    return ", ".join(parts) if parts else None


def _url(item: dict) -> Optional[str]:
    link = item.get("link")
    if isinstance(link, str) and link.strip():
        link = link.strip()
        return link if link.startswith("http") else BASE_URL + "/" + link.lstrip("/")
    return None


# ---------------------------------------------------------------------------
# Individual property-page parser (fallback)
# Paths confirmed from community scrapers and cross-checked against live pages.
# ---------------------------------------------------------------------------

def parse_property_page(data: dict) -> dict:
    """Parse a single property page's __NEXT_DATA__."""
    props: dict = _safe_get(data, "props", "pageProps") or {}
    query: dict = data.get("query") or {}

    titulo = props.get("title") or props.get("name") or _build_title_from_query(query)

    seg: dict = props.get("segmentation") or {}
    attrs: dict = props.get("attributes") or {}

    rooms = _to_int(props.get("bedrooms") or props.get("rooms") or seg.get("rooms") or attrs.get("rooms"))
    baths = _to_int(props.get("bathrooms") or seg.get("bathrooms") or attrs.get("bathrooms"))

    loc_obj: dict = props.get("locations") or props.get("location") or {}
    if isinstance(loc_obj, dict):
        loc_parts = [
            str(loc_obj[k])
            for k in ("neighborhood", "city", "department")
            if loc_obj.get(k)
        ]
        location = props.get("address") or (", ".join(loc_parts) if loc_parts else None)
    else:
        location = props.get("address")

    price_obj = props.get("price")
    if isinstance(price_obj, dict):
        amount = price_obj.get("amount")
        currency = price_obj.get("currency", {})
        cur_name = currency.get("name", "$") if isinstance(currency, dict) else "$"
        price_str = f"{cur_name} {int(amount):,}" if amount is not None else None
    else:
        price_str = str(props["price"]) if props.get("price") is not None else None

    return {
        "titulo": titulo,
        "precio": price_str,
        "area_m2": _to_float(props.get("area") or props.get("m2")),
        "habitaciones": rooms,
        "banos": baths,
        "ubicacion": location,
        "url": None,  # filled by caller
    }


def _build_title_from_query(query: dict) -> Optional[str]:
    if not query:
        return None
    values = [str(v) for v in query.values() if v]
    return " - ".join(values[:3]) if values else None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe_get(obj: Any, *keys, default=None) -> Any:
    for key in keys:
        if obj is None:
            return default
        obj = obj.get(key) if isinstance(obj, dict) else default
    return obj if obj is not None else default


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(str(val).replace(",", ".").strip())
    except (ValueError, TypeError):
        return None


def _to_int(val: Any) -> Optional[int]:
    f = _to_float(val)
    return int(f) if f is not None else None

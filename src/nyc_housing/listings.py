"""Normalize Apify Zillow Scraper output into canonical listings tables.

The Zillow Search Scraper returns one JSON object per listing with a mix of
top-level fields and a nested ``hdpData.homeInfo`` block. We flatten the
useful subset into two pandas DataFrames (``rentals`` and ``sales``) sharing
a common schema so the modeling + viz layers can treat them uniformly.

We also attach the same transit (nearest subway entrance + 400m/800m buffers)
and NTA point-in-polygon features the open-data sales path already uses, so a
listing can be scored against the hedonic model with no schema gymnastics.
"""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np
import pandas as pd

from . import features as feat


LISTING_FIELDS: tuple[str, ...] = (
    "listing_id",
    "source",
    "status",
    "home_type",
    "home_status_raw",
    "address",
    "street_address",
    "city",
    "state",
    "zipcode",
    "latitude",
    "longitude",
    "price",
    "rent_zestimate",
    "zestimate",
    "bedrooms",
    "bathrooms",
    "sqft",
    "lot_size",
    "year_built",
    "days_on_zillow",
    "broker_name",
    "mls_id",
    "provider_listing_id",
    "hoa_fee_monthly",
    "property_tax_rate",
    "property_tax_annual",
    "parking",
    "price_change",
    "currency",
    "description",
    "detail_url",
    "img_url",
    "fetched_at",
)

_DESC_MAX_CHARS = 280


def _to_float(v) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _to_int(v) -> int | None:
    f = _to_float(v)
    return int(f) if f is not None else None


def _normalize_status(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.upper()
    if "RENT" in s:
        return "FOR_RENT"
    if "SOLD" in s:
        return "SOLD"
    if "SALE" in s:
        return "FOR_SALE"
    return s


def flatten_zillow_item(item: dict, *, fetched_at: str | None = None) -> dict | None:
    """Flatten a single Apify Zillow Search Scraper record.

    Returns ``None`` if the record is missing coordinates or a stable id, since
    such rows can't be plotted or deduped reliably.
    """
    if not isinstance(item, dict):
        return None

    hdp = (item.get("hdpData") or {}).get("homeInfo") or {}
    latlon = item.get("latLong") or {}
    var = item.get("variableData") or {}

    lat = _to_float(latlon.get("latitude")) or _to_float(hdp.get("latitude"))
    lon = _to_float(latlon.get("longitude")) or _to_float(hdp.get("longitude"))
    if lat is None or lon is None:
        return None

    zpid = item.get("zpid") or item.get("id") or hdp.get("zpid")
    if zpid is None:
        return None

    price = (
        _to_float(item.get("unformattedPrice"))
        or _to_float(hdp.get("price"))
        or _to_float(hdp.get("priceForHDP"))
    )

    days_text = var.get("text") if isinstance(var, dict) else None
    days_on = _to_int(hdp.get("daysOnZillow"))
    if days_on is None and days_text and "day" in days_text.lower():
        # "38 days on Zillow"
        try:
            days_on = int(days_text.split()[0])
        except (ValueError, IndexError):
            days_on = None

    sqft = (
        _to_float(item.get("area"))
        or _to_float(hdp.get("livingArea"))
        or _to_float(hdp.get("livingAreaValue"))
    )

    reso = item.get("resoFacts") or hdp.get("resoFacts") or {}

    description_raw = (
        item.get("description")
        or hdp.get("description")
        or (item.get("homeDescription") if isinstance(item.get("homeDescription"), str) else None)
    )
    description = None
    if isinstance(description_raw, str):
        cleaned = " ".join(description_raw.split())
        if cleaned:
            description = (cleaned[:_DESC_MAX_CHARS] + "…") if len(cleaned) > _DESC_MAX_CHARS else cleaned

    parking_val = (
        reso.get("parking") if isinstance(reso, dict) else None
    ) or hdp.get("parkingFeatures") or hdp.get("parking")
    if isinstance(parking_val, list):
        parking_val = ", ".join(str(x) for x in parking_val if x) or None
    elif parking_val is True:
        parking_val = "Available"
    elif parking_val is False:
        parking_val = "None"

    price_change = _to_float(item.get("priceChange") or hdp.get("priceChange"))

    return {
        "listing_id": str(zpid),
        "source": "apify_zillow",
        "status": _normalize_status(item.get("statusType") or hdp.get("homeStatus")),
        "home_type": hdp.get("homeType") or item.get("statusText"),
        "home_status_raw": hdp.get("homeStatus") or item.get("statusType"),
        "address": item.get("address"),
        "street_address": item.get("addressStreet") or hdp.get("streetAddress"),
        "city": item.get("addressCity") or hdp.get("city"),
        "state": item.get("addressState") or hdp.get("state"),
        "zipcode": item.get("addressZipcode") or hdp.get("zipcode"),
        "latitude": lat,
        "longitude": lon,
        "price": price,
        "rent_zestimate": _to_float(hdp.get("rentZestimate")),
        "zestimate": _to_float(item.get("zestimate")) or _to_float(hdp.get("zestimate")),
        "bedrooms": _to_float(item.get("beds")) or _to_float(hdp.get("bedrooms")),
        "bathrooms": _to_float(item.get("baths")) or _to_float(hdp.get("bathrooms")),
        "sqft": sqft,
        "lot_size": _to_float(hdp.get("lotAreaValue")),
        "year_built": _to_int(hdp.get("yearBuilt") or (reso.get("yearBuilt") if isinstance(reso, dict) else None)),
        "days_on_zillow": days_on,
        "broker_name": item.get("brokerName"),
        "mls_id": item.get("mlsId") or hdp.get("mlsId"),
        "provider_listing_id": item.get("providerListingID") or hdp.get("providerListingID"),
        "hoa_fee_monthly": _to_float(hdp.get("monthlyHoaFee") or hdp.get("hoaFee")),
        "property_tax_rate": _to_float(hdp.get("propertyTaxRate")),
        "property_tax_annual": _to_float(hdp.get("taxAnnualAmount") or hdp.get("taxAssessedValue")),
        "parking": parking_val,
        "price_change": price_change,
        "currency": item.get("currency") or hdp.get("currency"),
        "description": description,
        "detail_url": item.get("detailUrl"),
        "img_url": item.get("imgSrc"),
        "fetched_at": fetched_at,
    }


def listings_from_items(
    items: Iterable[dict],
    *,
    fetched_at: str | None = None,
) -> pd.DataFrame:
    rows = [r for r in (flatten_zillow_item(i, fetched_at=fetched_at) for i in items) if r]
    if not rows:
        return pd.DataFrame(columns=list(LISTING_FIELDS))
    df = pd.DataFrame(rows, columns=list(LISTING_FIELDS))
    df = df.drop_duplicates(subset=["listing_id"], keep="last").reset_index(drop=True)
    return df


def split_by_kind(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Split a normalized DataFrame into ``rentals`` and ``sales`` views."""
    rentals = df[df["status"] == "FOR_RENT"].reset_index(drop=True)
    sales = df[df["status"].isin(["FOR_SALE", "SOLD"])].reset_index(drop=True)
    return {"rentals": rentals, "sales": sales}


# ---------------------------------------------------------------------------
# Feature enrichment (transit + NTA), mirroring the open-data sales pipeline.
# ---------------------------------------------------------------------------


def _assign_borough(df: pd.DataFrame) -> pd.DataFrame:
    """Tag each row with a borough code via simple lat/lon bounding-box test.

    Used only as a fallback when the NTA layer is unavailable.
    """
    from .zillow_search import BOROUGH_BOUNDS

    out = df.copy()
    boro_codes = pd.Series([pd.NA] * len(out), index=out.index, dtype="string")
    lat = out["latitude"].to_numpy(dtype=float)
    lon = out["longitude"].to_numpy(dtype=float)
    for boro, bb in BOROUGH_BOUNDS.items():
        m = (lat >= bb.south) & (lat <= bb.north) & (lon >= bb.west) & (lon <= bb.east)
        boro_codes.loc[m] = boro
    out["borough_code"] = boro_codes
    return out


def enrich_listings(
    df: pd.DataFrame,
    entrances: pd.DataFrame,
    ntas_geojson: dict | None,
) -> pd.DataFrame:
    """Add transit features, NTA tags, and borough codes to a listings frame."""
    if df.empty:
        return df.assign(
            nearest_subway_m=pd.Series(dtype="float64"),
            subway_count_400m=pd.Series(dtype="int64"),
            subway_count_800m=pd.Series(dtype="int64"),
            nta_code=pd.Series(dtype="string"),
            nta_name=pd.Series(dtype="string"),
            borough_code=pd.Series(dtype="string"),
        )
    out = df.dropna(subset=["latitude", "longitude"]).reset_index(drop=True)
    out = feat.add_transit_features(out, entrances)
    if ntas_geojson is not None:
        out = feat.assign_ntas(out, ntas_geojson)
    else:
        out["nta_code"] = pd.NA
        out["nta_name"] = pd.NA
    out = _assign_borough(out)
    return out


__all__ = [
    "LISTING_FIELDS",
    "enrich_listings",
    "flatten_zillow_item",
    "listings_from_items",
    "split_by_kind",
]

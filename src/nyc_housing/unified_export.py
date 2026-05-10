"""Build a single GeoJSON that fuses DOF sales + Apify listings.

The consumer UI in [web/app.js](web/app.js) consumes one
``unified.geojson`` (plus ``unified_manifest.json``) so all property types
share filters, scoring, and rendering. Each feature carries a ``record_type``:

- ``dof_sale``:     historical DOF rolling sale
- ``listing_sale``: Zillow for-sale listing (Apify)
- ``listing_rent``: Zillow for-rent listing (Apify)

Prices are normalized into ``price_amount`` + ``price_period``
(``one_time`` for sales, ``monthly`` for rents) so price filters and
formatting do not branch on the record type at runtime.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from . import config


# Fields we forward from the source GeoJSONs into every unified feature.
_COMMON_FIELDS: tuple[str, ...] = (
    "address",
    "borough_code", "neighborhood",
    "nta_code", "nta_name",
    "school_district",
    "zip_code", "zipcode",
    "year_built_clean", "year_built",
    "effective_sqft", "sqft", "lot_size",
    "bedrooms", "bathrooms",
    "nearest_subway_m", "subway_count_400m", "subway_count_800m",
    "expected_price", "residual", "price_ratio",
    "img_url", "detail_url",
    "home_type", "home_status_raw",
    "building_class_at_sale", "building_class_category",
    "days_on_zillow", "broker_name",
    "mls_id", "provider_listing_id",
    "zestimate", "rent_zestimate",
    "hoa_fee_monthly", "property_tax_rate", "property_tax_annual",
    "parking", "price_change", "currency", "description",
)


def _read_fc(path: Path) -> dict:
    if not path.is_file():
        return {"type": "FeatureCollection", "features": []}
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _coord(feature: dict) -> tuple[float, float] | None:
    geom = feature.get("geometry") or {}
    if geom.get("type") != "Point":
        return None
    coords = geom.get("coordinates") or []
    if len(coords) < 2:
        return None
    lon, lat = float(coords[0]), float(coords[1])
    if not (math.isfinite(lon) and math.isfinite(lat)):
        return None
    return lon, lat


def _carry(props: dict) -> dict:
    """Forward the common fields we expose to the UI; drop everything else."""
    return {k: props.get(k) for k in _COMMON_FIELDS if k in props}


def _from_dof_sale(feat: dict) -> dict | None:
    """Project a DOF sale (from ``properties.geojson``) into the unified schema."""
    coord = _coord(feat)
    if coord is None:
        return None
    p = feat.get("properties") or {}
    bbl = p.get("bbl")
    sale_date = p.get("sale_date") or ""
    price = p.get("sale_price")
    if price is None:
        return None
    feature_id = f"dof:{bbl}|{sale_date}"
    out = _carry(p)
    out.update({
        "feature_id": feature_id,
        "record_type": "dof_sale",
        "source": "nyc_open_data",
        "source_label": "NYC DOF rolling sales",
        "price_amount": price,
        "price_period": "one_time",
        "price_label": "Sold for",
        "event_date": sale_date or None,
        "fetched_at": None,
    })
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": list(coord)},
        "properties": out,
    }


def _from_listing(feat: dict, *, kind: str) -> dict | None:
    coord = _coord(feat)
    if coord is None:
        return None
    p = feat.get("properties") or {}
    listing_id = p.get("listing_id")
    price = p.get("price")
    if listing_id is None or price is None:
        return None
    feature_id = f"zillow:{listing_id}"
    out = _carry(p)
    if kind == "rent":
        out.update({
            "record_type": "listing_rent",
            "price_period": "monthly",
            "price_label": "Asking rent",
        })
    else:
        out.update({
            "record_type": "listing_sale",
            "price_period": "one_time",
            "price_label": "Asking price",
        })
    out.update({
        "feature_id": feature_id,
        "source": "apify_zillow",
        "source_label": "Zillow via Apify",
        "price_amount": price,
        "event_date": p.get("fetched_at"),
        "fetched_at": p.get("fetched_at"),
        "listing_id": listing_id,
    })
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": list(coord)},
        "properties": out,
    }


def _dedupe(features: Iterable[dict]) -> tuple[list[dict], int]:
    """Drop duplicate ``feature_id`` rows (keep the first occurrence)."""
    seen: set[str] = set()
    kept: list[dict] = []
    dropped = 0
    for f in features:
        fid = (f.get("properties") or {}).get("feature_id")
        if not fid:
            continue
        if fid in seen:
            dropped += 1
            continue
        seen.add(fid)
        kept.append(f)
    return kept, dropped


def _by_borough(features: list[dict]) -> dict:
    """Per-borough feature and record-type counts (for fairness diagnostics)."""
    out: dict[str, dict[str, int]] = {}
    for f in features:
        p = f.get("properties") or {}
        bc = p.get("borough_code") or "UNK"
        bucket = out.setdefault(bc, {"count": 0, "dof_sale": 0, "listing_sale": 0, "listing_rent": 0})
        bucket["count"] += 1
        rt = p.get("record_type")
        if rt in bucket:
            bucket[rt] += 1
    return out


def _stats(features: list[dict], record_type: str) -> dict:
    prices: list[float] = []
    residuals: list[float] = []
    for f in features:
        p = f.get("properties") or {}
        if p.get("record_type") != record_type:
            continue
        v = p.get("price_amount")
        if isinstance(v, (int, float)) and math.isfinite(v):
            prices.append(float(v))
        r = p.get("residual")
        if isinstance(r, (int, float)) and math.isfinite(r):
            residuals.append(float(r))
    if not prices:
        return {"count": 0}
    prices.sort()
    n = len(prices)

    def _q(arr, q):
        if not arr:
            return None
        i = max(0, min(n - 1, int(q * (n - 1))))
        return arr[i]

    return {
        "count": n,
        "price_median": _q(prices, 0.5),
        "price_p25": _q(prices, 0.25),
        "price_p75": _q(prices, 0.75),
        "residuals_scored": len(residuals),
    }


def build_unified(
    *,
    output_dir: Path | None = None,
    properties_path: Path | None = None,
    apify_sales_path: Path | None = None,
    apify_rentals_path: Path | None = None,
    apify_manifest_path: Path | None = None,
    open_manifest_path: Path | None = None,
) -> dict:
    """Merge available source GeoJSONs into ``unified.geojson`` + manifest.

    Returns the manifest payload. Missing inputs are skipped gracefully so the
    command works whether you have only ``build`` outputs, only Apify outputs,
    or both.
    """
    out_dir = output_dir or config.OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    properties_path = properties_path or out_dir / "properties.geojson"
    apify_sales_path = apify_sales_path or out_dir / "apify_sales.geojson"
    apify_rentals_path = apify_rentals_path or out_dir / "apify_rentals.geojson"
    open_manifest_path = open_manifest_path or out_dir / "manifest.json"
    apify_manifest_path = apify_manifest_path or out_dir / "apify_manifest.json"

    dof_fc = _read_fc(properties_path)
    sale_fc = _read_fc(apify_sales_path)
    rent_fc = _read_fc(apify_rentals_path)

    features: list[dict] = []
    for raw in dof_fc.get("features", []):
        f = _from_dof_sale(raw)
        if f:
            features.append(f)
    for raw in sale_fc.get("features", []):
        f = _from_listing(raw, kind="sale")
        if f:
            features.append(f)
    for raw in rent_fc.get("features", []):
        f = _from_listing(raw, kind="rent")
        if f:
            features.append(f)

    features, dropped = _dedupe(features)

    fc = {"type": "FeatureCollection", "features": features}
    dest = out_dir / "unified.geojson"
    with dest.open("w", encoding="utf-8") as fh:
        json.dump(fc, fh)

    # Lightweight reads of upstream manifests for freshness / model metrics.
    open_manifest: dict = {}
    if open_manifest_path.is_file():
        try:
            open_manifest = json.loads(open_manifest_path.read_text(encoding="utf-8"))
        except Exception:
            open_manifest = {}
    apify_manifest: dict = {}
    if apify_manifest_path.is_file():
        try:
            apify_manifest = json.loads(apify_manifest_path.read_text(encoding="utf-8"))
        except Exception:
            apify_manifest = {}

    manifest = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_features": len(features),
        "dropped_duplicates": dropped,
        "by_record_type": {
            "dof_sale":     _stats(features, "dof_sale"),
            "listing_sale": _stats(features, "listing_sale"),
            "listing_rent": _stats(features, "listing_rent"),
        },
        "by_borough_code": _by_borough(features),
        "sources_available": {
            "dof_sale":     properties_path.is_file(),
            "listing_sale": apify_sales_path.is_file(),
            "listing_rent": apify_rentals_path.is_file(),
        },
        "model": {
            "r2_train":    (open_manifest.get("metrics") or {}).get("r2_train"),
            "r2_cv5_mean": (open_manifest.get("metrics") or {}).get("r2_cv5_mean"),
            "n_train":     (open_manifest.get("metrics") or {}).get("n_train_rows"),
        },
        "apify_last_run": apify_manifest.get("last_run") or {},
        "rent_model": apify_manifest.get("rent_model"),
    }
    (out_dir / "unified_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return manifest


__all__ = ["build_unified"]

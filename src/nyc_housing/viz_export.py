"""Write GeoJSON + JSON manifests consumed by the static web UI."""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

from . import config


PROPERTY_FIELDS = [
    "bbl", "address", "borough_code", "neighborhood", "zip_code",
    "nta_code", "nta_name",
    "building_class_at_sale", "building_class_category",
    "year_built_clean", "effective_sqft",
    "residential_units", "total_units",
    "nearest_subway_m", "subway_count_400m", "subway_count_800m",
    "sale_date", "sale_price", "expected_price", "residual", "price_ratio",
]


def _safe(v):
    """Convert numpy / pandas scalars into JSON-serializable values."""
    if v is None:
        return None
    if isinstance(v, (np.floating, float)):
        if not math.isfinite(float(v)):
            return None
        return float(v)
    if isinstance(v, (np.integer, int)):
        return int(v)
    if isinstance(v, pd.Timestamp):
        if pd.isna(v):
            return None
        return v.date().isoformat()
    if isinstance(v, pd.Period):
        return str(v)
    if pd.isna(v):
        return None
    return str(v)


def export_properties_geojson(df: pd.DataFrame, dest: Path) -> dict:
    """Write the modeled sales DataFrame as a FeatureCollection of points."""
    rows = df.dropna(subset=["latitude", "longitude", "residual"]).copy()
    fields = [c for c in PROPERTY_FIELDS if c in rows.columns]

    features = []
    for row in rows.itertuples(index=False):
        lat = getattr(row, "latitude")
        lon = getattr(row, "longitude")
        if not (math.isfinite(float(lat)) and math.isfinite(float(lon))):
            continue
        props = {f: _safe(getattr(row, f, None)) for f in fields}
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(lon), float(lat)]},
            "properties": props,
        })

    fc = {"type": "FeatureCollection", "features": features}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(fc, fh)
    return fc


def export_subway_lines_geojson(gtfs: dict, dest: Path) -> dict:
    """Build per-shape LineStrings, tagged with route_id + route_color."""
    shapes = gtfs.get("shapes")
    routes = gtfs.get("routes")
    trips = gtfs.get("trips")
    if shapes is None or routes is None or trips is None:
        empty = {"type": "FeatureCollection", "features": []}
        dest.write_text(json.dumps(empty), encoding="utf-8")
        return empty

    shape_to_route = (
        trips.dropna(subset=["shape_id", "route_id"])
        .drop_duplicates(subset=["shape_id"])[["shape_id", "route_id"]]
        .set_index("shape_id")["route_id"]
        .to_dict()
    )
    route_meta = routes.set_index("route_id").to_dict("index")

    features = []
    grouped = shapes.dropna(subset=["shape_pt_lat", "shape_pt_lon"]).sort_values(
        ["shape_id", "shape_pt_sequence"]
    ).groupby("shape_id")
    for shape_id, g in grouped:
        coords = list(zip(g["shape_pt_lon"].astype(float), g["shape_pt_lat"].astype(float)))
        if len(coords) < 2:
            continue
        route_id = shape_to_route.get(shape_id)
        meta = route_meta.get(route_id, {}) if route_id else {}
        features.append({
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [list(c) for c in coords]},
            "properties": {
                "shape_id": str(shape_id),
                "route_id": str(route_id) if route_id else None,
                "route_short_name": meta.get("route_short_name"),
                "route_long_name": meta.get("route_long_name"),
                "route_color": meta.get("route_color"),
                "route_text_color": meta.get("route_text_color"),
            },
        })

    fc = {"type": "FeatureCollection", "features": features}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(fc, fh)
    return fc


def export_entrances_geojson(entrances: pd.DataFrame, dest: Path) -> dict:
    rows = entrances.dropna(subset=["latitude", "longitude"])
    features = [{
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [float(r.longitude), float(r.latitude)]},
        "properties": {
            "station": _safe(getattr(r, "station", None)),
            "routes": _safe(getattr(r, "routes", None)),
        },
    } for r in rows.itertuples(index=False)]
    fc = {"type": "FeatureCollection", "features": features}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(fc, fh)
    return fc


def export_ntas_geojson(ntas_geojson: dict, dest: Path) -> dict:
    """Pass the NTA polygons through with normalized property keys."""
    out_features = []
    for f in ntas_geojson.get("features", []):
        props = f.get("properties", {}) or {}
        nta_code = props.get("nta2020") or props.get("ntacode") or props.get("NTACode")
        nta_name = props.get("ntaname") or props.get("NTAName") or props.get("NTA_Name")
        boro = props.get("boroname") or props.get("BoroName") or props.get("borough")
        out_features.append({
            "type": "Feature",
            "geometry": f.get("geometry"),
            "properties": {
                "nta_code": str(nta_code) if nta_code else None,
                "nta_name": str(nta_name) if nta_name else None,
                "borough": str(boro) if boro else None,
            },
        })
    fc = {"type": "FeatureCollection", "features": out_features}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(fc, fh)
    return fc


def export_manifest(metrics: dict, coefficients: pd.DataFrame,
                    n_properties: int, dest: Path) -> dict:
    payload = {
        "metrics": metrics,
        "coefficients": coefficients.to_dict(orient="records"),
        "n_properties": int(n_properties),
        "feature_definitions": {
            "log_sqft": "Natural log of the gross or building-area sqft used as the size proxy.",
            "building_age": "sale_year - year_built (clipped at 0).",
            "nearest_subway_m": "Haversine distance in meters from lot centroid to nearest subway entrance.",
            "subway_count_400m": "Count of subway entrances within 400 m.",
            "subway_count_800m": "Count of subway entrances within 800 m.",
            "borough_code": "MN, BX, BK, QN, SI fixed effect.",
            "building_class_letter": "First letter of the DOF building class (A,B,C,D,R,...).",
            "sale_year_quarter": "Year-quarter fixed effect to absorb market-wide moves.",
            "residual": "log(sale_price) - log(expected_price). Negative residual = priced below model.",
        },
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return payload


def copy_web_assets(out_dir: Path) -> None:
    """Mirror ``web/`` into ``outputs/`` so any static server can host the viewer.

    We walk the source tree (not just top-level files) so subfolders like
    ``web/assets/`` reach production.
    """

    src = config.WEB_SRC_DIR
    if not src.exists():
        return
    for path in src.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(src)
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)


LISTING_PROPERTY_FIELDS: tuple[str, ...] = (
    "listing_id", "source", "status", "home_type", "home_status_raw",
    "address", "street_address", "city", "state", "zipcode",
    "price", "rent_zestimate", "zestimate",
    "bedrooms", "bathrooms", "sqft", "lot_size",
    "year_built", "year_built_clean",
    "days_on_zillow", "broker_name",
    "mls_id", "provider_listing_id",
    "hoa_fee_monthly", "property_tax_rate", "property_tax_annual",
    "parking", "price_change", "currency", "description",
    "detail_url", "img_url", "fetched_at",
    "nearest_subway_m", "subway_count_400m", "subway_count_800m",
    "nta_code", "nta_name", "borough_code",
    "expected_price", "expected_log_price", "residual", "price_ratio",
)


def export_listings_geojson(df: pd.DataFrame, dest: Path, *, kind: str) -> dict:
    """Write Apify/Zillow listings (sale or rent) as a FeatureCollection."""
    if df.empty:
        fc = {"type": "FeatureCollection", "features": [], "metadata": {"kind": kind}}
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "w", encoding="utf-8") as fh:
            json.dump(fc, fh)
        return fc

    rows = df.dropna(subset=["latitude", "longitude"]).copy()
    fields = [c for c in LISTING_PROPERTY_FIELDS if c in rows.columns]

    features = []
    for row in rows.itertuples(index=False):
        lat = getattr(row, "latitude")
        lon = getattr(row, "longitude")
        if not (math.isfinite(float(lat)) and math.isfinite(float(lon))):
            continue
        props = {f: _safe(getattr(row, f, None)) for f in fields}
        props["kind"] = kind
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(lon), float(lat)]},
            "properties": props,
        })

    fc = {
        "type": "FeatureCollection",
        "features": features,
        "metadata": {"kind": kind, "count": len(features)},
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(fc, fh)
    return fc


def export_listings_manifest(
    sales: pd.DataFrame,
    rentals: pd.DataFrame,
    *,
    last_run: dict,
    sales_model,
    rent_model,
    dest: Path,
) -> dict:
    """Sidecar manifest describing the listings pull and any rent model fit."""

    def _col(df: pd.DataFrame, name: str) -> pd.Series:
        if name in df.columns:
            return pd.to_numeric(df[name], errors="coerce")
        return pd.Series(dtype="float64")

    def _stats(df: pd.DataFrame) -> dict:
        if df.empty:
            return {"count": 0}
        price = _col(df, "price")
        return {
            "count": int(len(df)),
            "price_median": _safe(price.median()),
            "price_p25": _safe(price.quantile(0.25)),
            "price_p75": _safe(price.quantile(0.75)),
            "residual_median": _safe(_col(df, "residual").median()),
        }

    payload = {
        "kind": "apify_zillow",
        "last_run": {k: _safe(v) for k, v in (last_run or {}).items()},
        "sales": _stats(sales),
        "rentals": _stats(rentals),
        "sales_model_source": "open_data_hedonic" if sales_model is not None else None,
        "rent_model": (
            {
                "n_train_rows": rent_model.metrics.get("n_train_rows") if rent_model else None,
                "r2_train": rent_model.metrics.get("r2_train") if rent_model else None,
            }
            if rent_model is not None else None
        ),
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return payload

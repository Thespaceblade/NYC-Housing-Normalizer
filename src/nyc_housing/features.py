"""Feature engineering: clean sales, join PLUTO, derive transit + zone features."""

from __future__ import annotations

import numpy as np
import pandas as pd
from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from . import config

EARTH_RADIUS_M = 6_371_000.0


def filter_arms_length_residential(sales: pd.DataFrame) -> pd.DataFrame:
    """Keep only the rows that make sense for a hedonic housing model."""
    df = sales.copy()
    df = df.dropna(subset=["sale_price", "sale_date", "bbl"])
    df = df[df["sale_price"].between(
        config.MIN_ARMS_LENGTH_PRICE, config.MAX_REASONABLE_PRICE
    )]
    if "tax_class_at_sale" in df.columns:
        df = df[df["tax_class_at_sale"].astype("string").isin(config.RESIDENTIAL_TAX_CLASSES)]
    if "residential_units" in df.columns:
        df = df[df["residential_units"].fillna(0) >= 1]
    return df.reset_index(drop=True)


def join_sales_pluto(sales: pd.DataFrame, pluto: pd.DataFrame) -> pd.DataFrame:
    """Inner-join sales onto PLUTO by BBL, attaching authoritative attributes."""
    pluto_cols = [c for c in (
        "bbl", "zipcode", "cd", "council", "schooldist",
        "bldgclass", "landuse", "ownertype",
        "lotarea", "bldgarea", "resarea",
        "numbldgs", "numfloors", "unitsres", "unitstotal",
        "yearbuilt", "yearalter1",
        "assesstot", "assessland",
        "latitude", "longitude",
    ) if c in pluto.columns]
    p = pluto[pluto_cols].rename(
        columns={
            "yearbuilt": "pluto_year_built",
            "bldgclass": "pluto_bldg_class",
            "unitsres": "pluto_units_res",
            "unitstotal": "pluto_units_total",
            "bldgarea": "pluto_bldg_area",
            "lotarea": "pluto_lot_area",
            "resarea": "pluto_res_area",
            "numfloors": "pluto_num_floors",
            "numbldgs": "pluto_num_bldgs",
            "zipcode": "pluto_zip",
            "cd": "community_district",
            "schooldist": "school_district",
            "landuse": "pluto_land_use",
        }
    )
    return sales.merge(p, on="bbl", how="inner", validate="many_to_one")


def haversine_meters(lat1: np.ndarray, lon1: np.ndarray,
                     lat2: np.ndarray, lon2: np.ndarray) -> np.ndarray:
    """Vectorized great-circle distance, in meters."""
    lat1r, lon1r, lat2r, lon2r = map(np.radians, (lat1, lon1, lat2, lon2))
    dlat = lat2r - lat1r
    dlon = lon2r - lon1r
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1r) * np.cos(lat2r) * np.sin(dlon / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_M * np.arcsin(np.sqrt(a))


def add_transit_features(df: pd.DataFrame, entrances: pd.DataFrame) -> pd.DataFrame:
    """For each row, compute distance to nearest subway entrance + buffer counts.

    Uses a brute-force pairwise distance: at typical sizes (~50k sales x ~2k
    entrances) this is ~100M operations, well under a second in numpy.
    """
    out = df.copy()
    if "latitude" not in out.columns or "longitude" not in out.columns:
        raise KeyError("Expected `latitude` and `longitude` columns from PLUTO join.")
    valid = out["latitude"].notna() & out["longitude"].notna()
    sub_lats = out.loc[valid, "latitude"].to_numpy(dtype=float)
    sub_lons = out.loc[valid, "longitude"].to_numpy(dtype=float)

    e_lat = entrances["latitude"].to_numpy(dtype=float)
    e_lon = entrances["longitude"].to_numpy(dtype=float)

    nearest_m = np.full(sub_lats.shape, np.nan)
    counts: dict[int, np.ndarray] = {
        b: np.zeros(sub_lats.shape, dtype=np.int32)
        for b in config.TRANSIT_BUFFER_METERS
    }

    chunk = 4096  # cap memory: chunk x e_lat distance matrix.
    for start in range(0, sub_lats.size, chunk):
        end = start + chunk
        d = haversine_meters(
            sub_lats[start:end, None],
            sub_lons[start:end, None],
            e_lat[None, :],
            e_lon[None, :],
        )
        nearest_m[start:end] = d.min(axis=1)
        for b, arr in counts.items():
            arr[start:end] = (d <= b).sum(axis=1)

    out["nearest_subway_m"] = np.nan
    out.loc[valid, "nearest_subway_m"] = nearest_m
    for b, arr in counts.items():
        col = f"subway_count_{b}m"
        out[col] = 0
        out.loc[valid, col] = arr
    return out


def assign_ntas(df: pd.DataFrame, ntas_geojson: dict) -> pd.DataFrame:
    """Tag each row with NTA code + name via point-in-polygon on lot centroid.

    Builds a shapely STRtree once and queries per row; fast for ~860k lots.
    """
    feats = ntas_geojson.get("features", [])
    polys = []
    meta: list[tuple[str, str]] = []
    for f in feats:
        geom = shape(f["geometry"])
        props = f.get("properties", {})
        nta_code = props.get("nta2020") or props.get("ntacode") or props.get("NTACode")
        nta_name = props.get("ntaname") or props.get("NTAName") or props.get("NTA_Name")
        polys.append(geom)
        meta.append((str(nta_code) if nta_code else "",
                     str(nta_name) if nta_name else ""))

    tree = STRtree(polys)
    out = df.copy()
    nta_codes = pd.Series([pd.NA] * len(out), index=out.index, dtype="string")
    nta_names = pd.Series([pd.NA] * len(out), index=out.index, dtype="string")

    lat = out["latitude"].to_numpy(dtype=float)
    lon = out["longitude"].to_numpy(dtype=float)
    for i in range(len(out)):
        if not (np.isfinite(lat[i]) and np.isfinite(lon[i])):
            continue
        pt = Point(lon[i], lat[i])
        candidates = tree.query(pt)
        for idx in candidates:
            if polys[idx].covers(pt):
                code, name = meta[idx]
                nta_codes.iat[i] = code
                nta_names.iat[i] = name
                break
    out["nta_code"] = nta_codes
    out["nta_name"] = nta_names
    return out


def derive_modeling_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Pick a single sqft column, add log columns, age, time bucket.

    Drops rows with implausible $/sqft so a handful of mis-recorded sqft fields
    don't dominate the residual tail.
    """
    out = df.copy()

    sqft = out.get("gross_sqft")
    if sqft is None:
        sqft = pd.Series(np.nan, index=out.index)
    pluto_bldg = out.get("pluto_bldg_area", pd.Series(np.nan, index=out.index))
    pluto_units = out.get("pluto_units_res", pd.Series(np.nan, index=out.index)).replace(0, np.nan)
    fallback = pluto_bldg / pluto_units
    fallback = fallback.where(fallback.between(config.MIN_GROSS_SQFT, 25_000))

    sqft_clean = sqft.where(sqft.fillna(0) >= config.MIN_GROSS_SQFT, fallback)
    out["effective_sqft"] = sqft_clean

    psf = out["sale_price"] / out["effective_sqft"]
    sane = psf.between(config.MIN_PRICE_PER_SQFT, config.MAX_PRICE_PER_SQFT)
    out = out[sane].reset_index(drop=True)

    out["log_sale_price"] = np.log(out["sale_price"])
    out["log_sqft"] = np.log(out["effective_sqft"].clip(lower=config.MIN_GROSS_SQFT))

    yb = out.get("year_built")
    if yb is None or yb.isna().all():
        yb = out.get("pluto_year_built")
    out["year_built_clean"] = pd.to_numeric(yb, errors="coerce").where(
        lambda s: (s >= 1800) & (s <= 2030)
    )
    sale_year = out["sale_date"].dt.year
    out["building_age"] = (sale_year - out["year_built_clean"]).clip(lower=0)
    out["sale_year_quarter"] = out["sale_date"].dt.to_period("Q").astype("string")

    bldg_class = out.get("building_class_at_sale", out.get("pluto_bldg_class"))
    out["building_class_letter"] = (
        bldg_class.astype("string").str.strip().str.upper().str[0]
    )
    return out


def prepare_modeling_frame(
    sales: pd.DataFrame,
    pluto: pd.DataFrame,
    entrances: pd.DataFrame,
    ntas_geojson: dict | None = None,
) -> pd.DataFrame:
    """Full pipeline: clean sales -> join PLUTO -> transit -> NTA -> derive features."""
    cleaned = filter_arms_length_residential(sales)
    joined = join_sales_pluto(cleaned, pluto)
    joined = joined.dropna(subset=["latitude", "longitude"]).reset_index(drop=True)
    with_transit = add_transit_features(joined, entrances)
    if ntas_geojson is not None:
        with_transit = assign_ntas(with_transit, ntas_geojson)
    return derive_modeling_columns(with_transit)

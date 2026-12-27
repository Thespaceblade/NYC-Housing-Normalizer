"""Download and load the open-data feeds the project depends on.

Each loader is parquet-cached: re-running is fast, and downstream stages can
re-import without re-parsing CSV/ZIP every time.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pandas as pd
import requests
from tqdm import tqdm

from . import config


BOROUGH_NUM_TO_CODE = {1: "MN", 2: "BX", 3: "BK", 4: "QN", 5: "SI"}
BOROUGH_CODE_TO_NAME = {
    "MN": "Manhattan",
    "BX": "Bronx",
    "BK": "Brooklyn",
    "QN": "Queens",
    "SI": "Staten Island",
}


def _stream_download(url: str, dest: Path, label: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Write to a side file first so an interrupted download is never mistaken
    # for a complete cached one.
    part = dest.with_name(dest.name + ".part")
    with requests.get(url, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length", 0)) or None
        chunk = 1 << 15
        with open(part, "wb") as f, tqdm(
            total=total,
            unit="B",
            unit_scale=True,
            desc=label,
            leave=False,
        ) as bar:
            for buf in resp.iter_content(chunk_size=chunk):
                if not buf:
                    continue
                f.write(buf)
                bar.update(len(buf))
    part.replace(dest)


def download_dataset(spec: config.DatasetSpec, *, force: bool = False) -> Path:
    """Download a single dataset to ``data/raw/`` if not already present."""
    config.ensure_dirs()
    dest = config.RAW_DIR / spec.raw_filename
    if dest.exists() and not force:
        return dest
    _stream_download(spec.url, dest, label=spec.name)
    return dest


def download_all(*, force: bool = False) -> dict[str, Path]:
    return {s.name: download_dataset(s, force=force) for s in config.ALL_DATASETS}


def _bbl_from_parts(borough_num: pd.Series, block: pd.Series, lot: pd.Series) -> pd.Series:
    """Build a 10-digit zero-padded BBL string from 1-borough + block + lot."""
    b = pd.to_numeric(borough_num, errors="coerce").astype("Int64")
    blk = pd.to_numeric(block, errors="coerce").astype("Int64")
    lt = pd.to_numeric(lot, errors="coerce").astype("Int64")
    mask = b.notna() & blk.notna() & lt.notna()
    out = pd.Series(pd.NA, index=borough_num.index, dtype="string")
    out.loc[mask] = (
        b[mask].astype(int).astype(str)
        + blk[mask].astype(int).astype(str).str.zfill(5)
        + lt[mask].astype(int).astype(str).str.zfill(4)
    )
    return out


def _to_number(series: pd.Series) -> pd.Series:
    """Parse numbers that may carry ``$`` signs or thousands separators."""
    s = series.astype("string").str.replace(r"[\$,]", "", regex=True).str.strip()
    # Plain float64: string input would otherwise give a nullable Int64 column,
    # which rejects the fractional fallbacks used in feature engineering.
    values = pd.to_numeric(s, errors="coerce").to_numpy(dtype="float64", na_value=float("nan"))
    return pd.Series(values, index=series.index)


def load_sales(*, force_reload: bool = False) -> pd.DataFrame:
    """Load the rolling sales CSV into a tidy DataFrame.

    Columns produced (lower_snake_case):
        bbl, borough_num, borough_code, neighborhood, building_class_category,
        tax_class_at_sale, building_class_at_sale, address, zip_code,
        residential_units, commercial_units, total_units,
        land_sqft, gross_sqft, year_built, sale_price, sale_date.
    """
    cache = config.PROCESSED_DIR / "sales.parquet"
    if cache.exists() and not force_reload:
        return pd.read_parquet(cache)

    raw = download_dataset(config.SALES)
    df = pd.read_csv(raw, dtype=str, low_memory=False)
    df.columns = [c.strip().lower().replace(" ", "_").replace("-", "_") for c in df.columns]

    # Column aliases vary slightly between vintages; normalize.
    aliases = {
        "tax_class_at_time_of_sale": "tax_class_at_sale",
        "building_class_at_time_of_sale": "building_class_at_sale",
        "building_class_at_time_of": "building_class_at_sale",
        "land_square_feet": "land_sqft",
        "gross_square_feet": "gross_sqft",
        "ease_ment": "easement",
        "apartment_number": "apt_number",
    }
    df = df.rename(columns={k: v for k, v in aliases.items() if k in df.columns})

    df["borough_num"] = pd.to_numeric(df["borough"], errors="coerce").astype("Int64")
    df["borough_code"] = df["borough_num"].map(BOROUGH_NUM_TO_CODE).astype("string")
    df["bbl"] = _bbl_from_parts(df["borough_num"], df["block"], df["lot"])

    df["sale_price"] = _to_number(df["sale_price"])
    df["sale_date"] = pd.to_datetime(df["sale_date"], errors="coerce")
    for col in ("residential_units", "commercial_units", "total_units",
                "land_sqft", "gross_sqft", "year_built"):
        if col in df.columns:
            df[col] = _to_number(df[col])
    df["zip_code"] = df.get("zip_code", pd.Series(dtype="string")).astype("string")

    keep = [
        "bbl", "borough_num", "borough_code", "neighborhood",
        "building_class_category", "tax_class_at_sale", "building_class_at_sale",
        "address", "apt_number", "zip_code",
        "residential_units", "commercial_units", "total_units",
        "land_sqft", "gross_sqft", "year_built",
        "sale_price", "sale_date",
    ]
    df = df[[c for c in keep if c in df.columns]].copy()
    df.to_parquet(cache, index=False)
    return df


def load_pluto(*, force_reload: bool = False) -> pd.DataFrame:
    """Load tabular PLUTO with lat/long centroids and the columns we need."""
    cache = config.PROCESSED_DIR / "pluto.parquet"
    if cache.exists() and not force_reload:
        return pd.read_parquet(cache)

    raw = download_dataset(config.PLUTO)
    df = pd.read_csv(
        raw,
        usecols=lambda c: c.strip().lower() in config.PLUTO_COLUMNS,
        dtype=str,
        low_memory=False,
    )
    df.columns = [c.strip().lower() for c in df.columns]

    numeric_cols = [
        "block", "lot", "lotarea", "bldgarea", "resarea", "comarea",
        "numbldgs", "numfloors", "unitsres", "unitstotal",
        "yearbuilt", "yearalter1", "assesstot", "assessland",
        "latitude", "longitude",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    df["bbl"] = df["bbl"].astype("string").str.replace(r"\.0+$", "", regex=True).str.strip()

    df.to_parquet(cache, index=False)
    return df


def load_subway_entrances(*, force_reload: bool = False) -> pd.DataFrame:
    """Subway entrances with at minimum: latitude, longitude, station, routes."""
    cache = config.PROCESSED_DIR / "subway_entrances.parquet"
    if cache.exists() and not force_reload:
        return pd.read_parquet(cache)

    raw = download_dataset(config.SUBWAY_ENTRANCES)
    df = pd.read_csv(raw, dtype=str, low_memory=False)
    df.columns = [c.strip().lower().replace(" ", "_").replace("-", "_") for c in df.columns]

    # Find lat/lon columns (names have varied across dataset vintages).
    lat_col = next((c for c in df.columns if c in ("entrance_latitude", "latitude", "stop_lat")), None)
    lon_col = next((c for c in df.columns if c in ("entrance_longitude", "longitude", "stop_lon")), None)
    if lat_col is None or lon_col is None:
        raise RuntimeError(
            f"Could not find lat/lon columns in entrances CSV; saw: {list(df.columns)[:20]}"
        )
    df = df.rename(columns={lat_col: "latitude", lon_col: "longitude"})
    df["latitude"] = pd.to_numeric(df["latitude"], errors="coerce")
    df["longitude"] = pd.to_numeric(df["longitude"], errors="coerce")

    routes_col = next(
        (c for c in df.columns if c in ("daytime_routes", "routes", "route_list")),
        None,
    )
    station_col = next(
        (c for c in df.columns if c in ("station_name", "stop_name", "complex_name")),
        None,
    )
    df["routes"] = df[routes_col].astype("string") if routes_col else pd.NA
    df["station"] = df[station_col].astype("string") if station_col else pd.NA

    df = df.dropna(subset=["latitude", "longitude"]).reset_index(drop=True)
    df = df[["latitude", "longitude", "station", "routes"]]
    df.to_parquet(cache, index=False)
    return df


def load_gtfs_subway(*, force_reload: bool = False) -> dict[str, pd.DataFrame]:
    """Read selected GTFS tables from the subway zip into DataFrames."""
    raw = download_dataset(config.GTFS_SUBWAY)
    out: dict[str, pd.DataFrame] = {}
    with zipfile.ZipFile(raw) as z:
        for name in ("stops.txt", "shapes.txt", "routes.txt", "trips.txt"):
            if name not in z.namelist():
                continue
            with z.open(name) as fh:
                out[name.replace(".txt", "")] = pd.read_csv(fh, dtype=str, low_memory=False)

    for tbl in out.values():
        for col in ("stop_lat", "stop_lon", "shape_pt_lat", "shape_pt_lon",
                    "shape_pt_sequence"):
            if col in tbl.columns:
                tbl[col] = pd.to_numeric(tbl[col], errors="coerce")

    return out


def load_ntas(*, force_reload: bool = False) -> dict:
    """Load the NTA polygons GeoJSON as a dict (FeatureCollection)."""
    raw = download_dataset(config.NTAS)
    with open(raw, "r", encoding="utf-8") as fh:
        return json.load(fh)

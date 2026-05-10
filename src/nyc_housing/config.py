"""Central configuration: dataset endpoints, paths, and constants.

Dataset slugs are pinned to the IDs documented in the project plan. They are
the source of truth at the time this repository was authored; if a Socrata or
data.gov dataset is moved, update only the URLs in this file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
OUTPUT_DIR = REPO_ROOT / "outputs"
WEB_SRC_DIR = REPO_ROOT / "web"


@dataclass(frozen=True)
class DatasetSpec:
    """A single open-data feed: where it lives, where we cache it, what it is."""

    name: str
    url: str
    raw_filename: str
    description: str


SALES = DatasetSpec(
    name="dof_rolling_sales",
    url="https://data.cityofnewyork.us/api/views/usep-8jbt/rows.csv?accessType=DOWNLOAD",
    raw_filename="dof_rolling_sales.csv",
    description="NYC Department of Finance citywide rolling calendar sales.",
)

PLUTO = DatasetSpec(
    name="pluto_tabular",
    url="https://data.cityofnewyork.us/api/views/64uk-42ks/rows.csv?accessType=DOWNLOAD",
    raw_filename="pluto.csv",
    description="NYC Primary Land Use Tax Lot Output, tabular (with Latitude/Longitude).",
)

GTFS_SUBWAY = DatasetSpec(
    name="mta_gtfs_subway",
    url="https://rrgtfsfeeds.s3.amazonaws.com/gtfs_subway.zip",
    raw_filename="gtfs_subway.zip",
    description="MTA NYCT subway static GTFS bundle.",
)

SUBWAY_ENTRANCES = DatasetSpec(
    name="mta_subway_entrances",
    url="https://data.ny.gov/api/views/i9wp-a4ja/rows.csv?accessType=DOWNLOAD",
    raw_filename="subway_entrances.csv",
    description="MTA subway entrances and exits with lat/lon and route lists.",
)

NTAS = DatasetSpec(
    name="nyc_ntas_2020",
    url="https://data.cityofnewyork.us/api/geospatial/9nt8-h7nd?method=export&format=GeoJSON",
    raw_filename="ntas_2020.geojson",
    description="NYC 2020 Neighborhood Tabulation Areas.",
)

ALL_DATASETS: tuple[DatasetSpec, ...] = (
    SALES,
    PLUTO,
    GTFS_SUBWAY,
    SUBWAY_ENTRANCES,
    NTAS,
)


# Modeling / cleaning constants.
MIN_ARMS_LENGTH_PRICE = 100_000  # NYC convention: filter $0 / nominal transfers.
MAX_REASONABLE_PRICE = 25_000_000  # exclude obvious portfolio sales / outliers.
MIN_GROSS_SQFT = 250  # filter clearly-bad sqft.
MIN_PRICE_PER_SQFT = 100  # below this, the sqft column is almost certainly wrong.
MAX_PRICE_PER_SQFT = 5_000  # above this, ditto (data error or partial-unit sale).
RESIDENTIAL_TAX_CLASSES = {"1", "2", "1A", "1B", "1C", "2A", "2B", "2C"}

# Feature engineering knobs.
TRANSIT_BUFFER_METERS = (400, 800)


def ensure_dirs() -> None:
    """Create the standard data + output directories if they do not exist."""
    for d in (RAW_DIR, PROCESSED_DIR, OUTPUT_DIR):
        d.mkdir(parents=True, exist_ok=True)

"""Central configuration: dataset endpoints, paths, and constants.

Dataset slugs are pinned to the IDs documented in the project plan. They are
the source of truth at the time this repository was authored; if a Socrata or
data.gov dataset is moved, update only the URLs in this file.

The tabular feeds use Socrata's ``/resource/<id>.csv`` API. The older
``/api/views/<id>/rows.csv`` export links were shut off in December 2026 and
now answer 410 Gone. The API returns 1,000 rows unless ``$limit`` is set.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ROW_LIMIT = 5_000_000  # comfortably above the largest feed (PLUTO, ~860k rows)

PLUTO_COLUMNS = (
    "bbl", "borough", "block", "lot", "address",
    "zipcode", "cd", "council", "schooldist",
    "bldgclass", "landuse", "ownertype",
    "lotarea", "bldgarea", "resarea", "comarea",
    "numbldgs", "numfloors", "unitsres", "unitstotal",
    "yearbuilt", "yearalter1",
    "assesstot", "assessland",
    "latitude", "longitude",
)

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
    url=f"https://data.cityofnewyork.us/resource/usep-8jbt.csv?$limit={ROW_LIMIT}",
    raw_filename="dof_rolling_sales.csv",
    description="NYC Department of Finance citywide rolling calendar sales.",
)

PLUTO = DatasetSpec(
    name="pluto_tabular",
    url=(
        f"https://data.cityofnewyork.us/resource/64uk-42ks.csv?$limit={ROW_LIMIT}"
        f"&$select={','.join(PLUTO_COLUMNS)}"
    ),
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
    url=f"https://data.ny.gov/resource/i9wp-a4ja.csv?$limit={ROW_LIMIT}",
    raw_filename="subway_entrances.csv",
    description="MTA subway entrances and exits with lat/lon and route lists.",
)

NTAS = DatasetSpec(
    name="nyc_ntas_2020",
    url="https://data.cityofnewyork.us/resource/9nt8-h7nd.geojson?$limit=5000",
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

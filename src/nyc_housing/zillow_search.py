"""Build Zillow Search URLs that the Apify scraper can consume.

The scraper requires URLs of the form
``https://www.zillow.com/homes/{section}/?searchQueryState={url-encoded-json}``
where the JSON includes ``mapBounds`` (north/south/east/west) and a
``filterState``.

We pre-pin bounding boxes for each NYC borough and provide a uniform-grid
tiling helper for the rare case where a single borough query is so dense that
even ``PAGINATION_WITH_ZOOM_IN`` would benefit from being split.
"""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass
from typing import Iterable, Literal


Section = Literal["for_sale", "for_rent"]


@dataclass(frozen=True)
class BBox:
    """Axis-aligned WGS84 bounding box."""

    west: float
    east: float
    south: float
    north: float

    def as_zillow_bounds(self) -> dict[str, float]:
        return {
            "west": self.west,
            "east": self.east,
            "south": self.south,
            "north": self.north,
        }


# Rough borough bounding boxes (generous on the edges so the scraper's tiling
# can cover the islands and minor outliers). Coordinates are WGS84.
BOROUGH_BOUNDS: dict[str, BBox] = {
    "MN": BBox(west=-74.030, east=-73.907, south=40.683, north=40.882),
    "BX": BBox(west=-73.935, east=-73.748, south=40.785, north=40.917),
    "BK": BBox(west=-74.045, east=-73.833, south=40.570, north=40.740),
    "QN": BBox(west=-73.965, east=-73.700, south=40.541, north=40.812),
    "SI": BBox(west=-74.260, east=-74.045, south=40.495, north=40.652),
}

BOROUGH_NAMES = {
    "MN": "Manhattan",
    "BX": "Bronx",
    "BK": "Brooklyn",
    "QN": "Queens",
    "SI": "Staten Island",
}


def _filter_state(section: Section) -> dict:
    base = {
        "sort": {"value": "days"},  # newest listings first
        "ah": {"value": True},      # "any home" type
    }
    if section == "for_rent":
        base["fr"] = {"value": True}   # for-rent
        base["fsba"] = {"value": False}  # exclude for-sale (broker)
        base["fsbo"] = {"value": False}  # exclude for-sale (owner)
        base["nc"] = {"value": False}    # exclude new construction
        base["cmsn"] = {"value": False}
        base["auc"] = {"value": False}
        base["fore"] = {"value": False}
    return base


def build_search_url(section: Section, bbox: BBox) -> str:
    """Build a single Zillow search URL for the given section + bounds."""
    state = {
        "isMapVisible": True,
        "mapBounds": bbox.as_zillow_bounds(),
        "filterState": _filter_state(section),
        "isListVisible": True,
    }
    encoded = urllib.parse.quote(json.dumps(state, separators=(",", ":")))
    return f"https://www.zillow.com/homes/{section}/?searchQueryState={encoded}"


def tile_bbox(bbox: BBox, cols: int = 1, rows: int = 1) -> list[BBox]:
    """Split a bbox into ``cols * rows`` equal cells (row-major)."""
    if cols < 1 or rows < 1:
        raise ValueError("cols and rows must be >= 1")
    dx = (bbox.east - bbox.west) / cols
    dy = (bbox.north - bbox.south) / rows
    out: list[BBox] = []
    for r in range(rows):
        for c in range(cols):
            out.append(BBox(
                west=bbox.west + c * dx,
                east=bbox.west + (c + 1) * dx,
                south=bbox.south + r * dy,
                north=bbox.south + (r + 1) * dy,
            ))
    return out


def borough_search_urls(
    boroughs: Iterable[str] | None,
    sections: Iterable[Section],
    *,
    tile_cols: int = 1,
    tile_rows: int = 1,
) -> list[dict]:
    """Build the ``searchUrls`` array the Zillow Search Scraper expects.

    Returns a list of ``{"url": ...}`` items; the scraper input field uses that
    exact key.
    """
    chosen = list(boroughs) if boroughs else list(BOROUGH_BOUNDS.keys())
    out: list[dict] = []
    for boro in chosen:
        bbox = BOROUGH_BOUNDS[boro]
        cells = tile_bbox(bbox, tile_cols, tile_rows) if (tile_cols > 1 or tile_rows > 1) else [bbox]
        for cell in cells:
            for section in sections:
                out.append({"url": build_search_url(section, cell)})
    return out


__all__ = [
    "BBox",
    "BOROUGH_BOUNDS",
    "BOROUGH_NAMES",
    "Section",
    "borough_search_urls",
    "build_search_url",
    "tile_bbox",
]

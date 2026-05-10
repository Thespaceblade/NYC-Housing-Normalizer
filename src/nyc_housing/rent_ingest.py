"""Pluggable ingest interface for **rental** listings (Phase 2).

This module deliberately does no actual data fetching: open NYC data does not
publish unit-level asking rents at city scale, so a Phase-2 implementation needs
either a user-provided CSV export, a licensed listing API, or a brokerage feed.

The pipeline expects each adapter to return a ``DataFrame`` whose schema is
documented in :data:`RENT_SCHEMA`. As long as the schema is honored, the rest of
the modeling pipeline (transit features, NTA assignment, residual export,
visualization) can be re-used by swapping the *target* from ``log_sale_price``
to ``log_monthly_rent`` and keeping the rest of the regressors.

Adding a new source means doing two things:

1. Subclass :class:`RentSource` and implement :meth:`load`.
2. Register the subclass with :func:`register_rent_source` (or call it
   directly from the CLI). The CSV adapter below is the reference example.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pandas as pd


RENT_SCHEMA: dict[str, str] = {
    "listing_id": "string (unique per listing)",
    "listed_date": "datetime; first date the listing went live",
    "monthly_rent": "float; USD/month, after concessions if known",
    "bedrooms": "float; 0 for studio",
    "bathrooms": "float; halves allowed (e.g. 1.5)",
    "sqft": "float; interior sqft if available, else NaN",
    "latitude": "float; WGS84",
    "longitude": "float; WGS84",
    "address": "string; freeform; used only for display",
    "neighborhood": "string; optional; supplied or derived later via NTA join",
    "amenities": "string; comma-separated tags (gym,laundry,doorman,...)",
    "broker_fee": "bool; True if a broker fee applies",
    "lease_term_months": "float; e.g. 12, 24",
    "source": "string; provenance label (e.g. 'manual_csv_export_2026-04')",
}

REQUIRED_COLUMNS: tuple[str, ...] = (
    "listing_id", "listed_date", "monthly_rent",
    "bedrooms", "latitude", "longitude",
)


@dataclass
class RentSourceMeta:
    name: str
    description: str
    license_note: str = ""


class RentSource(ABC):
    """A registered way to obtain listing-level rental observations."""

    meta: ClassVar[RentSourceMeta]

    @abstractmethod
    def load(self) -> pd.DataFrame:
        """Return a ``DataFrame`` with at least :data:`REQUIRED_COLUMNS`."""

    @staticmethod
    def validate(df: pd.DataFrame) -> pd.DataFrame:
        missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
        if missing:
            raise ValueError(
                f"Rent source missing required columns: {missing}. "
                f"See nyc_housing.rent_ingest.RENT_SCHEMA for the full schema."
            )
        out = df.copy()
        out["listed_date"] = pd.to_datetime(out["listed_date"], errors="coerce")
        for col in ("monthly_rent", "bedrooms", "bathrooms", "sqft",
                    "latitude", "longitude", "lease_term_months"):
            if col in out.columns:
                out[col] = pd.to_numeric(out[col], errors="coerce")
        return out


_REGISTRY: dict[str, type[RentSource]] = {}


def register_rent_source(cls: type[RentSource]) -> type[RentSource]:
    _REGISTRY[cls.meta.name] = cls
    return cls


def list_rent_sources() -> list[RentSourceMeta]:
    return [c.meta for c in _REGISTRY.values()]


def load_rent_source(name: str) -> pd.DataFrame:
    if name not in _REGISTRY:
        raise KeyError(
            f"Unknown rent source '{name}'. Registered: {sorted(_REGISTRY)}"
        )
    src = _REGISTRY[name]()
    df = src.load()
    return RentSource.validate(df)


@register_rent_source
class CsvRentSource(RentSource):
    """Reference adapter: load rentals from ``data/raw/rents.csv``.

    The CSV must contain :data:`REQUIRED_COLUMNS` (others are optional). This
    is the easiest path for Phase 2: export from any portal you have rights to,
    drop the file in place, and the same modeling pipeline will pick it up.
    """

    meta: ClassVar[RentSourceMeta] = RentSourceMeta(
        name="csv",
        description="Local CSV at data/raw/rents.csv conforming to RENT_SCHEMA.",
        license_note="Whatever applies to the source CSV; user-supplied.",
    )

    def __init__(self, path: Path | str | None = None) -> None:
        from . import config
        self.path = Path(path) if path else config.RAW_DIR / "rents.csv"

    def load(self) -> pd.DataFrame:
        if not self.path.exists():
            raise FileNotFoundError(
                f"No rent CSV found at {self.path}. See nyc_housing.rent_ingest "
                f"for the expected schema."
            )
        return pd.read_csv(self.path)

"""Thin RentCast client used as an *optional* enrichment layer.

The primary listings source is Apify/Zillow (see ``apify_client.py``).
RentCast is consulted only when you opt in via ``nyc-housing rentcast-enrich``,
to backfill missing attributes (year built, property records) and to add
automated value/rent estimates per listing.

All calls go through a single budget object so a runaway loop can't blow
through the request quota.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import pandas as pd
import requests


RENTCAST_BASE = "https://api.rentcast.io/v1"


class RentCastError(RuntimeError):
    pass


@dataclass
class RequestBudget:
    """Counts requests and refuses to make more once the cap is reached."""

    max_requests: int
    used: int = 0

    def consume(self) -> None:
        if self.used >= self.max_requests:
            raise RentCastError(
                f"RentCast request budget exhausted ({self.used}/{self.max_requests})"
            )
        self.used += 1


class RentCastClient:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        budget: RequestBudget | None = None,
        session: requests.Session | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key or os.environ.get("RENTCAST_API_KEY")
        if not self.api_key:
            raise RentCastError(
                "No RentCast API key. Set RENTCAST_API_KEY in your environment "
                "or pass api_key=... to RentCastClient."
            )
        self.session = session or requests.Session()
        self.budget = budget or RequestBudget(max_requests=50)
        self.timeout = timeout

    def _get(self, path: str, params: dict | None = None) -> dict:
        self.budget.consume()
        url = f"{RENTCAST_BASE}{path}"
        backoff = 1.5
        for attempt in range(1, 5):
            resp = self.session.get(
                url,
                params=params,
                headers={"X-Api-Key": self.api_key, "Accept": "application/json"},
                timeout=self.timeout,
            )
            if resp.status_code == 429 and attempt < 4:
                time.sleep(backoff ** attempt)
                continue
            if resp.status_code >= 400:
                try:
                    detail = resp.json()
                except Exception:
                    detail = resp.text[:300]
                raise RentCastError(
                    f"RentCast GET {path} failed with {resp.status_code}: {detail}"
                )
            return resp.json()
        raise RentCastError(f"RentCast GET {path}: exhausted retries")

    def property_record(self, address: str) -> dict | None:
        """One property record by full address (best-effort, may be None)."""
        try:
            payload = self._get("/properties", params={"address": address})
        except RentCastError:
            return None
        # The endpoint returns either an object or a list of one.
        if isinstance(payload, list):
            return payload[0] if payload else None
        if isinstance(payload, dict) and payload:
            return payload
        return None

    def value_estimate(self, *, latitude: float, longitude: float) -> dict | None:
        try:
            return self._get(
                "/avm/value",
                params={"latitude": latitude, "longitude": longitude},
            )
        except RentCastError:
            return None

    def rent_estimate(self, *, latitude: float, longitude: float) -> dict | None:
        try:
            return self._get(
                "/avm/rent/long-term",
                params={"latitude": latitude, "longitude": longitude},
            )
        except RentCastError:
            return None


def enrich_listings(
    listings: pd.DataFrame,
    client: RentCastClient,
    *,
    kind: str = "sales",
) -> pd.DataFrame:
    """Add ``avm_value`` / ``avm_rent`` / ``year_built`` columns from RentCast.

    Only attempts as many enrichments as the client's budget allows; the
    remaining rows are returned with NaN enrichments.
    """
    out = listings.copy()
    out["avm_value"] = pd.NA
    out["avm_rent"] = pd.NA
    out["rentcast_year_built"] = pd.NA

    for idx, row in out.iterrows():
        if client.budget.used >= client.budget.max_requests:
            break
        lat = row.get("latitude")
        lon = row.get("longitude")
        if pd.isna(lat) or pd.isna(lon):
            continue
        if kind == "sales":
            est = client.value_estimate(latitude=float(lat), longitude=float(lon))
            if est:
                out.at[idx, "avm_value"] = est.get("price") or est.get("value")
        else:
            est = client.rent_estimate(latitude=float(lat), longitude=float(lon))
            if est:
                out.at[idx, "avm_rent"] = est.get("rent") or est.get("price")
        addr = row.get("address")
        if isinstance(addr, str) and addr and client.budget.used < client.budget.max_requests:
            rec = client.property_record(addr)
            if rec:
                out.at[idx, "rentcast_year_built"] = rec.get("yearBuilt") or rec.get("year_built")
    return out


__all__ = ["RentCastClient", "RentCastError", "RequestBudget", "enrich_listings"]

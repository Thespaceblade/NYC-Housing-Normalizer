"""Pull Apify Zillow Search Scraper results into the local cache.

This module orchestrates a single Apify run (or several, one per Zillow search
URL), streams the resulting dataset items to disk, normalizes them through
``listings.listings_from_items``, and persists:

- ``data/raw/apify/<run_id>.jsonl``: verbatim items (one JSON object per line)
- ``data/processed/apify/<run_id>.parquet``: flattened canonical listings
- ``data/processed/apify_runs.parquet``: run metadata index (append-only)
- ``data/processed/apify_listings.parquet``: deduped union of all known runs

The "last successful run" is the authoritative dataset for the web viewer; if
a fresh run fails or returns zero items we keep serving the previous snapshot.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import config
from .apify_client import ApifyClient, ApifyError, RunInfo, ZILLOW_ACTOR
from .listings import listings_from_items


APIFY_RAW_DIR = config.RAW_DIR / "apify"
APIFY_PROCESSED_DIR = config.PROCESSED_DIR / "apify"
RUNS_INDEX = config.PROCESSED_DIR / "apify_runs.parquet"
LISTINGS_PATH = config.PROCESSED_DIR / "apify_listings.parquet"


@dataclass
class RunRecord:
    run_id: str
    actor_id: str
    dataset_id: str
    status: str
    started_at: str | None
    finished_at: str | None
    item_count: int
    usage_total_usd: float | None
    extraction_method: str
    n_search_urls: int
    fetched_at: str


def _ensure_dirs() -> None:
    APIFY_RAW_DIR.mkdir(parents=True, exist_ok=True)
    APIFY_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    config.PROCESSED_DIR.mkdir(parents=True, exist_ok=True)


def _save_raw_items(run_id: str, items: list[dict]) -> Path:
    path = APIFY_RAW_DIR / f"{run_id}.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps(it, ensure_ascii=False) + "\n")
    return path


def _append_run_index(record: RunRecord) -> None:
    df_new = pd.DataFrame([asdict(record)])
    if RUNS_INDEX.exists():
        df_old = pd.read_parquet(RUNS_INDEX)
        df = pd.concat([df_old, df_new], ignore_index=True)
        df = df.drop_duplicates(subset=["run_id"], keep="last")
    else:
        df = df_new
    df.to_parquet(RUNS_INDEX, index=False)


def _merge_into_master(latest: pd.DataFrame) -> pd.DataFrame:
    """Dedupe on ``listing_id``, keeping the latest ``fetched_at`` per id."""
    if latest.empty:
        if LISTINGS_PATH.exists():
            return pd.read_parquet(LISTINGS_PATH)
        return latest
    if LISTINGS_PATH.exists():
        old = pd.read_parquet(LISTINGS_PATH)
        combined = pd.concat([old, latest], ignore_index=True)
    else:
        combined = latest
    combined = combined.sort_values(
        "fetched_at", ascending=True, na_position="first"
    ).drop_duplicates(subset=["listing_id"], keep="last").reset_index(drop=True)
    combined.to_parquet(LISTINGS_PATH, index=False)
    return combined


def run_zillow_scraper(
    search_urls: list[dict],
    *,
    extraction_method: str = "PAGINATION_WITH_ZOOM_IN",
    max_items: int | None = 1000,
    max_total_charge_usd: float | None = 5.0,
    poll_seconds: float = 8.0,
    max_wait_seconds: float = 1800.0,
    client: ApifyClient | None = None,
    on_status: callable | None = None,
) -> tuple[RunInfo, pd.DataFrame]:
    """Run the Apify Zillow scraper end-to-end and return the normalized listings.

    The defaults (``max_items=1000``, ``max_total_charge_usd=5.0``) keep a single
    invocation well within the free monthly credit allotment.
    """
    if not search_urls:
        raise ValueError("search_urls must contain at least one entry")
    api = client or ApifyClient()
    _ensure_dirs()

    run_input = {
        "searchUrls": search_urls,
        "extractionMethod": extraction_method,
    }
    run_id = api.start_run(
        ZILLOW_ACTOR,
        run_input,
        max_items=max_items,
        max_total_charge_usd=max_total_charge_usd,
    )
    info = api.wait_for_run(
        run_id,
        poll_seconds=poll_seconds,
        max_wait_seconds=max_wait_seconds,
        on_status=on_status,
    )
    if info.status != "SUCCEEDED":
        raise ApifyError(
            f"Apify run {run_id} ended with status={info.status}; nothing was cached."
        )

    items = list(api.iter_dataset_items(info.dataset_id))
    _save_raw_items(info.run_id, items)
    fetched_at = datetime.now(timezone.utc).isoformat()
    listings = listings_from_items(items, fetched_at=fetched_at)
    listings.to_parquet(
        APIFY_PROCESSED_DIR / f"{info.run_id}.parquet", index=False
    )

    _append_run_index(RunRecord(
        run_id=info.run_id,
        actor_id=info.actor_id,
        dataset_id=info.dataset_id,
        status=info.status,
        started_at=info.started_at,
        finished_at=info.finished_at,
        item_count=int(len(items)),
        usage_total_usd=info.usage_total_usd,
        extraction_method=extraction_method,
        n_search_urls=len(search_urls),
        fetched_at=fetched_at,
    ))
    _merge_into_master(listings)
    return info, listings


def load_master_listings() -> pd.DataFrame:
    """Read the deduped union of all cached Apify listings (empty if none)."""
    if not LISTINGS_PATH.exists():
        return listings_from_items([])
    return pd.read_parquet(LISTINGS_PATH)


def load_runs_index() -> pd.DataFrame:
    if not RUNS_INDEX.exists():
        return pd.DataFrame(columns=[
            "run_id", "actor_id", "dataset_id", "status",
            "started_at", "finished_at", "item_count",
            "usage_total_usd", "extraction_method", "n_search_urls",
            "fetched_at",
        ])
    return pd.read_parquet(RUNS_INDEX)


__all__ = [
    "APIFY_PROCESSED_DIR",
    "APIFY_RAW_DIR",
    "LISTINGS_PATH",
    "RUNS_INDEX",
    "RunRecord",
    "load_master_listings",
    "load_runs_index",
    "run_zillow_scraper",
]

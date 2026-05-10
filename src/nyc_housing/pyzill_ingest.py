"""Optional ingestion path that uses [pyzill](https://github.com/johnbalvin/pyzill).

This adapter is a **direct alternative** to the Apify scraper. It hits Zillow's
search endpoint with a bbox + optional proxy and writes the same canonical
parquet caches the Apify path uses (``apify_listings.parquet`` /
``apify_runs.parquet``) so downstream code does not need to branch.

Two things you should know before turning it on:

1.  **pyzill is a third-party scraper.** Zillow may block requests without
    residential proxies. Set ``PYZILL_PROXY_URL`` (e.g.
    ``http://user:pass@host:port``) to route through your own provider; leave
    it blank to test from your IP at your own risk.
2.  **Coverage limit.** Per the [pyzill README](https://github.com/johnbalvin/pyzill),
    each bbox query returns ~500 results max. We tile NYC the same way the
    Apify path does (`zillow_search.tile_bbox`) and dedupe by zpid.

We deliberately keep the import lazy so the package is only required when this
command is actually invoked.
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Iterable

import pandas as pd

from . import apify_ingest, config, zillow_search
from .listings import flatten_zillow_item, listings_from_items


def _load_pyzill():
    try:
        import pyzill  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - environment specific
        raise SystemExit(
            "pyzill is not installed. Run `py -3 -m pip install pyzill` "
            "before using the pyzill ingestion path."
        ) from exc
    return pyzill


def _proxy() -> str | None:
    return os.environ.get("PYZILL_PROXY_URL") or None


def _adapt_pyzill_item(raw: dict) -> dict | None:
    """Convert a pyzill result row into the same shape ``flatten_zillow_item`` expects."""
    if not isinstance(raw, dict):
        return None
    # pyzill returns rows that mostly share Zillow's internal naming. We map a
    # few known aliases so ``flatten_zillow_item`` can use one code path.
    adapted = dict(raw)
    if "latLong" not in adapted and ("latitude" in adapted and "longitude" in adapted):
        adapted["latLong"] = {
            "latitude": adapted.get("latitude"),
            "longitude": adapted.get("longitude"),
        }
    if "imgSrc" not in adapted and adapted.get("image"):
        adapted["imgSrc"] = adapted.get("image")
    if "addressStreet" not in adapted and adapted.get("streetAddress"):
        adapted["addressStreet"] = adapted["streetAddress"]
    if "addressCity" not in adapted and adapted.get("city"):
        adapted["addressCity"] = adapted["city"]
    if "addressState" not in adapted and adapted.get("state"):
        adapted["addressState"] = adapted["state"]
    if "addressZipcode" not in adapted and adapted.get("zipcode"):
        adapted["addressZipcode"] = adapted["zipcode"]
    if "unformattedPrice" not in adapted and adapted.get("price"):
        adapted["unformattedPrice"] = adapted.get("price")
    return adapted


def _flatten_many(items: Iterable[dict], fetched_at: str) -> list[dict]:
    rows: list[dict] = []
    for raw in items:
        adapted = _adapt_pyzill_item(raw)
        if adapted is None:
            continue
        row = flatten_zillow_item(adapted, fetched_at=fetched_at)
        if row is not None:
            rows.append(row)
    return rows


def _query_one(pyzill, bbox: zillow_search.BBox, section: zillow_search.Section,
               proxy: str | None) -> list[dict]:
    """Best-effort call into pyzill that survives small API shape changes."""
    coordinates = {
        "ne_lat": bbox.north, "ne_long": bbox.east,
        "sw_lat": bbox.south, "sw_long": bbox.west,
    }
    zoom_value = 12
    # pyzill exposes one of several entry points across releases; try them in
    # order so the adapter is resilient to upstream renames.
    candidates = (
        "for_sale" if section == "for_sale" else "for_rent",
        "Rent" if section == "for_rent" else "Sale",
        "search",
    )
    last_err: Exception | None = None
    for name in candidates:
        fn = getattr(pyzill, name, None)
        if fn is None:
            continue
        try:
            result = fn(
                pagination=1,
                search_value="",
                min_beds=None,
                max_beds=None,
                min_bathrooms=None,
                max_bathrooms=None,
                min_price=None,
                max_price=None,
                ne_lat=bbox.north,
                ne_long=bbox.east,
                sw_lat=bbox.south,
                sw_long=bbox.west,
                zoom_value=zoom_value,
                proxy_url=proxy,
            )
        except TypeError:
            try:
                result = fn(coordinates, zoom_value, proxy)
            except Exception as exc:  # pragma: no cover - upstream dependent
                last_err = exc
                continue
        except Exception as exc:  # pragma: no cover - upstream dependent
            last_err = exc
            continue
        # pyzill returns either a flat list or {"mapResults": [...]}.
        if isinstance(result, dict):
            return list(result.get("mapResults") or result.get("listResults") or [])
        if isinstance(result, list):
            return result
    if last_err is not None:
        raise RuntimeError(f"pyzill calls all failed; last error: {last_err}")
    raise RuntimeError("Unable to locate a usable pyzill entry point.")


def run_pyzill_scraper(
    *,
    boroughs: list[str] | None,
    sections: list[zillow_search.Section],
    tile_cols: int = 1,
    tile_rows: int = 1,
    max_items: int = 1000,
    sleep_seconds: float = 1.0,
    on_status=None,
) -> pd.DataFrame:
    """Run pyzill across the borough bounding boxes and cache canonical listings."""
    pyzill = _load_pyzill()
    proxy = _proxy()
    if on_status:
        on_status("starting", {"proxy": bool(proxy), "boroughs": boroughs, "sections": sections})

    fetched_at = datetime.now(timezone.utc).isoformat()
    run_id = f"pyzill-{uuid.uuid4().hex[:8]}"

    chosen = boroughs or list(zillow_search.BOROUGH_BOUNDS.keys())
    rows: list[dict] = []
    raw_items: list[dict] = []
    for boro in chosen:
        bbox = zillow_search.BOROUGH_BOUNDS[boro]
        cells = (
            zillow_search.tile_bbox(bbox, tile_cols, tile_rows)
            if (tile_cols > 1 or tile_rows > 1) else [bbox]
        )
        for cell in cells:
            for section in sections:
                if len(rows) >= max_items:
                    break
                items = _query_one(pyzill, cell, section, proxy)
                raw_items.extend(items)
                rows.extend(_flatten_many(items, fetched_at=fetched_at))
                if on_status:
                    on_status("tile_done", {
                        "borough": boro, "section": section,
                        "items": len(items), "total": len(rows),
                    })
                time.sleep(max(0.0, sleep_seconds))

    apify_ingest._ensure_dirs()  # reuse the same on-disk layout
    raw_path = apify_ingest.APIFY_RAW_DIR / f"{run_id}.jsonl"
    with raw_path.open("w", encoding="utf-8") as fh:
        import json as _json
        for item in raw_items:
            fh.write(_json.dumps(item, ensure_ascii=False) + "\n")

    listings = listings_from_items([], fetched_at=fetched_at)  # establish schema
    if rows:
        listings = pd.DataFrame(rows, columns=list(listings.columns))
        listings = listings.drop_duplicates(subset=["listing_id"], keep="last")
        listings = listings.reset_index(drop=True)
    listings.to_parquet(
        apify_ingest.APIFY_PROCESSED_DIR / f"{run_id}.parquet", index=False
    )

    apify_ingest._append_run_index(apify_ingest.RunRecord(
        run_id=run_id,
        actor_id="pyzill/local",
        dataset_id=run_id,
        status="SUCCEEDED",
        started_at=fetched_at,
        finished_at=datetime.now(timezone.utc).isoformat(),
        item_count=int(len(raw_items)),
        usage_total_usd=0.0,
        extraction_method="pyzill_bbox",
        n_search_urls=len(chosen) * tile_cols * tile_rows * len(sections),
        fetched_at=fetched_at,
    ))
    apify_ingest._merge_into_master(listings)
    if on_status:
        on_status("done", {"run_id": run_id, "rows": len(listings)})
    return listings


__all__ = ["run_pyzill_scraper"]

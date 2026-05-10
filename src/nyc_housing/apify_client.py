"""Minimal Apify REST client for running the Zillow Search Scraper.

The MCP-server path is great for interactive exploration in Cursor, but the
production pipeline (CLI / Docker / CI) needs a self-contained HTTP client. We
intentionally keep this tiny and dependency-free: just ``requests`` + retry on
``429``/transient errors.

Cost discipline lives here. Every run is started with both:

- ``maxItems``: hard cap on items the actor will produce.
- ``maxTotalChargeUsd``: hard cap on platform charge for the run.

Whichever triggers first stops the run; you cannot "accidentally" outrun your
budget by scraping a dense map area.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Iterator

import requests


APIFY_BASE = "https://api.apify.com/v2"
ZILLOW_ACTOR = "maxcopell~zillow-scraper"

TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}


class ApifyError(RuntimeError):
    """Anything that goes wrong while talking to the Apify API."""


@dataclass
class RunInfo:
    run_id: str
    actor_id: str
    dataset_id: str
    status: str
    started_at: str | None
    finished_at: str | None
    item_count: int | None
    usage_total_usd: float | None


class ApifyClient:
    """Wraps the subset of the Apify REST API the pipeline needs.

    See https://docs.apify.com/api/v2 for the full surface; we deliberately
    cover only: start run, poll, list dataset items.
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        session: requests.Session | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.token = token or os.environ.get("APIFY_TOKEN")
        if not self.token:
            raise ApifyError(
                "No Apify token found. Set APIFY_TOKEN in your environment "
                "(or pass token=... to ApifyClient)."
            )
        self.session = session or requests.Session()
        self.timeout = timeout

    # --- low-level helpers ------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        max_attempts: int = 5,
    ) -> requests.Response:
        url = f"{APIFY_BASE}{path}"
        params = {**(params or {}), "token": self.token}
        backoff = 1.5
        for attempt in range(1, max_attempts + 1):
            resp = self.session.request(
                method,
                url,
                params=params,
                json=json_body,
                timeout=self.timeout,
            )
            if resp.status_code < 400:
                return resp
            if resp.status_code in (429, 502, 503, 504) and attempt < max_attempts:
                time.sleep(backoff ** attempt)
                continue
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text[:500]
            raise ApifyError(
                f"Apify {method} {path} failed with {resp.status_code}: {detail}"
            )
        raise ApifyError(f"Apify {method} {path}: exhausted retries")

    # --- run lifecycle ----------------------------------------------------

    def start_run(
        self,
        actor: str,
        run_input: dict,
        *,
        max_items: int | None = None,
        max_total_charge_usd: float | None = None,
        memory_mbytes: int | None = None,
        timeout_secs: int | None = None,
        build: str = "latest",
    ) -> str:
        """Start an actor run and return its run id.

        ``max_items`` and ``max_total_charge_usd`` are the safety net: they are
        platform-enforced hard caps, not soft suggestions in our own code.
        """
        params: dict[str, Any] = {"build": build}
        if max_items is not None:
            params["maxItems"] = int(max_items)
        if max_total_charge_usd is not None:
            params["maxTotalChargeUsd"] = float(max_total_charge_usd)
        if memory_mbytes is not None:
            params["memory"] = int(memory_mbytes)
        if timeout_secs is not None:
            params["timeout"] = int(timeout_secs)

        resp = self._request(
            "POST",
            f"/acts/{actor}/runs",
            params=params,
            json_body=run_input,
        )
        data = resp.json().get("data", {})
        run_id = data.get("id")
        if not run_id:
            raise ApifyError(f"Apify did not return a run id: {data}")
        return run_id

    def get_run(self, run_id: str) -> dict:
        return self._request("GET", f"/actor-runs/{run_id}").json().get("data", {})

    def wait_for_run(
        self,
        run_id: str,
        *,
        poll_seconds: float = 5.0,
        max_wait_seconds: float = 3600.0,
        on_status: callable | None = None,
    ) -> RunInfo:
        """Poll until the run reaches a terminal state, returning ``RunInfo``."""
        deadline = time.monotonic() + max_wait_seconds
        last_status: str | None = None
        while True:
            data = self.get_run(run_id)
            status = data.get("status", "UNKNOWN")
            if status != last_status and on_status is not None:
                on_status(status, data)
                last_status = status
            if status in TERMINAL_STATUSES:
                stats = data.get("stats", {}) or {}
                usage = data.get("usageTotalUsd")
                return RunInfo(
                    run_id=data.get("id", run_id),
                    actor_id=data.get("actId", ""),
                    dataset_id=data.get("defaultDatasetId", ""),
                    status=status,
                    started_at=data.get("startedAt"),
                    finished_at=data.get("finishedAt"),
                    item_count=stats.get("outputBodyLen") or stats.get("inputBodyLen"),
                    usage_total_usd=float(usage) if usage is not None else None,
                )
            if time.monotonic() > deadline:
                raise ApifyError(
                    f"Run {run_id} did not finish within {max_wait_seconds:.0f}s "
                    f"(last status: {status})"
                )
            time.sleep(poll_seconds)

    # --- dataset access ---------------------------------------------------

    def iter_dataset_items(
        self,
        dataset_id: str,
        *,
        page_size: int = 1000,
        clean: bool = True,
    ) -> Iterator[dict]:
        """Stream items from a dataset, transparently paginating."""
        offset = 0
        while True:
            resp = self._request(
                "GET",
                f"/datasets/{dataset_id}/items",
                params={
                    "format": "json",
                    "limit": page_size,
                    "offset": offset,
                    "clean": "true" if clean else "false",
                },
            )
            try:
                items = resp.json()
            except ValueError as e:
                raise ApifyError(f"Dataset {dataset_id} returned non-JSON: {e}")
            if not items:
                return
            yield from items
            if len(items) < page_size:
                return
            offset += len(items)


__all__ = ["ApifyClient", "ApifyError", "RunInfo", "ZILLOW_ACTOR"]

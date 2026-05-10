"""Routing provider abstraction for the work-anchor commute feature.

Goal: convert a batch of ``(origin_lat, origin_lon) -> destination`` pairs into
expected travel time **minutes** for either transit or driving, using one of a
few interchangeable backends. The web UI calls this through a thin HTTP proxy
(see ``serve.py``) so paid API keys never leave the server.

Providers:

- ``google_routes`` - Google Routes API ``computeRouteMatrix``. Supports both
  ``transit`` and ``driving`` with traffic-aware estimates. Requires
  ``GOOGLE_MAPS_API_KEY``.
- ``straight_line`` - haversine distance times a per-mode average speed. No
  external dependency; always available so the UI degrades gracefully when no
  API key is configured. Marked as ``approximate=True`` in responses so the
  client can show a disclaimer.

The provider is selected at process start via ``ROUTING_PROVIDER`` (auto-detect
otherwise: ``google_routes`` when a key is set, else ``straight_line``).
"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from typing import Literal

import requests


logger = logging.getLogger(__name__)

Mode = Literal["transit", "driving"]


# Crude per-mode average speeds used by the straight-line fallback. These are
# intentionally pessimistic so the fallback never makes the UI feel optimistic
# compared to a real router.
_STRAIGHT_MIN_PER_KM = {
    "driving": 2.4,   # ~25 km/h door-to-door in dense urban traffic
    "transit": 4.2,   # ~14 km/h door-to-door including walks + waits
}
# A constant overhead per trip (mostly the access leg you always pay).
_STRAIGHT_OVERHEAD_MIN = {
    "driving": 2.0,
    "transit": 6.0,
}


@dataclass(frozen=True)
class CommuteResult:
    """One origin-to-destination travel-time estimate."""

    minutes: float | None
    distance_m: float | None
    approximate: bool


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    rad = math.pi / 180.0
    dlat = (lat2 - lat1) * rad
    dlon = (lon2 - lon1) * rad
    a = (math.sin(dlat / 2) ** 2
         + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin(dlon / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def _normalize_mode(mode: str) -> Mode:
    m = (mode or "").lower()
    if m in ("transit", "subway", "rail", "bus"):
        return "transit"
    return "driving"


def _validate_coord(lat: float, lon: float) -> None:
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError("Non-finite coordinate")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"Coordinate out of range: ({lat}, {lon})")


class RoutingProvider:
    """Interface implemented by every concrete routing backend."""

    name: str = "abstract"
    requires_key: bool = False
    approximate: bool = False
    supported_modes: tuple[Mode, ...] = ("transit", "driving")

    def commute_matrix(
        self,
        origins: list[tuple[float, float]],
        destination: tuple[float, float],
        mode: Mode,
        departure_iso: str | None = None,
    ) -> list[CommuteResult]:
        raise NotImplementedError


class StraightLineProvider(RoutingProvider):
    """No-API fallback: haversine distance with per-mode average speed.

    Useful when (a) no key is configured, (b) the user is offline, or (c) the
    server side proxy is unavailable. Results are marked approximate so the UI
    can warn the user that filters / scoring are not calibrated.
    """

    name = "straight_line"
    requires_key = False
    approximate = True

    def commute_matrix(
        self,
        origins: list[tuple[float, float]],
        destination: tuple[float, float],
        mode: Mode,
        departure_iso: str | None = None,
    ) -> list[CommuteResult]:
        dlat, dlon = destination
        _validate_coord(dlat, dlon)
        per_km = _STRAIGHT_MIN_PER_KM[mode]
        overhead = _STRAIGHT_OVERHEAD_MIN[mode]
        out: list[CommuteResult] = []
        for olat, olon in origins:
            try:
                _validate_coord(olat, olon)
            except ValueError:
                out.append(CommuteResult(None, None, True))
                continue
            km = _haversine_km(olat, olon, dlat, dlon)
            minutes = overhead + per_km * km
            out.append(CommuteResult(minutes=minutes, distance_m=km * 1000.0, approximate=True))
        return out


class GoogleRoutesProvider(RoutingProvider):
    """Google Routes API ``computeRouteMatrix`` adapter.

    https://developers.google.com/maps/documentation/routes/compute_route_matrix

    Notes:
    - The matrix endpoint streams responses; we accumulate them by index.
    - Transit + Driving are both supported, but the field mask differs.
    - We cap one call at 25 origins for safety; the proxy chunks for us.
    """

    name = "google_routes"
    requires_key = True
    approximate = False

    _URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
    _CHUNK = 25
    _TIMEOUT_S = 25.0

    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise ValueError("GoogleRoutesProvider requires a non-empty API key")
        self._key = api_key
        self._session = requests.Session()

    @staticmethod
    def _waypoint(lat: float, lon: float) -> dict:
        return {"waypoint": {"location": {"latLng": {"latitude": lat, "longitude": lon}}}}

    def commute_matrix(
        self,
        origins: list[tuple[float, float]],
        destination: tuple[float, float],
        mode: Mode,
        departure_iso: str | None = None,
    ) -> list[CommuteResult]:
        dlat, dlon = destination
        _validate_coord(dlat, dlon)
        results: list[CommuteResult | None] = [None] * len(origins)

        for start in range(0, len(origins), self._CHUNK):
            chunk = origins[start : start + self._CHUNK]
            body: dict = {
                "origins": [self._waypoint(lat, lon) for lat, lon in chunk],
                "destinations": [self._waypoint(dlat, dlon)],
                "travelMode": "TRANSIT" if mode == "transit" else "DRIVE",
            }
            if mode == "transit":
                if departure_iso:
                    body["departureTime"] = departure_iso
                body["transitPreferences"] = {"routingPreference": "LESS_WALKING"}
            else:
                body["routingPreference"] = "TRAFFIC_AWARE"
                if departure_iso:
                    body["departureTime"] = departure_iso
            headers = {
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._key,
                # ``duration`` is total trip time; ``distanceMeters`` is path length.
                "X-Goog-FieldMask": (
                    "originIndex,destinationIndex,status,condition,"
                    "duration,distanceMeters"
                ),
            }
            try:
                r = self._session.post(self._URL, json=body, headers=headers, timeout=self._TIMEOUT_S)
                r.raise_for_status()
                payload = r.json()
            except requests.RequestException as exc:
                logger.warning("Google Routes request failed: %s", exc)
                payload = []
            except ValueError as exc:
                logger.warning("Google Routes returned malformed JSON: %s", exc)
                payload = []

            if not isinstance(payload, list):
                payload = []

            for entry in payload:
                try:
                    oi = int(entry.get("originIndex", -1))
                except (TypeError, ValueError):
                    continue
                if oi < 0 or oi >= len(chunk):
                    continue
                status = entry.get("condition", "")
                duration = entry.get("duration")
                distance = entry.get("distanceMeters")
                if status in ("ROUTE_NOT_FOUND_AT_DEPARTURE_TIME", "ROUTE_NOT_FOUND"):
                    results[start + oi] = CommuteResult(None, None, False)
                    continue
                minutes = None
                if isinstance(duration, str) and duration.endswith("s"):
                    try:
                        minutes = float(duration[:-1]) / 60.0
                    except ValueError:
                        minutes = None
                distance_m = float(distance) if isinstance(distance, (int, float)) else None
                results[start + oi] = CommuteResult(
                    minutes=minutes,
                    distance_m=distance_m,
                    approximate=False,
                )

        # Any indices the provider skipped fall back to None (the client will
        # treat that as "unknown" and use its local approximation for ranking).
        return [r or CommuteResult(None, None, False) for r in results]


_PROVIDER_CACHE: RoutingProvider | None = None


def get_provider() -> RoutingProvider:
    """Return a process-wide singleton provider, configured from env.

    Selection order:
    1. ``ROUTING_PROVIDER`` env (``google_routes`` | ``straight_line``)
    2. Auto: ``google_routes`` if ``GOOGLE_MAPS_API_KEY`` is set, else
       ``straight_line``.
    """

    global _PROVIDER_CACHE
    if _PROVIDER_CACHE is not None:
        return _PROVIDER_CACHE

    desired = (os.environ.get("ROUTING_PROVIDER") or "").strip().lower()
    key = (os.environ.get("GOOGLE_MAPS_API_KEY") or "").strip()
    if not desired:
        desired = "google_routes" if key else "straight_line"

    if desired == "google_routes":
        if not key:
            logger.warning(
                "ROUTING_PROVIDER=google_routes but GOOGLE_MAPS_API_KEY is empty; "
                "falling back to straight_line."
            )
            _PROVIDER_CACHE = StraightLineProvider()
        else:
            _PROVIDER_CACHE = GoogleRoutesProvider(api_key=key)
    else:
        _PROVIDER_CACHE = StraightLineProvider()
    logger.info("Routing provider selected: %s", _PROVIDER_CACHE.name)
    return _PROVIDER_CACHE


def reset_provider_cache() -> None:
    """Forget the cached provider. Mostly for tests."""

    global _PROVIDER_CACHE
    _PROVIDER_CACHE = None


def provider_info() -> dict:
    """Small descriptor the client uses to decide whether to hit the proxy."""

    p = get_provider()
    return {
        "provider": p.name,
        "approximate": p.approximate,
        "requires_key": p.requires_key,
        "modes": list(p.supported_modes),
    }

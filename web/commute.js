"use strict";

// Commute-time service for the work anchor.
//
// Responsibilities:
// 1. Snap listing lat/lon to a coarse grid so thousands of points collapse to
//    hundreds of unique origins per session (cache friendly + fewer API calls).
// 2. Return travel-time **minutes** for (origin, work, mode, departureBucket).
//    Real values come from /api/commute-matrix (server-side provider); when
//    the proxy is missing or the provider is degraded, we fall back to a
//    transparent haversine-times-speed estimate marked as approximate.
// 3. Persist results in localStorage keyed by route signature so a refresh
//    doesn't re-spend the user's API quota.
//
// The app loads `window.HousingCommute` once at boot:
//   await HousingCommute.init();
// then asks for minutes synchronously via getMinutes(); long-tail lookups go
// through prefetchMissing(features, ...) which resolves once the batch comes
// back. Callers refresh the map when the promise resolves.

const CACHE_KEY = "nyc-housing-commute-cache-v1";
const CACHE_MAX_ENTRIES = 12000;       // ~1MB JSON budget, well under 5MB cap.
const GRID_CELL_DEG = 0.002;           // ~220 m at NYC's latitude.
const BATCH_SIZE = 25;                 // matches the server-side provider chunk.
const FETCH_BUDGET_PER_REFRESH = 600;  // ceiling on origins fetched per refresh.

// Per-mode straight-line speeds for the client-only fallback. These match
// the server's StraightLineProvider so the UI never disagrees with the API.
const STRAIGHT_MIN_PER_KM = { driving: 2.4, transit: 4.2 };
const STRAIGHT_OVERHEAD_MIN = { driving: 2.0, transit: 6.0 };

let routingInfo = null;          // populated by init()
let cache = new Map();           // key -> { minutes, distance_m, approximate, ts }
let inFlight = null;             // Promise serializing prefetch batches.

function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a = Math.sin(dLat / 2) ** 2 +
            Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(a));
}

function approximateMinutes(lat, lon, work, mode) {
  if (!work || work.lat == null || work.lon == null) return null;
  const km = haversineKm(lat, lon, work.lat, work.lon);
  const perKm = STRAIGHT_MIN_PER_KM[mode] ?? STRAIGHT_MIN_PER_KM.transit;
  const overhead = STRAIGHT_OVERHEAD_MIN[mode] ?? STRAIGHT_OVERHEAD_MIN.transit;
  return overhead + perKm * km;
}

function snapCell(value) {
  return Math.round(value / GRID_CELL_DEG);
}

function originKey(lat, lon) {
  return `${snapCell(lat)}:${snapCell(lon)}`;
}

function destKey(work) {
  return `${snapCell(work.lat)}:${snapCell(work.lon)}`;
}

function bucketKey(b) {
  return b || "default";
}

function fullKey(originLatLon, work, mode, bucket) {
  const [lat, lon] = originLatLon;
  return `${originKey(lat, lon)}|${destKey(work)}|${mode}|${bucketKey(bucket)}`;
}

function loadFromStorage() {
  try {
    const raw = localStorage.getItem(CACHE_KEY);
    if (!raw) return new Map();
    const obj = JSON.parse(raw);
    if (!obj || typeof obj !== "object") return new Map();
    return new Map(Object.entries(obj));
  } catch (e) {
    console.warn("commute: failed to load cache", e);
    return new Map();
  }
}

function persistToStorage() {
  try {
    // Evict oldest entries (by `ts`) if we ever exceed the soft cap.
    if (cache.size > CACHE_MAX_ENTRIES) {
      const sorted = [...cache.entries()].sort((a, b) => (a[1].ts || 0) - (b[1].ts || 0));
      const drop = cache.size - CACHE_MAX_ENTRIES;
      for (let i = 0; i < drop; i++) cache.delete(sorted[i][0]);
    }
    const obj = Object.fromEntries(cache);
    localStorage.setItem(CACHE_KEY, JSON.stringify(obj));
  } catch (e) {
    console.warn("commute: failed to persist cache (quota?)", e);
  }
}

async function fetchRoutingInfo() {
  try {
    const r = await fetch("api/routing-info", { cache: "no-store" });
    if (!r.ok) throw new Error("routing-info status " + r.status);
    return await r.json();
  } catch (e) {
    // Proxy is unreachable (e.g. user is serving with `python -m http.server`).
    // Fall back to the straight-line approximation in-process so the feature
    // still works, but the UI will surface a "no routing API" disclaimer.
    return {
      provider: "client_fallback",
      approximate: true,
      requires_key: false,
      modes: ["transit", "driving"],
      offline: true,
    };
  }
}

async function postCommuteMatrix(origins, work, mode, departureIso) {
  const body = {
    origins,
    destination: [work.lat, work.lon],
    mode,
    departure_iso: departureIso || null,
  };
  const r = await fetch("api/commute-matrix", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const text = await r.text().catch(() => "");
    throw new Error(`commute-matrix ${r.status}: ${text.slice(0, 200)}`);
  }
  return await r.json();
}

function uniqueOrigins(features, work, mode, bucket) {
  // Pick one representative lat/lon per grid cell. We pick the centroid so
  // the cached result is a fair stand-in for every listing in that cell.
  const buckets = new Map();
  for (const f of features) {
    const c = f.geometry?.coordinates;
    if (!c) continue;
    const [lon, lat] = c;
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
    const key = originKey(lat, lon);
    if (!buckets.has(key)) buckets.set(key, { sumLat: lat, sumLon: lon, n: 1 });
    else {
      const b = buckets.get(key);
      b.sumLat += lat; b.sumLon += lon; b.n += 1;
    }
  }
  const out = [];
  for (const [originGrid, b] of buckets.entries()) {
    const lat = b.sumLat / b.n, lon = b.sumLon / b.n;
    const fk = `${originGrid}|${destKey(work)}|${mode}|${bucketKey(bucket)}`;
    if (cache.has(fk)) continue; // already known
    out.push({ originGrid, lat, lon, fk });
  }
  return out;
}

async function prefetchMissing(features, work, mode, bucket, departureIso) {
  if (!work || work.lat == null || work.lon == null) return { added: 0 };
  if (!features.length) return { added: 0 };
  // Serialize concurrent calls so we don't double-fetch the same cells.
  if (inFlight) await inFlight.catch(() => {});

  let resolveOuter, rejectOuter;
  inFlight = new Promise((res, rej) => { resolveOuter = res; rejectOuter = rej; });

  try {
    const missing = uniqueOrigins(features, work, mode, bucket).slice(0, FETCH_BUDGET_PER_REFRESH);
    if (!missing.length) { resolveOuter({ added: 0 }); return { added: 0 }; }
    // Skip the network entirely when the proxy isn't reachable; cache the
    // approximation instead so we don't re-compute it next refresh.
    const offline = routingInfo?.offline;
    let added = 0;
    if (offline) {
      const now = Date.now();
      for (const m of missing) {
        const minutes = approximateMinutes(m.lat, m.lon, work, mode);
        cache.set(m.fk, {
          minutes,
          distance_m: haversineKm(m.lat, m.lon, work.lat, work.lon) * 1000,
          approximate: true,
          ts: now,
        });
        added += 1;
      }
      persistToStorage();
      resolveOuter({ added });
      return { added };
    }
    for (let i = 0; i < missing.length; i += BATCH_SIZE) {
      const chunk = missing.slice(i, i + BATCH_SIZE);
      const origins = chunk.map(c => [c.lat, c.lon]);
      let resp;
      try {
        resp = await postCommuteMatrix(origins, work, mode, departureIso);
      } catch (e) {
        // On API error, still cache the approximation so we keep moving.
        console.warn("commute: batch failed, falling back to approx", e);
        resp = {
          minutes: chunk.map(c => approximateMinutes(c.lat, c.lon, work, mode)),
          distance_m: chunk.map(c => haversineKm(c.lat, c.lon, work.lat, work.lon) * 1000),
          approximate: true,
          provider: "client_fallback",
        };
      }
      const now = Date.now();
      const approx = !!resp.approximate;
      for (let j = 0; j < chunk.length; j++) {
        const minutes = resp.minutes?.[j];
        const dist = resp.distance_m?.[j];
        cache.set(chunk[j].fk, {
          minutes: Number.isFinite(minutes) ? minutes : approximateMinutes(chunk[j].lat, chunk[j].lon, work, mode),
          distance_m: Number.isFinite(dist) ? dist : (haversineKm(chunk[j].lat, chunk[j].lon, work.lat, work.lon) * 1000),
          approximate: approx || !Number.isFinite(minutes),
          ts: now,
        });
        added += 1;
      }
      persistToStorage();
    }
    resolveOuter({ added });
    return { added };
  } catch (e) {
    rejectOuter(e);
    throw e;
  } finally {
    inFlight = null;
  }
}

function getMinutes(latLon, work, mode, bucket) {
  if (!work || work.lat == null || work.lon == null) return null;
  const [lat, lon] = latLon;
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  const fk = fullKey([lat, lon], work, mode, bucket);
  const hit = cache.get(fk);
  if (hit) return hit;
  // Cache miss: return a placeholder backed by the approximation so the
  // ranking still degrades gracefully while the real value loads.
  return {
    minutes: approximateMinutes(lat, lon, work, mode),
    distance_m: haversineKm(lat, lon, work.lat, work.lon) * 1000,
    approximate: true,
    ts: 0,
  };
}

function defaultDepartureIso(policy) {
  // Build a *future* weekday morning in local time so the routing provider's
  // transit schedule applies. We deliberately don't pin a year so the value
  // stays valid as the calendar advances.
  const now = new Date();
  const d = new Date(now);
  const policyLower = (policy || "weekday_am_peak").toLowerCase();
  if (policyLower === "now") return null;
  // Move forward to next weekday.
  d.setDate(d.getDate() + 1);
  while (d.getDay() === 0 || d.getDay() === 6) d.setDate(d.getDate() + 1);
  if (policyLower === "weekday_pm_peak") d.setHours(17, 30, 0, 0);
  else if (policyLower === "weekday_midday") d.setHours(12, 30, 0, 0);
  else d.setHours(8, 30, 0, 0); // weekday_am_peak default
  return d.toISOString();
}

function clearCache() {
  cache = new Map();
  try { localStorage.removeItem(CACHE_KEY); } catch (e) {}
}

async function init() {
  cache = loadFromStorage();
  routingInfo = await fetchRoutingInfo();
}

window.HousingCommute = {
  init,
  getMinutes,
  prefetchMissing,
  defaultDepartureIso,
  clearCache,
  info: () => ({ ...routingInfo }),
  GRID_CELL_DEG,
};

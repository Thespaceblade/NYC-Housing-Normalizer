"use strict";

const RESID_CLAMP = 0.7;
const MAX_LIST_ROWS = 300;
// Beyond this (about half, or double, the expected price) a sale is more likely
// a family transfer, a partial interest or a record error than a real bargain.
const UNUSUAL_RESID = 0.7;
const NYC_CENTER = [40.7295, -73.99];
const DEFAULT_ZOOM = 11;

// Auto-mode: below this zoom we draw the area heat; at/above it we draw points.
const HEAT_ZOOM_BREAK = 13;

const BOROUGH_NAMES = {
  MN: "Manhattan", BX: "Bronx", BK: "Brooklyn", QN: "Queens", SI: "Staten Island",
};

const RECORD_TYPES = ["dof_sale", "listing_sale", "listing_rent"];
const RECORD_TYPE_LABELS = {
  dof_sale: "Recent sale",
  listing_sale: "For sale",
  listing_rent: "For rent",
};
// Marker stroke colors used to disambiguate record types at a glance.
const RECORD_TYPE_STROKES = {
  dof_sale: "#f5a623",
  listing_sale: "#4ea1ff",
  listing_rent: "#c471f5",
};

const state = {
  features: [],
  filtered: [],
  activeId: null,
  manifest: {},
  nycLandRings: [],
  prefs: null,
  ntaMetrics: null,
  filters: {
    recordTypes: new Set(RECORD_TYPES),
    boroughs: new Set(),
    nta: "",
    classCategory: "",
    priceMin: null, priceMax: null,
    residMin: null, residMax: null,
    yearBuiltMin: null,
  },
  sortBy: "user_score_desc",
  mapMode: "auto", // "auto" | "overview" | "explore"
  _goalSyncedFor: null,
  _activePreset: "all",
  _commuteSig: null,        // last (work x mode x bucket) signature we prefetched for
  _commutePrefetching: false,
  ntaPool: [],              // everything matching the filters except the neighborhood one
  ntaSort: "fit",
  compare: [],
};

const els = {
  map: null,
  cluster: null,
  subwayLayer: null,
  entranceLayer: null,
  heatLayer: null,
  workLayer: null,
  list: document.getElementById("list"),
  listCount: document.getElementById("list-count"),
  listPanel: document.getElementById("list-panel"),
  detailPanel: document.getElementById("detail-panel"),
  emptyState: document.getElementById("empty-state"),
  emptyTitle: document.getElementById("empty-title"),
  emptyBody: document.getElementById("empty-body"),
  filterBorough: document.getElementById("filter-borough"),
  filterNta: document.getElementById("filter-nta"),
  filterClass: document.getElementById("filter-class"),
  priceMin: document.getElementById("price-min"),
  priceMax: document.getElementById("price-max"),
  residMin: document.getElementById("resid-min"),
  residMax: document.getElementById("resid-max"),
  yearBuiltMin: document.getElementById("year-built-min"),
  sortBy: document.getElementById("sort-by"),
  layerSubway: document.getElementById("layer-subway"),
  layerEntrances: document.getElementById("layer-entrances"),
  layerWork: document.getElementById("layer-work"),
  topbarStats: document.getElementById("topbar-stats"),
  topbarFreshness: document.getElementById("topbar-freshness"),
  resetBtn: document.getElementById("reset-filters"),
  mapLegend: document.getElementById("map-legend"),
  legendLabel: document.getElementById("legend-label"),
  prefsSummary: document.getElementById("prefs-summary-line"),
  modeHint: document.getElementById("mode-hint"),
};

// ---------------------------------------------------------------------------
// Field accessors
// ---------------------------------------------------------------------------

function priceOf(p) {
  const v = p.price_amount;
  return v == null || !isFinite(v) ? null : v;
}

function idOf(p) {
  return p.feature_id || (p.bbl ? `dof:${p.bbl}` : p.listing_id || "");
}

function sqftOf(p) { return p.sqft ?? p.effective_sqft ?? null; }

function isRent(p) { return p.record_type === "listing_rent"; }

function pricePerSqft(p) {
  const price = priceOf(p), sqft = sqftOf(p);
  return price && sqft ? price / sqft : null;
}

function isUnusual(p) {
  return p.residual != null && Math.abs(p.residual) > UNUSUAL_RESID;
}

// "03 THREE FAMILY DWELLINGS" -> "Three family dwellings"
function buildingType(p) {
  const s = String(p.building_class_category || p.home_type || "")
    .replace(/^\d+[A-Z]?\s+/, "").replace(/_/g, " ").toLowerCase();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

// City records are all caps: "24 AVENUE C" -> "24 Avenue C", "7TH" -> "7th".
function titleCase(s) {
  return String(s || "").toLowerCase().replace(/\b[a-z]/g, c => c.toUpperCase());
}

// ---------------------------------------------------------------------------
// Formatting helpers
// ---------------------------------------------------------------------------

const NA = "N/A";

function fmtCurrency(v, { perMonth = false } = {}) {
  if (v == null || !isFinite(v)) return NA;
  const s = v.toLocaleString("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: 0,
  });
  return perMonth ? s + "/mo" : s;
}

function fmtMeters(v) {
  if (v == null || !isFinite(v)) return NA;
  if (v < 1000) return Math.round(v) + " m";
  return (v / 1000).toFixed(1) + " km";
}

function fmtKm(v) {
  if (v == null || !isFinite(v)) return NA;
  if (v < 1) return Math.round(v * 1000) + " m";
  return v.toFixed(1) + " km";
}

function fmtMinutes(v, { approximate = false } = {}) {
  if (v == null || !isFinite(v)) return NA;
  const rounded = v >= 60 ? Math.round(v) : Math.round(v / 5) * 5 || Math.round(v);
  const prefix = approximate ? "~" : "";
  if (rounded < 60) return `${prefix}${rounded} min`;
  const hrs = Math.floor(rounded / 60);
  const mins = rounded - hrs * 60;
  return `${prefix}${hrs}h ${mins}m`;
}

function fmtDate(s) {
  if (!s) return "";
  return String(s).slice(0, 10);
}

function fmtRelative(iso) {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (!isFinite(t)) return "";
  const diffMs = Date.now() - t;
  const days = Math.round(diffMs / (1000 * 60 * 60 * 24));
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 14) return `${days} days ago`;
  if (days < 60) return `${Math.round(days / 7)} weeks ago`;
  if (days < 365) return `${Math.round(days / 30)} months ago`;
  return `${(days / 365).toFixed(1)} years ago`;
}

function numOrNull(v) {
  if (v === "" || v == null) return null;
  const n = +v;
  return isFinite(n) ? n : null;
}

function debounced(fn, ms) {
  let t = 0;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

// ---------------------------------------------------------------------------
// NYC land mask from NTA polygons (skip heat over harbor / open water)
// ---------------------------------------------------------------------------

function collectExteriorRings(geom) {
  const out = [];
  if (!geom || !geom.coordinates) return out;
  if (geom.type === "Polygon") {
    if (geom.coordinates[0]?.length) out.push(geom.coordinates[0]);
  } else if (geom.type === "MultiPolygon") {
    for (const poly of geom.coordinates) {
      if (poly[0]?.length) out.push(poly[0]);
    }
  }
  return out;
}

function ringWithBBox(ring) {
  let minLon = Infinity, maxLon = -Infinity, minLat = Infinity, maxLat = -Infinity;
  for (const [x, y] of ring) {
    minLon = Math.min(minLon, x); maxLon = Math.max(maxLon, x);
    minLat = Math.min(minLat, y); maxLat = Math.max(maxLat, y);
  }
  return { ring, minLon, maxLon, minLat, maxLat };
}

function ringsFromNtaFeatureCollection(fc) {
  const rings = [];
  for (const f of fc.features || []) {
    for (const r of collectExteriorRings(f.geometry)) rings.push(ringWithBBox(r));
  }
  return rings;
}

function pointInRing(lon, lat, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i][0], yi = ring[i][1];
    const xj = ring[j][0], yj = ring[j][1];
    const intersect = ((yi > lat) !== (yj > lat)) &&
      (lon < (xj - xi) * (lat - yi) / (yj - yi || 1e-12) + xi);
    if (intersect) inside = !inside;
  }
  return inside;
}

function pointInNycLand(lon, lat, rings) {
  if (!rings.length) return true;
  for (const { ring, minLon, maxLon, minLat, maxLat } of rings) {
    if (lon < minLon || lon > maxLon || lat < minLat || lat > maxLat) continue;
    if (pointInRing(lon, lat, ring)) return true;
  }
  return false;
}

function metersPerDegree(lat) {
  const cos = Math.cos((lat * Math.PI) / 180);
  return { lat: 111_320, lon: 111_320 * Math.max(0.2, cos) };
}

function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a = Math.sin(dLat / 2) ** 2 +
            Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(a));
}

// ---------------------------------------------------------------------------
// Color ramps
// ---------------------------------------------------------------------------

function residualToColor(r) {
  if (r == null || !isFinite(r)) return "#7d8896";
  const t = Math.max(-1, Math.min(1, r / RESID_CLAMP));
  if (t < 0) {
    const k = Math.abs(t);
    const r1 = Math.round(45 + (200 - 45) * (1 - k));
    const g1 = Math.round(204 + (220 - 204) * (1 - k));
    const b1 = Math.round(113 + (200 - 113) * (1 - k));
    return `rgb(${r1},${g1},${b1})`;
  }
  const k = t;
  const r1 = Math.round(231 + (220 - 231) * (1 - k));
  const g1 = Math.round(76 + (200 - 76) * (1 - k));
  const b1 = Math.round(60 + (200 - 60) * (1 - k));
  return `rgb(${r1},${g1},${b1})`;
}

function userScoreToColor(s) {
  if (s == null || !isFinite(s)) return "#7d8896";
  const t = Math.max(0, Math.min(1, s));
  if (t < 0.5) {
    const k = t / 0.5;
    const r = Math.round(89  + (78  - 89)  * k);
    const g = Math.round(60  + (161 - 60)  * k);
    const b = Math.round(200 + (255 - 200) * k);
    return `rgb(${r},${g},${b})`;
  }
  const k = (t - 0.5) / 0.5;
  const r = Math.round(78  + (46  - 78)  * k);
  const g = Math.round(161 + (204 - 161) * k);
  const b = Math.round(255 + (113 - 255) * k);
  return `rgb(${r},${g},${b})`;
}

// Density fallback: when neither residual nor user score exists, fade
// pure-density buckets through a low-saturation blue so the heat is still
// visible (and obviously distinct from the deal gradient).
function densityToColor(t) {
  const k = Math.max(0, Math.min(1, t));
  const r = Math.round(120 + (78  - 120) * k);
  const g = Math.round(140 + (161 - 140) * k);
  const b = Math.round(190 + (255 - 190) * k);
  return `rgb(${r},${g},${b})`;
}

function residualLabel(r) {
  if (r == null || !isFinite(r)) return { text: NA, color: "var(--muted)" };
  const pct = (Math.exp(r) - 1) * 100;
  const sign = pct >= 0 ? "+" : "";
  return {
    text: `${sign}${pct.toFixed(0)}% vs model`,
    color: residualToColor(r),
  };
}

function verdictFor(p) {
  if (isUnusual(p)) return { tag: "Unusual price", color: "rgb(160,170,184)" };
  return verdictBucket(p._userScore, p.residual);
}

function verdictBucket(score, residual) {
  if (score != null && isFinite(score)) {
    if (score >= 0.75) return { tag: "Strong match", color: "rgb(46,204,113)" };
    if (score >= 0.6)  return { tag: "Good fit",     color: "rgb(120,200,140)" };
    if (score >= 0.45) return { tag: "Decent",       color: "rgb(200,200,140)" };
    if (score >= 0.3)  return { tag: "Stretch",      color: "rgb(231,140,60)" };
    return { tag: "Poor fit", color: "rgb(231,76,60)" };
  }
  if (residual == null || !isFinite(residual)) {
    return { tag: "No model fit", color: "rgb(125,136,150)" };
  }
  if (residual <= -0.3) return { tag: "Strong deal", color: "rgb(46,204,113)" };
  if (residual <= -0.1) return { tag: "Good price",  color: "rgb(120,200,140)" };
  if (residual <=  0.1) return { tag: "At market",   color: "rgb(200,200,140)" };
  if (residual <=  0.3) return { tag: "A bit pricey", color: "rgb(231,140,60)" };
  return { tag: "Overpriced", color: "rgb(231,76,60)" };
}

// ---------------------------------------------------------------------------
// Personalized scoring
// ---------------------------------------------------------------------------

function activeBudget(p, prefs) {
  if (!prefs) return null;
  return isRent(p) ? prefs.rentBudget : prefs.buyBudget;
}

function budgetKnownFor(p, prefs) {
  if (!prefs?.budgetKnown) return true; // legacy prefs: assume known
  return isRent(p) ? !!prefs.budgetKnown.rent : !!prefs.budgetKnown.buy;
}

function passesPrefsFilters(p, lat, lon, prefs) {
  if (!prefs) return true;
  const h = prefs.home;
  if (h.minBeds  != null && (p.bedrooms ?? Infinity)  < h.minBeds)  return false;
  if (h.minBaths != null && (p.bathrooms ?? Infinity) < h.minBaths) return false;
  if (h.minSqft  != null && (sqftOf(p) ?? Infinity)   < h.minSqft)  return false;
  if (h.minYearBuilt != null && (p.year_built_clean ?? Infinity) < h.minYearBuilt) return false;
  if (h.types?.length) {
    const ht = (p.home_type || "").toUpperCase();
    if (ht && !h.types.includes(ht)) return false;
  }
  if (prefs.transit.requireSubway && (p.nearest_subway_m ?? Infinity) > prefs.transit.walkToSubwayMaxMeters) {
    return false;
  }
  // Strict commute filter. We only enforce it when the user opted in,
  // because the routing data might still be loading on first paint; we'd
  // rather show extra listings than hide everything until the cache fills.
  const ctx = commuteContext(prefs);
  if (ctx && prefs.work?.strictCommute && Number.isFinite(prefs.work.maxCommuteMinutes)) {
    const minutes = commuteMinutesFor(lat, lon, ctx);
    if (minutes != null && isFinite(minutes) && minutes > prefs.work.maxCommuteMinutes) {
      return false;
    }
  }
  // Only apply price filters when the user explicitly set numbers for this side.
  const budget = activeBudget(p, prefs);
  if (budget && budgetKnownFor(p, prefs)) {
    const price = priceOf(p);
    if (budget.min != null && price != null && price < budget.min) return false;
    if (budget.max != null && price != null && price > budget.max) return false;
  }
  return true;
}

function commuteContext(prefs) {
  const work = prefs?.work;
  if (!work?.lat || !work?.lon) return null;
  const mode = work.commuteMode || "transit";
  const bucket = work.departureTimePolicy || "weekday_am_peak";
  return { work, mode, bucket };
}

function commuteMinutesFor(lat, lon, ctx) {
  if (!ctx || !window.HousingCommute) return null;
  const hit = window.HousingCommute.getMinutes([lat, lon], ctx.work, ctx.mode, ctx.bucket);
  return hit?.minutes ?? null;
}

function commuteCacheEntry(lat, lon, ctx) {
  if (!ctx || !window.HousingCommute) return null;
  return window.HousingCommute.getMinutes([lat, lon], ctx.work, ctx.mode, ctx.bucket);
}

function makeNormalizer(values) {
  const finite = values.filter(v => v != null && isFinite(v)).slice().sort((a, b) => a - b);
  if (finite.length < 4) {
    const lo = finite[0] ?? 0;
    const hi = finite[finite.length - 1] ?? 1;
    const span = hi - lo || 1;
    return (v) => (v == null || !isFinite(v) ? null : (v - lo) / span);
  }
  const lo = finite[Math.floor(finite.length * 0.05)];
  const hi = finite[Math.floor(finite.length * 0.95)];
  const span = hi - lo || 1;
  return (v) => {
    if (v == null || !isFinite(v)) return null;
    return Math.max(0, Math.min(1, (v - lo) / span));
  };
}

function neighborhoodFitFor(p, prefs, ntaMetrics) {
  if (!ntaMetrics || !p.nta_code) return null;
  const nta = ntaMetrics[p.nta_code];
  if (!nta) return null;
  const np = prefs.neighborhoodPrefs || {};
  // Each axis is [0, 1] in the metrics file; user prefs are 0..10. We center at
  // 5 = neutral. If the user is at the center on every axis the score is 0.5.
  const axes = [
    ["transitOriented",       nta.transit_access],
    ["preferMoreSpace",       nta.lot_space],
    ["preferHistoricFabric",  nta.historic_stock],
    ["preferUrbanEnergy",     nta.urban_intensity],
    ["schoolsMatter",         nta.school_tier],
  ];
  let sum = 0, wSum = 0;
  for (const [key, val] of axes) {
    if (val == null || !isFinite(val)) continue;
    const pref = np[key];
    if (pref == null) continue;
    // pref 0..10, centered at 5; -1 means "I want the opposite", +1 the same.
    const direction = (pref - 5) / 5;
    const weight = Math.abs(direction) || 0.01;
    const v = direction >= 0 ? val : 1 - val;
    sum += weight * v;
    wSum += weight;
  }
  return wSum > 0 ? sum / wSum : null;
}

function scoreFeatures(features, prefs, ntaMetrics) {
  if (!features.length) return;
  if (!prefs) {
    for (const f of features) f.properties._userScore = null;
    return;
  }
  const w = prefs.weights;
  const ctx = commuteContext(prefs);

  // Per-axis vectors. Use ``null`` for missing values so the normalizer skips
  // them; this prevents fields like price=0 from polluting the percentile bands.
  const priceVec = features.map(f => {
    const price = priceOf(f.properties);
    return price == null ? null : -price;
  });
  const subwayVec = features.map(f => {
    const m = f.properties.nearest_subway_m;
    return m == null || !isFinite(m) ? null : -m;
  });
  const yearVec = features.map(f => f.properties.year_built_clean ?? null);
  const sqftVec = features.map(f => sqftOf(f.properties));
  const residVec = features.map(f => {
    const r = f.properties.residual;
    return r == null || !isFinite(r) || isUnusual(f.properties) ? null : -r;
  });
  const commuteVec = ctx ? features.map(f => {
    const [lon, lat] = f.geometry.coordinates;
    const entry = commuteCacheEntry(lat, lon, ctx);
    const minutes = entry?.minutes;
    return Number.isFinite(minutes) ? -minutes : null;
  }) : null;

  const norm = {
    deal:    makeNormalizer(residVec),
    commute: commuteVec ? makeNormalizer(commuteVec) : null,
    transit: makeNormalizer(subwayVec),
    size:    makeNormalizer(sqftVec),
    newness: makeNormalizer(yearVec),
    price:   makeNormalizer(priceVec),
  };

  for (let i = 0; i < features.length; i++) {
    const f = features[i];
    const p = f.properties;
    const [lon, lat] = f.geometry.coordinates;
    const cached = ctx ? commuteCacheEntry(lat, lon, ctx) : null;
    const minutes = cached?.minutes ?? null;
    p._commuteMinutes = Number.isFinite(minutes) ? minutes : null;
    p._commuteApproximate = !!cached?.approximate;
    p._commuteMode = ctx?.mode || null;
    p._commuteDistanceM = Number.isFinite(cached?.distance_m) ? cached.distance_m : null;

    const price = priceOf(p);
    const sqft = sqftOf(p);
    const subway = (p.nearest_subway_m == null || !isFinite(p.nearest_subway_m)) ? null : p.nearest_subway_m;
    const year = p.year_built_clean ?? null;
    const resid = (p.residual == null || !isFinite(p.residual)) ? null : p.residual;

    const priceKnown = budgetKnownFor(p, prefs);
    const comp = {
      // An unusual price earns no "deal" credit; it is probably not a real sale.
      deal:         resid == null ? null : isUnusual(p) ? 0 : norm.deal(-resid),
      commute:      (!norm.commute || !Number.isFinite(minutes)) ? null : norm.commute(-minutes),
      transit:      subway == null ? null : norm.transit(-subway),
      size:         sqft == null ? null : norm.size(sqft),
      newness:      year == null ? null : norm.newness(year),
      // Drop the price dimension when the user has no budget yet so we don't
      // pretend everyone wants the cheapest unit available.
      price:        (price == null || !priceKnown) ? null : norm.price(-price),
      neighborhood: neighborhoodFitFor(p, prefs, ntaMetrics),
    };

    let sum = 0, wSum = 0;
    for (const k of Object.keys(comp)) {
      const v = comp[k];
      if (v == null || !isFinite(v)) continue;
      const wk = w[k];
      if (wk == null || wk === 0) continue;
      sum  += wk * v;
      wSum += wk;
    }
    p._userScore = wSum > 0 ? sum / wSum : null;
    p._scoreComponents = comp;
  }
}

// ---------------------------------------------------------------------------
// Map setup
// ---------------------------------------------------------------------------

function buildMap() {
  els.map = L.map("map", { preferCanvas: true }).setView(NYC_CENTER, DEFAULT_ZOOM);
  // OpenStreetMap's own tiles need no API key. They are light, so the
  // `basemap-dark` class tones them down to match the UI (see styles.css).
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    className: "basemap-dark",
    attribution:
      '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(els.map);

  // Dedicated panes so the heat draws above the basemap but below transit.
  els.map.createPane("heatPane");
  els.map.getPane("heatPane").style.zIndex = 410;
  els.map.createPane("transitPane");
  els.map.getPane("transitPane").style.zIndex = 430;

  els.cluster = L.markerClusterGroup({
    // Not chunked: a chunk that lands after zooming out to the heat view, when
    // the cluster layer is off the map, throws inside the plugin.
    chunkedLoading: false,
    showCoverageOnHover: false,
    spiderfyOnMaxZoom: true,
    maxClusterRadius: 60,
  });

  els.subwayLayer = L.layerGroup();
  els.entranceLayer = L.layerGroup();
  els.heatLayer = L.layerGroup();
  els.workLayer = L.layerGroup();
  els.selectedLayer = L.layerGroup().addTo(els.map);

  const onView = debounced(updateMapLayer, 120);
  els.map.on("zoomend moveend", onView);
}

async function loadJSON(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`Failed to load ${path}: ${r.status}`);
  return await r.json();
}

// ---------------------------------------------------------------------------
// Filter / sort / render
// ---------------------------------------------------------------------------

function populateFilterOptions() {
  const boroSet = new Set();
  const ntaMap = new Map();
  const classSet = new Set();
  for (const f of state.features) {
    const p = f.properties;
    if (p.borough_code) boroSet.add(p.borough_code);
    if (p.nta_code && p.nta_name) ntaMap.set(p.nta_code, p.nta_name);
    const cat = p.building_class_category || p.home_type;
    if (cat) classSet.add(String(cat).trim());
  }

  const boros = [...boroSet].sort();
  els.filterBorough.innerHTML = "";
  for (const b of boros) {
    const opt = document.createElement("option");
    opt.value = b;
    opt.textContent = BOROUGH_NAMES[b] || b;
    els.filterBorough.appendChild(opt);
  }

  const ntas = [...ntaMap.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  els.filterNta.innerHTML = '<option value="">All neighborhoods</option>';
  for (const [code, name] of ntas) {
    const opt = document.createElement("option");
    opt.value = code;
    opt.textContent = name;
    els.filterNta.appendChild(opt);
  }

  const cats = [...classSet].sort();
  els.filterClass.innerHTML = '<option value="">All</option>';
  for (const c of cats) {
    const opt = document.createElement("option");
    opt.value = c;
    opt.textContent = buildingType({ home_type: c });
    els.filterClass.appendChild(opt);
  }
}

function readFiltersFromDom() {
  state.filters.boroughs = new Set(
    [...els.filterBorough.selectedOptions].map(o => o.value)
  );
  state.filters.nta = els.filterNta.value;
  state.filters.classCategory = els.filterClass.value;
  state.filters.priceMin = numOrNull(els.priceMin.value);
  state.filters.priceMax = numOrNull(els.priceMax.value);
  state.filters.residMin = numOrNull(els.residMin.value);
  state.filters.residMax = numOrNull(els.residMax.value);
  state.filters.yearBuiltMin = numOrNull(els.yearBuiltMin.value);
  state.sortBy = els.sortBy.value;
  state.filters.recordTypes = new Set(
    RECORD_TYPES.filter(t => document.getElementById(`rt-${t}`)?.checked),
  );
}

function applyFilters() {
  const f = state.filters;
  const prefs = state.prefs?.completed ? state.prefs : null;
  const out = [];
  for (const feat of state.features) {
    const p = feat.properties;
    const [lon, lat] = feat.geometry.coordinates;
    const price = priceOf(p);

    if (!f.recordTypes.has(p.record_type)) continue;
    if (f.boroughs.size && !f.boroughs.has(p.borough_code)) continue;
    if (f.classCategory) {
      const cat = (p.building_class_category || p.home_type || "").toString().trim();
      if (cat !== f.classCategory) continue;
    }
    if (f.priceMin != null && (price ?? -Infinity) < f.priceMin) continue;
    if (f.priceMax != null && (price ?? Infinity) > f.priceMax) continue;
    if (f.residMin != null && (p.residual ?? -Infinity) < f.residMin) continue;
    if (f.residMax != null && (p.residual ?? Infinity) > f.residMax) continue;
    if (f.yearBuiltMin != null && (p.year_built_clean ?? -Infinity) < f.yearBuiltMin) continue;
    if (!passesPrefsFilters(p, lat, lon, prefs)) continue;

    out.push(feat);
  }
  // Score before narrowing to one neighborhood, so a home's fit does not change
  // just because you zoomed in, and the Neighborhoods tab can rank all of them.
  scoreFeatures(out, prefs, state.ntaMetrics);
  state.ntaPool = out;
  state.filtered = f.nta ? out.filter(x => x.properties.nta_code === f.nta) : out.slice();
  state.filtered.sort(sortComparator(state.sortBy));
}

function sortComparator(key) {
  const num = (v) => (v == null || !isFinite(v) ? Infinity : v);
  const negNum = (v) => (v == null || !isFinite(v) ? -Infinity : v);
  switch (key) {
    case "user_score_desc":
      return (a, b) => negNum(b.properties._userScore) - negNum(a.properties._userScore);
    // Unusual prices sort last: they are not real deals or real overpayments.
    case "residual_asc":  return (a, b) => isUnusual(a.properties) - isUnusual(b.properties)
      || num(a.properties.residual) - num(b.properties.residual);
    case "residual_desc": return (a, b) => isUnusual(a.properties) - isUnusual(b.properties)
      || negNum(b.properties.residual) - negNum(a.properties.residual);
    case "event_date_desc":
      return (a, b) =>
        (b.properties.event_date || "").localeCompare(a.properties.event_date || "");
    case "sale_price_asc":  return (a, b) => num(priceOf(a.properties)) - num(priceOf(b.properties));
    case "sale_price_desc": return (a, b) => num(priceOf(b.properties)) - num(priceOf(a.properties));
    case "nearest_subway_m":
      return (a, b) => num(a.properties.nearest_subway_m) - num(b.properties.nearest_subway_m);
    case "commute_asc":
      return (a, b) => num(a.properties._commuteMinutes) - num(b.properties._commuteMinutes);
    default: return () => 0;
  }
}

function markerColor(p) {
  if (isUnusual(p)) return "#7d8896";
  if (p._userScore != null) return userScoreToColor(p._userScore);
  return residualToColor(p.residual);
}

function renderMarkers() {
  els.cluster.clearLayers();

  const markers = [];
  for (const feat of state.filtered) {
    const [lon, lat] = feat.geometry.coordinates;
    const p = feat.properties;
    const m = L.circleMarker([lat, lon], {
      radius: 6,
      fillColor: markerColor(p),
      fillOpacity: 0.85,
      color: RECORD_TYPE_STROKES[p.record_type] || "#0f1419",
      weight: 1.2,
    });
    m.on("click", () => openDetail(feat));
    markers.push(m);
  }
  els.cluster.addLayers(markers);
}

function renderList() {
  const total = state.filtered.length;
  els.emptyState.hidden = total > 0;
  const resultsTitle = document.getElementById("results-title");
  if (total === 0) {
    els.list.replaceChildren();
    els.listCount.textContent = "0 results";
    if (resultsTitle) resultsTitle.textContent = "0 results";
    refreshEmptyCopy();
    return;
  }
  const limit = Math.min(total, MAX_LIST_ROWS);
  const countText = total.toLocaleString() +
    (total > limit ? ` (top ${limit})` : "");
  els.listCount.textContent = countText + " results";
  if (resultsTitle) resultsTitle.textContent = countText + " properties";

  const frag = document.createDocumentFragment();
  for (let i = 0; i < limit; i++) {
    const feat = state.filtered[i];
    const p = feat.properties;
    const li = document.createElement("li");
    const id = idOf(p);
    li.dataset.id = id;
    if (id === state.activeId) li.classList.add("active");
    const verdict = verdictFor(p);
    const sqft = sqftOf(p);
    const bedsTag = (p.bedrooms != null || p.bathrooms != null)
      ? `<span class="tag">${p.bedrooms ?? "?"}bd · ${p.bathrooms ?? "?"}ba</span>` : "";
    const sqftTag = sqft ? `<span class="tag">${Math.round(sqft).toLocaleString()} sqft</span>` : "";
    const subwayTag = (p.nearest_subway_m != null && isFinite(p.nearest_subway_m))
      ? `<span class="tag">${fmtMeters(p.nearest_subway_m)} subway</span>` : "";
    const commuteTag = p._commuteMinutes != null
      ? `<span class="tag">${fmtMinutes(p._commuteMinutes, { approximate: p._commuteApproximate })} commute</span>`
      : "";
    const buildingTag = buildingType(p) ? `<span class="tag">${buildingType(p)}</span>` : "";
    const typeTag = `<span class="tag ${p.record_type}">${RECORD_TYPE_LABELS[p.record_type] || p.record_type}</span>`;

    li.innerHTML = `
      <div class="card-top">
        <span class="card-price">${fmtCurrency(priceOf(p), { perMonth: isRent(p) })}</span>
        <span class="card-verdict" style="background:${verdict.color}">${verdict.tag}</span>
      </div>
      <div class="card-address">${titleCase(p.address) || p.nta_name || p.neighborhood || NA}</div>
      <div class="card-tags">
        ${typeTag}${buildingTag}${bedsTag}${sqftTag}${subwayTag}${commuteTag}
      </div>
    `;
    li.addEventListener("click", () => openDetail(feat));
    frag.appendChild(li);
  }
  els.list.replaceChildren(frag);
}

function refreshEmptyCopy() {
  const anyTypeOn = state.filters.recordTypes.size > 0;
  if (!anyTypeOn) {
    els.emptyTitle.textContent = "No record types selected";
    els.emptyBody.textContent = "Turn on at least one of Recent sales, For sale, or For rent.";
    return;
  }
  els.emptyTitle.textContent = "No properties match these filters";
  els.emptyBody.textContent =
    "Widen the price/deal ranges, clear the borough/neighborhood selection, or enable more record types.";
}

function highlightActiveRow() {
  for (const li of els.list.querySelectorAll("li")) {
    li.classList.toggle("active", li.dataset.id === state.activeId);
  }
}

function updateRecordTypeCounts() {
  const counts = { dof_sale: 0, listing_sale: 0, listing_rent: 0 };
  for (const f of state.features) {
    const rt = f.properties.record_type;
    if (counts[rt] != null) counts[rt] += 1;
  }
  for (const rt of RECORD_TYPES) {
    const el = document.getElementById(`rt-count-${rt}`);
    if (el) el.textContent = counts[rt].toLocaleString() + " on map";
  }
}

// ---------------------------------------------------------------------------
// Map mode: overview heat <-> explore pins (with auto-by-zoom default)
// ---------------------------------------------------------------------------

function effectiveMode() {
  if (state.mapMode === "overview") return "overview";
  if (state.mapMode === "explore") return "explore";
  return els.map.getZoom() < HEAT_ZOOM_BREAK ? "overview" : "explore";
}

function updateLegend(mode) {
  els.mapLegend.hidden = false;
  const usingScore = state.prefs?.completed && state.filtered.some(f => f.properties._userScore != null);
  els.mapLegend.classList.toggle("user", !!usingScore);
  els.legendLabel.textContent = usingScore ? "Fit for you" : "Price vs model";
  const ends = usingScore ? ["Weaker", "", "Stronger"] : ["Below", "Expected", "Above"];
  [...document.getElementById("legend-ends").children].forEach((s, i) => { s.textContent = ends[i]; });
}

function updateMapLayer() {
  if (!els.map) return;
  const mode = effectiveMode();

  if (mode === "overview") {
    if (els.map.hasLayer(els.cluster)) els.map.removeLayer(els.cluster);
    if (!els.map.hasLayer(els.heatLayer)) els.heatLayer.addTo(els.map);
    renderHeatGrid();
  } else {
    if (els.map.hasLayer(els.heatLayer)) els.map.removeLayer(els.heatLayer);
    if (!els.map.hasLayer(els.cluster)) els.cluster.addTo(els.map);
  }
  updateLegend(mode);
}

function renderHeatGrid() {
  els.heatLayer.clearLayers();
  const bounds = els.map.getBounds();
  const filtered = state.filtered.filter(f => bounds.contains(f.geometry.coordinates.slice().reverse()));
  if (!filtered.length) return;

  const rings = state.nycLandRings;

  // Finer grid so cells track neighborhoods, not whole boroughs. Cols/rows
  // grow with zoom up to a cap so we never explode the layer count.
  const z = els.map.getZoom();
  const cols = Math.min(56, Math.max(18, Math.round((z - 7) * 5 + 18)));
  const rows = Math.min(40, Math.max(14, Math.round((z - 7) * 3.5 + 14)));
  const w = bounds.getEast()  - bounds.getWest();
  const h = bounds.getNorth() - bounds.getSouth();
  const dx = w / cols;
  const dy = h / rows;
  const west = bounds.getWest();
  const south = bounds.getSouth();

  const cells = new Map();
  for (const feat of filtered) {
    const [lon, lat] = feat.geometry.coordinates;
    const ci = Math.min(cols - 1, Math.floor((lon - west) / dx));
    const ri = Math.min(rows - 1, Math.floor((lat - south) / dy));
    const key = ri + ":" + ci;
    const bucket = cells.get(key) || {
      count: 0, sumLat: 0, sumLon: 0,
      sumScore: 0, sumResid: 0, nScore: 0, nResid: 0,
    };
    bucket.count += 1;
    bucket.sumLat += lat;
    bucket.sumLon += lon;
    const sc = feat.properties._userScore;
    if (sc != null && isFinite(sc)) { bucket.sumScore += sc; bucket.nScore += 1; }
    const r = feat.properties.residual;
    if (r != null && isFinite(r) && !isUnusual(feat.properties)) { bucket.sumResid += r; bucket.nResid += 1; }
    cells.set(key, bucket);
  }

  const useUserScore = state.prefs?.completed && state.filtered.some(f => f.properties._userScore != null);

  // Used by the count-only fallback so denser clusters render warmer.
  let maxCount = 1;
  for (const cell of cells.values()) if (cell.count > maxCount) maxCount = cell.count;

  for (const cell of cells.values()) {
    if (cell.count < 1) continue;
    const cLat = cell.sumLat / cell.count;
    const cLon = cell.sumLon / cell.count;
    if (!pointInNycLand(cLon, cLat, rings)) continue;

    let fill;
    let opacity = 0.55;
    if (useUserScore && cell.nScore) {
      fill = userScoreToColor(cell.sumScore / cell.nScore);
    } else if (cell.nResid) {
      fill = residualToColor(cell.sumResid / cell.nResid);
    } else {
      // No residual and no user score: still draw a neutral density swatch so
      // the overview isn't silently empty for rent-only views without a model.
      fill = densityToColor(cell.count / maxCount);
      opacity = 0.4 + 0.3 * (cell.count / maxCount);
    }

    const m = metersPerDegree(cLat);
    const cellMinM = Math.min(dx * m.lon, dy * m.lat);
    // Smaller, sharper blob: ~0.42 of the cell short side, hard-capped so the
    // overview never paints kilometers-wide disks at city zoom. Tighten the
    // cap further at low zooms so neighborhoods are still distinguishable.
    const zoomCap = z < 11 ? 140 : z < 13 ? 200 : 260;
    const radiusM = Math.max(30, Math.min(zoomCap, 0.42 * cellMinM));

    L.circle([cLat, cLon], {
      radius: radiusM,
      stroke: false,
      fill: true,
      fillColor: fill,
      fillOpacity: opacity,
      interactive: false,
      pane: "heatPane",
    }).addTo(els.heatLayer);
  }
}

// ---------------------------------------------------------------------------
// Detail panel
// ---------------------------------------------------------------------------

function buildRationale(p) {
  const bits = [];
  const verdict = verdictFor(p);
  if (p.residual != null && isFinite(p.residual)) {
    const pct = (Math.exp(p.residual) - 1) * 100;
    const sign = pct >= 0 ? "above" : "below";
    bits.push(`Priced about ${Math.abs(pct).toFixed(0)}% ${sign} our model's expectation.`);
    if (isUnusual(p)) {
      bits.push("A gap this big often means a family transfer, a partial sale or a record error, so don't read it as a normal price.");
    }
  }
  if (p._commuteMinutes != null) {
    const mins = p._commuteMinutes;
    const label = fmtMinutes(mins, { approximate: p._commuteApproximate });
    const modeLabel = p._commuteMode === "driving" ? "drive" : "transit";
    if (mins <= 20) bits.push(`A short ${modeLabel} from your work (${label}).`);
    else if (mins <= 45) bits.push(`A reasonable ${modeLabel} from your work (${label}).`);
    else if (mins <= 75) bits.push(`A long ${modeLabel} from your work (${label}).`);
    else bits.push(`A very long ${modeLabel} from your work (${label}).`);
  }
  if (p.nearest_subway_m != null) {
    if (p.nearest_subway_m <= 400) bits.push("Within a 5-minute walk of a subway entrance.");
    else if (p.nearest_subway_m <= 800) bits.push("Within a 10-minute walk of a subway.");
    else bits.push(`Subway is ${fmtMeters(p.nearest_subway_m)} away.`);
  }
  const sqft = sqftOf(p);
  if (sqft) bits.push(`About ${Math.round(sqft).toLocaleString()} sqft.`);

  return `<strong>${verdict.tag}.</strong> ${bits.join(" ")}`;
}

function openDetail(feat) {
  const p = feat.properties;
  const id = idOf(p);
  state.activeId = id;
  highlightActiveRow();
  if (isPhone()) setView("map"); // the detail sheet sits over the map

  const [lon, lat] = feat.geometry.coordinates;
  if (effectiveMode() === "overview") {
    els.map.flyTo([lat, lon], 15, { duration: 0.6 });
  } else {
    els.map.flyTo([lat, lon], Math.max(els.map.getZoom(), 16), { duration: 0.6 });
  }

  // Ring the open home: its own pin may be folded into a cluster.
  els.selectedLayer.clearLayers();
  L.circleMarker([lat, lon], {
    radius: 13, color: "#ffffff", weight: 2.5, fill: false, interactive: false, pane: "transitPane",
  }).addTo(els.selectedLayer);

  const perMonth = isRent(p);
  const verdict = verdictFor(p);
  const heroStyle = p.img_url
    ? `style="background-image: url('${String(p.img_url).replace(/'/g, "%27")}')"`
    : "";
  const placeholderText = "No photo available";
  const heroPlaceholder = p.img_url
    ? "" : `<div class="detail-image-placeholder">${placeholderText}</div>`;
  const sqft = sqftOf(p);
  const cta = p.detail_url
    ? `<a class="detail-cta" href="${p.detail_url}" target="_blank" rel="noopener noreferrer">View on Zillow ↗</a>`
    : "";
  const dateLabel = p.record_type === "dof_sale" ? "Sold" : "Listed / fetched";
  const yearBuilt = p.year_built_clean ?? p.year_built ?? null;
  const facts = [
    ["Expected (model)", fmtCurrency(p.expected_price, { perMonth })],
    ["Price per sqft", pricePerSqft(p) ? fmtCurrency(Math.round(pricePerSqft(p)), { perMonth }) : NA],
    ["Beds / baths", (p.bedrooms != null || p.bathrooms != null) ? `${p.bedrooms ?? NA} bd · ${p.bathrooms ?? NA} ba` : NA],
    ["Building", buildingType(p) || NA],
    ["Sqft", sqft ? Math.round(sqft).toLocaleString() : NA],
    ["Year built", yearBuilt ?? NA],
    ["Nearest subway", fmtMeters(p.nearest_subway_m)],
    ["Subways < 800 m", p.subway_count_800m ?? NA],
    [
      p._commuteMode === "driving" ? "Drive to work" : "Transit to work",
      p._commuteMinutes != null
        ? fmtMinutes(p._commuteMinutes, { approximate: p._commuteApproximate })
        : NA,
    ],
    [dateLabel, fmtDate(p.event_date) || NA],
  ].filter(([, v]) => v !== NA); // city sales have no bed/bath counts
  if (p.zestimate != null)            facts.push(["Zestimate", fmtCurrency(p.zestimate)]);
  if (p.rent_zestimate != null)       facts.push(["Rent Zestimate", fmtCurrency(p.rent_zestimate, { perMonth: true })]);
  if (p.hoa_fee_monthly != null)      facts.push(["HOA / month", fmtCurrency(p.hoa_fee_monthly)]);
  if (p.property_tax_annual != null)  facts.push(["Property tax / yr", fmtCurrency(p.property_tax_annual)]);
  if (p.parking)                      facts.push(["Parking", p.parking]);
  if (p.lot_size != null)             facts.push(["Lot size", Math.round(p.lot_size).toLocaleString() + " sqft"]);
  if (p.days_on_zillow != null)       facts.push(["Days on Zillow", p.days_on_zillow]);
  if (p.price_change != null && p.price_change !== 0) {
    const sign = p.price_change < 0 ? "Reduced" : "Increased";
    facts.push([`Price ${sign.toLowerCase()}`, fmtCurrency(Math.abs(p.price_change))]);
  }
  if (p.mls_id)                       facts.push(["MLS", p.mls_id]);
  if (p.broker_name)                  facts.push(["Listing by", p.broker_name]);
  const descBlock = p.description
    ? `<p class="detail-description">${p.description}</p>`
    : "";

  const sourceLabel = p.source_label || p.source || NA;
  const typeText = RECORD_TYPE_LABELS[p.record_type] || p.record_type || "";

  els.detailPanel.innerHTML = `
    <div class="detail-image ${p.record_type === "dof_sale" ? "none" : ""}" ${heroStyle}>
      ${p.record_type === "dof_sale" ? "" : heroPlaceholder}
      <button class="detail-close" type="button" aria-label="Close">×</button>
    </div>
    <div class="detail-body">
      <div class="detail-verdict">
        <span class="detail-verdict-pill" style="background:${verdict.color}">${verdict.tag}</span>
        <span class="hint">${residualLabel(p.residual).text}</span>
      </div>
      <p class="detail-price">${fmtCurrency(priceOf(p), { perMonth })} <span class="record-pill ${p.record_type}">${typeText}</span></p>
      <p class="detail-address">${titleCase(p.address) || "Address unavailable"}</p>
      <p class="detail-neighborhood">${p.nta_name || p.neighborhood || ""}${p.borough_code ? " · " + (BOROUGH_NAMES[p.borough_code] || p.borough_code) : ""}</p>
      <p class="detail-rationale">${buildRationale(p)}</p>
      ${descBlock}
      <div class="detail-facts">
        ${facts.map(([k, v]) => `
          <div>
            <div class="fact-label">${k}</div>
            <div class="fact-value">${v}</div>
          </div>
        `).join("")}
      </div>
      ${cta}
      <button class="btn-compare" id="detail-compare" type="button"></button>
      <p class="detail-source">Source: ${sourceLabel}.</p>
    </div>
  `;
  els.detailPanel.hidden = false;
  els.listPanel.style.visibility = "hidden";
  els.detailPanel.querySelector(".detail-close").addEventListener("click", closeDetail);
  document.getElementById("detail-compare").addEventListener("click", () => toggleCompare(feat));
  updateCompareButton(feat);
}

function closeDetail() {
  els.detailPanel.hidden = true;
  els.detailPanel.innerHTML = "";
  els.listPanel.style.visibility = "visible";
  state.activeId = null;
  els.selectedLayer.clearLayers();
  highlightActiveRow();
}

// ---------------------------------------------------------------------------
// Views, neighborhoods and compare
// ---------------------------------------------------------------------------

const panelHelpers = {
  priceOf, sqftOf, isRent, pricePerSqft, fmtCurrency, fmtMeters, fmtMinutes, fmtDate, titleCase, buildingType,
  fmtResidual: r => residualLabel(r).text.replace(" vs model", ""),
  boroughName: code => BOROUGH_NAMES[code] || code || "",
};

function isPhone() { return window.matchMedia("(max-width: 768px)").matches; }

function currentTab() {
  return document.querySelector(".nav-tab.active")?.dataset.tab || "search";
}

function showTab(target) {
  for (const t of document.querySelectorAll(".nav-tab")) {
    t.classList.toggle("active", t.dataset.tab === target);
  }
  for (const panel of document.querySelectorAll(".sidebar-inner")) {
    panel.classList.toggle("hidden", panel.id !== `tab-${target}`);
  }
  document.getElementById("sidebar").classList.toggle("wide", target === "compare" && state.compare.length > 1);
  syncMobileNav();
  if (target === "areas") renderAreas();
  els.map.invalidateSize();
}

function setView(view) {
  document.body.dataset.view = view;
  syncMobileNav();
  if (view === "map") els.map.invalidateSize();
}

function syncMobileNav() {
  const view = document.body.dataset.view;
  for (const b of document.querySelectorAll(".mobile-nav button")) {
    b.classList.toggle("active", b.dataset.view === view && (view !== "side" || b.dataset.tab === currentTab()));
  }
}

function renderAreas() {
  const usingScore = state.ntaPool.some(f => f.properties._userScore != null);
  const sel = document.getElementById("nta-sort");
  sel.querySelector('[value="fit"]').hidden = !usingScore;
  if (!usingScore && sel.value === "fit") sel.value = "price";
  window.HousingPanels.renderNeighborhoods(
    window.HousingPanels.summarizeNeighborhoods(state.ntaPool, panelHelpers),
    sel.value, state.filters.nta, panelHelpers,
    (code) => {
      els.filterNta.value = state.filters.nta === code ? "" : code; // tap again to clear
      closeDetail();
      refresh();
      fitToFiltered();
      if (isPhone()) setView("map");
    },
  );
}

// Move the map to whatever the borough / neighborhood filters leave.
function fitToFiltered() {
  const f = state.filters;
  if (!f.nta && !f.boroughs.size) {
    els.map.setView(NYC_CENTER, DEFAULT_ZOOM);
    return;
  }
  if (!state.filtered.length) return;
  els.map.fitBounds(
    L.latLngBounds(state.filtered.map(x => x.geometry.coordinates.slice().reverse())),
    { padding: [30, 30], maxZoom: 16 },
  );
}

function renderComparePanel() {
  window.HousingPanels.renderCompare(state.compare, panelHelpers, { onOpen: openDetail, onRemove: toggleCompare });
  if (currentTab() === "compare") showTab("compare");
}

function toggleCompare(feat) {
  const at = state.compare.indexOf(feat);
  if (at >= 0) state.compare.splice(at, 1);
  else if (state.compare.length < window.HousingPanels.MAX_COMPARE) state.compare.push(feat);
  renderComparePanel();
  updateCompareButton(feat);
}

function updateCompareButton(feat) {
  const btn = document.getElementById("detail-compare");
  if (!btn || idOf(feat.properties) !== state.activeId) return;
  const added = state.compare.includes(feat);
  const full = !added && state.compare.length >= window.HousingPanels.MAX_COMPARE;
  btn.textContent = added ? "Remove from compare" : full ? "Compare is full (3 homes)" : "Add to compare";
  btn.disabled = full;
}

// ---------------------------------------------------------------------------
// Subway / work layers
// ---------------------------------------------------------------------------

async function loadSubway() {
  try {
    const fc = await loadJSON("subway_lines.geojson");
    L.geoJSON(fc, {
      pane: "transitPane",
      style: (f) => ({
        color: f.properties.route_color ? "#" + f.properties.route_color : "#888",
        weight: 2,
        opacity: 0.8,
      }),
    }).addTo(els.subwayLayer);
  } catch (e) { console.warn("subway lines not available", e); }

  try {
    const fc = await loadJSON("subway_entrances.geojson");
    L.geoJSON(fc, {
      pane: "transitPane",
      pointToLayer: (f, latlng) =>
        L.circleMarker(latlng, {
          pane: "transitPane",
          radius: 3, fillColor: "#f5a623", color: "#3a2a00",
          weight: 1, fillOpacity: 0.9,
        }).bindTooltip(f.properties.station || "", { direction: "top" }),
    }).addTo(els.entranceLayer);
  } catch (e) { console.warn("entrances not available", e); }
}

function renderWorkLayer() {
  els.workLayer.clearLayers();
  const work = state.prefs?.work;
  if (!work?.lat || !work?.lon) return;
  if (!els.layerWork.checked) return;
  const m = L.circleMarker([work.lat, work.lon], {
    radius: 9,
    fillColor: "#4ea1ff",
    fillOpacity: 1,
    color: "#0b1014",
    weight: 2,
  });
  m.bindTooltip(`Your work · ${work.display || work.address || ""}`, { direction: "top" });
  m.addTo(els.workLayer);
  if (!els.map.hasLayer(els.workLayer)) els.workLayer.addTo(els.map);
}

// ---------------------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------------------

function setMode(mode) {
  state.mapMode = mode;
  for (const btn of document.querySelectorAll(".mode-chip")) {
    btn.classList.toggle("active", btn.dataset.mode === mode);
  }
  if (mode === "auto") {
    els.modeHint.textContent = "Switches to pins as you zoom in.";
  } else if (mode === "overview") {
    els.modeHint.textContent = "Always show the area heat.";
  } else {
    els.modeHint.textContent = "Always show individual pins, clustered when dense.";
  }
  updateMapLayer();
}

function setRecordTypeCheckboxes(types) {
  const want = new Set(types);
  for (const rt of RECORD_TYPES) {
    const el = document.getElementById(`rt-${rt}`);
    if (el) el.checked = want.has(rt);
  }
}

function highlightActivePreset(preset) {
  state._activePreset = preset;
  for (const btn of document.querySelectorAll(".preset-chip")) {
    btn.classList.toggle("active", btn.dataset.preset === preset);
  }
}

function applyPreset(preset) {
  // Without rental listings "Renting" would be an empty map, so show everything.
  if (preset === "rent" && document.body.classList.contains("no-rentals")) preset = "all";
  if (preset === "buy") {
    setRecordTypeCheckboxes(["dof_sale", "listing_sale"]);
  } else if (preset === "rent") {
    setRecordTypeCheckboxes(["listing_rent"]);
  } else {
    setRecordTypeCheckboxes(RECORD_TYPES);
  }
  highlightActivePreset(preset);
  refresh();
}

// Sync sidebar record-type checkboxes to the user's stated goal, but only
// when the user actually completed the wizard and we have not already synced
// for this prefs save (so manual checkbox toggles aren't clobbered).
function applyGoalToRecordFilters(prefs) {
  if (!prefs?.completed) return;
  if (state._goalSyncedFor === prefs.goal) return;
  state._goalSyncedFor = prefs.goal;
  if (prefs.goal === "buy")        applyPreset("buy");
  else if (prefs.goal === "rent")  applyPreset("rent");
  else                              applyPreset("all"); // both | exploring
}

function bindFilters() {
  const inputs = [
    els.filterBorough, els.filterNta, els.filterClass,
    els.priceMin, els.priceMax, els.residMin, els.residMax,
    els.yearBuiltMin, els.sortBy,
  ];
  for (const el of inputs) {
    // One event each. A text field also fires "change" on blur, which would
    // redraw the list under the pointer and swallow the click that caused it.
    if (el.tagName === "SELECT") el.addEventListener("change", refresh);
    else el.addEventListener("input", debounced(refresh, 200));
  }
  for (const rt of RECORD_TYPES) {
    const el = document.getElementById(`rt-${rt}`);
    if (el) el.addEventListener("change", refresh);
  }
  els.layerSubway.addEventListener("change", () => {
    if (els.layerSubway.checked) els.subwayLayer.addTo(els.map);
    else els.map.removeLayer(els.subwayLayer);
  });
  els.layerEntrances.addEventListener("change", () => {
    if (els.layerEntrances.checked) els.entranceLayer.addTo(els.map);
    else els.map.removeLayer(els.entranceLayer);
  });
  els.layerWork.addEventListener("change", () => {
    if (els.layerWork.checked) {
      els.workLayer.addTo(els.map);
      renderWorkLayer();
    } else {
      els.map.removeLayer(els.workLayer);
    }
  });
  els.resetBtn.addEventListener("click", () => {
    [els.priceMin, els.priceMax, els.residMin, els.residMax, els.yearBuiltMin]
      .forEach(i => i.value = "");
    [...els.filterBorough.options].forEach(o => o.selected = false);
    els.filterNta.value = "";
    els.filterClass.value = "";
    els.sortBy.value = "user_score_desc";
    els.map.setView(NYC_CENTER, DEFAULT_ZOOM);
    for (const rt of RECORD_TYPES) {
      const el = document.getElementById(`rt-${rt}`);
      if (el) el.checked = true;
    }
    highlightActivePreset("all");
    refresh();
  });
  for (const el of [els.filterBorough, els.filterNta]) {
    el.addEventListener("change", fitToFiltered);
  }
  document.getElementById("nta-sort").addEventListener("change", renderAreas);
  document.getElementById("compare-clear").addEventListener("click", () => {
    const active = state.compare.find(f => idOf(f.properties) === state.activeId);
    state.compare = [];
    renderComparePanel();
    if (active) updateCompareButton(active);
  });
  for (const b of document.querySelectorAll(".mobile-nav button")) {
    b.addEventListener("click", () => {
      if (b.dataset.view !== "map") closeDetail();
      setView(b.dataset.view);
      if (b.dataset.tab) showTab(b.dataset.tab);
    });
  }
  for (const btn of document.querySelectorAll(".mode-chip")) {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  }
  for (const btn of document.querySelectorAll(".preset-chip")) {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
  }

  // Tab navigation
  for (const tab of document.querySelectorAll(".nav-tab")) {
    tab.addEventListener("click", () => showTab(tab.dataset.tab));
  }

  // Extra prefs open buttons
  const openPrefs2 = document.getElementById("open-prefs-2");
  if (openPrefs2) openPrefs2.addEventListener("click", () => window.HousingPrefs?.open());

  els.map.on("click", (e) => {
    if (!els.detailPanel.hidden && !e.originalEvent.target.closest(".detail-panel")) {
      closeDetail();
    }
  });
  window.addEventListener("prefs:changed", (e) => {
    state.prefs = e.detail;
    state._goalSyncedFor = null;
    state._commuteSig = null; // force a re-prefetch under the new work/mode
    applyGoalToRecordFilters(state.prefs);
    updatePrefsSummary();
    renderWorkLayer();
    refresh();
  });
}

function refresh() {
  readFiltersFromDom();
  applyFilters();
  renderMarkers();
  renderList();
  updateMapLayer();
  renderWorkLayer();
  if (currentTab() === "areas") renderAreas();
  scheduleCommutePrefetch();
}

// Kick off real-router commute lookups for the currently filtered features.
// This is fire-and-forget: the first paint uses the synchronous straight-line
// approximation, and when the proxy returns we re-score and re-render.
function commuteSignature(prefs) {
  const ctx = commuteContext(prefs);
  if (!ctx) return null;
  return [ctx.work.lat.toFixed(4), ctx.work.lon.toFixed(4), ctx.mode, ctx.bucket].join("|");
}

function scheduleCommutePrefetch() {
  if (!window.HousingCommute) return;
  const prefs = state.prefs?.completed ? state.prefs : null;
  const ctx = commuteContext(prefs);
  if (!ctx) return;
  if (state._commutePrefetching) return;
  const sig = commuteSignature(prefs);
  // We re-prefetch whenever the filtered set changes too, because new
  // listings may live in cells we haven't priced yet. The cache keeps that
  // cheap.
  const features = state.filtered.length ? state.filtered : state.features;
  if (!features.length) return;
  state._commutePrefetching = true;
  const policy = ctx.work.departureTimePolicy || "weekday_am_peak";
  const departure = window.HousingCommute.defaultDepartureIso(policy);
  window.HousingCommute.prefetchMissing(features, ctx.work, ctx.mode, ctx.bucket, departure)
    .then((result) => {
      state._commutePrefetching = false;
      state._commuteSig = sig;
      if (result?.added > 0) {
        // We have new minutes to fold in. Re-score in place and repaint
        // without going through readFiltersFromDom() again.
        applyFilters();
        renderMarkers();
        renderList();
        updateMapLayer();
        if (currentTab() === "areas") renderAreas();
        renderComparePanel();
      }
    })
    .catch((e) => {
      state._commutePrefetching = false;
      console.warn("commute prefetch failed", e);
    });
}

function updatePrefsSummary() {
  if (!els.prefsSummary) return;
  const p = state.prefs;
  if (!p?.completed) {
    els.prefsSummary.textContent = "No preferences yet. Using neutral defaults.";
    return;
  }
  const goalLabel = ({
    buy: "Buying",
    rent: "Renting",
    both: "Buy + rent",
    exploring: "Exploring",
  })[p.goal] || p.goal;

  const parts = [goalLabel];
  if (p.work?.lat) parts.push(`anchored at ${p.work.display ? p.work.display.split(",")[0] : p.work.address}`);

  const noBudget = (p.goal === "buy"  && p.budgetKnown && !p.budgetKnown.buy)
                || (p.goal === "rent" && p.budgetKnown && !p.budgetKnown.rent)
                || (p.goal === "exploring" && p.budgetKnown && !p.budgetKnown.buy && !p.budgetKnown.rent);
  if (noBudget) parts.push("budget not set");

  const top = Object.entries(p.weights).sort((a, b) => b[1] - a[1])[0];
  if (top) parts.push(`top priority: ${top[0]}`);
  els.prefsSummary.textContent = parts.join(" · ");
}

function showStatsAndFreshness() {
  const m = state.manifest || {};
  const by = m.by_record_type || {};
  const sales = (by.dof_sale?.count || 0);
  const liveSale = (by.listing_sale?.count || 0);
  const liveRent = (by.listing_rent?.count || 0);
  const total = (m.total_features || (sales + liveSale + liveRent)).toLocaleString();
  const modelBits = [];
  if (m.model?.r2_train != null) modelBits.push(`sales model R² ${m.model.r2_train.toFixed(2)}`);
  if (m.rent_model?.r2_train != null) modelBits.push(`rent R² ${m.rent_model.r2_train.toFixed(2)}`);
  els.topbarStats.textContent =
    (liveSale || liveRent
      ? `${total} properties · ${sales.toLocaleString()} sales · ${liveSale.toLocaleString()} for sale · ${liveRent.toLocaleString()} rentals`
      : `${sales.toLocaleString()} sales`) +
    (modelBits.length ? ` · ${modelBits.join(", ")}` : "");

  const parts = [];
  if (m.built_at) parts.push(`updated ${fmtRelative(m.built_at) || fmtDate(m.built_at)}`);
  if (m.apify_last_run?.fetched_at) {
    parts.push(`listings ${fmtRelative(m.apify_last_run.fetched_at) || fmtDate(m.apify_last_run.fetched_at)}`);
  }
  els.topbarFreshness.textContent = parts.join(" · ");
}

async function loadUnified() {
  try {
    const [fc, manifest] = await Promise.all([
      loadJSON("unified.geojson"),
      loadJSON("unified_manifest.json").catch(() => ({})),
    ]);
    state.features = fc.features || [];
    state.manifest = manifest;
  } catch (err) {
    state.features = [];
    state.manifest = {};
    throw err;
  }
}

(async function init() {
  buildMap();
  state.prefs = window.HousingPrefs ? window.HousingPrefs.load() : null;
  updatePrefsSummary();
  bindFilters();
  setMode("auto");

  if (window.HousingCommute) {
    await window.HousingCommute.init().catch(e => console.warn("commute init", e));
  }

  try {
    const ntaFc = await loadJSON("ntas.geojson").catch(() => ({ features: [] }));
    state.nycLandRings = ringsFromNtaFeatureCollection(ntaFc);
    state.ntaMetrics = await loadJSON("nta_neighborhood_metrics.json").catch(() => null);
    await loadUnified();
    showStatsAndFreshness();
    updateRecordTypeCounts();
    const has = (...types) => state.features.some(f => types.includes(f.properties.record_type));
    document.body.classList.toggle("no-listings", !has("listing_sale", "listing_rent"));
    document.body.classList.toggle("no-rentals", !has("listing_rent"));
    populateFilterOptions();
    renderComparePanel();
    applyGoalToRecordFilters(state.prefs);
    refresh();
    loadSubway(); // off by default; user opts in
  } catch (e) {
    console.error(e);
    els.topbarStats.textContent =
      "Failed to load unified.geojson. Run `py -3 -m nyc_housing.cli unified` after build / apify-build.";
    els.emptyState.hidden = false;
    els.emptyTitle.textContent = "No data on disk";
    els.emptyBody.textContent =
      "Run the pipeline (build then apify-build, or just unified if you already have outputs).";
  }
})();

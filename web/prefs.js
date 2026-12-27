"use strict";

// Welcome wizard and preference storage. Everything is client-side. The UI
// reads weights and a work location to compute a personalized score in the
// browser. The hedonic model itself is trained server-side and not refit here.

const PREFS_KEY = "nyc-housing-prefs-v3";
const LEGACY_PREFS_KEYS = ["nyc-housing-prefs-v2", "nyc-housing-prefs-v1"];
const GEOCODE_CACHE_KEY = "nyc-housing-geocode-cache-v1";

// Departure-time presets the routing provider can use. Stored verbatim and
// translated to an actual timestamp when the commute service makes the call.
const DEPARTURE_POLICIES = [
  { id: "weekday_am_peak",  label: "Weekday morning (~8:30am)" },
  { id: "weekday_pm_peak",  label: "Weekday evening (~5:30pm)" },
  { id: "weekday_midday",   label: "Weekday midday (~12:30pm)" },
  { id: "now",              label: "Right now" },
];

const COMMUTE_MODES = [
  { id: "transit", label: "Public transit" },
  { id: "driving", label: "Driving" },
];

// Documented neighborhood axes. Definitions match the per-NTA sidecar built
// from city sales data so the slider copy and the score line up.
const NEIGHBORHOOD_AXES = [
  { key: "transitOriented",
    label: "Transit oriented",
    hint: "Closer to subway and more entrances within walking distance." },
  { key: "preferMoreSpace",
    label: "More space and lot",
    hint: "Larger typical lot area in this neighborhood tabulation area." },
  { key: "preferHistoricFabric",
    label: "Historic building fabric",
    hint: "Higher share of pre-1940 buildings in the area." },
  { key: "preferUrbanEnergy",
    label: "Urban energy and density",
    hint: "Higher unit density and building scale, away from quiet residential." },
  { key: "schoolsMatter",
    label: "Schools matter",
    hint: "Uses school district from city tax data. School quality scores may be added later." },
];

const DEFAULT_PREFS = {
  version: 3,
  completed: false,
  // Goal: buy | rent | both | exploring (still figuring it out)
  goal: "exploring",
  // Track whether the user actually entered numbers per side. If unknown, we
  // skip min/max budget filters and do not penalize the price dimension.
  budgetKnown: { buy: false, rent: false },
  buyBudget:  { min: null, max: null },
  rentBudget: { min: null, max: null },
  home: {
    // null = no minimum / "any"
    minBeds: null,
    minBaths: null,
    minSqft: null,
    types: [],
    minYearBuilt: null,
  },
  work: {
    address: "",
    display: "",
    lat: null,
    lon: null,
    geocodedAt: null,
    // Real-router minutes. The routing service prefers `maxCommuteMinutes`;
    // `maxCommuteKm` is kept for backward compat and a coarse fallback.
    commuteMode: "transit",            // "transit" | "driving"
    departureTimePolicy: "weekday_am_peak",
    maxCommuteMinutes: 45,
    strictCommute: false,              // when true, exceeding the limit hides the listing
    maxCommuteKm: 8,                   // legacy; only used pre-migration
  },
  transit: {
    walkToSubwayMaxMeters: 800,
    requireSubway: false,
  },
  // Six-priority sliders. balanced uses defaults; custom shows the sliders.
  prioritiesMode: "balanced",
  weights: {
    deal: 6,
    commute: 5,
    transit: 5,
    size: 3,
    newness: 2,
    price: 2,
    neighborhood: 4,
  },
  // Structured neighborhood preferences. Each value is 0-10. Default 5 means
  // "no opinion"; the score normalizes to be neutral until the user moves them.
  neighborhoodPrefs: {
    transitOriented: 5,
    preferMoreSpace: 5,
    preferHistoricFabric: 5,
    preferUrbanEnergy: 5,
    schoolsMatter: 5,
  },
};

const HOME_TYPES = [
  { id: "CONDO",         label: "Condo" },
  { id: "APARTMENT",     label: "Apartment" },
  { id: "MULTI_FAMILY",  label: "Multi-family" },
  { id: "SINGLE_FAMILY", label: "Single-family" },
  { id: "TOWNHOUSE",     label: "Townhouse / brownstone" },
];

function clonePrefs(p) { return JSON.parse(JSON.stringify(p)); }

function mergeDeep(target, src) {
  for (const k of Object.keys(src || {})) {
    const v = src[k];
    if (v && typeof v === "object" && !Array.isArray(v)) {
      target[k] = mergeDeep(target[k] && typeof target[k] === "object" ? target[k] : {}, v);
    } else {
      target[k] = v;
    }
  }
  return target;
}

function migrateLegacy(parsed) {
  // Forward-migrate v1 / v2 into the v3 shape. We never lose user data; the
  // merge first lays down the new defaults and then overlays whatever the
  // user had previously typed, so any unknown old field just sticks around.
  const out = clonePrefs(DEFAULT_PREFS);
  mergeDeep(out, parsed);
  if (!parsed) return out;

  // v1 -> v2 fixups: budgetKnown, "any" sentinels.
  if (parsed.version !== 2 && parsed.version !== 3) {
    out.budgetKnown = {
      buy: !!(parsed.buyBudget && (parsed.buyBudget.min != null || parsed.buyBudget.max != null)),
      rent: !!(parsed.rentBudget && (parsed.rentBudget.min != null || parsed.rentBudget.max != null)),
    };
    if (parsed.home && parsed.home.minBeds === 1) out.home.minBeds = null;
    if (parsed.home && parsed.home.minBaths === 1) out.home.minBaths = null;
  }
  // v2 -> v3: invent commute defaults, optionally backfill minutes from km
  // assuming a transit-like ~4 min/km so the user doesn't lose their setting.
  if (parsed.version !== 3) {
    const prevKm = parsed.work?.maxCommuteKm;
    if (Number.isFinite(prevKm) && prevKm > 0) {
      out.work.maxCommuteMinutes = Math.max(15, Math.min(120, Math.round(6 + 4.2 * prevKm)));
    }
    out.work.commuteMode = out.work.commuteMode || "transit";
    out.work.departureTimePolicy = out.work.departureTimePolicy || "weekday_am_peak";
    if (out.work.strictCommute == null) out.work.strictCommute = false;
  }
  out.version = 3;
  return out;
}

function loadPrefs() {
  try {
    let raw = localStorage.getItem(PREFS_KEY);
    if (!raw) {
      for (const key of LEGACY_PREFS_KEYS) {
        const legacy = localStorage.getItem(key);
        if (!legacy) continue;
        const migrated = migrateLegacy(JSON.parse(legacy));
        localStorage.setItem(PREFS_KEY, JSON.stringify(migrated));
        return migrated;
      }
      return clonePrefs(DEFAULT_PREFS);
    }
    const parsed = JSON.parse(raw);
    if (parsed && parsed.version !== 3) {
      const migrated = migrateLegacy(parsed);
      localStorage.setItem(PREFS_KEY, JSON.stringify(migrated));
      return migrated;
    }
    return mergeDeep(clonePrefs(DEFAULT_PREFS), parsed);
  } catch (e) {
    console.warn("Failed to load prefs", e);
    return clonePrefs(DEFAULT_PREFS);
  }
}

function savePrefs(p) {
  localStorage.setItem(PREFS_KEY, JSON.stringify(p));
  window.dispatchEvent(new CustomEvent("prefs:changed", { detail: p }));
}

function clearPrefs() {
  localStorage.removeItem(PREFS_KEY);
  window.dispatchEvent(new CustomEvent("prefs:changed", { detail: clonePrefs(DEFAULT_PREFS) }));
}

function loadGeocodeCache() {
  try { return JSON.parse(localStorage.getItem(GEOCODE_CACHE_KEY) || "{}"); }
  catch { return {}; }
}
function saveGeocodeCache(c) {
  localStorage.setItem(GEOCODE_CACHE_KEY, JSON.stringify(c));
}

async function geocodeAddress(q) {
  const key = q.trim().toLowerCase();
  if (!key) return null;
  const cache = loadGeocodeCache();
  if (cache[key]) return cache[key];
  const params = new URLSearchParams({
    format: "json",
    q,
    limit: "1",
    countrycodes: "us",
    viewbox: "-74.30,40.95,-73.65,40.45",
    bounded: "1",
    addressdetails: "0",
  });
  const url = `https://nominatim.openstreetmap.org/search?${params.toString()}`;
  const r = await fetch(url, { headers: { "Accept": "application/json" } });
  if (!r.ok) throw new Error(`Nominatim returned ${r.status}`);
  const arr = await r.json();
  if (!arr.length) return null;
  const hit = {
    lat: parseFloat(arr[0].lat),
    lon: parseFloat(arr[0].lon),
    display: arr[0].display_name,
  };
  cache[key] = hit;
  saveGeocodeCache(cache);
  return hit;
}

// ---------------------------------------------------------------------------
// Streamlined 5-step wizard. Each step has its own renderer. Steps can mark
// themselves as conditional / optional so the progress bar stays honest.
// ---------------------------------------------------------------------------

const STEPS = [
  { id: "start",        title: "Welcome",                       build: stepStart },
  { id: "budget",       title: "Budget and home size",          build: stepBudget },
  { id: "work",         title: "Where you go every day",        build: stepWork },
  { id: "matters",      title: "What matters",                  build: stepMatters },
  { id: "neighborhood", title: "Neighborhood preferences",      build: stepNeighborhood },
  { id: "done",         title: "All set",                       build: stepDone },
];

let wizardState = { idx: 0, working: null };

function openWizard(opts = {}) {
  wizardState.working = clonePrefs(loadPrefs());
  wizardState.idx = opts.startAt || 0;
  document.getElementById("prefs-overlay").hidden = false;
  document.body.classList.add("modal-open");
  renderWizard();
}

function closeWizard() {
  document.getElementById("prefs-overlay").hidden = true;
  document.body.classList.remove("modal-open");
}

function saveAndClose(working) {
  working.completed = true;
  savePrefs(working);
  closeWizard();
}

function renderWizard() {
  const root = document.getElementById("prefs-overlay");
  const step = STEPS[wizardState.idx];
  const last = wizardState.idx === STEPS.length - 1;
  const first = wizardState.idx === 0;

  root.innerHTML = `
    <div class="prefs-modal" role="dialog" aria-modal="true" aria-label="Preferences">
      <header class="prefs-header">
        <div>
          <p class="prefs-eyebrow">Step ${wizardState.idx + 1} of ${STEPS.length}</p>
          <h2>${step.title}</h2>
        </div>
        <button type="button" class="prefs-close" aria-label="Close" data-action="close">&times;</button>
      </header>
      <div class="prefs-progress" aria-hidden="true">
        ${STEPS.map((_, i) => `<span class="${i <= wizardState.idx ? "on" : ""}"></span>`).join("")}
      </div>
      <section class="prefs-body" id="prefs-body"></section>
      <footer class="prefs-footer">
        <button type="button" class="ghost" data-action="back" ${first ? "disabled" : ""}>Back</button>
        <div class="prefs-spacer"></div>
        <button type="button" class="ghost" data-action="skip">${first ? "Use map without personalizing" : "Skip for now"}</button>
        <button type="button" class="primary" data-action="next">${last ? "Save preferences" : "Next"}</button>
      </footer>
    </div>
  `;

  step.build(document.getElementById("prefs-body"), wizardState.working);

  root.querySelector('[data-action="close"]').addEventListener("click", closeWizard);
  root.querySelector('[data-action="skip"]').addEventListener("click", () => saveAndClose(wizardState.working));
  root.querySelector('[data-action="back"]').addEventListener("click", () => {
    if (wizardState.idx > 0) { wizardState.idx -= 1; renderWizard(); }
  });
  root.querySelector('[data-action="next"]').addEventListener("click", async () => {
    const btn = root.querySelector('[data-action="next"]');
    btn.disabled = true;
    try {
      const valid = await maybeFinalizeStep(step.id, wizardState.working);
      if (!valid) return;
      if (last) saveAndClose(wizardState.working);
      else { wizardState.idx += 1; renderWizard(); }
    } finally { btn.disabled = false; }
  });
}

async function maybeFinalizeStep(stepId, working) {
  if (stepId === "work") {
    const input = document.getElementById("work-address");
    const status = document.getElementById("work-geocode-status");
    const v = (input?.value || "").trim();
    if (v && v !== working.work.address) {
      status.textContent = "Looking up address…";
      try {
        const hit = await geocodeAddress(v);
        if (!hit) {
          status.textContent = "We couldn’t find that address. Try a more specific one or skip this step.";
          status.classList.add("err");
          return false;
        }
        status.textContent = `Pinned: ${hit.display}`;
        status.classList.remove("err");
        working.work.address = v;
        working.work.display = hit.display;
        working.work.lat = hit.lat;
        working.work.lon = hit.lon;
        working.work.geocodedAt = new Date().toISOString();
      } catch (e) {
        status.textContent = `Geocoding failed (${e.message}). You can skip this step.`;
        status.classList.add("err");
        return false;
      }
    }
  }
  return true;
}

// ---------------------------------------------------------------------------
// Step renderers. Each owns DOM in #prefs-body and writes back to `working`.
// ---------------------------------------------------------------------------

function stepStart(root, w) {
  root.innerHTML = `
    <p class="prefs-lede">
      Let’s tune the map to <strong>you</strong>. Pick what you’re looking for.
      The rest of the wizard adapts so you only answer what’s relevant.
    </p>
    <div class="prefs-group">
      <h3>What are you looking for?</h3>
      <div class="prefs-choice">
        <label><input type="radio" name="goal" value="buy"       ${w.goal === "buy"       ? "checked" : ""}> <span>Buying</span></label>
        <label class="needs-rentals"><input type="radio" name="goal" value="rent"      ${w.goal === "rent"      ? "checked" : ""}> <span>Renting</span></label>
        <label class="needs-rentals"><input type="radio" name="goal" value="both"      ${w.goal === "both"      ? "checked" : ""}> <span>Both</span></label>
        <label><input type="radio" name="goal" value="exploring" ${w.goal === "exploring" ? "checked" : ""}> <span>Still exploring / not sure yet</span></label>
      </div>
    </div>
    <ul class="prefs-bullets">
      <li>Takes about a minute, fewer steps if you’re exploring.</li>
      <li>Your answers stay in this browser. A work address, if you add one, is looked up with OpenStreetMap.</li>
      <li>You can change any answer later from the sidebar.</li>
    </ul>
  `;
  for (const r of root.querySelectorAll('input[name="goal"]')) {
    r.addEventListener("change", e => { w.goal = e.target.value; });
  }
}

function showBuy(goal)  { return goal === "buy"  || goal === "both" || goal === "exploring"; }
function showRent(goal) { return goal === "rent" || goal === "both" || goal === "exploring"; }

function stepBudget(root, w) {
  const buy = showBuy(w.goal);
  const rent = showRent(w.goal);
  root.innerHTML = `
    ${buy ? `
      <div class="prefs-group">
        <h3>Buying budget (USD)</h3>
        <div class="range-row">
          <input type="number" id="buy-min" step="50000" min="0" placeholder="min" value="${w.buyBudget.min ?? ""}">
          <input type="number" id="buy-max" step="50000" min="0" placeholder="max" value="${w.buyBudget.max ?? ""}">
        </div>
        <label class="checkbox" style="margin-top:0.4rem">
          <input type="checkbox" id="buy-unknown" ${!w.budgetKnown.buy ? "checked" : ""}>
          I don’t know my buying budget yet
        </label>
      </div>` : ""}

    ${rent ? `
      <div class="prefs-group needs-rentals">
        <h3>Renting budget (USD / month)</h3>
        <div class="range-row">
          <input type="number" id="rent-min" step="100" min="0" placeholder="min" value="${w.rentBudget.min ?? ""}">
          <input type="number" id="rent-max" step="100" min="0" placeholder="max" value="${w.rentBudget.max ?? ""}">
        </div>
        <label class="checkbox" style="margin-top:0.4rem">
          <input type="checkbox" id="rent-unknown" ${!w.budgetKnown.rent ? "checked" : ""}>
          I don’t know my renting budget yet
        </label>
      </div>` : ""}

    <div class="prefs-group">
      <h3>Home size</h3>
      <div class="prefs-grid-3">
        <label class="needs-listings">Min beds
          <input type="number" id="min-beds" step="1" min="0" max="10" placeholder="any" value="${w.home.minBeds ?? ""}">
        </label>
        <label class="needs-listings">Min baths
          <input type="number" id="min-baths" step="0.5" min="0" max="10" placeholder="any" value="${w.home.minBaths ?? ""}">
        </label>
        <label>Min sqft
          <input type="number" id="min-sqft" step="50" min="0" placeholder="any" value="${w.home.minSqft ?? ""}">
        </label>
      </div>
      <p class="hint">Leave any field blank to mean "no minimum".</p>
    </div>
  `;

  const numField = (id, target, key) => {
    const el = root.querySelector("#" + id);
    if (!el) return;
    el.addEventListener("input", e => {
      const v = e.target.value;
      target[key] = v === "" ? null : Number(v);
    });
  };
  numField("buy-min", w.buyBudget, "min");
  numField("buy-max", w.buyBudget, "max");
  numField("rent-min", w.rentBudget, "min");
  numField("rent-max", w.rentBudget, "max");
  numField("min-beds", w.home, "minBeds");
  numField("min-baths", w.home, "minBaths");
  numField("min-sqft", w.home, "minSqft");

  // Selecting "unknown" should also clear the numbers so they don't ghost.
  const wireUnknown = (id, key, budget) => {
    const el = root.querySelector("#" + id);
    if (!el) return;
    el.addEventListener("change", e => {
      const unknown = e.target.checked;
      w.budgetKnown[key] = !unknown;
      if (unknown) {
        budget.min = null; budget.max = null;
        const mn = root.querySelector(`#${key}-min`);
        const mx = root.querySelector(`#${key}-max`);
        if (mn) mn.value = "";
        if (mx) mx.value = "";
      }
    });
  };
  wireUnknown("buy-unknown", "buy", w.buyBudget);
  wireUnknown("rent-unknown", "rent", w.rentBudget);

  // If the user types numbers, flip budgetKnown true automatically.
  ["buy-min", "buy-max"].forEach(id => {
    const el = root.querySelector("#" + id);
    if (!el) return;
    el.addEventListener("input", () => {
      if (w.buyBudget.min != null || w.buyBudget.max != null) {
        w.budgetKnown.buy = true;
        const u = root.querySelector("#buy-unknown");
        if (u) u.checked = false;
      }
    });
  });
  ["rent-min", "rent-max"].forEach(id => {
    const el = root.querySelector("#" + id);
    if (!el) return;
    el.addEventListener("input", () => {
      if (w.rentBudget.min != null || w.rentBudget.max != null) {
        w.budgetKnown.rent = true;
        const u = root.querySelector("#rent-unknown");
        if (u) u.checked = false;
      }
    });
  });
}

function stepWork(root, w) {
  const pinned = (w.work.lat != null && w.work.lon != null)
    ? `Pinned: ${w.work.display || (w.work.lat.toFixed(4) + ", " + w.work.lon.toFixed(4))}`
    : "Not set yet.";
  const mode = w.work.commuteMode || "transit";
  const policy = w.work.departureTimePolicy || "weekday_am_peak";
  const minutes = Number.isFinite(w.work.maxCommuteMinutes) ? w.work.maxCommuteMinutes : 45;
  const modeChips = COMMUTE_MODES.map(m => `
    <label class="prefs-chip">
      <input type="radio" name="commute-mode" value="${m.id}" ${mode === m.id ? "checked" : ""}>
      <span>${m.label}</span>
    </label>
  `).join("");
  const policyOptions = DEPARTURE_POLICIES.map(p =>
    `<option value="${p.id}" ${policy === p.id ? "selected" : ""}>${p.label}</option>`
  ).join("");

  root.innerHTML = `
    <p class="prefs-lede">
      Optional. If you set this, listings get scored by how long it actually
      takes to get from each listing to your work, factoring in your commute
      mode. We never share your address; only the routing call leaves your
      browser, and the API key (if any) lives on the server side.
    </p>
    <label>Work or anchor address
      <input type="text" id="work-address" placeholder="e.g. 200 W 41st St, New York, NY"
             value="${(w.work.address || "").replace(/"/g, "&quot;")}">
    </label>
    <p class="hint" id="work-geocode-status">${pinned}</p>

    <div class="prefs-group">
      <h3>How do you commute?</h3>
      <div class="prefs-chip-row">${modeChips}</div>
    </div>

    <div class="prefs-group">
      <label>When do you usually leave?
        <select id="commute-policy">${policyOptions}</select>
        <p class="hint">Uses real schedules for transit and traffic-aware estimates for driving when the routing API is configured.</p>
      </label>
    </div>

    <div class="prefs-group">
      <label>Max acceptable commute time
        <div class="prefs-slider-row">
          <input type="range" id="commute-min" min="10" max="120" step="5" value="${minutes}">
          <span id="commute-min-val">${minutes} min</span>
        </div>
      </label>
      <label class="checkbox" style="margin-top:0.4rem">
        <input type="checkbox" id="strict-commute" ${w.work.strictCommute ? "checked" : ""}>
        Hide listings that exceed this commute
      </label>
    </div>

    <div class="prefs-actions">
      <button type="button" class="ghost" id="clear-work">I don’t have a regular anchor, skip this</button>
    </div>
  `;

  const addr = root.querySelector("#work-address");
  addr.addEventListener("input", e => { w.work.address = e.target.value; });

  for (const r of root.querySelectorAll('input[name="commute-mode"]')) {
    r.addEventListener("change", e => { w.work.commuteMode = e.target.value; });
  }
  root.querySelector("#commute-policy").addEventListener("change", e => {
    w.work.departureTimePolicy = e.target.value;
  });
  const minSlider = root.querySelector("#commute-min");
  minSlider.addEventListener("input", e => {
    w.work.maxCommuteMinutes = Number(e.target.value);
    root.querySelector("#commute-min-val").textContent = `${e.target.value} min`;
  });
  root.querySelector("#strict-commute").addEventListener("change", e => {
    w.work.strictCommute = e.target.checked;
  });
  root.querySelector("#clear-work").addEventListener("click", () => {
    w.work.address = ""; w.work.display = ""; w.work.lat = null; w.work.lon = null;
    addr.value = "";
    root.querySelector("#work-geocode-status").textContent = "Not set yet.";
  });
}

function stepMatters(root, w) {
  const balanced = w.prioritiesMode !== "custom";
  const sliders = [
    { key: "deal",        label: "Market deal (price vs the model)", hint: "Higher means you care a lot about getting more value than the model expects." },
    { key: "commute",     label: "Closeness to work",                hint: "Needs a work address to count." },
    { key: "transit",     label: "Subway access",                    hint: "Closer and denser entrances score higher." },
    { key: "size",        label: "Square footage",                   hint: "Higher means bigger units count for more." },
    { key: "newness",     label: "Newer construction",               hint: "Higher means recent year built wins." },
    { key: "price",       label: "Raw cheapness",                    hint: "Mostly redundant with 'market deal'. Turn down unless you really mean it." },
    { key: "neighborhood",label: "Neighborhood fit",                 hint: "How well the area matches the neighborhood preferences on the next step." },
  ];
  root.innerHTML = `
    <p class="prefs-lede">
      Use balanced defaults or fine-tune the weights yourself. We renormalize
      so they always sum to 1.
    </p>
    <div class="prefs-group">
      <div class="prefs-choice">
        <label><input type="radio" name="pmode" value="balanced" ${balanced ? "checked" : ""}> <span>Use balanced recommendations</span></label>
        <label><input type="radio" name="pmode" value="custom"   ${!balanced ? "checked" : ""}> <span>Customize each slider</span></label>
      </div>
    </div>
    <div class="prefs-sliders" id="pmode-sliders" ${balanced ? `hidden` : ""}>
      ${sliders.map(s => `
        <div class="prefs-slider-block">
          <div class="prefs-slider-head">
            <label for="w-${s.key}">${s.label}</label>
            <span id="w-${s.key}-val">${w.weights[s.key]}</span>
          </div>
          <input type="range" id="w-${s.key}" min="0" max="10" step="1" value="${w.weights[s.key]}">
          <p class="hint">${s.hint}</p>
        </div>
      `).join("")}
    </div>

    <div class="prefs-group">
      <h3>Transit strictness</h3>
      <label>Max walk to subway (meters)
        <div class="prefs-slider-row">
          <input type="range" id="walk-m" min="100" max="2000" step="50" value="${w.transit.walkToSubwayMaxMeters}">
          <span id="walk-m-val">${w.transit.walkToSubwayMaxMeters} m</span>
        </div>
        <p class="hint">~80 m / minute of walking. 800 m ≈ a 10-minute walk.</p>
      </label>
      <label class="checkbox" style="margin-top:0.4rem">
        <input type="checkbox" id="require-subway" ${w.transit.requireSubway ? "checked" : ""}>
        Hide listings outside my subway walking budget
      </label>
    </div>
  `;

  for (const r of root.querySelectorAll('input[name="pmode"]')) {
    r.addEventListener("change", e => {
      w.prioritiesMode = e.target.value;
      root.querySelector("#pmode-sliders").hidden = w.prioritiesMode === "balanced";
    });
  }
  for (const s of sliders) {
    const el = root.querySelector("#w-" + s.key);
    el?.addEventListener("input", e => {
      w.weights[s.key] = Number(e.target.value);
      root.querySelector("#w-" + s.key + "-val").textContent = e.target.value;
    });
  }
  root.querySelector("#walk-m").addEventListener("input", e => {
    w.transit.walkToSubwayMaxMeters = Number(e.target.value);
    root.querySelector("#walk-m-val").textContent = `${e.target.value} m`;
  });
  root.querySelector("#require-subway").addEventListener("change", e => {
    w.transit.requireSubway = e.target.checked;
  });
}

function stepNeighborhood(root, w) {
  const typeChecks = HOME_TYPES.map(t => `
    <label class="checkbox">
      <input type="checkbox" data-type="${t.id}" ${w.home.types.includes(t.id) ? "checked" : ""}>
      ${t.label}
    </label>
  `).join("");

  const axes = NEIGHBORHOOD_AXES.map(ax => `
    <div class="prefs-slider-block">
      <div class="prefs-slider-head">
        <label for="np-${ax.key}">${ax.label}</label>
        <span id="np-${ax.key}-val">${w.neighborhoodPrefs[ax.key]}</span>
      </div>
      <input type="range" id="np-${ax.key}" min="0" max="10" step="1" value="${w.neighborhoodPrefs[ax.key]}">
      <p class="hint">${ax.hint}</p>
    </div>
  `).join("");

  root.innerHTML = `
    <p class="prefs-lede">
      Tune the neighborhood profile that matters to you. These sliders are
      backed by per-area metrics computed from city sales data, so the score
      reflects measurable structure, not vague vibes. Leave at 5 if you have
      no opinion on an axis.
    </p>
    <div class="prefs-sliders">${axes}</div>

    <div class="prefs-group">
      <h3>Building types you’re open to</h3>
      <p class="hint">Leave them all unchecked to consider any type.</p>
      <div class="prefs-checks">${typeChecks}</div>
    </div>
    <div class="prefs-group">
      <h3>Minimum year built</h3>
      <input type="number" id="min-year" min="1800" max="2030" placeholder="any"
             value="${w.home.minYearBuilt ?? ""}">
    </div>
  `;

  for (const ax of NEIGHBORHOOD_AXES) {
    const el = root.querySelector("#np-" + ax.key);
    el.addEventListener("input", e => {
      w.neighborhoodPrefs[ax.key] = Number(e.target.value);
      root.querySelector("#np-" + ax.key + "-val").textContent = e.target.value;
    });
  }
  for (const cb of root.querySelectorAll('input[type="checkbox"][data-type]')) {
    cb.addEventListener("change", e => {
      const id = e.target.dataset.type;
      const set = new Set(w.home.types);
      if (e.target.checked) set.add(id); else set.delete(id);
      w.home.types = [...set];
    });
  }
  root.querySelector("#min-year").addEventListener("input", e => {
    const v = e.target.value;
    w.home.minYearBuilt = v === "" ? null : Number(v);
  });
}

function stepDone(root, w) {
  root.innerHTML = `
    <p class="prefs-lede">
      You’re all set. Homes on the map will recolor to match your priorities.
      You can tweak any answer from the Preferences button at any time.
    </p>
    <div class="prefs-summary">${summarize(w)}</div>
  `;
}

function summarize(w) {
  const modeLabel = (COMMUTE_MODES.find(m => m.id === w.work.commuteMode)?.label) || "transit";
  const policyLabel = (DEPARTURE_POLICIES.find(p => p.id === w.work.departureTimePolicy)?.label) || "";
  const minutes = Number.isFinite(w.work.maxCommuteMinutes) ? w.work.maxCommuteMinutes : 45;
  const strict = w.work.strictCommute ? " (hides over budget)" : "";
  const work = (w.work.lat != null)
    ? `Anchored to ${w.work.display || w.work.address || "a custom point"} via ${modeLabel.toLowerCase()}` +
      `${policyLabel ? `, ${policyLabel.toLowerCase()}` : ""}, max ${minutes} min${strict}.`
    : "No work address set. Commute weight will be ignored.";
  const types = w.home.types.length
    ? w.home.types.map(t => HOME_TYPES.find(h => h.id === t)?.label || t).join(", ")
    : "Any building type";
  const fmtBudget = (b, p, known) => !known
    ? "not set"
    : (b.min || b.max)
      ? `${p}${(b.min ?? 0).toLocaleString()} – ${p}${(b.max ?? "∞").toLocaleString()}`
      : "no limit";
  const goalLabel = ({
    buy: "Buying",
    rent: "Renting",
    both: "Browsing both",
    exploring: "Still exploring",
  })[w.goal] || w.goal;

  const totalW = Object.values(w.weights).reduce((a, b) => a + b, 0) || 1;
  const weightRows = Object.entries(w.weights)
    .map(([k, v]) => `<li><span>${k}</span><span>${(v / totalW * 100).toFixed(0)}%</span></li>`)
    .join("");

  const lines = [];
  lines.push(`<li><strong>Goal:</strong> ${goalLabel}</li>`);
  if (showBuy(w.goal))  lines.push(`<li><strong>Buying:</strong> ${fmtBudget(w.buyBudget,  "$", w.budgetKnown.buy)}</li>`);
  if (showRent(w.goal) && !document.body.classList.contains("no-rentals")) lines.push(`<li><strong>Renting:</strong> ${fmtBudget(w.rentBudget, "$", w.budgetKnown.rent)}/mo</li>`);

  const bedsLine = [
    w.home.minBeds  != null ? `≥ ${w.home.minBeds} bd`   : null,
    w.home.minBaths != null ? `≥ ${w.home.minBaths} ba`  : null,
    w.home.minSqft  != null ? `≥ ${w.home.minSqft} sqft` : null,
  ].filter(Boolean).join(" · ") || "no minimums";
  lines.push(`<li><strong>Home:</strong> ${bedsLine}</li>`);
  lines.push(`<li><strong>Types:</strong> ${types}</li>`);
  lines.push(`<li><strong>Built after:</strong> ${w.home.minYearBuilt ?? "any"}</li>`);
  lines.push(`<li><strong>Work:</strong> ${work}</li>`);
  lines.push(`<li><strong>Subway walk:</strong> ≤ ${w.transit.walkToSubwayMaxMeters} m${w.transit.requireSubway ? " (strict filter)" : ""}</li>`);

  return `
    <ul class="prefs-summary-list">${lines.join("")}</ul>
    <h3 class="prefs-summary-sub">Weighting (${w.prioritiesMode})</h3>
    <ul class="prefs-summary-weights">${weightRows}</ul>
  `;
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

function init() {
  const overlay = document.getElementById("prefs-overlay");
  if (!overlay) return;
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) closeWizard();
  });
  const openBtn = document.getElementById("open-prefs");
  if (openBtn) openBtn.addEventListener("click", () => openWizard());
  const resetBtn = document.getElementById("reset-prefs");
  if (resetBtn) resetBtn.addEventListener("click", () => {
    if (confirm("Reset all preferences to defaults?")) clearPrefs();
  });
  const current = loadPrefs();
  if (!current.completed) openWizard();
}

window.HousingPrefs = {
  load: loadPrefs,
  save: savePrefs,
  clear: clearPrefs,
  open: openWizard,
  close: closeWizard,
  geocode: geocodeAddress,
  defaults: () => clonePrefs(DEFAULT_PREFS),
  axes: () => NEIGHBORHOOD_AXES.slice(),
};

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}

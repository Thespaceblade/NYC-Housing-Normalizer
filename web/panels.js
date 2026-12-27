// Neighborhoods and Compare tabs. Both read from the app's own data: nothing
// here is estimated or generated. app.js passes in the helpers it needs.
(function () {
  const MIN_SALES = 10; // fewer sales than this makes a median meaningless
  const MAX_COMPARE = 3;

  function median(values) {
    const v = values.filter(x => x != null && isFinite(x)).sort((a, b) => a - b);
    if (!v.length) return null;
    const m = v.length >> 1;
    return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
  }

  // One row per neighborhood, from sales only (rents are not comparable).
  function summarizeNeighborhoods(features, helpers) {
    const groups = new Map();
    for (const f of features) {
      const p = f.properties;
      if (!p.nta_code || !p.nta_name || helpers.isRent(p)) continue;
      if (!groups.has(p.nta_code)) groups.set(p.nta_code, []);
      groups.get(p.nta_code).push(p);
    }
    const rows = [];
    for (const [code, ps] of groups) {
      if (ps.length < MIN_SALES) continue;
      const scores = ps.map(p => p._userScore).filter(s => s != null && isFinite(s));
      rows.push({
        code,
        name: ps[0].nta_name,
        borough: ps[0].borough_code,
        count: ps.length,
        price: median(ps.map(helpers.priceOf)),
        ppsf: median(ps.map(helpers.pricePerSqft)),
        subway: median(ps.map(p => p.nearest_subway_m)),
        fit: scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : null,
      });
    }
    return rows;
  }

  const NTA_SORTS = {
    fit:    (a, b) => (b.fit ?? -1) - (a.fit ?? -1),
    price:  (a, b) => (a.price ?? Infinity) - (b.price ?? Infinity),
    ppsf:   (a, b) => (a.ppsf ?? Infinity) - (b.ppsf ?? Infinity),
    subway: (a, b) => (a.subway ?? Infinity) - (b.subway ?? Infinity),
    count:  (a, b) => b.count - a.count,
  };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function renderNeighborhoods(rows, sort, activeCode, helpers, onPick) {
    const list = document.getElementById("nta-list");
    const frag = document.createDocumentFragment();
    const sorted = rows.slice().sort(NTA_SORTS[sort] || NTA_SORTS.fit);
    sorted.forEach((r, i) => {
      const li = el("li");
      const btn = el("button", "nta-row" + (r.code === activeCode ? " active" : ""));
      btn.type = "button";
      btn.append(el("span", "nta-rank", String(i + 1)));
      const body = el("span", "nta-body");
      body.append(
        el("strong", null, r.name),
        el("small", null, `${helpers.boroughName(r.borough)} · ${r.count.toLocaleString()} sales`),
        el("small", null, [
          r.ppsf != null ? `${helpers.fmtCurrency(Math.round(r.ppsf))}/sqft` : null,
          r.subway != null ? `${helpers.fmtMeters(r.subway)} to subway` : null,
        ].filter(Boolean).join(" · ")),
      );
      const side = el("span", "nta-side");
      side.append(el("span", "nta-price", helpers.fmtCurrency(r.price)));
      if (r.fit != null) side.append(el("small", null, `${Math.round(r.fit * 100)}% fit`));
      btn.append(body, side);
      btn.addEventListener("click", () => onPick(r.code));
      li.append(btn);
      frag.append(li);
    });
    if (!sorted.length) {
      frag.append(el("li", "panel-note",
        `No neighborhood has ${MIN_SALES} or more sales with these filters. Try clearing some.`));
    }
    list.replaceChildren(frag);
  }

  // `best` marks the direction that wins: "min", "max" or none.
  function compareRows(helpers) {
    return [
      ["Price", helpers.priceOf, v => helpers.fmtCurrency(v), "min"],
      ["Expected (model)", p => p.expected_price, v => helpers.fmtCurrency(v)],
      ["Versus model", p => p.residual, v => helpers.fmtResidual(v)],
      ["Size", helpers.sqftOf, v => `${Math.round(v).toLocaleString()} sqft`, "max"],
      ["Price per sqft", helpers.pricePerSqft, v => helpers.fmtCurrency(Math.round(v)), "min"],
      ["Year built", p => p.year_built_clean, v => String(Math.round(v))],
      ["Nearest subway", p => p.nearest_subway_m, v => helpers.fmtMeters(v), "min"],
      ["Subways within 800 m", p => p.subway_count_800m, v => String(v), "max"],
      ["Commute", p => p._commuteMinutes, (v, p) => helpers.fmtMinutes(v, { approximate: p._commuteApproximate }), "min"],
      ["Neighborhood", p => p.nta_name || p.neighborhood, v => v],
      ["Building", helpers.buildingType, v => v],
      ["Date", p => p.event_date, v => helpers.fmtDate(v)],
    ];
  }

  function renderCompare(feats, helpers, { onOpen, onRemove }) {
    const root = document.getElementById("compare-slots");
    const clear = document.getElementById("compare-clear");
    clear.hidden = feats.length === 0;
    document.getElementById("compare-count").textContent = feats.length ? ` (${feats.length})` : "";
    if (!feats.length) {
      root.replaceChildren(el("p", "panel-note", "Nothing to compare yet."));
      return;
    }
    const table = el("table", "compare-table");
    const head = el("tr");
    head.append(el("td"));
    for (const f of feats) {
      const th = el("th");
      const open = el("button", "compare-open", helpers.titleCase(f.properties.address) || "Property");
      open.type = "button";
      open.addEventListener("click", () => onOpen(f));
      const rm = el("button", "compare-remove", "Remove");
      rm.type = "button";
      rm.setAttribute("aria-label", `Remove ${open.textContent} from compare`);
      rm.addEventListener("click", () => onRemove(f));
      th.append(open, rm);
      head.append(th);
    }
    table.append(head);
    for (const [label, get, fmt, best] of compareRows(helpers)) {
      const vals = feats.map(f => get(f.properties));
      if (vals.every(v => v == null || v === "")) continue;
      const nums = vals.filter(v => typeof v === "number" && isFinite(v));
      const target = best && nums.length > 1 ? Math[best](...nums) : null;
      const tie = nums.every(v => v === nums[0]);
      const tr = el("tr");
      const name = el("th", null, label);
      name.scope = "row";
      tr.append(name);
      vals.forEach((v, i) => {
        const missing = v == null || v === "";
        const td = el("td", null, missing ? "–" : fmt(v, feats[i].properties));
        if (!missing && target != null && !tie && v === target) td.className = "best";
        tr.append(td);
      });
      table.append(tr);
    }
    root.replaceChildren(table);
  }

  window.HousingPanels = { MAX_COMPARE, summarizeNeighborhoods, renderNeighborhoods, renderCompare };
})();

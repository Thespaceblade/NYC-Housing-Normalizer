"""Build per-NTA neighborhood profiles for the personalized score.

Each metric is normalized to a 0..1 scale across all NTAs with enough samples,
where 1 means "most of this trait" and 0 means "least". The web app blends
these with the user's ``neighborhoodPrefs`` sliders inside ``scoreFeatures``.

Definitions (all derived from the post-filter modeling frame used to fit the
hedonic):

- ``transit_access``: inverse of median ``nearest_subway_m`` (closer = higher),
  with a soft floor so unreachable areas don't go to zero.
- ``lot_space``: rank of median PLUTO lot area per parcel (more land = higher).
- ``historic_stock``: share of sales whose ``year_built_clean`` is pre-1940.
- ``urban_intensity``: rank of median PLUTO residential unit count per lot.
- ``school_tier``: rank of the NTA's most common ``school_district``. Coarse,
  but at least correlated with district identity until DOE quality data lands.

NTAs with fewer than ``MIN_SAMPLES`` sales are omitted so the metrics don't
swing on a handful of rows; the frontend treats missing NTAs as "no data".
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd


MIN_SAMPLES = 20
HISTORIC_YEAR_CUTOFF = 1940


def _rank01(series: pd.Series) -> pd.Series:
    """Percentile rank into [0, 1]. Constant series returns 0.5 across the board."""
    s = pd.to_numeric(series, errors="coerce").astype("float64")
    finite = s.dropna()
    if finite.nunique() <= 1:
        return pd.Series(0.5, index=s.index)
    return s.rank(method="average", na_option="keep", pct=True)


def build_nta_metrics(df: pd.DataFrame) -> dict[str, dict]:
    """Aggregate per-NTA stats from the modeling frame.

    The frame must already carry ``nta_code`` and the PLUTO + transit columns
    produced by :mod:`nyc_housing.features`. Missing columns are tolerated and
    simply drop out of the corresponding metric.
    """
    if "nta_code" not in df.columns:
        return {}

    work = df.copy()
    work["nta_code"] = work["nta_code"].astype("string")
    work = work[work["nta_code"].notna() & (work["nta_code"] != "")]
    if work.empty:
        return {}

    grouped = work.groupby("nta_code", sort=False)

    n_sales = grouped.size().rename("n_sales")
    subway_median = grouped["nearest_subway_m"].median().rename("subway_median") \
        if "nearest_subway_m" in work.columns else pd.Series(dtype="float64")
    lot_median = grouped["pluto_lot_area"].median().rename("lot_median") \
        if "pluto_lot_area" in work.columns else pd.Series(dtype="float64")
    units_median = grouped["pluto_units_res"].median().rename("units_median") \
        if "pluto_units_res" in work.columns else pd.Series(dtype="float64")

    if "year_built_clean" in work.columns:
        ybc = pd.to_numeric(work["year_built_clean"], errors="coerce")
        is_old = ybc < HISTORIC_YEAR_CUTOFF
        historic_share = work.assign(_old=is_old).groupby("nta_code")["_old"].mean().rename("historic_share")
    else:
        historic_share = pd.Series(dtype="float64")

    if "school_district" in work.columns:
        # Modal district per NTA. Coarse proxy; encoded later as a rank tier.
        district_mode = (
            work.dropna(subset=["school_district"])
                .groupby("nta_code")["school_district"]
                .agg(lambda s: s.mode().iat[0] if not s.mode().empty else pd.NA)
                .rename("district_mode")
        )
    else:
        district_mode = pd.Series(dtype="object")

    profile = pd.concat(
        [n_sales, subway_median, lot_median, units_median, historic_share, district_mode],
        axis=1,
    )
    profile = profile[profile["n_sales"] >= MIN_SAMPLES]
    if profile.empty:
        return {}

    transit_access = _rank01(-profile.get("subway_median", pd.Series(dtype="float64")))
    lot_space      = _rank01(profile.get("lot_median",     pd.Series(dtype="float64")))
    urban_intensity = _rank01(profile.get("units_median",  pd.Series(dtype="float64")))
    historic_stock  = profile.get("historic_share", pd.Series(0.0, index=profile.index)).astype("float64").clip(0, 1)

    # Encode the modal district as a within-city percentile of its average
    # median price (a quick "tier" proxy). Until DOE data is wired in, this is
    # the most defensible cross-district ranking we can express.
    if "log_sale_price" in work.columns and "school_district" in work.columns:
        dist_price = work.groupby("school_district")["log_sale_price"].median()
        dist_rank = _rank01(dist_price)
        school_tier = profile["district_mode"].map(dist_rank).astype("float64") if "district_mode" in profile.columns else pd.Series(dtype="float64")
    else:
        school_tier = pd.Series(dtype="float64")

    def _f(x) -> float | None:
        if x is None:
            return None
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        return v if np.isfinite(v) else None

    out: dict[str, dict] = {}
    for nta in profile.index:
        out[str(nta)] = {
            "transit_access":  _f(transit_access.get(nta)),
            "lot_space":       _f(lot_space.get(nta)),
            "historic_stock":  _f(historic_stock.get(nta)),
            "urban_intensity": _f(urban_intensity.get(nta)),
            "school_tier":     _f(school_tier.get(nta)) if not school_tier.empty else None,
            "n_sales":         int(profile.loc[nta, "n_sales"]),
        }
    return out


def write_nta_metrics(metrics: dict[str, dict], dest: Path) -> Path:
    """Write the metrics as a flat ``{nta_code: {...}}`` map.

    A reserved ``_definitions`` sibling key documents each field for humans
    reading the file. The frontend looks up NTA codes directly, so the reserved
    key never collides with real data.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload: dict = dict(metrics)
    payload["_definitions"] = {
        "transit_access":  "Inverse-rank of median nearest-subway distance for sales in this NTA.",
        "lot_space":       "Rank of median PLUTO lot area among NTAs in the training frame.",
        "historic_stock":  f"Share of sales whose year_built_clean < {HISTORIC_YEAR_CUTOFF}.",
        "urban_intensity": "Rank of median residential unit count per lot among NTAs.",
        "school_tier":     "Within-city percentile of median sale price for the NTA's modal school district.",
        "n_sales":         f"Sales used to compute this profile. Minimum {MIN_SAMPLES} to publish.",
    }
    dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return dest


__all__ = ["build_nta_metrics", "write_nta_metrics", "MIN_SAMPLES"]

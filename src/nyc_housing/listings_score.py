"""Score listings (sale + rent) against models trained on the open-data pipeline.

For **sale listings**, we reuse the open-data hedonic model: the listings
frame is shaped to match the model's feature schema (``log_sqft``,
``building_age``, transit features, borough/NTA, etc.) and passed through the
same sklearn pipeline to get an expected price. The residual is
``log(ask) - log(expected)``: negative means the ask is below what the model
expects.

For **rental listings** we train a small parallel ``log(monthly_rent)`` model
on the listings themselves. With a few hundred rows this gives a usable but
honest signal; train R² is surfaced in the manifest so the UI can downplay it
when the model is weak.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import config, model as hedonic
from .model import HedonicResult


def _coerce_features(df: pd.DataFrame, *, default_sale_date: pd.Timestamp | None = None) -> pd.DataFrame:
    """Massage a listings frame so it matches the hedonic model's input schema."""
    out = df.copy()

    sqft = pd.to_numeric(out.get("sqft"), errors="coerce")
    sqft = sqft.where(sqft >= config.MIN_GROSS_SQFT)
    out["effective_sqft"] = sqft
    out["log_sqft"] = np.log(sqft.clip(lower=config.MIN_GROSS_SQFT))

    if default_sale_date is None:
        default_sale_date = pd.Timestamp.today().normalize()
    out["sale_date"] = default_sale_date
    out["sale_year_quarter"] = str(default_sale_date.to_period("Q"))

    # Listings don't carry year_built; impute the open-data median age so the
    # age coefficient doesn't push every prediction one way. The UI labels
    # this as model-imputed.
    out["year_built_clean"] = np.nan
    out["building_age"] = 50.0

    if "borough_code" not in out.columns:
        out["borough_code"] = pd.NA

    home_type = out.get("home_type", pd.Series(index=out.index, dtype="string"))
    letter_map = {
        "CONDO": "R", "MULTI_FAMILY": "C", "SINGLE_FAMILY": "A",
        "TOWNHOUSE": "A", "APARTMENT": "D", "MANUFACTURED": "B",
        "LOT": "V", "HOME_TYPE_UNKNOWN": "R",
    }
    out["building_class_letter"] = home_type.astype("string").map(letter_map).fillna("R")

    for col in ("nearest_subway_m", "subway_count_400m", "subway_count_800m"):
        if col not in out.columns:
            out[col] = np.nan
    # Open-data training includes PLUTO floor count; listings omit it, so we impute via medians in ``score_sale_listings``.
    if "pluto_num_floors" not in out.columns:
        out["pluto_num_floors"] = np.nan
    # New categoricals from the neighborhood-aware hedonic. ``nta_code`` comes
    # from ``enrich_listings`` already; ``school_district`` is PLUTO-derived so
    # listings do not carry it. The OneHotEncoder routes unknown levels to its
    # infrequent bucket.
    if "nta_code" not in out.columns:
        out["nta_code"] = pd.NA
    if "school_district" not in out.columns:
        out["school_district"] = pd.NA
    return out


def score_sale_listings(
    listings: pd.DataFrame,
    sales_result: HedonicResult,
) -> pd.DataFrame:
    """Attach ``expected_price`` + ``residual`` to sale listings using the sales model."""
    if listings.empty:
        return listings.assign(
            expected_price=pd.Series(dtype="float64"),
            expected_log_price=pd.Series(dtype="float64"),
            residual=pd.Series(dtype="float64"),
            price_ratio=pd.Series(dtype="float64"),
        )
    feat = _coerce_features(listings)
    X = feat[hedonic.NUMERIC_FEATURES + hedonic.CATEGORICAL_FEATURES].copy()
    for col, med in sales_result.numeric_medians.items():
        if col in X.columns:
            X[col] = pd.to_numeric(X[col], errors="coerce").fillna(med)
    for col in hedonic.CATEGORICAL_FEATURES:
        X[col] = X[col].astype("string").fillna("UNK")

    yhat_log = pd.Series(sales_result.pipeline.predict(X), index=feat.index, dtype=float)
    yhat = np.exp(yhat_log)

    out = listings.copy()
    out["expected_log_price"] = np.nan
    out["expected_price"] = np.nan
    out.loc[feat.index, "expected_log_price"] = yhat_log
    out.loc[feat.index, "expected_price"] = yhat
    price = pd.to_numeric(out["price"], errors="coerce")
    out["residual"] = np.nan
    out["price_ratio"] = np.nan
    ok = (price > 0) & out["expected_log_price"].notna()
    out.loc[ok, "residual"] = np.log(price.loc[ok].astype(float)) - out.loc[ok, "expected_log_price"].astype(float)
    out.loc[ok, "price_ratio"] = price.loc[ok].astype(float) / out.loc[ok, "expected_price"].astype(float)
    return out


def fit_rental_model(rentals: pd.DataFrame) -> tuple[HedonicResult | None, pd.DataFrame]:
    """Train a separate ``log(monthly_rent)`` hedonic model from the listings.

    Returns the fitted result (or ``None`` if there are too few usable rows)
    and a copy of ``rentals`` with residuals / expected price attached. The
    output frame mirrors the sales output columns so the web UI can render
    either with no special-casing.
    """
    bare = rentals.assign(
        expected_price=np.nan, expected_log_price=np.nan,
        residual=np.nan, price_ratio=np.nan,
    )
    if rentals.empty or rentals["price"].notna().sum() < 30:
        return None, bare

    feat = _coerce_features(rentals).copy()
    rent = pd.to_numeric(feat["price"], errors="coerce")
    mask = rent.between(500, 50_000) & feat["effective_sqft"].notna()
    feat = feat.loc[mask].copy()
    if len(feat) < 30:
        return None, bare

    feat["sale_price"] = rent.loc[mask]
    feat["log_sale_price"] = np.log(feat["sale_price"])

    result = hedonic.fit_hedonic(feat)
    scored = hedonic.attach_residuals(feat, result.residuals)
    # Map back to the listings public schema.
    scored = scored.rename(columns={"sale_price": "price"})
    # Re-attach rows that were dropped (missing sqft or out-of-range rent) with NaNs.
    full = bare.copy()
    keep = [
        "expected_price", "expected_log_price", "residual", "price_ratio",
    ]
    for col in keep:
        full[col] = np.nan
    full.loc[scored.index, keep] = scored[keep].values
    return result, full


__all__ = ["fit_rental_model", "score_sale_listings"]

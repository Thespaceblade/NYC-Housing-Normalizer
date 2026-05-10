"""Hedonic log-price model with borough x time and class fixed effects."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import Ridge
from sklearn.model_selection import KFold, cross_val_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler


NUMERIC_FEATURES = [
    "log_sqft",
    "building_age",
    "pluto_num_floors",
    "nearest_subway_m",
    "subway_count_400m",
    "subway_count_800m",
]

# Categoricals are split into two groups so the very-sparse neighborhood
# fields can use a stricter ``min_frequency`` than borough or class. Rare
# levels collapse into an "infrequent" bucket inside ``OneHotEncoder``.
CATEGORICAL_FEATURES_DENSE = [
    "borough_code",
    "building_class_letter",
    "sale_year_quarter",
]
CATEGORICAL_FEATURES_SPARSE = [
    "nta_code",
    "school_district",
]
CATEGORICAL_FEATURES = CATEGORICAL_FEATURES_DENSE + CATEGORICAL_FEATURES_SPARSE

TARGET_COL = "log_sale_price"


@dataclass
class HedonicResult:
    pipeline: Pipeline
    metrics: dict[str, float]
    coefficients: pd.DataFrame
    residuals: pd.Series
    feature_columns: list[str] = field(default_factory=list)
    numeric_medians: dict[str, float] = field(default_factory=dict)


def _select_modeling_rows(df: pd.DataFrame) -> pd.DataFrame:
    cols = NUMERIC_FEATURES + CATEGORICAL_FEATURES + [TARGET_COL]
    out = df.copy()
    for c in cols:
        if c not in out.columns:
            out[c] = np.nan
    out = out.dropna(subset=[TARGET_COL, "log_sqft"])
    return out


def _build_pipeline() -> Pipeline:
    pre = ColumnTransformer(
        transformers=[
            ("num", StandardScaler(with_mean=True), NUMERIC_FEATURES),
            ("cat_dense",
             OneHotEncoder(handle_unknown="ignore", sparse_output=False, min_frequency=20),
             CATEGORICAL_FEATURES_DENSE),
            ("cat_sparse",
             OneHotEncoder(handle_unknown="ignore", sparse_output=False, min_frequency=40),
             CATEGORICAL_FEATURES_SPARSE),
        ],
        remainder="drop",
    )
    return Pipeline([("pre", pre), ("model", Ridge(alpha=1.0, random_state=0))])


def fit_hedonic(df: pd.DataFrame) -> HedonicResult:
    """Fit the baseline hedonic model and return residuals on the training set.

    Numeric features with NaN are mean-imputed inside the pipeline by zero-filling
    after standardization (since `StandardScaler` does not impute, we substitute
    column medians beforehand here for stability).
    """
    work = _select_modeling_rows(df)

    medians = work[NUMERIC_FEATURES].median(numeric_only=True)
    work[NUMERIC_FEATURES] = work[NUMERIC_FEATURES].fillna(medians)
    # Columns that are entirely NaN (e.g. ``pluto_num_floors`` on rental listings)
    # still have NaN medians; Ridge requires finite X.
    work[NUMERIC_FEATURES] = work[NUMERIC_FEATURES].fillna(0)
    for col in CATEGORICAL_FEATURES:
        work[col] = work[col].astype("string").fillna("UNK")

    X = work[NUMERIC_FEATURES + CATEGORICAL_FEATURES]
    y = work[TARGET_COL].astype(float)

    pipe = _build_pipeline()
    pipe.fit(X, y)
    y_hat = pipe.predict(X)
    residuals = pd.Series(y - y_hat, index=work.index, name="residual")

    metrics = {
        "n_train_rows": int(len(work)),
        "r2_train": float(pipe.score(X, y)),
        "mae_log_train": float(np.mean(np.abs(residuals))),
        "rmse_log_train": float(np.sqrt(np.mean(residuals ** 2))),
    }
    if len(work) >= 5_000:
        try:
            kf = KFold(n_splits=5, shuffle=True, random_state=0)
            r2s = cross_val_score(pipe, X, y, cv=kf, scoring="r2", n_jobs=1)
            metrics["r2_cv5_mean"] = float(np.mean(r2s))
            metrics["r2_cv5_std"] = float(np.std(r2s))
        except Exception:
            pass

    coefs = _extract_coefficients(pipe)
    feature_cols = NUMERIC_FEATURES + CATEGORICAL_FEATURES
    return HedonicResult(
        pipe, metrics, coefs, residuals, feature_cols,
        numeric_medians={k: float(v) for k, v in medians.items()},
    )


def _extract_coefficients(pipe: Pipeline) -> pd.DataFrame:
    pre: ColumnTransformer = pipe.named_steps["pre"]
    model: Ridge = pipe.named_steps["model"]
    feature_names = pre.get_feature_names_out()
    coefs = pd.Series(model.coef_, index=feature_names, name="coef")
    return coefs.reset_index().rename(columns={"index": "feature"})


def attach_residuals(df: pd.DataFrame, residuals: pd.Series) -> pd.DataFrame:
    out = df.copy()
    out["residual"] = np.nan
    out.loc[residuals.index, "residual"] = residuals.values
    out["expected_log_price"] = out["log_sale_price"] - out["residual"]
    out["expected_price"] = np.exp(out["expected_log_price"])
    out["price_ratio"] = out["sale_price"] / out["expected_price"]
    return out

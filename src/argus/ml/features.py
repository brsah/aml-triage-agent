"""Per-account features for the risk model (SPEC Section 5). Label-free by construction.

Groups: transaction volume, transaction frequency, risk geography, account age, and
historical behaviour (velocity change, dormancy, counterparty spread, cash use). The same
function feeds offline training and runtime scoring, so there is no train/serve skew.
"""

from __future__ import annotations

from collections.abc import Collection

import numpy as np
import pandas as pd

from argus.domain.ledger import with_country

FEATURES = [
    "volume_total",
    "volume_in",
    "volume_out",
    "volume_max",
    "log_volume_total",
    "txn_count",
    "txns_per_active_day",
    "active_days",
    "recent_7d_vs_baseline",
    "max_gap_days",
    "high_risk_txn_share",
    "high_risk_amount",
    "foreign_txn_share",
    "account_age_days",
    "cash_in_share",
    "near_threshold_cash_count",
    "distinct_counterparties",
    "inflow_outflow_ratio",
]


def _max_gap_days(v: pd.DataFrame) -> pd.Series:
    """Longest gap between consecutive transactions of each account (0 for a single one)."""
    ordered = v[["account_id", "timestamp"]].sort_values(["account_id", "timestamp"])
    gaps = ordered["timestamp"].diff().dt.total_seconds() / 86_400
    first = ordered["account_id"].ne(ordered["account_id"].shift())
    longest: pd.Series = gaps.mask(first, 0.0).groupby(ordered["account_id"], sort=False).max()
    return longest


def _distinct(v: pd.DataFrame, column: str) -> pd.Series:
    """Number of distinct non-null values of ``column`` per account."""
    pairs = v[["account_id", column]].dropna().drop_duplicates()
    return pairs.groupby("account_id", sort=False).size()


def _aggregate(v: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame:
    """Per-account transaction features from the view with its flag columns."""
    amount, ts = v["amount"], v["timestamp"]
    week, five_weeks = as_of - pd.Timedelta(days=7), as_of - pd.Timedelta(days=35)
    v = v.assign(
        day=ts.dt.normalize(),
        amount_in=amount.where(v["direction"] == "in", 0.0),
        amount_out=amount.where(v["direction"] == "out", 0.0),
        amount_risky=amount.where(v["risky"], 0.0),
        recent=ts > week,
        prior=(ts <= week) & (ts > five_weeks),
    )
    g = v.groupby("account_id", sort=False)
    total, count = g["amount"].sum(), g.size().astype(float)
    inflow, outflow = g["amount_in"].sum(), g["amount_out"].sum()
    days = _distinct(v, "day").reindex(total.index).astype(float)
    return pd.DataFrame(
        {
            "volume_total": total,
            "volume_in": inflow,
            "volume_out": outflow,
            "volume_max": g["amount"].max(),
            "log_volume_total": np.log1p(total),
            "txn_count": count,
            "txns_per_active_day": count / days.clip(lower=1),
            "active_days": days,
            "recent_7d_vs_baseline": g["recent"].sum() / (g["prior"].sum() / 4.0).clip(lower=1.0),
            "max_gap_days": _max_gap_days(v),
            "high_risk_txn_share": g["risky"].mean(),
            "high_risk_amount": g["amount_risky"].sum(),
            "foreign_txn_share": g["foreign"].mean(),
            "cash_in_share": g["cash_in"].mean(),
            "near_threshold_cash_count": g["near"].sum().astype(float),
            "distinct_counterparties": _distinct(v, "counterparty"),
            "inflow_outflow_ratio": inflow / outflow.clip(lower=1.0),
        }
    )


def build_features(
    view: pd.DataFrame,
    accounts: pd.DataFrame,
    high_risk_countries: Collection[str],
    reporting_threshold: float = 10_000.0,
    home_country: str = "US",
) -> pd.DataFrame:
    """One row per account in ``accounts`` (index ``account_id``), columns ``FEATURES``.

    ``view`` is the account view; ``accounts`` needs ``account_id`` and may carry
    ``opened_at``. Accounts without transactions get zeros (and their age).
    """
    v = with_country(view).copy()
    v["timestamp"] = pd.to_datetime(v["timestamp"])
    as_of = v["timestamp"].max() if not v.empty else pd.Timestamp.now()
    risky = {c.upper() for c in high_risk_countries}
    v["risky"] = v["country"].str.upper().isin(risky)
    v["foreign"] = v["country"].str.upper() != home_country.upper()
    v["cash_in"] = (v["channel"] == "cash") & (v["direction"] == "in")
    v["near"] = (
        v["cash_in"]
        & (v["amount"] >= 0.9 * reporting_threshold)
        & (v["amount"] < reporting_threshold)
    )
    v["amount"] = v["amount"].astype(float)
    feats = _aggregate(v, as_of) if not v.empty else pd.DataFrame()
    ids = pd.Index(accounts["account_id"].astype(str), name="account_id")
    feats = feats.reindex(ids).fillna(0.0) if not feats.empty else pd.DataFrame(index=ids)
    if "opened_at" in accounts:
        opened = pd.to_datetime(accounts.set_index("account_id")["opened_at"]).reindex(ids)
        if getattr(opened.dt, "tz", None) is not None:
            opened = opened.dt.tz_convert("UTC").dt.tz_localize(None)
        feats["account_age_days"] = ((as_of - opened).dt.days).fillna(0).clip(lower=0)
    else:
        feats["account_age_days"] = 0.0
    for col in FEATURES:
        if col not in feats:
            feats[col] = 0.0
    return feats[FEATURES].astype(float)

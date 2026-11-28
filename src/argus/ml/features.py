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


def _gap_days(ts: pd.Series) -> float:
    if len(ts) < 2:
        return 0.0
    return float(ts.sort_values().diff().dt.total_seconds().max() / 86_400)


def _velocity(ts: pd.Series, as_of: pd.Timestamp) -> float:
    recent = int((ts > as_of - pd.Timedelta(days=7)).sum())
    prior = int(((ts <= as_of - pd.Timedelta(days=7)) & (ts > as_of - pd.Timedelta(days=35))).sum())
    return recent / max(prior / 4.0, 1.0)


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
    rows = []
    for acc, g in v.groupby("account_id", sort=False):
        amt = g["amount"].astype(float)
        inflow = float(amt[g["direction"] == "in"].sum())
        outflow = float(amt[g["direction"] == "out"].sum())
        days = int(g["timestamp"].dt.date.nunique())
        rows.append(
            {
                "account_id": acc,
                "volume_total": float(amt.sum()),
                "volume_in": inflow,
                "volume_out": outflow,
                "volume_max": float(amt.max()),
                "log_volume_total": float(np.log1p(amt.sum())),
                "txn_count": float(len(g)),
                "txns_per_active_day": len(g) / max(days, 1),
                "active_days": float(days),
                "recent_7d_vs_baseline": _velocity(g["timestamp"], as_of),
                "max_gap_days": _gap_days(g["timestamp"]),
                "high_risk_txn_share": float(g["risky"].mean()),
                "high_risk_amount": float(amt[g["risky"]].sum()),
                "foreign_txn_share": float(g["foreign"].mean()),
                "cash_in_share": float(g["cash_in"].mean()),
                "near_threshold_cash_count": float(g["near"].sum()),
                "distinct_counterparties": float(g["counterparty"].nunique()),
                "inflow_outflow_ratio": inflow / max(outflow, 1.0),
            }
        )
    feats = pd.DataFrame(rows).set_index("account_id") if rows else pd.DataFrame()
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

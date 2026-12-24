"""Relative risk features (experiment only; the runtime scorer does not use them).

The live features are absolute amounts and counts, so a model learns the scale of its training
data. These describe an account relative to its peers (percentile within the same population
and period), to itself (ratios), and to its own history (busiest week vs. average week).
Label-free by construction. Account age is left out: the public datasets have no usable dates.
"""

from __future__ import annotations

import pandas as pd

RANKED = [
    "volume_total",
    "volume_in",
    "volume_out",
    "volume_max",
    "txn_count",
    "txns_per_active_day",
    "active_days",
    "max_gap_days",
    "high_risk_amount",
    "distinct_counterparties",
    "near_threshold_cash_count",
]
SHARES = ["high_risk_txn_share", "foreign_txn_share", "cash_in_share", "recent_7d_vs_baseline"]
HISTORY = ["burst_volume", "burst_count"]
RELATIVE = [
    *(f"{name}_pct" for name in RANKED),
    *SHARES,
    *HISTORY,
    "inflow_share",
    "largest_txn_share",
    "counterparties_per_txn",
]


def history(view: pd.DataFrame) -> pd.DataFrame:
    """Busiest week divided by the average week of the period, by amount and by count."""
    day = (view["timestamp"] - view["timestamp"].min().normalize()).dt.days
    week = day // 7
    weeks = float(day.max() + 1) / 7
    ids = view["account_id"].astype(str)
    weekly = view["amount"].astype(float).groupby([ids, week]).agg(["sum", "size"])
    per_account = weekly.groupby(level=0)
    burst = per_account.max() * weeks / per_account.sum()
    return burst.set_axis(HISTORY, axis=1)


def relative_features(feats: pd.DataFrame, population: pd.Series) -> pd.DataFrame:
    """``RELATIVE`` columns from absolute features plus ``HISTORY``.

    ``population`` says which rows are peers: accounts of one dataset in one period. Rows are
    matched by position, because an account appears once per period.
    """
    x = feats.reset_index(drop=True)
    total = x["volume_total"].clip(lower=1.0)
    ranks = x[RANKED].groupby(population.to_numpy()).rank(pct=True).add_suffix("_pct")
    ratios = x[[*SHARES, *HISTORY]].fillna(0.0)
    out = pd.concat([ranks, ratios], axis=1).assign(
        inflow_share=x["volume_in"] / total,
        largest_txn_share=x["volume_max"] / total,
        counterparties_per_txn=x["distinct_counterparties"] / x["txn_count"].clip(lower=1),
    )
    return out[RELATIVE].set_index(feats.index)

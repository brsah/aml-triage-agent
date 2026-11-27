"""Deterministic AML rules. Only rules create alerts; the LLM never does."""

from __future__ import annotations

import hashlib
from collections import defaultdict

import numpy as np
import pandas as pd

from argus.config import Settings
from argus.domain.ledger import with_country
from argus.domain.models import Alert, RuleHit, Severity


def _by_account(df: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]:
    """Group rows by account, each group sorted by (timestamp, txn_id)."""
    ordered = df.sort_values(["account_id", "timestamp", "txn_id"])
    return [(str(acc), g) for acc, g in ordered.groupby("account_id", sort=True)]


def _window_end(ts: np.ndarray, i: int, window: np.timedelta64) -> int:
    """Index one past the last timestamp within ``window`` of ``ts[i]``."""
    return int(np.searchsorted(ts, ts[i] + window, side="right"))


def structuring(df: pd.DataFrame, s: Settings) -> list[RuleHit]:
    """>= N cash deposits in [band*T, T) within W days whose sum exceeds T."""
    lo, hi = s.structuring_band * s.structuring_threshold, s.structuring_threshold
    mask = (df["channel"] == "cash") & (df["direction"] == "in")
    cand = df[mask & (df["amount"] >= lo) & (df["amount"] < hi)]
    window = np.timedelta64(s.structuring_window_days, "D")
    hits = []
    for acc, g in _by_account(cand):
        ts, amounts = g["timestamp"].to_numpy(), g["amount"].to_numpy()
        flagged: set[int] = set()
        for i in range(len(g)):
            j = _window_end(ts, i, window)
            if j - i >= s.structuring_min_count and amounts[i:j].sum() > hi:
                flagged.update(range(i, j))
        if flagged:
            rows = g.iloc[sorted(flagged)]
            total = float(rows["amount"].sum())
            hits.append(
                RuleHit(
                    rule_id="structuring",
                    account_id=acc,
                    txn_ids=list(rows["txn_id"]),
                    total_amount=round(total, 2),
                    explanation=(
                        f"{len(rows)} cash deposits between {lo:,.0f} and {hi:,.0f} within "
                        f"{s.structuring_window_days} days, totalling {total:,.2f} "
                        f"(reporting threshold {hi:,.0f})."
                    ),
                )
            )
    return hits


def rapid_pass_through(df: pd.DataFrame, s: Settings) -> list[RuleHit]:
    """Inflow >= min amount followed by outflows >= ratio * inflow within H hours."""
    window = np.timedelta64(s.passthrough_hours, "h")
    hits = []
    for acc, g in _by_account(df):
        outs = g[g["direction"] == "out"]
        out_ts, out_amt = outs["timestamp"].to_numpy(), outs["amount"].to_numpy()
        ins = g[(g["direction"] == "in") & (g["amount"] >= s.passthrough_min_amount)]
        flagged: list[str] = []
        events: list[str] = []
        total_in = 0.0
        for _, row in ins.iterrows():
            t = np.datetime64(row["timestamp"])
            sel = (out_ts > t) & (out_ts <= t + window)
            sent = float(out_amt[sel].sum())
            if sent >= s.passthrough_ratio * row["amount"]:
                flagged += [row["txn_id"], *outs["txn_id"].to_numpy()[sel]]
                total_in += float(row["amount"])
                events.append(
                    f"inflow {row['amount']:,.2f} then {sent:,.2f} "
                    f"({sent / row['amount']:.0%}) sent out within {s.passthrough_hours} hours"
                )
        if flagged:
            hits.append(
                RuleHit(
                    rule_id="rapid_pass_through",
                    account_id=acc,
                    txn_ids=list(dict.fromkeys(str(t) for t in flagged)),
                    total_amount=round(total_in, 2),
                    explanation="Rapid pass-through: " + "; ".join(events[:3]) + ".",
                )
            )
    return hits


def fan_in(df: pd.DataFrame, s: Settings) -> list[RuleHit]:
    """>= K distinct senders into one account within W days."""
    window = np.timedelta64(s.fanin_window_days, "D")
    hits = []
    for acc, g in _by_account(df[df["direction"] == "in"]):
        ts, cps = g["timestamp"].to_numpy(), g["counterparty"].to_numpy()
        flagged: set[int] = set()
        max_senders = 0
        for i in range(len(g)):
            j = _window_end(ts, i, window)
            n = len(set(cps[i:j]))
            if n >= s.fanin_min_senders:
                flagged.update(range(i, j))
                max_senders = max(max_senders, n)
        if flagged:
            rows = g.iloc[sorted(flagged)]
            total = float(rows["amount"].sum())
            hits.append(
                RuleHit(
                    rule_id="fan_in",
                    account_id=acc,
                    txn_ids=list(rows["txn_id"]),
                    total_amount=round(total, 2),
                    explanation=(
                        f"Up to {max_senders} distinct senders within {s.fanin_window_days} days "
                        f"({len(rows)} inflows totalling {total:,.2f})."
                    ),
                )
            )
    return hits


def high_risk_geography(df: pd.DataFrame, s: Settings) -> list[RuleHit]:
    """Any transaction with a counterparty in a configured high-risk country."""
    risky = {c.upper() for c in s.high_risk_countries}
    view = with_country(df)
    cand = view[view["country"].str.upper().isin(risky) & (view["amount"] >= s.geo_min_amount)]
    hits = []
    for acc, g in _by_account(cand):
        total = float(g["amount"].sum())
        countries = ", ".join(sorted(set(g["country"].str.upper())))
        hits.append(
            RuleHit(
                rule_id="high_risk_geography",
                account_id=acc,
                txn_ids=list(g["txn_id"]),
                total_amount=round(total, 2),
                explanation=(
                    f"{len(g)} transactions totalling {total:,.2f} with counterparties in "
                    f"high-risk jurisdictions ({countries})."
                ),
            )
        )
    return hits


def abnormal_velocity(df: pd.DataFrame, s: Settings) -> list[RuleHit]:
    """Transactions in a W-day window >= multiplier x the account's own baseline rate."""
    w, b = s.velocity_window_days, s.velocity_baseline_days
    hits = []
    for acc, g in _by_account(df):
        days = g["timestamp"].dt.floor("D")
        counts = days.value_counts().sort_index()
        if counts.empty:
            continue
        daily = counts.reindex(pd.date_range(counts.index[0], counts.index[-1]), fill_value=0)
        best: tuple[float, pd.Timestamp, int, float] | None = None
        for end in range(w + b - 1, len(daily)):
            window = int(daily.iloc[end - w + 1 : end + 1].sum())
            baseline = float(daily.iloc[end - w - b + 1 : end - w + 1].sum()) * w / b
            ratio = window / max(baseline, 1.0)
            qualifies = window >= s.velocity_min_txns and ratio >= s.velocity_multiplier
            if qualifies and (best is None or ratio > best[0]):
                best = (ratio, daily.index[end], window, baseline)
        if best is None:
            continue
        ratio, end_day, window, baseline = best
        start_day = end_day - pd.Timedelta(days=w - 1)
        rows = g[(days >= start_day) & (days <= end_day)]
        total = float(rows["amount"].sum())
        hits.append(
            RuleHit(
                rule_id="abnormal_velocity",
                account_id=acc,
                txn_ids=list(rows["txn_id"]),
                total_amount=round(total, 2),
                explanation=(
                    f"{window} transactions in {w} days ending {end_day:%Y-%m-%d} versus a "
                    f"baseline of {baseline:.1f} per {w} days ({ratio:.1f}x), "
                    f"totalling {total:,.2f}."
                ),
            )
        )
    return hits


def dormant_account(df: pd.DataFrame, s: Settings) -> list[RuleHit]:
    """A gap of >= D days without activity, then >= min amount moved within R days."""
    gap = np.timedelta64(s.dormant_days, "D")
    react = np.timedelta64(s.dormant_reactivation_days, "D")
    hits = []
    for acc, g in _by_account(df):
        ts = g["timestamp"].to_numpy()
        for i in range(1, len(g)):
            if ts[i] - ts[i - 1] < gap:
                continue
            j = int(np.searchsorted(ts, ts[i] + react, side="right"))
            rows = g.iloc[i:j]
            total = float(rows["amount"].sum())
            if total < s.dormant_min_amount:
                continue
            idle = int((ts[i] - ts[i - 1]) / np.timedelta64(1, "D"))
            hits.append(
                RuleHit(
                    rule_id="dormant_account",
                    account_id=acc,
                    txn_ids=list(rows["txn_id"]),
                    total_amount=round(total, 2),
                    explanation=(
                        f"No transactions for {idle} days, then {len(rows)} transactions "
                        f"totalling {total:,.2f} within {s.dormant_reactivation_days} days."
                    ),
                )
            )
            break
    return hits


RULES = (
    structuring,
    rapid_pass_through,
    fan_in,
    high_risk_geography,
    abnormal_velocity,
    dormant_account,
)
RULE_IDS = tuple(r.__name__ for r in RULES)


def _alert_id(account_id: str, hits: list[RuleHit]) -> str:
    """Stable id from account, rules, and flagged transactions."""
    key = account_id + "|" + ",".join(sorted(h.rule_id for h in hits))
    key += "|" + ",".join(sorted(t for h in hits for t in h.txn_ids))
    return "AL-" + hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:10]


def severity(n_rules: int, total_amount: float, s: Settings) -> Severity:
    """high if >= 2 rules or total >= high threshold; medium if total >= medium threshold."""
    if n_rules >= 2 or total_amount >= s.severity_high_amount:
        return "high"
    return "medium" if total_amount >= s.severity_medium_amount else "low"


def generate_alerts(df: pd.DataFrame, s: Settings) -> list[Alert]:
    """Run all rules and merge hits into one alert per account, highest priority first.

    priority = number of rules hit x total flagged amount (sum of hit totals).
    """
    grouped: dict[str, list[RuleHit]] = defaultdict(list)
    for rule in RULES:
        for hit in rule(df, s):
            grouped[hit.account_id].append(hit)
    alerts = []
    for acc, hits in grouped.items():
        total = round(sum(h.total_amount for h in hits), 2)
        rule_ids = sorted({h.rule_id for h in hits})
        alerts.append(
            Alert(
                alert_id=_alert_id(acc, hits),
                account_id=acc,
                rule_ids=rule_ids,
                hits=sorted(hits, key=lambda h: h.rule_id),
                total_amount=total,
                priority=round(len(rule_ids) * total, 2),
                severity=severity(len(rule_ids), total, s),
            )
        )
    return sorted(alerts, key=lambda a: (-a.priority, a.alert_id))

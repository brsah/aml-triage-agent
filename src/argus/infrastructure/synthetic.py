"""Seeded synthetic transaction generator with planted AML patterns.

Labels are returned in a separate frame and saved to a separate file; only ``eval/``
reads them. The transactions table never carries a label column.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from argus.domain.ledger import ACCOUNT_VIEW_COLUMNS

SUSPICIOUS_PATTERNS = (
    "structuring",
    "rapid_pass_through",
    "fan_in",
    "high_risk_geography",
    "abnormal_velocity",
    "dormant_account",
)
BENIGN_PATTERNS = ("benign_payroll", "benign_merchant", "benign_cash_business")
START = datetime(2026, 1, 1)
TXN_COLUMNS = ACCOUNT_VIEW_COLUMNS

FIRST = ["Maria", "Wei", "Aisha", "John", "Priya", "Carlos", "Fatima", "Olga", "Kwame", "Yuki"]
FIRST += ["Ahmed", "Emily", "Raj", "Sofia", "Dmitri", "Chen", "Grace", "Luis", "Amara", "Hans"]
LAST = ["Garcia", "Zhang", "Khan", "Smith", "Patel", "Silva", "Hassan", "Ivanova", "Mensah"]
LAST += ["Tanaka", "Ali", "Brown", "Sharma", "Rossi", "Petrov", "Li", "Okafor", "Lopez", "Muller"]
OCCUPATIONS = ["engineer", "teacher", "nurse", "retail worker", "accountant", "driver"]
OCCUPATIONS += ["student", "small business owner", "consultant", "retired", "chef", "farmer"]
HIGH_RISK = ["IR", "KP", "SY", "CU", "MM"]
MERCHANTS = ["GROCER", "FUEL-STOP", "CAFE", "PHARMACY", "BOOKSHOP", "TRANSIT", "ONLINE-RETAIL"]


@dataclass
class GeneratedData:
    """Generator output. ``labels`` must only be consumed by ``eval/``."""

    transactions: pd.DataFrame
    accounts: pd.DataFrame
    labels: pd.DataFrame


class _Builder:
    """Accumulates transaction rows for one generation run."""

    def __init__(self, rng: np.random.Generator, days: int) -> None:
        self.rng = rng
        self.days = days
        self.rows: list[dict[str, Any]] = []

    def add(
        self,
        acc: str,
        t: datetime,
        direction: str,
        amount: float,
        channel: str,
        cp: str,
        memo: str,
        country: str = "US",
    ) -> None:
        self.rows.append(
            {
                "timestamp": t,
                "account_id": acc,
                "counterparty": cp,
                "direction": direction,
                "amount": round(float(amount), 2),
                "channel": channel,
                "memo": memo,
                "country": country,
            }
        )

    def at(self, day: float, hour: float | None = None) -> datetime:
        """Timestamp at ``day`` (fractional) plus an optional hour, minute-rounded."""
        h = float(self.rng.uniform(8, 20)) if hour is None else hour
        return START + timedelta(minutes=round((day * 24 + h) * 60))

    def uniform(self, lo: float, hi: float) -> float:
        return float(self.rng.uniform(lo, hi))

    def start_day(self, span: float) -> float:
        """Random start day leaving ``span`` days before the end (clamped for short runs)."""
        return self.uniform(0, max(1.0, self.days - span))


def _normal_activity(b: _Builder, acc: str) -> None:
    """Salary, rent, bills, card spend, and small peer transfers."""
    salary, pay_day = b.uniform(2_000, 8_000), int(b.rng.integers(0, 28))
    employer = f"EMPLOYER-{int(b.rng.integers(1, 60)):03d}"
    for day in range(pay_day, b.days, 30):
        b.add(acc, b.at(day, 9), "in", salary, "ach", employer, "salary")
        b.add(acc, b.at(day + 1), "out", b.uniform(800, 2_500), "ach", "LANDLORD", "rent")
        b.add(acc, b.at(day + 3), "out", b.uniform(50, 300), "ach", "UTILITY-CO", "utilities")
    for day in range(b.days):
        for _ in range(int(b.rng.poisson(0.8))):
            cp = str(b.rng.choice(MERCHANTS))
            b.add(acc, b.at(day), "out", b.uniform(5, 150), "card", cp, "")
        if b.rng.random() < 0.05:
            cp = f"P2P-{int(b.rng.integers(1, 5000)):05d}"
            b.add(acc, b.at(day), "in", b.uniform(20, 1_500), "p2p", cp, "thanks")
        if b.rng.random() < 0.05:
            cp = f"P2P-{int(b.rng.integers(1, 5000)):05d}"
            b.add(acc, b.at(day), "out", b.uniform(20, 1_500), "p2p", cp, "split bill")


def _structuring(b: _Builder, acc: str, evasive: bool) -> None:
    """4-8 cash deposits just below 10,000 within 5 days (evasive: spread over ~2 weeks)."""
    n = 4 if evasive else int(b.rng.integers(4, 9))
    start = b.start_day(15)
    step = 3.5 if evasive else 4.5 / n
    for i in range(n):
        amount = round(b.uniform(9_000, 9_990), -1)
        b.add(acc, b.at(start + i * step), "in", amount, "cash", "CASH", "cash deposit")


def _pass_through(b: _Builder, acc: str, evasive: bool) -> None:
    """Large wire in, then >=90% wired out within 24h (evasive: 75-85% or after ~40h)."""
    inflow, start = b.uniform(30_000, 150_000), b.start_day(3)
    t_in = b.at(start)
    b.add(acc, t_in, "in", inflow, "wire", f"EXT-{int(b.rng.integers(1, 999)):03d}", "invoice")
    frac = b.uniform(0.75, 0.85) if evasive else b.uniform(0.92, 0.99)
    n_out = int(b.rng.integers(1, 5))
    parts = b.rng.dirichlet(np.ones(n_out)) * inflow * frac
    for part in parts:
        delay = b.uniform(36, 48) if evasive and b.rng.random() < 0.5 else b.uniform(1, 20)
        cp = f"EXT-{int(b.rng.integers(1, 999)):03d}"
        b.add(acc, t_in + timedelta(hours=delay), "out", part, "wire", cp, "consulting")


def _fan_in(b: _Builder, acc: str, evasive: bool) -> None:
    """>=10 distinct senders within 7 days (evasive: 7-9 senders)."""
    n = int(b.rng.integers(7, 10)) if evasive else int(b.rng.integers(10, 17))
    start = b.start_day(7)
    senders = b.rng.choice(np.arange(5000, 9999), size=n, replace=False)
    for s in senders:
        t = b.at(start + b.uniform(0, 6))
        b.add(acc, t, "in", b.uniform(200, 3_000), "p2p", f"P2P-{int(s):05d}", "gift")


def _payroll(b: _Builder, acc: str) -> None:
    """Benign: monthly funding wire, then salaries to ~15-25 employees within hours."""
    n_emp = int(b.rng.integers(15, 26))
    pays = [b.uniform(1_500, 4_000) for _ in range(n_emp)]
    for day in range(int(b.rng.integers(0, 10)), b.days, 30):
        t = b.at(day, 8)
        b.add(acc, t, "in", sum(pays) / 0.97, "wire", "CORP-FUNDING", "payroll funding")
        for i, pay in enumerate(pays):
            b.add(acc, t + timedelta(minutes=30 + i), "out", pay, "ach", f"EMP-{i:03d}", "payroll")


def _merchant(b: _Builder, acc: str) -> None:
    """Benign: many small customer payments from distinct payers (fan-in look-alike)."""
    for day in range(b.days):
        for _ in range(int(b.rng.integers(1, 4))):
            cp = f"CUST-{int(b.rng.integers(1, 99_999)):05d}"
            b.add(acc, b.at(day), "in", b.uniform(15, 400), "p2p", cp, "order payment")


def _cash_business(b: _Builder, acc: str) -> None:
    """Benign: frequent cash deposits of varied size (structuring look-alike)."""
    for day in range(b.days):
        if b.rng.random() < 0.5:
            b.add(acc, b.at(day, 18), "in", b.uniform(1_500, 9_800), "cash", "CASH", "takings")


def _geography(b: _Builder, acc: str, evasive: bool) -> None:
    """2-3 wires to/from a high-risk jurisdiction (evasive: routed via an unlisted country)."""
    start = b.start_day(10)
    for i in range(int(b.rng.integers(2, 4))):
        country = "TR" if evasive else str(b.rng.choice(HIGH_RISK))
        direction = "out" if i % 2 == 0 else "in"
        cp = f"INTL-{int(b.rng.integers(1, 999)):03d}"
        amount = b.uniform(3_000, 20_000)
        b.add(acc, b.at(start + i * 2), direction, amount, "wire", cp, "trade", country)


def _velocity(b: _Builder, acc: str, evasive: bool) -> None:
    """Burst of ~40 small transfers in 5 days after a quiet baseline (evasive: ~18)."""
    n = 18 if evasive else int(b.rng.integers(35, 50))
    start = max(b.days - 6.0, 0.0) if b.days < 35 else b.uniform(30, b.days - 6)
    for _ in range(n):
        cp = f"P2P-{int(b.rng.integers(1, 5000)):05d}"
        direction = "out" if b.rng.random() < 0.6 else "in"
        b.add(acc, b.at(start + b.uniform(0, 5)), direction, b.uniform(50, 900), "p2p", cp, "")


def _dormant(b: _Builder, acc: str, evasive: bool) -> None:
    """Remove ~35 days of activity, then move 8k-30k within 3 days (evasive: 25-day gap)."""
    gap = 25.0 if evasive else 35.0
    start = b.uniform(2, max(3.0, b.days - gap - 5))
    lo, hi = START + timedelta(days=start), START + timedelta(days=start + gap)
    b.rows = [r for r in b.rows if not (r["account_id"] == acc and lo <= r["timestamp"] < hi)]
    total = b.uniform(8_000, 30_000)
    cp = f"EXT-{int(b.rng.integers(1, 999)):03d}"
    b.add(acc, b.at(start + gap + 0.5), "in", total, "wire", cp, "transfer")
    for k in range(int(b.rng.integers(2, 4))):
        out_cp = f"EXT-{int(b.rng.integers(1, 999)):03d}"
        b.add(acc, b.at(start + gap + 1 + k * 0.7), "out", total * 0.3, "wire", out_cp, "")


PLANTERS = {"structuring": _structuring, "rapid_pass_through": _pass_through, "fan_in": _fan_in}
PLANTERS |= {"high_risk_geography": _geography, "abnormal_velocity": _velocity}
PLANTERS |= {"dormant_account": _dormant}
BENIGN = {"benign_payroll": _payroll, "benign_merchant": _merchant}
BENIGN |= {"benign_cash_business": _cash_business}


def _assign_patterns(rng: np.random.Generator, accounts: list[str]) -> list[tuple[str, str, bool]]:
    """Pick ~6% suspicious accounts (1 in 4 evasive) and ~3% benign look-alikes."""
    n_each = max(2, round(len(accounts) * 0.06 / len(SUSPICIOUS_PATTERNS)))
    n_benign = max(1, round(len(accounts) * 0.03 / 3))
    pool = list(rng.permutation(accounts))
    out: list[tuple[str, str, bool]] = []
    for pattern in SUSPICIOUS_PATTERNS:
        out += [(str(pool.pop()), pattern, i % 4 == 3) for i in range(n_each)]
    for pattern in BENIGN_PATTERNS:
        out += [(str(pool.pop()), pattern, False) for _ in range(n_benign)]
    return out


def _profiles(rng: np.random.Generator, ids: list[str], names: list[str]) -> pd.DataFrame:
    """Customer profile per account (one customer per account). A separate RNG stream keeps
    the transaction stream identical to v1 for the same seed."""
    opened = [START - timedelta(days=int(d)) for d in rng.integers(30, 3650, size=len(ids))]
    return pd.DataFrame(
        {
            "account_id": ids,
            "customer_id": [f"C{a[3:]}" for a in ids],
            "customer_name": names,
            "country": "US",
            "occupation": [str(rng.choice(OCCUPATIONS)) for _ in ids],
            "opened_at": pd.to_datetime(opened),
        }
    )


def generate(n_accounts: int = 500, days: int = 60, seed: int = 42) -> GeneratedData:
    """Generate transactions, accounts, and (separate) labels deterministically from ``seed``."""
    rng = np.random.default_rng(seed)
    b = _Builder(rng, days)
    ids = [f"ACC{i:05d}" for i in range(1, n_accounts + 1)]
    names = [f"{rng.choice(FIRST)} {rng.choice(LAST)}" for _ in ids]
    for acc in ids:
        _normal_activity(b, acc)
    planted = _assign_patterns(rng, ids)
    for acc, pattern, evasive in planted:
        if pattern in PLANTERS:
            PLANTERS[pattern](b, acc, evasive)
        else:
            BENIGN[pattern](b, acc)

    tx = pd.DataFrame.from_records(b.rows)
    tx = tx.sort_values(["timestamp", "account_id", "direction", "amount", "counterparty"])
    tx = tx.reset_index(drop=True)
    tx.insert(0, "txn_id", [f"T{i:07d}" for i in range(1, len(tx) + 1)])
    tx["timestamp"] = pd.to_datetime(tx["timestamp"])
    accounts = _profiles(np.random.default_rng(seed + 1), ids, names)
    labels = pd.DataFrame(planted, columns=["account_id", "pattern", "evasive"])
    return GeneratedData(tx[TXN_COLUMNS], accounts, labels)


def save_labels(data: GeneratedData, out_dir: Path) -> None:
    """Write ground-truth labels for ``eval/`` and ``ml/train.py`` only (never the database)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data.labels.to_parquet(out_dir / "labels.parquet", index=False)


def save(data: GeneratedData, out_dir: Path) -> None:
    """Write transactions, accounts, and labels as separate parquet files (offline use)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data.transactions.to_parquet(out_dir / "transactions.parquet", index=False)
    data.accounts.to_parquet(out_dir / "accounts.parquet", index=False)
    save_labels(data, out_dir)


def load_transactions(data_dir: Path) -> pd.DataFrame:
    """Load the transactions table (never contains labels)."""
    return pd.read_parquet(data_dir / "transactions.parquet")


def load_accounts(data_dir: Path) -> pd.DataFrame:
    """Load account metadata (id, customer id/name, country, occupation, opened_at)."""
    return pd.read_parquet(data_dir / "accounts.parquet")

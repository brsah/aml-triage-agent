"""Load the public CHASE-AML dataset as a label-free account view, for testing only.

CHASE-AML (https://zenodo.org/records/24242392, CC BY 4.0) is synthetic and comes from a
different generator than Tide and Argus' own data. No saved model is trained on it; only the
throw-away models of the relative-feature experiment are. The loader never names the label
column; ``ml/train.py`` asks for it through ``extra``.

The file has 33M rows (4 GB uncompressed). It is streamed in chunks and only a hash-chosen
sample of accounts is kept. Each sampled account keeps *all* its transactions in the period,
so its features are exact.
"""

from __future__ import annotations

import hashlib
import urllib.request
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pandas as pd

RECORD = "https://zenodo.org/api/records/24242392/files"
TRANSACTIONS = "chase_aml_transactions_core.csv.gz"
SHA256 = "acf29f4cfa8fef96e3372f0ba1edb188f13cee321a5bf00ce77b147e369130a7"
HOME = "GB"
CASH = "CASH"
UK_CITIES: tuple[str, ...] = ("Belfast", "Birmingham", "Bristol", "Cardiff", "Edinburgh", "Glasgow")
UK_CITIES += ("Leeds", "Liverpool", "London", "Manchester")
# High-risk locations named by the authors of SAML-D, whose schema CHASE-AML follows. Not
# derived from CHASE-AML labels.
HIGH_RISK = ("MEXICO", "MOROCCO", "TURKEY", "UNITED ARAB EMIRATES")
COLUMNS = ["Date", "Time", "Sender_account", "Receiver_account", "Amount", "Payment_type"]
COLUMNS += ["Sender_bank_location", "Receiver_bank_location"]


def download(directory: Path) -> None:
    """Fetch the core transaction file from Zenodo if missing (0.9 GB) and verify it."""
    target = directory / TRANSACTIONS
    if target.exists():
        return
    directory.mkdir(parents=True, exist_ok=True)
    part = directory / f"{TRANSACTIONS}.part"
    urllib.request.urlretrieve(f"{RECORD}/{TRANSACTIONS}/content", part)
    with part.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    if digest != SHA256:
        raise ValueError(f"checksum mismatch; delete {part} and retry")
    part.replace(target)


def sampled(accounts: pd.Series, share: float) -> pd.Series:
    """True for a stable, hash-chosen ``share`` of account ids."""
    hashes = pd.util.hash_array(accounts.to_numpy(dtype=object), categorize=True)
    return pd.Series(hashes % 10_000 < share * 10_000, index=accounts.index)


def _side(rows: pd.DataFrame, direction: str, extra: Sequence[str]) -> pd.DataFrame:
    """One direction of the account view for already selected rows."""
    me, other = ("Receiver", "Sender") if direction == "in" else ("Sender", "Receiver")
    cash = rows["Payment_type"] == "cash"
    place = rows[f"{other}_bank_location"]
    return pd.DataFrame(
        {
            "timestamp": rows["timestamp"],
            "account_id": rows[f"{me}_account"],
            "counterparty": rows[f"{other}_account"].mask(cash, CASH),
            "direction": direction,
            "amount": rows["Amount"].astype(float),
            "channel": np.where(cash, "cash", "wire"),
            "country": place.mask(place.isin(UK_CITIES), HOME),
            **{name: rows[name] for name in extra},
        }
    )


def account_view(
    directory: Path,
    days: int = 60,
    share: float = 0.05,
    extra: Sequence[str] = (),
    chunk_rows: int = 1_000_000,
) -> pd.DataFrame:
    """Account view of the first ``days`` days for a sample of accounts.

    ``extra`` names further source columns to carry along. A cash payment is a cash inflow of
    the receiver and a cash outflow of the sender, with the counterparty recorded as ``CASH``.
    """
    chunks = pd.read_csv(directory / TRANSACTIONS, usecols=[*COLUMNS, *extra], chunksize=chunk_rows)
    parts: list[pd.DataFrame] = []
    end: pd.Timestamp | None = None
    for chunk in chunks:
        start = pd.Timestamp(str(chunk["Date"].iloc[0]))
        end = end or start + pd.Timedelta(days=days)
        if start >= end:
            break  # the file is ordered by time
        for column, direction in (("Receiver_account", "in"), ("Sender_account", "out")):
            rows = chunk[sampled(chunk[column], share)]
            stamp = pd.to_datetime(rows["Date"] + " " + rows["Time"])
            rows = rows.assign(timestamp=stamp)[stamp < end]
            parts.append(_side(rows, direction, extra))
    return pd.concat(parts, ignore_index=True)

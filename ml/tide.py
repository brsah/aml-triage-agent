"""Load the public Tide AML dataset (HI variant) as label-free account views.

Tide (https://zenodo.org/records/20591329, CC BY 4.0) is synthetic. This module only downloads
and parses it; ``is_fraudulent`` is never read here (``ml/train.py`` reads labels).

Choices that matter for a fair model:

* Amounts are used as they are: medians are the same in every currency (JPY, EUR, VUV, ...), so
  the dataset already uses one common unit and an FX conversion would distort it.
* Suspicious deposits name an *individual* as the source while normal ones name an *account*.
  That is an artefact which reveals the label, so every deposit/withdrawal gets the same
  counterparty (``CASH``) and no foreign country.
* Entity attributes such as ``risk_score`` drive Tide's own fraud selection and are not loaded.
* Personal cash wallets are not bank accounts and are not scored.
"""

from __future__ import annotations

import hashlib
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

RECORD = "https://zenodo.org/api/records/20591329/files"
NODES = "generated_nodes_HI.csv"
TRANSACTIONS = "generated_transactions_HI.csv"
OWNERSHIP = "ownership_HI.csv"
EDGES = "generated_edges_HI.csv"
MD5 = {
    NODES: "baedb64c4939f463d8d4c99520eb3abe",
    TRANSACTIONS: "39c12784ec8f8d0c15779c92c93a8a80",
}
OWNERSHIP_BYTES = 3_000_000  # ownership edges are the first rows of the 0.9 GB edges file
HOME = "ZZ"  # stands for "same country as the account" in the ``country`` column
CASH = "CASH"
# Jurisdictions flagged ``is_high_risk_country`` in Tide; none is on Argus' sanctions list.
HIGH_RISK: tuple[str, ...] = ("AE", "AG", "BB", "BM", "BS", "BZ", "CH", "CY")
HIGH_RISK += ("HK", "KY", "LU", "MC", "MT", "SC", "SG", "VU")
CHANNELS = {"DEPOSIT": "cash", "WITHDRAWAL": "cash", "TRANSFER": "wire", "PAYMENT": "card"}


def md5(path: Path) -> str:
    """Hex MD5 of a file, the checksum type Zenodo publishes."""
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as fh:
        while block := fh.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def download(directory: Path) -> None:
    """Fetch missing Tide files from Zenodo (about 0.9 GB in total)."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in (NODES, TRANSACTIONS):
        if not (directory / name).exists():
            part = directory / f"{name}.part"
            urllib.request.urlretrieve(f"{RECORD}/{name}/content", part)
            if md5(part) != MD5[name]:
                raise ValueError(f"{name}: checksum mismatch; delete {part} and retry")
            part.replace(directory / name)
    if not (directory / OWNERSHIP).exists():
        request = urllib.request.Request(
            f"{RECORD}/{EDGES}/content", headers={"Range": f"bytes=0-{OWNERSHIP_BYTES}"}
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read(OWNERSHIP_BYTES).decode()
        lines = text.split("\n")[:-1]  # the last line may be cut off
        owned = [line for line in lines[1:] if ",ownership," in line]
        if len(owned) == len(lines) - 1:
            raise ValueError("ownership edges do not end inside the downloaded range")
        (directory / OWNERSHIP).write_text("\n".join([lines[0], *owned]) + "\n")


def load_accounts(directory: Path) -> pd.DataFrame:
    """Bank accounts: account_id, country, opened_at, and the individual who controls them."""
    nodes = pd.read_csv(
        directory / NODES,
        usecols=["node_id", "node_type", "account_category", "country_code", "creation_date"],
        dtype=str,
    )
    owners = pd.read_csv(directory / OWNERSHIP, usecols=["src", "dest"], dtype=str)
    parent = owners.drop_duplicates("dest").set_index("dest")["src"]
    known = nodes["account_category"].notna() & (
        nodes["account_category"] != "AccountCategory.CASH"
    )
    acc = nodes[(nodes["node_type"] == "NodeType.ACCOUNT") & known]
    direct = acc["node_id"].map(parent).fillna(acc["node_id"])
    return pd.DataFrame(
        {
            "account_id": acc["node_id"],
            "country": acc["country_code"],
            "opened_at": pd.to_datetime(acc["creation_date"], format="ISO8601"),
            "owner": direct.map(parent).fillna(direct),  # business -> the individual behind it
        }
    ).reset_index(drop=True)


def load_transactions(directory: Path, chunk_rows: int = 500_000) -> pd.DataFrame:
    """Every transaction in file order: src, dest, amount, kind, timestamp. No labels.

    Read in chunks with integer-coded ids so that 7.6M rows fit in a few hundred MB.
    """
    nodes = pd.read_csv(directory / NODES, usecols=["node_id"], dtype=str)["node_id"]
    ids = pd.CategoricalDtype([*nodes, CASH])
    kinds = pd.CategoricalDtype(list(CHANNELS))
    chunks = pd.read_csv(
        directory / TRANSACTIONS,
        usecols=["src", "dest", "amount", "timestamp", "transaction_type"],
        dtype={"src": str, "dest": str, "amount": float, "transaction_type": str},
        chunksize=chunk_rows,
    )
    parts = [
        pd.DataFrame(
            {
                "src": c["src"].astype(ids),
                "dest": c["dest"].astype(ids),
                "amount": c["amount"],
                "kind": c["transaction_type"].str.rsplit(".", n=1).str[-1].astype(kinds),
                "timestamp": pd.to_datetime(c["timestamp"], format="ISO8601"),
            }
        )
        for c in chunks
    ]
    txns = pd.concat(parts, ignore_index=True)
    if txns.isna().any(axis=None):
        raise ValueError("unknown account, transaction type or missing value in Tide data")
    return txns


def account_view(txns: pd.DataFrame, accounts: pd.DataFrame, directory: Path) -> pd.DataFrame:
    """Account view of ``txns`` for the bank ``accounts``; ``row`` keeps the source row label.

    Transfers and payments appear once per bank account involved. A deposit is only an inflow
    of the receiving account and a withdrawal only an outflow of the sending one.
    """
    nodes = pd.read_csv(directory / NODES, usecols=["node_id", "country_code"], dtype=str)
    ids = txns["src"].cat.categories
    country = nodes.set_index("node_id")["country_code"].reindex(ids).fillna(HOME).to_numpy(str)
    bank = ids.isin(accounts["account_id"])
    sides = []
    for direction, me, other, skip in (
        ("in", "dest", "src", "WITHDRAWAL"),
        ("out", "src", "dest", "DEPOSIT"),
    ):
        side = txns[bank[txns[me].cat.codes] & (txns["kind"] != skip).to_numpy()]
        cash = side["kind"].isin(["DEPOSIT", "WITHDRAWAL"])
        own, theirs = country[side[me].cat.codes], country[side[other].cat.codes]
        sides.append(
            pd.DataFrame(
                {
                    "row": side.index,
                    "timestamp": side["timestamp"],
                    "account_id": side[me],
                    "counterparty": side[other].mask(cash, CASH),
                    "direction": direction,
                    "amount": side["amount"],
                    "channel": side["kind"].astype(str).map(CHANNELS),
                    "country": np.where(cash | (own == theirs), HOME, theirs),
                }
            )
        )
    return pd.concat(sides, ignore_index=True)

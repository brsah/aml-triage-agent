"""Load tests for the Argus API (SPEC Section 16 targets: 1000 TPS ingest, 100 concurrent
investigations). Run against a staging stack, never production:

    ARGUS_LOAD_USER=loadtest ARGUS_LOAD_PASSWORD=... \
    uvx locust -f loadtest/locustfile.py --host https://api.staging.example.com \
        --users 200 --spawn-rate 20 --run-time 15m --headless --csv loadtest/results

Throughput in transactions/second = (POST /transactions requests/s) x BATCH. The staging API
must run with ARGUS_RATE_LIMIT_PER_MINUTE raised (the per-IP limit otherwise throttles the
load generator). No numbers are claimed until a real run writes loadtest/results*.csv.
"""

from __future__ import annotations

import os
import random
import uuid
from datetime import UTC, datetime, timedelta

from locust import HttpUser, between, events, task

BATCH = int(os.environ.get("ARGUS_LOAD_BATCH", "500"))
ACCOUNTS = [f"ACC{i:05d}" for i in range(1, 501)]
_token: dict[str, str] = {}


@events.test_start.add_listener
def _login(environment, **_kwargs) -> None:  # type: ignore[no-untyped-def]
    """One token for the whole run (an admin/analyst service account in staging)."""
    import requests

    resp = requests.post(
        f"{environment.host}/auth/token",
        data={
            "username": os.environ["ARGUS_LOAD_USER"],
            "password": os.environ["ARGUS_LOAD_PASSWORD"],
        },
        timeout=30,
    )
    resp.raise_for_status()
    _token["value"] = resp.json()["access_token"]


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_token['value']}"}


def _transaction() -> dict[str, object]:
    acc = random.choice(ACCOUNTS)
    inbound = random.random() < 0.5
    other = f"EXT-{random.randint(1, 9999):04d}"
    return {
        "transaction_id": f"LT-{uuid.uuid4().hex}",
        "sender_account": other if inbound else acc,
        "receiver_account": acc if inbound else other,
        "amount": f"{random.uniform(5, 15000):.2f}",
        "currency": "USD",
        "country": random.choice(["US"] * 30 + ["DE", "GB", "MX"]),
        "timestamp": (datetime.now(UTC) - timedelta(minutes=random.randint(0, 600))).isoformat(),
        "channel": random.choice(["card", "ach", "wire", "p2p", "cash"]),
        "memo": "",
    }


class Ingestion(HttpUser):
    """Upstream core-banking feed pushing transaction batches."""

    weight = 3
    wait_time = between(0.05, 0.2)

    @task
    def ingest(self) -> None:
        body = {"transactions": [_transaction() for _ in range(BATCH)]}
        self.client.post("/transactions", json=body, headers=_headers(), name="POST /transactions")


class Analyst(HttpUser):
    """Analysts browsing alerts and dashboards."""

    weight = 2
    wait_time = between(1, 3)

    @task(5)
    def alerts(self) -> None:
        self.client.get("/alerts?limit=50", headers=_headers(), name="GET /alerts")

    @task(2)
    def dashboard(self) -> None:
        self.client.get("/analytics/dashboard", headers=_headers(), name="GET /analytics/dashboard")

    @task(1)
    def investigations(self) -> None:
        self.client.get("/investigations?limit=50", headers=_headers(), name="GET /investigations")


class Investigator(HttpUser):
    """Queues investigations for open alerts (measures API-side latency of the 202 path)."""

    weight = 1
    wait_time = between(2, 5)

    @task
    def start(self) -> None:
        alerts = self.client.get(
            "/alerts?status=open&limit=20", headers=_headers(), name="GET /alerts?status=open"
        )
        if alerts.ok and alerts.json():
            alert_id = random.choice(alerts.json())["alert_id"]
            with self.client.post(
                "/investigations/start",
                json={"alert_id": alert_id},
                headers=_headers(),
                name="POST /investigations/start",
                catch_response=True,
            ) as resp:
                if resp.status_code == 409:  # another user picked it first: expected under load
                    resp.success()

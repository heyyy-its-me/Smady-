import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "PG_DATABASE": "test",
    "DB_SCHEMA": "public",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
}.items():
    os.environ.setdefault(key, value)

from routers import dashboard_router  # noqa: E402


CAMPAIGNS = [
    {"user_id": "user-a", "name": "A Campaign", "emails": 4},
    {"user_id": "user-b", "name": "B Campaign", "emails": 9},
]
PROPOSALS = [
    {"user_id": "user-a", "status": "Needs Review"},
    {"user_id": "user-a", "status": "sent_after_revision"},
    {"user_id": "user-b", "status": "Needs Review"},
    {"user_id": "user-b", "status": "sent_after_revision"},
    {"user_id": "user-b", "status": "sent_after_revision"},
]
LEAD_COUNTS = [
    {"user_id": "user-a", "request_id": "shared-run", "total_count": 3},
    {"user_id": "user-b", "request_id": "shared-run", "total_count": 8},
]


class Result:
    def __init__(self, rows=None, value=None):
        self.rows = rows or []
        self.value = value

    def fetchall(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None

    def scalar(self):
        return self.value


class AccountScopedDB:
    async def execute(self, statement):
        sql = str(statement)
        params = statement.compile().params
        user_values = [value for value in params.values() if str(value).startswith("user-")]
        assert len(user_values) == 1, f"expected one bound account id in query: {sql}"
        user_id = str(user_values[0])

        if "outreach_campaigns" in sql:
            assert "outreach_campaigns.user_id" in sql
            rows = [
                SimpleNamespace(name=item["name"], sent_count=item["emails"])
                for item in CAMPAIGNS if item["user_id"] == user_id
            ]
            return Result(rows=rows)

        if "proposal_review_log" in sql:
            assert "proposal_review_log.user_id" in sql
            status_param = next(value for key, value in params.items() if "final_status" in key)
            statuses = status_param if isinstance(status_param, (tuple, list, set)) else [status_param]
            count = sum(
                item["user_id"] == user_id and item["status"] in statuses
                for item in PROPOSALS
            )
            return Result(value=count)

        if "lead_results" in sql:
            assert "lead_results.user_id" in sql
            request_id = next(value for value in params.values() if value == "shared-run")
            row = next((
                SimpleNamespace(total_count=item["total_count"])
                for item in LEAD_COUNTS
                if item["user_id"] == user_id and item["request_id"] == request_id
            ), None)
            return Result(rows=[row] if row else [])

        raise AssertionError(f"Unexpected report query: {sql}")


@pytest.mark.parametrize(
    ("user_id", "expected"),
    [("user-a", [{"name": "A Campaign", "emails": 4}]), ("user-b", [{"name": "B Campaign", "emails": 9}])],
)
def test_campaign_performance_contains_only_authenticated_users_campaigns(user_id, expected):
    result = asyncio.run(dashboard_router._campaign_performance_for_user(AccountScopedDB(), user_id))
    assert result == expected


def test_empty_account_has_no_campaign_performance_rows():
    result = asyncio.run(dashboard_router._campaign_performance_for_user(AccountScopedDB(), "user-empty"))
    assert result == []


@pytest.mark.parametrize(
    ("user_id", "status", "expected"),
    [
        ("user-a", ["Needs Review"], 1),
        ("user-a", ["sent_after_revision"], 1),
        ("user-b", ["Needs Review"], 1),
        ("user-b", ["sent_after_revision"], 2),
    ],
)
def test_proposal_report_metrics_are_scoped_to_authenticated_user(user_id, status, expected):
    count = asyncio.run(
        dashboard_router._proposal_status_count_for_user(AccountScopedDB(), user_id, status)
    )
    assert count == expected


@pytest.mark.parametrize(("user_id", "expected"), [("user-a", 3), ("user-b", 8)])
def test_report_history_lead_counts_are_scoped_to_user_and_request(user_id, expected):
    count = asyncio.run(
        dashboard_router._lead_count_for_user_and_request(AccountScopedDB(), user_id, "shared-run")
    )
    assert count == expected

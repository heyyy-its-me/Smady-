import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone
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
    "N8N_CALLBACK_SECRET": "test-callback-secret",
}.items():
    os.environ.setdefault(key, value)

from models import proposal_results, public_proposal_review_log  # noqa: E402
from routers import proposals_router  # noqa: E402

USER_ID = uuid.UUID("3a35a94e-806e-4c43-a2e3-3ec4a70f1ab2")
REQUEST_ID = uuid.UUID("72981b93-b115-4df8-8eaa-19f511e088d0")
CALLBACK_SECRET = os.environ["N8N_CALLBACK_SECRET"]


class Result:
    def __init__(self, row=None, value=None):
        self.row = row
        self.value = value

    def first(self):
        return self.row

    def scalar(self):
        return self.value


class ProposalStore:
    def __init__(self):
        self.rows = {}
        self.locks = {}


class ProposalSession:
    """Small async DB fake that exercises the router's transaction lock flow."""

    def __init__(self, store):
        self.store = store
        self.lock = None
        self.statements = []
        self.commits = 0

    async def execute(self, statement):
        self.statements.append(statement)
        sql = str(statement).lower()
        params = statement.compile().params

        if "pg_advisory_xact_lock" in sql:
            lock_key = next(value for value in params.values() if isinstance(value, str))
            self.lock = self.store.locks.setdefault(lock_key, asyncio.Lock())
            await self.lock.acquire()
            return Result()

        if getattr(statement, "is_insert", False) and statement.table.name == "proposal_results":
            values = params
            user_id = values["user_id"]
            request_id = values["request_id"]
            row = SimpleNamespace(
                id=uuid.uuid4(),
                user_id=user_id,
                request_id=request_id,
                lead_name=values["lead_name"],
                lead_email=values["lead_email"],
                proposal_json=values["proposal_json"],
                guardrail_errors=[],
                reviewer_approved=False,
                final_status=values["final_status"],
                created_at=datetime.now(timezone.utc),
            )
            self.store.rows[(str(user_id), str(request_id))] = row
            return Result(row=row)

        if "proposal_results.user_id" in sql and "proposal_results.request_id" in sql:
            user_id = next(value for key, value in params.items() if key.startswith("user_id"))
            request_id = next(value for key, value in params.items() if key.startswith("request_id"))
            return Result(row=self.store.rows.get((str(user_id), str(request_id))))

        raise AssertionError(f"Unexpected SQL in idempotency test: {sql}")

    async def commit(self):
        self.commits += 1
        if self.lock and self.lock.locked():
            self.lock.release()
            self.lock = None

    async def rollback(self):
        if self.lock and self.lock.locked():
            self.lock.release()
            self.lock = None


class CallbackDB:
    def __init__(self, results):
        self.results = list(results)
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return self.results.pop(0)

    async def commit(self):
        return None

    async def rollback(self):
        return None


def request_body(request_id=REQUEST_ID, lead_name="Taylor Lead"):
    return proposals_router.GenerateProposalRequest(
        request_id=request_id,
        lead_name=lead_name,
        lead_email="taylor@example.test",
        proposal_template="Starter",
        proposal_subject="Starter proposal",
        proposal_body="Draft body",
        quoted_price=1200,
    )


def test_proposal_request_and_review_keys_have_database_unique_indexes():
    request_index = next(index for index in proposal_results.indexes if index.name == "uq_proposal_results_user_request")
    review_index = next(index for index in public_proposal_review_log.indexes if index.name == "uq_proposal_review_log_meeting_id")
    assert request_index.unique
    assert [column.name for column in request_index.columns] == ["user_id", "request_id"]
    assert request_index.dialect_options["postgresql"].get("where") is not None
    assert review_index.unique
    assert [column.name for column in review_index.columns] == ["meeting_id"]
    assert review_index.dialect_options["postgresql"].get("where") is not None


def test_repeated_generation_request_reuses_receipt_and_triggers_once(monkeypatch):
    store = ProposalStore()
    trigger_calls = []

    async def no_rate_limit(*_args, **_kwargs):
        return None

    async def capture_trigger(_name, payload):
        trigger_calls.append(payload)

    monkeypatch.setattr(proposals_router, "enforce_rate_limit", no_rate_limit)
    monkeypatch.setattr(proposals_router, "is_webhook_configured", lambda _name: True)
    monkeypatch.setattr(proposals_router, "trigger_webhook", capture_trigger)

    first = asyncio.run(proposals_router.generate_proposal(request_body(), {"id": USER_ID, "email": "owner@example.test"}, ProposalSession(store)))
    second = asyncio.run(proposals_router.generate_proposal(request_body(), {"id": USER_ID, "email": "owner@example.test"}, ProposalSession(store)))

    assert first["id"] == second["id"]
    assert len(store.rows) == 1
    assert len(trigger_calls) == 1
    assert trigger_calls[0]["request_id"] == str(REQUEST_ID)


def test_concurrent_generation_attempts_create_one_receipt_and_trigger(monkeypatch):
    store = ProposalStore()
    trigger_calls = []

    async def no_rate_limit(*_args, **_kwargs):
        return None

    async def capture_trigger(_name, payload):
        trigger_calls.append(payload)

    monkeypatch.setattr(proposals_router, "enforce_rate_limit", no_rate_limit)
    monkeypatch.setattr(proposals_router, "is_webhook_configured", lambda _name: True)
    monkeypatch.setattr(proposals_router, "trigger_webhook", capture_trigger)

    async def run_pair():
        user = {"id": USER_ID, "email": "owner@example.test"}
        return await asyncio.gather(
            proposals_router.generate_proposal(request_body(), user, ProposalSession(store)),
            proposals_router.generate_proposal(request_body(), user, ProposalSession(store)),
        )

    first, second = asyncio.run(run_pair())
    assert first["id"] == second["id"]
    assert len(store.rows) == 1
    assert len(trigger_calls) == 1


def test_distinct_request_ids_create_distinct_legitimate_proposals(monkeypatch):
    store = ProposalStore()
    trigger_calls = []

    async def no_rate_limit(*_args, **_kwargs):
        return None

    async def capture_trigger(_name, payload):
        trigger_calls.append(payload)

    monkeypatch.setattr(proposals_router, "enforce_rate_limit", no_rate_limit)
    monkeypatch.setattr(proposals_router, "is_webhook_configured", lambda _name: True)
    monkeypatch.setattr(proposals_router, "trigger_webhook", capture_trigger)

    first = asyncio.run(proposals_router.generate_proposal(request_body(), {"id": USER_ID, "email": "owner@example.test"}, ProposalSession(store)))
    other_request_id = uuid.UUID("f6c74502-171e-43b3-b511-bec3c4c31298")
    second = asyncio.run(proposals_router.generate_proposal(request_body(other_request_id), {"id": USER_ID, "email": "owner@example.test"}, ProposalSession(store)))

    assert first["id"] != second["id"]
    assert len(store.rows) == 2
    assert len(trigger_calls) == 2


def test_duplicate_manual_webhook_callback_reuses_existing_review_row(monkeypatch):
    owner = SimpleNamespace(id=USER_ID, customer_id=uuid.uuid4())

    async def resolve_owner(_db, request_id, user_id, _email):
        assert request_id == str(REQUEST_ID)
        assert user_id == str(USER_ID)
        return owner

    monkeypatch.setattr(proposals_router, "_resolve_manual_proposal_owner", resolve_owner)
    existing = SimpleNamespace(
        id=41,
        user_id=USER_ID,
        final_status="Needs Review",
        proposal_json={"subject": "Original"},
    )
    db = CallbackDB([Result(), Result(row=existing), Result(value=41)])
    body = proposals_router.ProposalWebhookRequest(
        request_id=str(REQUEST_ID),
        user_id=str(USER_ID),
        lead_email="taylor@example.test",
        proposal_json={"subject": "Retry draft"},
    )
    webhook = next(
        route.endpoint for route in proposals_router.router.routes
        if getattr(route, "path", None) == "/api/proposals/webhook"
    )

    response = asyncio.run(webhook(body, CALLBACK_SECRET, db))
    assert response["proposal_id"] == existing.id
    assert response["duplicate"] is True
    assert "pg_advisory_xact_lock" in str(db.statements[0])
    update_statement = str(db.statements[2]).lower()
    assert "update public.proposal_review_log" in update_statement
    assert "insert into public.proposal_review_log" not in update_statement


def test_late_callback_retry_does_not_reopen_delivered_proposal(monkeypatch):
    owner = SimpleNamespace(id=USER_ID, customer_id=uuid.uuid4())

    async def resolve_owner(_db, _request_id, _user_id, _email):
        return owner

    monkeypatch.setattr(proposals_router, "_resolve_manual_proposal_owner", resolve_owner)
    existing = SimpleNamespace(
        id=42,
        user_id=USER_ID,
        final_status="sent",
        proposal_json={"subject": "Already sent"},
    )
    db = CallbackDB([Result(), Result(row=existing)])
    body = proposals_router.ProposalWebhookRequest(
        request_id=str(REQUEST_ID),
        user_id=str(USER_ID),
        lead_email="taylor@example.test",
        proposal_json={"subject": "Late retry"},
        final_status="Needs Review",
    )
    webhook = next(
        route.endpoint for route in proposals_router.router.routes
        if getattr(route, "path", None) == "/api/proposals/webhook"
    )

    response = asyncio.run(webhook(body, CALLBACK_SECRET, db))
    assert response["proposal_id"] == existing.id
    assert response["final_status"] == "sent"
    assert response["duplicate"] is True
    assert len(db.statements) == 2

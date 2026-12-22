import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "PG_DATABASE": "test",
    "DB_SCHEMA": "smady",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
    "N8N_CALLBACK_SECRET": "test-callback-secret",
}.items():
    os.environ.setdefault(key, value)

from routers import proposals_router  # noqa: E402

TEST_CALLBACK_SECRET = os.environ["N8N_CALLBACK_SECRET"]
REQUEST_ID = "72981b93-b115-4df8-8eaa-19f511e088d0"
USER_ID = "f96f66f9-bd3f-4e89-b5c3-3708d0085a61"


class Result:
    def __init__(self, row=None, scalar=None):
        self.row = row
        self.value = scalar

    def first(self):
        return self.row

    def scalar(self):
        return self.value


class Database:
    def __init__(self, results):
        self.results = list(results)
        self.statements = []
        self.commits = 0

    async def execute(self, statement, *_args, **_kwargs):
        self.statements.append(statement)
        return self.results.pop(0)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass


def test_manual_proposal_callback_uses_request_and_user_without_meeting():
    db = Database([
        Result(row=SimpleNamespace(request_id=REQUEST_ID, user_id=USER_ID)),
        Result(),  # callback update
    ])
    body = proposals_router.ProposalCallbackRequest(
        request_id=REQUEST_ID,
        user_id=USER_ID,
        lead_email="lead@example.test",
        lead_name="Test Lead",
        proposal_json={"subject": "Draft"},
        reviewer_approved=False,
    )

    response = asyncio.run(proposals_router.proposal_callback(body, TEST_CALLBACK_SECRET, db))

    assert response == {"message": "Proposal updated"}
    assert db.commits == 1
    lookup = str(db.statements[0]).lower()
    assert "proposal_results.request_id" in lookup
    assert "proposal_results.user_id" in lookup
    assert all("meetings.id" not in str(statement).lower() for statement in db.statements)
    update = str(db.statements[1]).lower()
    assert "proposal_results.request_id" in update
    assert "proposal_results.user_id" in update


def test_manual_proposal_callback_rejects_a_different_lead_email():
    db = Database([Result(row=SimpleNamespace(lead_email="other@example.test"))])

    with pytest.raises(HTTPException) as error:
        asyncio.run(proposals_router._resolve_manual_proposal_owner(
            db, REQUEST_ID, USER_ID, "lead@example.test"
        ))

    assert error.value.status_code == 403
    assert len(db.statements) == 1


def test_manual_proposal_webhook_uses_request_and_user_without_meeting():
    owner = SimpleNamespace(id=USER_ID, customer_id="customer-a")
    db = Database([
        Result(row=SimpleNamespace(lead_email="lead@example.test")),  # owned proposal request
        Result(row=owner),  # request owner
        Result(),  # no existing review row
        Result(scalar=25),  # inserted review row id
    ])
    body = proposals_router.ProposalWebhookRequest(
        request_id=REQUEST_ID,
        user_id=USER_ID,
        lead_email="lead@example.test",
        lead_name="Test Lead",
        proposal_json={"subject": "Draft"},
    )
    manual_webhook = next(
        route.endpoint for route in proposals_router.router.routes
        if getattr(route, "path", None) == "/api/proposals/webhook"
    )

    response = asyncio.run(manual_webhook(body, TEST_CALLBACK_SECRET, db))

    assert response["meeting_id"] == REQUEST_ID  # review key carries the request ID
    assert response["user_id"] == USER_ID
    request_lookup = str(db.statements[0]).lower()
    assert "proposal_results.request_id" in request_lookup
    assert "proposal_results.user_id" in request_lookup
    assert all("meetings.id" not in str(statement).lower() for statement in db.statements)
    assert db.commits == 1


def test_meeting_proposal_callback_still_uses_meeting_owner_resolution(monkeypatch):
    meeting_id = "8ed58067-a49c-4abc-a4b5-982aeb21cc4e"
    owner = SimpleNamespace(id=USER_ID, customer_id="customer-a")
    called = []

    async def resolve_meeting_owner(db, supplied_meeting_id, lead_email):
        called.append((supplied_meeting_id, lead_email))
        return owner

    monkeypatch.setattr(proposals_router, "_resolve_review_owner", resolve_meeting_owner)
    db = Database([Result(), Result(scalar=24)])
    body = proposals_router.ProposalWebhookRequest(
        meeting_id=meeting_id,
        lead_email="lead@example.test",
        lead_name="Test Lead",
        proposal_json={"subject": "Meeting draft"},
    )

    # The router has distinct `/webhook` and `/callback` contracts. Resolve the
    # registered meeting webhook directly; the module-level function name refers
    # to the newer request_id/user_id callback above.
    meeting_webhook = next(
        route.endpoint for route in proposals_router.router.routes
        if getattr(route, "path", None) == "/api/proposals/webhook"
    )
    response = asyncio.run(meeting_webhook(body, TEST_CALLBACK_SECRET, db))

    assert called == [(meeting_id, "lead@example.test")]
    assert response["meeting_id"] == meeting_id

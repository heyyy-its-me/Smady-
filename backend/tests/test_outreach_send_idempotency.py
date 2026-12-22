"""Safe, database-mocked coverage for persistent n8n Gmail send claims."""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "smady",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
    "N8N_CALLBACK_SECRET": "test-callback-secret",
}.items():
    os.environ.setdefault(key, value)

from routers import outreach_router  # noqa: E402
from routers import proposals_router  # noqa: E402

CAMPAIGN_ID = "f4492001-032a-4a72-a5df-c8901a2d2419"
USER_ID = "d7dff860-b7e1-46fc-b5dc-4cfbb37e6ddf"
LEAD_ID = "lead-run-7"


class Result:
    def __init__(self, row=None, scalar=None):
        self.row, self.value = row, scalar

    def first(self):
        return self.row

    def scalar_one_or_none(self):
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


def claim_body():
    return outreach_router.SendClaimRequest(
        campaign_id=CAMPAIGN_ID, user_id=USER_ID, lead_id=LEAD_ID,
        recipient_email="lead@example.com",
    )


def consented_campaign(status="Queued"):
    from datetime import datetime, timezone
    return SimpleNamespace(status=status, recipients_opted_in=True, recipients_opted_in_at=datetime.now(timezone.utc))


def test_first_send_claim_is_atomic_and_persistent(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    campaign = consented_campaign()
    db = Database([Result(row=campaign), Result(), Result(), Result(scalar=UUID("a8cf84d0-8d37-4c5a-83b1-d076c633f79e"))])

    response = asyncio.run(outreach_router.claim_campaign_email_send(claim_body(), "callback-secret", db))

    assert response == {"claimed": True, "status": "sending", "attempt_count": 1}
    sql = str(db.statements[3].compile(dialect=postgresql.dialect())).lower()
    assert "on conflict" in sql and "do nothing" in sql
    assert "returning" in sql
    assert db.commits == 1


def test_replayed_claim_is_denied_when_not_confirmed_429_retry(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    db = Database([Result(row=consented_campaign()), Result(), Result(), Result(scalar=None), Result(scalar=None)])

    response = asyncio.run(outreach_router.claim_campaign_email_send(claim_body(), "callback-secret", db))

    assert response["claimed"] is False
    retry_stmt = db.statements[4]
    retry_sql = str(retry_stmt).lower()
    assert retry_stmt.compile(dialect=postgresql.dialect()).params["status_1"] == "retryable_failure"
    assert "attempt_count" in retry_sql


def test_confirmed_429_claim_is_reacquired_with_bounded_attempt_count(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    db = Database([Result(row=consented_campaign()), Result(), Result(), Result(scalar=None), Result(scalar=2)])

    response = asyncio.run(outreach_router.claim_campaign_email_send(claim_body(), "callback-secret", db))

    assert response == {"claimed": True, "status": "sending", "attempt_count": 2}
    assert "attempt_count <" in str(db.statements[4]).lower()


def test_historical_successful_send_blocks_replayed_campaign(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    db = Database([
        Result(row=consented_campaign("Sent")), Result(),
        Result(row=SimpleNamespace(id="historical-send")),
    ])

    response = asyncio.run(outreach_router.claim_campaign_email_send(claim_body(), "callback-secret", db))

    assert response == {"claimed": False, "status": "historical_send_exists"}
    historical_sql = str(db.statements[2]).lower()
    assert "outreach_emails.campaign_id" in historical_sql
    assert "outreach_emails.lead_id" in historical_sql
    assert db.commits == 0


def test_campaign_with_prior_activity_and_unmatched_history_fails_closed(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    db = Database([Result(row=consented_campaign("Sent")), Result(), Result()])

    response = asyncio.run(outreach_router.claim_campaign_email_send(claim_body(), "callback-secret", db))

    assert response == {"claimed": False, "status": "historical_state_unverifiable"}
    assert len(db.statements) == 3


def test_send_claim_requires_persisted_recipient_consent_attestation(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    campaign = SimpleNamespace(status="Queued", recipients_opted_in=False, recipients_opted_in_at=None)
    db = Database([Result(row=campaign)])
    response = asyncio.run(outreach_router.claim_campaign_email_send(claim_body(), "callback-secret", db))
    assert response == {"claimed": False, "status": "consent_attestation_required"}
    assert len(db.statements) == 1


def test_unsubscribe_token_is_user_bound_and_persisted_as_hash(monkeypatch):
    import hashlib
    import hmac

    secret = "test-unsubscribe-secret-long-enough"
    monkeypatch.setenv("SMADY_UNSUBSCRIBE_SECRET", secret)
    email = "lead@example.com"
    signature = hmac.new(secret.encode(), f"{USER_ID}:{email}".encode(), hashlib.sha256).hexdigest()
    db = Database([Result()])
    response = asyncio.run(outreach_router.unsubscribe_recipient(
        outreach_router.UnsubscribeRequest(user_id=USER_ID, email=email, token=signature), db,
    ))
    params = db.statements[0].compile(dialect=postgresql.dialect()).params
    assert response == {"unsubscribed": True}
    assert params["user_id"] == UUID(USER_ID)
    assert params["email_hash"] == hashlib.sha256(email.encode()).hexdigest()
    assert email not in repr(params)
    assert db.commits == 1


def test_unsubscribe_rejects_invalid_signature_without_database_access(monkeypatch):
    monkeypatch.setenv("SMADY_UNSUBSCRIBE_SECRET", "test-unsubscribe-secret-long-enough")
    db = Database([])
    body = outreach_router.UnsubscribeRequest(user_id=USER_ID, email="lead@example.com", token="0" * 64)
    with pytest.raises(HTTPException) as error:
        asyncio.run(outreach_router.unsubscribe_recipient(body, db))
    assert error.value.status_code == 400
    assert db.statements == []


def test_suppression_blocks_claim_before_historical_or_atomic_claim(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    db = Database([Result(row=consented_campaign()), Result(row=SimpleNamespace(id="suppressed"))])
    response = asyncio.run(outreach_router.claim_campaign_email_send(claim_body(), "callback-secret", db))
    assert response == {"claimed": False, "status": "recipient_unsubscribed"}
    suppression_sql = str(db.statements[1]).lower()
    assert "outreach_suppressions.user_id" in suppression_sql
    assert "outreach_suppressions.email_hash" in suppression_sql
    assert len(db.statements) == 2


def test_only_confirmed_429_can_be_marked_retryable(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    body = outreach_router.SendResultRequest(
        **claim_body().model_dump(), status="retryable_failure", error_code="503"
    )
    with pytest.raises(HTTPException) as error:
        asyncio.run(outreach_router.record_campaign_email_send_result(body, "callback-secret", Database([])))
    assert error.value.status_code == 400


def test_success_callback_replay_is_idempotent(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    body = outreach_router.SendResultRequest(
        **claim_body().model_dump(), status="sent", gmail_message_id="gmail-id-1"
    )
    db = Database([Result(row=SimpleNamespace(
        id=UUID("a8cf84d0-8d37-4c5a-83b1-d076c633f79e"),
        status="sent", gmail_message_id="gmail-id-1", recipient_email="lead@example.com",
        last_error_code=None,
    ))])

    response = asyncio.run(outreach_router.record_campaign_email_send_result(body, "callback-secret", db))

    assert response == {"recorded": True, "status": "sent", "duplicate": True}
    assert db.commits == 0


def test_first_success_callback_persists_historical_tracking_with_claim(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "callback-secret")
    body = outreach_router.SendResultRequest(
        **claim_body().model_dump(), status="sent", gmail_message_id="gmail-id-1"
    )
    db = Database([Result(row=SimpleNamespace(
        id=UUID("a8cf84d0-8d37-4c5a-83b1-d076c633f79e"),
        status="sending", gmail_message_id=None, recipient_email="lead@example.com",
        last_error_code=None,
    )), Result(), Result()])

    response = asyncio.run(outreach_router.record_campaign_email_send_result(body, "callback-secret", db))

    assert response == {"recorded": True, "status": "sent", "duplicate": False}
    tracking = db.statements[1].compile(dialect=postgresql.dialect()).params
    assert tracking["campaign_id"] == UUID(CAMPAIGN_ID)
    assert tracking["lead_id"] == LEAD_ID
    assert tracking["email"] == "lead@example.com"
    assert tracking["status"] == "sent"
    assert tracking["sent_at"] is not None
    assert db.commits == 1


def test_workflow_claims_before_send_and_uses_only_confirmed_429_retry():
    import json

    path = BACKEND_DIR.parent / "n8n_workflows" / "Outreach Agent - User Google OAuth - Phase 1.json"
    workflow = json.loads(path.read_text(encoding="utf-8"))
    nodes = {node["name"]: node for node in workflow["nodes"]}
    connections = workflow["connections"]

    assert workflow["active"] is False
    assert nodes["Send Gmail Message"]["retryOnFail"] is False
    assert connections["Sendable?"]["main"][0][0]["node"] == "Claim Campaign Email Send"
    assert connections["Send Claim Granted?"]["main"][0][0]["node"] == "Send Gmail Message"
    assert "send-claim" in nodes["Claim Campaign Email Send"]["parameters"]["url"]
    assert "send-result" in nodes["Persist Gmail Send Result"]["parameters"]["url"]
    assert "send-result" in nodes["Persist Gmail 429 Result"]["parameters"]["url"]
    assert "Execute a SQL query" not in nodes
    assert connections["Record Sent"]["main"][0][0]["node"] == "Persist Gmail Send Result"
    assert nodes["Wait Before Gmail 429 Retry"]["parameters"]["amount"] >= 60
    classifier = nodes["Classify Send Error"]["parameters"]["jsCode"]
    assert "Only an explicit 429 is safe to retry" in classifier
    assert "const retryable = code === 429" in classifier
    assert connections["Gmail 429 Retryable?"]["main"][0][0]["node"] == "Persist Gmail 429 Result"
    assert "user_id" in nodes["Verify Token"]["parameters"]["jsCode"]
    assert "user_id" in nodes["Persist App Unsubscribe"]["parameters"]["jsonBody"]
    assert connections["Persist App Unsubscribe"]["main"][0][0]["node"] == "Respond Success"
    assert "$env.SMADY_UNSUBSCRIBE_SECRET" in nodes["Code in JavaScript2"]["parameters"]["jsCode"]
    assert "$env.SMADY_UNSUBSCRIBE_SECRET" in nodes["Verify Token"]["parameters"]["jsCode"]
    assert "const UNSUB_SECRET = '" not in nodes["Code in JavaScript2"]["parameters"]["jsCode"]
    assert "`${uUserId}:${uEmail}`" in nodes["Code in JavaScript2"]["parameters"]["jsCode"]
    assert "contact_name" not in nodes["Save Unsubscribe"]["parameters"]["query"]


def test_outreach_gmail_payload_uses_lead_recipient_and_generated_subject_body():
    import json

    path = BACKEND_DIR.parent / "n8n_workflows" / "Outreach Agent - User Google OAuth - Phase 1.json"
    workflow = json.loads(path.read_text(encoding="utf-8"))
    nodes = {node["name"]: node for node in workflow["nodes"]}
    build = nodes["Build Gmail Messages"]["parameters"]["jsCode"]
    assert "const recipient = clean(item.Email).toLowerCase()" in build
    assert "const subject = clean(item.subject)" in build
    assert "String(item.body || '')" in build
    assert "'To: ' + recipient" in build
    assert "'Subject: =?UTF-8?B?' + b64(subject)" in build
    assert "recipient_used: recipient" in build


def test_proposal_email_claim_is_atomic_and_excludes_sent_or_inflight_states():
    db = Database([Result(scalar=24)])

    claimed = asyncio.run(proposals_router._claim_proposal_notification(db, "meeting-123", True))

    statement = str(db.statements[0]).lower()
    parameters = db.statements[0].compile(dialect=postgresql.dialect()).params
    assert claimed == 24
    assert "sending" in parameters.values()
    assert any("send_unknown" in value for value in parameters.values() if isinstance(value, (set, list, tuple)))
    assert "returning" in statement and db.commits == 1


def test_proposal_email_claim_denies_duplicate_when_already_claimed():
    db = Database([Result(scalar=None)])

    claimed = asyncio.run(proposals_router._claim_proposal_notification(db, "meeting-123", True))

    assert claimed is None
    assert db.commits == 0


def test_proposal_regeneration_claim_blocks_duplicate_feedback_send():
    db = Database([Result(scalar=24)])

    claimed = asyncio.run(proposals_router._claim_proposal_regeneration(db, "meeting-123", True))

    statement = db.statements[0]
    parameters = statement.compile(dialect=postgresql.dialect()).params
    assert claimed == 24
    assert "regenerating" in parameters.values()
    assert db.commits == 1


def test_proposal_regeneration_claim_does_not_reclaim_inflight_send():
    db = Database([Result(scalar=None)])

    claimed = asyncio.run(proposals_router._claim_proposal_regeneration(db, "meeting-123", True))

    parameters = db.statements[0].compile(dialect=postgresql.dialect()).params
    assert claimed is None
    assert db.commits == 0
    assert any("regenerating" in value for value in parameters.values() if isinstance(value, (set, list, tuple)))

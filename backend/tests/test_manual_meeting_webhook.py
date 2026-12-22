import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "smady",
    "JWT_SECRET": "test-secret-for-manual-meeting-tests-only",
}.items():
    os.environ.setdefault(key, value)

import webhooks  # noqa: E402
from routers import meetings_router  # noqa: E402


class FakeHTTPResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code


class FakeResult:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or ([] if row is None else [row])

    def first(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeMeetingDB:
    def __init__(self, user_id):
        self.user_id = user_id
        self.row = None
        self.commits = 0
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        if getattr(statement, "is_insert", False):
            self.row = SimpleNamespace(
                id=uuid.UUID("eb6ac684-b7bd-5ae1-9990-a51df5e6ccad"),
                user_id=self.user_id, request_id=None, campaign_id=None, lead_id=None,
                lead_name="Jordan Blake", lead_email="jordan@example.com",
                meeting_date=datetime(2027, 1, 5, 5, 0, tzinfo=timezone.utc),
                meeting_end=None, timezone=None, calendar_event_id=None, meeting_link=None,
                status="Pending Reply", source="manual", notes="Prep details", created_at=None,
            )
            return FakeResult(self.row)
        if getattr(statement, "is_update", False):
            if self.row:
                self.row.status = "Failed"
            return FakeResult()
        return FakeResult(self.row)

    async def commit(self):
        self.commits += 1


class NoQueryDB:
    async def execute(self, *_args, **_kwargs):
        raise AssertionError("database should not be touched when webhook is unconfigured")


def test_manual_meeting_webhook_posts_json_with_stable_idempotency_key(monkeypatch):
    captured = {}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, *, json, headers):
            captured.update(url=url, json=json, headers=headers)
            return FakeHTTPResponse(200)

    payload = {"meeting_id": "meeting-1", "user_id": "user-1", "lead_email": "lead@example.com"}
    monkeypatch.setenv("N8N_MANUAL_MEETINGS_WEBHOOK_URL", "https://n8n.example/webhook/manual-meeting-booking")
    monkeypatch.setattr(webhooks.httpx, "AsyncClient", lambda **_kwargs: Client())

    assert asyncio.run(webhooks.trigger_webhook("manual_meetings", payload)) is True
    assert captured["url"].endswith("/webhook/manual-meeting-booking")
    assert captured["json"] == payload
    assert captured["headers"]["Idempotency-Key"] == "manual-meeting:user-1:meeting-1"


def test_signed_meeting_webhook_remains_get_with_query_parameters(monkeypatch):
    captured = {}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url, *, params):
            captured.update(url=url, params=params)
            return FakeHTTPResponse(200)

    monkeypatch.setenv("N8N_MEETINGS_WEBHOOK_URL", "https://n8n.example/webhook/book-slot")
    monkeypatch.setattr(webhooks.httpx, "AsyncClient", lambda **_kwargs: Client())
    payload = {"email": "lead@example.com", "time": "2027-01-05T05:00:00Z", "uid": "u", "sig": "s"}

    assert asyncio.run(webhooks.trigger_webhook("meetings", payload)) is True
    assert captured["url"].endswith("/webhook/book-slot")
    assert captured["params"] == payload


def _manual_body():
    return meetings_router.ScheduleMeetingRequest(
        lead_name="Jordan Blake", lead_email="jordan@example.com",
        meeting_date="2027-01-05", meeting_time="10:30", duration=30,
        title="Discovery Call", notes="Prep details",
    )


@pytest.mark.parametrize("duration", [0, -10])
def test_manual_schedule_rejects_non_positive_durations(duration):
    with pytest.raises(ValidationError):
        meetings_router.ScheduleMeetingRequest(
            lead_name="Jordan Blake", lead_email="jordan@example.com",
            meeting_date="2027-01-05", meeting_time="10:30", duration=duration,
        )


def test_manual_schedule_conflict_check_uses_requested_duration():
    class ExistingMeetings:
        def __init__(self, dates):
            self.dates = dates
            self.statement = None

        async def execute(self, statement):
            self.statement = statement
            return FakeResult(rows=[SimpleNamespace(meeting_date=value) for value in self.dates])

    start = datetime(2027, 1, 5, 10, 0, tzinfo=timezone.utc)
    user_id = uuid.UUID("80ae01a0-82ee-495e-934b-6e6a6b3296b7")

    long_meeting_db = ExistingMeetings([start.replace(minute=45)])
    overlaps_60_minute_request = asyncio.run(meetings_router._has_conflict(
        long_meeting_db, user_id, start, 60,
    ))
    does_not_overlap_15_minute_request = asyncio.run(meetings_router._has_conflict(
        ExistingMeetings([start.replace(minute=20)]), user_id, start, 15,
    ))

    assert overlaps_60_minute_request is True
    assert does_not_overlap_15_minute_request is False
    compiled = str(long_meeting_db.statement.compile(compile_kwargs={"literal_binds": True}))
    assert "meetings.status NOT IN ('Cancelled', 'Failed')" in compiled


def test_failed_meeting_attempts_are_not_used_as_slot_conflicts():
    class ExistingMeetings:
        async def execute(self, statement):
            compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
            assert "meetings.status NOT IN ('Cancelled', 'Failed')" in compiled
            # The failed record is excluded by the database predicate.
            return FakeResult(rows=[])

    start = datetime(2027, 1, 5, 10, 0, tzinfo=timezone.utc)
    has_conflict = asyncio.run(meetings_router._has_conflict(
        ExistingMeetings(), uuid.uuid4(), start, 30,
    ))
    assert has_conflict is False


def test_manual_schedule_uses_manual_webhook_and_requires_database_confirmation(monkeypatch):
    user_id = uuid.UUID("80ae01a0-82ee-495e-934b-6e6a6b3296b7")
    db = FakeMeetingDB(user_id)
    expected_id = uuid.UUID("eb6ac684-b7bd-5ae1-9990-a51df5e6ccad")
    monkeypatch.setattr(meetings_router.uuid, "uuid5", lambda *_args: expected_id)
    monkeypatch.setattr(meetings_router, "is_webhook_configured", lambda kind: kind == "manual_meetings")
    async def no_conflict(*_args):
        return False
    monkeypatch.setattr(meetings_router, "_has_conflict", no_conflict)
    captured = {}

    async def dispatch(kind, payload):
        captured.update(kind=kind, payload=payload)
        # Simulate n8n's existing google-event callback updating the same row.
        db.row.status = "Confirmed"
        db.row.meeting_link = "https://meet.google.com/abc-defg-hij"
        return True

    monkeypatch.setattr(meetings_router, "trigger_webhook", dispatch)
    result = asyncio.run(meetings_router.schedule_meeting(
        _manual_body(), user={"id": user_id}, db=db,
    ))

    assert result["id"] == str(expected_id)
    assert result["status"] == "Confirmed"
    assert captured["kind"] == "manual_meetings"
    assert captured["payload"] == {
        "meeting_id": str(expected_id), "user_id": str(user_id),
        "lead_name": "Jordan Blake", "lead_email": "jordan@example.com",
        "meeting_date": "2027-01-05", "meeting_time": "10:30",
        "duration": 30, "title": "Discovery Call", "notes": "Prep details",
    }
    insert_statements = [statement for statement in db.statements if getattr(statement, "is_insert", False)]
    assert len(insert_statements) == 1

    # Repeating the same request returns the already-confirmed record without
    # creating another row or dispatching a second calendar operation.
    repeated = asyncio.run(meetings_router.schedule_meeting(
        _manual_body(), user={"id": user_id}, db=db,
    ))
    assert repeated["id"] == result["id"]
    assert len([statement for statement in db.statements if getattr(statement, "is_insert", False)]) == 1


def test_manual_schedule_fails_before_database_write_when_webhook_unconfigured(monkeypatch):
    monkeypatch.setattr(meetings_router, "is_webhook_configured", lambda _kind: False)
    with pytest.raises(HTTPException) as error:
        asyncio.run(meetings_router.schedule_meeting(
            _manual_body(), user={"id": uuid.uuid4()}, db=NoQueryDB(),
        ))
    assert error.value.status_code == 503
    assert "not configured" in error.value.detail


def test_manual_schedule_surfaces_rejected_webhook_and_keeps_record_for_retry(monkeypatch):
    user_id = uuid.UUID("80ae01a0-82ee-495e-934b-6e6a6b3296b7")
    db = FakeMeetingDB(user_id)
    monkeypatch.setattr(meetings_router.uuid, "uuid5", lambda *_args: uuid.UUID("eb6ac684-b7bd-5ae1-9990-a51df5e6ccad"))
    monkeypatch.setattr(meetings_router, "is_webhook_configured", lambda kind: kind == "manual_meetings")
    async def no_conflict(*_args):
        return False
    monkeypatch.setattr(meetings_router, "_has_conflict", no_conflict)
    async def reject(*_args):
        return False
    monkeypatch.setattr(meetings_router, "trigger_webhook", reject)

    with pytest.raises(HTTPException) as error:
        asyncio.run(meetings_router.schedule_meeting(_manual_body(), user={"id": user_id}, db=db))
    assert error.value.status_code == 502
    assert "did not confirm" in error.value.detail
    assert db.row.status == "Failed"
    assert db.commits == 2


def test_manual_schedule_does_not_treat_webhook_acceptance_as_completion(monkeypatch):
    user_id = uuid.UUID("80ae01a0-82ee-495e-934b-6e6a6b3296b7")
    db = FakeMeetingDB(user_id)
    monkeypatch.setattr(meetings_router.uuid, "uuid5", lambda *_args: uuid.UUID("eb6ac684-b7bd-5ae1-9990-a51df5e6ccad"))
    monkeypatch.setattr(meetings_router, "is_webhook_configured", lambda kind: kind == "manual_meetings")
    async def no_conflict(*_args):
        return False
    monkeypatch.setattr(meetings_router, "_has_conflict", no_conflict)
    async def accepted_without_calendar_or_database_confirmation(*_args):
        return True
    monkeypatch.setattr(meetings_router, "trigger_webhook", accepted_without_calendar_or_database_confirmation)

    with pytest.raises(HTTPException) as error:
        asyncio.run(meetings_router.schedule_meeting(_manual_body(), user={"id": user_id}, db=db))
    assert error.value.status_code == 502
    assert "has not confirmed" in error.value.detail

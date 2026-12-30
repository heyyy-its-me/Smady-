"""Signup email OTP lifecycle regression tests using an in-memory DB fake."""
import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response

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
}.items():
    os.environ.setdefault(key, value)

from routers import auth_router  # noqa: E402


class Result:
    def __init__(self, row=None):
        self.row = row

    def first(self):
        return self.row


class SignupDB:
    def __init__(self):
        self.pending = {}
        self.users = {}
        self.customers = {}
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, statement):
        sql = str(statement).lower()
        params = statement.compile().params
        if "pg_advisory_xact_lock" in sql:
            return Result()

        if getattr(statement, "is_select", False):
            table = statement.get_final_froms()[0].name
            email = next((value for key, value in params.items() if "email" in key), None)
            collection = self.users if table == "users" else self.pending
            return Result(collection.get(str(email).lower()))

        if getattr(statement, "is_insert", False):
            table = statement.table.name
            values = params
            if table == "customers":
                row = SimpleNamespace(id=uuid.uuid4(), name=values["name"])
                self.customers[str(row.id)] = row
                return Result(row)
            if table == "users":
                email = values["email"]
                row = SimpleNamespace(
                    id=uuid.uuid4(), email=email, full_name=values["full_name"],
                    password_hash=values["password_hash"], customer_id=values["customer_id"], created_at=None,
                )
                self.users[email] = row
                return Result(row)
            if table == "signup_email_otps":
                values = dict(values)
                values["id"] = values.get("id") or uuid.uuid4()
                row = SimpleNamespace(**values)
                self.pending[row.email] = row
                return Result(row)

        if getattr(statement, "is_update", False):
            table = statement.table.name
            if table == "signup_email_otps":
                row = next((item for item in self.pending.values() if str(item.id) in map(str, params.values())), None)
                if not row:
                    email = next((value for value in params.values() if isinstance(value, str) and "@" in value), None)
                    row = self.pending.get(email)
                if row:
                    for name in ("full_name", "company", "password_hash", "otp_hash", "attempts", "expires_at", "resend_available_at"):
                        if name in params:
                            setattr(row, name, params[name])
            return Result()

        if getattr(statement, "is_delete", False):
            table = statement.table.name
            if table == "signup_email_otps":
                for email, row in list(self.pending.items()):
                    values = list(params.values())
                    if str(row.id) in map(str, values) or (email in values and row.otp_hash in values):
                        self.pending.pop(email, None)
            return Result()
        raise AssertionError(f"Unexpected SQL statement: {sql}")

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def make_request():
    return Request({
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "https",
        "path": "/api/auth/signup", "raw_path": b"/api/auth/signup", "query_string": b"",
        "headers": [], "client": ("127.0.0.1", 1234), "server": ("app.example", 443),
    })


def signup_body(email="otp-user@example.com"):
    return auth_router.SignupRequest(
        fullName="OTP User", email=email, company="OTP Company", password="A-test-passphrase-for-signup-2026"
    )


def configure_test(monkeypatch, codes=None):
    sent_codes = []
    code_values = iter(codes or ["123456", "654321"])

    async def allow_rate_limit(*_args, **_kwargs):
        return None

    async def capture_email(recipient, code, _expiry):
        sent_codes.append((recipient, code))
        return True

    monkeypatch.setattr(auth_router, "enforce_rate_limit", allow_rate_limit)
    monkeypatch.setattr(auth_router, "send_signup_otp_email", capture_email)
    monkeypatch.setattr(auth_router, "_new_signup_otp", lambda: next(code_values))
    monkeypatch.setattr(auth_router, "set_auth_cookies", lambda *_args: None)
    return sent_codes


def begin_signup(db, email="otp-user@example.com"):
    return asyncio.run(auth_router.signup(signup_body(email), make_request(), Response(), db))


def test_signup_sends_code_but_does_not_create_user_until_verified(monkeypatch):
    sent = configure_test(monkeypatch)
    db = SignupDB()

    result = begin_signup(db)

    assert result["verification_required"] is True
    assert sent == [("otp-user@example.com", "123456")]
    assert db.users == {}
    assert "otp-user@example.com" in db.pending


def test_signup_fails_closed_when_existing_email_sender_cannot_send(monkeypatch):
    configure_test(monkeypatch)

    async def unavailable(*_args, **_kwargs):
        return False

    monkeypatch.setattr(auth_router, "send_signup_otp_email", unavailable)
    db = SignupDB()
    with pytest.raises(HTTPException) as error:
        begin_signup(db)

    assert error.value.status_code == 503
    assert db.users == {}
    assert db.pending == {}


def test_valid_signup_code_creates_account_and_consumes_pending_record(monkeypatch):
    configure_test(monkeypatch)
    db = SignupDB()
    begin_signup(db)

    result = asyncio.run(auth_router.verify_signup_otp(
        auth_router.VerifySignupOtpRequest(email="otp-user@example.com", code="123456"),
        make_request(), Response(), db,
    ))

    assert result["email"] == "otp-user@example.com"
    assert "otp-user@example.com" in db.users
    assert db.pending == {}


def test_invalid_signup_code_increments_attempts_without_creating_user(monkeypatch):
    configure_test(monkeypatch)
    db = SignupDB()
    begin_signup(db)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth_router.verify_signup_otp(
            auth_router.VerifySignupOtpRequest(email="otp-user@example.com", code="000000"),
            make_request(), Response(), db,
        ))

    assert error.value.status_code == 400
    assert db.pending["otp-user@example.com"].attempts == 1
    assert db.users == {}


def test_attempt_limit_blocks_signup_after_five_incorrect_codes(monkeypatch):
    configure_test(monkeypatch)
    db = SignupDB()
    begin_signup(db)
    verify_body = auth_router.VerifySignupOtpRequest(email="otp-user@example.com", code="000000")

    for _ in range(auth_router.SIGNUP_OTP_MAX_ATTEMPTS - 1):
        with pytest.raises(HTTPException) as error:
            asyncio.run(auth_router.verify_signup_otp(verify_body, make_request(), Response(), db))
        assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        asyncio.run(auth_router.verify_signup_otp(verify_body, make_request(), Response(), db))

    assert error.value.status_code == 429
    assert db.pending["otp-user@example.com"].attempts == auth_router.SIGNUP_OTP_MAX_ATTEMPTS
    assert db.users == {}


def test_expired_signup_code_cannot_create_account(monkeypatch):
    configure_test(monkeypatch)
    db = SignupDB()
    begin_signup(db)
    db.pending["otp-user@example.com"].expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth_router.verify_signup_otp(
            auth_router.VerifySignupOtpRequest(email="otp-user@example.com", code="123456"),
            make_request(), Response(), db,
        ))

    assert error.value.status_code == 400
    assert db.users == {}
    assert db.pending == {}


def test_resend_replaces_code_resets_attempts_and_keeps_pending_user_uncreated(monkeypatch):
    sent = configure_test(monkeypatch, ["123456", "654321"])
    db = SignupDB()
    begin_signup(db)
    db.pending["otp-user@example.com"].attempts = 2
    db.pending["otp-user@example.com"].resend_available_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    result = asyncio.run(auth_router.resend_signup_otp(
        auth_router.SignupOtpRequest(email="otp-user@example.com"), make_request(), db
    ))

    assert result["resend_available_in"] == auth_router.SIGNUP_OTP_RESEND_COOLDOWN_SECONDS
    assert sent == [("otp-user@example.com", "123456"), ("otp-user@example.com", "654321")]
    assert db.pending["otp-user@example.com"].otp_hash == auth_router._signup_otp_hash("otp-user@example.com", "654321")
    assert db.pending["otp-user@example.com"].attempts == 0
    assert db.users == {}


def test_resend_cooldown_rejects_early_request(monkeypatch):
    sent = configure_test(monkeypatch)
    db = SignupDB()
    begin_signup(db)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth_router.resend_signup_otp(
            auth_router.SignupOtpRequest(email="otp-user@example.com"), make_request(), db
        ))

    assert error.value.status_code == 429
    assert error.value.headers["Retry-After"]
    assert len(sent) == 1

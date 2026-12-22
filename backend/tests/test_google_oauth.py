import asyncio
import os
import sys
from http.cookies import SimpleCookie
from types import SimpleNamespace
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
TEST_SECRET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
for key, value in {
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "PG_DATABASE": "test",
    "DB_SCHEMA": "smady",
    "JWT_SECRET": TEST_SECRET,
    "N8N_CALLBACK_SECRET": TEST_SECRET[::-1],
}.items():
    os.environ.setdefault(key, value)

from routers import google_router, meetings_router, outreach_router  # noqa: E402
import server  # noqa: E402


class NoQueryDatabase:
    def __init__(self):
        self.queries = 0

    async def execute(self, *_args, **_kwargs):
        self.queries += 1
        raise AssertionError("database must not be queried before callback-secret validation")


class FakeMeetingDatabase:
    def __init__(self, row):
        self.row = row
        self.statement = None
        self.commits = 0

    async def execute(self, statement, *_args, **_kwargs):
        self.statement = statement
        return type("Result", (), {"first": lambda _self: self.row})()

    async def commit(self):
        self.commits += 1


class FakeOAuthDatabase:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, statement, *_args, **_kwargs):
        self.statements.append(statement)
        row = next(self.rows, None)
        return type("Result", (), {
            "first": lambda _self: row,
            "scalar_one": lambda _self: row,
        })()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


class FakeGoogleResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class FakeGoogleOAuthClient:
    def __init__(self, token_data, profile):
        self.token_data = token_data
        self.profile = profile

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, url, *, data):
        assert url == google_router.GOOGLE_TOKEN_URL
        assert data["grant_type"] == "authorization_code"
        return FakeGoogleResponse(self.token_data)

    async def get(self, url, *, headers):
        assert url == google_router.GOOGLE_USERINFO_URL
        assert headers["Authorization"].startswith("Bearer ")
        return FakeGoogleResponse(self.profile)


def google_callback_request(intent, user_id=None):
    nonce = "oauth-callback-test-nonce"
    state = google_router._encode_state(intent, nonce, user_id, "/login")
    query = urlencode({"code": "test-auth-code", "state": state})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request({
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": "/api/auth/google/callback",
        "raw_path": b"/api/auth/google/callback",
        "query_string": query.encode(),
        "headers": [(b"cookie", f"{google_router.GOOGLE_STATE_COOKIE}={nonce}".encode())],
        "client": ("127.0.0.1", 12345),
        "server": ("smadyai.com", 443),
    }, receive=receive)


def test_google_oauth_state_is_signed_and_bound_to_cookie_nonce(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    state = google_router._encode_state("connect", "browser-nonce", "user-123", "/signup")
    decoded = google_router._decode_state(state, "browser-nonce")
    assert decoded["intent"] == "connect"
    assert decoded["sub"] == "user-123"
    # Return paths are constrained to known local routes, preventing open redirects.
    assert decoded["return_to"] == "/signup"
    with pytest.raises(google_router.OAuthFlowError):
        google_router._decode_state(state, "attacker-nonce")
    with pytest.raises(google_router.OAuthFlowError):
        google_router._decode_state("tampered", "browser-nonce")


def test_google_tokens_are_encrypted_and_require_the_correct_key():
    cipher = Fernet(Fernet.generate_key())
    encrypted = google_router._encrypt_token(cipher, "refresh-secret-value")
    assert encrypted != "refresh-secret-value"
    assert google_router._decrypt_token(cipher, encrypted) == "refresh-secret-value"
    with pytest.raises(HTTPException) as error:
        google_router._decrypt_token(Fernet(Fernet.generate_key()), encrypted)
    assert error.value.status_code == 503


def test_google_start_builds_consent_url_and_httponly_state_cookie(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://app.example/api/auth/google/callback")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)

    response = asyncio.run(google_router.google_start(
        intent="login", return_to="/signup", frontend_origin="https://app.example", user=None
    ))
    parsed_url = urlparse(response.headers["location"])
    params = parse_qs(parsed_url.query)
    assert parsed_url.netloc == "accounts.google.com"
    assert params["client_id"] == ["test-client-id"]
    assert params["prompt"] == ["select_account"]
    assert params["scope"][0] == google_router.GOOGLE_IDENTITY_SCOPES
    assert "access_type" not in params
    cookie = SimpleCookie()
    cookie.load(response.headers["set-cookie"])
    state_cookie = cookie[google_router.GOOGLE_STATE_COOKIE]
    assert state_cookie["httponly"]
    assert state_cookie["path"] == google_router.GOOGLE_STATE_COOKIE_PATH
    state_payload = google_router._decode_state(params["state"][0], state_cookie.value)
    assert state_payload["return_to"] == "/signup"


@pytest.mark.parametrize("frontend_origin", [None, "https://smady.vercel.app", "https://untrusted.example"])
def test_google_login_start_canonicalizes_before_setting_state_cookie(monkeypatch, frontend_origin):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")

    response = asyncio.run(google_router.google_start(
        intent="login", return_to="/login", frontend_origin=frontend_origin, user=None
    ))

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://smadyai.com/api/auth/google/start?")
    assert "untrusted.example" not in response.headers["location"]
    assert "set-cookie" not in response.headers


def test_google_login_start_sets_state_cookie_only_on_canonical_origin(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)

    response = asyncio.run(google_router.google_start(
        intent="login", frontend_origin="https://smadyai.com", user=None
    ))

    assert urlparse(response.headers["location"]).netloc == "accounts.google.com"
    assert "set-cookie" in response.headers


def test_google_connect_requests_integration_scopes_after_explicit_login(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://app.example/api/auth/google/callback")
    monkeypatch.setenv("GOOGLE_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    response = asyncio.run(google_router.google_start(
        intent="connect", return_to="/profile", user={"id": "user-123"}
    ))
    params = parse_qs(urlparse(response.headers["location"]).query)
    assert google_router.GOOGLE_GMAIL_SCOPE in params["scope"][0]
    assert google_router.GOOGLE_CALENDAR_SCOPE in params["scope"][0]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent select_account"]


def test_google_login_callback_redirects_to_dashboard_and_session_restores(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    monkeypatch.setenv("BILLING_ENFORCEMENT_ENABLED", "false")
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    user = SimpleNamespace(
        id=user_id,
        email="existing-google-user@example.test",
        full_name="Existing Google User",
        customer_id="customer-123",
        created_at=None,
    )
    identity = SimpleNamespace(user_id=user_id, google_sub="existing-google-subject")
    profile = {"email": user.email, "sub": identity.google_sub, "email_verified": True}
    monkeypatch.setattr(
        google_router.httpx,
        "AsyncClient",
        lambda **_kwargs: FakeGoogleOAuthClient({"access_token": "identity-access"}, profile),
    )
    db = FakeOAuthDatabase([identity, user, identity, user, SimpleNamespace(name="Example")])
    server.app.dependency_overrides[google_router.get_db] = lambda: db
    try:
        client = TestClient(server.app, base_url="https://smadyai.com")
        start = client.get(
            "/api/auth/google/start",
            params={"intent": "login", "frontend_origin": "https://smadyai.com"},
            follow_redirects=False,
        )
        assert start.status_code == 302
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

        callback = client.get(
            "/api/auth/google/callback",
            params={"code": "test-auth-code", "state": state},
            follow_redirects=False,
        )
        assert callback.status_code == 302
        assert callback.headers["location"] == "/dashboard?google=connected"
        assert "access_token" in client.cookies
        assert "refresh_token" in client.cookies

        restored_session = client.get("/api/auth/me")
        assert restored_session.status_code == 200
        assert restored_session.json()["id"] == user_id
        assert restored_session.json()["email"] == user.email
        assert not any(
            getattr(statement, "is_insert", False) and statement.table.name == "google_accounts"
            for statement in db.statements
        )
    finally:
        server.app.dependency_overrides.pop(google_router.get_db, None)


def test_first_time_google_user_is_created_and_redirected_to_dashboard(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    user = SimpleNamespace(
        id=user_id,
        email="new-google-user@example.test",
        full_name="New Google User",
        customer_id="customer-456",
        created_at=None,
    )
    profile = {
        "email": user.email,
        "sub": "new-google-subject",
        "email_verified": True,
        "name": user.full_name,
    }
    monkeypatch.setattr(
        google_router.httpx,
        "AsyncClient",
        lambda **_kwargs: FakeGoogleOAuthClient({"access_token": "identity-access"}, profile),
    )
    db = FakeOAuthDatabase([None, None, None, "customer-456", user, None, None])

    response = asyncio.run(google_router.google_callback(
        google_callback_request("login"), db
    ))

    assert response.status_code == 302
    assert response.headers["location"] == "/dashboard?google=connected"
    assert any(cookie.startswith("access_token=") for cookie in response.headers.getlist("set-cookie"))
    assert any(cookie.startswith("refresh_token=") for cookie in response.headers.getlist("set-cookie"))
    inserted_tables = [
        statement.table.name
        for statement in db.statements
        if getattr(statement, "is_insert", False)
    ]
    assert inserted_tables == ["customers", "users", "google_identities"]
    assert "google_accounts" not in inserted_tables
    assert db.commits == 1


def test_cancelled_google_login_redirects_back_with_error(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    nonce = "cancelled-login-test-nonce"
    state = google_router._encode_state("login", nonce, None, "/login")
    db = FakeOAuthDatabase([])
    query = urlencode({"error": "access_denied", "state": state})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request({
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": "/api/auth/google/callback",
        "raw_path": b"/api/auth/google/callback",
        "query_string": query.encode(),
        "headers": [(b"cookie", f"{google_router.GOOGLE_STATE_COOKIE}={nonce}".encode())],
        "client": ("127.0.0.1", 12345),
        "server": ("smadyai.com", 443),
    }, receive=receive)
    response = asyncio.run(google_router.google_callback(request, db))

    assert response.headers["location"].startswith("/login?google=error&reason=consent_denied")
    assert db.statements == []


def test_campaign_api_rejects_without_recipient_opt_in_attestation(monkeypatch):
    async def no_rate_limit(*_args, **_kwargs):
        return None

    monkeypatch.setattr(outreach_router, "enforce_rate_limit", no_rate_limit)
    body = outreach_router.CampaignCreateRequest(name="test", body="test message")
    with pytest.raises(HTTPException) as error:
        asyncio.run(outreach_router.create_campaign(
            body,
            user={"id": "user-123", "customer_id": "customer-123"},
            db=NoQueryDatabase(),
        ))
    assert error.value.status_code == 400
    assert "opted in" in error.value.detail


def test_n8n_token_endpoint_rejects_bad_callback_secret_before_database_access(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    db = NoQueryDatabase()
    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id="6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"),
            Response(),
            "wrong-secret",
            db,
        ))
    assert error.value.status_code == 401
    assert db.queries == 0


def test_n8n_token_entitlement_is_checked_against_individual_user_id(monkeypatch):
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    customer_id = "0f11edc7-dd88-4c45-9437-c89da84d2774"
    cipher = Fernet(Fernet.generate_key())
    now = google_router.datetime.now(google_router.timezone.utc)
    account = SimpleNamespace(
        scopes=" ".join(google_router.GOOGLE_FULL_ACCESS_SCOPES),
        access_token_encrypted=google_router._encrypt_token(cipher, "calendar-access-token"),
        token_expires_at=now + google_router.timedelta(hours=1),
    )

    class TokenDatabase:
        async def execute(self, statement):
            if "customer_id" in str(statement):
                user_row = SimpleNamespace(customer_id=customer_id)
                return SimpleNamespace(first=lambda: user_row)
            if "google_accounts" in str(statement):
                return SimpleNamespace(first=lambda: account)
            else:
                user_row = SimpleNamespace(id=user_id)
                return SimpleNamespace(first=lambda: user_row)

    db = TokenDatabase()
    entitlement_checks = []

    async def allow_user(_db, checked_id):
        entitlement_checks.append(checked_id)
        return True

    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    monkeypatch.setattr(google_router, "user_has_subscription_access", allow_user)
    monkeypatch.setattr(
        google_router,
        "_google_settings",
        lambda **_kwargs: ("client-id", "client-secret", "https://app.example/callback", cipher),
    )
    response = Response()
    result = asyncio.run(google_router.n8n_google_token(
        google_router.N8NTokenRequest(user_id=user_id), response, TEST_SECRET[::-1], db,
    ))

    assert entitlement_checks == [user_id]
    assert result["access_token"] == "calendar-access-token"
    assert result["scope"] == account.scopes
    assert response.headers["cache-control"] == "no-store"


def test_n8n_token_rejects_when_individual_user_is_not_entitled(monkeypatch):
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"

    class UserOnlyDatabase:
        async def execute(self, _statement):
            return SimpleNamespace(first=lambda: SimpleNamespace(id=user_id))

    async def deny_user(_db, checked_id):
        assert checked_id == user_id
        return False

    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    monkeypatch.setattr(google_router, "user_has_subscription_access", deny_user)
    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id=user_id), Response(), TEST_SECRET[::-1], UserOnlyDatabase(),
        ))
    assert error.value.status_code == 402


def test_google_meeting_callback_updates_only_the_matching_user_meeting(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    meeting_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    user_id = "0f11edc7-dd88-4c45-9437-c89da84d2774"
    row = SimpleNamespace(
        id=meeting_id,
        user_id=user_id,
        request_id=None,
        lead_name="Test Lead",
        lead_email="lead@example.com",
        meeting_date=None,
        meeting_link="https://meet.google.com/abc-defg-hij",
        status="Confirmed",
        source="manual",
        notes=None,
        created_at=None,
    )
    db = FakeMeetingDatabase(row)
    result = asyncio.run(meetings_router.google_event_callback(
        meetings_router.GoogleMeetingResultRequest(
            meeting_id=meeting_id,
            user_id=user_id,
            meeting_link=row.meeting_link,
        ),
        TEST_SECRET[::-1],
        db,
    ))
    assert result["meeting_link"] == row.meeting_link
    assert result["status"] == "Confirmed"
    query = str(db.statement).lower()
    assert "meetings.id" in query and "meetings.user_id" in query
    assert db.commits == 1

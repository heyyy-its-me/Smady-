import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from types import SimpleNamespace
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.responses import Response
from starlette.requests import Request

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
        self.statements = []
        self.commits = 0

    async def execute(self, statement, *_args, **_kwargs):
        self.statement = statement
        self.statements.append(statement)
        return type("Result", (), {"first": lambda _self: self.row})()

    async def commit(self):
        self.commits += 1


class FakeTokenResult:
    def __init__(self, row=None):
        self.row = row

    def first(self):
        return self.row


class FakeTokenDatabase:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, statement):
        self.statements.append(statement)
        if getattr(statement, "is_select", False):
            return FakeTokenResult(next(self.rows, None))
        return FakeTokenResult()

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
    request = Request(
        {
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
            "server": ("test", 443),
        },
        receive=receive,
    )
    return request


def google_callback_request_with_query(query_values, *, nonce="oauth-callback-test-nonce"):
    query = urlencode(query_values)
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    return Request(
        {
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
            "server": ("test", 443),
        },
        receive=receive,
    )


def test_n8n_token_and_google_event_callback_routes_are_registered():
    required = {
        ("/api/integrations/google/n8n-token", "POST"),
        ("/api/meetings/google-event-callback", "POST"),
    }
    registered = [
        (path, method.upper())
        for path, operations in server.app.openapi()["paths"].items()
        for method in operations
        if (path, method.upper()) in required
    ]
    assert set(registered) == required
    assert len(registered) == len(required)


def configure_google_token_endpoint(monkeypatch):
    key = Fernet.generate_key()
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://app.example/api/auth/google/callback")
    monkeypatch.setenv("GOOGLE_TOKEN_ENCRYPTION_KEY", key.decode())
    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    async def subscription_access(_db, _customer_id):
        return True
    monkeypatch.setattr(google_router, "customer_has_subscription_access", subscription_access)
    return Fernet(key)


def google_account_row(cipher, user_id, *, scopes=None, access_token="stored-access", expires_at=None):
    granted_scopes = scopes or f"{google_router.GOOGLE_GMAIL_SCOPE} {google_router.GOOGLE_CALENDAR_SCOPE}"
    return SimpleNamespace(
        user_id=user_id,
        scopes=granted_scopes,
        access_token_encrypted=google_router._encrypt_token(cipher, access_token) if access_token else None,
        refresh_token_encrypted=google_router._encrypt_token(cipher, "stored-refresh"),
        token_expires_at=expires_at,
    )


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
        intent="login",
        return_to="/signup",
        frontend_origin="https://app.example",
        user=None,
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


def test_google_login_start_canonicalizes_before_setting_state_cookie(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")

    response = asyncio.run(google_router.google_start(
        intent="login",
        return_to="/signup",
        frontend_origin="https://smady.vercel.app",
        user=None,
    ))

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://smadyai.com/api/auth/google/start?intent=login&return_to=%2Fsignup"
        "&frontend_origin=https%3A%2F%2Fsmadyai.com"
    )
    assert "set-cookie" not in response.headers


def test_google_login_start_canonicalizes_when_frontend_origin_is_missing(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")

    response = asyncio.run(google_router.google_start(
        intent="login", return_to="/login", user=None
    ))

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://smadyai.com/api/auth/google/start?intent=login&return_to=%2Flogin"
        "&frontend_origin=https%3A%2F%2Fsmadyai.com"
    )
    assert "set-cookie" not in response.headers
    canonical_origin = parse_qs(urlparse(response.headers["location"]).query)["frontend_origin"][0]
    canonical_start = asyncio.run(google_router.google_start(
        intent="login", return_to="/login", frontend_origin=canonical_origin, user=None
    ))
    assert urlparse(canonical_start.headers["location"]).netloc == "accounts.google.com"
    state_cookie = SimpleCookie()
    state_cookie.load(canonical_start.headers["set-cookie"])
    assert state_cookie[google_router.GOOGLE_STATE_COOKIE].value
    assert state_cookie[google_router.GOOGLE_STATE_COOKIE]["domain"] == ""


def test_google_login_start_ignores_arbitrary_origin_as_redirect_destination(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")

    response = asyncio.run(google_router.google_start(
        intent="login",
        return_to="/login",
        frontend_origin="https://attacker.example",
        user=None,
    ))

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://smadyai.com/api/auth/google/start?")
    assert "attacker.example" not in response.headers["location"]
    assert "set-cookie" not in response.headers


def test_google_login_start_on_callback_origin_creates_state_cookie(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://smadyai.com/api/auth/google/callback")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)

    response = asyncio.run(google_router.google_start(
        intent="login",
        return_to="/login",
        frontend_origin="https://smadyai.com",
        user=None,
    ))

    assert response.status_code == 302
    assert urlparse(response.headers["location"]).netloc == "accounts.google.com"
    assert "set-cookie" in response.headers
    state_cookie = SimpleCookie()
    state_cookie.load(response.headers["set-cookie"])
    assert state_cookie[google_router.GOOGLE_STATE_COOKIE]["domain"] == ""
    # The frontend reaches this route on the configured callback host, so this
    # host-only cookie is scoped to that same canonical callback host.
    assert state_cookie[google_router.GOOGLE_STATE_COOKIE]["path"] == google_router.GOOGLE_STATE_COOKIE_PATH


def test_google_connect_requests_integration_scopes_after_explicit_login(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://app.example/api/auth/google/callback")
    monkeypatch.setenv("GOOGLE_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    subscription_checks = []

    async def no_subscription_access(_db, _customer_id):
        subscription_checks.append(True)
        return False

    monkeypatch.setattr(google_router, "customer_has_subscription_access", no_subscription_access)
    response = asyncio.run(google_router.google_start(
        intent="connect", return_to="/profile", user={"id": "user-123"}
    ))
    assert response.status_code == 302
    params = parse_qs(urlparse(response.headers["location"]).query)
    assert google_router.GOOGLE_GMAIL_SCOPE in params["scope"][0]
    assert google_router.GOOGLE_CALENDAR_SCOPE in params["scope"][0]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent select_account"]
    state_cookie = SimpleCookie()
    state_cookie.load(response.headers["set-cookie"])
    state = google_router._decode_state(
        params["state"][0], state_cookie[google_router.GOOGLE_STATE_COOKIE].value
    )
    assert state["intent"] == "connect"
    assert state["sub"] == "user-123"
    assert subscription_checks == []


def test_google_connect_still_requires_an_authenticated_user():
    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.google_start(intent="connect", user=None))
    assert error.value.status_code == 401


def test_google_login_alone_does_not_create_a_gmail_calendar_connection(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://app.example/api/auth/google/callback")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    user = SimpleNamespace(id=user_id, email="oauth-user@example.test")
    profile = {"email": user.email, "sub": "google-login-subject", "email_verified": True}
    monkeypatch.setattr(
        google_router.httpx,
        "AsyncClient",
        lambda **_kwargs: FakeGoogleOAuthClient({"access_token": "identity-only-access"}, profile),
    )
    db = FakeTokenDatabase([None, None, user, None, None])

    response = asyncio.run(google_router.google_callback(google_callback_request("login"), db))

    inserted_tables = [
        statement.table.name
        for statement in db.statements
        if getattr(statement, "is_insert", False)
    ]
    assert response.headers["location"] == "/dashboard?google=connected"
    auth_cookies = response.headers.getlist("set-cookie")
    assert any(cookie.startswith("access_token=") and "httponly" in cookie.lower() for cookie in auth_cookies)
    assert any(cookie.startswith("refresh_token=") and "httponly" in cookie.lower() for cookie in auth_cookies)
    assert inserted_tables == ["google_identities"]
    assert db.commits == 1

    configure_google_token_endpoint(monkeypatch)
    token_db = FakeTokenDatabase([SimpleNamespace(customer_id="test-customer"), None])
    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id=user_id),
            Response(),
            TEST_SECRET[::-1],
            token_db,
        ))
    assert error.value.status_code == 404
    assert error.value.detail == "Google is not connected for this user"


def test_google_connect_stores_account_for_the_state_user_and_token_endpoint_reads_it(monkeypatch):
    cipher = configure_google_token_endpoint(monkeypatch)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    user = SimpleNamespace(id=user_id, email="oauth-user@example.test")
    identity = SimpleNamespace(user_id=user_id, google_sub="google-connected-subject")
    scopes = google_router.GOOGLE_INTEGRATION_SCOPES
    token_data = {
        "access_token": "connected-access",
        "refresh_token": "connected-refresh",
        "expires_in": 3600,
        "scope": scopes,
    }
    profile = {"email": user.email, "sub": identity.google_sub, "email_verified": True}
    monkeypatch.setattr(
        google_router.httpx,
        "AsyncClient",
        lambda **_kwargs: FakeGoogleOAuthClient(token_data, profile),
    )
    db = FakeTokenDatabase([None, identity, user, user, None])

    response = asyncio.run(
        google_router.google_callback(google_callback_request("connect", user_id), db)
    )

    account_insert = next(
        statement for statement in db.statements
        if getattr(statement, "is_insert", False)
        and statement.table.name == "google_accounts"
    )
    stored = account_insert.compile().params
    assert response.headers["location"] == "/profile?google=connected"
    assert str(stored["user_id"]) == user_id
    assert cipher.decrypt(stored["access_token_encrypted"].encode()).decode() == "connected-access"
    assert cipher.decrypt(stored["refresh_token_encrypted"].encode()).decode() == "connected-refresh"
    assert db.commits == 1

    account = SimpleNamespace(
        user_id=stored["user_id"],
        scopes=stored["scopes"],
        access_token_encrypted=stored["access_token_encrypted"],
        refresh_token_encrypted=stored["refresh_token_encrypted"],
        token_expires_at=stored["token_expires_at"],
    )
    token_db = FakeTokenDatabase([SimpleNamespace(customer_id="test-customer"), account])
    token_response = asyncio.run(google_router.n8n_google_token(
        google_router.N8NTokenRequest(user_id=user_id),
        Response(),
        TEST_SECRET[::-1],
        token_db,
    ))
    assert token_response["access_token"] == "connected-access"
    assert token_response["scope"] == scopes
    user_query_params = token_db.statements[0].compile().params
    account_query_params = token_db.statements[1].compile().params
    assert any(str(value) == user_id for value in user_query_params.values())
    assert any(str(value) == user_id for value in account_query_params.values())


def test_google_connect_rejects_callback_missing_required_scopes_without_storing_credentials(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://app.example/api/auth/google/callback")
    monkeypatch.setenv("GOOGLE_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    nonce = "oauth-callback-test-nonce"
    state = google_router._encode_state("connect", nonce, user_id, "/profile")
    token_data = {
        "access_token": "partial-scope-access",
        "refresh_token": "partial-scope-refresh",
        "expires_in": 3600,
        "scope": google_router.GOOGLE_GMAIL_SCOPE,
    }
    profile = {"email": "oauth-user@example.test", "sub": "google-connected-subject", "email_verified": True}
    monkeypatch.setattr(
        google_router.httpx,
        "AsyncClient",
        lambda **_kwargs: FakeGoogleOAuthClient(token_data, profile),
    )
    user = SimpleNamespace(id=user_id, email=profile["email"])
    identity = SimpleNamespace(user_id=user_id, google_sub=profile["sub"])
    db = FakeTokenDatabase([None, identity, user, user, None])

    response = asyncio.run(google_router.google_callback(
        google_callback_request_with_query({"code": "auth-code", "state": state}, nonce=nonce), db
    ))

    assert response.headers["location"] == "/profile?google=error&reason=required_scopes_missing"
    assert not any(
        getattr(statement, "is_insert", False) and statement.table.name == "google_accounts"
        for statement in db.statements
    )
    assert db.commits == 0
    assert db.rollbacks == 1


@pytest.mark.parametrize(
    "query_values, expected_reason",
    [
        ({"error": "access_denied", "state": "valid-state"}, "consent_denied"),
        ({"code": "auth-code", "state": "tampered-state"}, "oauth_state_invalid"),
    ],
)
def test_google_connect_denial_and_invalid_state_return_safe_profile_errors(
    monkeypatch, query_values, expected_reason
):
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    db = FakeTokenDatabase([])
    nonce = "oauth-callback-test-nonce"
    if expected_reason == "consent_denied":
        query_values = {
            **query_values,
            "state": google_router._encode_state(
                "connect", nonce, "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831", "/profile"
            ),
        }
    response = asyncio.run(google_router.google_callback(
        google_callback_request_with_query(query_values, nonce=nonce), db
    ))
    expected_path = "/profile" if expected_reason == "consent_denied" else "/login"
    assert response.headers["location"].startswith(f"{expected_path}?google=error&reason=")
    assert expected_reason in response.headers["location"]
    assert db.statements == []
    assert db.rollbacks == 1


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


@pytest.mark.parametrize("callback_secret", [None, "wrong-secret"])
def test_n8n_token_endpoint_rejects_missing_or_bad_callback_secret_before_database_access(
    monkeypatch, callback_secret
):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    db = NoQueryDatabase()
    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id="6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"),
            Response(),
            callback_secret,
            db,
        ))
    assert error.value.status_code == 401
    assert db.queries == 0


def test_n8n_token_request_rejects_invalid_user_id():
    with pytest.raises(ValidationError):
        google_router.N8NTokenRequest(user_id="not-a-uuid")


def test_n8n_token_endpoint_returns_not_found_for_unknown_user(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    db = FakeTokenDatabase([None])
    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id="6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"),
            Response(),
            TEST_SECRET[::-1],
            db,
        ))
    assert error.value.status_code == 404
    assert len(db.statements) == 1


def test_n8n_token_endpoint_returns_the_requested_users_unexpired_google_token(monkeypatch):
    cipher = configure_google_token_endpoint(monkeypatch)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    row = google_account_row(cipher, user_id, expires_at=expires_at)
    db = FakeTokenDatabase([SimpleNamespace(customer_id="customer-for-user"), row])
    response = Response()
    checked_customer_ids = []

    async def check_subscription(_db, customer_id):
        checked_customer_ids.append(customer_id)
        return True

    monkeypatch.setattr(google_router, "customer_has_subscription_access", check_subscription)

    result = asyncio.run(google_router.n8n_google_token(
        google_router.N8NTokenRequest(user_id=user_id), response, TEST_SECRET[::-1], db
    ))

    assert result == {
        "access_token": "stored-access",
        "token_type": "Bearer",
        "expires_at": expires_at.isoformat(),
        "scope": row.scopes,
    }
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"
    assert checked_customer_ids == ["customer-for-user"]
    assert len(db.statements) == 2
    assert db.commits == 0


def test_n8n_token_endpoint_refreshes_expired_token_and_persists_encrypted_value(monkeypatch):
    cipher = configure_google_token_endpoint(monkeypatch)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    row = google_account_row(cipher, user_id, access_token=None, expires_at=datetime.now(timezone.utc))
    db = FakeTokenDatabase([SimpleNamespace(customer_id="customer-for-user"), row])
    refresh_request = {}

    class RefreshResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"access_token": "fresh-access", "expires_in": 1800}

    class FakeGoogleClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, *, data):
            refresh_request["url"] = url
            refresh_request["data"] = data
            return RefreshResponse()

    monkeypatch.setattr(google_router.httpx, "AsyncClient", lambda **_kwargs: FakeGoogleClient())
    response = Response()
    result = asyncio.run(google_router.n8n_google_token(
        google_router.N8NTokenRequest(user_id=user_id), response, TEST_SECRET[::-1], db
    ))

    assert result["access_token"] == "fresh-access"
    assert result["token_type"] == "Bearer"
    assert set(result["scope"].split()) == google_router.GOOGLE_FULL_ACCESS_SCOPES
    assert refresh_request["url"] == google_router.GOOGLE_TOKEN_URL
    assert refresh_request["data"]["grant_type"] == "refresh_token"
    assert refresh_request["data"]["refresh_token"] == "stored-refresh"
    assert db.commits == 1
    update_statement = db.statements[-1]
    compiled = update_statement.compile()
    encrypted_access = compiled.params["access_token_encrypted"]
    assert cipher.decrypt(encrypted_access.encode()).decode() == "fresh-access"
    assert encrypted_access != "fresh-access"
    assert "user_id" in str(update_statement)


def test_n8n_token_endpoint_requires_both_gmail_and_calendar_scopes(monkeypatch):
    cipher = configure_google_token_endpoint(monkeypatch)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    row = google_account_row(cipher, user_id, scopes=google_router.GOOGLE_GMAIL_SCOPE)
    db = FakeTokenDatabase([SimpleNamespace(customer_id="customer-for-user"), row])

    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id=user_id), Response(), TEST_SECRET[::-1], db
        ))
    assert error.value.status_code == 409
    assert len(db.statements) == 2
    assert db.commits == 0


def test_n8n_token_endpoint_returns_not_found_when_user_has_no_google_authorization(monkeypatch):
    configure_google_token_endpoint(monkeypatch)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    db = FakeTokenDatabase([SimpleNamespace(customer_id="customer-for-user"), None])

    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id=user_id), Response(), TEST_SECRET[::-1], db
        ))
    assert error.value.status_code == 404
    assert "not connected" in error.value.detail
    assert db.commits == 0


def test_n8n_token_endpoint_keeps_subscription_enforcement(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    async def no_subscription_access(_db, _customer_id):
        return False

    monkeypatch.setattr(google_router, "customer_has_subscription_access", no_subscription_access)
    db = FakeTokenDatabase([SimpleNamespace(customer_id="customer-without-access")])

    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id="6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"),
            Response(),
            TEST_SECRET[::-1],
            db,
        ))

    assert error.value.status_code == 402
    assert len(db.statements) == 1


def test_n8n_token_endpoint_maps_revoked_refresh_token_to_reconnect(monkeypatch):
    cipher = configure_google_token_endpoint(monkeypatch)
    user_id = "6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831"
    row = google_account_row(cipher, user_id, access_token=None, expires_at=datetime.now(timezone.utc))
    db = FakeTokenDatabase([SimpleNamespace(customer_id="customer-for-user"), row])

    class RevokedResponse:
        status_code = 400

    class FakeGoogleClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, *_args, **_kwargs):
            return RevokedResponse()

    monkeypatch.setattr(google_router.httpx, "AsyncClient", lambda **_kwargs: FakeGoogleClient())
    with pytest.raises(HTTPException) as error:
        asyncio.run(google_router.n8n_google_token(
            google_router.N8NTokenRequest(user_id=user_id), Response(), TEST_SECRET[::-1], db
        ))
    assert error.value.status_code == 409
    assert "reconnect Google" in error.value.detail
    assert db.commits == 0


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
    body = meetings_router.GoogleMeetingResultRequest(
        meeting_id=meeting_id,
        user_id=user_id,
        meeting_link=row.meeting_link,
    )
    result = asyncio.run(meetings_router.google_event_callback(body, TEST_SECRET[::-1], db))
    # A retried n8n callback updates the same row again; it never inserts a duplicate.
    asyncio.run(meetings_router.google_event_callback(body, TEST_SECRET[::-1], db))
    assert result["meeting_link"] == row.meeting_link
    assert result["status"] == "Confirmed"
    query = str(db.statement).lower()
    assert "meetings.id" in query and "meetings.user_id" in query
    assert len(db.statements) == 2
    assert all("update" in str(statement).lower() for statement in db.statements)
    assert all("insert" not in str(statement).lower() for statement in db.statements)
    assert db.commits == 2


def test_google_meeting_callback_rejects_missing_or_invalid_secret_before_database_access(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", TEST_SECRET[::-1])
    db = NoQueryDatabase()
    body = meetings_router.GoogleMeetingResultRequest(
        meeting_id="6c2f34d8-e5f4-4c2e-b3e2-c51e537c7831",
        user_id="0f11edc7-dd88-4c45-9437-c89da84d2774",
        meeting_link="https://meet.google.com/abc-defg-hij",
    )
    for secret in (None, "wrong-secret"):
        with pytest.raises(HTTPException) as error:
            asyncio.run(meetings_router.google_event_callback(body, secret, db))
        assert error.value.status_code == 401
    assert db.queries == 0

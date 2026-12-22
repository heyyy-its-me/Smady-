import asyncio
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

import webhooks  # noqa: E402


@pytest.mark.parametrize("kind", ["leads", "outreach"])
def test_protected_workflow_triggers_send_callback_secret(monkeypatch, kind):
    captured = {}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, *, json, headers):
            captured.update(url=url, payload=json, headers=headers)
            return type("Response", (), {"status_code": 200})()

    monkeypatch.setenv(webhooks.WEBHOOK_ENV_MAP[kind], "https://n8n.example/webhook/test")
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "test-callback-secret")
    monkeypatch.setattr(webhooks.httpx, "AsyncClient", lambda **_kwargs: Client())

    assert asyncio.run(webhooks.trigger_webhook(kind, {"request_id": "request-1"})) is True
    assert captured["headers"] == {"X-Callback-Secret": "test-callback-secret"}
    assert captured["payload"] == {"request_id": "request-1"}


def test_protected_workflow_trigger_fails_closed_without_callback_secret(monkeypatch):
    calls = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, *_args, **_kwargs):
            calls.append("post")
            return type("Response", (), {"status_code": 200})()

    monkeypatch.setenv("N8N_LEADS_WEBHOOK_URL", "https://n8n.example/webhook/test")
    monkeypatch.delenv("N8N_CALLBACK_SECRET", raising=False)
    monkeypatch.setattr(webhooks.httpx, "AsyncClient", lambda **_kwargs: Client())

    assert asyncio.run(webhooks.trigger_webhook("leads", {"request_id": "request-1"})) is False
    assert calls == []

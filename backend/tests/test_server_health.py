import asyncio
import json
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
    "DB_SCHEMA": "smady",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
}.items():
    os.environ.setdefault(key, value)

import server  # noqa: E402


def test_live_health_does_not_depend_on_database():
    assert asyncio.run(server.health_live()) == {"status": "ok"}


def test_ready_health_returns_ready_when_database_query_succeeds(monkeypatch):
    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def execute(self, statement):
            assert str(statement) == "SELECT 1"

    monkeypatch.setattr(server, "engine", SimpleNamespace(connect=lambda: Connection()))
    assert asyncio.run(server.health_ready()) == {"status": "ready"}


def test_ready_health_hides_database_errors_and_returns_503(monkeypatch):
    class Connection:
        async def __aenter__(self):
            raise RuntimeError("sensitive connection detail")

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(server, "engine", SimpleNamespace(connect=lambda: Connection()))
    response = asyncio.run(server.health_ready())
    assert response.status_code == 503
    assert json.loads(response.body) == {"status": "not_ready"}
    assert b"sensitive connection detail" not in response.body

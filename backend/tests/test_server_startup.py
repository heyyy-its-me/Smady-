"""Backend module import and public webhook route registration checks."""
import os
import sys
import asyncio
from pathlib import Path
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "public",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
    "N8N_CALLBACK_SECRET": "local-test-callback-secret-never-use-in-production-0123456789abcdef",
    "CORS_ORIGINS": "https://smadyai.com",
    "APP_ENV": "development",
}.items():
    os.environ.setdefault(key, value)


def test_server_imports_and_registers_stripe_webhook_routes():
    import server
    paths = server.app.openapi()["paths"]
    assert "/api/stripe/webhook" in paths
    assert "/api/billing/webhook" in paths


def test_server_lifespan_runs_without_removed_cutover_validator(monkeypatch):
    import server
    async def no_database(): pass
    async def no_dispose(): pass
    monkeypatch.setattr(server, "init_db", no_database)
    monkeypatch.setattr(server, "engine", SimpleNamespace(dispose=no_dispose))

    async def enter_and_exit_lifespan():
        async with server.lifespan(server.app):
            pass

    asyncio.run(enter_and_exit_lifespan())

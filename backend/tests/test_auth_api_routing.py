"""Regression checks for Vercel forwarding and FastAPI auth route paths."""
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_vercel_forwards_api_requests_to_render_before_spa_fallback():
    config = json.loads((REPO_ROOT / "frontend" / "vercel.json").read_text(encoding="utf-8"))
    rewrites = config["rewrites"]
    api_rewrite = next((rule for rule in rewrites if rule["source"] == "/api/:path*"), None)
    assert api_rewrite == {
        "source": "/api/:path*",
        "destination": "https://smady.onrender.com/api/:path*",
    }
    assert rewrites.index(api_rewrite) < next(
        index for index, rule in enumerate(rewrites) if rule["destination"] == "/index.html"
    )


def test_frontend_auth_calls_match_mounted_fastapi_endpoints():
    import os
    import sys
    backend_dir = REPO_ROOT / "backend"
    sys.path.insert(0, str(backend_dir))
    for key, value in {
        "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
        "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "public",
        "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
        "N8N_CALLBACK_SECRET": "local-test-callback-secret-never-use-in-production-0123456789abcdef",
        "CORS_ORIGINS": "https://smadyai.com", "APP_ENV": "development",
    }.items():
        os.environ.setdefault(key, value)
    import server

    paths = server.app.openapi()["paths"]
    assert "post" in paths["/api/auth/signup"]
    assert "post" in paths["/api/auth/login"]
    assert "get" in paths["/api/auth/google/start"]

    auth_context = (REPO_ROOT / "frontend" / "src" / "context" / "AuthContext.tsx").read_text(encoding="utf-8")
    assert 'api.post("/auth/signup"' in auth_context
    assert 'api.post("/auth/login"' in auth_context
    assert 'export const API_BASE = "/api"' in (REPO_ROOT / "frontend" / "src" / "lib" / "api.ts").read_text(encoding="utf-8")

    google_login = (REPO_ROOT / "frontend" / "src" / "pages" / "Login.tsx").read_text(encoding="utf-8")
    assert "/api/auth/google/start?" in google_login

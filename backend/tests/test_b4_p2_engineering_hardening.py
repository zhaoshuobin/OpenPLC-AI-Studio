"""Batch 4 P2 Engineering, Concurrency, SQLite, Container & Proxy Hardening Tests (B4-01 ~ B4-03)."""
from __future__ import annotations

import asyncio
import time
from collections import deque

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.requests import Request

from app import auth, config, database
from app.exceptions import AppError
from tests.conftest import login_bearer_headers


def test_b4_01_rate_limiter_proxy_header_toggle_and_expired_bucket_eviction(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """B4-01: TRUST_PROXY_HEADERS controls X-Forwarded-For trust; expired buckets are evicted."""
    auth.reset_rate_limiter()
    monkeypatch.setattr(config, "AUTH_LOGIN_RATE_LIMIT", 2)

    # 1. TRUST_PROXY_HEADERS=False (default): forged X-Forwarded-For headers MUST be ignored
    monkeypatch.setattr(config, "TRUST_PROXY_HEADERS", False)
    r1 = client.post("/api/auth/login", headers={"X-Forwarded-For": "1.1.1.1"}, json={"username": "admin", "password": "bad"})
    r2 = client.post("/api/auth/login", headers={"X-Forwarded-For": "2.2.2.2"}, json={"username": "admin", "password": "bad"})
    r3 = client.post("/api/auth/login", headers={"X-Forwarded-For": "3.3.3.3"}, json={"username": "admin", "password": "bad"})
    assert r1.status_code == 401
    assert r2.status_code == 401
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "RATE_LIMITED"

    # 2. TRUST_PROXY_HEADERS=True: distinct X-Forwarded-For client IPs are rate-limited independently
    auth.reset_rate_limiter()
    monkeypatch.setattr(config, "TRUST_PROXY_HEADERS", True)
    for ip in ("198.51.100.10", "198.51.100.20"):
        assert client.post("/api/auth/login", headers={"X-Forwarded-For": f"{ip}, 10.0.0.1"}, json={"username": "admin", "password": "bad"}).status_code == 401
        assert client.post("/api/auth/login", headers={"X-Forwarded-For": f"{ip}, 10.0.0.1"}, json={"username": "admin", "password": "bad"}).status_code == 401
        assert client.post("/api/auth/login", headers={"X-Forwarded-For": f"{ip}, 10.0.0.1"}, json={"username": "admin", "password": "bad"}).status_code == 429

    # 3. Expired bucket eviction prevents unbounded memory growth
    auth.reset_rate_limiter()
    monkeypatch.setattr(config, "RATE_LIMIT_MAX_BUCKETS", 3)
    stale_ts = time.monotonic() - 120.0
    with auth._rate_lock:
        auth._rate_buckets[("stale-ip-1", "auth_login")] = deque([stale_ts])
        auth._rate_buckets[("stale-ip-2", "auth_login")] = deque([stale_ts])
        auth._rate_buckets[("stale-ip-3", "auth_login")] = deque([stale_ts])
        assert len(auth._rate_buckets) == 3

    # Trigger lazy sweep via a fresh request (len == 3 >= RATE_LIMIT_MAX_BUCKETS)
    r_fresh = client.post("/api/auth/login", headers={"X-Forwarded-For": "203.0.113.9"}, json={"username": "admin", "password": "bad"})
    assert r_fresh.status_code == 401
    with auth._rate_lock:
        assert ("stale-ip-1", "auth_login") not in auth._rate_buckets
        assert ("stale-ip-2", "auth_login") not in auth._rate_buckets
        assert ("stale-ip-3", "auth_login") not in auth._rate_buckets
        assert ("203.0.113.9", "auth_login") in auth._rate_buckets

    # Explicit prune after window expires empties remaining bucket
    evicted = auth.prune_expired_rate_buckets(now=time.monotonic() + 120.0)
    assert evicted >= 1
    with auth._rate_lock:
        assert len(auth._rate_buckets) == 0


def test_b4_02_sqlite_busy_timeout_async_byok_dns_and_scoped_billing_query(client: TestClient):
    """B4-02: PRAGMA busy_timeout=5000 active, extract_byok_config_async validates SSRF, billing calls returns usernames."""
    # 1. Verify SQLite PRAGMA busy_timeout == 5000
    with database.engine.connect() as conn:
        timeout_ms = conn.execute(text("PRAGMA busy_timeout;")).scalar()
        assert int(timeout_ms) == 5000

    # 2. Verify extract_byok_config_async works via asyncio.to_thread and blocks unsafe URLs
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/agent/chat",
        "headers": [
            (b"x-llm-api-key", b"sk-byok-test-async-123456"),
            (b"x-llm-base-url", b"https://127.0.0.1/v1"),
        ],
    }
    req = Request(scope)
    with pytest.raises(AppError) as exc_info:
        asyncio.run(auth.extract_byok_config_async(req))
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "UNSAFE_BASE_URL"

    # 3. Verify /api/billing/calls resolves usernames accurately via scoped IN query
    hb = login_bearer_headers(client, "admin", "admin123")
    assert client.post("/api/agent/chat", headers=hb, json={"message": "billing username check", "provider": "mock_plc"}).status_code == 200
    r_calls = client.get("/api/billing/calls", headers=hb)
    assert r_calls.status_code == 200
    items = r_calls.json()["items"]
    assert len(items) >= 1
    assert items[0]["username"] == "admin"


def test_b4_03_dockerfile_non_root_and_compose_env_passthrough():
    """B4-03: Dockerfile runs as non-root appuser with HEALTHCHECK; compose passes APP_ENV & TRUST_PROXY_HEADERS."""
    dockerfile = (config.ROOT_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM node:20-alpine" in dockerfile
    assert "FROM python:3.11-slim" in dockerfile
    assert "USER appuser" in dockerfile
    assert "HEALTHCHECK" in dockerfile

    compose = (config.ROOT_DIR / "docker-compose.yml").read_text(encoding="utf-8")
    assert "APP_ENV=${APP_ENV:-development}" in compose
    assert "TRUST_PROXY_HEADERS=${TRUST_PROXY_HEADERS:-false}" in compose

"""Batch 5 Production Release Hardening Tests (B5-01 ~ B5-04)."""
from __future__ import annotations

import json
import socket
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import auth, config, database, seed
from app.main import create_app
from app.models import Project, ProjectMember, User
from app.seed import DEFAULT_CAPABILITY
from app.services.llm_service import PinnedIPTransport, validate_micropython_code
from app.services.review_service import _deterministic_review_checks
from tests.conftest import login_bearer_headers


def test_b5_01_ast_adc_pwm_var_whitelist_and_watchdog_while_variants():
    """B5-01: ADC/PWM accept only single-bound Pin vars or whitelisted int constants; while 1:/while not False: checked."""
    # 1. Reassigned variable passed to ADC -> rejected
    rep_reassign = validate_micropython_code(
        "from machine import ADC\nx = 1\nx = 99\nADC(x)\n",
        {"bindings": []},
        DEFAULT_CAPABILITY,
    )
    assert rep_reassign["passed"] is False

    # 2. Function parameter passed to ADC -> rejected
    rep_param = validate_micropython_code(
        "from machine import ADC\ndef f(p):\n    return ADC(p)\nf(99)\n",
        {"bindings": []},
        DEFAULT_CAPABILITY,
    )
    assert rep_param["passed"] is False

    # 3. Legitimate single-bound Pin variable passed to ADC -> accepted
    rep_ok = validate_micropython_code(
        "from machine import Pin, ADC\np = Pin(1)\nADC(p)\n",
        {"bindings": [{"pin": "GPIO1"}]},
        DEFAULT_CAPABILITY,
    )
    assert rep_ok["passed"] is True, rep_ok

    # 4. `while 1:` without sleep -> has_while_true=True, has_sleep_in_loop=False, WATCHDOG_SLEEP fails
    code_while1 = "from machine import Pin\np = Pin(12, Pin.OUT)\nwhile 1:\n    p.value(1)\n"
    rep_w1 = validate_micropython_code(code_while1, {"bindings": [{"pin": "GPIO12"}]}, DEFAULT_CAPABILITY)
    assert rep_w1["has_while_true"] is True
    assert rep_w1["has_sleep_in_loop"] is False
    _, checks, _, _ = _deterministic_review_checks(code_while1, rep_w1, {"nodes": []})
    wd = next(c for c in checks if c["id"] == "WATCHDOG_SLEEP")
    assert wd["passed"] is False

    # 5. `while not False:` without sleep -> has_while_true=True, has_sleep_in_loop=False
    code_not_false = "from machine import Pin\np = Pin(12, Pin.OUT)\nwhile not False:\n    p.value(1)\n"
    rep_nf = validate_micropython_code(code_not_false, {"bindings": [{"pin": "GPIO12"}]}, DEFAULT_CAPABILITY)
    assert rep_nf["has_while_true"] is True
    assert rep_nf["has_sleep_in_loop"] is False


def test_b5_02_production_bootstrap_admin_and_health_demo_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """B5-02: Production bootstraps first admin without demo accounts and sets /api/health show_demo_accounts=false."""
    # Weak or short bootstrap passwords MUST raise RuntimeError
    with pytest.raises(RuntimeError):
        config.validate_bootstrap_admin("ops_admin", "admin123")
    with pytest.raises(RuntimeError):
        config.validate_bootstrap_admin("ops_admin", "short7")
    with pytest.raises(RuntimeError):
        config.validate_bootstrap_admin("ops_admin", "")

    # Configure production-like bootstrap without demo seeding
    monkeypatch.setattr(config, "SEED_DEMO_ACCOUNTS", False)
    monkeypatch.setattr(config, "BOOTSTRAP_ADMIN_USERNAME", "ops_admin")
    monkeypatch.setattr(config, "BOOTSTRAP_ADMIN_PASSWORD", "StrongPass!2026")
    monkeypatch.setattr(config, "PUBLIC_DEMO_RATE_LIMIT", 0)
    auth.reset_rate_limiter()
    database.configure_database(tmp_path / "prod_boot")
    seed.init_db_and_seed()

    db = database.SessionLocal()
    try:
        users = db.query(User).all()
        assert len(users) == 1
        assert users[0].username == "ops_admin"
        assert users[0].role == "B"
        assert db.query(Project).count() == 1
        assert db.query(ProjectMember).count() == 1
    finally:
        db.close()

    app = create_app()
    with TestClient(app) as tc:
        r_health = tc.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["show_demo_accounts"] is False

        # ops_admin logs in cleanly, demo admin does not exist
        assert tc.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).status_code == 401
        r_login = tc.post("/api/auth/login", json={"username": "ops_admin", "password": "StrongPass!2026"})
        assert r_login.status_code == 200
        assert r_login.json()["user"]["role"] == "B"

    database.engine.dispose()


def test_b5_03_user_project_ids_change_password_rate_limit_and_project_members_list(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """B5-03: project_ids=[] prevents Project #1 leak, change-password rate-limited, GET /projects/{id}/members."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    # 1. Create user with explicit project_ids=[] -> NO access to Project #1 (403)
    r_u0 = client.post(
        "/api/users",
        headers=hb,
        json={"username": "isolated_u", "password": "user1234", "role": "A", "project_ids": []},
    )
    assert r_u0.status_code == 200
    h_iso = login_bearer_headers(client, "isolated_u", "user1234")
    assert client.get("/api/flows?project_id=1", headers={**h_iso, "X-Project-ID": "1"}).status_code == 403
    assert client.get("/api/projects", headers=h_iso).json()["items"] == []

    # 2. GET /api/projects/1/members: Admin B sees members, Role A gets 403
    r_mem_a = client.get("/api/projects/1/members", headers=ha)
    assert r_mem_a.status_code == 403
    r_mem_b = client.get("/api/projects/1/members", headers=hb)
    assert r_mem_b.status_code == 200
    members = r_mem_b.json()["items"]
    usernames = {m["username"] for m in members}
    assert {"admin", "engineer_a"} <= usernames
    assert "isolated_u" not in usernames
    admin_entry = next(m for m in members if m["username"] == "admin")
    assert admin_entry["is_owner"] is True

    # 3. POST /api/auth/change-password rate limiting -> 429
    auth.reset_rate_limiter()
    monkeypatch.setattr(config, "AUTH_LOGIN_RATE_LIMIT", 2)
    for _ in range(2):
        r_bad = client.post(
            "/api/auth/change-password",
            headers=ha,
            json={"old_password": "wrong_password", "new_password": "newPass1234"},
        )
        assert r_bad.status_code == 400
    r_429 = client.post(
        "/api/auth/change-password",
        headers=ha,
        json={"old_password": "wrong_password", "new_password": "newPass1234"},
    )
    assert r_429.status_code == 429
    assert r_429.json()["error"]["code"] == "RATE_LIMITED"


def test_b5_04_ssrf_dns_rebinding_ip_pinning(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """B5-04: PinnedIPTransport pins connection to first verified public IP even if 2nd DNS returns 169.254.169.254."""
    dns_calls = {"n": 0}

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        dns_calls["n"] += 1
        ip = "93.184.216.34" if dns_calls["n"] == 1 else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, int(port or 443)))]

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_getaddrinfo)

    captured_req: dict = {}

    async def fake_super_handle(self, request: httpx.Request) -> httpx.Response:
        captured_req["url"] = str(request.url)
        captured_req["connect_host"] = request.url.host
        captured_req["host_header"] = request.headers.get("host")
        captured_req["sni_hostname"] = (request.extensions or {}).get("sni_hostname")
        payload = {
            "choices": [{"message": {"content": "pinned ok"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
        }
        return httpx.Response(200, content=json.dumps(payload).encode("utf-8"), headers={"content-type": "application/json"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_super_handle)

    hb = login_bearer_headers(client, "admin", "admin123")
    r_chat = client.post(
        "/api/agent/chat",
        headers={
            **hb,
            "X-LLM-API-Key": "sk-byok-test-pinning-123456",
            "X-LLM-Base-URL": "https://rebind.example.com/v1",
        },
        json={"message": "test dns rebinding pinning"},
    )
    assert r_chat.status_code == 200, r_chat.text
    # Only the initial validated DNS lookup happened; connection pinned strictly to 93.184.216.34!
    assert dns_calls["n"] == 1
    assert captured_req["connect_host"] == "93.184.216.34"
    assert "169.254.169.254" not in captured_req["url"]
    assert captured_req["host_header"] == "rebind.example.com"
    assert captured_req["sni_hostname"] == b"rebind.example.com"
    assert issubclass(PinnedIPTransport, httpx.AsyncHTTPTransport)

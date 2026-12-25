"""Red-Team P0 Security & Build Hardening Tests (B1-01 ~ B1-06)."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, config, database, seed
from app.main import create_app
from app.models import RagChunk, RagDocument, User
from app.seed import DEFAULT_CAPABILITY
from app.services.llm_service import validate_micropython_code
from tests.conftest import login_bearer_headers


def test_b1_01_dockerignore_excludes_sensitive_and_host_artifacts():
    """B1-01: Root .dockerignore must exist and exclude all sensitive/host build paths."""
    dockerignore = config.ROOT_DIR / ".dockerignore"
    assert dockerignore.exists(), ".dockerignore missing at repo root"
    lines = {line.strip() for line in dockerignore.read_text(encoding="utf-8").splitlines() if line.strip() and not line.strip().startswith("#")}

    required_entries = {
        ".git",
        ".env",
        ".env.*",
        "!.env.example",
        "backend/.venv",
        "backend/data",
        "backend/__pycache__",
        "backend/.pytest_cache",
        "frontend/node_modules",
        "frontend/dist",
        "*.db*",
        "qa_screenshots",
        "REVIEW_REPORT.md",
        "docs/ACCEPTANCE_REPORT.md",
    }
    missing = required_entries - lines
    assert not missing, f".dockerignore missing required entries: {sorted(missing)}"


def test_b1_02_ast_sandbox_blocks_all_10_p0_escape_payloads():
    """B1-02: All 10 AST sandbox escape payloads MUST fail validation (passed=False)."""
    payloads = [
        ("1_augassign_pin", "from machine import Pin\nx=1\nx+=98\nPin(x)\n", DEFAULT_CAPABILITY),
        ("2_param_shadow_pin", "from machine import Pin\np=1\ndef f(p):\n    return Pin(p)\nf(99)\n", DEFAULT_CAPABILITY),
        ("3_reassign_non_int_pin", 'from machine import Pin\nx=1\nx=int("99")\nPin(x)\n', DEFAULT_CAPABILITY),
        ("4_pin_kwargs_unpack", 'from machine import Pin\nPin(**{"id": 99})\n', DEFAULT_CAPABILITY),
        ("5_open_dynamic_mode", 'm="w"\nopen("config.json", m)\n', DEFAULT_CAPABILITY),
        ("6_open_kwargs_unpack", 'open("config.json", **{"mode": "w"})\n', DEFAULT_CAPABILITY),
        (
            "7_traceback_frame_builtins",
            'try:\n    1/0\nexcept Exception as e:\n    e.__traceback__.tb_frame.f_builtins["ev"+"al"]("1+1")\n',
            DEFAULT_CAPABILITY,
        ),
        (
            "8_generator_gi_frame_builtins",
            '(x for x in [1]).gi_frame.f_builtins["ev"+"al"]("1+1")\n',
            DEFAULT_CAPABILITY,
        ),
        ("9_uart_direct_pin_kwargs", "from machine import UART\nUART(1, tx=99, rx=98)\n", DEFAULT_CAPABILITY),
        ("10_empty_whitelist_fail_closed", "from machine import Pin\nPin(99)\n", {"channel_groups": []}),
    ]

    for label, code, cap in payloads:
        report = validate_micropython_code(code, {"bindings": []}, cap)
        assert report["passed"] is False, f"AST payload {label} unexpectedly bypassed sandbox: {report}"
        assert len(report["errors"]) > 0, f"AST payload {label} had no recorded errors"

    # Extra edge: even Pin(1) with empty channel_groups=[] must fail-closed
    empty_cap_rep = validate_micropython_code("from machine import Pin\nPin(1)\n", {"bindings": []}, {"channel_groups": []})
    assert empty_cap_rep["passed"] is False

    # Sanity check: legitimate single-binding module constant + read-only config.json still passes
    valid_code = (
        "import json\n"
        "from machine import Pin, ADC, PWM\n"
        "ADC_PIN = 1\n"
        "with open('config.json', 'r') as f:\n"
        "    cfg = json.load(f)\n"
        "adc = ADC(Pin(ADC_PIN))\n"
        "pwm = PWM(Pin(16), freq=1000)\n"
        "if __name__ == '__main__':\n"
        "    print(cfg)\n"
    )
    ok_rep = validate_micropython_code(valid_code, {"bindings": [{"pin": "GPIO1"}, {"pin": "GPIO16"}]}, DEFAULT_CAPABILITY)
    assert ok_rep["passed"] is True, f"Valid code was falsely rejected: {ok_rep}"


def test_b1_03_production_jwt_secret_and_demo_seed_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """B1-03: Production rejects empty/short/default/placeholder JWT_SECRET and defaults SEED_DEMO_ACCOUNTS=false."""
    # 1. Production weak/placeholder JWT_SECRET must raise RuntimeError
    weak_secrets = [
        "",
        "   ",
        "short-secret-under-32-chars",
        "openplc-ai-studio-dev-secret-change-in-production",
        "change-this-to-a-strong-random-secret-in-production",
    ]
    for bad in weak_secrets:
        with pytest.raises(RuntimeError):
            config.validate_jwt_secret("production", bad)

    # Strong 32+ char non-placeholder secret succeeds in production
    strong = "prod-random-jwt-secret-key-0123456789-abcdef"
    assert config.validate_jwt_secret("production", strong) == strong

    # 2. SEED_DEMO_ACCOUNTS defaults to False in production, True in development
    assert config.resolve_seed_demo_accounts("production", None) is False
    assert config.resolve_seed_demo_accounts("production", "") is False
    assert config.resolve_seed_demo_accounts("production", "true") is True
    assert config.resolve_seed_demo_accounts("development", None) is True

    # 3. Verify init_db_and_seed creates NO demo accounts when production default applies
    monkeypatch.setattr(config, "SEED_DEMO_ACCOUNTS", config.resolve_seed_demo_accounts("production", None))
    database.configure_database(tmp_path / "prod_data")
    seed.init_db_and_seed()
    db = database.SessionLocal()
    try:
        assert db.query(User).count() == 0
    finally:
        db.close()
        database.engine.dispose()

    # 4. Verify .env.example documents APP_ENV and SEED_DEMO_ACCOUNTS
    env_example = (config.ROOT_DIR / ".env.example").read_text(encoding="utf-8")
    assert "APP_ENV=" in env_example
    assert "SEED_DEMO_ACCOUNTS" in env_example


def test_b1_04_auth_login_rate_limit_safe_logout_revocation_and_patch_disable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """B1-04: Login brute-force 429, safe logout cookie clear + JWT revocation, no self-disable, PATCH RAG transfer."""
    # 1. Safe logout with forged/expired/missing cookie MUST return 200 and clear cookie
    client.cookies.set(config.COOKIE_NAME, "forged.expired.jwt")
    r_logout_bad = client.post("/api/auth/logout")
    assert r_logout_bad.status_code == 200
    set_cookie_hdr = r_logout_bad.headers.get("set-cookie", "")
    assert config.COOKIE_NAME in set_cookie_hdr
    assert "max-age=0" in set_cookie_hdr.lower() or "expires=" in set_cookie_hdr.lower()

    # 2. Logout revokes previously issued Bearer JWT immediately via token_version
    ha = login_bearer_headers(client, "engineer_a", "user123")
    assert client.get("/api/me", headers=ha).status_code == 200
    r_logout_ok = client.post("/api/auth/logout", headers=ha)
    assert r_logout_ok.status_code == 200
    assert r_logout_ok.json()["token_revoked"] is True
    r_after_logout = client.get("/api/me", headers=ha)
    assert r_after_logout.status_code == 401
    assert r_after_logout.json()["error"]["code"] == "TOKEN_REVOKED"

    # 3. Admin self-disable via PATCH /api/users/{id}/permissions returns 400 CANNOT_DISABLE_SELF
    hb = login_bearer_headers(client, "admin", "admin123")
    me_b = client.get("/api/me", headers=hb).json()
    r_self = client.patch(f"/api/users/{me_b['id']}/permissions", headers=hb, json={"active": False})
    assert r_self.status_code == 400
    assert r_self.json()["error"]["code"] == "CANNOT_DISABLE_SELF"

    # 4. Disabling engineer_a via PATCH transfers private RAG docs & chunks to admin and revokes token
    ha2 = login_bearer_headers(client, "engineer_a", "user123")
    me_a = client.get("/api/me", headers=ha2).json()
    r_up = client.post(
        "/api/rag/upload",
        headers=ha2,
        data={"scope": "private", "title": "Engineer A Private Patch Transfer", "content": "Secret recipe GPIO12"},
    )
    assert r_up.status_code == 200
    doc_id = r_up.json()["id"]

    r_patch_disable = client.patch(f"/api/users/{me_a['id']}/permissions", headers=hb, json={"active": False})
    assert r_patch_disable.status_code == 200
    assert r_patch_disable.json()["active"] is False
    assert r_patch_disable.json()["transferred_private_rag_count"] >= 1

    db = database.SessionLocal()
    try:
        doc = db.query(RagDocument).filter(RagDocument.id == doc_id).first()
        assert doc is not None and doc.owner_id == me_b["id"]
        chunks = db.query(RagChunk).filter(RagChunk.doc_id == doc_id).all()
        assert chunks and all(c.owner_id == me_b["id"] for c in chunks)
    finally:
        db.close()

    # Engineer A's token immediately rejected
    assert client.get("/api/me", headers=ha2).status_code == 401

    # 5. Login brute-force rate limit triggers 429
    auth.reset_rate_limiter()
    monkeypatch.setattr(config, "AUTH_LOGIN_RATE_LIMIT", 3)
    for _ in range(3):
        r_try = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
        assert r_try.status_code == 401
    r_429 = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
    assert r_429.status_code == 429
    assert r_429.json()["error"]["code"] == "RATE_LIMITED"


def test_b1_05_spa_traversal_api_404_security_headers_and_500_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """B1-05: Security headers, /api 404 JSON, SPA path traversal guard, and 500 redaction + server log."""
    # Create an isolated dist directory with a secret sibling file outside dist/
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<html>SPA</html>", encoding="utf-8")
    (tmp_path / "outside_secret.txt").write_text("TOP_SECRET_FILE", encoding="utf-8")

    monkeypatch.setattr(config, "FRONTEND_DIST_DIR", dist_dir)
    monkeypatch.setattr(config, "PUBLIC_DEMO_RATE_LIMIT", 0)
    auth.reset_rate_limiter()
    database.configure_database(tmp_path / "data")
    seed.init_db_and_seed()

    app = create_app()

    @app.get("/api/test-boom-500")
    def trigger_boom():
        raise RuntimeError("sqlite3.OperationalError: /internal/secret/path/openplc.db sk-secret-99999999")

    # Place test route before catch-all serve_spa route
    app.router.routes.insert(0, app.router.routes.pop())

    with TestClient(app, raise_server_exceptions=False) as tc:
        # 1. Security headers on normal API response
        r_health = tc.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_health.headers.get("X-Frame-Options") == "DENY"
        assert r_health.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"

        # 2. Exact /api returns 404 JSON (NOT index.html)
        r_api_root = tc.get("/api")
        assert r_api_root.status_code == 404
        assert r_api_root.headers.get("content-type", "").startswith("application/json")
        assert r_api_root.json()["error"]["code"] == "NOT_FOUND"

        # 3. Path traversal via serve_spa blocked (cannot read ../outside_secret.txt)
        r_trav = tc.get("/..%2Foutside_secret.txt")
        assert r_trav.status_code == 404
        assert "TOP_SECRET_FILE" not in r_trav.text

        # 4. Unhandled 500 hides raw exception string/path/secret and logs server-side
        with caplog.at_level(logging.ERROR, logger="openplc.exceptions"):
            r_500 = tc.get("/api/test-boom-500")
        assert r_500.status_code == 500
        body = r_500.json()
        assert body["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert body["error"]["details"] is None
        assert "sqlite3" not in r_500.text
        assert "/internal/secret/path" not in r_500.text
        assert "sk-secret-99999999" not in r_500.text
        assert r_500.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_500.headers.get("X-Frame-Options") == "DENY"
        assert any("Unhandled server exception" in rec.message for rec in caplog.records)

    database.engine.dispose()


def test_b1_06_code_review_rate_limit_and_terminal_status_lock(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """B1-06: /review locks approved/rejected artifacts with 409 and enforces rate limiting with 429."""
    hb = login_bearer_headers(client, "admin", "admin123")

    # Create & confirm flowchart, generate two artifacts (one to approve, one to reject)
    tpl_id = client.get("/api/questionnaires/templates", headers=hb).json()["items"][0]["id"]
    ans_id = client.post(
        f"/api/questionnaires/{tpl_id}/answers",
        headers=hb,
        json={
            "answers": {
                "board_type": "AI-PLC-S3-V2 (ESP32-S3)",
                "peripherals": ["NTC温度传感器(ADC)", "加热继电器(DO)", "急停按钮(DI)"],
                "pin_mapping": "ADC=GPIO1, HEATER_RELAY=GPIO12, ESTOP=GPIO4, FAN_PWM=GPIO16",
                "sampling_ms": 500,
                "control_target": "温度低于 45°C 加热，高于 55°C 关闭加热",
                "exception_policy": "立即切断所有继电器并上报报警日志",
            }
        },
    ).json()["id"]
    flow = client.post("/api/flows", headers=hb, json={"answer_id": ans_id, "name": "B1-06 Flow"}).json()
    snap_hash = client.post(f"/api/flows/{flow['id']}/confirm", headers=hb).json()["snapshot"]["snapshot_hash"]

    art1 = client.post(
        "/api/code/generate",
        headers=hb,
        json={"flow_id": flow["id"], "snapshot_hash": snap_hash, "device_id": 1, "provider": "mock_plc"},
    ).json()
    art2 = client.post(
        "/api/code/generate",
        headers=hb,
        json={"flow_id": flow["id"], "snapshot_hash": snap_hash, "device_id": 1, "provider": "mock_plc"},
    ).json()

    # 1. Pending artifact CAN be re-reviewed, and rate limit triggers 429
    auth.reset_rate_limiter()
    monkeypatch.setattr(config, "PUBLIC_DEMO_RATE_LIMIT", 2)
    assert client.post(f"/api/code/artifacts/{art1['id']}/review", headers=hb, json={"provider": "mock_plc"}).status_code == 200
    assert client.post(f"/api/code/artifacts/{art1['id']}/review", headers=hb, json={"provider": "mock_plc"}).status_code == 200
    r_429 = client.post(f"/api/code/artifacts/{art1['id']}/review", headers=hb, json={"provider": "mock_plc"})
    assert r_429.status_code == 429
    assert r_429.json()["error"]["code"] == "RATE_LIMITED"

    # Disable rate limit to test terminal status locks cleanly
    monkeypatch.setattr(config, "PUBLIC_DEMO_RATE_LIMIT", 0)
    auth.reset_rate_limiter()

    # 2. Approved artifact cannot be re-reviewed (409)
    assert client.post(f"/api/code/artifacts/{art1['id']}/approve", headers=hb, json={"comment": "LGTM"}).status_code == 200
    r_rev_approved = client.post(f"/api/code/artifacts/{art1['id']}/review", headers=hb, json={"provider": "mock_plc"})
    assert r_rev_approved.status_code == 409
    assert r_rev_approved.json()["error"]["code"] == "ARTIFACT_REVIEW_LOCKED"

    # 3. Rejected artifact cannot be re-reviewed (409)
    assert client.post(f"/api/code/artifacts/{art2['id']}/reject", headers=hb, json={"comment": "Rejected"}).status_code == 200
    r_rev_rejected = client.post(f"/api/code/artifacts/{art2['id']}/review", headers=hb, json={"provider": "mock_plc"})
    assert r_rev_rejected.status_code == 409
    assert r_rev_rejected.json()["error"]["code"] == "ARTIFACT_REVIEW_LOCKED"

import hashlib
import io
import json
import zipfile
import zlib

from fastapi.testclient import TestClient

from app import auth, config
from app.exceptions import current_byok_secret, redact_sensitive
from tests.conftest import login_bearer_headers


REQUIRED_ROUTES = [
    ("GET", "/api/health"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/me"),
    ("GET", "/api/users"),
    ("POST", "/api/users"),
    ("DELETE", "/api/users/{user_id}"),
    ("PATCH", "/api/users/{user_id}/permissions"),
    ("POST", "/api/projects"),
    ("GET", "/api/projects"),
    ("POST", "/api/projects/{project_id}/members"),
    ("POST", "/api/devices"),
    ("GET", "/api/devices/{device_id}"),
    ("POST", "/api/devices/{device_id}/capabilities"),
    ("GET", "/api/devices/{device_id}/capabilities"),
    ("POST", "/api/rag/upload"),
    ("GET", "/api/rag/search"),
    ("GET", "/api/rag/docs"),
    ("GET", "/api/rag/docs/{doc_id}/versions"),
    ("GET", "/api/rag/docs/{doc_id}/download"),
    ("PATCH", "/api/rag/docs/{doc_id}"),
    ("GET", "/api/rag/export.zip"),
    ("POST", "/api/questionnaires/templates"),
    ("GET", "/api/questionnaires/templates/{template_id}"),
    ("PATCH", "/api/questionnaires/templates/{template_id}"),
    ("POST", "/api/questionnaires/{template_id}/answers"),
    ("POST", "/api/flows"),
    ("PUT", "/api/flows/{flow_id}/layout"),
    ("POST", "/api/flows/{flow_id}/bulk-edit"),
    ("POST", "/api/flows/{flow_id}/confirm"),
    ("GET", "/api/flows/{flow_id}/snapshot"),
    ("GET", "/api/agent/sessions"),
    ("POST", "/api/agent/sessions"),
    ("GET", "/api/agent/sessions/{session_id}/messages"),
    ("DELETE", "/api/agent/sessions/{session_id}"),
    ("POST", "/api/agent/chat"),
    ("POST", "/api/code/generate"),
    ("POST", "/api/code/artifacts/{artifact_id}/review"),
    ("POST", "/api/code/artifacts/{artifact_id}/approve"),
    ("POST", "/api/code/artifacts/{artifact_id}/reject"),
    ("POST", "/api/releases"),
    ("GET", "/api/releases/{rel_id}/package"),
    ("POST", "/api/download-tasks"),
    ("GET", "/api/download-tasks/{task_id}"),
    ("POST", "/api/download-tasks/{task_id}/events"),
    ("POST", "/api/run-logs"),
    ("POST", "/api/runtime-actions"),
    ("GET", "/api/billing/calls"),
    ("GET", "/api/billing/summary"),
    ("GET", "/api/billing/chart"),
    ("GET", "/api/audit-logs"),
    ("POST", "/api/device/simulate"),
]


def test_required_routes_inventory(client: TestClient):
    registered = set()
    for route in client.app.routes:
        methods = getattr(route, "methods", set()) or set()
        for m in methods:
            registered.add((m, route.path))
    missing = [r for r in REQUIRED_ROUTES if r not in registered]
    assert not missing, f"Missing required routes: {missing}"

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.headers.get("X-Request-ID")
    assert health.json()["service"] == "openplc-ai-studio"


def test_dual_auth_cookie_httponly_and_no_query_token(client: TestClient):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200
    set_cookie = r.headers.get("set-cookie", "")
    assert "openplc_session=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=strict" in set_cookie.lower()
    token = r.json()["access_token"]

    me_cookie = client.get("/api/me")
    assert me_cookie.status_code == 200
    assert me_cookie.json()["username"] == "admin"

    lo = client.post("/api/auth/logout")
    assert lo.status_code == 200
    assert client.get("/api/me").status_code == 401
    # B1-04: Previously issued JWT is revoked on logout
    assert client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401

    # Fresh login works via Bearer without Cookie, and ?token= query param remains forbidden
    r2 = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r2.status_code == 200
    fresh_token = r2.json()["access_token"]
    client.cookies.clear()

    assert client.get(f"/api/me?token={fresh_token}").status_code == 401

    me_bearer = client.get("/api/me", headers={"Authorization": f"Bearer {fresh_token}"})
    assert me_bearer.status_code == 200
    assert me_bearer.json()["role"] == "B"


def test_rbac_403_anti_stitching_snippet_and_user_disable(client: TestClient):
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    long_body = (
        "前缀摘要段：本工艺文档描述精密恒温控制槽的基本运行规范与安全联锁约束，适用于常规工业温控产线运行前的标准参数核对与安全检查流程说明。"
        + "中间加密段落ALPHA_MIDDLE_KEYWORD详细记录了核心配方比例参数与PID积分系数调节细节。" * 4
        + "尾部机密段落OMEGA_TAIL_SECRET_MARKER严禁普通用户通过关键词滑窗拼凑全文。"
    )
    up = client.post(
        "/api/rag/upload",
        headers=ha,
        data={
            "scope": "private",
            "title": "私有精密温控配方",
            "version": "v1.0.0",
            "board": "AI-PLC-S3-V2",
            "firmware": "v2.1.0",
            "content": long_body,
        },
    )
    assert up.status_code == 200
    doc_id = up.json()["id"]

    up_short = client.post(
        "/api/rag/upload",
        headers=ha,
        data={"scope": "private", "title": "极短机密", "content": "SHORT_SECRET_LINE_ONLY_35_CHARS_XYZ"},
    )
    assert up_short.status_code == 200
    assert "SHORT_SECRET_LINE_ONLY" not in up_short.json()["snippet"]

    s1 = client.get("/api/rag/search", headers=ha, params={"scope": "private", "q": "ALPHA_MIDDLE_KEYWORD"}).json()["items"]
    s2 = client.get("/api/rag/search", headers=ha, params={"scope": "private", "q": "OMEGA_TAIL_SECRET_MARKER"}).json()["items"]
    hit1 = [x for x in s1 if x["id"] == doc_id][0]
    hit2 = [x for x in s2 if x["id"] == doc_id][0]
    assert hit1["snippet"] == hit2["snippet"]
    assert "ALPHA_MIDDLE_KEYWORD" not in hit1["snippet"]
    assert "OMEGA_TAIL_SECRET_MARKER" not in hit1["snippet"]
    assert "full_content" not in hit1
    # P1-SEC-04: Role A must NOT receive exact term-count / numeric score oracle
    assert "score" not in hit1
    assert hit1["relevance"] in ("high", "medium", "low")

    assert client.get("/api/rag/export.zip", headers=ha, params={"scope": "private"}).status_code == 403
    assert client.get(f"/api/rag/docs/{doc_id}/download", headers=ha).status_code == 403
    assert client.patch(f"/api/rag/docs/{doc_id}", headers=ha, json={"title": "tamper"}).status_code == 403
    assert client.get("/api/users", headers=ha).status_code == 403
    assert client.post("/api/users", headers=ha, json={"username": "evil", "password": "123456"}).status_code == 403
    assert client.get("/api/audit-logs", headers=ha).status_code == 403

    dl = client.get(f"/api/rag/docs/{doc_id}/download", headers=hb)
    assert dl.status_code == 200
    assert "OMEGA_TAIL_SECRET_MARKER" in dl.text

    zp = client.get("/api/rag/export.zip", headers=hb, params={"scope": "private"})
    assert zp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zp.content)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["count"] >= 2
        for entry in manifest["documents"]:
            assert hashlib.sha256(zf.read(entry["file"])).hexdigest() == entry["checksum"]

    me_a = client.get("/api/me", headers=ha).json()
    me_b = client.get("/api/me", headers=hb).json()
    dis = client.delete(f"/api/users/{me_a['id']}", headers=hb)
    assert dis.status_code == 200
    assert dis.json()["transferred_private_rag_count"] >= 2
    assert client.get("/api/me", headers=ha).status_code == 401
    assert client.post("/api/auth/login", json={"username": "engineer_a", "password": "user123"}).status_code == 401

    b_docs = client.get("/api/rag/docs", headers=hb, params={"scope": "private"}).json()["items"]
    assert all(d["owner_id"] == me_b["id"] for d in b_docs)


def test_byok_redaction_and_rate_limiter(client: TestClient, monkeypatch):
    tok = current_byok_secret.set("my-custom-byok-secret-99999")
    try:
        assert "my-custom-byok-secret-99999" not in redact_sensitive("err with my-custom-byok-secret-99999 inside")
    finally:
        current_byok_secret.reset(tok)

    hb = login_bearer_headers(client, "admin", "admin123")
    custom_key = "custom-ephemeral-byok-token-abc123"
    r = client.post(
        "/api/agent/chat",
        headers={**hb, "X-LLM-API-Key": custom_key},
        json={"message": "测试 BYOK 零留痕", "provider": "mock_plc"},
    )
    assert r.status_code == 200
    audits = client.get("/api/audit-logs", headers=hb).text
    assert custom_key not in audits

    monkeypatch.setattr(config, "PUBLIC_DEMO_RATE_LIMIT", 2)
    auth.reset_rate_limiter()
    assert client.post("/api/agent/chat", headers=hb, json={"message": "1", "provider": "mock_plc"}).status_code == 200
    assert client.post("/api/agent/chat", headers=hb, json={"message": "2", "provider": "mock_plc"}).status_code == 200
    r3 = client.post("/api/agent/chat", headers=hb, json={"message": "3", "provider": "mock_plc"})
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "RATE_LIMITED"

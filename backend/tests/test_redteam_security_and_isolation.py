"""Red-Team Security, SSRF, Redaction, Multi-Project Isolation & RBAC Tests (FIX-01~04, FIX-11)."""
import io
import socket

from fastapi.testclient import TestClient

from app import config
from app.exceptions import AppError, redact_obj
from tests.conftest import login_bearer_headers


def test_fix01_block_server_key_exfiltration_and_ssrf(client: TestClient, monkeypatch):
    """P0-SEC-01: Must block X-LLM-Base-URL without X-LLM-API-Key and block internal/metadata IPs."""
    monkeypatch.setenv("LLM_API_KEY", "sk-server-real-secret-do-not-steal-123456")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    # Attack 1: Supply X-LLM-Base-URL WITHOUT X-LLM-API-Key to steal server LLM_API_KEY
    r_steal = client.post(
        "/api/agent/chat",
        headers={**ha, "X-LLM-Base-URL": "https://attacker.example/steal"},
        json={"message": "steal server key", "provider": "openai_compatible"},
    )
    assert r_steal.status_code == 400
    assert r_steal.json()["error"]["code"] == "INVALID_BYOK_CONFIG"
    assert "sk-server-real-secret" not in r_steal.text

    # Attack 2: SSRF via http:// scheme, localhost, loopback IP, cloud metadata IP, private RFC1918 IP
    ssrf_urls = [
        "http://api.openai.com/v1",
        "https://localhost:8000/v1",
        "https://127.0.0.1/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://100.64.0.1/v1",
        "https://10.0.0.1/v1",
        "https://192.168.1.1/v1",
        "https://[::1]/v1",
    ]
    for bad_url in ssrf_urls:
        r = client.post(
            "/api/agent/chat",
            headers={**ha, "X-LLM-API-Key": "byok-key-1234", "X-LLM-Base-URL": bad_url},
            json={"message": "ssrf probe", "provider": "openai_compatible"},
        )
        assert r.status_code == 400, f"Expected 400 for {bad_url}, got {r.status_code}: {r.text}"
        assert r.json()["error"]["code"] == "UNSAFE_BASE_URL"

    # Attack 3: DNS rebinding domain resolving to private IP 169.254.169.254
    def fake_getaddrinfo(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    r_rebind = client.post(
        "/api/agent/chat",
        headers={**ha, "X-LLM-API-Key": "byok-key-1234", "X-LLM-Base-URL": "https://evil-rebind.example/v1"},
        json={"message": "dns rebind", "provider": "openai_compatible"},
    )
    assert r_rebind.status_code == 400
    assert r_rebind.json()["error"]["code"] == "UNSAFE_BASE_URL"


def test_fix02_recursive_redaction_in_app_error_and_422_validation(client: TestClient):
    """P0-SEC-02: Both AppError.details and 422 RequestValidationError must scrub secrets & drop raw input."""
    secret_pw = "SuperSecretPass_XYZ_987654"
    secret_sk = "sk-live-secret-key-9999999999"

    # Trigger 422 RequestValidationError on /api/auth/login with wrong type containing sensitive fields
    r422 = client.post(
        "/api/auth/login",
        json={"username": ["not-a-string", secret_sk], "password": {"nested": secret_pw}},
    )
    assert r422.status_code == 422
    assert secret_pw not in r422.text
    assert secret_sk not in r422.text

    # Direct unit test of redact_obj on nested details dict
    nested = {
        "api_key": "raw-api-key-val",
        "nested": [{"note": f"failed with {secret_sk} and Bearer eyJhbGciOiJIUzI1NiJ9.abcdef"}],
        "password": secret_pw,
    }
    scrubbed = redact_obj(nested)
    dumped = str(scrubbed)
    assert "raw-api-key-val" not in dumped
    assert secret_sk not in dumped
    assert secret_pw not in dumped
    assert "eyJhbGciOiJIUzI1NiJ9" not in dumped


def test_fix03_strict_multi_project_isolation_even_without_header(client: TestClient):
    """P0-ISO-01: Omitting X-Project-ID must NEVER dump cross-project data; Role A cannot enumerate/access B's Project 2."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    # Admin B creates isolated Project 2
    p2 = client.post("/api/projects", headers=hb, json={"name": "机密二号车间", "description": "仅管理员"}).json()
    pid2 = p2["id"]
    hb_p2 = {**hb, "X-Project-ID": str(pid2)}

    # Populate Project 2 with device, RAG doc, questionnaire template, and flow
    dev2 = client.post("/api/devices", headers=hb_p2, json={"device_uid": "P2-SECRET-DEV", "name": "P2控制器"}).json()
    doc2 = client.post(
        "/api/rag/upload",
        headers=hb_p2,
        data={"scope": "public", "title": "P2专属硬件手册", "content": "P2_ISOLATED_HARDWARE_DOC_CONTENT" * 5},
    ).json()
    flow2 = client.post("/api/flows", headers=hb_p2, json={"name": "P2专属流程", "device_id": dev2["id"]}).json()

    # 1. Role A calling GET /api/projects CANNOT enumerate Project 2
    a_projects = client.get("/api/projects", headers=ha).json()["items"]
    assert all(p["id"] != pid2 for p in a_projects)

    # 2. Role A passing guessed X-Project-ID: pid2 MUST get 403 PROJECT_ACCESS_DENIED on every module
    ha_p2 = {**ha, "X-Project-ID": str(pid2)}
    assert client.get("/api/devices", headers=ha_p2).status_code == 403
    assert client.get("/api/rag/docs", headers=ha_p2).status_code == 403
    assert client.get("/api/rag/search", headers=ha_p2, params={"q": "P2"}).status_code == 403
    assert client.get("/api/questionnaires/templates", headers=ha_p2).status_code == 403
    assert client.get("/api/flows", headers=ha_p2).status_code == 403
    assert client.get("/api/run-logs", headers=ha_p2, params={"device_id": dev2["id"]}).status_code == 403
    assert client.post("/api/runtime-actions", headers=ha_p2, json={"device_id": dev2["id"], "action": "status"}).status_code == 403
    assert client.get("/api/billing/summary", headers=ha_p2).status_code == 403

    # 3. Role A OMITTING X-Project-ID CANNOT access Project 2 resources by ID or via list endpoints!
    assert client.get(f"/api/devices/{dev2['id']}", headers=ha).status_code == 403
    assert client.get(f"/api/flows/{flow2['id']}", headers=ha).status_code == 403
    assert client.get(f"/api/rag/docs/{doc2['id']}/versions", headers=ha).status_code == 403
    assert all(d["id"] != dev2["id"] for d in client.get("/api/devices", headers=ha).json()["items"])
    assert all(d["id"] != doc2["id"] for d in client.get("/api/rag/docs", headers=ha).json()["items"])

    # 4. Admin B OMITTING X-Project-ID defaults to Project 1 (NO cross-project dump of Project 2!)
    b_default_devs = client.get("/api/devices", headers=hb).json()["items"]
    assert all(d["project_id"] == 1 for d in b_default_devs)
    assert all(d["id"] != dev2["id"] for d in b_default_devs)

    # Admin B WITH X-Project-ID: pid2 sees ONLY Project 2 resources
    b_p2_devs = client.get("/api/devices", headers=hb_p2).json()["items"]
    assert [d["id"] for d in b_p2_devs] == [dev2["id"]]


def test_fix04_rbac_hardening_templates_capabilities_flows_permissions(client: TestClient):
    """P0-RBAC-01: Block A from tampering global templates, forging capabilities, cross-project flow binding, and bad perms."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    # 1. Role A CANNOT modify Admin B's seeded questionnaire template #1
    tpls = client.get("/api/questionnaires/templates", headers=ha).json()["items"]
    admin_tpl_id = tpls[0]["id"]
    r_patch_tpl = client.patch(
        f"/api/questionnaires/templates/{admin_tpl_id}",
        headers=ha,
        json={"template_schema": {"title": "HACKED", "questions": [{"id": "q1", "label": "x", "type": "text"}]}},
    )
    assert r_patch_tpl.status_code == 403

    # Role A CAN create and edit their OWN template
    my_tpl = client.post(
        "/api/questionnaires/templates",
        headers=ha,
        json={"template_schema": {"title": "A的自建问卷", "questions": [{"id": "q1", "label": "引脚", "type": "text"}]}},
    )
    assert my_tpl.status_code == 200
    assert client.patch(
        f"/api/questionnaires/templates/{my_tpl.json()['id']}",
        headers=ha,
        json={"template_schema": {"title": "A的自建问卷v2", "questions": [{"id": "q1", "label": "引脚", "type": "text"}]}},
    ).status_code == 200

    # 2. Role A CANNOT forge device capability whitelist
    r_cap = client.post(
        "/api/devices/1/capabilities",
        headers=ha,
        json={
            "capability_version": "cap-hacked",
            "channel_groups": [{"group": "ALL", "ports": ["GPIO99"], "modes": ["OUTPUT"]}],
        },
    )
    assert r_cap.status_code == 403

    # 3. Cross-project device binding in POST /api/flows MUST fail
    p2 = client.post("/api/projects", headers=hb, json={"name": "P2"}).json()
    dev2 = client.post(
        "/api/devices",
        headers={**hb, "X-Project-ID": str(p2["id"])},
        json={"device_uid": "DEV-P2-BIND", "name": "P2设备"},
    ).json()
    r_cross_flow = client.post(
        "/api/flows",
        headers={**hb, "X-Project-ID": "1"},
        json={"name": "跨项目绑定", "device_id": dev2["id"]},
    )
    assert r_cross_flow.status_code == 404

    # 4. PATCH /api/users/{id}/permissions MUST reject can_download=True for role A and negative quota
    me_a = client.get("/api/me", headers=ha).json()
    assert client.patch(f"/api/users/{me_a['id']}/permissions", headers=hb, json={"can_download": True}).status_code == 400
    assert client.patch(f"/api/users/{me_a['id']}/permissions", headers=hb, json={"quota_usd": -5.0}).status_code == 422


def test_fix11_path_traversal_header_injection_and_413_upload_limit(client: TestClient, monkeypatch):
    """P1-SEC-03: Block Windows ..\\ traversal, sanitize Content-Disposition, enforce streaming 413 limit."""
    hb = login_bearer_headers(client, "admin", "admin123")

    # Windows backslash traversal attempt
    r_win = client.post(
        "/api/rag/upload",
        headers=hb,
        data={"scope": "public", "title": "Traversal"},
        files={"file": (r"..\..\pwn.md", io.BytesIO(b"hello world"), "text/markdown")},
    )
    assert r_win.status_code == 400
    assert r_win.json()["error"]["code"] == "INVALID_FILENAME"

    # Unsupported extension -> 422
    r_ext = client.post(
        "/api/rag/upload",
        headers=hb,
        data={"scope": "public"},
        files={"file": ("evil.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
    )
    assert r_ext.status_code == 422

    # Header injection characters in filename sanitized cleanly in Content-Disposition
    r_inj = client.post(
        "/api/rag/upload",
        headers=hb,
        data={"scope": "public", "title": "Inject Test"},
        files={"file": ('test"\r\nX-Injected: yes.md', io.BytesIO(b"safe body content"), "text/markdown")},
    )
    assert r_inj.status_code == 200
    dl = client.get(f"/api/rag/docs/{r_inj.json()['id']}/download", headers=hb)
    assert dl.status_code == 200
    assert "x-injected" not in {k.lower() for k in dl.headers.keys()}
    assert "\r" not in dl.headers["content-disposition"] and "\n" not in dl.headers["content-disposition"]

    # Oversized upload aborted during streaming with 413
    monkeypatch.setattr(config, "MAX_UPLOAD_BYTES", 1024)
    r_big = client.post(
        "/api/rag/upload",
        headers=hb,
        data={"scope": "public"},
        files={"file": ("big.txt", io.BytesIO(b"A" * 4096), "text/plain")},
    )
    assert r_big.status_code == 413

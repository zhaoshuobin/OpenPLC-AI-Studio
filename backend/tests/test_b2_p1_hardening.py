"""Batch 2 P1 Backend Hardening & Edge-Case Regression Tests (B2-00 ~ B2-05)."""
from __future__ import annotations

import hashlib
import json
import zlib
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, database
from app.models import LlmCall
from app.seed import DEFAULT_CAPABILITY
from app.services.flow_service import nodes_edges_to_mermaid
from app.services.llm_service import validate_micropython_code
from tests.conftest import login_bearer_headers


def _make_fake_httpx_client_cls(responses: list[dict[str, Any]]):
    call_idx = {"n": 0}

    class FakeResp:
        def __init__(self, payload: dict[str, Any]):
            self.status_code = 200
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None):
            idx = min(call_idx["n"], len(responses) - 1)
            call_idx["n"] += 1
            return FakeResp(responses[idx])

    return FakeAsyncClient


def test_b2_00_dockerignore_env_variants_and_ast_3_variants():
    """B2-00: .dockerignore covers nested .env paths & AST blocks match/init/BinOp variants."""
    lines = {
        line.strip()
        for line in (config.ROOT_DIR / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for entry in ("**/.env", "backend/.env", "**/.env.*", "!.env.example"):
        assert entry in lines, f"Missing {entry} in .dockerignore"

    variants = [
        ("match_case_bind", "from machine import Pin\nmatch 99:\n    case x:\n        Pin(x)\n"),
        ("match_case_shadow", "from machine import Pin\nx = 1\nmatch 99:\n    case x:\n        Pin(x)\n"),
        ("uart_init_pins", "from machine import UART\nu = UART(1)\nu.init(tx=99, rx=98)\n"),
        ("uart_init_kwargs", 'from machine import UART\nu = UART(1)\nu.init(**{"tx": 99})\n'),
        ("adc_binop_expr", "from machine import ADC\nADC(1 + 98)\n"),
        ("pwm_binop_expr", "from machine import PWM\nPWM(1 + 98)\n"),
    ]
    for label, code in variants:
        rep = validate_micropython_code(code, {"bindings": []}, DEFAULT_CAPABILITY)
        assert rep["passed"] is False, f"Variant {label} bypassed AST sandbox: {rep}"

    # Valid `p = Pin(1); adc = ADC(p)` must still pass
    valid_code = "from machine import Pin, ADC\np = Pin(1)\nadc = ADC(p)\n"
    ok_rep = validate_micropython_code(valid_code, {"bindings": [{"pin": "GPIO1"}]}, DEFAULT_CAPABILITY)
    assert ok_rep["passed"] is True, f"Legitimate ADC(p) was falsely rejected: {ok_rep}"


def test_b2_01_decoupled_custom_provider_names_full_pipeline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """B2-01: Custom LLM_PROVIDERS keys work seamlessly across chat, codegen & AI review with zero KeyError."""
    custom_providers = {
        "deepseek_prod": {
            "name": "deepseek_prod",
            "display_name": "Custom Real LLM",
            "type": "openai_compatible",
            "base_url": "https://api.example-llm.test/v1",
            "api_key_env": "LLM_API_KEY",
            "default_model": "ds-custom-v1",
            "models": ["ds-custom-v1"],
            "prompt_price_per_1k": 0.001,
            "completion_price_per_1k": 0.002,
        },
        "offline_sim": {
            "name": "offline_sim",
            "display_name": "Custom Offline Simulator",
            "type": "mock",
            "base_url": "",
            "api_key_env": "",
            "default_model": "sim-v2",
            "models": ["sim-v2"],
            "prompt_price_per_1k": 0.0001,
            "completion_price_per_1k": 0.0002,
        },
    }
    monkeypatch.setattr(config, "LLM_PROVIDERS", custom_providers)
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    hb = login_bearer_headers(client, "admin", "admin123")

    # 1. Chat with provider=None routes cleanly to offline_sim (no KeyError on 'mock_plc')
    r_chat = client.post("/api/agent/chat", headers=hb, json={"message": "测试自定义 provider 名称"})
    assert r_chat.status_code == 200, r_chat.text
    assert r_chat.json()["provider"] == "offline_sim"

    # 2. Codegen + AI Review with provider=None + real LLM_API_KEY routes cleanly to deepseek_prod
    monkeypatch.setenv("LLM_API_KEY", "sk-test-custom-provider-key-123456")
    valid_main = (
        "import time\nfrom machine import Pin, ADC\n"
        "def main():\n"
        "    adc = ADC(Pin(1))\n"
        "    while True:\n"
        "        try:\n"
        "            _ = adc.read()\n"
        "        except Exception:\n"
        "            pass\n"
        "        time.sleep_ms(500)\n"
    )
    fake_cls = _make_fake_httpx_client_cls(
        [
            {
                "choices": [{"message": {"content": json.dumps({"main_py": valid_main, "config": {}, "io_binding": {"bindings": [{"pin": "GPIO1"}]}})}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
            {
                "choices": [{"message": {"content": json.dumps({"score_delta": 0, "logic_alignment": "OK", "risks": [], "suggestions": []})}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 30},
            },
        ]
    )
    monkeypatch.setattr(httpx, "AsyncClient", fake_cls)

    flow = client.post("/api/flows", headers=hb, json={"name": "Custom Provider Flow"}).json()
    snap = client.post(f"/api/flows/{flow['id']}/confirm", headers=hb).json()["snapshot"]["snapshot_hash"]
    r_gen = client.post(
        "/api/code/generate",
        headers=hb,
        json={"flow_id": flow["id"], "snapshot_hash": snap, "device_id": 1},
    )
    assert r_gen.status_code == 200, r_gen.text
    art = r_gen.json()
    assert art["provider"] == "deepseek_prod"
    assert art["ai_review_report"]["reviewer_mode"] == "ast_plus_real_api"


def test_b2_02_byok_zero_quota_and_cross_project_billing_and_repair_usage(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """B2-02: BYOK bypasses exhausted platform quota with cost_usd=0.0, billing exposes cross-project spent, repair merges usage."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")
    me_a = client.get("/api/me", headers=ha).json()

    # 1. Exhaust engineer_a quota (quota_usd = 0.0)
    r_q = client.patch(f"/api/users/{me_a['id']}/permissions", headers=hb, json={"quota_usd": 0.0})
    assert r_q.status_code == 200

    # Platform call blocked by 429 QUOTA_EXCEEDED
    r_blocked = client.post("/api/agent/chat", headers=ha, json={"message": "platform call", "provider": "mock_plc"})
    assert r_blocked.status_code == 429
    assert r_blocked.json()["error"]["code"] == "QUOTA_EXCEEDED"

    # BYOK call succeeds even with quota_usd=0.0 and records cost_usd == 0.0
    fake_byok_cls = _make_fake_httpx_client_cls(
        [
            {
                "choices": [{"message": {"content": "BYOK reply OK"}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 100},
            }
        ]
    )
    monkeypatch.setattr(httpx, "AsyncClient", fake_byok_cls)
    r_byok = client.post(
        "/api/agent/chat",
        headers={**ha, "X-LLM-API-Key": "sk-byok-test-zero-quota-123456"},
        json={"message": "byok call"},
    )
    assert r_byok.status_code == 200, r_byok.text
    assert r_byok.json()["usage"]["cost_usd"] == 0.0
    assert r_byok.json()["usage"]["total_tokens"] == 300

    db = database.SessionLocal()
    try:
        last_call = db.query(LlmCall).filter(LlmCall.user_id == me_a["id"]).order_by(LlmCall.id.desc()).first()
        assert last_call is not None
        assert last_call.cost_usd == 0.0
        assert last_call.status == "byok_success"
    finally:
        db.close()

    # 2. Cross-project user_total_spent_usd in /api/billing/summary
    p2 = client.post("/api/projects", headers=hb, json={"name": "Second Billing Project"}).json()
    client.post("/api/agent/chat", headers=hb, json={"project_id": 1, "message": "proj 1 spend", "provider": "mock_plc"})
    client.post(
        "/api/agent/chat",
        headers={**hb, "X-Project-ID": str(p2["id"])},
        json={"project_id": p2["id"], "message": "proj 2 spend", "provider": "mock_plc"},
    )
    sum_p2 = client.get(f"/api/billing/summary?project_id={p2['id']}", headers={**hb, "X-Project-ID": str(p2["id"])}).json()
    assert "user_total_spent_usd" in sum_p2
    assert sum_p2["user_total_spent_usd"] > sum_p2["total_cost_usd"]

    # 3. Auto-repair merges usage across round 1 + repair round
    bad_code = "from machine import Pin\nPin(99)\n"
    good_code = "import time\nfrom machine import Pin\np = Pin(1, Pin.OUT)\nwhile True:\n    try:\n        p.value(0)\n    except Exception:\n        pass\n    time.sleep_ms(500)\n"
    fake_repair_cls = _make_fake_httpx_client_cls(
        [
            {
                "choices": [{"message": {"content": json.dumps({"main_py": bad_code, "config": {}, "io_binding": {"bindings": []}})}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40},
            },
            {
                "choices": [{"message": {"content": json.dumps({"main_py": good_code, "config": {}, "io_binding": {"bindings": [{"pin": "GPIO1"}]}})}}],
                "usage": {"prompt_tokens": 150, "completion_tokens": 60},
            },
            {
                "choices": [{"message": {"content": json.dumps({"score_delta": 0, "logic_alignment": "OK", "risks": [], "suggestions": []})}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            },
        ]
    )
    monkeypatch.setattr(httpx, "AsyncClient", fake_repair_cls)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-repair-usage-123456")

    flow = client.post("/api/flows", headers=hb, json={"name": "Repair Usage Flow"}).json()
    snap = client.post(f"/api/flows/{flow['id']}/confirm", headers=hb).json()["snapshot"]["snapshot_hash"]
    r_rep = client.post(
        "/api/code/generate",
        headers=hb,
        json={"flow_id": flow["id"], "snapshot_hash": snap, "device_id": 1},
    )
    assert r_rep.status_code == 200, r_rep.text
    usage = r_rep.json()["usage"]
    assert usage["prompt_tokens"] == 270
    assert usage["completion_tokens"] == 100
    assert usage["total_tokens"] == 370


def test_b2_03_download_data_failed_resume_deadlock_and_release_author_visibility(client: TestClient):
    """B2-03: DATA->FAILED->RESUME->DATA->ACK->END->COMMIT succeeds; Role A sees releases of own CodeArtifacts."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    # Create another Role A user (engineer_c) to verify peer isolation
    r_c = client.post("/api/users", headers=hb, json={"username": "engineer_c", "password": "user123", "role": "A"})
    assert r_c.status_code == 200
    hc = login_bearer_headers(client, "engineer_c", "user123")

    # Engineer A creates flow, confirms, and generates CodeArtifact
    flow = client.post("/api/flows", headers=ha, json={"name": "Author Visibility Flow"}).json()
    snap = client.post(f"/api/flows/{flow['id']}/confirm", headers=ha).json()["snapshot"]["snapshot_hash"]
    art = client.post(
        "/api/code/generate",
        headers=ha,
        json={"flow_id": flow["id"], "snapshot_hash": snap, "device_id": 1, "provider": "mock_plc"},
    ).json()

    # Admin B approves and creates ReleasePackage on behalf of Engineer A's artifact
    assert client.post(f"/api/code/artifacts/{art['id']}/approve", headers=hb, json={"comment": "Approved"}).status_code == 200
    rel = client.post("/api/releases", headers=hb, json={"code_artifact_id": art["id"]}).json()

    # Engineer A CAN list, download, create task, and simulate deploy on that release
    rels_a = client.get("/api/releases", headers=ha).json()["items"]
    assert any(r["id"] == rel["id"] for r in rels_a)
    pkg_resp = client.get(f"/api/releases/{rel['id']}/package", headers=ha)
    assert pkg_resp.status_code == 200
    pkg_bytes = pkg_resp.content
    pkg_sha = hashlib.sha256(pkg_bytes).hexdigest()

    # Peer Role A (engineer_c) is strictly blocked with 403
    assert client.get(f"/api/releases/{rel['id']}/package", headers=hc).status_code == 403
    assert client.post("/api/download-tasks", headers=hc, json={"release_id": rel["id"], "device_id": 1}).status_code == 403
    assert client.post("/api/device/simulate", headers=hc, json={"release_id": rel["id"], "device_id": 1}).status_code == 403

    # Test DATA -> FAILED -> RESUME(offset=0) -> DATA(seq=1, new key) -> ACK -> ... -> END -> COMMIT
    task = client.post("/api/download-tasks", headers=ha, json={"release_id": rel["id"], "device_id": 1}).json()
    tid = task["id"]
    ev_url = f"/api/download-tasks/{tid}/events"

    assert client.post(ev_url, headers=ha, json={"event_type": "BEGIN", "event_key": "b1"}).status_code == 200

    chunk1 = pkg_bytes[:200]
    crc1 = f"{zlib.crc32(chunk1) & 0xFFFFFFFF:08x}"
    assert client.post(
        ev_url,
        headers=ha,
        json={"event_type": "DATA", "seq": 1, "offset": len(chunk1), "chunk_size": len(chunk1), "crc32": crc1, "event_key": "d1_old"},
    ).status_code == 200

    # Duplicate conflicting DATA in same attempt BEFORE disconnect is still rejected (409)
    r_dup = client.post(
        ev_url,
        headers=ha,
        json={"event_type": "DATA", "seq": 1, "offset": len(chunk1), "chunk_size": len(chunk1), "crc32": crc1, "event_key": "d1_dup"},
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["error"]["code"] == "DUPLICATE_DATA_SEQ"

    # Link drops BEFORE ACK -> FAILED -> RESUME(offset=0)
    assert client.post(ev_url, headers=ha, json={"event_type": "FAILED", "seq": 1, "offset": 0, "event_key": "f1"}).status_code == 200
    r_res = client.post(ev_url, headers=ha, json={"event_type": "RESUME", "seq": 0, "offset": 0, "event_key": "r1"})
    assert r_res.status_code == 200
    assert r_res.json()["attempt_id"] == 2  # attempt bumped while confirmed_offset stays 0

    # Forging ACK without resending DATA in new attempt_id=2 MUST fail (409 ACK_WITHOUT_DATA)
    r_forge_ack = client.post(ev_url, headers=ha, json={"event_type": "ACK", "seq": 1, "offset": len(chunk1), "event_key": "forged_ack"})
    assert r_forge_ack.status_code == 409
    assert r_forge_ack.json()["error"]["code"] == "ACK_WITHOUT_DATA"

    # Resend all chunks from offset=0 cleanly and commit
    offset = 0
    seq = 1
    while offset < len(pkg_bytes):
        chunk = pkg_bytes[offset : offset + 200]
        end = offset + len(chunk)
        crc = f"{zlib.crc32(chunk) & 0xFFFFFFFF:08x}"
        assert client.post(
            ev_url,
            headers=ha,
            json={"event_type": "DATA", "seq": seq, "offset": end, "chunk_size": len(chunk), "crc32": crc, "event_key": f"d_new_{seq}"},
        ).status_code == 200
        assert client.post(
            ev_url,
            headers=ha,
            json={"event_type": "ACK", "seq": seq, "offset": end, "event_key": f"a_new_{seq}"},
        ).status_code == 200
        offset = end
        seq += 1

    assert client.post(ev_url, headers=ha, json={"event_type": "END", "seq": seq, "offset": len(pkg_bytes), "sha256": pkg_sha, "event_key": "end1"}).status_code == 200
    r_com = client.post(ev_url, headers=ha, json={"event_type": "COMMIT", "seq": seq + 1, "offset": len(pkg_bytes), "sha256": pkg_sha, "event_key": "com1"})
    assert r_com.status_code == 200
    assert r_com.json()["task_status"] == "COMMITTED"


def test_b2_04_validation_500_fixes_blank_rag_limits_and_bulk_edit_noop(client: TestClient):
    """B2-04: JSON array/invalid answers/sampling_ms->422, blank RAG->422, invalid limit->422, noop bulk-edit->400."""
    hb = login_bearer_headers(client, "admin", "admin123")

    # 1. JSON array to /api/questionnaires/templates -> 422 (never 500)
    r_arr = client.post("/api/questionnaires/templates", headers=hb, json=[1, 2, 3])
    assert r_arr.status_code == 422

    # 2. Invalid answers (missing required, bad radio option, out-of-range number) -> 422
    tpl_id = client.get("/api/questionnaires/templates", headers=hb).json()["items"][0]["id"]
    r_bad_ans = client.post(
        f"/api/questionnaires/{tpl_id}/answers",
        headers=hb,
        json={"answers": {"board_type": "INVALID_BOARD", "sampling_ms": 10}},
    )
    assert r_bad_ans.status_code == 422
    assert r_bad_ans.json()["error"]["code"] == "INVALID_ANSWERS"

    # 3. Invalid sampling_ms in POST /api/flows -> 422 (never 500)
    r_bad_flow = client.post("/api/flows", headers=hb, json={"name": "Bad Sampling", "answers": {"sampling_ms": "not_int"}})
    assert r_bad_flow.status_code == 422
    assert r_bad_flow.json()["error"]["code"] == "INVALID_SAMPLING_MS"

    # 4. Mermaid sanitizer cleans unsafe node IDs & newlines
    mmd = nodes_edges_to_mermaid(
        [{"id": "n-1; click x", "label": "Line1\nLine2", "type": "default", "data": {}}],
        [{"source": "n-1; click x", "target": "n-1; click x", "label": "a\nb"}],
    )
    assert ";" not in mmd
    assert "Line1 Line2" in mmd
    assert "a b" in mmd

    # 5. Blank/whitespace-only RAG upload rejected (422)
    r_blank_rag = client.post("/api/rag/upload", headers=hb, data={"scope": "public", "title": "Empty", "content": "   \n\t  "})
    assert r_blank_rag.status_code == 422

    # 6. limit=-1 and limit=99999 rejected with 422 across audit-logs, rag/search, run-logs
    for ep in ("/api/audit-logs", "/api/rag/search", "/api/run-logs"):
        assert client.get(f"{ep}?limit=-1", headers=hb).status_code == 422
        assert client.get(f"{ep}?limit=99999", headers=hb).status_code == 422

    # 7. bulk-edit with empty updates or unknown node_ids returns 400 and preserves confirmed flow
    flow = client.post("/api/flows", headers=hb, json={"name": "Bulk Noop Guard"}).json()
    conf = client.post(f"/api/flows/{flow['id']}/confirm", headers=hb).json()["flow"]
    assert conf["status"] == "confirmed"
    v_before = conf["version"]

    r_empty_upd = client.post(f"/api/flows/{flow['id']}/bulk-edit", headers=hb, json={"node_ids": ["n_start"], "updates": {"board": ""}})
    assert r_empty_upd.status_code == 400
    r_no_match = client.post(f"/api/flows/{flow['id']}/bulk-edit", headers=hb, json={"node_ids": ["nonexistent_id"], "updates": {"board": "X"}})
    assert r_no_match.status_code == 400

    after = client.get(f"/api/flows/{flow['id']}", headers=hb).json()
    assert after["status"] == "confirmed"
    assert after["version"] == v_before


def test_b2_05_project_member_remove_change_password_and_ssrf_query_fragment(client: TestClient):
    """B2-05: Remove project member -> 403, change-password revokes old token/pw, SSRF rejects query/fragment."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")
    me_a = client.get("/api/me", headers=ha).json()

    # 1. Add & remove member on Project #2
    p2 = client.post("/api/projects", headers=hb, json={"name": "Member Removal Project"}).json()
    assert client.post(f"/api/projects/{p2['id']}/members", headers=hb, json={"user_id": me_a["id"], "role_in_project": "member"}).status_code == 200
    assert client.get(f"/api/flows?project_id={p2['id']}", headers={**ha, "X-Project-ID": str(p2["id"])}).status_code == 200

    r_rm = client.delete(f"/api/projects/{p2['id']}/members/{me_a['id']}", headers=hb)
    assert r_rm.status_code == 200
    assert r_rm.json()["removed"] is True

    r_denied = client.get(f"/api/flows?project_id={p2['id']}", headers={**ha, "X-Project-ID": str(p2["id"])})
    assert r_denied.status_code == 403
    assert r_denied.json()["error"]["code"] == "PROJECT_ACCESS_DENIED"

    # 2. Change password revokes old password & old token, issues working new token
    r_cp = client.post(
        "/api/auth/change-password",
        headers=ha,
        json={"old_password": "user123", "new_password": "newStrongPass456"},
    )
    assert r_cp.status_code == 200
    new_token = r_cp.json()["access_token"]

    # Old Bearer token immediately invalidated (401)
    assert client.get("/api/me", headers=ha).status_code == 401
    # Old password fails login (401)
    assert client.post("/api/auth/login", json={"username": "engineer_a", "password": "user123"}).status_code == 401
    # New Bearer token works (200)
    assert client.get("/api/me", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200
    # New password logs in cleanly (200)
    assert client.post("/api/auth/login", json={"username": "engineer_a", "password": "newStrongPass456"}).status_code == 200

    # 3. SSRF URL guard rejects query and fragment on X-LLM-Base-URL
    for bad_url in ("https://api.deepseek.com/v1?x=1", "https://api.deepseek.com/v1#frag"):
        r_ssrf = client.post(
            "/api/agent/chat",
            headers={**hb, "X-LLM-API-Key": "sk-byok-test-ssrf-123456", "X-LLM-Base-URL": bad_url},
            json={"message": "ssrf check"},
        )
        assert r_ssrf.status_code == 400
        assert r_ssrf.json()["error"]["code"] == "UNSAFE_BASE_URL"


def test_b3_00_zero_quota_fake_byok_mock_and_nan_number_answer(client: TestClient):
    """B3-00: 0-quota user passing fake BYOK header to mock_plc still gets 429; NaN/Inf number answers get 422."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")
    me_a = client.get("/api/me", headers=ha).json()

    # 1. Exhaust engineer_a quota and send fake BYOK header targeting mock_plc -> MUST still be 429
    assert client.patch(f"/api/users/{me_a['id']}/permissions", headers=hb, json={"quota_usd": 0.0}).status_code == 200
    r_mock_byok = client.post(
        "/api/agent/chat",
        headers={**ha, "X-LLM-API-Key": "sk-fake-byok-for-mock-123456"},
        json={"message": "bypass quota on mock", "provider": "mock_plc"},
    )
    assert r_mock_byok.status_code == 429
    assert r_mock_byok.json()["error"]["code"] == "QUOTA_EXCEEDED"

    # 2. NaN / Inf / -Inf in number questionnaire answer -> 422
    tpl_id = client.get("/api/questionnaires/templates", headers=hb).json()["items"][0]["id"]
    base_answers = {
        "board_type": "AI-PLC-S3-V2 (ESP32-S3)",
        "peripherals": ["NTC温度传感器(ADC)"],
        "pin_mapping": "ADC=GPIO1",
        "control_target": "45-55C",
        "exception_policy": "立即切断所有继电器并上报报警日志",
    }
    for bad_num in ("NaN", "inf", "-inf", "Infinity"):
        r_nan = client.post(
            f"/api/questionnaires/{tpl_id}/answers",
            headers=hb,
            json={"answers": {**base_answers, "sampling_ms": bad_num}},
        )
        assert r_nan.status_code == 422, f"Expected 422 for sampling_ms={bad_num}, got {r_nan.status_code}"


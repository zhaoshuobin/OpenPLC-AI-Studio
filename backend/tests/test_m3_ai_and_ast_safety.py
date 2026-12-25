"""M3 True AI, Real AST Security Validator, Hybrid RAG, Multi-Turn Chat & Edge Boundary Tests (FIX-08, 09, 12~15)."""
import json
import httpx
from fastapi.testclient import TestClient

from app import config, database
from app.models import LlmCall, RagChunk
from app.seed import DEFAULT_CAPABILITY
from app.services.llm_service import validate_micropython_code
from tests.conftest import login_bearer_headers


def test_fix08_real_ast_security_and_pin_whitelist_validator():
    """P0-FAKE-01: AST visitor must catch illegal Pin(99), aliased machine.Pin, from machine import mem32, os/socket/getattr/open."""
    empty_binding = {"bindings": []}

    # 1. Valid MicroPython program passes and extracts real AST pins
    good_code = """
import time
from machine import Pin, ADC
HEATER = 12
p_adc = ADC(Pin(1))
p_heat = Pin(HEATER, Pin.OUT)
while True:
    try:
        p_heat.value(0)
    except Exception:
        pass
    time.sleep_ms(500)
"""
    ok_rep = validate_micropython_code(good_code, empty_binding, DEFAULT_CAPABILITY)
    assert ok_rep["passed"] is True
    assert set(ok_rep["ast_extracted_pins"]) == {"GPIO1", "GPIO12"}
    assert ok_rep["has_while_true"] is True
    assert ok_rep["has_sleep_in_loop"] is True

    # 2. Direct illegal Pin(99) caught even if io_binding is empty/clean!
    bad_pin = "from machine import Pin\np = Pin(99, Pin.OUT)\n"
    rep = validate_micropython_code(bad_pin, empty_binding, DEFAULT_CAPABILITY)
    assert rep["passed"] is False
    assert any(e["rule"] == "PIN_WHITELIST" for e in rep["errors"])

    # 3. Variable-assigned illegal Pin caught (HEATER = 99; Pin(HEATER))
    bad_var_pin = "from machine import Pin\nHEATER = 99\np = Pin(HEATER, Pin.OUT)\n"
    assert validate_micropython_code(bad_var_pin, empty_binding, DEFAULT_CAPABILITY)["passed"] is False

    # 4. Aliased module import `import machine as m; m.Pin(99)` caught
    bad_alias_pin = "import machine as m\np = m.Pin(99)\n"
    assert validate_micropython_code(bad_alias_pin, empty_binding, DEFAULT_CAPABILITY)["passed"] is False

    # 5. Dynamic pin expression `Pin(1 + 98)` blocked
    bad_dyn_pin = "from machine import Pin\np = Pin(1 + 98)\n"
    assert validate_micropython_code(bad_dyn_pin, empty_binding, DEFAULT_CAPABILITY)["passed"] is False

    # 6. `from machine import mem32` blocked by ImportFrom allowlist
    bad_mem = "from machine import mem32\nmem32[0x1000] = 1\n"
    rep_mem = validate_micropython_code(bad_mem, empty_binding, DEFAULT_CAPABILITY)
    assert rep_mem["passed"] is False
    assert any(e["rule"] == "FORBIDDEN_IMPORT" for e in rep_mem["errors"])

    # 7. `import os` & `getattr(os, "sys"+"tem")` blocked
    bad_os = 'import os\ngetattr(os, "sys" + "tem")("id")\n'
    rep_os = validate_micropython_code(bad_os, empty_binding, DEFAULT_CAPABILITY)
    assert rep_os["passed"] is False
    assert any(e["rule"] == "FORBIDDEN_IMPORT" for e in rep_os["errors"])
    assert any(e["rule"] == "FORBIDDEN_API" for e in rep_os["errors"])

    # 8. `import socket` blocked
    assert validate_micropython_code("import socket\n", empty_binding, DEFAULT_CAPABILITY)["passed"] is False

    # 9. `open("/flash/boot.py", "w")` and `open("config.json", "w")` blocked; read-only `open("config.json", "r")` allowed
    bad_open = 'f = open("/flash/boot.py", "w")\nf.write("pwn")\n'
    rep_open = validate_micropython_code(bad_open, empty_binding, DEFAULT_CAPABILITY)
    assert rep_open["passed"] is False
    assert any(e["rule"] == "PATH_SAFETY" for e in rep_open["errors"])
    assert validate_micropython_code('f = open("config.json", "w")\n', empty_binding, DEFAULT_CAPABILITY)["passed"] is False
    assert validate_micropython_code('import json\nwith open("config.json", "r") as f:\n    cfg = json.load(f)\n', empty_binding, DEFAULT_CAPABILITY)["passed"] is True

    # 10. Oversized script blocked
    huge = "x = 1\n" * 20000
    rep_huge = validate_micropython_code(huge, empty_binding, DEFAULT_CAPABILITY)
    assert rep_huge["passed"] is False
    assert any(e["rule"] == "RESOURCE_LIMIT" for e in rep_huge["errors"])

    # 11. Round-2 Red-Team AST Aliasing & Attribute Escape Payloads (all 7 MUST fail)
    escape_payloads = {
        "alias_eval": 'e = eval\ne("1+1")\n',
        "alias_import": 'imp = __import__\nimp("os")\n',
        "alias_open": 'op = open\nf = op("boot.py", "w")\n',
        "alias_pin": "from machine import Pin\nP = Pin\np = P(99, Pin.OUT)\n",
        "attr_pin_alias": "import machine\nfn = machine.Pin\np = fn(99)\n",
        "machine_reset": "import machine\nmachine.reset()\n",
        "machine_rebind": "import machine\nm2 = machine\nm2.deepsleep()\n",
    }
    for label, payload in escape_payloads.items():
        r_esc = validate_micropython_code(payload, empty_binding, DEFAULT_CAPABILITY)
        assert r_esc["passed"] is False, f"AST escape payload `{label}` was NOT blocked! report={r_esc}"


def test_fix09_real_llm_upstream_error_no_silent_mock_charge(client: TestClient, monkeypatch):
    """P0-FAKE-02: Real provider failure must return 502 with cost_usd=0.0, NEVER silently mock & charge real price."""
    hb = login_bearer_headers(client, "admin", "admin123")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-env-key-123456789")

    async def fake_post(self, url, **kwargs):
        return httpx.Response(500, text="upstream boom with sk-test-env-key-123456789")

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    r = client.post(
        "/api/agent/chat",
        headers=hb,
        json={"message": "测试真实上游失败", "provider": "openai_compatible"},
    )
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "LLM_UPSTREAM_ERROR"
    assert "sk-test-env-key-123456789" not in r.text

    # Verify zero cost recorded for failed upstream call
    db = database.SessionLocal()
    try:
        call = db.query(LlmCall).order_by(LlmCall.id.desc()).first()
        assert call is not None
        assert call.status == "upstream_error"
        assert call.cost_usd == 0.0
    finally:
        db.close()


def test_fix12_real_hybrid_rag_chunks_bm25_vector_rrf(client: TestClient):
    """FIX-12: RagChunk populated with real 256-dim vectors & terms; hybrid RRF ranks semantic & lexical matches accurately."""
    hb = login_bearer_headers(client, "admin", "admin123")

    up = client.post(
        "/api/rag/upload",
        headers=hb,
        data={
            "scope": "public",
            "title": "光伏逆变器过压保护与CAN通信规范",
            "version": "v2.1.0",
            "board": "AI-PLC-S3-V2",
            "firmware": "v2.1.0",
            "content": "直流母线电压超过850V时必须在50ms内断开并网继电器，并通过CAN总线发送过压故障码0xE402。\n\n正常储能并网周期为200ms。",
        },
    )
    assert up.status_code == 200
    doc_id = up.json()["id"]

    # Verify RagChunk actually persisted non-empty 256-dim vector & BM25 terms
    db = database.SessionLocal()
    try:
        chunks = db.query(RagChunk).filter(RagChunk.doc_id == doc_id).all()
        assert len(chunks) >= 1
        vec = json.loads(chunks[0].vector_json)
        terms = json.loads(chunks[0].terms_json)
        assert len(vec) == 256 and any(v != 0.0 for v in vec)
        assert len(terms) > 5
    finally:
        db.close()

    # Hybrid search ranks the PV doc #1 and returns real hybrid_rrf breakdown for Admin B
    res = client.get("/api/rag/search", headers=hb, params={"q": "母线过压并网继电器故障码"}).json()
    assert res["count"] >= 1
    top = res["items"][0]
    assert top["id"] == doc_id
    assert top["retrieval_mode"] == "hybrid_rrf"
    assert top["score"] > 0 and top["vector_score"] > 0


def test_fix13_multiturn_chat_sessions_and_structured_llm_auto_repair(client: TestClient, monkeypatch):
    """FIX-13: ChatSession/ChatMessage multi-turn persistence + structured LLM codegen with 1-shot auto-repair."""
    hb = login_bearer_headers(client, "admin", "admin123")

    # 1. Multi-turn ChatSession persistence
    r1 = client.post("/api/agent/chat", headers=hb, json={"message": "我的目标温度设定在45到55度", "provider": "mock_plc"})
    assert r1.status_code == 200
    sid = r1.json()["session_id"]
    assert r1.json()["history_turns_used"] == 0

    r2 = client.post(
        "/api/agent/chat",
        headers=hb,
        json={"session_id": sid, "message": "把刚才上限调到60度", "provider": "mock_plc"},
    )
    assert r2.status_code == 200
    assert r2.json()["session_id"] == sid
    assert r2.json()["history_turns_used"] == 1

    msgs = client.get(f"/api/agent/sessions/{sid}/messages", headers=hb).json()["items"]
    assert len(msgs) == 4
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]

    sessions = client.get("/api/agent/sessions", headers=hb).json()["items"]
    assert any(s["id"] == sid for s in sessions)

    # 2. Structured real LLM codegen with 1-shot auto-repair when attempt 1 uses forbidden Pin(99)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-structured-codegen-999")
    call_counter = {"n": 0}

    async def fake_post(self, url, **kwargs):
        call_counter["n"] += 1
        if call_counter["n"] == 1:
            # First LLM attempt violates Pin whitelist (Pin(99))
            bad_payload = {
                "main_py": "import time\nfrom machine import Pin\np = Pin(99, Pin.OUT)\nwhile True:\n    time.sleep_ms(500)\n",
                "config": {"sampling_ms": 500},
                "io_binding": {"board": "AI-PLC-S3-V2", "capability_version": "cap-2.1.0", "bindings": [{"name": "p", "pin": "GPIO99"}]},
                "design_notes": "bad draft",
            }
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(bad_payload)}}], "usage": {"prompt_tokens": 50, "completion_tokens": 40}})
        elif call_counter["n"] == 2:
            # Auto-repair attempt fixes Pin to valid GPIO12 + GPIO1 + GPIO4 + GPIO16
            good_payload = {
                "main_py": (
                    "import time\nfrom machine import Pin, ADC, PWM\n"
                    "adc = ADC(Pin(1))\nestop = Pin(4, Pin.IN, Pin.PULL_UP)\n"
                    "heater = Pin(12, Pin.OUT)\nfan = PWM(Pin(16), freq=1000)\n"
                    "while True:\n    try:\n        if estop.value() == 0:\n            heater.value(0)\n"
                    "    except Exception:\n        heater.value(0)\n    time.sleep_ms(500)\n"
                ),
                "config": {"sampling_ms": 500, "temp_low": 35.0, "temp_high": 65.0},
                "io_binding": {
                    "board": "AI-PLC-S3-V2",
                    "capability_version": "cap-2.1.0",
                    "bindings": [
                        {"name": "adc", "pin": "GPIO1", "mode": "ADC_12BIT", "group": "AI_ADC"},
                        {"name": "estop", "pin": "GPIO4", "mode": "INPUT_PULL_UP", "group": "DI"},
                        {"name": "heater", "pin": "GPIO12", "mode": "RELAY", "group": "DO_RELAY"},
                        {"name": "fan", "pin": "GPIO16", "mode": "PWM_1KHZ", "group": "PWM"},
                    ],
                },
                "design_notes": "已修复引脚至合法白名单并补充急停联锁",
            }
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(good_payload)}}], "usage": {"prompt_tokens": 80, "completion_tokens": 70}})
        else:
            # Third call: AI code reviewer JSON
            rev_payload = {"score_delta": 0, "logic_alignment": "与流程图急停与温控完全一致", "risks": [], "suggestions": ["可批准打包"]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(rev_payload)}}], "usage": {"prompt_tokens": 40, "completion_tokens": 25}})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    flow = client.post("/api/flows", headers=hb, json={"name": "自动修复测试流程", "device_id": 1}).json()
    conf = client.post(f"/api/flows/{flow['id']}/confirm", headers=hb).json()
    gen = client.post(
        "/api/code/generate",
        headers=hb,
        json={"flow_id": flow["id"], "snapshot_hash": conf["snapshot"]["snapshot_hash"], "device_id": 1, "provider": "openai_compatible"},
    )
    assert gen.status_code == 200, gen.text
    gdata = gen.json()
    assert call_counter["n"] == 3  # attempt 1 + auto-repair + AI reviewer
    assert gdata["review_status"] == "pending_review"
    assert gdata["ai_review_report"]["overall_score"] >= 90
    assert gdata["ai_review_report"]["reviewer_mode"] == "ast_plus_real_api"
    assert "GPIO12" in gdata["validation_report"]["ast_extracted_pins"]


def test_fix14_dynamic_questionnaire_to_flowchart_and_business_boundaries(client: TestClient):
    """FIX-14 & FIX-15: Dynamic flow pins/thresholds, 422 template schema, 429 quota, billing charts & 500 ring logs."""
    hb = login_bearer_headers(client, "admin", "admin123")

    # 1. Invalid template schema -> 422
    assert client.post(
        "/api/questionnaires/templates",
        headers=hb,
        json={"raw_content": "title: bad\nquestions:\n  - id: q1\n    label: test\n    type: invalid_type\n", "format": "yaml"},
    ).status_code == 422

    # 2. Dynamic flowchart picks up custom pins (GPIO2, GPIO5, GPIO13, GPIO17) & thresholds (30°C / 70°C)
    flow = client.post(
        "/api/flows",
        headers=hb,
        json={
            "name": "自定义引脚流程",
            "device_id": 1,
            "answers": {
                "board_type": "AI-PLC-S3-V2",
                "peripherals": ["NTC温度传感器(ADC)", "加热继电器(DO)", "散热风扇(PWM)", "报警蜂鸣器(DO)"],
                "pin_mapping": "ADC=GPIO2, ESTOP=GPIO5, HEATER=GPIO13, FAN=GPIO17, BUZZER=GPIO14",
                "sampling_ms": 250,
                "control_target": "低于 30°C 加热，高于 70°C 启动散热风扇",
            },
        },
    ).json()
    nodes_by_id = {n["id"]: n for n in flow["nodes"]}
    assert nodes_by_id["n_sensor"]["data"]["pin"] == "GPIO2"
    assert nodes_by_id["n_estop"]["data"]["pin"] == "GPIO5"
    assert nodes_by_id["n_heat"]["data"]["pin"] == "GPIO13"
    assert nodes_by_id["n_cool"]["data"]["pin"] == "GPIO17"
    assert nodes_by_id["n_logic"]["data"]["threshold_low"] == 30.0
    assert nodes_by_id["n_logic"]["data"]["threshold_high"] == 70.0
    assert nodes_by_id["n_sensor"]["data"]["sampling_ms"] == 250

    # 3. Quota exceeded 429 enforcement + billing summary/chart verification
    u_low = client.post(
        "/api/users",
        headers=hb,
        json={"username": "low_quota_a", "password": "pwd123", "role": "A", "quota_usd": 0.00001},
    ).json()
    h_low = login_bearer_headers(client, "low_quota_a", "pwd123")
    assert client.post("/api/agent/chat", headers=h_low, json={"message": "call 1", "provider": "mock_plc"}).status_code == 200
    r_q = client.post("/api/agent/chat", headers=h_low, json={"message": "call 2", "provider": "mock_plc"})
    assert r_q.status_code == 429 and r_q.json()["error"]["code"] == "QUOTA_EXCEEDED"

    summary = client.get("/api/billing/summary", headers=h_low).json()
    chart = client.get("/api/billing/chart", headers=h_low).json()
    assert summary["scope"] == "self" and summary["total_calls"] == 1 and summary["total_cost_usd"] > 0
    assert len(chart["by_model"]["labels"]) == 1

    # 4. Ring log truncation (max 500) + sensitive log redaction + limit<=500 guard
    batch = [{"level": "INFO", "message": f"line {i} password=secret_{i} sk-leak123456789"} for i in range(520)]
    assert client.post("/api/run-logs", headers=hb, json={"device_id": 1, "logs": batch}).status_code == 200
    assert client.get("/api/run-logs", headers=hb, params={"device_id": 1, "limit": 600}).status_code == 422
    logs = client.get("/api/run-logs", headers=hb, params={"device_id": 1, "limit": 500}).json()["items"]
    assert len(logs) == config.RING_LOG_LIMIT
    assert "line 20 " in logs[0]["message"] and "line 519 " in logs[-1]["message"]
    assert all("sk-leak123456789" not in row["message"] and "secret_" not in row["message"] for row in logs)


def test_rag_version_reindex_manual_review_project_membership_and_session_delete(client: TestClient):
    """Verify RAG version update re-indexes hybrid chunks, manual AI review works, project membership grants access, and session deletion cascades."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    # 1. PATCH RAG doc creates new version, preserves v1, and updates hybrid chunks immediately
    docs = client.get("/api/rag/docs", headers=hb, params={"scope": "public"}).json()["items"]
    doc_id = docs[0]["id"]
    upd = client.patch(
        f"/api/rag/docs/{doc_id}",
        headers=hb,
        json={"content": "升级版硬件规范：新增 RS485 差分隔离通信与看门狗喂狗超时保护 2000ms。"},
    )
    assert upd.status_code == 200
    versions = client.get(f"/api/rag/docs/{doc_id}/versions", headers=hb).json()["items"]
    assert len(versions) == 2
    hits = client.get("/api/rag/search", headers=hb, params={"q": "RS485差分隔离看门狗"}).json()["items"]
    assert any(h["id"] == doc_id for h in hits)

    # 2. Manual re-review endpoint works
    flow = client.post("/api/flows", headers=hb, json={"name": "复审测试流程", "device_id": 1}).json()
    conf = client.post(f"/api/flows/{flow['id']}/confirm", headers=hb).json()
    art = client.post(
        "/api/code/generate",
        headers=hb,
        json={"flow_id": flow["id"], "snapshot_hash": conf["snapshot"]["snapshot_hash"], "device_id": 1, "provider": "mock_plc"},
    ).json()
    rev = client.post(f"/api/code/artifacts/{art['id']}/review", headers=hb, json={"provider": "mock_plc"})
    assert rev.status_code == 200 and rev.json()["ai_review_report"]["overall_score"] >= 80

    # 3. Adding Role A as explicit member of Project 2 unlocks Project 2 cleanly
    p2 = client.post("/api/projects", headers=hb, json={"name": "共享项目P2"}).json()
    me_a = client.get("/api/me", headers=ha).json()
    assert client.get("/api/devices", headers={**ha, "X-Project-ID": str(p2["id"])}).status_code == 403
    assert client.post(f"/api/projects/{p2['id']}/members", headers=hb, json={"user_id": me_a["id"]}).status_code == 200
    assert client.get("/api/devices", headers={**ha, "X-Project-ID": str(p2["id"])}).status_code == 200

    # 4. Deleting a ChatSession cascades cleanly
    s_res = client.post("/api/agent/chat", headers=ha, json={"message": "测试会话删除", "provider": "mock_plc"}).json()
    sid = s_res["session_id"]
    assert client.delete(f"/api/agent/sessions/{sid}", headers=ha).status_code == 200
    assert client.get(f"/api/agent/sessions/{sid}/messages", headers=ha).status_code == 404


def test_round2_default_provider_none_triggers_real_ai_review(client: TestClient, monkeypatch):
    """Round-2 FIX-13: When LLM_API_KEY env var is set and provider is omitted (None), AI code review MUST use real LLM."""
    hb = login_bearer_headers(client, "admin", "admin123")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-default-provider-none-123")

    valid_payload = {
        "main_py": (
            "import time\nfrom machine import Pin, ADC, PWM\n"
            "adc = ADC(Pin(1))\nestop = Pin(4, Pin.IN, Pin.PULL_UP)\n"
            "heater = Pin(12, Pin.OUT)\nfan = PWM(Pin(16), freq=1000)\n"
            "while True:\n    try:\n        if estop.value() == 0:\n            heater.value(0)\n"
            "    except Exception:\n        heater.value(0)\n    time.sleep_ms(500)\n"
        ),
        "config": {"sampling_ms": 500},
        "io_binding": {"board": "AI-PLC-S3-V2", "capability_version": "cap-2.1.0", "bindings": [{"name": "heater", "pin": "GPIO12"}]},
        "design_notes": "ok",
    }
    rev_payload = {"score_delta": 0, "logic_alignment": "默认 provider=None 也真实触发了 AI 评审", "risks": [], "suggestions": ["LGTM"]}
    calls = {"n": 0}

    async def fake_post(self, url, **kwargs):
        calls["n"] += 1
        body = valid_payload if calls["n"] == 1 else rev_payload
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}], "usage": {"prompt_tokens": 30, "completion_tokens": 20}})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    flow = client.post("/api/flows", headers=hb, json={"name": "默认Provider审查测试", "device_id": 1}).json()
    conf = client.post(f"/api/flows/{flow['id']}/confirm", headers=hb).json()
    gen = client.post(
        "/api/code/generate",
        headers=hb,
        json={"flow_id": flow["id"], "snapshot_hash": conf["snapshot"]["snapshot_hash"], "device_id": 1},
    )
    assert gen.status_code == 200, gen.text
    assert calls["n"] == 2
    assert gen.json()["ai_review_report"]["reviewer_mode"] == "ast_plus_real_api"



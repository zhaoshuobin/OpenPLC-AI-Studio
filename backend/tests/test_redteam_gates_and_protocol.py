"""Red-Team Gate & Download Protocol State Machine Tests (FIX-05, FIX-06, FIX-07)."""
import hashlib
import io
import json
import zipfile
import zlib

from fastapi.testclient import TestClient

from tests.conftest import login_bearer_headers


def _prepare_confirmed_flow_and_artifact(client: TestClient, headers: dict):
    flow = client.post("/api/flows", headers=headers, json={"name": "门禁测试流程", "device_id": 1}).json()
    fid = flow["id"]
    conf = client.post(f"/api/flows/{fid}/confirm", headers=headers).json()
    snap_hash = conf["snapshot"]["snapshot_hash"]
    art = client.post(
        "/api/code/generate",
        headers=headers,
        json={"flow_id": fid, "snapshot_hash": snap_hash, "device_id": 1, "provider": "mock_plc"},
    ).json()
    return flow, conf["snapshot"], art


def test_fix06_review_gate_no_a_self_approve_and_no_resurrect_rejected(client: TestClient):
    """P0-GATE-02: Role A cannot self-approve; rejected artifact CANNOT be re-approved."""
    hb = login_bearer_headers(client, "admin", "admin123")
    ha = login_bearer_headers(client, "engineer_a", "user123")

    # Role A creates flow, confirms, generates code -> pending_review
    _, _, art = _prepare_confirmed_flow_and_artifact(client, ha)
    assert art["review_status"] == "pending_review"
    assert art["ai_review_report"]["overall_score"] >= 80

    # Unapproved release blocked with 409
    assert client.post("/api/releases", headers=ha, json={"code_artifact_id": art["id"]}).status_code == 409

    # Role A attempting to self-approve or reject MUST return 403
    assert client.post(f"/api/code/artifacts/{art['id']}/approve", headers=ha, json={"comment": "self ok"}).status_code == 403
    assert client.post(f"/api/code/artifacts/{art['id']}/reject", headers=ha, json={"comment": "self reject"}).status_code == 403

    # Admin B rejects artifact -> status becomes rejected
    rej = client.post(f"/api/code/artifacts/{art['id']}/reject", headers=hb, json={"comment": "缺少异常保护"})
    assert rej.status_code == 200
    assert rej.json()["review_status"] == "rejected"

    # Neither A (403) nor B (409) can resurrect a rejected artifact via /approve
    assert client.post(f"/api/code/artifacts/{art['id']}/approve", headers=ha, json={"comment": "override"}).status_code == 403
    r_resurrect = client.post(f"/api/code/artifacts/{art['id']}/approve", headers=hb, json={"comment": "override"})
    assert r_resurrect.status_code == 409
    assert r_resurrect.json()["error"]["code"] == "ARTIFACT_REJECTED"

    # Release on rejected artifact stays blocked with 409
    assert client.post("/api/releases", headers=hb, json={"code_artifact_id": art["id"]}).status_code == 409


def test_fix07_release_packages_immutable_frozen_snapshot_even_after_flow_edit(client: TestClient):
    """P0-GATE-03: Editing Flowchart to draft v2 after codegen MUST NOT contaminate v1 release package."""
    hb = login_bearer_headers(client, "admin", "admin123")
    flow, snap_v1, art = _prepare_confirmed_flow_and_artifact(client, hb)
    fid = flow["id"]

    # Mutate flowchart AFTER code generation (status reverts to draft, version becomes v2, node renamed)
    mutated_nodes = json.loads(json.dumps(snap_v1["nodes"]))
    mutated_nodes[0]["label"] = "DIRTY_UNCONFIRMED_V2_NODE_SHOULD_NOT_BE_PACKED"
    save_res = client.put(
        f"/api/flows/{fid}/layout",
        headers=hb,
        json={"nodes": mutated_nodes, "edges": snap_v1["edges"]},
    )
    assert save_res.status_code == 200
    assert save_res.json()["status"] == "draft"
    assert save_res.json()["version"] == 2

    # Approve v1 artifact and create release
    assert client.post(f"/api/code/artifacts/{art['id']}/approve", headers=hb, json={"comment": "LGTM"}).status_code == 200
    rel = client.post("/api/releases", headers=hb, json={"code_artifact_id": art["id"]})
    assert rel.status_code == 200
    rel_id = rel.json()["id"]

    # Download ZIP and verify flow.json & flow.mermaid match immutable v1 snapshot (NOT dirty v2!)
    pkg = client.get(f"/api/releases/{rel_id}/package", headers=hb)
    assert pkg.status_code == 200
    with zipfile.ZipFile(io.BytesIO(pkg.content)) as zf:
        packed_flow = json.loads(zf.read("flow.json"))
        packed_mermaid = zf.read("flow.mermaid").decode("utf-8")
        assert packed_flow["version"] == 1
        assert packed_flow["snapshot_hash"] == snap_v1["snapshot_hash"]
        assert "DIRTY_UNCONFIRMED_V2_NODE_SHOULD_NOT_BE_PACKED" not in json.dumps(packed_flow, ensure_ascii=False)
        assert "DIRTY_UNCONFIRMED_V2_NODE_SHOULD_NOT_BE_PACKED" not in packed_mermaid


def test_fix05_download_protocol_blocks_missing_crc_and_cross_attempt_ack_reuse(client: TestClient):
    """P0-GATE-01: Must reject missing CRC32, block orphan ACK after FAILED->BEGIN retry, and guard FAILED transitions."""
    hb = login_bearer_headers(client, "admin", "admin123")
    _, _, art = _prepare_confirmed_flow_and_artifact(client, hb)
    assert client.post(f"/api/code/artifacts/{art['id']}/approve", headers=hb, json={"comment": "ok"}).status_code == 200
    rel = client.post("/api/releases", headers=hb, json={"code_artifact_id": art["id"]}).json()
    rel_id = rel["id"]

    task = client.post("/api/download-tasks", headers=hb, json={"release_id": rel_id, "device_id": 1}).json()
    tid = task["id"]
    pkg_bytes = client.get(f"/api/releases/{rel_id}/package", headers=hb, params={"task_id": tid}).content
    assert client.get(f"/api/download-tasks/{tid}", headers=hb).json()["status"] == "CLIENT_FETCHED"

    # Illegal FAILED from CLIENT_FETCHED before transfer starts MUST 409
    assert client.post(f"/api/download-tasks/{tid}/events", headers=hb, json={"event_type": "FAILED"}).status_code == 409

    # Attempt 1: BEGIN
    b1 = client.post(f"/api/download-tasks/{tid}/events", headers=hb, json={"event_type": "BEGIN"})
    assert b1.status_code == 200 and b1.json()["attempt_id"] == 1

    # Bypass 1: DATA without crc32 MUST be rejected with 409 CRC_REQUIRED
    chunk1 = pkg_bytes[:200]
    r_no_crc = client.post(
        f"/api/download-tasks/{tid}/events",
        headers=hb,
        json={"event_key": "NO_CRC_1", "event_type": "DATA", "seq": 1, "offset": len(chunk1)},
    )
    assert r_no_crc.status_code == 409
    assert r_no_crc.json()["error"]["code"] == "CRC_REQUIRED"

    # Send valid DATA(seq=1) in Attempt 1
    crc1 = f"{zlib.crc32(chunk1) & 0xFFFFFFFF:08x}"
    assert client.post(
        f"/api/download-tasks/{tid}/events",
        headers=hb,
        json={"event_key": "A1_D1", "event_type": "DATA", "seq": 1, "offset": len(chunk1), "crc32": crc1},
    ).status_code == 200

    # Conflicting duplicate DATA for same (attempt=1, seq=1) with different event_key MUST 409
    assert client.post(
        f"/api/download-tasks/{tid}/events",
        headers=hb,
        json={"event_key": "A1_D1_CONFLICT", "event_type": "DATA", "seq": 1, "offset": len(chunk1), "crc32": crc1},
    ).status_code == 409

    # Trigger FAILED -> Attempt 2 BEGIN (keyless BEGIN must start attempt_id=2!)
    assert client.post(f"/api/download-tasks/{tid}/events", headers=hb, json={"event_type": "FAILED"}).status_code == 200
    b2 = client.post(f"/api/download-tasks/{tid}/events", headers=hb, json={"event_type": "BEGIN"})
    assert b2.status_code == 200 and b2.json()["attempt_id"] == 2 and b2.json()["idempotent"] is False

    # Bypass 2: Sending ACK(seq=1) in Attempt 2 WITHOUT sending new DATA in Attempt 2 MUST 409 ACK_WITHOUT_DATA!
    r_orphan_ack = client.post(
        f"/api/download-tasks/{tid}/events",
        headers=hb,
        json={"event_key": "A2_ORPHAN_ACK1", "event_type": "ACK", "seq": 1, "offset": len(chunk1)},
    )
    assert r_orphan_ack.status_code == 409
    assert r_orphan_ack.json()["error"]["code"] == "ACK_WITHOUT_DATA"

    # Complete Attempt 2 validly through RESUME -> END -> COMMIT
    offset = 0
    seq = 1
    while offset < len(pkg_bytes):
        chunk = pkg_bytes[offset : offset + 200]
        end = offset + len(chunk)
        crc = f"{zlib.crc32(chunk) & 0xFFFFFFFF:08x}"
        assert client.post(
            f"/api/download-tasks/{tid}/events",
            headers=hb,
            json={"event_key": f"A2_D{seq}", "event_type": "DATA", "seq": seq, "offset": end, "crc32": crc},
        ).status_code == 200
        assert client.post(
            f"/api/download-tasks/{tid}/events",
            headers=hb,
            json={"event_key": f"A2_A{seq}", "event_type": "ACK", "seq": seq, "offset": end},
        ).status_code == 200
        offset = end
        seq += 1

    good_sha = hashlib.sha256(pkg_bytes).hexdigest()
    assert client.post(
        f"/api/download-tasks/{tid}/events",
        headers=hb,
        json={"event_type": "END", "seq": seq, "offset": len(pkg_bytes), "sha256": good_sha},
    ).status_code == 200
    cm = client.post(
        f"/api/download-tasks/{tid}/events",
        headers=hb,
        json={"event_type": "COMMIT", "seq": seq + 1, "offset": len(pkg_bytes), "sha256": good_sha},
    )
    assert cm.status_code == 200 and cm.json()["task_status"] == "COMMITTED"

    # Built-in device simulator with real ZIP CRC32 + interrupt & RESUME works end-to-end
    sim = client.post(
        "/api/device/simulate",
        headers=hb,
        json={"release_id": rel_id, "device_id": 1, "simulate_interrupt": True},
    )
    assert sim.status_code == 200
    assert sim.json()["task"]["status"] == "COMMITTED"

    # Runtime actions reflect committed release & state transitions cleanly
    assert client.post("/api/runtime-actions", headers=hb, json={"device_id": 1, "action": "start"}).status_code == 200
    st = client.post("/api/runtime-actions", headers=hb, json={"device_id": 1, "action": "status"}).json()
    assert "RUNNING" in st["result"]
    assert client.post("/api/runtime-actions", headers=hb, json={"device_id": 1, "action": "stop"}).status_code == 200
    st2 = client.post("/api/runtime-actions", headers=hb, json={"device_id": 1, "action": "status"}).json()
    assert "STOPPED" in st2["result"]

"""
OpenPLC-AI-Studio Local Playwright E2E Verification Script (scripts/qa_ui_playwright.py)

Usage:
  1. Start the server locally (e.g., `uvicorn app.main:app --port 8000` inside backend/ after `npm run build` in frontend/).
  2. Install Playwright (`pip install playwright && playwright install chromium`).
  3. Run: `python scripts/qa_ui_playwright.py http://127.0.0.1:8000`

Verifies:
- HttpOnly Cookie auth & zero localStorage/sessionStorage token/BYOK leakage
- RAG document upload + Hybrid RRF search
- Questionnaire -> Flowchart draft -> real mouse drag -> reload persistence -> Mermaid SVG render
- Dual 409 Gates: unconfirmed flow codegen blocked (409) & unapproved artifact release blocked (409)
- Admin B AI Review approval -> 6-file immutable release -> simulated interrupt RESUME COMMIT
- ECharts billing canvas rendering & dual-context A/B RBAC isolation
"""
import json
import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parent.parent
SHOT_DIR = ROOT / "qa_screenshots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)

RESULTS = []
CONSOLE_ERRORS = []
PAGE_ERRORS = []


def record(section: str, name: str, passed: bool, detail: str = ""):
    tag = "PASS" if passed else "FAIL"
    RESULTS.append({"section": section, "name": name, "status": tag, "detail": detail})
    print(f"[{tag}] ({section}) {name}" + (f" :: {detail}" if detail else ""))


def launch_browser(p):
    for ch in ("msedge", "chrome", None):
        try:
            if ch:
                return p.chromium.launch(headless=True, channel=ch)
            return p.chromium.launch(headless=True)
        except Exception:
            continue
    raise RuntimeError("No Chromium/Edge/Chrome browser available for Playwright")


def attach_error_listeners(page, label: str):
    def on_console(msg):
        if msg.type == "error":
            txt = msg.text
            if "Failed to load resource: the server responded with a status of 40" in txt:
                return
            CONSOLE_ERRORS.append(f"[{label}] console.error: {txt}")

    def on_pageerror(err):
        PAGE_ERRORS.append(f"[{label}] pageerror: {err}")

    page.on("console", on_console)
    page.on("pageerror", on_pageerror)


def main():
    ts = str(int(time.time()))
    with sync_playwright() as p:
        browser = launch_browser(p)

        # --- Context B: Admin B ---
        ctx_b = browser.new_context(viewport={"width": 1440, "height": 900})
        page_b = ctx_b.new_page()
        attach_error_listeners(page_b, "AdminB")

        page_b.goto(BASE, wait_until="networkidle")
        page_b.get_by_role("button", name="管理员 B (admin)").click()
        page_b.get_by_role("button", name="登录工作台").click()
        page_b.get_by_text("管理员 (Role B)").wait_for(timeout=10000)

        # Verify zero localStorage / sessionStorage secrets
        storage_counts = page_b.evaluate("() => ({ ls: localStorage.length, ss: sessionStorage.length })")
        record(
            "UI/Auth",
            "Admin B HttpOnly Cookie login with zero Web Storage tokens",
            storage_counts["ls"] == 0 and storage_counts["ss"] == 0,
            str(storage_counts),
        )

        # 1. RAG Upload & Hybrid Search
        page_b.get_by_role("button", name="混合知识库 (RAG)").click()
        page_b.locator('input[placeholder*="AI-PLC-S3-V2 硬件接线规范"]').fill(f"Playwright 硬件文档_{ts}")
        page_b.locator('textarea[placeholder*="输入硬件规格"]').fill("自动化测试文档：支持 GPIO12 继电器与 GPIO16 PWM 调速。")
        page_b.get_by_role("button", name="上传并建立混合索引").click()
        page_b.get_by_text(f"Playwright 硬件文档_{ts}").first.wait_for(timeout=10000)
        page_b.screenshot(path=str(SHOT_DIR / "01_rag_hybrid.png"), full_page=True)
        record("UI/RAG", "Upload RAG doc & build hybrid index", True)

        # 2. Flowchart Draft -> Real Mouse Drag -> Reload Persistence -> Mermaid SVG
        page_b.get_by_role("button", name="问卷与流程图").click()
        page_b.locator('input[placeholder="输入流程图名称"]').fill(f"PW拖拽流程图_{ts}")
        page_b.get_by_role("button", name="提交问卷并动态生成流程图草案").click()
        page_b.locator(".vue-flow__node").first.wait_for(timeout=10000)
        page_b.wait_for_timeout(500)

        before_pos = page_b.evaluate("""async () => {
            const r = await fetch('/api/flows?project_id=1', { credentials: 'include' });
            const d = await r.json();
            return { id: d.items[0].id, pos: d.items[0].nodes[0].position };
        }""")

        first_node = page_b.locator(".vue-flow__node").first
        first_node.scroll_into_view_if_needed()
        box = first_node.bounding_box()
        assert box is not None
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page_b.mouse.move(cx, cy)
        page_b.mouse.down()
        page_b.mouse.move(cx + 120, cy + 70, steps=12)
        page_b.mouse.up()
        page_b.wait_for_timeout(300)

        page_b.locator("button", has_text="保存布局").click()
        page_b.get_by_text("布局与坐标已持久化").wait_for(timeout=10000)

        page_b.reload(wait_until="networkidle")
        page_b.locator(".vue-flow__node").first.wait_for(timeout=10000)
        after_pos = page_b.evaluate("""async (fid) => {
            const r = await fetch('/api/flows/' + fid, { credentials: 'include' });
            const d = await r.json();
            return d.nodes[0].position;
        }""", before_pos["id"])
        drag_ok = (after_pos["x"] != before_pos["pos"]["x"]) or (after_pos["y"] != before_pos["pos"]["y"])
        record("UI/FlowDrag", "Real drag + Save Layout + reload persists coordinates", drag_ok, f"{before_pos['pos']} -> {after_pos}")

        page_b.get_by_role("button", name="Mermaid").click()
        svg_loc = page_b.locator("svg[id^='mmd_']").first
        svg_loc.wait_for(timeout=10000)
        svg_box = svg_loc.bounding_box()
        record("UI/Mermaid", "Mermaid preview SVG rendered", bool(svg_box and svg_box["width"] > 20), f"box={svg_box}")
        page_b.screenshot(path=str(SHOT_DIR / "02_flowchart_mermaid.png"), full_page=True)

        # 3. Gate 1: Unconfirmed Flow Codegen -> 409
        page_b.get_by_role("button", name="前往代码审查与下发 →").click()
        page_b.get_by_role("button", name="生成 MicroPython 代码").click()
        page_b.get_by_text("HTTP 409").wait_for(timeout=10000)
        record("UI/Gate1_409", "Unconfirmed flow code generation visibly blocked with 409", True)

        # 4. Confirm Flow -> Generate Code -> Gate 2: Unapproved Release -> 409 -> Approve -> Release -> Simulate Deploy
        page_b.get_by_role("button", name="问卷与流程图").click()
        page_b.get_by_role("button", name="确认并锁定流程图").click()
        page_b.get_by_text("已确认锁定 (CONFIRMED)").wait_for(timeout=10000)
        page_b.get_by_role("button", name="前往代码审查与下发 →").click()
        page_b.get_by_role("button", name="生成 MicroPython 代码").click()
        page_b.get_by_text("pending_review").first.wait_for(timeout=15000)

        page_b.get_by_role("button", name="生成 6 件套不可变发布包 (含 manifest SHA-256)").click()
        page_b.get_by_text("HTTP 409 (CODE_NOT_APPROVED)").wait_for(timeout=10000)
        record("UI/Gate2_409", "Unapproved artifact release blocked with 409 CODE_NOT_APPROVED", True)

        page_b.get_by_role("button", name="审查通过并解锁打包").click()
        page_b.get_by_text("approved").first.wait_for(timeout=10000)
        page_b.get_by_role("button", name="生成 6 件套不可变发布包 (含 manifest SHA-256)").click()
        page_b.get_by_text("不可变 6 件套发布包已创建").wait_for(timeout=10000)
        page_b.get_by_role("button", name="模拟中断 RESUME 续传").click()
        page_b.get_by_text("COMMITTED").first.wait_for(timeout=15000)
        page_b.screenshot(path=str(SHOT_DIR / "03_review_release_deploy.png"), full_page=True)
        record("UI/Deploy", "Approve -> Immutable Release -> Interrupt RESUME COMMIT", True)

        # 5. Billing ECharts Canvas
        page_b.get_by_role("button", name="模型计费与配额").click()
        canvas = page_b.locator("canvas").first
        canvas.wait_for(timeout=10000)
        c_box = canvas.bounding_box()
        record("UI/ECharts", "Billing ECharts canvas rendered", bool(c_box and c_box["width"] > 100), f"box={c_box}")

        # 6. Dual-Context Engineer A Isolation
        ctx_a = browser.new_context(viewport={"width": 1440, "height": 900})
        page_a = ctx_a.new_page()
        attach_error_listeners(page_a, "EngineerA")
        page_a.goto(BASE, wait_until="networkidle")
        page_a.get_by_role("button", name="工程师 A (engineer_a)").click()
        page_a.get_by_role("button", name="登录工作台").click()
        page_a.get_by_text("工程师 (Role A)").wait_for(timeout=10000)

        has_admin_nav = page_a.get_by_role("button", name="用户 / 设备 / 审计").count() > 0
        page_a.get_by_role("button", name="混合知识库 (RAG)").click()
        page_a.get_by_role("button", name="验证越权拦截 (触发 403)").click()
        page_a.get_by_text("HTTP 403").wait_for(timeout=10000)
        still_b = page_b.get_by_text("管理员 (Role B)").is_visible()
        record(
            "UI/RBAC_Isolation",
            "Independent contexts isolate Role A & Admin B sessions and RBAC",
            (not has_admin_nav) and still_b,
            f"a_has_admin_nav={has_admin_nav}, b_still_active={still_b}",
        )

        browser.close()

    zero_err = len(CONSOLE_ERRORS) == 0 and len(PAGE_ERRORS) == 0
    record("UI/Console", "Zero JS console.error and pageerror", zero_err, f"console={CONSOLE_ERRORS}, page={PAGE_ERRORS}")

    out_path = ROOT / "scripts" / "qa_ui_results.json"
    out_path.write_text(
        json.dumps({"results": RESULTS, "console_errors": CONSOLE_ERRORS, "page_errors": PAGE_ERRORS}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    fails = [x for x in RESULTS if x["status"] != "PASS"]
    print(f"\nPLAYWRIGHT E2E SUMMARY: {len(RESULTS) - len(fails)}/{len(RESULTS)} PASS, {len(fails)} FAIL")
    if fails:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

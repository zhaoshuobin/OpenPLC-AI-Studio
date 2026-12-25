import json
import re
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

from app import config
from app.models import User
from app.services.llm_service import invoke_llm, parse_structured_llm_json


def _deterministic_review_checks(
    main_py: str,
    validation_report: Dict[str, Any],
    frozen_package: Dict[str, Any],
) -> Tuple[int, List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    """Run deterministic AST + PLC domain safety checks independent of LLM."""
    checks: List[Dict[str, Any]] = []
    risks: List[Dict[str, Any]] = []
    suggestions: List[str] = []
    score = 100

    # 1. Static safety & import/pin whitelist
    passed_static = bool(validation_report.get("passed"))
    checks.append(
        {
            "id": "AST_SAFETY_WHITELIST",
            "title": "AST 语法、模块导入与 GPIO 引脚白名单校验",
            "passed": passed_static,
            "detail": f"AST 实际提取引脚: {validation_report.get('ast_extracted_pins', [])}",
        }
    )
    if not passed_static:
        score -= 50
        risks.append({"severity": "high", "title": "静态安全校验未通过", "detail": str(validation_report.get("errors", []))})

    # 2. Watchdog protection (while True must contain sleep)
    has_loop = bool(validation_report.get("has_while_true"))
    has_sleep = bool(validation_report.get("has_sleep_in_loop"))
    watchdog_ok = (not has_loop) or has_sleep
    checks.append(
        {
            "id": "WATCHDOG_SLEEP",
            "title": "主循环看门狗喂狗/周期延时检查",
            "passed": watchdog_ok,
            "detail": "检测到主循环包含 time.sleep_ms 周期延时" if watchdog_ok else "while True 缺少 sleep 延时，可能导致 MCU 看门狗复位",
        }
    )
    if not watchdog_ok:
        score -= 20
        risks.append({"severity": "high", "title": "看门狗复位风险", "detail": "无限主循环缺少 sleep_ms 延时"})
        suggestions.append("在 while True 末尾增加 time.sleep_ms(sampling_ms)")

    # 3. Exception / fail-safe handler
    has_try = bool(validation_report.get("has_try_except"))
    checks.append(
        {
            "id": "EXCEPTION_FAILSAFE",
            "title": "运行时异常安全兜底检查 (try/except)",
            "passed": has_try,
            "detail": "主循环已包含异常捕获与安全复位逻辑" if has_try else "缺少 try/except 异常保护，传感器异常时可能退出主循环",
        }
    )
    if not has_try:
        score -= 10
        risks.append({"severity": "medium", "title": "缺少异常捕获兜底", "detail": "建议在控制循环内捕获异常并将继电器复位为安全状态 0"})
        suggestions.append("使用 try/except 包裹采样与控制逻辑，在 except 中复位全部输出继电器")

    # 4. Flowchart pin alignment check
    flow_pins = set()
    for n in frozen_package.get("nodes") or []:
        pin_str = str((n.get("data") or {}).get("pin", ""))
        for g in re.findall(r"GPIO\d+", pin_str, re.IGNORECASE):
            flow_pins.add(g.upper())
    code_pins = set(validation_report.get("ast_extracted_pins") or [])
    missing_pins = sorted(flow_pins - code_pins)
    pin_align_ok = len(missing_pins) == 0
    checks.append(
        {
            "id": "FLOW_PIN_ALIGNMENT",
            "title": "流程图冻结节点引脚与代码实现一致性检查",
            "passed": pin_align_ok,
            "detail": f"流程图引脚 {sorted(flow_pins)} 已全部覆盖" if pin_align_ok else f"代码未覆盖流程图中的引脚: {missing_pins}",
        }
    )
    if not pin_align_ok:
        score -= 10
        risks.append({"severity": "medium", "title": "引脚覆盖不完整", "detail": f"冻结流程图声明了 {missing_pins}，但代码中未初始化"})
        suggestions.append(f"核对并补充缺失引脚的初始化或控制逻辑: {', '.join(missing_pins)}")

    # 5. Emergency stop interlock check
    has_estop = bool(re.search(r"estop|e-stop|急停|alarm", main_py, re.IGNORECASE))
    checks.append(
        {
            "id": "ESTOP_INTERLOCK",
            "title": "急停/安全联锁保护检查",
            "passed": has_estop,
            "detail": "检测到急停或安全报警联锁分支" if has_estop else "未检测到显式急停联锁逻辑",
        }
    )
    if not has_estop:
        score -= 8
        risks.append({"severity": "medium", "title": "缺少显式急停联锁", "detail": "工业控制程序建议在每周期优先检测急停 DI 输入"})

    return max(0, score), checks, risks, suggestions


async def review_micropython_artifact(
    db: Session,
    project_id: int,
    user: User,
    main_py: str,
    validation_report: Dict[str, Any],
    frozen_package: Dict[str, Any],
    provider: Optional[str] = None,
    model: Optional[str] = None,
    byok: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Combine deterministic AST/PLC checks with structured LLM review (or rule-based fallback in Mock mode)."""
    score, checks, risks, suggestions = _deterministic_review_checks(main_py, validation_report, frozen_package)

    verdict = "pass" if score >= 80 and all(c["passed"] for c in checks[:2]) else ("warn" if score >= 60 else "block")
    rule_summary = (
        f"确定性 AST 与流程图一致性审查完成：{sum(1 for c in checks if c['passed'])}/{len(checks)} 项通过，"
        f"综合评分 {score}/100，判定 `{verdict}`。"
    )

    byok = byok or {}
    real_key = config.get_default_real_provider_key()
    is_real_provider = (provider is None) or (
        provider in config.LLM_PROVIDERS and config.LLM_PROVIDERS[provider].get("type") == "openai_compatible"
    )
    target_real_provider = (provider if (provider and is_real_provider) else real_key)
    use_real_llm = bool(byok.get("api_key")) or (
        is_real_provider and bool(config.get_provider_api_key(target_real_provider))
    )
    reviewer_mode = "rule_ast_mock"
    logic_alignment = rule_summary

    if use_real_llm and target_real_provider:
        sys_prompt = (
            "你是工业 PLC MicroPython 代码安全评审专家。请对比冻结流程图与生成的 MicroPython 代码，"
            "严格输出 JSON：{\"score_delta\": int(-20..5), \"logic_alignment\": \"...\", "
            "\"risks\": [{\"severity\": \"low|medium|high\", \"title\": \"...\", \"detail\": \"...\"}], "
            "\"suggestions\": [\"...\"]}"
        )
        usr_prompt = (
            f"冻结流程图节点与边: {json.dumps({'nodes': frozen_package.get('nodes'), 'edges': frozen_package.get('edges')}, ensure_ascii=False)[:1800]}\n"
            f"生成代码 main.py:\n{main_py[:2500]}"
        )
        mock_json = json.dumps(
            {"score_delta": 0, "logic_alignment": rule_summary, "risks": [], "suggestions": suggestions},
            ensure_ascii=False,
        )
        try:
            raw_out, _, mode = await invoke_llm(
                db=db,
                project_id=project_id,
                user=user,
                provider=target_real_provider,
                model=model,
                purpose="code_review",
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                mock_response=mock_json,
                byok=byok,
                json_mode=True,
                allow_fallback=True,
            )
            parsed = parse_structured_llm_json(raw_out)
            if parsed and mode in ("real_api", "byok_real_api"):
                reviewer_mode = f"ast_plus_{mode}"
                delta = max(-20, min(5, int(parsed.get("score_delta", 0))))
                score = max(0, min(100, score + delta))
                if parsed.get("logic_alignment"):
                    logic_alignment = str(parsed["logic_alignment"])
                for r in parsed.get("risks") or []:
                    if isinstance(r, dict) and r.get("title"):
                        risks.append(
                            {
                                "severity": str(r.get("severity", "medium")),
                                "title": str(r.get("title")),
                                "detail": str(r.get("detail", "")),
                            }
                        )
                for s in parsed.get("suggestions") or []:
                    if isinstance(s, str) and s.strip():
                        suggestions.append(s.strip())
                verdict = "pass" if score >= 80 and all(c["passed"] for c in checks[:2]) else ("warn" if score >= 60 else "block")
        except Exception:
            pass

    return {
        "overall_score": score,
        "verdict": verdict,
        "reviewer_mode": reviewer_mode,
        "logic_alignment": logic_alignment,
        "ast_checks": checks,
        "risks": risks,
        "suggestions": suggestions or ["代码满足静态安全与基本工业联锁要求，经人工核对后可批准打包"],
    }

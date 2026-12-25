import ast
import asyncio
import json
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse
import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import config
from app.auth import resolve_and_validate_external_url
from app.exceptions import AppError, redact_sensitive
from app.models import LlmCall, User


class PinnedIPTransport(httpx.AsyncHTTPTransport):
    """Custom httpx transport that pins TCP connection to a pre-verified public IP (blocks DNS rebinding TOCTOU)."""

    def __init__(self, pinned_host: str, pinned_ip: str, pinned_port: Optional[int] = None, **kwargs):
        super().__init__(**kwargs)
        self.pinned_host = pinned_host.lower()
        self.pinned_ip = pinned_ip
        self.pinned_port = pinned_port

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if (request.url.host or "").lower() == self.pinned_host:
            connect_host = f"[{self.pinned_ip}]" if ":" in self.pinned_ip else self.pinned_ip
            host_hdr = (
                f"{self.pinned_host}:{self.pinned_port}"
                if self.pinned_port and self.pinned_port != 443
                else self.pinned_host
            )
            pinned_url = request.url.copy_with(host=connect_host)
            headers = request.headers.copy()
            headers["host"] = host_hdr
            extensions = dict(request.extensions or {})
            extensions["sni_hostname"] = self.pinned_host.encode("ascii")
            request = httpx.Request(
                method=request.method,
                url=pinned_url,
                headers=headers,
                stream=request.stream,
                extensions=extensions,
            )
        return await super().handle_async_request(request)

ALLOWED_IMPORT_MODULES: Set[str] = {
    "machine",
    "time",
    "utime",
    "json",
    "ujson",
    "math",
    "plc_sdk",
}

ALLOWED_MACHINE_ATTRS: Set[str] = {
    "Pin",
    "ADC",
    "PWM",
    "I2C",
    "SPI",
    "UART",
    "Timer",
    "RTC",
}

FORBIDDEN_CALL_NAMES: Set[str] = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "breakpoint",
    "input",
}

FORBIDDEN_ATTR_NAMES: Set[str] = {
    "mem8",
    "mem16",
    "mem32",
    "esp_partition",
    "bootloader",
    "system",
    "popen",
    "__subclasses__",
    "__globals__",
    "__builtins__",
    "__class__",
    "__bases__",
    "__mro__",
    # Frame / traceback / generator / coroutine reflection attributes
    "tb_frame",
    "tb_next",
    "gi_frame",
    "gi_code",
    "cr_frame",
    "cr_code",
    "ag_frame",
    "ag_code",
    "f_builtins",
    "f_globals",
    "f_locals",
    "f_back",
    "f_code",
    "func_globals",
    "func_code",
    "func_closure",
}

ALLOWED_READ_ONLY_MODES: Set[str] = {"r", "rt", "rb"}
PERIPH_BUS_TYPES: Set[str] = {"UART", "I2C", "SPI"}
PERIPH_SINGLE_PIN_TYPES: Set[str] = {"ADC", "PWM"}
PERIPH_PIN_KWARGS: Set[str] = {"tx", "rx", "scl", "sda", "sck", "mosi", "miso", "cts", "rts"}


def list_public_providers() -> List[Dict[str, Any]]:
    items = []
    for key, cfg in config.LLM_PROVIDERS.items():
        has_key = True if cfg["type"] == "mock" else bool(os.getenv(cfg["api_key_env"], "").strip())
        items.append(
            {
                "provider": key,
                "display_name": cfg["display_name"],
                "type": cfg["type"],
                "default_model": cfg["default_model"],
                "models": cfg["models"],
                "configured": has_key,
                "supports_byok": cfg["type"] == "openai_compatible",
                "prompt_price_per_1k": cfg["prompt_price_per_1k"],
                "completion_price_per_1k": cfg["completion_price_per_1k"],
            }
        )
    return items


def check_user_quota(db: Session, user: User) -> float:
    spent = (
        db.query(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
        .filter(LlmCall.user_id == user.id)
        .scalar()
    )
    spent = float(spent or 0.0)
    if spent >= float(user.quota_usd):
        raise AppError(
            429,
            "QUOTA_EXCEEDED",
            f"用户 {user.username} 已超出模型调用配额 (${spent:.4f} / ${user.quota_usd:.4f})",
            details={"spent_usd": round(spent, 6), "quota_usd": user.quota_usd},
        )
    return spent


def estimate_tokens(text: str) -> int:
    return max(16, len(text) // 3)


def record_llm_call(
    db: Session,
    project_id: int,
    user: User,
    provider: str,
    model: str,
    purpose: str,
    prompt_tokens: int,
    completion_tokens: int,
    status: str = "success",
    zero_cost: bool = False,
) -> LlmCall:
    cfg = config.LLM_PROVIDERS.get(provider) or list(config.LLM_PROVIDERS.values())[-1]
    cost = 0.0 if zero_cost else (prompt_tokens / 1000.0) * cfg["prompt_price_per_1k"] + (
        completion_tokens / 1000.0
    ) * cfg["completion_price_per_1k"]
    call = LlmCall(
        project_id=project_id,
        user_id=user.id,
        provider=provider,
        model=model,
        purpose=purpose,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        cost_usd=round(cost, 6),
        status=status,
    )
    db.add(call)
    db.commit()
    db.refresh(call)
    return call


async def invoke_llm(
    db: Session,
    project_id: int,
    user: User,
    provider: Optional[str],
    model: Optional[str],
    purpose: str,
    system_prompt: str,
    user_prompt: str,
    mock_response: str,
    messages: Optional[List[Dict[str, str]]] = None,
    byok: Optional[Dict[str, Any]] = None,
    json_mode: bool = False,
    allow_fallback: bool = False,
) -> Tuple[str, LlmCall, str]:
    """Invoke either real OpenAI-compatible LLM (Env or BYOK) or offline Mock simulator.

    SECURITY & INTEGRITY:
    - Never pairs user-supplied byok_base with server LLM_API_KEY.
    - Disables HTTP redirects to prevent SSRF bypasses.
    - Never silently swallows upstream errors while charging real token prices.
    - BYOK calls bypass platform user.quota_usd gate and record cost_usd = 0.0 on platform ledger.
    """
    byok = byok or {}
    byok_key = byok.get("api_key", "").strip()
    byok_base = byok.get("base_url", "").strip().rstrip("/")
    byok_model = byok.get("model", "").strip()

    if byok_base and not byok_key:
        raise AppError(
            400,
            "INVALID_BYOK_CONFIG",
            "安全拦截：禁止在未提供自定义 X-LLM-API-Key 时覆盖 X-LLM-Base-URL",
        )

    real_key = config.get_default_real_provider_key()
    mock_key = config.get_default_mock_provider_key()

    if not provider or provider not in config.LLM_PROVIDERS:
        if (byok_key or config.get_provider_api_key(real_key)) and real_key:
            provider = real_key
        else:
            provider = mock_key

    cfg = config.LLM_PROVIDERS[provider]

    # Platform quota only skipped when genuinely calling an OpenAI-compatible provider with a BYOK key
    if not (cfg["type"] == "openai_compatible" and bool(byok_key)):
        check_user_quota(db, user)
    chosen_model = byok_model or model or cfg["default_model"]

    msg_list = messages if messages is not None else [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    prompt_chars = "".join(m.get("content", "") for m in msg_list)

    if cfg["type"] == "openai_compatible":
        if byok_key:
            api_key = byok_key
            base_url = byok_base or cfg["base_url"]
        else:
            api_key = config.get_provider_api_key(provider)
            base_url = cfg["base_url"]

        if not api_key:
            if allow_fallback:
                p_tok = estimate_tokens(prompt_chars)
                c_tok = estimate_tokens(mock_response)
                call = record_llm_call(
                    db, project_id, user, provider, chosen_model, purpose, p_tok, c_tok, "fallback_mock", zero_cost=True
                )
                return mock_response, call, "fallback_mock"
            raise AppError(
                400,
                "LLM_KEY_NOT_CONFIGURED",
                "未配置真实模型 API Key，请提供 X-LLM-API-Key（BYOK）或切换至离线 Mock 模式",
            )

        payload: Dict[str, Any] = {
            "model": chosen_model,
            "messages": msg_list,
            "temperature": 0.2,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        upstream_err: Optional[str] = None
        upstream_status = 502
        client_kwargs: Dict[str, Any] = {"timeout": 45.0, "follow_redirects": False}
        if byok_base:
            pinned_ips = list(byok.get("resolved_ips") or [])
            if not pinned_ips:
                byok_base, pinned_ips = await asyncio.to_thread(resolve_and_validate_external_url, byok_base)
                base_url = byok_base
            parsed_base = urlparse(base_url)
            if parsed_base.hostname and pinned_ips:
                client_kwargs["transport"] = PinnedIPTransport(
                    pinned_host=parsed_base.hostname,
                    pinned_ip=pinned_ips[0],
                    pinned_port=parsed_base.port,
                )

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    content = data["choices"][0]["message"]["content"]
                    usage = data.get("usage") or {}
                    p_tok = int(usage.get("prompt_tokens") or estimate_tokens(prompt_chars))
                    c_tok = int(usage.get("completion_tokens") or estimate_tokens(content))
                    mode = "byok_real_api" if byok_key else "real_api"
                    call = record_llm_call(
                        db,
                        project_id,
                        user,
                        provider,
                        chosen_model,
                        purpose,
                        p_tok,
                        c_tok,
                        status="byok_success" if byok_key else "success",
                        zero_cost=bool(byok_key),
                    )
                    return content, call, mode
                upstream_err = f"上游返回 HTTP {resp.status_code}: {redact_sensitive(resp.text[:240])}"
        except httpx.TimeoutException:
            upstream_status = 504
            upstream_err = "上游模型请求超时"
        except Exception as exc:
            upstream_err = f"上游模型网络或协议异常: {redact_sensitive(str(exc))}"

        if allow_fallback:
            p_tok = estimate_tokens(prompt_chars)
            c_tok = estimate_tokens(mock_response)
            call = record_llm_call(
                db, project_id, user, provider, chosen_model, purpose, p_tok, c_tok, "fallback_mock", zero_cost=True
            )
            return mock_response, call, "fallback_mock"

        record_llm_call(db, project_id, user, provider, chosen_model, purpose, 0, 0, "upstream_error", zero_cost=True)
        raise AppError(upstream_status, "LLM_UPSTREAM_ERROR", upstream_err or "上游模型调用失败")

    p_tok = estimate_tokens(prompt_chars)
    c_tok = estimate_tokens(mock_response)
    call = record_llm_call(db, project_id, user, provider, chosen_model, purpose, p_tok, c_tok, "success")
    return mock_response, call, "mock"


def generate_micropython_template(
    frozen_package: Dict[str, Any],
    capability: Dict[str, Any],
    rag_refs: List[Dict[str, Any]],
) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    nodes = frozen_package.get("nodes") or []
    sampling_ms = 1000
    temp_low = 45.0
    temp_high = 55.0
    pins_used: Dict[str, str] = {}
    for n in nodes:
        d = n.get("data") or {}
        if d.get("sampling_ms"):
            try:
                sampling_ms = max(50, int(d["sampling_ms"]))
            except Exception:
                pass
        if d.get("threshold_low") is not None:
            try:
                temp_low = float(d["threshold_low"])
            except Exception:
                pass
        if d.get("threshold_high") is not None:
            try:
                temp_high = float(d["threshold_high"])
            except Exception:
                pass
        pin = str(d.get("pin", "")).strip()
        periph = str(d.get("peripheral", n.get("label", ""))).strip()
        if pin and "," not in pin:
            pins_used[periph or n["id"]] = pin

    adc_pin, estop_pin, heater_pin, fan_pin = 1, 4, 12, 16
    for k, p in pins_used.items():
        m = re.search(r"GPIO(\d+)", p, re.IGNORECASE)
        if not m:
            continue
        num = int(m.group(1))
        if "ADC" in k or "温度" in k or "传感器" in k:
            adc_pin = num
        elif "急停" in k or "DI" in k:
            estop_pin = num
        elif "加热" in k or "继电器" in k:
            heater_pin = num
        elif "风扇" in k or "PWM" in k:
            fan_pin = num

    board = capability.get("board", "AI-PLC-S3-V2")
    fw = capability.get("firmware_version", "v2.1.0")
    cap_ver = capability.get("capability_version", "cap-2.1.0")

    main_py = f'''"""
OpenPLC-AI-Studio Generated MicroPython User Program
Board: {board} | Firmware: {fw} | Capability: {cap_ver}
Flow ID: {frozen_package.get("flow_id")} | Version: v{frozen_package.get("flow_version")}
Snapshot Hash: {frozen_package.get("snapshot_hash", "")[:16]}
"""
import time
import json
from machine import Pin, ADC, PWM


def load_config():
    try:
        with open("config.json", "r") as f:
            return json.load(f)
    except Exception:
        return {{"sampling_ms": {sampling_ms}, "temp_low": {temp_low}, "temp_high": {temp_high}, "fan_duty": 614}}


def read_temperature_c(adc_obj):
    raw = adc_obj.read()
    return round(20.0 + (raw / 4095.0) * 60.0, 2)


def main():
    cfg = load_config()
    sampling_ms = max(50, int(cfg.get("sampling_ms", {sampling_ms})))
    temp_low = float(cfg.get("temp_low", {temp_low}))
    temp_high = float(cfg.get("temp_high", {temp_high}))
    fan_duty = int(cfg.get("fan_duty", 614))

    adc_temp = ADC(Pin({adc_pin}))
    pin_estop = Pin({estop_pin}, Pin.IN, Pin.PULL_UP)
    pin_heater = Pin({heater_pin}, Pin.OUT)
    pwm_fan = PWM(Pin({fan_pin}), freq=1000)

    pin_heater.value(0)
    pwm_fan.duty(0)
    print("[PLC] Started user control loop on {board}")

    while True:
        try:
            if pin_estop.value() == 0:
                pin_heater.value(0)
                pwm_fan.duty(0)
                print("[ALARM] E-STOP triggered on GPIO{estop_pin}! All relays OFF.")
                time.sleep_ms(sampling_ms)
                continue

            temp = read_temperature_c(adc_temp)
            if temp > 80.0:
                pin_heater.value(0)
                pwm_fan.duty(1023)
                print("[ALARM] Over-temperature:", temp, "C -> Cut heater, Fan 100%")
            elif temp < temp_low:
                pin_heater.value(1)
                pwm_fan.duty(0)
                print("[CTRL] Temp:", temp, "C -> Heater ON, Fan OFF")
            elif temp > temp_high:
                pin_heater.value(0)
                pwm_fan.duty(fan_duty)
                print("[CTRL] Temp:", temp, "C -> Heater OFF, Fan 60%")
            else:
                print("[CTRL] Temp:", temp, "C -> Hold state")
        except Exception as err:
            pin_heater.value(0)
            pwm_fan.duty(0)
            print("[ERROR] Safe fail-stop triggered:", err)
        time.sleep_ms(sampling_ms)


if __name__ == "__main__":
    main()
'''

    config_obj = {
        "board": board,
        "firmware_version": fw,
        "capability_version": cap_ver,
        "sampling_ms": sampling_ms,
        "temp_low": temp_low,
        "temp_high": temp_high,
        "over_temp_limit": 80.0,
        "fan_duty": 614,
        "rag_citations": [{"id": r["id"], "title": r["title"], "version": r["version"]} for r in rag_refs],
    }

    io_binding = {
        "board": board,
        "capability_version": cap_ver,
        "bindings": [
            {"name": "adc_temp", "pin": f"GPIO{adc_pin}", "mode": "ADC_12BIT", "group": "AI_ADC"},
            {"name": "pin_estop", "pin": f"GPIO{estop_pin}", "mode": "INPUT_PULL_UP", "group": "DI"},
            {"name": "pin_heater", "pin": f"GPIO{heater_pin}", "mode": "RELAY", "group": "DO_RELAY"},
            {"name": "pwm_fan", "pin": f"GPIO{fan_pin}", "mode": "PWM_1KHZ", "group": "PWM"},
        ],
    }
    return main_py, config_obj, io_binding


ALLOWED_PIN_CONSTS: Set[str] = {
    "IN",
    "OUT",
    "PULL_UP",
    "PULL_DOWN",
    "OPEN_DRAIN",
}


def _walk_target_names(target: ast.AST, out: List[str]):
    if isinstance(target, ast.Name):
        out.append(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _walk_target_names(elt, out)
    elif isinstance(target, ast.Starred):
        _walk_target_names(target.value, out)


def _collect_binding_counts(tree: ast.AST) -> Dict[str, int]:
    """Count every binding/re-binding/shadowing of every identifier across the entire module."""
    counts: Dict[str, int] = {}

    def bump(name: Optional[str]):
        if name:
            counts[name] = counts.get(name, 0) + 1

    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            names: List[str] = []
            for t in n.targets:
                _walk_target_names(t, names)
            for name in names:
                bump(name)
        elif isinstance(n, ast.AnnAssign):
            names = []
            _walk_target_names(n.target, names)
            for name in names:
                bump(name)
        elif isinstance(n, ast.AugAssign):
            names = []
            _walk_target_names(n.target, names)
            for name in names:
                bump(name)
        elif isinstance(n, (ast.For, ast.AsyncFor)):
            names = []
            _walk_target_names(n.target, names)
            for name in names:
                bump(name)
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for item in n.items:
                if item.optional_vars is not None:
                    names = []
                    _walk_target_names(item.optional_vars, names)
                    for name in names:
                        bump(name)
        elif isinstance(n, ast.NamedExpr):
            names = []
            _walk_target_names(n.target, names)
            for name in names:
                bump(name)
        elif isinstance(n, ast.ExceptHandler):
            if n.name:
                bump(n.name)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bump(n.name)
            for arg in list(n.args.posonlyargs) + list(n.args.args) + list(n.args.kwonlyargs):
                bump(arg.arg)
            if n.args.vararg:
                bump(n.args.vararg.arg)
            if n.args.kwarg:
                bump(n.args.kwarg.arg)
        elif isinstance(n, ast.Lambda):
            for arg in list(n.args.posonlyargs) + list(n.args.args) + list(n.args.kwonlyargs):
                bump(arg.arg)
            if n.args.vararg:
                bump(n.args.vararg.arg)
            if n.args.kwarg:
                bump(n.args.kwarg.arg)
        elif isinstance(n, ast.comprehension):
            names = []
            _walk_target_names(n.target, names)
            for name in names:
                bump(name)
        elif isinstance(n, ast.ClassDef):
            bump(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for alias in n.names:
                bump(alias.asname or alias.name.split(".")[0])
        elif isinstance(n, ast.Delete):
            names = []
            for t in n.targets:
                _walk_target_names(t, names)
            for name in names:
                bump(name)
        elif hasattr(ast, "MatchAs") and isinstance(n, ast.MatchAs):
            if n.name:
                bump(n.name)
        elif hasattr(ast, "MatchStar") and isinstance(n, ast.MatchStar):
            if n.name:
                bump(n.name)
        elif hasattr(ast, "MatchMapping") and isinstance(n, ast.MatchMapping):
            if n.rest:
                bump(n.rest)
    return counts


def _extract_readonly_module_int_constants(tree: ast.AST, binding_counts: Dict[str, int]) -> Dict[str, int]:
    """Only allow single-binding, never-reassigned, never-shadowed module-level integer constants."""
    result: Dict[str, int] = {}
    if not isinstance(tree, ast.Module):
        return result
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, int)
            and not isinstance(stmt.value.value, bool)
        ):
            name = stmt.targets[0].id
            if binding_counts.get(name, 0) == 1:
                result[name] = stmt.value.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.value is not None
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, int)
            and not isinstance(stmt.value.value, bool)
        ):
            name = stmt.target.id
            if binding_counts.get(name, 0) == 1:
                result[name] = stmt.value.value
    return result


class MicroPythonSafetyVisitor(ast.NodeVisitor):
    """Real AST security, import whitelist, anti-aliasing, and hardware Pin() whitelist validator."""

    def __init__(self, tree: ast.AST, allowed_pins: Set[str]):
        self.allowed_pins = allowed_pins
        self.errors: List[Dict[str, str]] = []
        self.warnings: List[str] = []
        binding_counts = _collect_binding_counts(tree)
        self.binding_counts = binding_counts
        self.int_constants: Dict[str, int] = _extract_readonly_module_int_constants(tree, binding_counts)
        self.ast_pins: Set[str] = set()
        self.pin_aliases: Set[str] = {"Pin"}
        self.machine_aliases: Set[str] = {"machine"}
        self.periph_aliases: Dict[str, str] = {p: p for p in (PERIPH_BUS_TYPES | PERIPH_SINGLE_PIN_TYPES)}
        self.pin_var_names: Set[str] = set()
        self.has_while_true = False
        self.has_sleep_in_loop = False
        self.has_try_except = False

        # Pre-compute AST node IDs used strictly as direct Call.func or allowed Attribute.value,
        # plus early import aliases so `pin_var_names` recognizes aliased `p = P(1)` bindings.
        self.direct_call_func_ids: Set[int] = set()
        self.attr_value_ids: Set[int] = set()
        self.pin_const_attr_val_ids: Set[int] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for alias in n.names:
                    if alias.name.split(".")[0] == "machine":
                        self.machine_aliases.add(alias.asname or "machine")
            elif isinstance(n, ast.ImportFrom):
                if (n.module or "").split(".")[0] == "machine":
                    for alias in n.names:
                        if alias.name == "Pin":
                            self.pin_aliases.add(alias.asname or "Pin")
            elif isinstance(n, ast.Call):
                self.direct_call_func_ids.add(id(n.func))
            elif isinstance(n, ast.Attribute):
                self.attr_value_ids.add(id(n.value))
                if n.attr in ALLOWED_PIN_CONSTS:
                    self.pin_const_attr_val_ids.add(id(n.value))

        # Track variables explicitly single-bound to a direct Pin(...) call (for safe `ADC(p)` / `PWM(p)`)
        for n in ast.walk(tree):
            if (
                isinstance(n, ast.Assign)
                and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and binding_counts.get(n.targets[0].id, 0) == 1
                and self._is_pin_call_node(n.value)
            ):
                self.pin_var_names.add(n.targets[0].id)
            elif (
                isinstance(n, ast.AnnAssign)
                and isinstance(n.target, ast.Name)
                and n.value is not None
                and binding_counts.get(n.target.id, 0) == 1
                and self._is_pin_call_node(n.value)
            ):
                self.pin_var_names.add(n.target.id)

    def _is_pin_call_node(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        name = self._call_name(node.func)
        leaf = name.split(".")[-1]
        return leaf in self.pin_aliases or any(name == f"{m}.Pin" for m in self.machine_aliases)

    def _check_pin_number(self, lineno: int, pin_num: Optional[int], context_label: str):
        if pin_num is None:
            self.errors.append(
                {
                    "rule": "PIN_WHITELIST",
                    "message": f"第 {lineno} 行 {context_label} 必须使用静态只读整数引脚编号，禁止变量重绑定、形参或动态引脚逃逸白名单",
                }
            )
            return
        gpio_name = f"GPIO{pin_num}"
        self.ast_pins.add(gpio_name)
        # Fail-Closed: empty allowed_pins blocks ALL Pin/peripheral pin calls!
        if gpio_name not in self.allowed_pins:
            self.errors.append(
                {
                    "rule": "PIN_WHITELIST",
                    "message": f"第 {lineno} 行 {context_label} 使用的引脚 `{gpio_name}` 不在设备能力模型白名单内 (允许: {sorted(self.allowed_pins)})",
                }
            )

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            root = alias.name.split(".")[0]
            if root not in ALLOWED_IMPORT_MODULES:
                self.errors.append(
                    {
                        "rule": "FORBIDDEN_IMPORT",
                        "message": f"第 {node.lineno} 行禁止导入模块 `{alias.name}`（仅允许: {sorted(ALLOWED_IMPORT_MODULES)}）",
                    }
                )
            elif root == "machine":
                self.machine_aliases.add(alias.asname or "machine")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        mod = (node.module or "").split(".")[0]
        if mod not in ALLOWED_IMPORT_MODULES:
            self.errors.append(
                {
                    "rule": "FORBIDDEN_IMPORT",
                    "message": f"第 {node.lineno} 行禁止从模块 `{node.module}` 导入（仅允许: {sorted(ALLOWED_IMPORT_MODULES)}）",
                }
            )
        else:
            for alias in node.names:
                if alias.name == "*":
                    self.errors.append(
                        {"rule": "FORBIDDEN_IMPORT", "message": f"第 {node.lineno} 行禁止通配符导入 `from {mod} import *`"}
                    )
                elif mod == "machine" and alias.name not in ALLOWED_MACHINE_ATTRS:
                    self.errors.append(
                        {
                            "rule": "FORBIDDEN_IMPORT",
                            "message": f"第 {node.lineno} 行禁止从 machine 导入受限接口 `{alias.name}`",
                        }
                    )
                elif mod == "machine" and alias.name == "Pin":
                    self.pin_aliases.add(alias.asname or "Pin")
                elif mod == "machine" and alias.name in (PERIPH_BUS_TYPES | PERIPH_SINGLE_PIN_TYPES):
                    self.periph_aliases[alias.asname or alias.name] = alias.name
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        # Block ALL dunder attributes (__traceback__, __dict__, __code__, __closure__, etc.) and frame/reflection attrs
        if (node.attr.startswith("__") and node.attr.endswith("__")) or node.attr in FORBIDDEN_ATTR_NAMES:
            self.errors.append(
                {"rule": "FORBIDDEN_API", "message": f"第 {node.lineno} 行禁止访问受限/反射属性 `{node.attr}`"}
            )
        # Strictly enforce ALLOWED_MACHINE_ATTRS on `machine.<attr>` access (blocks machine.reset/deepsleep/etc.)
        if isinstance(node.value, ast.Name) and node.value.id in self.machine_aliases:
            if node.attr not in ALLOWED_MACHINE_ATTRS:
                self.errors.append(
                    {
                        "rule": "FORBIDDEN_API",
                        "message": f"第 {node.lineno} 行禁止访问受限 machine 属性 `{node.attr}`（仅允许: {sorted(ALLOWED_MACHINE_ATTRS)}）",
                    }
                )
            elif node.attr == "Pin":
                if id(node) not in self.direct_call_func_ids and id(node) not in self.pin_const_attr_val_ids:
                    self.errors.append(
                        {
                            "rule": "PIN_WHITELIST",
                            "message": f"第 {node.lineno} 行禁止将 `{node.value.id}.Pin` 赋值给变量或间接引用，必须直接调用",
                        }
                    )
            elif node.attr in (PERIPH_BUS_TYPES | PERIPH_SINGLE_PIN_TYPES):
                if id(node) not in self.direct_call_func_ids:
                    self.errors.append(
                        {
                            "rule": "PIN_WHITELIST",
                            "message": f"第 {node.lineno} 行禁止将 `{node.value.id}.{node.attr}` 赋值给变量或间接引用，必须直接调用",
                        }
                    )
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name):
        # Block ANY reference (including aliasing like `e = eval`, `imp = __import__`) to forbidden names
        if node.id in FORBIDDEN_ATTR_NAMES or node.id in FORBIDDEN_CALL_NAMES:
            self.errors.append(
                {"rule": "FORBIDDEN_API", "message": f"第 {node.lineno} 行禁止引用受限标识符 `{node.id}`"}
            )
        # `open` may ONLY appear as a direct Call.func (blocks `op = open; op(...)`)
        elif node.id == "open" and id(node) not in self.direct_call_func_ids:
            self.errors.append(
                {"rule": "PATH_SAFETY", "message": f"第 {node.lineno} 行禁止将 `open` 赋值给变量或间接引用"}
            )
        # `Pin` may ONLY appear as a direct Call.func or `Pin.<CONST>` (blocks `P = Pin; P(99)`)
        elif node.id in self.pin_aliases and id(node) not in self.direct_call_func_ids and id(node) not in self.pin_const_attr_val_ids:
            self.errors.append(
                {"rule": "PIN_WHITELIST", "message": f"第 {node.lineno} 行禁止将 `{node.id}` 赋值给变量或间接引用，必须直接调用"}
            )
        # Peripheral classes (`UART`/`I2C`/`SPI`/`ADC`/`PWM`) may ONLY appear as direct Call.func
        elif node.id in self.periph_aliases and id(node) not in self.direct_call_func_ids and id(node) not in self.attr_value_ids:
            self.errors.append(
                {"rule": "PIN_WHITELIST", "message": f"第 {node.lineno} 行禁止将硬件外设类 `{node.id}` 赋值给变量或间接引用，必须直接调用"}
            )
        # `machine` module may ONLY appear as direct Attribute.value (blocks `m2 = machine; m2.reset()`)
        elif node.id in self.machine_aliases and id(node) not in self.attr_value_ids:
            self.errors.append(
                {"rule": "FORBIDDEN_API", "message": f"第 {node.lineno} 行禁止将 `{node.id}` 模块重绑定为其他变量"}
            )
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try):
        self.has_try_except = True
        self.generic_visit(node)

    def _is_constant_truthy_test(self, test: ast.AST) -> bool:
        if isinstance(test, ast.Constant):
            if test.value is True:
                return True
            if isinstance(test.value, (int, float)) and not isinstance(test.value, bool):
                return test.value != 0
            if isinstance(test.value, str):
                return len(test.value) > 0
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            if isinstance(test.operand, ast.Constant):
                return not bool(test.operand.value)
        return False

    def visit_While(self, node: ast.While):
        if self._is_constant_truthy_test(node.test):
            self.has_while_true = True
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    fn_name = self._call_name(child.func)
                    if fn_name in ("sleep", "sleep_ms", "sleep_us", "time.sleep", "time.sleep_ms", "utime.sleep_ms"):
                        self.has_sleep_in_loop = True
        self.generic_visit(node)

    def _call_name(self, func: ast.AST) -> str:
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            base = self._call_name(func.value)
            return f"{base}.{func.attr}" if base else func.attr
        return ""

    def _resolve_int(self, expr: ast.AST) -> Optional[int]:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
            return expr.value
        if isinstance(expr, ast.Name) and expr.id in self.int_constants:
            return self.int_constants[expr.id]
        return None

    def _has_unpacking(self, node: ast.Call) -> bool:
        return any(isinstance(a, ast.Starred) for a in node.args) or any(kw.arg is None for kw in node.keywords)

    def visit_Call(self, node: ast.Call):
        name = self._call_name(node.func)
        leaf = name.split(".")[-1]

        if leaf in FORBIDDEN_CALL_NAMES:
            self.errors.append(
                {"rule": "FORBIDDEN_API", "message": f"第 {node.lineno} 行禁止调用危险内置/反射函数 `{name}`"}
            )

        # Restrict file open(): ONLY explicit read-only open("config.json", "r"/"rt"/"rb") or open("config.json")
        if leaf == "open":
            if self._has_unpacking(node) or len(node.args) > 2:
                self.errors.append(
                    {
                        "rule": "PATH_SAFETY",
                        "message": f"第 {node.lineno} 行 open() 禁止使用 *args / **kwargs 或多余位置参数",
                    }
                )
            else:
                path_arg = node.args[0] if node.args else None
                mode_arg = node.args[1] if len(node.args) > 1 else None
                unknown_kw = False
                for kw in node.keywords:
                    if kw.arg == "file":
                        path_arg = kw.value
                    elif kw.arg == "mode":
                        mode_arg = kw.value
                    else:
                        unknown_kw = True
                path_val = (
                    path_arg.value
                    if isinstance(path_arg, ast.Constant) and isinstance(path_arg.value, str)
                    else None
                )
                if mode_arg is None:
                    mode_ok = True
                    mode_desc = "r(default)"
                elif isinstance(mode_arg, ast.Constant) and isinstance(mode_arg.value, str):
                    mode_ok = mode_arg.value in ALLOWED_READ_ONLY_MODES
                    mode_desc = mode_arg.value
                else:
                    mode_ok = False
                    mode_desc = "<dynamic>"

                if unknown_kw or path_val != "config.json" or not mode_ok:
                    self.errors.append(
                        {
                            "rule": "PATH_SAFETY",
                            "message": f"第 {node.lineno} 行仅允许显式常量只读访问 `config.json` (r/rt/rb)，禁止 `{path_val or '<dynamic>'}` (mode={mode_desc})",
                        }
                    )

        # Extract & verify actual Pin(...) calls against capability whitelist (Fail-Closed + no **kwargs)
        is_pin_call = leaf in self.pin_aliases or any(name == f"{m}.Pin" for m in self.machine_aliases)
        if is_pin_call:
            if self._has_unpacking(node):
                self.errors.append(
                    {
                        "rule": "PIN_WHITELIST",
                        "message": f"第 {node.lineno} 行 Pin() 禁止使用 *args / **kwargs 动态传参绕过引脚白名单",
                    }
                )
            else:
                pin_arg = node.args[0] if node.args else None
                for kw in node.keywords:
                    if kw.arg == "id":
                        pin_arg = kw.value
                if pin_arg is None:
                    self.errors.append(
                        {
                            "rule": "PIN_WHITELIST",
                            "message": f"第 {node.lineno} 行 Pin() 缺少合法静态整数引脚参数",
                        }
                    )
                else:
                    self._check_pin_number(node.lineno, self._resolve_int(pin_arg), "Pin()")

        # Peripheral constructors: UART / I2C / SPI / ADC / PWM direct pin arguments
        periph_kind = self.periph_aliases.get(leaf)
        if not periph_kind:
            for m in self.machine_aliases:
                for p in PERIPH_BUS_TYPES | PERIPH_SINGLE_PIN_TYPES:
                    if name == f"{m}.{p}":
                        periph_kind = p
                        break

        if periph_kind in PERIPH_BUS_TYPES:
            if self._has_unpacking(node):
                self.errors.append(
                    {
                        "rule": "PIN_WHITELIST",
                        "message": f"第 {node.lineno} 行 {periph_kind}() 禁止使用 *args / **kwargs 动态传参",
                    }
                )
            else:
                for kw in node.keywords:
                    if kw.arg in PERIPH_PIN_KWARGS:
                        if not self._is_pin_call_node(kw.value):
                            self._check_pin_number(
                                node.lineno,
                                self._resolve_int(kw.value),
                                f"{periph_kind}({kw.arg}=...)",
                            )
        elif periph_kind in PERIPH_SINGLE_PIN_TYPES:
            if self._has_unpacking(node):
                self.errors.append(
                    {
                        "rule": "PIN_WHITELIST",
                        "message": f"第 {node.lineno} 行 {periph_kind}() 禁止使用 *args / **kwargs 动态传参",
                    }
                )
            else:
                first_pin = node.args[0] if node.args else None
                for kw in node.keywords:
                    if kw.arg in ("pin", "id"):
                        first_pin = kw.value
                if first_pin is not None and not self._is_pin_call_node(first_pin):
                    if isinstance(first_pin, ast.Constant):
                        self._check_pin_number(node.lineno, self._resolve_int(first_pin), f"{periph_kind}()")
                    elif isinstance(first_pin, ast.Name):
                        # Only allow single-bound `p = Pin(...)` vars or read-only whitelisted int constants
                        if first_pin.id in self.pin_var_names:
                            pass
                        elif first_pin.id in self.int_constants:
                            self._check_pin_number(node.lineno, self.int_constants[first_pin.id], f"{periph_kind}()")
                        else:
                            self._check_pin_number(node.lineno, None, f"{periph_kind}()")
                    else:
                        # Reject arbitrary dynamic expressions such as ADC(1 + 98) or PWM(int("99"))
                        self._check_pin_number(node.lineno, None, f"{periph_kind}()")

        # Intercept ANY `.init(...)` call passing peripheral pin kwargs or **kwargs (blocks `u = UART(1); u.init(tx=99, rx=98)`)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "init":
            if self._has_unpacking(node):
                self.errors.append(
                    {
                        "rule": "PIN_WHITELIST",
                        "message": f"第 {node.lineno} 行 `{name}()` 禁止使用 *args / **kwargs 动态传参",
                    }
                )
            else:
                for kw in node.keywords:
                    if kw.arg in PERIPH_PIN_KWARGS:
                        if not self._is_pin_call_node(kw.value):
                            self._check_pin_number(
                                node.lineno,
                                self._resolve_int(kw.value),
                                f"{name}({kw.arg}=...)",
                            )

        self.generic_visit(node)


def validate_micropython_code(
    main_py: str,
    io_binding: Dict[str, Any],
    capability: Dict[str, Any],
) -> Dict[str, Any]:
    errors: List[Dict[str, str]] = []
    warnings: List[str] = []

    for pattern, reason in config.FORBIDDEN_CODE_PATTERNS:
        if pattern in main_py:
            errors.append({"rule": "FORBIDDEN_API", "message": f"命中禁止模式 `{pattern}`: {reason}"})

    max_bytes = int((capability.get("resource_limits") or {}).get("max_script_bytes", 65536))
    size_bytes = len(main_py.encode("utf-8"))
    if size_bytes > max_bytes:
        errors.append({"rule": "RESOURCE_LIMIT", "message": f"代码体积 {size_bytes}B 超出板卡限制 {max_bytes}B"})

    if "../" in main_py or "..\\" in main_py or "/etc/" in main_py or "/flash/boot.py" in main_py:
        errors.append({"rule": "PATH_SAFETY", "message": "检测到非法文件系统路径访问"})

    allowed_pins: Set[str] = set()
    for cg in capability.get("channel_groups") or []:
        for p in cg.get("ports") or []:
            allowed_pins.add(str(p).upper())

    tree = None
    try:
        tree = ast.parse(main_py)
    except SyntaxError as exc:
        errors.append({"rule": "SYNTAX", "message": f"Python 语法错误 (line {exc.lineno}): {exc.msg}"})

    ast_pins: Set[str] = set()
    has_while_true = False
    has_sleep_in_loop = False
    has_try_except = False

    if tree is not None:
        visitor = MicroPythonSafetyVisitor(tree, allowed_pins)
        visitor.visit(tree)
        errors.extend(visitor.errors)
        warnings.extend(visitor.warnings)
        ast_pins = visitor.ast_pins
        has_while_true = visitor.has_while_true
        has_sleep_in_loop = visitor.has_sleep_in_loop
        has_try_except = visitor.has_try_except

    binding_pins: Set[str] = set()
    for b in io_binding.get("bindings") or []:
        pin = str(b.get("pin", "")).upper()
        if pin:
            binding_pins.add(pin)
            if pin not in allowed_pins:
                errors.append(
                    {
                        "rule": "PIN_WHITELIST",
                        "message": f"io_binding 引脚 `{pin}` 不在设备能力模型白名单内 (允许: {sorted(allowed_pins)})",
                    }
                )

    return {
        "passed": len(errors) == 0,
        "size_bytes": size_bytes,
        "max_script_bytes": max_bytes,
        "checked_pins": sorted(ast_pins | binding_pins),
        "ast_extracted_pins": sorted(ast_pins),
        "has_while_true": has_while_true,
        "has_sleep_in_loop": has_sleep_in_loop,
        "has_try_except": has_try_except,
        "whitelist_apis": config.PYTHON_API_WHITELIST,
        "errors": errors,
        "warnings": warnings,
    }


def parse_structured_llm_json(raw_text: str) -> Optional[Dict[str, Any]]:
    """Extract JSON object from raw LLM response (handles markdown code fences cleanly)."""
    text = (raw_text or "").strip()
    if "```json" in text:
        text = text.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in text:
        text = text.split("```", 1)[1].split("```", 1)[0].strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None

import hashlib
import json
import re
from typing import Any, Dict, List, Tuple


def nodes_edges_to_mermaid(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> str:
    lines = ["flowchart TD"]
    for n in nodes:
        nid = str(n.get("id", "n")).replace("-", "_")
        label = str(n.get("label", nid)).replace('"', "'")
        data = n.get("data") or {}
        pin = data.get("pin")
        period = data.get("sampling_ms")
        extra = []
        if pin:
            extra.append(f"pin:{pin}")
        if period:
            extra.append(f"{period}ms")
        display = f"{label} ({', '.join(extra)})" if extra else label
        ntype = n.get("type", "default")
        if ntype == "input":
            lines.append(f'    {nid}(["{display}"])')
        elif ntype == "decision":
            lines.append(f'    {nid}{{"{display}"}}')
        elif ntype == "output":
            lines.append(f'    {nid}[["{display}"]]')
        else:
            lines.append(f'    {nid}["{display}"]')

    for e in edges:
        src = str(e.get("source", "")).replace("-", "_")
        tgt = str(e.get("target", "")).replace("-", "_")
        elabel = str(e.get("label", "") or "").replace('"', "'")
        if elabel:
            lines.append(f'    {src} -->|"{elabel}"| {tgt}')
        else:
            lines.append(f"    {src} --> {tgt}")
    return "\n".join(lines)


def _parse_pin_mapping(pin_mapping_str: str) -> Dict[str, str]:
    """Parse flexible pin mappings like 'ADC=GPIO2, HEATER_RELAY=GPIO13, ESTOP=GPIO5, FAN_PWM=GPIO17'."""
    parsed: Dict[str, str] = {}
    if not pin_mapping_str:
        return parsed
    for part in re.split(r"[,;，；\n]+", str(pin_mapping_str)):
        m = re.search(r"([A-Za-z0-9_\u4e00-\u9fff]+)\s*[:=]\s*(GPIO\d+)", part, re.IGNORECASE)
        if m:
            parsed[m.group(1).strip().upper()] = m.group(2).upper()
    return parsed


def _pick_pin(pin_map: Dict[str, str], keys: Tuple[str, ...], default: str) -> str:
    for mk, mv in pin_map.items():
        if any(k in mk for k in keys):
            return mv
    return default


def _extract_thresholds(control_target: str) -> Tuple[float, float]:
    nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*(?:°?C|度|℃)", control_target or "", re.IGNORECASE)]
    if len(nums) >= 2:
        low, high = min(nums[0], nums[1]), max(nums[0], nums[1])
        return low, high
    if len(nums) == 1:
        return nums[0], nums[0] + 10.0
    return 45.0, 55.0


def build_draft_flow_from_answers(answers: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """Dynamically construct PLC flowchart nodes & edges from questionnaire answers."""
    board = str(answers.get("board_type", "AI-PLC-S3-V2"))
    sampling_ms = max(50, int(answers.get("sampling_ms", 1000) or 1000))
    control_target = str(answers.get("control_target", "温度低于 45°C 加热，高于 55°C 关闭加热并启动散热"))
    exception_policy = str(answers.get("exception_policy", "立即切断所有继电器并上报报警日志"))
    peripherals = answers.get("peripherals") or []
    if isinstance(peripherals, str):
        peripherals = [p.strip() for p in peripherals.split(",") if p.strip()]

    pin_map = _parse_pin_mapping(str(answers.get("pin_mapping", "")))
    adc_pin = _pick_pin(pin_map, ("ADC", "TEMP", "SENSOR", "温度", "NTC"), "GPIO1")
    estop_pin = _pick_pin(pin_map, ("ESTOP", "STOP", "DI", "急停"), "GPIO4")
    heater_pin = _pick_pin(pin_map, ("HEATER", "RELAY", "DO", "加热", "继电器"), "GPIO12")
    fan_pin = _pick_pin(pin_map, ("FAN", "PWM", "风扇", "散热"), "GPIO16")
    buzzer_pin = _pick_pin(pin_map, ("BUZZER", "ALARM", "蜂鸣", "报警"), "GPIO13")

    low_th, high_th = _extract_thresholds(control_target)

    has_fan = any(("风扇" in p or "PWM" in p.upper()) for p in peripherals) or ("FAN" in " ".join(pin_map.keys()))
    has_buzzer = any(("蜂鸣" in p or "报警" in p) for p in peripherals) or ("BUZZER" in " ".join(pin_map.keys()))

    init_pins = [adc_pin, estop_pin, heater_pin]
    if has_fan:
        init_pins.append(fan_pin)
    if has_buzzer:
        init_pins.append(buzzer_pin)
    # Deduplicate preserving order
    init_pins_unique = list(dict.fromkeys(init_pins))

    nodes: List[Dict[str, Any]] = [
        {
            "id": "n_start",
            "type": "input",
            "label": "系统初始化与引脚自检",
            "position": {"x": 260, "y": 30},
            "data": {
                "board": board,
                "peripheral": "MCU_INIT",
                "pin": ",".join(init_pins_unique),
                "sampling_ms": sampling_ms,
                "exception_policy": exception_policy,
            },
        },
        {
            "id": "n_estop",
            "type": "decision",
            "label": f"急停按钮检测 ({estop_pin})",
            "position": {"x": 260, "y": 150},
            "data": {
                "board": board,
                "peripheral": "急停按钮(DI)",
                "pin": estop_pin,
                "sampling_ms": sampling_ms,
                "exception_policy": exception_policy,
            },
        },
        {
            "id": "n_sensor",
            "type": "default",
            "label": f"采集传感器通道 ({adc_pin})",
            "position": {"x": 100, "y": 280},
            "data": {
                "board": board,
                "peripheral": peripherals[0] if peripherals else "NTC温度传感器(ADC)",
                "pin": adc_pin,
                "sampling_ms": sampling_ms,
                "exception_policy": exception_policy,
            },
        },
        {
            "id": "n_alarm",
            "type": "output",
            "label": "急停保护: 切断所有继电器" + (" + 蜂鸣报警" if has_buzzer else ""),
            "position": {"x": 450, "y": 280},
            "data": {
                "board": board,
                "peripheral": "报警蜂鸣器(DO)" if has_buzzer else "安全保护输出(DO)",
                "pin": buzzer_pin if has_buzzer else heater_pin,
                "sampling_ms": sampling_ms,
                "exception_policy": exception_policy,
            },
        },
        {
            "id": "n_logic",
            "type": "decision",
            "label": f"控制判定: {low_th:g}~{high_th:g}°C",
            "position": {"x": 100, "y": 410},
            "data": {
                "board": board,
                "peripheral": "CONTROL_LOGIC",
                "pin": adc_pin,
                "sampling_ms": sampling_ms,
                "exception_policy": exception_policy,
                "control_target": control_target,
                "threshold_low": low_th,
                "threshold_high": high_th,
            },
        },
        {
            "id": "n_heat",
            "type": "output",
            "label": f"开启执行器/加热 ({heater_pin})",
            "position": {"x": 20, "y": 550},
            "data": {
                "board": board,
                "peripheral": "加热继电器(DO)",
                "pin": heater_pin,
                "sampling_ms": sampling_ms,
                "exception_policy": exception_policy,
            },
        },
        {
            "id": "n_cool",
            "type": "output",
            "label": f"关闭加热 & PWM风扇 ({fan_pin})" if has_fan else f"关闭加热输出 ({heater_pin})",
            "position": {"x": 260, "y": 550},
            "data": {
                "board": board,
                "peripheral": "散热风扇(PWM)" if has_fan else "加热继电器(DO)",
                "pin": fan_pin if has_fan else heater_pin,
                "sampling_ms": sampling_ms,
                "exception_policy": exception_policy,
            },
        },
    ]

    edges = [
        {"id": "e1", "source": "n_start", "target": "n_estop", "label": "初始化完成"},
        {"id": "e2", "source": "n_estop", "target": "n_alarm", "label": "触发急停(LOW)"},
        {"id": "e3", "source": "n_estop", "target": "n_sensor", "label": "正常(HIGH)"},
        {"id": "e4", "source": "n_sensor", "target": "n_logic", "label": "采集数值"},
        {"id": "e5", "source": "n_logic", "target": "n_heat", "label": f"值 < {low_th:g}°C"},
        {"id": "e6", "source": "n_logic", "target": "n_cool", "label": f"值 > {high_th:g}°C"},
    ]

    mermaid = nodes_edges_to_mermaid(nodes, edges)
    return nodes, edges, mermaid


def compute_snapshot_hash(frozen_payload: Dict[str, Any]) -> str:
    canonical = json.dumps(frozen_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

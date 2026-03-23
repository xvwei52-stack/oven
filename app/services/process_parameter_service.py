from __future__ import annotations

import json
from typing import Any


# 来自你给的 PLC 写入映射（用于生成 PramaterActual JSON）
PLC_WRITE_MAP: dict[str, str] = {
    "D300": "温区1SV",
    "D302": "温区2SV",
    "D304": "温区3SV",
    "D306": "温区4SV",
    "D308": "温区5SV",
    "D310": "温区6SV",
    "D312": "温区7SV",
    "D314": "温区8SV",
    "D316": "温区9SV",
    "D318": "温区10SV",
    "D320": "温区11SV",
    "D322": "温区12SV",
    "D324": "温区13SV",
    "D334": "网带速度设定值",
    "D340": "氮气设定流量",
}


def validate_parameters(parameters: dict[str, Any]) -> dict[str, float]:
    """
    参数校验：
    - 只允许出现在 PLC_WRITE_MAP 中的 Dxx 地址
    - 值会尝试转 float
    """
    if not isinstance(parameters, dict):
        raise ValueError("parameters 必须是对象（json map）")

    out: dict[str, float] = {}
    for k, v in parameters.items():
        if k not in PLC_WRITE_MAP:
            raise ValueError(f"不支持的参数地址: {k}")
        try:
            out[str(k)] = float(v)
        except Exception:
            raise ValueError(f"参数值非法: {k}={v}")
    return out


def build_pramater_actual(parameters: dict[str, float], *, require_all: bool = False) -> str:
    """
    生成 MES 需要的 PramaterActual（json 对象字符串）。
    - 默认 require_all=False：只要传了哪些 Dxx 就生成对应字段
    - require_all=True：必须传齐 PLC_WRITE_MAP 全部地址
    """
    if require_all:
        missing = [k for k in PLC_WRITE_MAP.keys() if k not in parameters]
        if missing:
            raise ValueError(f"缺少必须参数: {', '.join(missing)}")

    payload: dict[str, float] = {}
    for d_addr, name in PLC_WRITE_MAP.items():
        if d_addr in parameters:
            payload[name] = parameters[d_addr]

    # 以 ensure_ascii=False 保证中文字段原样保留
    return json.dumps(payload, ensure_ascii=False)


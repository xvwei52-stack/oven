from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from openpyxl import Workbook


@dataclass
class ProcessPoint:
    ts: datetime
    temp_1: float | None
    temp_2: float | None
    temp_3: float | None
    temp_4: float | None
    temp_5: float | None
    temp_6: float | None
    temp_7: float | None
    temp_8: float | None
    temp_9: float | None
    temp_10: float | None
    temp_11: float | None
    o2_1: float | None
    o2_2: float | None
    o2_3: float | None
    o2_4: float | None
    o2_5: float | None
    ld_1: float | None
    ld_2: float | None
    ld_3: float | None
    ld_4: float | None
    ld_5: float | None
    speed: float | None


def _device_filename_prefix(device_id: str, sn: str, process_no: str) -> str:
    return f"{device_id}{sn}{process_no}"


def _to_float(v):
    try:
        if v is None:
            return None
        return float(v)
    except Exception:
        return None


def _calc_avg(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return sum(vals) / len(vals)


def build_bg_excel(
    *,
    output_dir: Path,
    device_id: str,
    sn: str,
    process_no: str,
    seq: int,
    points: list[ProcessPoint],
    parameter_actual_json: Optional[str] = None,
) -> Path:
    """
    生成 BG（电子表格）:
    - 至少包含采集时间、温度实际值、氧实际值、露点实际值、速度实际值
    - 设定值字段如果参数 JSON 能解析，则可进一步补齐（当前先保留原始 JSON 文本）
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    prefix = _device_filename_prefix(device_id, sn, process_no)
    out_path = output_dir / f"{prefix}BG{seq:03d}.xlsx"

    wb = Workbook()
    ws_param = wb.active
    ws_param.title = "参数设置"

    ws_param["A1"] = "PramaterActual(raw)"
    ws_param["A2"] = parameter_actual_json or ""

    ws = wb.create_sheet("采集数据")
    headers = [
        "Ts",
        *[f"ActualTemp{i}" for i in range(1, 12)],
        *[f"ActualO{i}" for i in range(1, 6)],
        *[f"ActualLD{i}" for i in range(1, 6)],
        "Speed",
    ]
    ws.append(headers)

    for p in points:
        ws.append(
            [
                p.ts.strftime("%Y-%m-%d %H:%M:%S"),
                p.temp_1,
                p.temp_2,
                p.temp_3,
                p.temp_4,
                p.temp_5,
                p.temp_6,
                p.temp_7,
                p.temp_8,
                p.temp_9,
                p.temp_10,
                p.temp_11,
                p.o2_1,
                p.o2_2,
                p.o2_3,
                p.o2_4,
                p.o2_5,
                p.ld_1,
                p.ld_2,
                p.ld_3,
                p.ld_4,
                p.ld_5,
                p.speed,
            ]
        )

    wb.save(out_path.as_posix())
    return out_path


def build_qx_curves(
    *,
    output_dir: Path,
    device_id: str,
    sn: str,
    process_no: str,
    seq: int,
    points: list[ProcessPoint],
) -> Path:
    """
    生成 QX（曲线图）:
    - 左图: 温度-时间曲线（11温区求平均）
    - 右图: 氧含量-时间曲线（5氧含量求平均）
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    prefix = _device_filename_prefix(device_id, sn, process_no)
    out_path = output_dir / f"{prefix}QX{seq:03d}.png"

    ts = [p.ts for p in points]
    temp_avg = [_calc_avg([p.temp_1, p.temp_2, p.temp_3, p.temp_4, p.temp_5, p.temp_6, p.temp_7, p.temp_8, p.temp_9, p.temp_10, p.temp_11]) for p in points]
    o2_avg = [_calc_avg([p.o2_1, p.o2_2, p.o2_3, p.o2_4, p.o2_5]) for p in points]

    fig, axes = plt.subplots(1, 2, figsize=(12, 4.8))
    fig.suptitle(f"{sn} / {process_no} 曲线")

    ax1, ax2 = axes
    ax1.plot(ts, temp_avg, linewidth=1.5)
    ax1.set_title("温度-时间(平均)")
    ax1.set_xlabel("时间")
    ax1.set_ylabel("温度(℃)")

    ax2.plot(ts, o2_avg, linewidth=1.5, color="orange")
    ax2.set_title("氧含量-时间(平均)")
    ax2.set_xlabel("时间")
    ax2.set_ylabel("氧含量(PPM)")

    for ax in axes:
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M:%S"))
        fig.autofmt_xdate(rotation=30)
        ax.grid(True, linestyle="--", alpha=0.35)

    plt.tight_layout()
    fig.savefig(out_path.as_posix(), dpi=150)
    plt.close(fig)

    return out_path


def points_from_orm_rows(rows) -> list[ProcessPoint]:
    """
    从 ProcessData ORM 行组装曲线/报表点。
    """
    points: list[ProcessPoint] = []
    for r in rows:
        points.append(
            ProcessPoint(
                ts=r.ts,
                temp_1=_to_float(r.temp_1),
                temp_2=_to_float(r.temp_2),
                temp_3=_to_float(r.temp_3),
                temp_4=_to_float(r.temp_4),
                temp_5=_to_float(r.temp_5),
                temp_6=_to_float(r.temp_6),
                temp_7=_to_float(r.temp_7),
                temp_8=_to_float(r.temp_8),
                temp_9=_to_float(r.temp_9),
                temp_10=_to_float(r.temp_10),
                temp_11=_to_float(r.temp_11),
                o2_1=_to_float(r.o2_1),
                o2_2=_to_float(r.o2_2),
                o2_3=_to_float(r.o2_3),
                o2_4=_to_float(r.o2_4),
                o2_5=_to_float(r.o2_5),
                ld_1=_to_float(r.ld_1),
                ld_2=_to_float(r.ld_2),
                ld_3=_to_float(r.ld_3),
                ld_4=_to_float(r.ld_4),
                ld_5=_to_float(r.ld_5),
                speed=_to_float(r.speed),
            )
        )
    return points


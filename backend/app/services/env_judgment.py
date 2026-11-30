"""环境超限判定：环境监测与风险防控共用的温湿度边界判断与判定回执。

环境监测的「标注异常」和风险防控的「触发风险 / 综合扫描」原本各自
写了一份温湿度边界，这里收拢成唯一判定入口：

- 温度单项口径：综合扫描沿用（湿度信号不混入温度信号）；
- 温湿度联合口径：标注异常与触发风险沿用；
- 边界值 15/25°C、40%/60% 本身不判超限（严格不等式）。

每次判定都会留下「环境判定兼容回执」，记录办理过程实际采用的观测，
供两处办理过程回查；观测被仪器校正更正后，按原观测发出的复核请求
仍能给出校正结论，回写风险防控待办。
"""
from __future__ import annotations

import threading
from typing import Any

from app.store import store

# 温湿度边界（与原有两处实现一致：严格不等式，边界值不判超限）
TEMP_LOW = 15.0
TEMP_HIGH = 25.0
HUMIDITY_LOW = 40.0
HUMIDITY_HIGH = 60.0

# 回执上登记的办理过程
PROCESS_ANNOTATE = "监测标注"
PROCESS_TRIGGER = "风险触发"
PROCESS_CONFIRM = "措施核对"

# 观测更正与措施受理共用一把锁：保证「同时提交」时
# 判定采用的观测与写回的结论一致，不会穿插。
LOCK = threading.RLock()


def temp_anomaly(temp: float) -> str | None:
    """温度单项口径：综合扫描沿用，湿度信号不混入。"""
    if temp < TEMP_LOW:
        return f"温度过低({temp}°C<{TEMP_LOW}°C)"
    if temp > TEMP_HIGH:
        return f"温度过高({temp}°C>{TEMP_HIGH}°C)"
    return None


def humidity_anomaly(humidity: float) -> str | None:
    """湿度单项口径：只参与温湿度联合判定，不单独进综合扫描。"""
    if humidity < HUMIDITY_LOW:
        return f"湿度过低({humidity}%<{HUMIDITY_LOW}%)"
    if humidity > HUMIDITY_HIGH:
        return f"湿度过高({humidity}%>{HUMIDITY_HIGH}%)"
    return None


def judge(temp: float, humidity: float) -> dict[str, Any]:
    """温湿度联合判定：标注异常与触发风险沿用。"""
    anomalies = []
    temp_msg = temp_anomaly(temp)
    if temp_msg:
        anomalies.append(temp_msg)
    humidity_msg = humidity_anomaly(humidity)
    if humidity_msg:
        anomalies.append(humidity_msg)
    return {"ok": len(anomalies) == 0, "anomalies": anomalies,
            "temp": temp, "humidity": humidity}


def temp_over_limit(temp: float) -> bool:
    """温度单项是否超限（综合扫描口径）。"""
    return temp_anomaly(temp) is not None


def over_limit(temp: float, humidity: float) -> bool:
    """温湿度联合是否超限（标注/触发口径）。"""
    return temp_anomaly(temp) is not None or humidity_anomaly(humidity) is not None


# ---------------------------------------------------------------- 判定回执

_RECEIPTS: dict[str, dict[str, Any]] = {}
_ORDER: list[str] = []
_SEQ = [0]


def issue_receipt(process: str, entry_id: int) -> dict[str, Any] | None:
    """为一次实际判定开具回执，登记办理过程采用的观测与观测代次。"""
    with LOCK:
        row = store.find("environment", entry_id)
        if row is None:
            return None
        temp = float(row.get("温度", 0))
        humidity = float(row.get("湿度", 0))
        verdict = judge(temp, humidity)
        _SEQ[0] += 1
        receipt = {
            "receipt_id": f"EJ-{_SEQ[0]:04d}",
            "process": process,
            "entry_id": entry_id,
            "监测区域": row.get("监测区域"),
            "监测日期": row.get("监测日期"),
            "temp": temp,
            "humidity": humidity,
            "ok": verdict["ok"],
            "anomalies": verdict["anomalies"],
            "obs_revision": int(row.get("obs_revision", 0)),
        }
        _RECEIPTS[receipt["receipt_id"]] = receipt
        _ORDER.append(receipt["receipt_id"])
        return dict(receipt)


def get_receipt(receipt_id: str) -> dict[str, Any] | None:
    with LOCK:
        receipt = _RECEIPTS.get(receipt_id)
        return dict(receipt) if receipt else None


def query_receipts(process: str | None = None,
                   entry_id: int | None = None) -> list[dict[str, Any]]:
    """按办理过程或监测记录查回判定回执。"""
    with LOCK:
        receipts = [_RECEIPTS[rid] for rid in _ORDER]
        if process:
            receipts = [r for r in receipts if r["process"] == process]
        if entry_id is not None:
            receipts = [r for r in receipts if r["entry_id"] == entry_id]
        return [dict(r) for r in receipts]


def review_receipt(receipt_id: str) -> dict[str, Any] | None:
    """按原观测发出的复核请求：对比回执登记的原观测与当前观测，给出校正结论。"""
    with LOCK:
        receipt = _RECEIPTS.get(receipt_id)
        if receipt is None:
            return None
        row = store.find("environment", receipt["entry_id"])
        if row is None:
            return None
        current_temp = float(row.get("温度", 0))
        current_humidity = float(row.get("湿度", 0))
        verdict = judge(current_temp, current_humidity)
        current_revision = int(row.get("obs_revision", 0))
        changed = current_revision != receipt["obs_revision"]
        if changed:
            current_text = "未超限" if verdict["ok"] else "超限：" + "；".join(verdict["anomalies"])
            conclusion = (f"观测已更正（第{receipt['obs_revision']}代→第{current_revision}代）："
                          f"温度{receipt['temp']}°C→{current_temp}°C，"
                          f"湿度{receipt['humidity']}%→{current_humidity}%，"
                          f"当前判定{current_text}")
        else:
            conclusion = "观测未更正，原判定仍然有效"
        return {
            "receipt_id": receipt_id,
            "process": receipt["process"],
            "entry_id": receipt["entry_id"],
            "changed": changed,
            "receipt": dict(receipt),
            "original": {"temp": receipt["temp"], "humidity": receipt["humidity"],
                         "obs_revision": receipt["obs_revision"],
                         "ok": receipt["ok"], "anomalies": receipt["anomalies"]},
            "current": {"temp": current_temp, "humidity": current_humidity,
                        "obs_revision": current_revision,
                        "ok": verdict["ok"], "anomalies": verdict["anomalies"]},
            "conclusion": conclusion,
        }


def reset_receipts() -> None:
    """清空回执登记处（回放/测试用）。"""
    with LOCK:
        _RECEIPTS.clear()
        _ORDER.clear()
        _SEQ[0] = 0

"""超限判定重构回放脚本：边界数据、湿度单项、观测更正与措施受理冲突。

运行：cd backend && .venv/bin/python tests/replay_env_judgment.py

回放内容：
1. 边界数据：恰好 25°C / 60% 不判超限，标注提示与触发结果保持既有行为；
2. 湿度单项：湿度超限只支持温湿度触发，不混进综合扫描的温度信号；
3. 主场景：库房 25.1°C 触发风险 → 防控员签确认措施期间监测员更正为 24.9°C
   → 当轮措施受理冲突、校正结论回写待办 → 重新打开待办继续办理，
   并回查先前已确认措施提交时的依据和责任人；
4. 同时提交：更正与确认并发时结果始终一致（要么按原观测办结，要么冲突回写）。
"""
from __future__ import annotations

import copy
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import env_judgment, service_for  # noqa: E402
from app.store import store  # noqa: E402

env_svc = service_for("environment")
risk_svc = service_for("risk_control")

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(f"{name}: {detail}")


def make_env(entry_id: int, zone: str, temp: str, humidity: str, date: str = "2026-11-30") -> dict:
    return {"id": entry_id, "status": "待确认", "pending": True, "abnormal": False,
            "监测区域": zone, "温度": temp, "湿度": humidity, "光照强度": "100",
            "污染物": "PM2.5=10", "监测日期": date, "监测状态": "正常", "备注说明": ""}


def set_tables(env_rows: list[dict], risk_rows: list[dict] | None = None) -> None:
    store._tables["environment"] = env_rows
    store._tables["risk_control"] = risk_rows if risk_rows is not None else []
    store._tables["material"] = []
    store._tables["loan_manage"] = []
    env_judgment.reset_receipts()


SNAPSHOT = copy.deepcopy(store._tables)

try:
    print("== 回放一：边界数据（恰好 25°C / 60% 不判超限） ==")
    check("25.0°C/60% 联合判定不超限", env_judgment.judge(25.0, 60.0)["ok"] is True)
    check("15.0°C/40% 联合判定不超限", env_judgment.judge(15.0, 40.0)["ok"] is True)
    check("25.0°C 温度单项不超限", env_judgment.temp_over_limit(25.0) is False)
    check("25.1°C 超限提示保持原样",
          env_judgment.judge(25.1, 55.0)["anomalies"] == ["温度过高(25.1°C>25.0°C)"],
          str(env_judgment.judge(25.1, 55.0)["anomalies"]))
    check("60.1% 超限提示保持原样",
          env_judgment.judge(22.0, 60.1)["anomalies"] == ["湿度过高(60.1%>60.0%)"],
          str(env_judgment.judge(22.0, 60.1)["anomalies"]))
    check("14.9°C/39.9% 双低提示保持原样",
          env_judgment.judge(14.9, 39.9)["anomalies"]
          == ["温度过低(14.9°C<15.0°C)", "湿度过低(39.9%<40.0%)"],
          str(env_judgment.judge(14.9, 39.9)["anomalies"]))

    set_tables([make_env(1, "展厅A区", "25", "60"), make_env(2, "展厅C区", "15", "40")])
    entry, message = env_svc.run_action(1, "标注异常")
    check("边界记录标注异常被拒绝", message == "环境数据在正常范围内，不需要标注异常", message)
    triggered = risk_svc.trigger_from_environment()
    check("边界数据不触发风险", triggered == {"triggered": False, "anomaly_count": 0}, str(triggered))
    scan = risk_svc.check_cross_module_risks()
    check("边界数据综合扫描无温度信号", scan["environment_anomalies"] == 0, str(scan))
    annotate_receipts = env_judgment.query_receipts(process=env_judgment.PROCESS_ANNOTATE)
    check("本轮标注判定已留回执可查回观测",
          len(annotate_receipts) == 1 and annotate_receipts[0]["temp"] == 25.0
          and annotate_receipts[0]["humidity"] == 60.0,
          str(annotate_receipts))

    print("== 回放二：湿度单项（只进温湿度触发，不进温度信号） ==")
    set_tables([make_env(3, "库房B2", "22", "72")])
    check("湿度单项超限时联合判定超限", env_judgment.over_limit(22.0, 72.0) is True)
    check("湿度单项超限时温度单项不超限", env_judgment.temp_over_limit(22.0) is False)
    check("异常记录查询包含湿度单项记录", [r["id"] for r in env_svc.get_anomaly_records()] == [3])
    triggered = risk_svc.trigger_from_environment()
    check("湿度单项超限支持触发风险", triggered["triggered"] is True and triggered["anomaly_count"] == 1,
          str(triggered))
    scan = risk_svc.check_cross_module_risks()
    check("综合扫描仍只认温度单项口径", scan["environment_anomalies"] == 0
          and scan["total_risk_signals"] == 0, str(scan))
    risk_entry = store.find("risk_control", triggered["new_risk_id"])
    check("触发的风险记录原字段不变",
          risk_entry["防控对象"] == "库房B2" and risk_entry["风险类型"] == "环境异常"
          and risk_entry["风险等级"] == "高" and risk_entry["防控措施"] == "调整温湿度至正常范围"
          and risk_entry["检查周期"] == "每天" and risk_entry["责任人"] == "环境监测人员"
          and risk_entry["防控状态"] == "草稿" and risk_entry["status"] == "草稿"
          and risk_entry["pending"] is True and risk_entry["abnormal"] is True
          and risk_entry["备注说明"] == "由环境监测模块自动触发检测到1处异常",
          str(risk_entry))
    check("风险记录登记了依据回执", risk_entry.get("依据回执") == triggered["receipt_ids"][0])
    receipt = env_judgment.get_receipt(risk_entry["依据回执"])
    check("回执可查回触发时采用的观测",
          receipt["process"] == "风险触发" and receipt["temp"] == 22.0 and receipt["humidity"] == 72.0,
          str(receipt))

    print("== 回放三：25.1°C 观测更正与当轮措施受理冲突 ==")
    set_tables([make_env(100, "库房B1", "25.1", "55")])
    # 25.1°C 先支撑一笔风险触发，防控员登记责任人后办结
    first = risk_svc.trigger_from_environment()
    risk_a = store.find("risk_control", first["new_risk_id"])
    risk_a["责任人"] = "防控员-李工"
    entry, message = risk_svc.run_action(risk_a["id"], "确认措施")
    check("更正前确认措施正常办结", entry is not None and entry["status"] == "已落实", message)
    check("办结措施冻结提交时依据和责任人",
          entry["办结依据"]["温度"] == 25.1 and entry["办结依据"]["湿度"] == 55.0
          and entry["办结依据"]["责任人"] == "防控员-李工"
          and entry["办结依据"]["receipt_id"] == risk_a["依据回执"],
          str(entry.get("办结依据")))
    # 同一观测再支撑一笔风险触发，防控员正签确认措施
    second = risk_svc.trigger_from_environment()
    risk_b = store.find("risk_control", second["new_risk_id"])
    risk_b["责任人"] = "防控员-王工"
    # 监测员补报同一测点同一时段的仪器校正：25.1 → 24.9
    corrected, message = env_svc.correct_observation(100, temp=24.9, reason="仪器校正补报")
    check("监测端接受观测更正", corrected is not None and corrected["温度"] == "24.9", message)
    # 防控员同时提交措施：观测更正与当轮措施受理冲突
    entry, message = risk_svc.run_action(risk_b["id"], "确认措施")
    check("当轮措施受理与观测更正冲突", entry is None and "观测更正与当轮措施受理冲突" in message, message)
    check("冲突后措施仍留在待办", risk_b["status"] == "草稿" and risk_b["pending"] is True)
    written = risk_b.get("校正结论")
    check("校正结论已回写防控待办",
          written is not None and written["obs_revision"] == 1
          and "25.1°C→24.9°C" in written["结论"] and "未超限" in written["结论"],
          str(written))
    # 监测端接受按原观测发出的复核请求
    review, message = env_svc.review_receipt(risk_b["依据回执"])
    check("按原观测复核返回校正结论",
          review["changed"] is True and review["original"]["temp"] == 25.1
          and review["current"]["temp"] == 24.9 and review["current"]["ok"] is True,
          str(review))
    # 重新打开待办，从待办实际处理措施：更正后可以继续
    entry, message = risk_svc.run_action(risk_b["id"], "确认措施")
    check("更正后从待办继续办理成功", entry is not None and entry["status"] == "已落实", message)
    check("继续办理采用更正后观测",
          entry["办结依据"]["温度"] == 24.9 and entry["办结依据"]["obs_revision"] == 1
          and entry["办结依据"]["责任人"] == "防控员-王工",
          str(entry.get("办结依据")))
    confirm_receipts = env_judgment.query_receipts(process=env_judgment.PROCESS_CONFIRM)
    check("继续办理留下措施核对回执",
          len(confirm_receipts) == 1 and confirm_receipts[0]["temp"] == 24.9,
          str(confirm_receipts))
    # 资格失效前已办结的措施保有提交时的依据和责任人
    basis_a = risk_svc.verify_basis(risk_a["id"])
    check("先前已确认措施仍保有提交时依据",
          basis_a["办结依据"]["温度"] == 25.1 and basis_a["办结依据"]["责任人"] == "防控员-李工",
          str(basis_a["办结依据"]))
    check("先前已确认措施的回执仍可回查",
          basis_a["receipt"]["temp"] == 25.1 and basis_a["review"]["changed"] is True
          and basis_a["review"]["conclusion"].startswith("观测已更正"),
          str(basis_a["review"]))
    # 两处办理过程实际采用的观测都能用回执查回
    entry_receipts = env_judgment.query_receipts(entry_id=100)
    check("同一测点两处办理过程的观测均可查回",
          [r["process"] for r in entry_receipts] == ["风险触发", "风险触发", "措施核对"]
          and [r["temp"] for r in entry_receipts] == [25.1, 25.1, 24.9],
          str(entry_receipts))
    # 观测已更正回正常范围，再次触发为空
    triggered = risk_svc.trigger_from_environment()
    check("更正后观测回到正常范围不再触发", triggered == {"triggered": False, "anomaly_count": 0},
          str(triggered))

    print("== 回放四：未更正普通记录兼容既有标注提示及触发结果 ==")
    set_tables([make_env(7, "库房B1", "28", "72", "2026-09-02")])
    threshold = env_svc.check_threshold(7)
    check("普通记录标注提示保持原样",
          threshold["ok"] is False
          and threshold["anomalies"] == ["温度过高(28.0°C>25.0°C)", "湿度过高(72.0%>60.0%)"],
          str(threshold))
    entry, message = env_svc.run_action(7, "标注异常")
    check("普通记录标注异常流转不变",
          entry is not None and message == "监测记录已标注异常"
          and entry["status"] == "草稿" and entry["abnormal"] is True, message)
    triggered = risk_svc.trigger_from_environment()
    check("普通记录触发结果不变",
          triggered["triggered"] is True and triggered["anomaly_count"] == 1, str(triggered))

    print("== 回放五：更正与确认同时提交，结果始终一致 ==")
    for round_no in range(10):
        set_tables([make_env(900, "库房B1", "25.1", "55")])
        risk_id = risk_svc.trigger_from_environment()["new_risk_id"]
        barrier = threading.Barrier(3)
        outcome: dict[str, object] = {}

        def do_correct() -> None:
            barrier.wait()
            env_svc.correct_observation(900, temp=24.9, reason="仪器校正补报")

        def do_confirm() -> None:
            barrier.wait()
            outcome["confirm"] = risk_svc.run_action(risk_id, "确认措施")

        threads = [threading.Thread(target=do_correct), threading.Thread(target=do_confirm)]
        for t in threads:
            t.start()
        barrier.wait()
        for t in threads:
            t.join()
        entry, message = outcome["confirm"]
        risk_entry = store.find("risk_control", risk_id)
        if entry is not None:
            ok = (risk_entry["status"] == "已落实" and risk_entry["办结依据"]["温度"] == 25.1
                  and risk_entry["办结依据"]["obs_revision"] == 0)
            check(f"第{round_no + 1}轮：确认先于更正，按原观测办结", ok,
                  f"status={risk_entry['status']} 依据={risk_entry.get('办结依据')}")
        else:
            ok = "观测更正与当轮措施受理冲突" in message and risk_entry.get("校正结论") is not None
            check(f"第{round_no + 1}轮：更正先于确认，冲突并回写待办", ok, message)
            retry, retry_msg = risk_svc.run_action(risk_id, "确认措施")
            check(f"第{round_no + 1}轮：待办继续办理采用更正后观测",
                  retry is not None and retry["办结依据"]["温度"] == 24.9, retry_msg)
finally:
    store._tables.clear()
    store._tables.update(SNAPSHOT)
    env_judgment.reset_receipts()

print()
if FAILURES:
    print(f"回放失败 {len(FAILURES)} 项：")
    for failure in FAILURES:
        print(f"  - {failure}")
    sys.exit(1)
print("全部回放通过。")

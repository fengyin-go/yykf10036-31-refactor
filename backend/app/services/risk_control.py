"""risk_control领域服务"""
from __future__ import annotations
from typing import Any
from app.services.base import BaseModuleService
from app.services import env_judgment
from app.store import store

class RiskControlService(BaseModuleService):
    MODULE = "risk_control"
    ENTITY = "防控记录"
    OPERATION_TERM = "确认措施"
    LIST_FIELDS = ["防控对象", "风险类型", "风险等级", "防控措施", "检查周期", "责任人", "防控状态", "备注说明"]
    REQUIRED_FIELDS = ["防控对象", "风险类型", "风险等级"]
    STATUS_ORDER = ["草稿", "待确认", "已落实", "已解除"]
    ACTION_RULES = {"确认措施": "已落实", "升级防控": "草稿", "解除风险": "已解除"}
    NEGATIVE_ACTIONS = []

    LEVEL_ORDER = {"低":1,"中":2,"高":3,"紧急":4}

    def level_breakdown(self) -> dict[str,int]:
        rows = store.rows(self.MODULE)
        bd: dict[str,int] = {}
        for row in rows:
            l = row.get("风险等级","未标注"); bd[l]=bd.get(l,0)+1
        return dict(sorted(bd.items(),key=lambda kv:self.LEVEL_ORDER.get(kv[0],0),reverse=True))

    def active_risks(self) -> list[dict[str,Any]]:
        rows = store.rows(self.MODULE)
        risks = [row for row in rows if row.get("status")!="已解除"]
        return sorted(risks,key=lambda r:self.LEVEL_ORDER.get(r.get("风险等级",""),0),reverse=True)

    def trigger_from_environment(self) -> dict[str,Any]:
        env_rows = store.rows("environment")
        anomalies = []
        receipt_ids = []
        for row in env_rows:
            temp = float(row.get("温度",0)); humidity = float(row.get("湿度",0))
            if env_judgment.over_limit(temp, humidity):
                anomalies.append({"zone":row.get("监测区域"),"temp":temp,"humidity":humidity,"date":row.get("监测日期")})
                receipt = env_judgment.issue_receipt(env_judgment.PROCESS_TRIGGER, int(row.get("id",0)))
                receipt_ids.append(receipt["receipt_id"] if receipt else None)
        if anomalies:
            risk_rows = store.rows(self.MODULE)
            new_id = max((int(r.get("id",0)) for r in risk_rows),default=0)+1
            risk_entry = {"id":new_id,"防控对象":anomalies[0]["zone"],"风险类型":"环境异常","风险等级":"高",
                "防控措施":"调整温湿度至正常范围","检查周期":"每天","责任人":"环境监测人员",
                "防控状态":"草稿","备注说明":f"由环境监测模块自动触发检测到{len(anomalies)}处异常",
                "status":"草稿","pending":True,"abnormal":True,
                "依据回执":receipt_ids[0],"依据沿革":[receipt_ids[0]]}
            risk_rows.append(risk_entry)
            return {"triggered":True,"anomaly_count":len(anomalies),"new_risk_id":new_id,
                    "receipt_ids":receipt_ids}
        return {"triggered":False,"anomaly_count":0}

    def check_cross_module_risks(self) -> dict[str,Any]:
        mat_rows = store.rows("material")
        low_stock = [m for m in mat_rows if m.get("status")=="已入库" and int(m.get("现存数量",0))<5]
        loan_rows = store.rows("loan_manage")
        overdue = [l for l in loan_rows if l.get("status")=="借出中"]
        env_rows = store.rows("environment")
        env_anomalies = []
        for row in env_rows:
            temp = float(row.get("温度",0))
            if env_judgment.temp_over_limit(temp): env_anomalies.append(row); break
        return {"material_low_stock":len(low_stock),"overdue_loans":len(overdue),
                "environment_anomalies":len(env_anomalies),"total_risk_signals":len(low_stock)+len(overdue)+len(env_anomalies)}

    def verify_basis(self, entry_id:int) -> dict[str,Any] | None:
        """用环境判定兼容回执核对措施登记的依据，供回查。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return None
        receipt_id = entry.get("依据回执")
        return {"risk_id":entry_id,"status":entry.get("status"),
                "依据回执":receipt_id,
                "receipt":env_judgment.get_receipt(receipt_id) if receipt_id else None,
                "办结依据":entry.get("办结依据"),
                "校正结论":entry.get("校正结论"),
                "依据沿革":entry.get("依据沿革",[]),
                "review":env_judgment.review_receipt(receipt_id) if receipt_id else None}

    def _freeze_basis(self, entry:dict[str,Any], receipt:dict[str,Any], obs:dict[str,Any]) -> None:
        """把提交时实际采用的观测与责任人冻结到办结依据，事后更正不回写已办结措施。"""
        entry["办结依据"] = {"receipt_id":receipt["receipt_id"],
                            "监测区域":receipt.get("监测区域"),"监测日期":receipt.get("监测日期"),
                            "温度":obs["temp"],"湿度":obs["humidity"],
                            "obs_revision":obs["obs_revision"],
                            "责任人":entry.get("责任人")}

    def _reconcile_basis(self, entry:dict[str,Any]) -> str | None:
        """确认措施前用环境判定兼容回执核对措施登记依据。

        返回 None 表示核对通过（提交时依据已冻结）；返回冲突消息表示
        观测更正与当轮措施受理冲突，校正结论已回写防控待办。
        """
        receipt_id = entry.get("依据回执")
        if not receipt_id: return None
        with env_judgment.LOCK:
            review = env_judgment.review_receipt(receipt_id)
            if review is None:
                return f"依据回执 {receipt_id} 无法查回，措施登记依据核对失败"
            if not review["changed"]:
                self._freeze_basis(entry, review["receipt"], review["original"])
                return None
            current = review["current"]
            written = entry.get("校正结论")
            if written and written.get("obs_revision") == current["obs_revision"]:
                # 校正结论已回写且期间没有更新的更正：采纳更正后观测，从待办继续办理
                new_receipt = env_judgment.issue_receipt(env_judgment.PROCESS_CONFIRM, review["entry_id"])
                if new_receipt is None:
                    return "监测记录已归档，无法按更正后观测重新登记依据"
                entry["依据回执"] = new_receipt["receipt_id"]
                entry.setdefault("依据沿革", []).append(new_receipt["receipt_id"])
                self._freeze_basis(entry, new_receipt, current)
                return None
            entry["校正结论"] = {"obs_revision":current["obs_revision"],
                                "结论":review["conclusion"],"依据回执":receipt_id}
            return (f"观测更正与当轮措施受理冲突：{review['conclusion']}；"
                    f"校正结论已回写防控待办，请从待办实际处理措施")

    def run_action(self, entry_id:int, action:str) -> tuple:
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "确认措施":
            if not entry.get("防控措施") or entry.get("防控措施")=="待制定":
                return None, "防控措施尚未制定无法确认请先填写防控措施"
            conflict = self._reconcile_basis(entry)
            if conflict is not None: return None, conflict
        target = self.ACTION_RULES.get(action)
        if target is None: return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        entry["status"]=target; entry["pending"]=target!=self.STATUS_ORDER[-1]
        entry["abnormal"]=action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

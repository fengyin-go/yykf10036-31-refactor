"""environment领域服务"""
from __future__ import annotations
from typing import Any
from app.services.base import BaseModuleService
from app.services import env_judgment
from app.store import store

class EnvironmentService(BaseModuleService):
    MODULE = "environment"
    ENTITY = "监测记录"
    OPERATION_TERM = "确认记录"
    LIST_FIELDS = ["监测区域", "温度", "湿度", "光照强度", "污染物", "监测日期", "监测状态", "备注说明"]
    REQUIRED_FIELDS = ["监测区域", "温度", "湿度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已忽略"]
    ACTION_RULES = {"确认记录": "已确认", "标注异常": "草稿", "忽略波动": "已忽略"}
    NEGATIVE_ACTIONS = ["忽略波动"]

    # 超限边界统一由 env_judgment 持有，这里保留别名兼容既有引用
    TEMP_LOW = env_judgment.TEMP_LOW; TEMP_HIGH = env_judgment.TEMP_HIGH
    HUMIDITY_LOW = env_judgment.HUMIDITY_LOW; HUMIDITY_HIGH = env_judgment.HUMIDITY_HIGH

    def check_threshold(self, entry_id:int) -> dict[str,Any]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return {"ok":False,"message":"记录不存在"}
        temp = float(entry.get("温度",0)); humidity = float(entry.get("湿度",0))
        result = env_judgment.judge(temp, humidity)
        receipt = env_judgment.issue_receipt(env_judgment.PROCESS_ANNOTATE, entry_id)
        result["receipt_id"] = receipt["receipt_id"] if receipt else None
        return result

    def get_anomaly_records(self) -> list[dict[str,Any]]:
        rows = store.rows(self.MODULE)
        anomalies = []
        for row in rows:
            temp = float(row.get("温度",0)); humidity = float(row.get("湿度",0))
            if env_judgment.over_limit(temp, humidity):
                anomalies.append(row)
        return anomalies

    def zone_summary(self) -> dict[str,Any]:
        rows = store.rows(self.MODULE)
        zones: dict[str,list[dict[str,Any]]] = {}
        for row in rows:
            z = row.get("监测区域","未命名"); zones.setdefault(z,[]).append(row)
        result = {}
        for zone, records in zones.items():
            latest = records[-1] if records else {}
            result[zone] = {"temp":latest.get("温度"),"humidity":latest.get("湿度"),"records":len(records)}
        return result

    def correct_observation(self, entry_id:int, *, temp:float|None=None,
                            humidity:float|None=None, reason:str="") -> tuple:
        """仪器校正：监测员补报同一测点同一时段的观测更正。

        更正会推进观测代次，已开出的判定回执仍登记原观测，
        风险防控侧按原回执复核时能得到本次校正结论。
        """
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if temp is None and humidity is None: return None, "仪器校正需至少提供温度或湿度"
        with env_judgment.LOCK:
            revision = int(entry.get("obs_revision",0)) + 1
            record = {"代次":revision, "原温度":entry.get("温度"), "原湿度":entry.get("湿度"), "说明":reason}
            if temp is not None: entry["温度"] = str(temp)
            if humidity is not None: entry["湿度"] = str(humidity)
            record["新温度"] = entry["温度"]; record["新湿度"] = entry["湿度"]
            entry["obs_revision"] = revision
            entry.setdefault("校正记录", []).append(record)
        return entry, f"{self.ENTITY} {entry_id} 观测已更正（第{revision}代仪器校正）"

    def review_receipt(self, receipt_id:str) -> tuple:
        """监测端接受按原观测发出的复核请求，返回校正结论。"""
        review = env_judgment.review_receipt(receipt_id)
        if review is None: return None, f"环境判定兼容回执 {receipt_id} 不存在或监测记录已归档"
        return review, "复核完成"

    def run_action(self, entry_id:int, action:str) -> tuple:
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "标注异常":
            threshold = self.check_threshold(entry_id)
            if threshold["ok"]: return entry, "环境数据在正常范围内，不需要标注异常"
            entry["abnormal"] = True
        target = self.ACTION_RULES.get(action)
        if target is None: return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        entry["status"] = target; entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS or entry.get("abnormal",False)
        return entry, f"{self.ENTITY}已{action}"

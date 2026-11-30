"""跨模块协作路由：提供跨业务模块的数据流查询与触发API。"""
from __future__ import annotations
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import SERVICES, service_for
from app.services import env_judgment

router = APIRouter(prefix="/api/cross", tags=["跨模块协作"])


@router.get("/summary")
def cross_module_summary() -> dict[str, Any]:
    """获取所有模块的跨模块联动状态摘要。"""
    modules = []
    for key, svc in SERVICES.items():
        snapshot = svc.domain_snapshot()
        modules.append({"module": key, "entity": snapshot["entity"], "count": snapshot["count"],
                        "by_status": snapshot["by_status"], "abnormal": snapshot["abnormal"]})
    # disease → plan 关联
    eval_svc = service_for("condition_eval")
    plan_svc = service_for("restoration_plan")
    rt_svc = service_for("risk_control")
    mat_svc = service_for("material")

    confirmed_evals = eval_svc.get_confirmed_evals() if eval_svc and hasattr(eval_svc,'get_confirmed_evals') else []
    approved_plans = plan_svc.get_approved_plans() if plan_svc and hasattr(plan_svc,'get_approved_plans') else []
    low_stock = mat_svc.check_low_stock() if mat_svc and hasattr(mat_svc,'check_low_stock') else []
    active_risks = rt_svc.active_risks() if rt_svc and hasattr(rt_svc,'active_risks') else []

    return {"modules": modules,
            "cross_links": [{"from": "condition_eval", "to": "restoration_plan", "count": len(confirmed_evals),
                            "desc": "已确认评估可供生成方案"},
                           {"from": "restoration_plan", "to": "treatment", "count": len(approved_plans),
                            "desc": "已批准方案待修复实施"},
                           {"from": "restoration_plan", "to": "material", "count": len(approved_plans),
                            "desc": "已批准方案需材料领用"},
                           {"from": "environment", "to": "risk_control", "count": len(active_risks),
                            "desc": "环境监测异常触发风险"}],
            "alerts": [{"type": "low_stock", "count": len(low_stock),
                        "message": f"{len(low_stock)}种材料储量不足" if low_stock else "材料储量正常"},
                       {"type": "active_risks", "count": len(active_risks),
                        "message": f"{len(active_risks)}项活跃风险待处理" if active_risks else "无活跃风险"}]}


@router.get("/eval-to-plan/{relic_name}")
def eval_to_plan(relic_name: str) -> dict[str, Any]:
    """病害评估→修复方案数据流：查询特定文物的评估与方案关联。"""
    eval_svc = service_for("condition_eval")
    plan_svc = service_for("restoration_plan")
    if not eval_svc or not plan_svc:
        raise HTTPException(404, "必需模块不存在")
    evals = eval_svc.get_evals_by_relic(relic_name) if hasattr(eval_svc,'get_evals_by_relic') else []
    plans = plan_svc.get_plans_by_relic(relic_name) if hasattr(plan_svc,'get_plans_by_relic') else []
    return {"relic": relic_name, "evals": evals, "plans": plans,
            "has_confirmed_eval": any(e.get("status")=="已确认" for e in evals),
            "has_approved_plan": any(p.get("status")=="已批准" for p in plans)}


@router.get("/plan-to-material/{relic_name}")
def plan_to_material(relic_name: str) -> dict[str, Any]:
    """修复方案→材料领用数据流：查询方案和关联材料。"""
    plan_svc = service_for("restoration_plan")
    if not plan_svc or not hasattr(plan_svc, 'suggest_material_requisition'):
        raise HTTPException(404, "必需模块不存在或方法未实现")
    result = plan_svc.suggest_material_requisition(relic_name)
    return result


@router.get("/treatment-validation/{entry_id}")
def treatment_validation(entry_id: int) -> dict[str, Any]:
    """修复实施→材料消耗校验：验收前检查材料储量。"""
    svc = service_for("treatment")
    if not svc or not hasattr(svc, 'validate_materials_available'):
        raise HTTPException(404, "治疗服务不存在或方法未实现")
    result = svc.validate_materials_available(entry_id)
    return result


@router.get("/env-to-risk")
def env_to_risk() -> dict[str, Any]:
    """环境监测→风险防控：环境异常自动触发风险风险记录。"""
    rt_svc = service_for("risk_control")
    if not rt_svc or not hasattr(rt_svc, 'trigger_from_environment'):
        raise HTTPException(404, "必需模块不存在或方法未实现")
    result = rt_svc.trigger_from_environment()
    return result


@router.get("/cross-risks")
def cross_risks() -> dict[str, Any]:
    """多模块风险综合扫描。"""
    rt_svc = service_for("risk_control")
    if not rt_svc or not hasattr(rt_svc, 'check_cross_module_risks'):
        raise HTTPException(404, "风险模块不存在或方法未实现")
    result = rt_svc.check_cross_module_risks()
    return result


class ReviewPayload(BaseModel):
    receipt_id: str


class CorrectionPayload(BaseModel):
    entry_id: int
    temp: float | None = None
    humidity: float | None = None
    reason: str = ""


@router.get("/env-judgment/receipts")
def env_judgment_receipts(process: str | None = None,
                          entry_id: int | None = None) -> dict[str, Any]:
    """环境判定兼容回执：查回监测标注与风险触发两处办理过程实际采用的观测。"""
    return {"receipts": env_judgment.query_receipts(process=process, entry_id=entry_id)}


@router.get("/env-judgment/receipts/{receipt_id}")
def env_judgment_receipt(receipt_id: str) -> dict[str, Any]:
    """按回执号查回单条环境判定兼容回执。"""
    receipt = env_judgment.get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(404, f"环境判定兼容回执 {receipt_id} 不存在")
    return receipt


@router.post("/env-judgment/review")
def env_judgment_review(payload: ReviewPayload) -> dict[str, Any]:
    """观测复核：监测端接受按原观测发出的复核请求，返回校正结论。"""
    svc = service_for("environment")
    if not svc or not hasattr(svc, 'review_receipt'):
        raise HTTPException(404, "环境模块不存在或方法未实现")
    review, message = svc.review_receipt(payload.receipt_id)
    if review is None:
        raise HTTPException(404, message)
    return review


@router.post("/env-judgment/corrections")
def env_judgment_correction(payload: CorrectionPayload) -> dict[str, Any]:
    """仪器校正：监测员补报同一测点同一时段的观测更正。"""
    svc = service_for("environment")
    if not svc or not hasattr(svc, 'correct_observation'):
        raise HTTPException(404, "环境模块不存在或方法未实现")
    entry, message = svc.correct_observation(
        payload.entry_id, temp=payload.temp, humidity=payload.humidity, reason=payload.reason)
    if entry is None:
        raise HTTPException(404, message)
    return {"ok": True, "message": message, "entry": entry}


@router.get("/env-judgment/risk-basis/{risk_id}")
def env_judgment_risk_basis(risk_id: int) -> dict[str, Any]:
    """风险防控用环境判定兼容回执核对措施登记的依据。"""
    rt_svc = service_for("risk_control")
    if not rt_svc or not hasattr(rt_svc, 'verify_basis'):
        raise HTTPException(404, "风险模块不存在或方法未实现")
    basis = rt_svc.verify_basis(risk_id)
    if basis is None:
        raise HTTPException(404, f"防控记录 {risk_id} 不存在或已归档")
    return basis


@router.get("/exhibition-transport/{exhibit_id}")
def exhibition_transport(exhibit_id: int) -> dict[str, Any]:
    """展出管理→运输记录校验。"""
    svc = service_for("exhibition")
    if not svc or not hasattr(svc, 'check_transport_ready'):
        raise HTTPException(404, "必需模块不存在或方法未实现")
    result = svc.check_transport_ready(exhibit_id)
    return result


@router.get("/loan-insurance/{relic_name}")
def loan_insurance(relic_name: str) -> dict[str, Any]:
    """借展管理→保险状态校验。"""
    svc = service_for("loan_manage")
    if not svc or not hasattr(svc, 'check_insurance_active'):
        raise HTTPException(404, "必需模块不存在或方法未实现")
    result = {"relic": relic_name, "insurance_active": svc.check_insurance_active(relic_name)}
    return result


@router.get("/expert-plan-revision/{relic_name}")
def expert_plan_revision(relic_name: str) -> dict[str, Any]:
    """专家会审→修复方案修改建议。"""
    svc = service_for("expert_review")
    if not svc or not hasattr(svc, 'suggest_plan_revision'):
        raise HTTPException(404, "必需模块不存在或方法未实现")
    result = svc.suggest_plan_revision(relic_name)
    return result
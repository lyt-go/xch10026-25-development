"""补采闭环专用接口：

  GET  /api/workflow/east-line                    东线 Z8/Z9 场景全量看板
  GET  /api/workflow/profile/{profile_id}         单个剖面的补采/采用工作流
  POST /api/profile_section/{id}/submit            剖面提交（消费核定层段/返回缺项回执）
  POST /api/profile_section/{id}/supplement-apply 层段补采申请（幂等复用施工单）
  GET  /api/stratum_layer/{id}/supplement         地层详情上的原补查单
  POST /api/stratum_layer/{id}/independent-review 补报层段独立复核
  GET  /api/supplement_order/{id}/materials        原单已收/未收样品清单
  POST /api/supplement_order/{id}/return-materials 现场材料交回登记
  POST /api/supplement_order/{id}/receive-check   接件人核对材料
  POST /api/supplement_order/{id}/inspect-samples 审核员登记待验/已验
  POST /api/supplement_order/{id}/pickup         现场领单
  POST /api/supplement_order/{id}/rereport        撤回层段补报
  GET  /api/notifications                         通知/审计事件（台账审核页通道已断开）
  GET  /api/notifications/channels                通知通道连接状态
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.profile_section import ProfileSectionService
from app.services.stratum_layer import StratumLayerService
from app.services.supplement import (
    SupplementOrderService,
    WorkflowError,
    notification_overview,
)

router = APIRouter(prefix="/api", tags=["层段补采闭环"])

profile_service = ProfileSectionService()
stratum_service = StratumLayerService()
order_service = SupplementOrderService()


# ---- 请求体（全部宽松接收，业务校验在服务层） ----

class SampleIn(BaseModel):
    sample_no: str | None = None
    top: float | None = None
    bottom: float | None = None
    interval: str | None = None
    sample_type: str | None = None
    qty: int | float | None = 1
    req_id: str | None = None
    remark: str | None = None


class ReturnMaterialsIn(BaseModel):
    field_leader: str | None = None
    returned_at: str | None = None
    operator: str | None = None
    remark: str | None = None
    samples: list[dict[str, Any]] = Field(default_factory=list)
    sample_details: list[dict[str, Any]] = Field(default_factory=list)


class ReceiveCheckIn(BaseModel):
    receiver: str | None = None
    return_id: int | None = None
    conclusion: str | None = None
    checks: list[dict[str, Any]] = Field(default_factory=list)


class InspectSamplesIn(BaseModel):
    reviewer: str | None = None
    inspections: list[dict[str, Any]] = Field(default_factory=list)


class SubmitProfileIn(BaseModel):
    mode: str | None = None
    adoptions: list[dict[str, Any]] = Field(default_factory=list)
    scope_boreholes: list[str] | None = None
    operator: str | None = None
    remark: str | None = None


class ApplySupplementIn(BaseModel):
    borehole: str
    top: float | None = None
    bottom: float | None = None
    interval: str | None = None
    applicant: str | None = None
    samples: list[dict[str, Any]] = Field(default_factory=list)
    remark: str | None = None


class PickupIn(BaseModel):
    actor: str | None = None
    team: str | None = None


class RereportIn(BaseModel):
    reporter: str | None = None
    code: str | None = None
    岩土名称: str | None = None


class IndependentReviewIn(BaseModel):
    reviewer: str | None = None
    conclusion: str | None = None


def _workflow_error(exc: WorkflowError) -> dict[str, Any]:
    # 与通用动作接口一致：业务拦截返回 200 + ok=False，便于前端直接展示原因。
    return {"ok": False, "message": str(exc)}


# ---- 看板与查询 ----

@router.get("/workflow/east-line")
def east_line_workflow() -> dict[str, Any]:
    return profile_service.get_east_line_bundle()


@router.get("/workflow/profile/{profile_id}")
def profile_workflow(profile_id: int) -> dict[str, Any]:
    bundle = profile_service.get_workflow(profile_id)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"剖面 {profile_id} 不存在")
    return bundle


@router.get("/stratum_layer/{stratum_id}/supplement")
def stratum_supplement(stratum_id: int) -> dict[str, Any]:
    try:
        return stratum_service.supplement_bundle(stratum_id)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/supplement_order/{order_id}/materials")
def order_materials(order_id: int) -> dict[str, Any]:
    try:
        return order_service.materials(order_id)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/notifications")
def notifications(channel: str | None = None) -> dict[str, Any]:
    return notification_overview(channel)


@router.get("/notifications/channels")
def notification_channels() -> dict[str, Any]:
    return notification_overview()


# ---- 剖面提交与补采申请 ----

@router.post("/profile_section/{profile_id}/submit")
def submit_profile(profile_id: int, payload: SubmitProfileIn) -> dict[str, Any]:
    context = payload.model_dump(exclude_none=True)
    result = profile_service.submit_workflow(profile_id, context)
    return result


@router.post("/profile_section/{profile_id}/supplement-apply")
def apply_supplement(profile_id: int, payload: ApplySupplementIn) -> dict[str, Any]:
    try:
        return profile_service.apply_supplement(profile_id, payload.model_dump())
    except WorkflowError as exc:
        return _workflow_error(exc)


# ---- 施工单材料闭环 ----

@router.post("/supplement_order/{order_id}/return-materials")
def return_materials(order_id: int, payload: ReturnMaterialsIn) -> dict[str, Any]:
    body = payload.model_dump(exclude_none=True)
    if not body.get("samples") and payload.sample_details:
        body["samples"] = payload.sample_details
    try:
        return order_service.api_return_materials(order_id, body)
    except WorkflowError as exc:
        return _workflow_error(exc)


@router.post("/supplement_order/{order_id}/receive-check")
def receive_check(order_id: int, payload: ReceiveCheckIn) -> dict[str, Any]:
    try:
        return order_service.api_receive_check(order_id, payload.model_dump(exclude_none=True))
    except WorkflowError as exc:
        return _workflow_error(exc)


@router.post("/supplement_order/{order_id}/inspect-samples")
def inspect_samples(order_id: int, payload: InspectSamplesIn) -> dict[str, Any]:
    try:
        return order_service.api_inspect_samples(order_id, payload.model_dump(exclude_none=True))
    except WorkflowError as exc:
        return _workflow_error(exc)


@router.post("/supplement_order/{order_id}/pickup")
def pickup_order(order_id: int, payload: PickupIn) -> dict[str, Any]:
    try:
        return order_service.api_pickup(order_id, payload.model_dump(exclude_none=True))
    except WorkflowError as exc:
        return _workflow_error(exc)


@router.post("/supplement_order/{order_id}/rereport")
def rereport(order_id: int, payload: RereportIn) -> dict[str, Any]:
    try:
        return order_service.api_rereport(order_id, payload.model_dump(exclude_none=True))
    except WorkflowError as exc:
        return _workflow_error(exc)


@router.post("/stratum_layer/{stratum_id}/independent-review")
def independent_review(stratum_id: int, payload: IndependentReviewIn) -> dict[str, Any]:
    try:
        row = stratum_service.independent_review(stratum_id, payload.model_dump(exclude_none=True))
        return {"ok": True,
                "message": f"层段 {row.get('层序编号')} 已通过独立复核",
                "stratum": row}
    except WorkflowError as exc:
        return _workflow_error(exc)

"""课材付款回执与领料接口：挂在传承经费/培训课程下的专用入口。

通用资源路由按模块 key 分派，本路由提供导入、回执查询、重认/退款和领料动作。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.services import course_payment

router = APIRouter(prefix="/api", tags=["课材付款回执"])


# ==================== 传承经费：报账文件导入 ====================

@router.post("/funding/payment-imports")
def import_payment_file(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """上传课程报账文件：逐行把经手人与实付金额记入实付回执。

    支持 `content`（CSV 文本或 JSON 字符串）或 `rows`（已解析的行数组）。
    同一凭证号只入账一次；单行失败不抹掉其他已入账结果。
    """
    try:
        ok, message, data = course_payment.import_payments(payload)
    except course_payment.RowError as exc:
        return {"ok": False, "message": str(exc), "entry": None}
    return {"ok": ok, "message": message, "entry": data}


@router.get("/funding/payment-imports")
def list_payment_imports() -> dict[str, Any]:
    batches = course_payment.list_batches()
    return {"items": batches, "total": len(batches)}


@router.get("/funding/payment-imports/{batch_id}")
def get_payment_import(batch_id: int) -> dict[str, Any]:
    batch = course_payment.get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail=f"导入批次 {batch_id} 不存在")
    return batch


# ==================== 传承经费：实付回执 ====================

@router.get("/funding/payment-receipts")
def list_payment_receipts(
    status: str | None = Query(default=None),
    course_id: str | None = Query(default=None),
    funding_id: str | None = Query(default=None),
) -> dict[str, Any]:
    filters = {
        key: value
        for key, value in {"status": status, "course_id": course_id,
                           "funding_id": funding_id}.items()
        if value
    }
    receipts = course_payment.list_receipts(filters)
    return {"items": receipts, "total": len(receipts)}


@router.get("/funding/payment-receipts/{receipt_id}")
def get_payment_receipt(receipt_id: int) -> dict[str, Any]:
    receipt = course_payment.get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"实付回执 {receipt_id} 不存在")
    return receipt


@router.get("/funding/payment-receipts/{receipt_id}/trace")
def trace_payment_receipt(receipt_id: int) -> dict[str, Any]:
    trace = course_payment.trace_receipt(receipt_id)
    if trace is None:
        raise HTTPException(status_code=404, detail=f"实付回执 {receipt_id} 不存在")
    return trace


@router.post("/funding/payment-receipts/{receipt_id}/actions")
def run_receipt_action(
    receipt_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    action = str(payload.get("action") or "").strip()
    handler = str(payload.get("handler") or payload.get("经手人") or "")
    authority = str(payload.get("authority") or payload.get("授权依据") or "")
    if action == "重认款项":
        requisition_id = payload.get("requisition_id") or payload.get("请领单ID")
        if requisition_id is None:
            return {"ok": False, "message": "重认款项需选择课材请领单", "entry": None}
        try:
            requisition_id = int(requisition_id)
        except (TypeError, ValueError):
            return {"ok": False, "message": "请领单ID 不是有效编号", "entry": None}
        ok, message, entry = course_payment.reassign_receipt(
            receipt_id, requisition_id, handler, authority)
    elif action == "原路退款":
        ok, message, entry = course_payment.refund_receipt(
            receipt_id, handler, authority,
            str(payload.get("method") or payload.get("退款方式") or "原路退回"))
    elif action == "确认领料":
        ok, message, entry = course_payment.confirm_pickup(
            receipt_id, payload.get("course_id"), handler)
    elif action == "确认配送":
        ok, message, entry = course_payment.confirm_delivery(
            receipt_id, payload.get("course_id"), handler)
    else:
        return {
            "ok": False,
            "message": "可执行动作：重认款项、原路退款、确认领料、确认配送",
            "entry": None,
        }
    return {"ok": ok, "message": message, "entry": entry,
            "receipt": course_payment.get_receipt(receipt_id)}


# ==================== 培训课程：待办与领料 ====================

@router.get("/training/{course_id}/payment-todo")
def training_payment_todo(course_id: int) -> dict[str, Any]:
    if _course(course_id) is None:
        raise HTTPException(status_code=404, detail=f"课程 {course_id} 不存在")
    return course_payment.material_todo(course_id)


@router.get("/training/{course_id}/payment-receipts")
def training_payment_receipts(course_id: int) -> dict[str, Any]:
    if _course(course_id) is None:
        raise HTTPException(status_code=404, detail=f"课程 {course_id} 不存在")
    receipts = course_payment.list_course_receipts(course_id)
    return {"items": receipts, "total": len(receipts)}


@router.get("/training/material-requisitions")
def list_material_requisitions(
    course_id: int | None = Query(default=None),
) -> dict[str, Any]:
    rows = course_payment.list_requisitions(course_id)
    return {"items": rows, "total": len(rows)}


@router.post("/training/material-requisitions")
def create_material_requisition(
    payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    values = payload.get("values", payload)
    entry, message = course_payment.create_requisition(values)
    return {"ok": entry is not None, "message": message, "entry": entry}


@router.post("/training/material-requisitions/{requisition_id}/actions")
def run_requisition_action(
    requisition_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    action = str(payload.get("action") or "").strip()
    handler = str(payload.get("handler") or payload.get("经手人") or "")
    if action == "确认领料":
        ok, message, entry = course_payment.pickup_requisition(requisition_id, handler)
    elif action in ("确认配送", "配送确认"):
        # 请领单级配送确认落到其已认款回执上，保证同班只配送一趟。
        requisition = next(
            (item for item in course_payment.list_requisitions()
             if int(item.get("id", 0)) == requisition_id), None)
        if requisition is None:
            return {"ok": False, "message": f"课材请领单 {requisition_id} 不存在",
                    "entry": None}
        receipt = next(
            (item for item in course_payment.list_receipts()
             if item.get("请领单ID") == requisition_id), None)
        if receipt is None:
            return {"ok": False, "message": "该请领单尚无支款凭据，不能确认配送",
                    "entry": None}
        ok, message, entry = course_payment.confirm_delivery(
            int(receipt["id"]), None, handler)
    else:
        return {"ok": False,
                "message": "可执行动作：确认领料、确认配送", "entry": None}
    return {"ok": ok, "message": message, "entry": entry}


# ==================== 课程端付款动作（便捷入口） ====================

@router.post("/training/{course_id}/payment-actions")
def training_payment_action(
    course_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    if _course(course_id) is None:
        raise HTTPException(status_code=404, detail=f"课程 {course_id} 不存在")
    action = str(payload.get("action") or "").strip()
    handler = str(payload.get("handler") or payload.get("经手人") or "")
    receipt_id = payload.get("receipt_id")
    if receipt_id is None and action in ("确认领料", "确认配送"):
        # 课程待办里第一笔可直接领料的回执。
        todo = course_payment.material_todo(course_id)
        if todo["待办"]:
            receipt_id = todo["待办"][0]["id"]
    if action == "确认领料":
        if receipt_id is None:
            return {"ok": False, "message": "本课程暂无可领料的已入账回执",
                    "entry": None}
        ok, message, entry = course_payment.confirm_pickup(
            int(receipt_id), course_id, handler)
    elif action == "确认配送":
        if receipt_id is None:
            return {"ok": False, "message": "本课程暂无可确认配送的回执",
                    "entry": None}
        ok, message, entry = course_payment.confirm_delivery(
            int(receipt_id), course_id, handler)
    elif action == "确认请领单领料":
        requisition_id = payload.get("requisition_id")
        if requisition_id is None:
            return {"ok": False, "message": "需指定课材请领单", "entry": None}
        ok, message, entry = course_payment.pickup_requisition(
            int(requisition_id), handler)
    else:
        return {"ok": False,
                "message": "可执行动作：确认领料、确认配送、确认请领单领料",
                "entry": None}
    return {"ok": ok, "message": message, "entry": entry}


def _course(course_id: int):
    from app.services import service_for
    service = service_for("training")
    return service.get_entry(course_id) if service else None

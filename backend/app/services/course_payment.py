"""课材付款回执服务：导入报账文件、去重入账、人工处理与领料流转。

设计要点（对应业务约束）：

* 付款文件逐行入账，同一凭证号只记一次实付金额，重复上传只跳过不重复记账。
* 单行失败不影响同日其他行；已入账的回执行保留实付时间与本次文件，报错不抹除。
* 归属申请已撤回/未生效的入账进入「待财务人工处理」，不进入可用核销。
* 财务可把待处理款项重认到真实课材请领单（原申请永久失去可用核销资格），
  或按银行程序原路退回。
* 培训课程只能对已入账且金额满足定额的实付回执确认领料，配送一次只确认一次。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime
from typing import Any

from app.store import (
    IMPORT_MODULE,
    LEDGER_MODULE,
    REQUISITION_MODULE,
    store,
)

LEDGER = LEDGER_MODULE
BATCHES = IMPORT_MODULE
REQS = REQUISITION_MODULE

RECEIPT_POSTED = "已入账"
RECEIPT_MANUAL = "待财务人工处理"
RECEIPT_PICKED = "已领料"
RECEIPT_REFUNDED = "已退款"

REQ_PENDING = "待付款"
REQ_RECOGNIZED = "已认款"
REQ_PICKED = "已领料"
REQ_REFUNDED = "已退款"
REQ_WITHDRAWN = "已撤回"

_ALIASES = {
    "voucher": ("凭证号", "回单号", "银行凭证号", "voucher_no", "voucher"),
    "funding_no": ("申请编号", "经费编号", "拨款编号", "funding_no", "funding"),
    "handler": ("经手人", "经办人", "handler", "operator"),
    "amount": ("实付金额", "付款金额", "金额", "amount", "paid_amount"),
    "paid_at": ("实付时间", "付款时间", "入账时间", "paid_at", "paid_time"),
    "purpose": ("用途", "用途说明", "purpose"),
    "course_id": ("课程ID", "课程编号", "course_id"),
    "course_name": ("课程名称", "course_name"),
    "requisition_no": ("请领单号", "请领单编号", "requisition_no"),
    "requisition_id": ("请领单ID", "requisition_id"),
    "remark": ("备注", "备注说明", "remark"),
}


class RowError(Exception):
    """单行付款数据不可入账；只影响该行，不中断整批。"""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _pick(row: dict[str, Any], key: str) -> Any:
    for alias in _ALIASES[key]:
        if alias in row and str(row[alias]).strip() != "":
            return row[alias]
    return None


def _log(entry: dict[str, Any], action: str, operator: str, note: str,
         before: str | None, after: str | None) -> None:
    entry.setdefault("日志", []).append({
        "时间": _now(), "动作": action, "操作人": operator,
        "说明": note, "前状态": before, "后状态": after,
    })


def _money(value: Any) -> float:
    text = str(value).replace("¥", "").replace("￥", "").replace(",", "").strip()
    try:
        amount = round(float(text), 2)
    except (TypeError, ValueError) as exc:
        raise RowError(f"实付金额 {value!r} 不是有效数字") from exc
    if amount <= 0:
        raise RowError("实付金额必须大于 0")
    return amount


def _parse_rows(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], str, str]:
    """返回 (原始行, 文件名, 文件指纹)。content 支持 CSV 或 JSON 数组。"""
    file_name = str(payload.get("file_name") or "").strip()
    content = payload.get("content")
    rows = payload.get("rows")
    if rows is None and isinstance(content, str) and content.strip():
        text = content.lstrip("﻿")
        if text.lstrip().startswith(("[", "{")):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise RowError(f"报账文件不是合法 JSON：{exc}") from exc
            rows = parsed.get("rows", parsed) if isinstance(parsed, dict) else parsed
        else:
            reader = csv.DictReader(io.StringIO(text))
            rows = [dict(item) for item in reader]
            if not file_name:
                file_name = "上传的报账文件.csv"
    if not isinstance(rows, list) or not rows:
        raise RowError("报账文件没有可入账的付款记录")
    if not file_name:
        file_name = "上传的报账文件"
    fingerprint_source = content if isinstance(content, str) and content else json.dumps(
        rows, ensure_ascii=False, sort_keys=True)
    fingerprint = hashlib.sha256(fingerprint_source.encode("utf-8")).hexdigest()
    return rows, file_name, fingerprint


def _find_funding(rows: list[dict[str, Any]], number: str) -> dict[str, Any] | None:
    return next((row for row in rows if str(row.get("登记编号")) == number), None)


def _find_course(rows: list[dict[str, Any]], course_id: int | None) -> dict[str, Any] | None:
    if course_id is None:
        return None
    return next((row for row in rows if int(row.get("id", 0)) == course_id), None)


def _funding_course(trainings: list[dict[str, Any]], funding_id: int) -> dict[str, Any] | None:
    return next((row for row in trainings if row.get("funding_id") == funding_id), None)


def _receipt_public(receipt: dict[str, Any]) -> dict[str, Any]:
    """回执带出可领实物额度与退款金额，供培训端核对。"""
    amount = float(receipt.get("实付金额") or 0)
    status = receipt.get("状态")
    return {
        **receipt,
        "可领实物额度": amount if status in (RECEIPT_POSTED, RECEIPT_PICKED)
        and receipt.get("可用领料") else 0.0,
        "退款金额": amount if status == RECEIPT_REFUNDED else 0.0,
    }


def import_payments(payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    rows, file_name, fingerprint = _parse_rows(payload)
    uploader = str(payload.get("uploader") or "财务台").strip()
    batch_time = _now()

    # 批次先单独落盘：即使上传过程连接中断，已处理的行与批次进度仍在。
    with store.edit(BATCHES):
        batches = store.rows(BATCHES)
        previous = [item for item in batches if item.get("状态") == "处理中"]
        batch_id = _next_id(batches)
        batch = {
            "id": batch_id,
            "文件名": file_name,
            "文件指纹": fingerprint,
            "上传时间": batch_time,
            "上传人": uploader,
            "行数": len(rows),
            "入账数": 0,
            "跳过数": 0,
            "失败数": 0,
            "状态": "处理中",
            "结果": [],
        }
        batches.append(batch)
    # 上一批若停在「处理中」，说明上传连接已中断；已入账行保留，只把批次
    # 标记为中断，避免后续查看时误以为仍在处理。
    for stale in previous:
        with store.edit(BATCHES):
            current = next(
                (item for item in store.rows(BATCHES)
                 if int(item.get("id", 0)) == int(stale.get("id", 0))), None)
            if current is not None and current.get("状态") == "处理中":
                done = len(current.get("结果", []))
                current["状态"] = "中断" if done < int(current.get("行数", 0)) else "部分入账"
                current["中断说明"] = (
                    f"上传连接中断，{done}/{current.get('行数', 0)} 行已处理，"
                    "已入账结果继续保留")

    for index, raw in enumerate(rows, start=1):
        # 每行一个事务：单行失败/连接中断不会抹掉此前已入账的回执。
        try:
            outcome, receipt_id = _import_row(
                index, raw, batch_id, batch_time, file_name, fingerprint,
                uploader)
        except Exception as exc:  # noqa: BLE001 - 单行异常不能中断整批
            outcome = {
                "行号": index,
                "凭证号": str(_pick(raw, "voucher") or "").strip(),
                "结果": "失败",
                "说明": f"该行未入账：{exc}",
                "回执ID": None,
            }
            receipt_id = None
        with store.edit(BATCHES):
            current = next(
                (item for item in store.rows(BATCHES)
                 if int(item.get("id", 0)) == batch_id), None)
            current["结果"].append(outcome)
            if outcome["结果"] == "失败":
                current["失败数"] += 1
            elif outcome["结果"] == "已跳过":
                current["跳过数"] += 1
            else:
                current["入账数"] += 1

    with store.edit(BATCHES):
        batch = next(
            (item for item in store.rows(BATCHES)
             if int(item.get("id", 0)) == batch_id), None)
        imported = batch["入账数"]
        skipped = batch["跳过数"]
        failed = batch["失败数"]
        batch["状态"] = (
            "全部入账" if failed == 0 and imported > 0 else
            "部分入账" if imported or skipped else "全部失败")
        incomplete = len(batch["结果"]) < len(rows)
        if incomplete:
            batch["状态"] = "部分入账"
        final_batch = dict(batch)
    receipts = [_receipt_public(item) for item in store.rows(LEDGER)
                if item.get("批次ID") == batch_id]
    based = imported + skipped
    message = f"报账文件已处理：入账 {imported} 笔，跳过 {skipped} 笔，失败 {failed} 笔"
    if failed and based == 0:
        message = f"报账文件没有成功入账：{failed} 笔失败，可更正后重新上传"
    elif failed:
        message += "；失败行已保留错误原因，已入账回执不受影响"
    return failed == 0 or based > 0, message, {
        "batch": final_batch,
        "results": final_batch["结果"],
        "receipts": receipts,
    }


def _import_row(
    index: int,
    raw: dict[str, Any],
    batch_id: int,
    batch_time: str,
    file_name: str,
    fingerprint: str,
    uploader: str,
) -> tuple[dict[str, Any], int | None]:
    """校验并落账单行；成功返回结果摘要，失败抛 RowError。"""
    voucher = str(_pick(raw, "voucher") or "").strip()
    if not voucher:
        raise RowError("缺少凭证号，无法保证重复上传只记一次")
    handler = str(_pick(raw, "handler") or "").strip()
    if not handler:
        raise RowError("缺少经手人")
    amount = _money(_pick(raw, "amount"))
    paid_at = str(_pick(raw, "paid_at") or "").strip()
    if not paid_at:
        raise RowError("缺少实付时间，无法保留入账时点")
    funding_no = str(_pick(raw, "funding_no") or "").strip()

    # 先只在回执/请领单/经费/课程范围内开启事务。
    with store.edit_many(LEDGER, REQS, "funding", "training") as recs:
        ledger, requisitions = recs[LEDGER], recs[REQS]
        fundings, trainings = recs["funding"], recs["training"]
        existing = next(
            (item for item in ledger if str(item.get("凭证号")) == voucher), None)
        if existing is not None:
            return {
                "行号": index, "凭证号": voucher, "结果": "已跳过",
                "说明": "同一付款凭证已入账，本次不重复记实付金额",
                "回执ID": existing.get("id"),
            }, int(existing["id"])

        funding = _find_funding(fundings, funding_no) if funding_no else None
        if funding_no and funding is None:
            raise RowError(f"申请编号 {funding_no} 不存在")

        course_id_raw = _pick(raw, "course_id")
        try:
            course_id = int(course_id_raw) if course_id_raw is not None else None
        except (TypeError, ValueError) as exc:
            raise RowError(f"课程ID {course_id_raw!r} 不是有效编号") from exc
        course = _find_course(trainings, course_id)
        if course_id is not None and course is None:
            raise RowError(f"课程ID {course_id} 不存在")
        if course is None and funding is not None:
            course = _funding_course(trainings, int(funding["id"]))
        if course is not None:
            course_id = int(course["id"])
        course_name = course.get("课程名称") if course else str(
            _pick(raw, "course_name") or "").strip()

        # 归属申请未生效（已撤回/待确认/已让渡）时，入账留给财务人工办理。
        quarantine_reason = ""
        if funding is None:
            quarantine_reason = "未关联有效经费申请"
        elif funding.get("status") != "已确认":
            quarantine_reason = (
                f"归属申请 {funding.get('登记编号')} 状态为 {funding.get('status')}")
        elif funding.get("款项已让渡"):
            quarantine_reason = (
                f"归属申请 {funding.get('登记编号')} 的款项已让渡或退回")

        requisition = None
        requisition_no = str(_pick(raw, "requisition_no") or "").strip()
        requisition_id_raw = _pick(raw, "requisition_id")
        if requisition_no or requisition_id_raw is not None:
            if requisition_id_raw is not None:
                try:
                    req_id = int(requisition_id_raw)
                except (TypeError, ValueError) as exc:
                    raise RowError("请领单ID 不是有效编号") from exc
                requisition = next(
                    (item for item in requisitions
                     if int(item.get("id", 0)) == req_id), None)
            else:
                requisition = next(
                    (item for item in requisitions
                     if str(item.get("请领单号")) == requisition_no), None)
            if requisition is None:
                raise RowError("关联的课材请领单不存在")
            if abs(float(requisition.get("定额金额") or 0) - amount) > 0.004:
                raise RowError(
                    f"实付金额 {amount:.2f} 与请领单定额 "
                    f"{float(requisition.get('定额金额') or 0):.2f} 不一致")
            if requisition.get("状态") != REQ_PENDING:
                raise RowError(
                    f"请领单 {requisition.get('请领单号')} 状态为 "
                    f"{requisition.get('状态')}，不能直接认款")
            if requisition.get("对应凭证号"):
                raise RowError(
                    f"请领单 {requisition.get('请领单号')} 已认领其他凭证")
            if quarantine_reason:
                # 先入账待人工处理，重认时再落到请领单。
                requisition = None

        receipt_id = _next_id(ledger)
        status = RECEIPT_MANUAL if quarantine_reason else RECEIPT_POSTED
        receipt = {
            "id": receipt_id,
            "凭证号": voucher,
            "文件指纹": fingerprint,
            "文件名": file_name,
            "批次ID": batch_id,
            "上传人": uploader,
            "经手人": handler,
            "实付金额": amount,
            "实付时间": paid_at,
            "用途": str(_pick(raw, "purpose") or
                      (requisition.get("用途") if requisition else "") or "").strip(),
            "申请编号": funding.get("登记编号") if funding else funding_no or None,
            "funding_id": int(funding["id"]) if funding else None,
            "课程ID": course_id,
            "课程名称": course_name or "",
            "请领单ID": int(requisition["id"]) if requisition else None,
            "状态": status,
            "可用核销": status == RECEIPT_POSTED,
            "可用领料": status == RECEIPT_POSTED,
            "入账时间": batch_time,
            "领料时间": None,
            "配送确认时间": None,
            "退款时间": None,
            "退款方式": None,
            "人工处理说明": quarantine_reason or None,
            "日志": [],
        }
        _log(receipt, "导入入账", handler,
             quarantine_reason or "付款文件入账成功", None, status)
        ledger.append(receipt)
        if requisition is not None:
            before = requisition.get("状态")
            requisition["状态"] = REQ_RECOGNIZED
            requisition["对应凭证号"] = voucher
            requisition["认款时间"] = batch_time
            _log(requisition, "付款认款", handler,
                 f"凭证 {voucher} 实付 {amount:.2f} 元认款到请领单", before,
                 REQ_RECOGNIZED)
        return {
            "行号": index, "凭证号": voucher, "结果": status,
            "说明": quarantine_reason or "实付金额已记入回执",
            "回执ID": receipt_id,
        }, receipt_id


def list_batches() -> list[dict[str, Any]]:
    return sorted(store.rows(BATCHES), key=lambda row: int(row.get("id", 0)), reverse=True)


def get_batch(batch_id: int) -> dict[str, Any] | None:
    return next((row for row in store.rows(BATCHES)
                 if int(row.get("id", 0)) == batch_id), None)


def list_receipts(filters: dict[str, str] | None = None) -> list[dict[str, Any]]:
    rows = list(store.rows(LEDGER))
    filters = filters or {}
    if filters.get("status"):
        rows = [row for row in rows if row.get("状态") == filters["status"]]
    if filters.get("course_id"):
        rows = [row for row in rows if str(row.get("课程ID")) == filters["course_id"]]
    if filters.get("funding_id"):
        rows = [row for row in rows if str(row.get("funding_id")) == filters["funding_id"]]
    return [_receipt_public(row) for row in sorted(
        rows, key=lambda item: int(item.get("id", 0)))]


def get_receipt(receipt_id: int) -> dict[str, Any] | None:
    row = next((item for item in store.rows(LEDGER)
                if int(item.get("id", 0)) == receipt_id), None)
    return _receipt_public(row) if row else None


def trace_receipt(receipt_id: int) -> dict[str, Any] | None:
    receipt = get_receipt(receipt_id)
    if receipt is None:
        return None
    requisition = None
    if receipt.get("请领单ID"):
        requisition = next((item for item in store.rows(REQS)
                            if int(item.get("id", 0)) == int(receipt["请领单ID"])), None)
    return {
        "receipt": receipt,
        "requisition": requisition,
        "可领实物额度": receipt.get("可领实物额度", 0.0),
        "退款金额": receipt.get("退款金额", 0.0),
        "是否进入退款": receipt.get("状态") == RECEIPT_REFUNDED,
        "是否进入可用核销": bool(receipt.get("可用核销")),
        "日志": receipt.get("日志", []),
    }


def reassign_receipt(receipt_id: int, requisition_id: int, handler: str,
                     authority: str) -> tuple[bool, str, dict[str, Any] | None]:
    """把入账款项重认到真实课材请领单。

    支持两种来源：待财务人工处理的入账，以及尚未领料/退款的在账回执
    （财务把款项从旧的请领单调整到有权处理的真实请领单）。
    原经费申请一旦让渡，永远不再恢复可用核销。
    """
    handler = (handler or "").strip()
    authority = (authority or "").strip()
    if not handler or not authority:
        return False, "重认款项需登记经办人与授权依据", None
    with store.edit_many(LEDGER, REQS, "funding") as recs:
        ledger, requisitions, fundings = recs[LEDGER], recs[REQS], recs["funding"]
        receipt = next((item for item in ledger
                        if int(item.get("id", 0)) == receipt_id), None)
        if receipt is None:
            return False, f"实付回执 {receipt_id} 不存在", None
        if receipt.get("状态") == RECEIPT_REFUNDED:
            return False, "该笔款项已按原路退回，不能再重认", _receipt_public(receipt)
        if receipt.get("状态") == RECEIPT_PICKED:
            return False, "该笔款项已领料，不能再次重认", _receipt_public(receipt)
        if receipt.get("状态") not in (RECEIPT_MANUAL, RECEIPT_POSTED):
            return False, "该笔入账当前不能重认", _receipt_public(receipt)
        existing_req_id = receipt.get("请领单ID")
        requisition = next((item for item in requisitions
                            if int(item.get("id", 0)) == int(requisition_id)), None)
        if requisition is None:
            return False, f"课材请领单 {requisition_id} 不存在", None
        if existing_req_id is not None and int(existing_req_id) == int(requisition_id):
            return False, "该回执已认领到这张请领单，无需重复重认", _receipt_public(receipt)
        if requisition.get("状态") != REQ_PENDING:
            return False, (
                f"请领单 {requisition.get('请领单号')} 状态为 "
                f"{requisition.get('状态')}，不能认款"), None
        if requisition.get("对应凭证号"):
            return False, (
                f"请领单 {requisition.get('请领单号')} 已认领凭证 "
                f"{requisition.get('对应凭证号')}"), None
        if receipt.get("课程ID") and requisition.get("课程ID") and \
                int(receipt["课程ID"]) != int(requisition["课程ID"]):
            return False, "实付回执与请领单不属于同一课程", None
        amount = float(receipt.get("实付金额") or 0)
        quota = float(requisition.get("定额金额") or 0)
        if abs(amount - quota) > 0.004:
            return False, (
                f"实付金额 {amount:.2f} 元与请领单定额 {quota:.2f} 元不一致，"
                "需财务人工核对后再认款"), None

        # 释放旧请领单（未领料才允许调整）。
        if existing_req_id is not None:
            old = next((item for item in requisitions
                        if int(item.get("id", 0)) == int(existing_req_id)), None)
            if old is not None and old.get("状态") == REQ_PICKED:
                return False, "该回执已认领的请领单已领料，不能调整", None
            if old is not None and old.get("状态") == REQ_RECOGNIZED:
                old_before = old.get("状态")
                old["状态"] = REQ_PENDING
                old["对应凭证号"] = None
                old["认款时间"] = None
                _log(old, "财务调整款项", handler,
                     f"款项调整到请领单 {requisition.get('请领单号')}，恢复待付款",
                     old_before, REQ_PENDING)

        before = receipt.get("状态")
        receipt["状态"] = RECEIPT_POSTED
        receipt["请领单ID"] = int(requisition["id"])
        receipt["可用领料"] = True
        # 原申请已撤回/已让渡：即使款项重认到新单，也永远不回到可用核销。
        receipt["可用核销"] = False
        _log(receipt, "财务重认款项", handler,
             f"授权依据：{authority}；重认到请领单 {requisition.get('请领单号')}",
             before, RECEIPT_POSTED)
        before_req = requisition.get("状态")
        requisition["状态"] = REQ_RECOGNIZED
        requisition["对应凭证号"] = receipt.get("凭证号")
        requisition["认款时间"] = _now()
        requisition["经办人"] = handler
        _log(requisition, "财务重认款项", handler,
             f"授权依据：{authority}；凭证 {receipt.get('凭证号')} 认款",
             before_req, REQ_RECOGNIZED)
        funding = next((item for item in fundings
                        if item.get("id") == receipt.get("funding_id")), None)
        if funding is not None:
            funding["款项已让渡"] = True
            _log(funding, "款项让渡", handler,
                 f"实付回执 {receipt_id} 已重认到请领单 "
                 f"{requisition.get('请领单号')}，原申请不再恢复可用核销",
                 funding.get("status"), funding.get("status"))
        return True, (
            f"已将 {amount:.2f} 元重认到请领单 {requisition.get('请领单号')}，"
            "原申请保持不可核销"), get_receipt(receipt_id)


def refund_receipt(receipt_id: int, handler: str, authority: str,
                   method: str = "原路退回") -> tuple[bool, str, dict[str, Any] | None]:
    handler = (handler or "").strip()
    authority = (authority or "").strip()
    if not handler or not authority:
        return False, "退款需登记经办人与授权依据", None
    with store.edit_many(LEDGER, REQS, "funding") as recs:
        ledger, requisitions, fundings = recs[LEDGER], recs[REQS], recs["funding"]
        receipt = next((item for item in ledger
                        if int(item.get("id", 0)) == receipt_id), None)
        if receipt is None:
            return False, f"实付回执 {receipt_id} 不存在", None
        if receipt.get("状态") == RECEIPT_REFUNDED:
            return False, "该笔款项已退回，不能重复退款", _receipt_public(receipt)
        if receipt.get("状态") == RECEIPT_PICKED:
            return False, "该笔款项已领料，不能按原路退回", _receipt_public(receipt)
        if receipt.get("状态") != RECEIPT_MANUAL:
            return False, "只有待财务人工处理的入账需要走退款", _receipt_public(receipt)
        before = receipt.get("状态")
        receipt["状态"] = RECEIPT_REFUNDED
        receipt["可用核销"] = False
        receipt["可用领料"] = False
        receipt["退款时间"] = _now()
        receipt["退款方式"] = method or "原路退回"
        _log(receipt, "原路退款", handler,
             f"授权依据：{authority}；{method or '原路退回'}", before, RECEIPT_REFUNDED)
        if receipt.get("请领单ID"):
            requisition = next(
                (item for item in requisitions
                 if int(item.get("id", 0)) == int(receipt["请领单ID"])), None)
            if requisition is not None and requisition.get("状态") != REQ_PICKED:
                before_req = requisition.get("状态")
                requisition["状态"] = REQ_REFUNDED
                _log(requisition, "原路退款", handler,
                     f"凭证 {receipt.get('凭证号')} 款项原路退回", before_req, REQ_REFUNDED)
        funding = next((item for item in fundings
                        if item.get("id") == receipt.get("funding_id")), None)
        if funding is not None:
            funding["款项已让渡"] = True
            _log(funding, "款项退回", handler,
                 f"实付回执 {receipt_id} 已原路退回，原申请不再恢复可用核销",
                 funding.get("status"), funding.get("status"))
        return True, (
            f"已将 {float(receipt.get('实付金额') or 0):.2f} 元按"
            f"{method or '原路退回'}办理，原申请保持不可核销"), get_receipt(receipt_id)


def confirm_pickup(receipt_id: int, course_id: int | None,
                   handler: str) -> tuple[bool, str, dict[str, Any] | None]:
    handler = (handler or "").strip() or "课程端"
    with store.edit_many(LEDGER, REQS) as recs:
        ledger, requisitions = recs[LEDGER], recs[REQS]
        receipt = next((item for item in ledger
                        if int(item.get("id", 0)) == receipt_id), None)
        if receipt is None:
            return False, f"实付回执 {receipt_id} 不存在", None
        if course_id is not None and receipt.get("课程ID") is not None and \
                int(receipt["课程ID"]) != int(course_id):
            return False, "该实付回执不属于本课程", None
        if receipt.get("状态") == RECEIPT_MANUAL:
            return False, "该笔款项待财务人工处理，不能确认领料", _receipt_public(receipt)
        if receipt.get("状态") == RECEIPT_REFUNDED:
            return False, "该笔款项已退回，不能确认领料", _receipt_public(receipt)
        if receipt.get("状态") == RECEIPT_PICKED:
            return False, "该笔款项已确认领料，不能重复领料", _receipt_public(receipt)
        if not receipt.get("可用领料"):
            return False, "该笔入账尚不可用于领料", _receipt_public(receipt)
        requisition = None
        if receipt.get("请领单ID"):
            requisition = next(
                (item for item in requisitions
                 if int(item.get("id", 0)) == int(receipt["请领单ID"])), None)
            if requisition is None:
                return False, "关联的课材请领单不存在", None
            if requisition.get("状态") == REQ_PICKED:
                return False, "请领单已领料，不能重复领料", _receipt_public(receipt)
            if requisition.get("状态") == REQ_REFUNDED:
                return False, "请领单款项已退回，不能领料", _receipt_public(receipt)
            if requisition.get("状态") not in (REQ_PENDING, REQ_RECOGNIZED):
                return False, (
                    f"请领单状态为 {requisition.get('状态')}，不能领料"), None
            amount = float(receipt.get("实付金额") or 0)
            quota = float(requisition.get("定额金额") or 0)
            if amount + 0.004 < quota:
                return False, (
                    f"已到账 {amount:.2f} 元，不足定额 {quota:.2f} 元，"
                    "需另付差额后才能领料"), _receipt_public(receipt)
        before = receipt.get("状态")
        receipt["状态"] = RECEIPT_PICKED
        receipt["领料时间"] = _now()
        _log(receipt, "确认定额领料", handler,
             f"核对付费导入结果与实付回执后确认领料 {float(receipt.get('实付金额') or 0):.2f} 元",
             before, RECEIPT_PICKED)
        if requisition is not None:
            before_req = requisition.get("状态")
            requisition["状态"] = REQ_PICKED
            requisition["领料时间"] = receipt["领料时间"]
            _log(requisition, "确认定额领料", handler,
                 f"凭证 {receipt.get('凭证号')} 已领料", before_req, REQ_PICKED)
        return True, "已确认定额领料", get_receipt(receipt_id)


def confirm_delivery(receipt_id: int, course_id: int | None,
                     handler: str) -> tuple[bool, str, dict[str, Any] | None]:
    handler = (handler or "").strip() or "课程端"
    with store.edit_many(LEDGER, REQS) as recs:
        ledger, requisitions = recs[LEDGER], recs[REQS]
        receipt = next((item for item in ledger
                        if int(item.get("id", 0)) == receipt_id), None)
        if receipt is None:
            return False, f"实付回执 {receipt_id} 不存在", None
        if course_id is not None and receipt.get("课程ID") is not None and \
                int(receipt["课程ID"]) != int(course_id):
            return False, "该实付回执不属于本课程", None
        if receipt.get("状态") == RECEIPT_REFUNDED:
            return False, "该笔款项已退回，不能确认配送", _receipt_public(receipt)
        if receipt.get("配送确认时间"):
            return False, (
                f"本班材料只配送一趟，已于 {receipt['配送确认时间']} 确认配送，"
                "不能重复配送"), _receipt_public(receipt)
        # 同班同用途的课材只有一趟车：其他已确认配送的回执覆盖同一批材料，
        # 即便凭证不同也不能再配一次。
        siblings = [
            item for item in ledger
            if int(item.get("id", 0)) != int(receipt_id)
            and item.get("配送确认时间")
            and (receipt.get("课程ID") is None
                 or int(item.get("课程ID") or -1) == int(receipt["课程ID"]))
            and item.get("用途") and receipt.get("用途")
            and item.get("用途") == receipt.get("用途")
        ]
        if siblings:
            return False, (
                f"同班同用途课材已由凭证 {siblings[0].get('凭证号')} "
                f"于 {siblings[0]['配送确认时间']} 确认配送，本班只配送一趟"), \
                _receipt_public(receipt)
        receipt["配送确认时间"] = _now()
        _log(receipt, "确认配送", handler,
             "同班课材只配送一趟，本次为首次确认", receipt.get("状态"),
             receipt.get("状态"))
        if receipt.get("请领单ID"):
            requisition = next(
                (item for item in requisitions
                 if int(item.get("id", 0)) == int(receipt["请领单ID"])), None)
            if requisition is not None:
                requisition["配送确认时间"] = receipt["配送确认时间"]
        return True, "已确认本班课材配送", get_receipt(receipt_id)


def list_requisitions(course_id: int | None = None) -> list[dict[str, Any]]:
    rows = list(store.rows(REQS))
    if course_id is not None:
        rows = [row for row in rows if int(row.get("课程ID") or 0) == int(course_id)]
    return sorted(rows, key=lambda row: int(row.get("id", 0)))


def create_requisition(values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    course_id = values.get("课程ID")
    if course_id is None:
        return None, "请领单必须关联课程"
    try:
        course_id = int(course_id)
    except (TypeError, ValueError):
        return None, "课程ID 不是有效编号"
    course = store.find("training", course_id)
    if course is None:
        return None, f"课程 {course_id} 不存在"
    purpose = str(values.get("用途") or "").strip()
    if not purpose:
        return None, "请领单必须填写用途"
    try:
        quota = _money(values.get("定额金额"))
    except RowError as exc:
        return None, str(exc)
    handler = str(values.get("经办人") or "课程端").strip()
    with store.edit(REQS):
        requisitions = store.rows(REQS)
        requisition_id = _next_id(requisitions)
        entry = {
            "id": requisition_id,
            "请领单号": f"REQ-{requisition_id:04d}",
            "课程ID": course_id,
            "课程名称": course.get("课程名称", ""),
            "用途": purpose,
            "定额金额": quota,
            "状态": REQ_PENDING,
            "原申请编号": values.get("原申请编号"),
            "对应凭证号": None,
            "经办人": handler,
            "创建时间": _now(),
            "领料时间": None,
            "配送确认时间": None,
            "日志": [],
        }
        _log(entry, "登记请领单", handler, "同班课材请领，尚未付款", None, REQ_PENDING)
        requisitions.append(entry)
        return entry, "课材请领单已登记"


def pickup_requisition(requisition_id: int, handler: str) -> tuple[bool, str, dict[str, Any] | None]:
    handler = (handler or "").strip() or "课程端"
    with store.edit_many(REQS, LEDGER) as recs:
        requisitions, ledger = recs[REQS], recs[LEDGER]
        requisition = next((item for item in requisitions
                            if int(item.get("id", 0)) == int(requisition_id)), None)
        if requisition is None:
            return False, f"课材请领单 {requisition_id} 不存在", None
        if requisition.get("状态") == REQ_PICKED:
            return False, "该请领单已领料，不能重复领料", requisition
        if requisition.get("状态") == REQ_REFUNDED:
            return False, "该请领单款项已退回，不能领料", requisition
        if requisition.get("状态") == REQ_WITHDRAWN:
            return False, "该请领单已撤回", requisition
        receipt = next((item for item in ledger
                        if item.get("请领单ID") == requisition.get("id")), None)
        if receipt is None:
            return False, "尚未取得该请领单的支款凭据，需先付款后才能领料", requisition
        if receipt.get("状态") == RECEIPT_MANUAL:
            return False, "该笔款项待财务人工处理，不能领料", requisition
        if receipt.get("状态") == RECEIPT_REFUNDED:
            return False, "该笔款项已按原路退回，不能领料", requisition
        if receipt.get("状态") == RECEIPT_PICKED:
            return False, "该笔款项已领料，不能重复领料", requisition
        amount = float(receipt.get("实付金额") or 0)
        quota = float(requisition.get("定额金额") or 0)
        if amount + 0.004 < quota:
            return False, (
                f"已到账 {amount:.2f} 元，不足定额 {quota:.2f} 元，"
                "需另付差额后才能领料"), requisition
        before = requisition.get("状态")
        requisition["状态"] = REQ_PICKED
        requisition["领料时间"] = _now()
        _log(requisition, "确认定额领料", handler,
             f"凭证 {receipt.get('凭证号')} 已到账，定额领料", before, REQ_PICKED)
        before_receipt = receipt.get("状态")
        receipt["状态"] = RECEIPT_PICKED
        receipt["领料时间"] = requisition["领料时间"]
        _log(receipt, "确认定额领料", handler,
             "请领单定额已由已到账款覆盖，确认领料", before_receipt, RECEIPT_PICKED)
        return True, "已确认定额领料", requisition


def material_todo(course_id: int) -> dict[str, Any]:
    """培训课程待办：先列可直接领料的回执，再列仍需付款的请领单。"""
    receipts = [item for item in store.rows(LEDGER)
                if item.get("课程ID") is not None
                and int(item["课程ID"]) == int(course_id)]
    requisitions = [item for item in store.rows(REQS)
                    if int(item.get("课程ID") or 0) == int(course_id)]
    pickup_ready = [
        _receipt_public(item) for item in receipts
        if item.get("状态") == RECEIPT_POSTED and item.get("可用领料")
    ]
    linked = {item.get("请领单ID") for item in receipts if item.get("请领单ID")}
    pending_payment = [
        item for item in requisitions
        if item.get("状态") == REQ_PENDING and item.get("id") not in linked
    ]
    manual = [_receipt_public(item) for item in receipts
              if item.get("状态") == RECEIPT_MANUAL]
    return {
        "course_id": int(course_id),
        "待办": sorted(pickup_ready, key=lambda item: int(item.get("id", 0))),
        "待付款请领单": pending_payment,
        "待财务人工处理": manual,
        "合计可领": round(sum(float(item.get("实付金额") or 0)
                            for item in pickup_ready), 2),
    }


def list_course_receipts(course_id: int) -> list[dict[str, Any]]:
    return [item for item in list_receipts({"course_id": str(course_id)})]

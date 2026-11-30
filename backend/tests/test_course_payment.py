"""课材付款回执与领料测试：对应上传入账、去重、隔离、重认/退款与配送约束。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SEED_INTERNAL, SEED_ROWS
from app.store import store

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_db(monkeypatch):
    tmpdir = tempfile.mkdtemp()
    db_path = f"{tmpdir}/test_workbench.sqlite3"
    monkeypatch.setenv("WORKBENCH_DB", db_path)
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p))
    db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
    db.executemany(
        "INSERT OR IGNORE INTO modules VALUES (?,?)",
        [(name, json.dumps(rows, ensure_ascii=False))
         for name, rows in {**SEED_ROWS, **SEED_INTERNAL}.items()],
    )
    db.commit()
    db.close()
    store.path = p
    store.active.set(None)
    store.__init__()
    yield


def csv(*rows: dict) -> str:
    headers = ["凭证号", "申请编号", "经手人", "实付金额", "实付时间", "用途", "课程ID", "请领单号"]
    lines = [",".join(headers)]
    for row in rows:
        lines.append(",".join(str(row.get(key, "")) for key in headers))
    return "\n".join(lines)


def upload(content: str, name: str = "报账.csv", uploader: str = "财务小周"):
    return client.post("/api/funding/payment-imports", json={
        "file_name": name, "content": content, "uploader": uploader,
    }).json()


def receipts(**filters) -> list[dict]:
    query = "&".join(f"{k}={v}" for k, v in filters.items())
    return client.get(f"/api/funding/payment-receipts?{query}").json()["items"]


def withdraw_funding(funding_id: int):
    return client.post(f"/api/funding/{funding_id}/actions", json={"action": "撤回记录"})


# ==================== 上传与去重 ====================

def test_import_records_handler_and_amount():
    """第一笔 420 元付款：经手人与实付金额写入实付回执。"""
    body = upload(csv({"凭证号": "PAY-420", "申请编号": "FUND-0001",
                       "经手人": "王师傅", "实付金额": "420", "实付时间": "2026-11-30 08:12",
                       "用途": "青花课材", "课程ID": 1}))
    assert body["ok"] is True
    assert body["entry"]["batch"]["入账数"] == 1
    assert len(body["entry"]["receipts"]) == 1
    receipt = body["entry"]["receipts"][0]
    assert receipt["经手人"] == "王师傅"
    assert receipt["实付金额"] == 420.0
    assert receipt["状态"] == "已入账"
    assert receipt["凭证号"] == "PAY-420"
    assert receipt["实付时间"] == "2026-11-30 08:12"


def test_duplicate_voucher_only_records_once():
    """重复上传同一张付款凭证只记一次实付金额。"""
    content = csv({"凭证号": "PAY-DUP", "申请编号": "FUND-0001", "经手人": "王师傅",
                   "实付金额": "420", "实付时间": "2026-11-30 08:12", "课程ID": 1})
    first = upload(content)
    second = upload(content)
    assert first["entry"]["batch"]["入账数"] == 1
    assert second["entry"]["batch"]["入账数"] == 0
    assert second["entry"]["batch"]["跳过数"] == 1
    assert second["ok"] is True
    rows = receipts()
    assert len(rows) == 1
    assert rows[0]["实付金额"] == 420.0


def test_partial_failure_keeps_posted_receipts():
    """上传中途部分失败：已入账回执保留实付时间与本次文件，报错不抹掉。"""
    content = csv(
        {"凭证号": "PAY-OK", "申请编号": "FUND-0001", "经手人": "王师傅",
         "实付金额": "420", "实付时间": "2026-11-30 08:15", "课程ID": 1},
        {"凭证号": "PAY-BAD", "申请编号": "FUND-0001", "经手人": "",
         "实付金额": "300", "实付时间": "2026-11-30 08:16", "课程ID": 1},
    )
    body = upload(content)
    assert body["ok"] is True
    batch = body["entry"]["batch"]
    assert batch["入账数"] == 1
    assert batch["失败数"] == 1
    assert batch["状态"] == "部分入账"
    failed_row = next(r for r in batch["结果"] if r["结果"] == "失败")
    assert "经手人" in failed_row["说明"]
    posted = receipts()
    assert len(posted) == 1
    assert posted[0]["文件名"] == "报账.csv"
    assert posted[0]["实付时间"] == "2026-11-30 08:15"
    # 批次本身保留失败原因，便于更正后重新上传。
    stored = client.get(f"/api/funding/payment-imports/{batch['id']}").json()
    assert stored["失败数"] == 1


def test_interrupted_rows_stay_posted():
    """模拟中断：只提交第一行，后续行未处理，已入账结果仍在。"""
    upload(csv({"凭证号": "PAY-INT-1", "申请编号": "FUND-0001", "经手人": "王师傅",
               "实付金额": "420", "实付时间": "2026-11-30 08:20", "课程ID": 1}))
    assert len(receipts()) == 1
    # 更正后重新上传第二行，不影响第一行。
    body = upload(csv({"凭证号": "PAY-INT-2", "申请编号": "FUND-0001", "经手人": "王师傅",
                       "实付金额": "300", "实付时间": "2026-11-30 08:21", "课程ID": 1}),
                  name="补传.csv")
    assert body["ok"] is True
    rows = receipts()
    assert len(rows) == 2
    assert {row["文件名"] for row in rows} == {"报账.csv", "补传.csv"}


# ==================== 归属申请撤回后的隔离与人工办理 ====================

def test_withdrawn_application_receipt_quarantined():
    """申请撤回后的新入账进入待财务人工处理，不进入可用核销。"""
    withdraw_funding(1)
    body = upload(csv({"凭证号": "PAY-AFTER-WD", "申请编号": "FUND-0001",
                       "经手人": "王师傅", "实付金额": "300",
                       "实付时间": "2026-11-30 09:00", "课程ID": 1}))
    receipt = body["entry"]["receipts"][0]
    assert receipt["状态"] == "待财务人工处理"
    assert receipt["可用核销"] is False
    assert receipt["可用领料"] is False
    assert "撤回" in receipt["人工处理说明"]
    todo = client.get("/api/training/1/payment-todo").json()
    assert len(todo["待办事宜"] if "待办事宜" in todo else todo["待办"]) == 0
    assert len(todo["待财务人工处理"]) == 1


def test_quarantined_receipt_cannot_be_picked_up():
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-Q", "申请编号": "FUND-0001", "经手人": "王师傅",
                          "实付金额": "300", "实付时间": "2026-11-30 09:05",
                          "课程ID": 1}))["entry"]["receipts"][0]
    result = client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions",
                         json={"action": "确认领料", "handler": "课程端"}).json()
    assert result["ok"] is False
    assert "人工处理" in result["message"]


# ==================== 重认款项到真实请领单 ====================

def test_reassign_quarantined_300_to_requisition():
    """300 元重认到同班用途一致、尚未付款的请领单，原申请保持不可核销。"""
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-300", "申请编号": "FUND-0001",
                          "经手人": "王师傅", "实付金额": "300",
                          "实付时间": "2026-11-30 09:10", "课程ID": 1}))["entry"]["receipts"][0]
    assert receipt["状态"] == "待财务人工处理"

    result = client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": 2, "handler": "财务小周",
        "authority": "资金方批准余款用于新请领单，手续已签齐",
    }).json()
    assert result["ok"] is True, result["message"]
    updated = result["entry"]
    assert updated["状态"] == "已入账"
    assert updated["可用领料"] is True
    assert updated["可用核销"] is False
    assert updated["请领单ID"] == 2

    req = client.get("/api/training/material-requisitions").json()["items"]
    target = next(item for item in req if item["id"] == 2)
    assert target["状态"] == "已认款"
    assert target["对应凭证号"] == "PAY-300"
    # 资金方原申请永远不恢复可用核销。
    funding = store.find("funding", 1)
    assert funding["status"] == "已撤回"
    assert funding.get("款项已让渡") is True
    assert not funding.get("is_verified")


def test_reassign_requires_authority():
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-AUTH", "申请编号": "FUND-0001",
                          "经手人": "王师傅", "实付金额": "300",
                          "实付时间": "2026-11-30 09:20", "课程ID": 1}))["entry"]["receipts"][0]
    result = client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": 2, "handler": "财务小周",
    }).json()
    assert result["ok"] is False
    assert "授权依据" in result["message"]


def test_reassign_amount_must_match_requisition():
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-MISMATCH", "申请编号": "FUND-0001",
                          "经手人": "王师傅", "实付金额": "300",
                          "实付时间": "2026-11-30 09:25", "课程ID": 1}))["entry"]["receipts"][0]
    created = client.post("/api/training/material-requisitions", json={
        "values": {"课程ID": 1, "用途": "青花课材", "定额金额": "500", "经办人": "王师傅"},
    }).json()
    result = client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": created["entry"]["id"],
        "handler": "财务小周", "authority": "资金方批准",
    }).json()
    assert result["ok"] is False
    assert "不一致" in result["message"]


def test_late_original_application_cannot_reclaim():
    """迟到的原申请确认不能再次认领款项。"""
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-LATE", "申请编号": "FUND-0001",
                          "经手人": "王师傅", "实付金额": "300",
                          "实付时间": "2026-11-30 09:30", "课程ID": 1}))["entry"]["receipts"][0]
    client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": 2, "handler": "财务小周",
        "authority": "资金方批准",
    })
    # 迟到的再次上传原申请，凭证号相同被去重，不重复记金额。
    replay = upload(csv({"凭证号": "PAY-LATE", "申请编号": "FUND-0001",
                         "经手人": "王师傅", "实付金额": "300",
                         "实付时间": "2026-11-30 09:31", "课程ID": 1}))
    assert replay["entry"]["batch"]["跳过数"] == 1
    assert len(receipts()) == 1
    # 原申请即便被重新确认，也不恢复可用核销。
    client.post("/api/funding/1/actions", json={"action": "核销经费"})
    funding = store.find("funding", 1)
    assert funding.get("款项已让渡") is True
    assert receipts()[0]["可用核销"] is False


# ==================== 原路退款 ====================

def test_refund_quarantined_receipt_original_route():
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-REFUND", "申请编号": "FUND-0001",
                          "经手人": "王师傅", "实付金额": "300",
                          "实付时间": "2026-11-30 09:40", "课程ID": 1}))["entry"]["receipts"][0]
    result = client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "原路退款", "handler": "财务小周", "authority": "银行退回原款程序已签",
        "method": "原路退回",
    }).json()
    assert result["ok"] is True, result["message"]
    assert result["entry"]["状态"] == "已退款"
    assert result["entry"]["退款金额"] == 300.0
    trace = client.get(f"/api/funding/payment-receipts/{receipt['id']}/trace").json()
    assert trace["是否进入退款"] is True
    assert trace["可领实物额度"] == 0.0
    assert trace["是否进入可用核销"] is False
    # 已退款不能再重认。
    again = client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": 2, "handler": "财务小周",
        "authority": "再次批准",
    }).json()
    assert again["ok"] is False


# ==================== 领料与配送 ====================

def test_training_todo_orders_420_then_300_requisition():
    """先办已确认的 420 元领料，再拿未领的 300 元请领单办第二笔。"""
    upload(csv({"凭证号": "PAY-420-ORDER", "申请编号": "FUND-0001",
                "经手人": "王师傅", "实付金额": "420",
                "实付时间": "2026-11-30 10:00", "课程ID": 1,
                "请领单号": "REQ-0001"}))
    todo = client.get("/api/training/1/payment-todo").json()
    assert [item["实付金额"] for item in todo["待办"]] == [420.0]
    assert [item["请领单号"] for item in todo["待付款请领单"]] == ["REQ-0002"]

    picked = client.post("/api/training/1/payment-actions", json={
        "action": "确认领料", "receipt_id": todo["待办"][0]["id"], "handler": "课程端",
    }).json()
    assert picked["ok"] is True
    todo2 = client.get("/api/training/1/payment-todo").json()
    assert todo2["待办"] == []


def test_requisition_without_payment_cannot_be_picked():
    """新请领尚未拿到支款凭据时，不能领料。"""
    result = client.post("/api/training/material-requisitions/2/actions", json={
        "action": "确认领料", "handler": "课程端",
    }).json()
    assert result["ok"] is False
    assert "支款凭据" in result["message"]


def test_requisition_pickup_after_reassign():
    """300 元重认到请领单后可确认领料，额度转为可领实物。"""
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-300-PICK", "申请编号": "FUND-0001",
                          "经手人": "王师傅", "实付金额": "300",
                          "实付时间": "2026-11-30 10:10", "课程ID": 1}))["entry"]["receipts"][0]
    client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": 2, "handler": "财务小周",
        "authority": "资金方批准",
    })
    picked = client.post("/api/training/material-requisitions/2/actions", json={
        "action": "确认领料", "handler": "课程端",
    }).json()
    assert picked["ok"] is True, picked["message"]
    assert picked["entry"]["状态"] == "已领料"
    trace = client.get(f"/api/funding/payment-receipts/{receipt['id']}/trace").json()
    assert trace["receipt"]["状态"] == "已领料"
    assert trace["可领实物额度"] == 300.0


def test_underfunded_requisition_reports_needs_extra_payment():
    """到账不足定额时需另付后才能继续。"""
    created = client.post("/api/training/material-requisitions", json={
        "values": {"课程ID": 1, "用途": "青花课材", "定额金额": "500", "经办人": "王师傅"},
    }).json()
    req_id = created["entry"]["id"]
    upload(csv({"凭证号": "PAY-200", "申请编号": "FUND-0001", "经手人": "王师傅",
                "实付金额": "200", "实付时间": "2026-11-30 10:20", "课程ID": 1,
                "请领单号": created["entry"]["请领单号"]}))
    result = client.post(f"/api/training/material-requisitions/{req_id}/actions", json={
        "action": "确认领料", "handler": "课程端",
    }).json()
    assert result["ok"] is False


def test_material_delivers_only_once():
    """300 元材料明早只配送一趟，同班同用途第二张回执也不能再配送。"""
    upload(csv({"凭证号": "PAY-D1", "申请编号": "FUND-0001", "经手人": "王师傅",
                "实付金额": "420", "实付时间": "2026-11-30 10:30", "课程ID": 1,
                "用途": "青花课材", "请领单号": "REQ-0001"}))
    receipt_id = receipts()[0]["id"]
    first = client.post(f"/api/training/1/payment-actions", json={
        "action": "确认配送", "receipt_id": receipt_id, "handler": "课程端",
    }).json()
    assert first["ok"] is True
    second = client.post(f"/api/training/1/payment-actions", json={
        "action": "确认配送", "receipt_id": receipt_id, "handler": "课程端",
    }).json()
    assert second["ok"] is False
    assert "只配送一趟" in second["message"]

    # 另一张同班同用途凭证同样不能二次配送。
    upload(csv({"凭证号": "PAY-D2", "申请编号": "FUND-0001", "经手人": "王师傅",
                "实付金额": "300", "实付时间": "2026-11-30 10:31", "课程ID": 1,
                "用途": "青花课材", "请领单号": "REQ-0002"}))
    other = next(item for item in receipts() if item["凭证号"] == "PAY-D2")
    third = client.post(f"/api/training/1/payment-actions", json={
        "action": "确认配送", "receipt_id": other["id"], "handler": "课程端",
    }).json()
    assert third["ok"] is False
    assert "只配送一趟" in third["message"]


def test_pickup_requires_payment_evidence():
    """未登记成功的费用更正前不能领料，更正后可以接着发原课程。"""
    upload(csv({"凭证号": "PAY-FIX", "申请编号": "FUND-0001", "经手人": "",
                "实付金额": "420", "实付时间": "2026-11-30 10:40", "课程ID": 1,
                "请领单号": "REQ-0001"}))
    assert receipts() == []
    blocked = client.post("/api/training/material-requisitions/1/actions", json={
        "action": "确认领料", "handler": "课程端",
    }).json()
    assert blocked["ok"] is False
    fixed = upload(csv({"凭证号": "PAY-FIX", "申请编号": "FUND-0001", "经手人": "王师傅",
                        "实付金额": "420", "实付时间": "2026-11-30 10:41",
                        "课程ID": 1, "请领单号": "REQ-0001"}), name="更正.csv")
    assert fixed["ok"] is True
    picked = client.post("/api/training/material-requisitions/1/actions", json={
        "action": "确认领料", "handler": "课程端",
    }).json()
    assert picked["ok"] is True


def test_trace_shows_where_amount_became_pickable_or_refunded():
    """复查 300 元在哪一步转成可领实物额度或进入退款。"""
    withdraw_funding(1)
    receipt = upload(csv({"凭证号": "PAY-TRACE", "申请编号": "FUND-0001",
                          "经手人": "王师傅", "实付金额": "300",
                          "实付时间": "2026-11-30 10:50", "课程ID": 1}))["entry"]["receipts"][0]
    trace = client.get(f"/api/funding/payment-receipts/{receipt['id']}/trace").json()
    assert trace["可领实物额度"] == 0.0
    assert trace["是否进入退款"] is False

    client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": 2, "handler": "财务小周",
        "authority": "资金方批准",
    })
    trace2 = client.get(f"/api/funding/payment-receipts/{receipt['id']}/trace").json()
    assert trace2["可领实物额度"] == 300.0
    assert trace2["是否进入退款"] is False
    actions = [entry["动作"] for entry in trace2["日志"]]
    assert "财务重认款项" in actions


def test_funding_withdraw_cascade_still_works():
    """原有经费撤回联动培训的约束不被新功能破坏。"""
    resp = client.post("/api/funding/1/actions", json={"action": "撤回记录"})
    assert resp.json()["ok"] is True
    assert store.find("training", 1)["status"] == "已撤回"


def test_posted_receipt_can_move_to_real_requisition():
    """财务持有已入账回执与有权调整到的真实请领单，可把款项调整过去。"""
    upload(csv({"凭证号": "PAY-MOVE", "申请编号": "FUND-0001", "经手人": "王师傅",
                "实付金额": "420", "实付时间": "2026-11-30 11:00", "课程ID": 1,
                "请领单号": "REQ-0001"}))
    receipt = receipts()[0]
    assert receipt["请领单ID"] == 1
    created = client.post("/api/training/material-requisitions", json={
        "values": {"课程ID": 1, "用途": "青花课材", "定额金额": "420", "经办人": "王师傅"},
    }).json()
    moved = client.post(f"/api/funding/payment-receipts/{receipt['id']}/actions", json={
        "action": "重认款项", "requisition_id": created["entry"]["id"],
        "handler": "财务小周", "authority": "调整到有权的真实请领单",
    }).json()
    assert moved["ok"] is True, moved["message"]
    assert moved["entry"]["请领单ID"] == created["entry"]["id"]
    # 旧请领单退回待付款，避免一笔款项占两张单。
    old = next(item for item in client.get(
        "/api/training/material-requisitions").json()["items"] if item["id"] == 1)
    assert old["状态"] == "待付款"


def test_paid_receipt_stays_pickable_after_funding_withdrawn():
    """已付款且已入账的 420 元在申请撤回后仍可领料；新入账才需人工办理。"""
    upload(csv({"凭证号": "PAY-BEFORE-WD", "申请编号": "FUND-0001",
                "经手人": "王师傅", "实付金额": "420",
                "实付时间": "2026-11-30 11:10", "课程ID": 1,
                "请领单号": "REQ-0001"}))
    withdraw_funding(1)
    todo = client.get("/api/training/1/payment-todo").json()
    assert [item["凭证号"] for item in todo["待办"]] == ["PAY-BEFORE-WD"]
    picked = client.post("/api/training/1/payment-actions", json={
        "action": "确认领料", "receipt_id": todo["待办"][0]["id"], "handler": "课程端",
    }).json()
    assert picked["ok"] is True


def test_replay_without_new_evidence_does_not_enable_pickup():
    """新请领尚无支款凭据时重放同一文件只跳过，不能据此领料。"""
    content = csv({"凭证号": "PAY-REPLAY", "申请编号": "FUND-0001",
                   "经手人": "王师傅", "实付金额": "420",
                   "实付时间": "2026-11-30 11:20", "课程ID": 1,
                   "请领单号": "REQ-0001"})
    upload(content)
    replay = upload(content)
    assert replay["entry"]["batch"]["跳过数"] == 1
    result = client.post("/api/training/material-requisitions/2/actions", json={
        "action": "确认领料", "handler": "课程端",
    }).json()
    assert result["ok"] is False
    assert "支款凭据" in result["message"]

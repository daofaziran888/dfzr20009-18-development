"""传承经费领域服务：核销经费时校验拨款有效率，被培训课程引用。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class FundingService(BaseModuleService):
    MODULE = "funding"
    ENTITY = "经费记录"
    OPERATION_TERM = "核销经费"
    ACTION_HOLD = None
    LIST_FIELDS = ["拨款来源", "金额", "用途说明", "审核日期", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["拨款来源", "金额", "用途说明"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"核销经费": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            result = self._run_action(entry_id, action)
            if result[0] is None:
                return result
            entry = result[0]
            if action == "核销经费":
                # 款项已让渡/退回的申请不得再恢复为可用核销。
                if entry.get("款项已让渡"):
                    return None, (
                        f"经费 {entry.get('登记编号', entry_id)} 的款项已让渡或退回，"
                        "不能恢复为可用核销，请由财务人工办理")
                entry["is_verified"] = True
        # 撤回经费时联动撤回关联培训
        if action == "撤回记录":
            with store.edit(self.MODULE):
                current = store.find(self.MODULE, entry_id)
                if current is not None:
                    # 撤回即失去可用核销资格；已让渡/退回的款项不会因此恢复。
                    current["is_verified"] = False
            with store.edit("training"):
                trainings = store.cross_ref("training", "funding_id", entry_id)
                for tr in trainings:
                    if tr.get("status") == "已确认":
                        tr["status"] = "已撤回"
                        tr["pending"] = False
                        tr["abnormal"] = True
        return result

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["verified"] = sum(1 for r in rows if r.get("is_verified"))
        return base
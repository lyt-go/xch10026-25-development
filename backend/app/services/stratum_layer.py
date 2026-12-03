"""地层划分领域服务：跨模块约束 — 分层必须以钻孔为前提，分层完成后才能编绘剖面、统计参数。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.supplement import independent_review_stratum, stratum_supplement_bundle
from app.store import store


class StratumLayerService(BaseModuleService):
    MODULE = "stratum_layer"
    ENTITY = "地层记录"
    OPERATION_TERM = "确认分层"
    ACTION_HOLD = None
    LIST_FIELDS = ["所属钻孔", "层序编号", "层底深度", "岩土名称", "颜色描述", "包含物", "记录人", "备注说明"]
    REQUIRED_FIELDS = ["所属钻孔", "层序编号", "层底深度"]
    STATUS_ORDER = ["待划分", "已划分", "已复核", "有争议", "已撤回", "已补报"]
    ACTION_RULES = {"确认分层": "已划分", "提交复核": "已复核", "标记争议": "有争议",
                    "独立复核通过": "已复核"}
    NEGATIVE_ACTIONS: list[str] = []

    def _run_action(self, entry_id: int, action: str, context: dict[str, Any] | None = None):
        # 补报层段的独立复核：写入“独立复核”核定方式并回连原补查单。
        if action == "独立复核通过":
            try:
                row = independent_review_stratum(entry_id, context or {})
            except Exception as exc:  # WorkflowError 等业务错误
                return None, str(exc), {"ok": False}
            return row, f"层段 {row.get('层序编号')} 已通过独立复核", {"data": {"stratum": row}}
        return super()._run_action(entry_id, action, context)

    def supplement_bundle(self, stratum_id: int) -> dict[str, Any]:
        """地层详情上的原补查单：关联施工单、交回记录与已收/未收样品。"""
        return stratum_supplement_bundle(stratum_id)

    def independent_review(self, stratum_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return independent_review_stratum(stratum_id, payload)

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """提交复核前，需要当前钻孔的钻探日志已审阅。"""
        if action != "提交复核":
            return None
        borehole_id = entry.get("所属钻孔", "")
        log_rows = store.rows("drilling_log")
        bh_logs = [r for r in log_rows if r.get("钻孔编号") == borehole_id]
        if not any(r.get("status") == "已审阅" for r in bh_logs):
            return f"cross_constraint_stratum_{borehole_id}_drilling_log_not_reviewed"
        return None

    def _propagate_status_change(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """当标记争议时，联动将所属钻孔标记为异常。"""
        if action == "标记争议":
            borehole_id = entry.get("所属钻孔", "")
            with store.edit("borehole_record"):
                bh_rows = store.rows("borehole_record")
                for bh in bh_rows:
                    if bh.get("钻孔编号") == borehole_id:
                        bh["abnormal"] = True
                        break

    def get_stratum_by_depth_range(
        self, borehole_id: str, top_depth: float, bottom_depth: float
    ) -> list[dict[str, Any]]:
        """按深度范围查询地层（供剖面图编绘和承载力分析使用）。"""
        rows = store.rows(self.MODULE)
        result = []
        for row in rows:
            if row.get("所属钻孔") != borehole_id:
                continue
            try:
                depth = float(str(row.get("层底深度", "0")).replace("m", "").strip())
            except (ValueError, TypeError):
                depth = 0
            if top_depth <= depth <= bottom_depth:
                result.append(row)
        return sorted(result, key=lambda r: float(str(r.get("层底深度", "0")).replace("m", "").strip() or "0"))

    def get_stratum_soil_types(self, borehole_id: str) -> list[str]:
        """获取指定钻孔的岩土名称列表（去重、排序）。"""
        rows = store.rows(self.MODULE)
        types = sorted(
            {r.get("岩土名称", "") for r in rows if r.get("所属钻孔") == borehole_id}
        )
        return [t for t in types if t]
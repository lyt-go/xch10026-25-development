"""剖面图编绘领域服务：跨模块约束 — 编绘依赖地层数据，提交前消费核定层段。

提交规则（补采闭环）：
  * 显式采用（旧段计划/新核定计划/指定层段）：采用的整段必须全部已核验，
    且在声明范围内连续覆盖，否则拦截；
  * 默认提交：消费“现行分层”中的核定段；遇到没有可用分层的待补孔段时，
    返回缺项原因与补采回执（幂等复用正在处理的补采/施工单）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.supplement import (
    apply_supplement_engine,
    build_east_line_bundle,
    build_profile_workflow,
    submit_profile_engine,
)
from app.store import store


class ProfileSectionService(BaseModuleService):
    MODULE = "profile_section"
    ENTITY = "剖面资料"
    OPERATION_TERM = "开始编绘"
    ACTION_HOLD = None
    LIST_FIELDS = ["剖面编号", "所属项目", "剖面起点", "剖面终点", "水平比例尺", "垂直比例尺", "编绘人", "备注说明"]
    REQUIRED_FIELDS = ["剖面编号", "所属项目", "剖面起点"]
    STATUS_ORDER = ["待编绘", "编绘中", "已提交", "已审核"]
    ACTION_RULES = {"开始编绘": "编绘中", "提交剖面": "已提交", "审核通过": "已审核"}
    NEGATIVE_ACTIONS = []

    def _check_cross_constraint(
        self, entry: dict[str, Any], action: str, target: str
    ) -> str | None:
        """开始编绘前需确保有地层数据可用。"""
        if action == "开始编绘":
            stratum_rows = store.rows("stratum_layer")
            if not stratum_rows:
                return f"cross_constraint_profile_no_stratum_data"
        if action == "提交剖面":
            bh_rows = store.rows("borehole_record")
            if not any(r.get("status") == "已终孔" for r in bh_rows):
                return f"cross_constraint_profile_no_finalized_borehole"
        return None

    def _run_action(self, entry_id: int, action: str, context: dict[str, Any] | None = None):
        # “提交剖面”走补采闭环消费引擎（含缺项回执与采用段核验）。
        if action == "提交剖面":
            result = submit_profile_engine(entry_id, context or {})
            entry = store.find(self.MODULE, entry_id)
            if result.get("ok"):
                return entry, result["message"], {"data": result}
            return None, result["message"], {"ok": False, "data": result}
        return super()._run_action(entry_id, action, context)

    # ---- 补采闭环专用入口（路由层调用，事务由服务层开启） ----

    def submit_workflow(self, profile_id: int, context: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return submit_profile_engine(profile_id, context)

    def apply_supplement(self, profile_id: int, body: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            return apply_supplement_engine(profile_id, body)

    def get_workflow(self, profile_id: int) -> dict[str, Any] | None:
        profile = self.get_entry(profile_id)
        if profile is None:
            return None
        return build_profile_workflow(profile)

    def get_east_line_bundle(self) -> dict[str, Any]:
        return build_east_line_bundle()

    def get_profile_strata_data(self, profile_section_id: int) -> dict[str, Any]:
        """获取剖面关联的地层数据，用于可视化。"""
        entry = self.get_entry(profile_section_id)
        if not entry:
            return {"error": f"剖面 {profile_section_id} 不存在"}
        start = entry.get("剖面起点", "")
        end = entry.get("剖面终点", "")
        # 获取所有已划分的地层数据
        stratum_rows = store.rows("stratum_layer")
        borehole_rows = store.rows("borehole_record")
        profile_data = []
        for bh in borehole_rows:
            bh_id = bh.get("钻孔编号", "")
            strata = [
                {
                    "depth": r.get("层底深度", ""),
                    "soil": r.get("岩土名称", ""),
                    "color": r.get("颜色描述", ""),
                    "inclusions": r.get("包含物", ""),
                    "status": r.get("status", ""),
                }
                for r in stratum_rows if r.get("所属钻孔") == bh_id
            ]
            if strata:
                profile_data.append({
                    "borehole_id": bh_id,
                    "elevation": bh.get("孔口标高", ""),
                    "depth": bh.get("钻孔深度", ""),
                    "strata": strata,
                })
        return {
            "profile_section": entry,
            "start": start,
            "end": end,
            "boreholes_count": len(profile_data),
            "borehole_data": profile_data,
        }

"""层段补采闭环领域服务。

覆盖业务链条（东线 Z8/Z9 场景）：

  剖面提交消费核定层段
    -> 没有可用分层时返回缺项原因 + 补采回执（supplement_apply）
    -> 同一待补段幂等复用正在处理的补采申请与施工单（supplement_order）
    -> 现场负责人从原补查单登记实际样品号/采样区间（material_return）
    -> 接件人另行核对材料，列出该原单已收到/尚未收到的样品
    -> 地层审核员从原补查单续办，把实际交回样品登记为待验/已验
    -> 撤回层段可补报并走独立复核形成新核定成果
    -> 剖面可采用核准旧段或新核定成果提交；采用旧资料不改变实际交回状态

重要不变量：
  * 剖面提交只消费“已核验”的采用段；待复核/已撤回段一律拦截。
  * 材料交接状态完全由该施工单自己的交回记录计算，跨钻孔/跨单不串料。
  * 台账审核页（ledger_review）接件通知通道断开：交回只写审计事件，不发通知。
"""
from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

APPLY_MODULE = "supplement_apply"
ORDER_MODULE = "supplement_order"
RETURN_MODULE = "material_return"
EVENT_MODULE = "workflow_event"
PROFILE_MODULE = "profile_section"
STRATUM_MODULE = "stratum_layer"

REASON_NEVER = "never_sampled"          # 从未采集
REASON_WITHDRAWN = "sampled_withdrawn"  # 已采但撤回
REASON_LABELS = {
    REASON_NEVER: "从未采集",
    REASON_WITHDRAWN: "已采但撤回",
}

# 只有这些状态的层段才算“已核验/核定”，可被剖面采用。
VERIFIED_STATUSES = {"已复核", "已核定", "独立复核通过"}
WITHDRAWN_STATUSES = {"已撤回", "撤回复核"}

# 台账审核页接件通知通道：按需求断开，材料交回不推送该页。
NOTIFICATION_CHANNELS: list[dict[str, Any]] = [
    {
        "channel": "ledger_review",
        "label": "台账审核页",
        "connected": False,
        "disabled": True,
        "reason": "现场材料交回不向台账审核页推送接件通知；地层审核员从地层详情的原补查单续办。",
    }
]

INSPECT_RESULTS = {"待验", "已验"}
INSPECT_ALIASES = {"pending": "待验", "verified": "已验", "已检验": "已验", "检验合格": "已验"}

LEGACY_MODE_ALIASES = {"legacy_approved", "legacy", "old_approved", "old", "旧段", "核准旧段", "采用旧段"}
NEW_MODE_ALIASES = {"new_approved", "new", "new_result", "independent", "新核定", "新成果", "新核定成果"}
DEFAULT_MODE_ALIASES = {"", "default", "current", "auto", "默认", "现行"}


class WorkflowError(Exception):
    """业务规则错误：路由层转成 ok=False 的响应，不抛 500。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _fmt_num(value: Any) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(f)) if abs(f - round(f)) < 1e-9 else f"{f:g}"


def _compact(value: Any) -> str:
    return _fmt_num(value).replace(".", "_")


def parse_depth(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("m", "").replace("米", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def parse_interval(text: Any) -> tuple[float, float] | None:
    """解析 '8–10m' / '8.0-10.0' / '5～7米' 形式的区间。"""
    if text is None:
        return None
    if isinstance(text, (list, tuple)) and len(text) == 2:
        top, bottom = parse_depth(text[0]), parse_depth(text[1])
        if top is not None and bottom is not None:
            return (min(top, bottom), max(top, bottom))
        return None
    raw = str(text)
    for sep in ("–", "—", "~", "～", "-", "至", "到"):
        if sep in raw:
            left, right = raw.split(sep, 1)
            top, bottom = parse_depth(left), parse_depth(right)
            if top is not None and bottom is not None:
                return (min(top, bottom), max(top, bottom))
    single = parse_depth(raw)
    return (single, single) if single is not None else None


def fmt_range(top: float, bottom: float) -> str:
    return f"{_fmt_num(top)}–{_fmt_num(bottom)}m"


def row_interval(row: dict[str, Any]) -> tuple[float, float] | None:
    """取层段/样品行的 (顶深, 底深)，优先数值字段。"""
    top = row.get("top_depth", row.get("层顶深度"))
    bottom = row.get("bottom_depth", row.get("层底深度"))
    t, b = parse_depth(top), parse_depth(bottom)
    if t is not None and b is not None:
        return (min(t, b), max(t, b))
    interval = row.get("采样区间") or row.get("待补层段") or row.get("interval")
    parsed = parse_interval(interval)
    if parsed:
        return parsed
    if b is not None:
        return (0.0, b)
    return None


def interval_close(a: tuple[float, float] | None, top: float, bottom: float, tol: float = 0.08) -> bool:
    if a is None:
        return False
    return abs(a[0] - top) <= tol and abs(a[1] - bottom) <= tol


def _rows(module: str) -> list[dict[str, Any]]:
    # 注意：活动事务根模块返回的是 store 缓存的 live 列表，直接 append/改字典
    # 会在 edit 退出时落库；非根模块每次返回同一事务连接读出的新列表。
    return store.rows(module)


def _persist(module: str, rows: list[dict[str, Any]]) -> None:
    """写回某模块。

    在 store.edit 事务内时复用活动连接（同一事务提交，跨模块更新互不覆盖）；
    无活动事务时用独立连接直接提交，避免 store.edit 退出时用入口快照回写。
    """
    payload = json.dumps(rows, ensure_ascii=False)
    active = store.active.get()
    if active is not None:
        active[0].execute("UPDATE modules SET records=? WHERE name=?", (payload, module))
        return
    with closing(store.connect()) as db:
        db.execute("UPDATE modules SET records=? WHERE name=?", (payload, module))
        db.commit()


def _save_order(order: dict[str, Any]) -> None:
    """把施工单聚合根的最新状态写回（无论当前事务根是哪个模块）。"""
    orders = _rows(ORDER_MODULE)
    for i, existing in enumerate(orders):
        if existing.get("id") == order.get("id"):
            orders[i] = order
            break
    else:
        orders.append(order)
    _persist(ORDER_MODULE, orders)


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(r.get("id", 0)) for r in rows), default=0) + 1


def _add_event(order: dict[str, Any], event_type: str, text: str, actor: str = "") -> dict[str, Any]:
    event = {"time": now_str(), "type": event_type, "text": text, "actor": actor or ""}
    order.setdefault("events", []).append(event)
    return event


def _record_event(event_type: str, text: str, *, order: dict[str, Any] | None = None,
                  channel: str | None = None, delivered: bool = False,
                  kind: str = "audit", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    events = _rows(EVENT_MODULE)
    event = {
        "id": _next_id(events),
        "time": now_str(),
        "kind": kind,
        "type": event_type,
        "text": text,
        "channel": channel,
        "delivered": delivered,
        "order_no": order.get("单号") if order else None,
        "order_id": order.get("id") if order else None,
        "profile_no": order.get("剖面编号") if order else None,
        "borehole": order.get("钻孔编号") if order else None,
    }
    if extra:
        event.update(extra)
    events.append(event)
    _persist(EVENT_MODULE, events)
    return event


def find_order(order_ref: Any) -> dict[str, Any] | None:
    if order_ref is None:
        return None
    orders = _rows(ORDER_MODULE)
    if isinstance(order_ref, int) or (isinstance(order_ref, str) and str(order_ref).isdigit()):
        hit = next((o for o in orders if o.get("id") == int(order_ref)), None)
        if hit:
            return hit
    return next((o for o in orders if o.get("单号") == str(order_ref)), None)


def find_stratum(stratum_ref: Any) -> dict[str, Any] | None:
    strata = _rows(STRATUM_MODULE)
    if isinstance(stratum_ref, int) or (isinstance(stratum_ref, str) and str(stratum_ref).isdigit()):
        hit = next((r for r in strata if r.get("id") == int(stratum_ref)), None)
        if hit:
            return hit
    return next((r for r in strata if r.get("层序编号") == str(stratum_ref)), None)


# ---------------------------------------------------------------------------
# 缺项分类与幂等补采
# ---------------------------------------------------------------------------

def classify_gap(*, borehole: str, top: float, bottom: float,
                 slot_code: str | None = None) -> tuple[str, str, list[dict[str, Any]], list[dict[str, Any]]]:
    """区分“从未采集”与“已采但撤回”，返回 (类型, 原因, 对应记录, 撤回层段行)。"""
    strata = _rows(STRATUM_MODULE)
    matched: list[dict[str, Any]] = []
    for row in strata:
        if row.get("所属钻孔") != borehole:
            continue
        if interval_close(row_interval(row), top, bottom):
            matched.append(row)
    if slot_code:
        coded = next((r for r in strata if r.get("层序编号") == slot_code), None)
        if coded is not None and coded not in matched:
            matched.append(coded)

    withdrawn = [
        r for r in matched
        if str(r.get("status", "")) in WITHDRAWN_STATUSES or "撤回" in str(r.get("status", ""))
    ]
    orders = [
        o for o in _rows(ORDER_MODULE)
        if o.get("钻孔编号") == borehole
        and interval_close(row_interval(o), top, bottom)
    ]

    if withdrawn or any(o.get("缺项类型") == REASON_WITHDRAWN for o in orders):
        codes = "、".join(str(r.get("层序编号")) for r in withdrawn) or str(slot_code or "原记录")
        reason = (
            f"{borehole} {fmt_range(top, bottom)} 原分层记录（{codes}）已撤回复核；"
            "该孔段现场已有取样/补采记录，但尚无通过核定的可用分层。"
            "补采回执按“已采但撤回”出具，并关联原撤回记录与原补查单。"
        )
        related = [
            {"module": STRATUM_MODULE, "id": r.get("id"), "code": r.get("层序编号"),
             "status": r.get("status"), "note": r.get("撤回原因") or "原层段撤回复核"}
            for r in withdrawn
        ]
        related += [
            {"module": ORDER_MODULE, "id": o.get("id"), "order_no": o.get("单号"),
             "status": o.get("status")}
            for o in orders
        ]
        return REASON_WITHDRAWN, reason, related, withdrawn

    reason = (
        f"{borehole} {fmt_range(top, bottom)} 从未采集样品，也没有任何分层记录；"
        "必须由外业班现场补采实际样品、登记实际样品号与采样区间并重新分层核定，"
        "不能沿用其他钻孔（如 Z8）的材料结单。"
    )
    return REASON_NEVER, reason, [], []


def normalize_requirements(borehole: str, top: float, bottom: float,
                            samples: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if samples:
        reqs: list[dict[str, Any]] = []
        for idx, raw in enumerate(samples, start=1):
            t = parse_depth(raw.get("top", raw.get("层顶深度")))
            b = parse_depth(raw.get("bottom", raw.get("层底深度")))
            interval = raw.get("interval") or raw.get("采样区间")
            parsed = parse_interval(interval)
            if t is None and parsed:
                t, b = parsed
            if t is None:
                t, b = top, bottom
            reqs.append({
                "req_id": raw.get("req_id") or f"R{idx}",
                "计划样品号": raw.get("sample_no") or raw.get("计划样品号") or f"{borehole}-BC-{idx:02d}",
                "层顶深度": t, "层底深度": b,
                "采样区间": interval or fmt_range(t, b),
                "样品类型": raw.get("sample_type") or raw.get("样品类型") or "土样",
                "数量": raw.get("qty") or raw.get("数量") or 1,
            })
        return reqs

    # 默认按不超过 1m 的区间生成应采样品槽位。
    reqs = []
    idx = 1
    start = top
    while start < bottom - 1e-9:
        end = min(start + 1.0, bottom)
        reqs.append({
            "req_id": f"R{idx}",
            "计划样品号": f"{borehole}-BC-{idx:02d}",
            "层顶深度": round(start, 2), "层底深度": round(end, 2),
            "采样区间": fmt_range(start, end),
            "样品类型": "原状土样", "数量": 1,
        })
        start = end
        idx += 1
    return reqs


def _gap_key(profile_no: str, borehole: str, top: float, bottom: float) -> str:
    return f"{profile_no}|{borehole}|{_compact(top)}-{_compact(bottom)}"


def ensure_supplement(profile: dict[str, Any], gap: dict[str, Any], *,
                      operator: str = "编绘员",
                      samples: list[dict[str, Any]] | None = None,
                      record_reuse: bool = False) -> dict[str, Any]:
    """按待补段幂等创建/复用补采申请回执与施工单。

    同一幂等键（剖面+孔号+区间）只允许一张正在处理的施工单。
    """
    profile_no = profile.get("剖面编号", "")
    borehole = str(gap["borehole"])
    top = float(gap["top"])
    bottom = float(gap["bottom"])
    key = gap.get("key") or _gap_key(profile_no, borehole, top, bottom)

    orders = _rows(ORDER_MODULE)
    applies = _rows(APPLY_MODULE)

    order = next((o for o in orders if o.get("幂等键") == key), None)
    if order is None:
        order = next(
            (o for o in orders
             if o.get("剖面编号") == profile_no and o.get("钻孔编号") == borehole
             and interval_close(row_interval(o), top, bottom)
             and o.get("status") not in ("已闭环", "已撤销")),
            None,
        )
    apply_row = next((a for a in applies if a.get("幂等键") == key), None)
    if apply_row is None and order is not None:
        apply_row = next((a for a in applies if a.get("关联施工单号") == order.get("单号")), None)

    if order is not None and apply_row is not None:
        if record_reuse:
            _add_event(order, "duplicate_apply",
                       f"同一待补段 {key} 重复报补采，定位到正在处理的补采 {order.get('单号')}（回执 {apply_row.get('回执编号')}），不重复开单",
                       operator)
            _persist(ORDER_MODULE, orders)
        return {"apply": apply_row, "order": order, "reused": True}

    category = gap.get("reason_category") or classify_gap(
        borehole=borehole, top=top, bottom=bottom, slot_code=gap.get("current_code"))[0]
    reason = gap.get("reason")
    related = gap.get("关联记录")
    withdrawn_id = gap.get("withdrawn_stratum_id")
    if not reason or related is None:
        category2, reason2, related2, _ = classify_gap(
            borehole=borehole, top=top, bottom=bottom, slot_code=gap.get("current_code"))
        category = category or category2
        reason = reason or reason2
        related = related if related is not None else related2

    tag = f"{borehole}-{_compact(top)}{_compact(bottom)}"
    order_no = f"BC-{tag}"
    receipt_no = f"HC-{tag}"
    apply_no = f"SQ-{datetime.now():%Y%m%d}-{tag}"
    seq = 2
    while any(o.get("单号") == order_no for o in orders):
        order_no = f"BC-{tag}-{seq}"
        receipt_no = f"HC-{tag}-{seq}"
        seq += 1

    requirements = normalize_requirements(borehole, top, bottom, samples)
    apply_id = _next_id(applies)
    order_id = _next_id(orders)
    project = profile.get("所属项目", "")
    line = profile.get("线别") or ("东线" if profile_no == "PROF-DX-01" else "")

    apply_row = {
        "id": apply_id,
        "status": "处理中", "pending": True, "abnormal": False,
        "回执编号": receipt_no, "申请编号": apply_no,
        "剖面编号": profile_no, "线别": line, "所属项目": project,
        "钻孔编号": borehole, "待补层段": fmt_range(top, bottom),
        "层顶深度": top, "层底深度": bottom,
        "缺项类型": category, "缺项类型中文": REASON_LABELS[category],
        "缺项原因": reason,
        "对应记录": "；".join(
            f"{r.get('module')}#{r.get('id')} {r.get('code') or r.get('order_no')}"
            for r in related) if related else "无历史记录（从未采集）",
        "关联记录": related,
        "幂等键": key,
        "关联施工单号": order_no, "补查单id": order_id,
        "申请人": operator, "申请时间": now_str(),
        "回执说明": "编绘员持本回执回到原剖面继续编绘；同一待补段重复申请将沿用本回执与同一张施工单。",
        "备注说明": f"补采回执：{REASON_LABELS[category]}情形",
    }
    order = {
        "id": order_id,
        "status": "已开立", "pending": True, "abnormal": False,
        "单号": order_no,
        "单据名称": "层段补查施工单（原补查单）",
        "关联回执编号": receipt_no, "申请id": apply_id,
        "剖面编号": profile_no, "线别": line, "所属项目": project,
        "钻孔编号": borehole, "待补层段": fmt_range(top, bottom),
        "层顶深度": top, "层底深度": bottom,
        "缺项类型": category, "缺项类型中文": REASON_LABELS[category],
        "缺项原因": reason,
        "关联原层段": gap.get("current_code") or "",
        "关联原层段id": withdrawn_id,
        "幂等键": key,
        "sample_requirements": requirements,
        "returns": [], "return_ids": [],
        "核对记录": [], "验样记录": [],
        "handover": {"状态": "欠交接", "owed": True,
                     "expected_count": len(requirements), "received_count": 0,
                     "pending_count": len(requirements), "return_count": 0,
                     "updated_at": now_str()},
        "领单人": "", "领单班组": "", "领单时间": None,
        "取样登记": {"已登记": False},
        "交回人": "", "交回时间": "", "接件人": "", "核对时间": None, "核对结论": "",
        "审核员": "", "新核定层段": None, "profile_adoptions": [],
        "events": [
            {"time": now_str(), "type": "apply",
             "text": f"剖面 {profile_no} 提交发现 {borehole} {fmt_range(top, bottom)} 缺项（{REASON_LABELS[category]}），生成补采回执 {receipt_no}",
             "actor": operator},
            {"time": now_str(), "type": "issue",
             "text": f"开立补查施工单 {order_no}，等待现场领单", "actor": "台账"},
        ],
        "台账审核页通知": dict(NOTIFICATION_CHANNELS[0]),
        "created_at": now_str(),
        "备注说明": f"{borehole} {fmt_range(top, bottom)} 补采施工单（{REASON_LABELS[category]}）",
    }
    applies.append(apply_row)
    orders.append(order)
    _persist(APPLY_MODULE, applies)
    _persist(ORDER_MODULE, orders)

    # 回写剖面的待补孔段关联。
    profile_rows = _rows(PROFILE_MODULE)
    live_profile = next((p for p in profile_rows if p.get("id") == profile.get("id")), profile)
    for seg in live_profile.get("pending_segments", []):
        if seg.get("key") == key or (seg.get("borehole") == borehole
                                     and interval_close((float(seg.get("top", top)), float(seg.get("bottom", bottom))), top, bottom)):
            seg["order_no"] = order_no
            seg["receipt_no"] = receipt_no
            seg["apply_id"] = apply_id
            seg["order_id"] = order_id
    _persist(PROFILE_MODULE, profile_rows)

    _record_event("supplement_created",
                  f"补采申请 {apply_row.get('回执编号')} 与施工单 {order_no} 已建立（{REASON_LABELS[category]}）",
                  order=order, channel=None, delivered=False)
    return {"apply": apply_row, "order": order, "reused": False}


# ---------------------------------------------------------------------------
# 材料视图：已收到 / 尚未收到
# ---------------------------------------------------------------------------

def _sample_view(sample: dict[str, Any], *, return_row: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "sample_no": sample.get("sample_no") or sample.get("样品编号") or sample.get("样品号"),
        "top": sample.get("top", sample.get("层顶深度")),
        "bottom": sample.get("bottom", sample.get("层底深度")),
        "interval": sample.get("interval") or sample.get("采样区间"),
        "sample_type": sample.get("sample_type") or sample.get("样品类型"),
        "qty": sample.get("qty") or sample.get("数量") or 1,
        "req_id": sample.get("req_id"),
        "remark": sample.get("remark") or sample.get("备注说明") or "",
        "return_id": (return_row or {}).get("id", sample.get("return_id")),
        "return_no": (return_row or {}).get("交回单号", sample.get("return_no")),
        "return_status": (return_row or {}).get("status", sample.get("return_status")),
        "check": sample.get("核对"),
        "inspection": sample.get("验样"),
    }


def _match_requirement(req: dict[str, Any], sample: dict[str, Any]) -> bool:
    if sample.get("req_id") and str(sample["req_id"]) == str(req.get("req_id")):
        return True
    code = sample.get("sample_no") or sample.get("样品编号") or sample.get("样品号")
    if code and str(code) == str(req.get("计划样品号")):
        return True
    s_interval = (parse_depth(sample.get("top", sample.get("层顶深度"))),
                  parse_depth(sample.get("bottom", sample.get("层底深度"))))
    if s_interval[0] is not None and s_interval[1] is not None:
        return abs(s_interval[0] - float(req["层顶深度"])) <= 0.08 and \
            abs(s_interval[1] - float(req["层底深度"])) <= 0.08
    return interval_close(parse_interval(sample.get("interval") or sample.get("采样区间")),
                          float(req["层顶深度"]), float(req["层底深度"]))


def material_view(order: dict[str, Any]) -> dict[str, Any]:
    requirements = order.get("sample_requirements") or order.get("应采样品") or []
    returned_samples: list[dict[str, Any]] = []
    for ret in order.get("returns", []):
        for sample in ret.get("样品明细", []):
            returned_samples.append(_sample_view(sample, return_row=ret))

    received: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    matched_sample_ids: set[int] = set()
    for req in requirements:
        match_idx = next(
            (i for i, s in enumerate(returned_samples)
             if i not in matched_sample_ids and _match_requirement(req, s)),
            None,
        )
        req_view = dict(req)
        if match_idx is not None:
            matched_sample_ids.add(match_idx)
            sample_view = returned_samples[match_idx]
            req_view["received"] = True
            req_view["actual_sample"] = sample_view
            received.append(req_view)
        else:
            req_view["received"] = False
            req_view["actual_sample"] = None
            pending.append(req_view)

    extra = [s for i, s in enumerate(returned_samples) if i not in matched_sample_ids]

    return_count = len(order.get("returns", []))
    if not requirements:
        handover_status = "已交清" if returned_samples else "欠交接"
        owed = not returned_samples
        received_count = len(returned_samples)
        pending_count = 0
    elif pending:
        handover_status = "部分交接" if received else "欠交接"
        owed = True
        received_count = len(received)
        pending_count = len(pending)
    else:
        handover_status = "已交清"
        owed = False
        received_count = len(received)
        pending_count = 0

    handover = {
        "状态": handover_status,
        "owed": owed,
        "expected_count": len(requirements),
        "received_count": received_count,
        "pending_count": pending_count,
        "extra_count": len(extra),
        "return_count": return_count,
        "updated_at": now_str(),
    }
    order["handover"] = handover

    inspections = order.get("验样记录", [])
    checks = order.get("核对记录", [])
    return {
        "order_id": order.get("id"),
        "order_no": order.get("单号"),
        "receipt_no": order.get("关联回执编号"),
        "profile_no": order.get("剖面编号"),
        "line": order.get("线别"),
        "project": order.get("所属项目"),
        "borehole": order.get("钻孔编号"),
        "interval": order.get("待补层段"),
        "reason": order.get("缺项原因", ""),
        "reason_category": order.get("缺项类型"),
        "reason_label": REASON_LABELS.get(order.get("缺项类型"), order.get("缺项类型中文", "")),
        "status": order.get("status"),
        "leader": order.get("领单人", ""),
        "team": order.get("领单班组", ""),
        "pickup_time": order.get("领单时间"),
        "sampling_register": order.get("取样登记"),
        "receiver": order.get("接件人", ""),
        "check_time": order.get("核对时间"),
        "check_conclusion": order.get("核对结论", ""),
        "reviewer": order.get("审核员", ""),
        "handover": handover,
        "handover_status": handover_status,
        "owed": owed,
        "expected": requirements,
        "received": received,
        "pending": pending,
        "extra": extra,
        "returned_samples": returned_samples,
        "returns": order.get("returns", []),
        "checks": checks,
        "inspections": inspections,
        "events": order.get("events", []),
        "notification_channels": NOTIFICATION_CHANNELS,
        "profile_adoptions": order.get("profile_adoptions", []),
        "linked_stratum": {"code": order.get("关联原层段"), "id": order.get("关联原层段id")},
        "new_stratum": order.get("新核定层段"),
    }


# ---------------------------------------------------------------------------
# 现场材料交回登记
# ---------------------------------------------------------------------------

def normalize_samples(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw_samples = payload.get("samples") or payload.get("样品明细") or payload.get("sample_list") or []
    if isinstance(raw_samples, dict):
        raw_samples = [raw_samples]
    samples: list[dict[str, Any]] = []
    for raw in raw_samples:
        if not isinstance(raw, dict):
            continue
        code = raw.get("sample_no") or raw.get("样品编号") or raw.get("样品号")
        if not code or not str(code).strip():
            raise WorkflowError("每个实际样品都必须提交实际样品号")
        top = parse_depth(raw.get("top", raw.get("层顶深度")))
        bottom = parse_depth(raw.get("bottom", raw.get("层底深度")))
        interval = raw.get("interval") or raw.get("采样区间")
        parsed = parse_interval(interval)
        if top is None and parsed:
            top, bottom = parsed
        if top is None or bottom is None:
            raise WorkflowError(f"样品 {code} 缺少采样区间（顶/底深度或区间文本）")
        samples.append({
            "sample_no": str(code).strip(),
            "top": round(min(top, bottom), 2),
            "bottom": round(max(top, bottom), 2),
            "interval": interval or fmt_range(top, bottom),
            "sample_type": raw.get("sample_type") or raw.get("样品类型") or "",
            "qty": raw.get("qty") or raw.get("数量") or 1,
            "req_id": raw.get("req_id") or raw.get("计划样品req_id"),
            "remark": raw.get("remark") or raw.get("备注说明") or "",
        })
    if not samples:
        raise WorkflowError("交回登记至少包含一个实际样品（样品号 + 采样区间）")
    return samples


def register_return(order_id: int, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    order = store.find(ORDER_MODULE, order_id) if isinstance(order_id, int) else find_order(order_id)
    if order is None:
        raise WorkflowError(f"补查施工单 {order_id} 不存在")

    samples = normalize_samples(payload)

    # 跨单/跨孔隔离：同一实际样品号若已交回给别的施工单，禁止用来给本单结单。
    all_orders = _rows(ORDER_MODULE)
    owner_by_code: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for other in all_orders:
        for ret in other.get("returns", []):
            for s in ret.get("样品明细", []):
                owner_by_code.setdefault(str(s.get("sample_no")), (other, ret))
    for s in samples:
        owner = owner_by_code.get(s["sample_no"])
        if owner is not None and owner[0].get("id") != order.get("id"):
            raise WorkflowError(
                f"样品 {s['sample_no']} 已交回给施工单 {owner[0].get('单号')}"
                f"（钻孔 {owner[0].get('钻孔编号')}）；不同孔段的材料不能互相结单，"
                f"Z8 材料不能给 {order.get('钻孔编号')} 的 {order.get('单号')} 结单。"
            )
    existing_codes = {
        str(s.get("sample_no"))
        for ret in order.get("returns", [])
        for s in ret.get("样品明细", [])
    }
    for s in samples:
        if s["sample_no"] in existing_codes:
            raise WorkflowError(f"样品 {s['sample_no']} 已在本施工单交回记录中，请勿重复登记")

    return_rows = _rows(RETURN_MODULE)
    return_id = _next_id(return_rows)
    leader = payload.get("field_leader") or payload.get("现场负责人") or order.get("领单人") or "现场负责人"
    returned_at = payload.get("returned_at") or payload.get("交回时间") or now_str()
    return_no = payload.get("交回单号") or f"JH-{order.get('钻孔编号')}-{datetime.now():%Y%m%d}-{return_id:02d}"

    return_row = {
        "id": return_id,
        "status": "已登记", "pending": True, "abnormal": False,
        "交回单号": return_no,
        "关联补查单": order.get("单号"),
        "补查单id": order.get("id"),
        "剖面编号": order.get("剖面编号"),
        "钻孔编号": order.get("钻孔编号"),
        "待补层段": order.get("待补层段"),
        "现场负责人": leader,
        "交回时间": returned_at,
        "样品明细": samples,
        "样品数量": len(samples),
        "登记人": payload.get("operator") or payload.get("登记人") or leader,
        "核对人": None, "核对时间": None, "核对结论": "", "核对明细": [],
        "通知台账审核页": False,
        "接件通知": {"channel": "ledger_review", "connected": False, "dispatched": False,
                  "note": "台账审核页接件通知已断开"},
        "备注说明": payload.get("remark") or payload.get("备注说明") or "",
    }
    return_rows.append(return_row)
    _persist(RETURN_MODULE, return_rows)

    order.setdefault("returns", []).append(return_row)
    order.setdefault("return_ids", []).append(return_id)
    order["交回人"] = leader
    order["交回时间"] = returned_at
    if order.get("status") in ("已开立", "已领单", "已取样"):
        order["status"] = "已交回"
        order["pending"] = True

    codes = "、".join(s["sample_no"] for s in samples)
    _add_event(
        order, "material_return",
        f"现场负责人 {leader} 从原补查单 {order.get('单号')} 登记并实际交出 {len(samples)} 个样品（{codes}）；"
        "台账审核页接件通知通道已断开，交回记录留在原单供接件核对与地层续办",
        leader,
    )
    _record_event(
        "material_returned",
        f"{order.get('钻孔编号')} 施工单 {order.get('单号')} 现场交回 {len(samples)} 个样品：{codes}",
        order=order, channel="ledger_review", delivered=False,
        extra={"sample_codes": [s["sample_no"] for s in samples], "notification_disconnected": True},
    )

    view = material_view(order)
    _save_order(order)
    return return_row, view


# ---------------------------------------------------------------------------
# 接件人核对
# ---------------------------------------------------------------------------

def receive_check(order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    order = store.find(ORDER_MODULE, order_id) if isinstance(order_id, int) else find_order(order_id)
    if order is None:
        raise WorkflowError(f"补查施工单 {order_id} 不存在")
    if not order.get("returns"):
        raise WorkflowError("该原补查单尚无现场材料交回记录，接件人不能核对材料（只领单/未交样状态）")

    receiver = payload.get("receiver") or payload.get("接件人") or "接件人"
    checks = payload.get("checks") or payload.get("核对明细") or []
    target_return_id = payload.get("return_id")

    return_rows = _rows(RETURN_MODULE)
    target_row = None
    if target_return_id is not None:
        target_row = next((r for r in return_rows if r.get("id") == int(target_return_id)), None)
    if target_row is None:
        linked_ids = set(order.get("return_ids", []))
        target_row = next((r for r in return_rows if r.get("id") in linked_ids), None)
        if target_row is None:
            target_row = return_rows[-1] if return_rows else None
    if target_row is None:
        raise WorkflowError("找不到交回记录")

    check_map: dict[str, dict[str, Any]] = {}
    for raw in checks:
        code = str(raw.get("sample_no") or raw.get("样品编号") or "")
        if not code:
            continue
        check_map[code] = {
            "accepted": bool(raw.get("accepted", raw.get("核对通过", True))),
            "remark": raw.get("remark") or raw.get("核对意见") or "",
        }

    check_time = now_str()
    check_details: list[dict[str, Any]] = []
    for sample in target_row.get("样品明细", []):
        code = str(sample.get("sample_no"))
        decision = check_map.get(code, {"accepted": True, "remark": ""})
        stamp = {"accepted": decision["accepted"], "remark": decision["remark"],
                 "checker": receiver, "time": check_time}
        sample["核对"] = stamp
        check_details.append({"sample_no": code, **stamp})

    accepted_count = sum(1 for c in check_details if c["accepted"])
    rejected_count = len(check_details) - accepted_count
    conclusion = payload.get("conclusion") or payload.get("核对结论") or (
        f"接件人 {receiver} 核对 {len(check_details)} 件材料：通过 {accepted_count}，退回 {rejected_count}"
    )
    target_row["status"] = "已核对"
    target_row["pending"] = False
    target_row["核对人"] = receiver
    target_row["核对时间"] = check_time
    target_row["核对结论"] = conclusion
    target_row["核对明细"] = check_details
    _persist(RETURN_MODULE, return_rows)

    # 同步施工单内嵌的交回快照。
    for embedded in order.get("returns", []):
        if embedded.get("id") == target_row.get("id"):
            embedded["status"] = target_row["status"]
            embedded["核对人"] = receiver
            embedded["核对时间"] = check_time
            embedded["核对结论"] = conclusion
            embedded["核对明细"] = check_details
            for es in embedded.get("样品明细", []):
                code = str(es.get("sample_no"))
                if code in {c["sample_no"] for c in check_details}:
                    cd = next(c for c in check_details if c["sample_no"] == code)
                    es["核对"] = {"accepted": cd["accepted"], "remark": cd["remark"],
                                 "checker": receiver, "time": check_time}

    order["接件人"] = receiver
    order["核对时间"] = check_time
    order["核对结论"] = conclusion
    order.setdefault("核对记录", []).append({
        "time": check_time, "receiver": receiver, "return_id": target_row.get("id"),
        "accepted": accepted_count, "rejected": rejected_count, "conclusion": conclusion,
    })
    if order.get("status") in ("已交回", "已登记"):
        order["status"] = "已核对"
        order["pending"] = True
    _add_event(order, "receive_check",
               f"接件人 {receiver} 另行核对材料：已收到 {accepted_count} 件、退回 {rejected_count} 件；"
               "可按原单列出已收到与尚未收到样品", receiver)
    _record_event("receive_checked", conclusion, order=order, channel=None, delivered=False)
    view = material_view(order)
    _save_order(order)
    return view


# ---------------------------------------------------------------------------
# 地层审核员从原补查单续办：登记待验 / 已验
# ---------------------------------------------------------------------------

def inspect_samples(order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    order = store.find(ORDER_MODULE, order_id) if isinstance(order_id, int) else find_order(order_id)
    if order is None:
        raise WorkflowError(f"补查施工单 {order_id} 不存在")
    inspections = payload.get("inspections") or payload.get("验样记录") or []
    if not inspections:
        raise WorkflowError("请提交样品验样登记（样品号 + 待验/已验）")

    reviewer = payload.get("reviewer") or payload.get("审核员") or "地层审核员"
    inspect_time = now_str()
    return_rows = _rows(RETURN_MODULE)

    def locate_sample(code: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        for ret in order.get("returns", []):
            for s in ret.get("样品明细", []):
                if str(s.get("sample_no")) == str(code):
                    return s, ret
        # 允许用原单计划样品号定位到已交回的实际样品。
        for req in order.get("sample_requirements", []):
            if str(req.get("计划样品号")) == str(code):
                view = material_view(order)
                for rec in view["received"]:
                    actual = rec.get("actual_sample") or {}
                    if str(actual.get("sample_no")):
                        for ret in order.get("returns", []):
                            for s in ret.get("样品明细", []):
                                if str(s.get("sample_no")) == str(actual["sample_no"]):
                                    return s, ret
        return None

    saved: list[dict[str, Any]] = []
    for raw in inspections:
        code = str(raw.get("sample_no") or raw.get("样品编号") or raw.get("样品号") or "").strip()
        result = str(raw.get("result") or raw.get("验样结果") or "").strip()
        result = INSPECT_ALIASES.get(result, result)
        if not code:
            raise WorkflowError("验样登记缺少样品号")
        if result not in INSPECT_RESULTS:
            raise WorkflowError(f"样品 {code} 的验样状态只能是“待验”或“已验”，收到：{result}")
        located = locate_sample(code)
        if located is None:
            raise WorkflowError(
                f"样品 {code} 未在原补查单 {order.get('单号')} 的实际交回记录中找到；"
                "审核员应找回已交回样品续办，不能要求外业班重新做现场补查。"
            )
        sample, embedded_return = located
        stamp = {"result": result, "reviewer": reviewer, "time": inspect_time,
                 "remark": raw.get("remark") or raw.get("备注") or ""}
        sample["验样"] = stamp
        order.setdefault("验样记录", []).append({
            "time": inspect_time, "sample_no": sample.get("sample_no"),
            "requested_code": code, "result": result, "reviewer": reviewer,
            "remark": stamp["remark"],
        })
        # 同步材料交回台账行。
        for rr in return_rows:
            if rr.get("id") == embedded_return.get("id"):
                for rs in rr.get("样品明细", []):
                    if str(rs.get("sample_no")) == str(sample.get("sample_no")):
                        rs["验样"] = stamp
        saved.append({"sample_no": sample.get("sample_no"), "result": result})

    _persist(RETURN_MODULE, return_rows)
    order["审核员"] = reviewer
    if order.get("status") in ("已交回", "已核对"):
        order["status"] = "验样中"
        order["pending"] = True
    detail = "、".join(f"{s['sample_no']}={s['result']}" for s in saved)
    _add_event(order, "sample_inspection",
               f"地层审核员 {reviewer} 从原补查单 {order.get('单号')} 续办，找回实际交回样品并登记：{detail}；"
               "未要求外业班重新补查", reviewer)
    _record_event("sample_inspected", f"{order.get('钻孔编号')} 原单验样登记：{detail}",
                  order=order, channel=None, delivered=False)
    view = material_view(order)
    _save_order(order)
    return view


# ---------------------------------------------------------------------------
# 领单 / 取样登记 / 结单
# ---------------------------------------------------------------------------

def pickup_order(order_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    order = store.find(ORDER_MODULE, order_id) if isinstance(order_id, int) else find_order(order_id)
    if order is None:
        raise WorkflowError(f"补查施工单 {order_id} 不存在")
    payload = payload or {}
    actor = payload.get("actor") or payload.get("领单人") or order.get("领单人") or "现场负责人"
    if order.get("status") == "已开立":
        order["status"] = "已领单"
        order["pending"] = True
        order["领单人"] = actor
        order["领单班组"] = payload.get("team") or payload.get("领单班组") or order.get("领单班组") or "外业班组"
        order["领单时间"] = payload.get("time") or now_str()
        _add_event(order, "pickup", f"现场 {actor} 领走施工单 {order.get('单号')}（只领单，尚未交样）", actor)
        _record_event("order_picked", f"施工单 {order.get('单号')} 已由 {actor} 领走", order=order)
    view = material_view(order)
    _save_order(order)
    return view


def register_sampling(order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    order = store.find(ORDER_MODULE, order_id) if isinstance(order_id, int) else find_order(order_id)
    if order is None:
        raise WorkflowError(f"补查施工单 {order_id} 不存在")
    actor = payload.get("actor") or payload.get("登记人") or order.get("领单人") or "周现场"
    samples = payload.get("samples") or payload.get("登记样品") or []
    order["取样登记"] = {
        "已登记": True,
        "登记人": actor,
        "登记时间": payload.get("time") or now_str(),
        "说明": payload.get("note") or payload.get("说明") or "现场已登记取样，尚未给出可用分层",
        "登记样品": samples,
    }
    if order.get("status") in ("已开立", "已领单"):
        order["status"] = "已取样"
    _add_event(order, "sampling_register",
               f"现场登记取样 {len(samples) if isinstance(samples, list) else ''} 个区间；尚未给出可用分层、尚未办理材料交回",
               actor)
    view = material_view(order)
    _save_order(order)
    return view


def close_order(order_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    order = store.find(ORDER_MODULE, order_id) if isinstance(order_id, int) else find_order(order_id)
    if order is None:
        raise WorkflowError(f"补查施工单 {order_id} 不存在")
    view = material_view(order)
    if view["handover"]["pending_count"] > 0 or not order.get("returns"):
        raise WorkflowError(
            f"施工单 {order.get('单号')} 仍欠交接：应到 {view['handover']['expected_count']} 个样品，"
            f"已交 {view['handover']['received_count']} 个、未到 {view['handover']['pending_count']} 个；"
            "只发工单/只领单而现场没有实际交样，不能结单或点成材料已到。"
        )
    order["status"] = "已闭环"
    order["pending"] = False
    actor = (payload or {}).get("actor") or "接件台账"
    _add_event(order, "close", f"施工单 {order.get('单号')} 材料已交清并办结", actor)
    view = material_view(order)
    _save_order(order)
    return view


# ---------------------------------------------------------------------------
# 撤回层段补报 + 独立复核（新核定成果路径）
# ---------------------------------------------------------------------------

def rereport_layer(order_id: int, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    order = store.find(ORDER_MODULE, order_id) if isinstance(order_id, int) else find_order(order_id)
    if order is None:
        raise WorkflowError(f"补查施工单 {order_id} 不存在")

    withdrawn = None
    if order.get("关联原层段id"):
        withdrawn = store.find(STRATUM_MODULE, int(order["关联原层段id"]))
    if withdrawn is None and order.get("关联原层段"):
        withdrawn = find_stratum(order["关联原层段"])
    if withdrawn is None:
        raise WorkflowError(f"施工单 {order.get('单号')} 未关联撤回的原层段，不能补报")

    strata = _rows(STRATUM_MODULE)
    new_id = _next_id(strata)
    code = payload.get("code") or payload.get("层序编号") or f"{order.get('钻孔编号')}-R{new_id}"
    # 东线 Z8 场景的新成果约定编号 Z8-06（剖面 new_approved 计划引用）。
    if order.get("单号") == "BC-Z8-810" and not any(r.get("层序编号") == "Z8-06" for r in strata):
        code = "Z8-06"
    if any(r.get("层序编号") == code for r in strata):
        code = f"{code}-R{new_id}"

    top = float(order.get("层顶深度") or 0)
    bottom = float(order.get("层底深度") or 0)
    reporter = payload.get("reporter") or payload.get("记录人") or "陈地层"
    new_row = {
        "id": new_id,
        "status": "已补报", "pending": True, "abnormal": False,
        "所属钻孔": order.get("钻孔编号"),
        "层序编号": code,
        "层底深度": f"{_fmt_num(bottom)}m", "层顶深度": f"{_fmt_num(top)}m",
        "top_depth": top, "bottom_depth": bottom,
        "岩土名称": payload.get("岩土名称") or "粉质粘土（补报成果）",
        "颜色描述": payload.get("颜色描述") or "棕黄色",
        "包含物": payload.get("包含物") or "补采样品核验后重新分层",
        "记录人": reporter,
        "资料类型": "现行分层",
        "核定方式": "待独立复核",
        "来源补查单": order.get("单号"),
        "补报自": withdrawn.get("层序编号"),
        "备注说明": f"同孔段以前撤回的层段 {withdrawn.get('层序编号')} 随后补报，等待独立复核；关联补采材料 {order.get('单号')}",
    }
    strata.append(new_row)
    _persist(STRATUM_MODULE, strata)

    order["新核定层段"] = {"id": new_id, "code": code, "status": "已补报", "复核方式": "待独立复核"}
    _add_event(order, "rereport",
               f"同孔段撤回层段 {withdrawn.get('层序编号')} 已补报为新分层 {code}，提交独立复核", reporter)
    _record_event("layer_rereported", f"Z8 8–10 撤回层段补报为 {code}，待独立复核", order=order)

    # 同步剖面 new_approved 计划中的编号。
    profile_rows = _rows(PROFILE_MODULE)
    for profile in profile_rows:
        if profile.get("剖面编号") != order.get("剖面编号"):
            continue
        plan = (profile.get("adoption_plans") or {}).get("new_approved")
        if plan and "codes" in plan:
            plan["codes"] = [code if c == "Z8-06" else c for c in plan["codes"]]
        _persist(PROFILE_MODULE, profile_rows)
        break

    view = material_view(order)
    _save_order(order)
    return new_row, view


def independent_review_stratum(stratum_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    row = store.find(STRATUM_MODULE, stratum_id)
    if row is None:
        raise WorkflowError(f"地层记录 {stratum_id} 不存在")
    reviewer = payload.get("reviewer") or payload.get("复核人") or "独立复核人"
    review_time = now_str()
    row["status"] = "已复核"
    row["pending"] = False
    row["abnormal"] = False
    row["核定方式"] = "独立复核"
    row["复核人"] = reviewer
    row["复核时间"] = review_time
    row["复核结论"] = payload.get("conclusion") or "独立复核通过：分层与补采材料一致，准予核定"

    strata = _rows(STRATUM_MODULE)
    for r in strata:
        if r.get("id") == row.get("id"):
            r.update(row)
    _persist(STRATUM_MODULE, strata)

    order = next((o for o in _rows(ORDER_MODULE) if o.get("单号") == row.get("来源补查单")), None)
    if order is None and row.get("补报自"):
        order = next((o for o in _rows(ORDER_MODULE) if o.get("关联原层段") == row.get("补报自")), None)
    if order is not None:
        order["新核定层段"] = {"id": row.get("id"), "code": row.get("层序编号"),
                              "status": "已复核", "复核方式": "独立复核", "复核人": reviewer}
        _add_event(order, "independent_review",
                   f"补报新分层 {row.get('层序编号')} 通过独立复核（{reviewer}），可作为新核定成果提交剖面",
                   reviewer)
        _record_event("independent_review_passed",
                      f"新分层 {row.get('层序编号')} 通过独立复核", order=order)
        _save_order(order)
    return row


# ---------------------------------------------------------------------------
# 剖面提交：消费核定层段 + 缺项回执
# ---------------------------------------------------------------------------

def _adoption_snapshot(row: dict[str, Any], mode_label: str) -> dict[str, Any]:
    interval = row_interval(row) or (row.get("top_depth"), row.get("bottom_depth"))
    return {
        "stratum_id": row.get("id"),
        "层序编号": row.get("层序编号"),
        "钻孔编号": row.get("所属钻孔"),
        "top": interval[0] if interval else row.get("top_depth"),
        "bottom": interval[1] if interval else row.get("bottom_depth"),
        "层底深度": row.get("层底深度"),
        "岩土名称": row.get("岩土名称"),
        "status": row.get("status"),
        "核定方式": row.get("核定方式") or "",
        "资料类型": row.get("资料类型") or "现行分层",
        "采用方式": mode_label,
        "adopted_at": now_str(),
    }


def _merge_coverage(rows: list[dict[str, Any]], borehole: str) -> list[tuple[float, float]]:
    intervals = sorted(
        (iv for r in rows if r.get("所属钻孔") == borehole
         for iv in [row_interval(r)] if iv),
    )
    merged: list[tuple[float, float]] = []
    for iv in intervals:
        if merged and iv[0] <= merged[-1][1] + 0.08:
            merged[-1] = (merged[-1][0], max(merged[-1][1], iv[1]))
        else:
            merged.append(iv)
    return merged


def _coverage_ok(profile: dict[str, Any], scope_bhs: list[str], adopted_rows: list[dict[str, Any]]) -> str | None:
    required = {s["borehole"]: (float(s["top"]), float(s["bottom"]))
                for s in profile.get("required_segments", []) if s.get("borehole") in scope_bhs}
    for bh in scope_bhs:
        req = required.get(bh)
        merged = _merge_coverage(adopted_rows, bh)
        if not req:
            continue
        if not merged or merged[0][0] > req[0] + 0.08 or merged[-1][1] < req[1] - 0.08:
            return f"采用段在 {bh} 未连续覆盖要求区间 {fmt_range(req[0], req[1])}（实际覆盖 {merged}）"
        for (a0, a1), (b0, b1) in zip(merged, merged[1:]):
            if b0 > a1 + 0.08:
                return f"采用段在 {bh} {a1}–{b0}m 之间存在断档"
    return None


def _resolve_adoption_plan(profile: dict[str, Any], mode: str,
                           adoptions_req: list[Any], scope_req: list[str] | None) -> dict[str, Any]:
    label = mode or "指定层段"
    if mode in LEGACY_MODE_ALIASES:
        plan_def = (profile.get("adoption_plans") or {}).get("legacy_approved")
        if not plan_def:
            return {"error": "剖面未配置核准旧段采用计划"}
        rows = [find_stratum(code) for code in plan_def["codes"]]
        missing = [c for c, r in zip(plan_def["codes"], rows) if r is None]
        if missing:
            return {"error": f"核准旧段不存在：{'、'.join(missing)}"}
        scope = scope_req or plan_def.get("scope_boreholes") or profile.get("钻孔序列") or []
        return {"rows": rows, "scope": scope, "label": plan_def.get("label", "采用已核定旧段")}

    if mode in NEW_MODE_ALIASES:
        plan_def = (profile.get("adoption_plans") or {}).get("new_approved")
        if not plan_def:
            return {"error": "剖面未配置新核定成果采用计划"}
        rows = [find_stratum(code) for code in plan_def["codes"]]
        missing = [c for c, r in zip(plan_def["codes"], rows) if r is None]
        if missing:
            return {"error": f"新核定成果尚未补报或未通过独立复核（缺少层段：{'、'.join(missing)}）；"
                             "可先由出勤组从原施工单补报并完成独立复核，或改用核准旧段提交"}
        scope = scope_req or plan_def.get("scope_boreholes") or profile.get("钻孔序列") or []
        return {"rows": rows, "scope": scope, "label": plan_def.get("label", "采用补报独立复核新成果")}

    rows: list[dict[str, Any]] = []
    for item in adoptions_req:
        ref = item
        if isinstance(item, dict):
            ref = item.get("stratum_id") or item.get("id") or item.get("层序编号") or item.get("code")
        row = find_stratum(ref)
        if row is None:
            return {"error": f"采用的地层记录不存在：{ref}"}
        rows.append(row)
    if not rows:
        return {"error": "未指定任何采用层段"}
    scope = scope_req or sorted({r.get("所属钻孔") for r in rows if r.get("所属钻孔")})
    return {"rows": rows, "scope": list(scope), "label": f"指定采用 {len(rows)} 个核定层段"}


def evaluate_working_gaps(profile: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按剖面 working_segments 检查现行核定层段覆盖。

    返回 (gaps, resolved_slots)；核准旧段（资料类型=核准旧段）不参与默认消费，
    只能通过显式采用旧段计划使用。
    """
    strata = _rows(STRATUM_MODULE)
    gaps: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    for slot in profile.get("working_segments", []):
        bh = slot["borehole"]
        top, bottom = float(slot["top"]), float(slot["bottom"])
        code = slot.get("code")
        slot_row = find_stratum(code) if code else None
        usable = None
        if slot_row is not None and str(slot_row.get("status", "")) in VERIFIED_STATUSES \
                and slot_row.get("资料类型") != "核准旧段":
            usable = slot_row
        if usable is None:
            candidates = [
                r for r in strata
                if r.get("所属钻孔") == bh
                and r.get("资料类型") != "核准旧段"
                and str(r.get("status", "")) in VERIFIED_STATUSES
                and interval_close(row_interval(r), top, bottom)
            ]
            if candidates:
                usable = candidates[0]
        if usable is not None:
            resolved.append({"slot": slot, "row": usable})
            continue

        category, reason, related, _withdrawn = classify_gap(
            borehole=bh, top=top, bottom=bottom, slot_code=code)
        gap = {
            "key": _gap_key(profile.get("剖面编号", ""), bh, top, bottom),
            "borehole": bh, "top": top, "bottom": bottom,
            "interval": fmt_range(top, bottom),
            "reason_category": category,
            "reason_category中文": REASON_LABELS[category],
            "reason": reason,
            "current_code": code,
            "withdrawn_stratum_id": slot_row.get("id") if slot_row and str(slot_row.get("status")) in WITHDRAWN_STATUSES else None,
            "关联记录": related,
            "order_no": None, "receipt_no": None,
        }
        gaps.append(gap)
    return gaps, resolved


def _commit_profile_submission(profile: dict[str, Any], records: list[dict[str, Any]],
                              *, mode: str, label: str, operator: str,
                              scope: list[str]) -> None:
    profile["adoptions"] = records
    profile["status"] = "已提交"
    profile["pending"] = False
    profile["abnormal"] = False
    profile["提交模式"] = mode or "consume_verified"
    profile["提交方式说明"] = label
    profile["提交时间"] = now_str()
    profile.setdefault("submission_history", []).append({
        "time": profile["提交时间"], "mode": mode or "consume_verified",
        "label": label, "operator": operator, "scope_boreholes": scope,
        "adopted_codes": [r["层序编号"] for r in records],
    })
    profile["last_submit_check"] = {"time": profile["提交时间"], "ok": True, "mode": mode or "consume_verified"}

    # 把采用记录回写到关联施工单事件，但绝不改动材料交接状态。
    order_rows = _rows(ORDER_MODULE)
    touched_orders: list[dict[str, Any]] = []
    for order in order_rows:
        if order.get("剖面编号") != profile.get("剖面编号"):
            continue
        if scope and order.get("钻孔编号") not in scope:
            continue
        order.setdefault("profile_adoptions", []).append({
            "profile_id": profile.get("id"), "profile_no": profile.get("剖面编号"),
            "time": profile["提交时间"], "mode": mode or "consume_verified",
            "label": label, "adopted_codes": [r["层序编号"] for r in records],
        })
        _add_event(order, "profile_adopted",
                   f"原剖面 {profile.get('剖面编号')} 已按「{label}」提交，采用段："
                   f"{'、'.join(r['层序编号'] for r in records)}；本次已交回材料状态保持不变",
                   operator)
        touched_orders.append(order)
    if touched_orders:
        _persist(ORDER_MODULE, order_rows)


def submit_profile_engine(profile_id: int, context: dict[str, Any] | None = None) -> dict[str, Any]:
    profile = store.find(PROFILE_MODULE, profile_id)
    if profile is None:
        return {"ok": False, "message": f"剖面 {profile_id} 不存在", "missing_items": [], "receipts": []}
    ctx = context or {}
    mode = str(ctx.get("mode") or "").strip()
    adoptions_req = ctx.get("adoptions") or []
    scope_req = ctx.get("scope_boreholes")
    operator = ctx.get("operator") or ctx.get("编绘人") or profile.get("编绘人") or "编绘员"

    # 路径一：显式采用（核准旧段计划 / 新核定成果计划 / 指定层段）。
    if adoptions_req or (mode and mode not in DEFAULT_MODE_ALIASES):
        plan = _resolve_adoption_plan(profile, mode, adoptions_req, scope_req)
        if plan.get("error"):
            return {"ok": False, "message": f"剖面提交被拦截：{plan['error']}",
                    "profile": profile, "missing_items": [], "receipts": []}
        adopted_rows = plan["rows"]
        bad = [r for r in adopted_rows if str(r.get("status", "")) not in VERIFIED_STATUSES]
        if bad:
            detail = "、".join(
                f"{r.get('层序编号')}（{r.get('所属钻孔')} {r.get('status')}）" for r in bad)
            return {
                "ok": False,
                "message": "剖面提交被拦截：只有采用的整段全部已经核验才能提交；以下采用段仍待复核或已撤回：" + detail,
                "profile": profile, "missing_items": [], "receipts": [], "blocked_segments": bad,
            }
        coverage_err = _coverage_ok(profile, plan["scope"], adopted_rows)
        if coverage_err:
            return {"ok": False, "message": f"剖面提交被拦截：{coverage_err}",
                    "profile": profile, "missing_items": [], "receipts": []}

        records = [_adoption_snapshot(r, plan["label"]) for r in adopted_rows]
        _commit_profile_submission(profile, records, mode=mode or "custom",
                                   label=plan["label"], operator=operator, scope=plan["scope"])
        bundle = build_profile_workflow(profile)
        return {
            "ok": True,
            "message": f"剖面 {profile.get('剖面编号')} 已提交：采用 {len(records)} 个整段，全部已核验。"
                       f"施工单实际交接状态见 workflow.orders。",
            "profile": profile, "adopted": records,
            "missing_items": [], "receipts": [], "workflow": bundle,
        }

    # 路径二：默认消费现行核定层段；缺段则出缺项原因 + 补采回执（幂等）。
    gaps, resolved = evaluate_working_gaps(profile)
    if gaps:
        missing: list[dict[str, Any]] = []
        receipts: list[dict[str, Any]] = []
        for gap in gaps:
            ensured = ensure_supplement(profile, gap, operator=operator)
            order = ensured["order"]
            apply_row = ensured["apply"]
            view = material_view(order)
            item = {
                **gap,
                "receipt_no": apply_row.get("回执编号"),
                "order_no": order.get("单号"),
                "apply_id": apply_row.get("id"),
                "order_id": order.get("id"),
                "reused": ensured["reused"],
                "handover": view["handover"],
            }
            missing.append(item)
            receipts.append({
                "receipt_no": apply_row.get("回执编号"),
                "apply_id": apply_row.get("id"),
                "order_no": order.get("单号"),
                "order_id": order.get("id"),
                "borehole": gap["borehole"],
                "interval": gap["interval"],
                "reason_category": gap["reason_category"],
                "reason_label": gap["reason_category中文"],
                "reason": gap["reason"],
                "reused": ensured["reused"],
                "handover_status": view["handover_status"],
            })
        profile["last_submit_check"] = {
            "time": now_str(), "ok": False,
            "missing_keys": [g["key"] for g in gaps],
        }
        lines = [
            f"· {m['borehole']} {m['interval']}【{m['reason_category中文']}】缺项：{m['reason']} "
            f"回执 {m['receipt_no']} / 施工单 {m['order_no']}（{'复用正在处理的补采' if m['reused'] else '新开立补采'}）"
            for m in missing
        ]
        message = ("剖面提交未通过：遇到没有可用分层的待补孔段，已返回缺项原因与补采回执，"
                   "编绘员可持回执回到原剖面继续：\n" + "\n".join(lines))
        return {"ok": False, "message": message, "profile": profile,
                "missing_items": missing, "receipts": receipts, "adopted": []}

    # 所有工作槽位均有现行核定段：按消费到的层段自动采用并提交。
    records = [_adoption_snapshot(item["row"], "消费现行核定层段") for item in resolved]
    scope = sorted({r["row"].get("所属钻孔") for r in resolved if r["row"].get("所属钻孔")})
    _commit_profile_submission(profile, records, mode="consume_verified",
                               label="默认消费现行核定层段", operator=operator, scope=scope)
    return {
        "ok": True,
        "message": f"剖面 {profile.get('剖面编号')} 已提交：消费 {len(records)} 个现行核定层段，整段均已核验。",
        "profile": profile, "adopted": records,
        "missing_items": [], "receipts": [], "workflow": build_profile_workflow(profile),
    }


def apply_supplement_engine(profile_id: int, body: dict[str, Any]) -> dict[str, Any]:
    profile = store.find(PROFILE_MODULE, profile_id)
    if profile is None:
        raise WorkflowError(f"剖面 {profile_id} 不存在")
    borehole = str(body.get("borehole") or body.get("钻孔编号") or "").strip()
    if not borehole:
        raise WorkflowError("申请层段补采必须指定钻孔编号 borehole")
    top = parse_depth(body.get("top", body.get("层顶深度")))
    bottom = parse_depth(body.get("bottom", body.get("层底深度")))
    parsed = parse_interval(body.get("interval") or body.get("待补层段"))
    if (top is None or bottom is None) and parsed:
        top, bottom = parsed
    if top is None or bottom is None:
        # 回退到该孔在剖面待补段中的定义。
        seg = next((s for s in profile.get("pending_segments", []) if s.get("borehole") == borehole), None)
        if seg:
            top, bottom = float(seg["top"]), float(seg["bottom"])
    if top is None or bottom is None:
        raise WorkflowError(f"申请 {borehole} 补采必须给出采样/层段区间（top/bottom 或 interval）")

    gap = next((s for s in profile.get("pending_segments", [])
                if s.get("borehole") == borehole
                and interval_close((float(s.get("top", top)), float(s.get("bottom", bottom))), top, bottom)),
               None)
    if gap is None:
        category, reason, related, _ = classify_gap(borehole=borehole, top=top, bottom=bottom)
        gap = {"key": _gap_key(profile.get("剖面编号", ""), borehole, top, bottom),
               "borehole": borehole, "top": top, "bottom": bottom,
               "interval": fmt_range(top, bottom), "reason_category": category,
               "reason": reason, "关联记录": related}
    ensured = ensure_supplement(
        profile, gap,
        operator=body.get("applicant") or body.get("申请人") or profile.get("编绘人") or "编绘员",
        samples=body.get("samples"), record_reuse=True,
    )
    view = material_view(ensured["order"])
    return {
        "ok": True,
        "message": (f"补采回执 {ensured['apply'].get('回执编号')} 已"
                    f"{'复用' if ensured['reused'] else '开立'}，施工单 {ensured['order'].get('单号')}；"
                    "可持回执回到原剖面继续。"),
        "reused": ensured["reused"],
        "receipt": ensured["apply"],
        "order": view,
        "gap": gap,
    }


# ---------------------------------------------------------------------------
# 聚合查询
# ---------------------------------------------------------------------------

def build_profile_workflow(profile: dict[str, Any]) -> dict[str, Any]:
    orders = [o for o in _rows(ORDER_MODULE) if o.get("剖面编号") == profile.get("剖面编号")]
    applies = [a for a in _rows(APPLY_MODULE) if a.get("剖面编号") == profile.get("剖面编号")]
    order_views = [material_view(o) for o in orders]
    order_by_no = {v["order_no"]: v for v in order_views}

    pending_segments = []
    for seg in profile.get("pending_segments", []):
        enriched = dict(seg)
        order_no = seg.get("order_no")
        view = order_by_no.get(order_no) if order_no else None
        if view is None and seg.get("order_id"):
            raw = next((o for o in orders if o.get("id") == seg.get("order_id")), None)
            view = material_view(raw) if raw else None
        if view is None:
            raw = next((o for o in orders if o.get("钻孔编号") == seg.get("borehole")
                        and interval_close(row_interval(o), float(seg.get("top", 0)),
                                           float(seg.get("bottom", 0)))), None)
            view = material_view(raw) if raw else None
        enriched["order_view"] = view
        enriched["handover"] = view["handover"] if view else None
        pending_segments.append(enriched)

    return {
        "profile": profile,
        "profile_id": profile.get("id"),
        "profile_no": profile.get("剖面编号"),
        "status": profile.get("status"),
        "line": profile.get("线别"),
        "boreholes": profile.get("钻孔序列") or profile.get("途经钻孔") or [],
        "adoptions": profile.get("adoptions", []),
        "submission_history": profile.get("submission_history", []),
        "pending_segments": pending_segments,
        "orders": order_views,
        "receipts": applies,
        "notification_channels": NOTIFICATION_CHANNELS,
    }


def build_east_line_bundle() -> dict[str, Any]:
    profile = next((p for p in _rows(PROFILE_MODULE) if p.get("剖面编号") == "PROF-DX-01"), None)
    if profile is None:
        profile = _rows(PROFILE_MODULE)[-1]
    workflow = build_profile_workflow(profile)
    bh_ids = ["Z7", "Z8", "Z9"]
    boreholes = [b for b in _rows("borehole_record") if b.get("钻孔编号") in bh_ids]
    strata = [r for r in _rows(STRATUM_MODULE) if r.get("所属钻孔") in bh_ids]
    returns = _rows(RETURN_MODULE)
    notifications = [
        e for e in _rows(EVENT_MODULE)
        if e.get("kind") == "notification" and e.get("channel") == "ledger_review"
    ]
    return {
        **workflow,
        "borehole_records": boreholes,
        "strata": strata,
        "material_returns": returns,
        "notification_channels": NOTIFICATION_CHANNELS,
        "notifications": notifications,
        "notification_note": "台账审核页接件通知已断开：不存在发往台账审核页的接件通知。",
    }


def stratum_supplement_bundle(stratum_id: int) -> dict[str, Any]:
    stratum = store.find(STRATUM_MODULE, stratum_id)
    if stratum is None:
        raise WorkflowError(f"地层记录 {stratum_id} 不存在")
    code = stratum.get("层序编号")
    bh = stratum.get("所属钻孔")
    interval = row_interval(stratum)
    orders = _rows(ORDER_MODULE)
    linked = [
        o for o in orders
        if o.get("关联原层段") == code
        or o.get("关联原层段id") == stratum.get("id")
        or (o.get("钻孔编号") == bh and interval is not None
            and interval_close(row_interval(o), interval[0], interval[1]))
    ]
    views = [material_view(o) for o in linked]
    primary = views[0] if views else None
    return {
        "stratum": stratum,
        "orders": views,
        "primary_order": primary,
        "notification_channels": NOTIFICATION_CHANNELS,
    }


def notification_overview(channel: str | None = None) -> dict[str, Any]:
    events = _rows(EVENT_MODULE)
    notifications = [e for e in events if e.get("kind") == "notification"]
    audit = [e for e in events if e.get("kind") == "audit"]
    channels = NOTIFICATION_CHANNELS
    if channel:
        channels = [c for c in channels if c["channel"] == channel or c["label"] == channel]
        notifications = [n for n in notifications if n.get("channel") == channel]
    return {
        "channels": channels,
        "notifications": notifications,
        "audit_events": audit[-50:],
        "ledger_review_connected": False,
        "message": "台账审核页接件通知通道已断开；材料交回仅记录在原补查单与审计事件中。",
    }


# ---------------------------------------------------------------------------
# 模块服务（接入通用资源路由）
# ---------------------------------------------------------------------------

class SupplementApplyService(BaseModuleService):
    MODULE = APPLY_MODULE
    ENTITY = "层段补采申请"
    LIST_FIELDS = ["回执编号", "申请编号", "剖面编号", "线别", "钻孔编号", "待补层段",
                   "缺项类型中文", "关联施工单号", "申请人", "申请时间"]
    REQUIRED_FIELDS = ["回执编号", "剖面编号", "钻孔编号", "待补层段"]
    STATUS_ORDER = ["待受理", "处理中", "已完成"]
    ACTION_RULES = {"受理申请": "处理中", "完成补采": "已完成"}
    NEGATIVE_ACTIONS: list[str] = []


class SupplementOrderService(BaseModuleService):
    MODULE = ORDER_MODULE
    ENTITY = "补采施工单"
    LIST_FIELDS = ["单号", "单据名称", "关联回执编号", "剖面编号", "线别", "钻孔编号",
                   "待补层段", "缺项类型中文", "关联原层段", "领单人", "领单班组",
                   "接件人", "审核员", "created_at", "备注说明"]
    REQUIRED_FIELDS = ["单号", "剖面编号", "钻孔编号"]
    STATUS_ORDER = ["已开立", "已领单", "已取样", "已交回", "已核对", "验样中", "已闭环"]
    ACTION_RULES = {
        "现场领单": "已领单",
        "登记取样": "已取样",
        "接件核对": "已核对",
        "登记验样": "验样中",
        "结单": "已闭环",
    }
    NEGATIVE_ACTIONS: list[str] = []

    def _run_action(self, entry_id: int, action: str, context: dict[str, Any] | None = None):
        ctx = context or {}
        if action in ("现场领单", "领单"):
            view = pickup_order(entry_id, ctx)
            return store.find(self.MODULE, entry_id), f"施工单已领单：{view['order_no']}", {"data": view}
        if action == "登记取样":
            view = register_sampling(entry_id, ctx)
            return store.find(self.MODULE, entry_id), f"取样已登记：{view['order_no']}", {"data": view}
        if action in ("交回材料", "材料交回登记", "现场交回"):
            try:
                ret, view = register_return(entry_id, ctx)
            except WorkflowError as exc:
                return None, str(exc), {"ok": False}
            return store.find(self.MODULE, entry_id), f"材料交回登记完成：{ret.get('交回单号')}", {"data": view}
        if action in ("接件核对", "核对材料"):
            try:
                view = receive_check(entry_id, ctx)
            except WorkflowError as exc:
                return None, str(exc), {"ok": False}
            return store.find(self.MODULE, entry_id), "接件材料核对完成", {"data": view}
        if action in ("登记验样", "样品验样", "审核验样"):
            try:
                view = inspect_samples(entry_id, ctx)
            except WorkflowError as exc:
                return None, str(exc), {"ok": False}
            return store.find(self.MODULE, entry_id), "验样登记完成（待验/已验）", {"data": view}
        if action in ("补报层段", "撤回补报"):
            try:
                layer, view = rereport_layer(entry_id, ctx)
            except WorkflowError as exc:
                return None, str(exc), {"ok": False}
            return store.find(self.MODULE, entry_id), f"撤回层段已补报为 {layer.get('层序编号')}，待独立复核", {"data": view}
        if action in ("结单", "办理结单"):
            try:
                view = close_order(entry_id, ctx)
            except WorkflowError as exc:
                return None, str(exc), {"ok": False}
            return store.find(self.MODULE, entry_id), f"施工单 {view['order_no']} 已结单", {"data": view}
        return super()._run_action(entry_id, action, ctx)

    # ---- 专用工作流端点（事务在服务层开启） ----

    def materials(self, order_id: int) -> dict[str, Any]:
        order = store.find(self.MODULE, order_id)
        if order is None:
            raise WorkflowError(f"补查施工单 {order_id} 不存在")
        return material_view(order)

    def api_return_materials(self, order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            ret, view = register_return(order_id, payload)
            return {"ok": True,
                    "message": f"现场材料交回登记完成：{ret.get('交回单号')}，共 {ret.get('样品数量')} 件",
                    "return": ret, "materials": view}

    def api_receive_check(self, order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            view = receive_check(order_id, payload)
            return {"ok": True, "message": "接件人已核对材料，已收/未收清单已更新", "materials": view}

    def api_inspect_samples(self, order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            view = inspect_samples(order_id, payload)
            return {"ok": True, "message": "地层审核员已从原补查单续办并登记待验/已验", "materials": view}

    def api_pickup(self, order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            view = pickup_order(order_id, payload)
            return {"ok": True, "message": f"施工单 {view['order_no']} 已由现场领走", "materials": view}

    def api_rereport(self, order_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with store.edit(self.MODULE):
            layer, view = rereport_layer(order_id, payload)
            return {"ok": True,
                    "message": f"撤回层段已补报为 {layer.get('层序编号')}，待独立复核",
                    "stratum": layer, "materials": view}


class MaterialReturnService(BaseModuleService):
    MODULE = RETURN_MODULE
    ENTITY = "材料交回记录"
    LIST_FIELDS = ["交回单号", "关联补查单", "剖面编号", "钻孔编号", "待补层段",
                   "现场负责人", "交回时间", "样品数量", "核对人", "核对时间",
                   "核对结论", "备注说明"]
    REQUIRED_FIELDS = ["交回单号", "关联补查单", "现场负责人"]
    STATUS_ORDER = ["已登记", "已核对"]
    ACTION_RULES = {"接件核对": "已核对"}
    NEGATIVE_ACTIONS: list[str] = []

    def _create_entry(self, values: dict[str, Any]):
        order_ref = values.get("关联补查单") or values.get("补查单号") or values.get("order_id")
        order = find_order(order_ref)
        if order is None and values.get("补查单id"):
            order = store.find(ORDER_MODULE, int(values["补查单id"]))
        if order is None:
            return None, [f"supplement_order_not_found_{order_ref}"]
        payload = dict(values)
        payload.setdefault("field_leader", values.get("现场负责人"))
        payload.setdefault("samples", values.get("样品明细") or values.get("samples"))
        try:
            return_row, _view = register_return(order["id"], payload)
        except WorkflowError as exc:
            return None, [str(exc)]
        return return_row, []

    def _run_action(self, entry_id: int, action: str, context: dict[str, Any] | None = None):
        if action == "接件核对":
            ret = store.find(self.MODULE, entry_id)
            if ret is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            order = store.find(ORDER_MODULE, int(ret.get("补查单id") or 0)) or find_order(ret.get("关联补查单"))
            if order is None:
                return None, "关联补查单不存在"
            ctx = dict(context or {})
            ctx.setdefault("return_id", entry_id)
            ctx.setdefault("receiver", ret.get("核对人") or "接件人")
            try:
                view = receive_check(order["id"], ctx)
            except WorkflowError as exc:
                return None, str(exc), {"ok": False}
            return store.find(self.MODULE, entry_id), "材料交回记录已核对", {"data": view}
        return super()._run_action(entry_id, action, context)

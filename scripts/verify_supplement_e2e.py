"""东线 Z8/Z9 补采闭环 HTTP 验收脚本（stdlib urllib，无第三方依赖）。

先按 README 启动后端（默认 http://127.0.0.1:8000），然后运行：

    python3 scripts/verify_supplement_e2e.py [base_url]

脚本会在全新种子数据上走完：缺项回执 -> 幂等开单 -> Z9 只领单 -> Z8 交样 ->
跨单隔离 -> 接件核对 -> 地层续办验样 -> 旧段提交不回退材料 -> 撤回段补报与
独立复核 -> 新成果提交 -> 刷新联动，并断言全部业务不变量（89 项检查）。
注意：脚本会真实改写数据库；建议配合独立 WORKBENCH_DB 启动后端。
"""
import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

PASS = 0
FAIL = 0
FAILURES = []


def call(method, path, body=None, expect_json=True):
    url = BASE + path
    data = None
    headers = {"Content-Type": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        status = exc.code
    if not expect_json:
        return status, raw
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, {"_raw": raw}


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILURES.append((name, detail))
        print(f"  FAIL  {name}  ::  {detail}")


def section(title):
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 0. 初始看板
section("0. 初始场景种子状态")
st, bundle = call("GET", "/api/workflow/east-line")
check("east-line bundle 200", st == 200, str(st))
check("剖面 PROF-DX-01 存在", bundle.get("profile_no") == "PROF-DX-01", bundle.get("profile_no"))
check("初始剖面为编绘中", bundle.get("status") == "编绘中", bundle.get("status"))
gaps = {(g["borehole"], g["interval"]): g for g in bundle["pending_segments"]}
check("Z8 8–10 待补段", ("Z8", "8–10m") in gaps, str(list(gaps)))
check("Z9 5–7 待补段", ("Z9", "5–7m") in gaps, str(list(gaps)))
z8_gap = gaps[("Z8", "8–10m")]
check("Z8 缺项类型=已采但撤回", z8_gap["reason_category"] == "sampled_withdrawn", z8_gap.get("reason_category"))
check("Z8 关联撤回记录 Z8-04", z8_gap.get("current_code") == "Z8-04", z8_gap.get("current_code"))
check("Z8 已有关联施工单 BC-Z8-810", z8_gap.get("order_no") == "BC-Z8-810", z8_gap.get("order_no"))
z9_gap = gaps[("Z9", "5–7m")]
check("Z9 缺项类型=从未采集", z9_gap["reason_category"] == "never_sampled", z9_gap.get("reason_category"))
check("Z9 初始无施工单", not z9_gap.get("order_no"), z9_gap.get("order_no"))

z8_order = next(o for o in bundle["orders"] if o["order_no"] == "BC-Z8-810")
check("Z8 施工单已领单并登记取样(状态=已取样)", z8_order["status"] == "已取样", z8_order["status"])
check("Z8 初始欠交接", z8_order["handover"]["owed"] is True and z8_order["handover"]["pending_count"] == 3,
      z8_order["handover"])
check("Z8 三个应采样品", len(z8_order["expected"]) == 3, str(len(z8_order["expected"])))
check("台账审核页通道断开",
      all(c["connected"] is False for c in bundle["notification_channels"] if c["channel"] == "ledger_review"),
      str(bundle["notification_channels"]))

st, notif = call("GET", "/api/notifications?channel=ledger_review")
check("通知接口 200 且台账审核页无通知", st == 200 and notif["notifications"] == []
      and notif["ledger_review_connected"] is False, str(notif)[:200])

# ---------------------------------------------------------------- 1. 通用动作提交 -> 缺项回执
section("1. 剖面提交（通用动作接口）返回缺项原因与补采回执")
st, res = call("POST", "/api/profile_section/4/actions", {"action": "提交剖面"})
check("动作接口 HTTP 200", st == 200, str(st))
check("提交被拦截 ok=False", res.get("ok") is False, str(res)[:300])
msg = res.get("message", "")
check("消息含缺项原因", "缺项" in msg and "没有可用分层" in msg, msg[:200])
check("消息区分两种原因", "已采但撤回" in msg and "从未采集" in msg, msg[:400])
check("消息给出 Z8 回执/施工单", "HC-2026-Z8-810" in msg and "BC-Z8-810" in msg, msg[:400])
check("消息给出 Z9 新回执/施工单", "HC-Z9-57" in msg and "BC-Z9-57" in msg, msg[:400])
data = res.get("data") or {}
missing = data.get("missing_items") or []
check("data.missing_items 两项", len(missing) == 2, str(missing)[:300])
z8_m = next((m for m in missing if m["borehole"] == "Z8"), None)
z9_m = next((m for m in missing if m["borehole"] == "Z9"), None)
check("Z8 回执复用(reused=True)", z8_m and z8_m["reused"] is True and z8_m["order_id"] == 1, str(z8_m)[:200])
check("Z9 新补采(reused=False) 并有 order_id", z9_m and z9_m["reused"] is False and z9_m["order_id"], str(z9_m)[:200])
z9_id = z9_m["order_id"]

# ---------------------------------------------------------------- 2. 幂等
section("2. 重复报同一待补段 -> 复用正在处理的补采，不发两张相同施工单")
for bh, top, bot, expect_order in [("Z8", 8, 10, "BC-Z8-810"), ("Z9", 5, 7, "BC-Z9-57")]:
    s1, r1 = call("POST", "/api/profile_section/4/supplement-apply",
                  {"borehole": bh, "top": top, "bottom": bot})
    s2, r2 = call("POST", "/api/profile_section/4/supplement-apply",
                  {"borehole": bh, "interval": f"{top}–{bot}m"})
    check(f"{bh} 两次申请均 ok", r1.get("ok") and r2.get("ok"), f"{r1.get('message')} | {r2.get('message')}")
    check(f"{bh} 第二次复用 reused=True", r2.get("reused") is True, str(r2.get("reused")))
    check(f"{bh} 施工单号不变 {expect_order}", r2["order"]["order_no"] == expect_order, r2.get("order", {}).get("order_no"))

st, listing = call("GET", "/api/supplement_order?size=200")
orders = listing["items"]
z8_orders = [o for o in orders if o["钻孔编号"] == "Z8" and "8–10" in str(o.get("待补层段"))]
z9_orders = [o for o in orders if o["钻孔编号"] == "Z9" and "5–7" in str(o.get("待补层段"))]
check("Z8 8–10 只有一张施工单", len(z8_orders) == 1, f"{len(z8_orders)}: {[o['单号'] for o in z8_orders]}")
check("Z9 5–7 只有一张施工单", len(z9_orders) == 1, f"{len(z9_orders)}: {[o['单号'] for o in z9_orders]}")
st, applies = call("GET", "/api/supplement_apply?size=200")
check("补采申请列表含 Z8 回执与 Z9 回执",
      {a["回执编号"] for a in applies["items"]} >= {"HC-2026-Z8-810", "HC-Z9-57"},
      str([a["回执编号"] for a in applies["items"]]))

# ---------------------------------------------------------------- 3. Z9 只领单
section("3. Z9 只领单状态：没有实际交样，材料未到、欠交接")
st, r = call("POST", f"/api/supplement_order/{z9_id}/pickup", {"actor": "郑现场", "team": "东线外业二班"})
check("Z9 领单 ok", r.get("ok"), str(r)[:200])
check("Z9 状态=已领单", r["materials"]["status"] == "已领单", r["materials"]["status"])
check("Z9 仍欠交接(2 个样品未到)", r["materials"]["handover"]["pending_count"] == 2
      and r["materials"]["handover"]["received_count"] == 0, r["materials"]["handover"])
st, z9mat = call("GET", f"/api/supplement_order/{z9_id}/materials")
check("Z9 materials 列出 pending 2 项", len(z9mat["pending"]) == 2 and z9mat["received"] == [], str(z9mat["handover"]))

# Z9 不能结单
st, r = call("POST", f"/api/supplement_order/{z9_id}/actions", {"action": "结单"})
check("Z9 结单被拦截 ok=False", r.get("ok") is False and "欠交接" in r.get("message", ""), str(r)[:200])

# ---------------------------------------------------------------- 4. Z8 现场交回
section("4. Z8 现场负责人登记实际样品号与采样区间并实际交出")
z8_samples = [
    {"sample_no": "Z8-S810-1", "interval": "8.0–8.7m", "sample_type": "原状土样"},
    {"sample_no": "Z8-S810-2", "interval": "8.7–9.4m", "sample_type": "原状土样"},
    {"sample_no": "Z8-S810-3", "interval": "9.4–10.0m", "sample_type": "扰动土样"},
]
st, r = call("POST", "/api/supplement_order/1/return-materials",
             {"field_leader": "周现场", "samples": z8_samples, "remark": "现场实际交出"})
check("Z8 交回 ok", r.get("ok"), str(r)[:300])
check("生成交回单号", bool(r.get("return", {}).get("交回单号")), str(r.get("return"))[:200])
mat = r["materials"]
check("Z8 交接状态=已交清", mat["handover"]["状态"] == "已交清" and mat["handover"]["owed"] is False, mat["handover"])
check("Z8 已收到 3 个计划样品", len(mat["received"]) == 3, str([x["req_id"] for x in mat["received"]]))
check("Z8 尚未收到 0 个", mat["pending"] == [], str(mat["pending"]))
check("实际样品号被保留",
      {x["actual_sample"]["sample_no"] for x in mat["received"]} == {"Z8-S810-1", "Z8-S810-2", "Z8-S810-3"},
      str([x.get("actual_sample") for x in mat["received"]]))
check("交回记录可从该单查到", len(mat["returns"]) == 1 and mat["returns"][0]["现场负责人"] == "周现场",
      str(len(mat["returns"])))

# 跨单隔离：Z8 材料不能给 Z9 结单
st, r = call("POST", f"/api/supplement_order/{z9_id}/return-materials",
             {"field_leader": "郑现场", "samples": [{"sample_no": "Z8-S810-1", "interval": "8.0–8.7m"}]})
check("Z8 样品交 Z9 被拒绝", r.get("ok") is False and "不能给" in r.get("message", "") and "BC-Z9-57" in r["message"],
      str(r)[:250])
st, z9mat2 = call("GET", f"/api/supplement_order/{z9_id}/materials")
check("Z9 仍无任何交回（隔离未污染）", z9mat2["handover"]["return_count"] == 0, z9mat2["handover"])

# 通用台账登记入口也能保存实际取样/交回（Z9 交一个真实样品 -> 部分交接）
st, r = call("POST", "/api/material_return", {"values": {
    "交回单号": "JH-Z9-57-01", "关联补查单": "BC-Z9-57", "现场负责人": "郑现场",
    "钻孔编号": "Z9", "待补层段": "5–7m", "样品数量": 1,
    "样品明细": [{"sample_no": "Z9-S56-1", "interval": "5.0–6.0m", "sample_type": "原状土样"}]}})
check("通用材料交回登记 ok", r.get("ok"), str(r)[:300])
st, z9mat3 = call("GET", f"/api/supplement_order/{z9_id}/materials")
check("Z9 部分交接：已收1 未到1", z9mat3["handover"]["状态"] == "部分交接"
      and z9mat3["handover"]["received_count"] == 1 and z9mat3["handover"]["pending_count"] == 1,
      z9mat3["handover"])
check("Z9 收到的是 Z9 自己的样品",
      z9mat3["received"][0]["actual_sample"]["sample_no"] == "Z9-S56-1", str(z9mat3["received"]))

# ---------------------------------------------------------------- 5. 接件核对
section("5. 接件人另行核对并列出已收/未收")
st, r = call("POST", "/api/supplement_order/1/receive-check", {"receiver": "吴接件", "checks": [
    {"sample_no": "Z8-S810-1", "accepted": True, "remark": "包装完好"},
    {"sample_no": "Z8-S810-2", "accepted": True},
    {"sample_no": "Z8-S810-3", "accepted": False, "remark": "标签模糊，退回补签"}]})
check("接件核对 ok", r.get("ok"), str(r)[:200])
mat = r["materials"]
check("施工单状态=已核对", mat["status"] == "已核对", mat["status"])
check("逐样品核对结论落账",
      {(s["sample_no"], (s.get("check") or {}).get("accepted")) for s in mat["returned_samples"]}
      == {("Z8-S810-1", True), ("Z8-S810-2", True), ("Z8-S810-3", False)},
      str([(s["sample_no"], s.get("check")) for s in mat["returned_samples"]]))
st, rets = call("GET", "/api/material_return?size=200")
z8_ret = next((x for x in rets["items"] if x["关联补查单"] == "BC-Z8-810"), None)
check("材料交回台账记录状态=已核对", z8_ret and z8_ret["status"] == "已核对" and z8_ret["核对人"] == "吴接件",
      str(z8_ret and z8_ret.get("status")))

# 通知仍断开
st, notif = call("GET", "/api/notifications")
check("核对后台账审核页仍无接件通知", notif["notifications"] == [] and notif["ledger_review_connected"] is False,
      str(notif.get("notifications"))[:200])

# ---------------------------------------------------------------- 6. 地层详情原补查单续办
section("6. 地层详情从原补查单找回交回样品并登记待验/已验")
st, sup = call("GET", "/api/stratum_layer/10/supplement")
check("Z8-04 地层关联到原补查单", st == 200 and sup["primary_order"] and sup["primary_order"]["order_no"] == "BC-Z8-810",
      str(sup)[:200])
check("原单能找回实际交回样品", len(sup["primary_order"]["returned_samples"]) == 3,
      str(len(sup["primary_order"]["returned_samples"])))
st, r = call("POST", "/api/supplement_order/1/inspect-samples", {"reviewer": "高审核", "inspections": [
    {"sample_no": "Z8-S810-1", "result": "待验"},
    {"sample_no": "Z8-S810-2", "result": "已验"},
    {"sample_no": "Z8-S810-3", "result": "已验", "remark": "补签后核验"}]})
check("验样登记 ok", r.get("ok"), str(r)[:300])
mat = r["materials"]
check("三个样品验样状态",
      {(s["sample_no"], (s.get("inspection") or {}).get("result")) for s in mat["returned_samples"]}
      == {("Z8-S810-1", "待验"), ("Z8-S810-2", "已验"), ("Z8-S810-3", "已验")},
      str([(s["sample_no"], s.get("inspection")) for s in mat["returned_samples"]]))
check("验样记录留在原单（未新建补查单）", len(mat["inspections"]) == 3, str(len(mat["inspections"])))
st, orders_now = call("GET", "/api/supplement_order?size=200")
check("仍只有 2 张施工单（未要求外业重做）", len(orders_now["items"]) == 2,
      str([(o["id"], o["单号"]) for o in orders_now["items"]]))

# 未交回样品不能登记验样
st, r = call("POST", f"/api/supplement_order/{z9_id}/inspect-samples",
             {"reviewer": "高审核", "inspections": [{"sample_no": "Z9-S56-2", "result": "已验"}]})
check("Z9 未交样品不能验样", r.get("ok") is False and "未在原补查单" in r.get("message", ""), str(r)[:200])

# ---------------------------------------------------------------- 7. 旧段完成剖面且材料不回退
section("7. Z8 采用核准旧段完成原剖面，已交样品不退回未采")
st, r = call("POST", "/api/profile_section/4/submit", {"mode": "legacy_approved", "operator": "林编绘"})
check("旧段提交 ok", r.get("ok") is True, str(r)[:400])
adopted = r.get("adopted") or []
codes = [a["层序编号"] for a in adopted]
check("采用集含核准旧段 Z8-03-OLD", "Z8-03-OLD" in codes, str(codes))
check("采用集全部已核验", all(a["status"] == "已复核" for a in adopted), str([(a["层序编号"], a["status"]) for a in adopted]))
st, prof = call("GET", "/api/profile_section/4")
check("剖面状态=已提交", prof["status"] == "已提交", prof["status"])
check("剖面保存采用记录", len(prof.get("adoptions", [])) == 7, str(len(prof.get("adoptions", []))))
st, z8after = call("GET", "/api/supplement_order/1/materials")
check("Z8 施工单仍为已核对/验样中链路且材料已交清",
      z8after["handover"]["状态"] == "已交清" and z8after["handover"]["received_count"] == 3, z8after["handover"])
check("Z8 样品验样结果未被剖面完成抹掉",
      {(s["sample_no"], (s.get("inspection") or {}).get("result")) for s in z8after["returned_samples"]}
      == {("Z8-S810-1", "待验"), ("Z8-S810-2", "已验"), ("Z8-S810-3", "已验")},
      str([(s["sample_no"], s.get("inspection")) for s in z8after["returned_samples"]]))
check("Z8 原单保留剖面采用记录", len(z8after["profile_adoptions"]) >= 1, str(z8after["profile_adoptions"]))

# 待复核/撤回段不能通过
st, r = call("POST", "/api/profile_section/4/submit", {"adoptions": [{"层序编号": "Z8-04"}]})
check("采用已撤回 Z8-04 被拦截", r.get("ok") is False and "已撤回" in r.get("message", ""), str(r)[:250])

# Z9 仍欠交接，剖面完成不代表 Z9 材料已到
st, z9final = call("GET", f"/api/supplement_order/{z9_id}/materials")
check("Z9 仍为部分交接/欠交接语义，未被剖面完成点成已到",
      z9final["handover"]["pending_count"] == 1 and z9final["handover"]["received_count"] == 1,
      z9final["handover"])

# ---------------------------------------------------------------- 8. 新核定成果路径
section("8. 撤回层段补报 + 独立复核 + 新成果提交")
st, r = call("POST", "/api/supplement_order/1/rereport", {"reporter": "陈地层"})
check("补报 ok", r.get("ok"), str(r)[:250])
new_layer = r.get("stratum") or {}
new_id = new_layer.get("id")
check("补报新层段 Z8-06 状态=已补报", new_layer.get("层序编号") == "Z8-06" and new_layer.get("status") == "已补报",
      str(new_layer)[:200])
st, r = call("POST", f"/api/stratum_layer/{new_id}/independent-review", {"reviewer": "沈独立"})
check("独立复核 ok", r.get("ok") and r["stratum"]["status"] == "已复核"
      and r["stratum"]["核定方式"] == "独立复核", str(r)[:250])
st, r = call("POST", "/api/profile_section/4/submit", {"mode": "new_approved"})
check("新成果提交 ok", r.get("ok") is True, str(r)[:400])
codes2 = [a["层序编号"] for a in r.get("adopted", [])]
check("新采用集含 Z8-06 且不再用 Z8-03-OLD", "Z8-06" in codes2 and "Z8-03-OLD" not in codes2, str(codes2))
check("Z8-06 以独立复核身份被消费",
      any(a["层序编号"] == "Z8-06" and a["核定方式"] == "独立复核" for a in r.get("adopted", [])),
      str(r.get("adopted"))[:300])

# ---------------------------------------------------------------- 9. 刷新后联动状态
section("9. 刷新后从原剖面看到施工单实际交接状态")
st, bundle2 = call("GET", "/api/workflow/east-line")
check("刷新后剖面已提交且有两次提交历史", bundle2["status"] == "已提交"
      and len(bundle2["submission_history"]) >= 2, str(bundle2.get("submission_history"))[:200])
seg8 = next(g for g in bundle2["pending_segments"] if g["borehole"] == "Z8")
check("剖面待补段 Z8 关联施工单实时交接=已交清",
      seg8["handover"] and seg8["handover"]["状态"] == "已交清", str(seg8.get("handover")))
seg9 = next(g for g in bundle2["pending_segments"] if g["borehole"] == "Z9")
check("剖面待补段 Z9 关联施工单实时交接=部分交接",
      seg9["handover"] and seg9["handover"]["状态"] == "部分交接", str(seg9.get("handover")))
order_map = {o["order_no"]: o for o in bundle2["orders"]}
check("看板中 Z8 单验样记录可查", len(order_map["BC-Z8-810"]["inspections"]) == 3,
      str(len(order_map["BC-Z8-810"]["inspections"])))
check("看板中 Z9 单交回记录可查", order_map["BC-Z9-57"]["handover"]["return_count"] == 1,
      str(order_map["BC-Z9-57"]["handover"]))
st, ch = call("GET", "/api/notifications/channels")
check("通道状态接口显示台账审核页断开", ch["channels"][0]["connected"] is False, str(ch["channels"]))

# 通用模块列表仍可用
for mod in ["profile_section", "stratum_layer", "supplement_apply", "supplement_order", "material_return"]:
    st, lst = call("GET", f"/api/{mod}?size=200")
    check(f"列表 /api/{mod} 200 且有数据", st == 200 and lst.get("total", 0) >= 1, f"status={st}")

print(f"\n===== 结果：{PASS} 通过，{FAIL} 失败 =====")
if FAIL:
    print("失败项：")
    for name, detail in FAILURES:
        print(f" - {name}: {detail}")
    sys.exit(1)
print("ALL E2E CHECKS PASSED")

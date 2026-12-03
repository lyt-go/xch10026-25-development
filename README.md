# 岩土工程勘察数据管理系统

岩土工程师、钻探技师和试验员共同管理勘察钻孔数据，记录岩土样品试验结果，核验地层分层后按勘察规范编制报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 项目登记 | `project_register` | 勘察项目 | 项目编号、项目名称、工程地点 |
| 钻孔记录 | `borehole_record` | 钻孔档案 | 钻孔编号、所属项目、钻孔深度 |
| 地层划分 | `stratum_layer` | 地层记录 | 所属钻孔、层序编号、层底深度 |
| 土样采集 | `soil_sample` | 土样档案 | 样品编号、取样钻孔、取样深度 |
| 室内试验 | `lab_test` | 试验记录 | 试验编号、样品编号、试验项目 |
| 原位测试 | `in_situ_test` | 测试记录 | 测试编号、测试钻孔、测试类型 |
| 岩样鉴定 | `rock_sample` | 岩样档案 | 岩样编号、取样钻孔、岩石名称 |
| 水文观测 | `groundwater_obs` | 水文记录 | 钻孔编号、初见水位、稳定水位 |
| 钻探日志 | `drilling_log` | 钻探记录 | 钻孔编号、钻进回次、进尺深度 |
| 测绘布点 | `survey_point` | 测点档案 | 测点编号、所属项目、坐标X |
| 剖面图编绘 | `profile_section` | 剖面资料 | 剖面编号、所属项目、剖面起点 |
| 层段补采申请 | `supplement_apply` | 补采申请/回执 | 回执编号、剖面编号、钻孔编号、待补层段、缺项类型 |
| 补采施工单 | `supplement_order` | 原补查单/施工单 | 单号、剖面编号、钻孔编号、待补层段、样品清单、交接状态 |
| 材料交回登记 | `material_return` | 现场材料交回记录 | 交回单号、关联补查单、现场负责人、实际样品明细 |
| 承载力分析 | `bearing_capacity` | 分析结果 | 分析对象、持力层深度、承载力特征值 |
| 物探测试 | `seismic_survey` | 物探数据 | 测线编号、测试方法、测线长度 |
| 参数统计 | `parameter_stat` | 统计成果 | 统计范围、参数名称、样本数量 |
| 勘察报告 | `survey_report` | 报告编制 | 报告编号、所属项目、报告章节 |
| 质量审查 | `quality_check` | 审查记录 | 审查对象、审查类型、审查标准 |
| 仪器标定 | `equipment_calib` | 标定记录 | 仪器名称、仪器编号、标定日期 |
| 数据归档 | `data_archive` | 归档档案 | 归档对象、归档类型、数据量 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 层段补采闭环（东线 Z8/Z9 场景）

剖面编绘遇到“实际材料不足”时的完整处理链路，领域逻辑集中在
`backend/app/services/supplement.py`，专用路由在 `backend/app/routers/supplement.py`，
前端面板在 `frontend/src/components/ProfileSupplementPanel.vue` 与
`SupplementWorkflow.vue`（挂载于剖面图编绘、地层划分、补采施工单页面及地层详情弹窗）。

种子场景（全新数据库即自带）：

- 东线剖面 `PROF-DX-01` 途经 Z7/Z8/Z9；Z8 缺 8–10m 现行可用分层：
  原记录 `Z8-04` 已撤回复核，另有核准旧段 `Z8-03-OLD`（已复核）可备选采用；
  Z8 补采施工单 `BC-Z8-810`（回执 `HC-2026-Z8-810`）已由东线外业一班领走并登记取样，
  但尚未交回实际材料。
- Z9 的 5–7m 从未采集、无任何记录，作为对照孔；Z8 材料不能给 Z9 施工单结单。

业务不变量：

- 剖面提交只消费**已核验**层段（`已复核/已核定/独立复核通过`）；采用段仍待复核或已撤回一律拦截；
  显式采用的整段必须在声明范围内连续覆盖。
- 默认提交按剖面 `working_segments` 检查现行核定段；缺段时返回缺项原因与补采回执，
  原因区分 `sampled_withdrawn`（已采但撤回，关联撤回层段与原单）与
  `never_sampled`（从未采集，无历史记录）。
- 同一待补段用幂等键 `剖面|孔号|区间` 复用正在处理的申请与施工单，不会发出两张相同施工单。
- 现场负责人从原补查单登记实际样品号与采样区间；接件人核对后可列出该单
  `received / pending / extra` 样品与 `欠交接/部分交接/已交清` 状态，任何时候可查是否欠交接。
- 地层审核员从原补查单续办，把实际交回样品登记为 `待验/已验`，不要求外业重新补查。
- 材料交回不向台账审核页（`ledger_review` 通道）推送接件通知，通道状态为已断开；
  交回只写入原单与 `workflow_event` 审计事件。
- 用核准旧段提交剖面不会改动施工单的交回/验样状态；只领单、未实际交样时不能结单或标记材料已到。
- 撤回层段可补报为新分层（Z8 场景编号 `Z8-06`）并走独立复核，之后可用 `new_approved` 计划提交剖面。

主要接口（均在 `/api` 下，交互体见 `app/routers/supplement.py`）：

```text
GET  /api/workflow/east-line                         东线场景全量看板
GET  /api/workflow/profile/{profile_id}              剖面工作流（待补段/采用记录/施工单）
POST /api/profile_section/{id}/submit                剖面提交 {mode?, adoptions?, scope_boreholes?}
POST /api/profile_section/{id}/supplement-apply       补采申请 {borehole, top?, bottom?, interval?}
GET  /api/stratum_layer/{id}/supplement              地层详情关联的原补查单与材料清单
POST /api/stratum_layer/{id}/independent-review     补报层段独立复核
GET  /api/supplement_order/{id}/materials           原单已收/未收样品与交接状态
POST /api/supplement_order/{id}/return-materials    现场材料交回登记 {field_leader, samples[]}
POST /api/supplement_order/{id}/receive-check        接件核对 {receiver, checks[]}
POST /api/supplement_order/{id}/inspect-samples      审核验样 {reviewer, inspections[]}
POST /api/supplement_order/{id}/pickup               现场领单
POST /api/supplement_order/{id}/rereport             撤回层段补报
GET  /api/notifications[?channel=ledger_review]     通知/审计事件（台账审核页无通知）
```

通用资源动作接口同样支持：`POST /api/supplement_order/{id}/actions`，
body 为 `{"action": "交回材料|接件核对|登记验样|现场领单|补报层段|结单", "context": {...}}`
（领域参数也可平铺在 action 体中）；`POST /api/profile_section/{id}/actions` 的
`提交剖面` 动作同样走消费引擎，可用 `context.mode` 选择 `legacy_approved/new_approved`。

验收脚本（89 项断言，stdlib 仅用 urllib，建议配合独立 `WORKBENCH_DB`）：

```bash
WORKBENCH_DB=/tmp/wb-verify.sqlite3 backend/.venv/bin/uvicorn app.main:app --port 8000 \
  --app-dir backend &
python3 scripts/verify_supplement_e2e.py http://127.0.0.1:8000
```

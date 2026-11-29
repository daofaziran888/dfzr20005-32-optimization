# 智慧蜂场采蜜管理平台

蜂农、采蜜队长和品控员共同管理蜂场选址、蜂群迁移与蜂蜜采收，确保每一批次蜂蜜从蜜源到灌装全程可追踪。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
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
| 蜂场选址 | `apiary_site` | 蜂场 | 地理位置、蜜源植被、通风朝向 |
| 蜂群管理 | `colony` | 蜂群 | 蜂种品系、群势框数、蜂王年龄 |
| 转场调度 | `migration` | 转场计划 | 出发蜂场、目标蜜源、转运日期 |
| 花期监测 | `floral_period` | 花期记录 | 蜜源植物、开花始日、盛花日期 |
| 病害防治 | `disease_ctrl` | 防治记录 | 病害类型、用药名称、施药剂量 |
| 蜂蜜采收 | `honey_extract` | 采收批次 | 采收日期、蜜脾数量、含水率 |
| 过滤工段 | `filter_station` | 过滤记录 | 滤网目数、过滤温度、过滤时长 |
| 浓缩工序 | `concentrate` | 浓缩记录 | 真空度设定、浓缩温度、蒸发水量 |
| 蜂蜜调配 | `blending_honey` | 调配批次 | 蜜源配比、调配日期、色泽评分 |
| 灌装产线 | `filling_line` | 灌装批次 | 瓶型规格、灌装量、封口方式 |
| 标签审核 | `label_design` | 标签方案 | 产品名称、配料表、营养成分 |
| 质量检测 | `quality_lab` | 检测报告 | 检测项目、标准限值、实测数值 |
| 成品仓储 | `warehouse_honey` | 仓储记录 | 入库温度、入库湿度、存放区域 |
| 溯源批次 | `trace_honey` | 溯源记录 | 溯源编号、关联蜂场、关联采收 |
| 有机认证 | `cert_organic` | 认证档案 | 认证标准、审核机构、取证日期 |
| 发运交付 | `shipment_honey` | 发运单 | 收货客户、物流方式、发运日期 |
| 客诉反馈 | `customer_fb` | 客诉记录 | 客诉内容、涉及批次、处理进展 |
| 设备维护 | `equip_maint` | 维护记录 | 设备名称、保养项目、保养周期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`；纯前端保留
  `frontend/src/domain/<模块>.ts`，负责各模块的业务逻辑。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 发运签收工作流（箱级库存 / 幂等签收 / 关单核销）

发运交付在通用资源接口之外，额外提供一套箱级工作流（`backend/app/services/delivery.py`、
`backend/app/routers/delivery.py`），解决重复签收、并发补装竞争和仓库扣减一致性问题。
前端「发运交付·签收工作台」（`/shipment_honey`，`DeliveryConsole.vue`）对接这些接口。

### 数据对象

| 对象 | 表 | 说明 |
| --- | --- | --- |
| 箱级库存 | `warehouse_box` | 每箱独立状态：在库 / 已锁定 / 已装车 / 已签收 / 已退回，带仓位与归属发运单 |
| 可核对出库台账 | `outbound_record` | 每次装车出库、退回重拣各留一条；签收后回写回执号，关单后置「已核销」 |
| 司机签收回执 | `signoff_receipt` | 以 `request_id` 为幂等键，重发/重复送达只回首次原回执 |

### 接口（前缀 `/api/shipments`）

| 接口 | 作用 |
| --- | --- |
| `POST /{id}/load` | 扫码装车/补装，箱级原子扣减，重复扫描幂等，他单占用整批拒绝 |
| `POST /{id}/signoff` | 司机签收，`request_id` 幂等；同键重发只回原回执，不重复扣减 |
| `POST /receipt/query` | 凭原 `request_id` 回查签收凭据（跨班/断线核对） |
| `POST /{id}/return` | 未装/未签收箱退回仓位重拣，写出库台账留痕，库存恢复在库 |
| `POST /{id}/close` | 关单核销：逐箱核对「出库台账 ↔ 已签收 ↔ 实际扣减」一致 |
| `GET /{id}/progress` | 跨班进度：已签箱、待完成箱、同仓位仍在库可装箱、回执列表 |
| `GET /ledger/outbound` | 可核对出库台账（可按 `shipment_id` 过滤） |
| `GET /warehouses/{wid}/stock` | 仓库库存对账，按状态/仓位统计实际扣减 |

### 一致性保证

- 所有多表写操作都在 `store.transaction()` 同一把可重入锁内完成，箱状态走 CAS；
  两张发运单并发补装同一仓位的箱时只有一单成功，另一单拿到明确冲突回执，总扣减不超卖。
- 发运件数与仓库实际扣减逐箱相等；部分签收不会自动耗掉余下未装车的库存。
- 进度全部落在库存/台账/回执三张表，不依赖会话；下一班凭发运单 id 即可查回
  已签箱与未完成箱，继续补装或退回。
- 关单时仍有「已装车未签收」箱或台账与实际箱不符都会被拦截。
- 对应测试见 `backend/tests/test_delivery_workflow.py`（含真实双线程竞争用例）。

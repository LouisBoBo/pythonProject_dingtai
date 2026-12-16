# 鼎泰 MES · 设备 AI 诊断服务文档

## 文档导航

| 文档 | 给谁看 | 内容 |
|------|--------|------|
| **[MES「AI诊断」接口对接说明](./mes-ai-diagnose-integration.md)** | **MES 前端 / 对接开发（优先看这个）** | 怎么调接口、字段、示例代码、验收清单 |
| **[设备故障代码采集分析方案](./设备故障代码采集分析方案.md)** | 后端 / 运维 / 对接方 | 采集链路、降噪、AI、企微、状态说明 |
| 本文下方 | 后端 / 运维 | 如何启动本中转服务、环境变量 |
| 本文「设备故障告警采集」 | 后端 / 运维、zr 对接方 | 入站 Webhook、管理接口、降噪与部署 |

---

## 调用关系（一句话）

MES 前端只调本服务的 `POST /api/equipment/ai-diagnose`；本服务再去调 Dify。前端不要碰 Dify。

详细步骤见：[mes-ai-diagnose-integration.md](./mes-ai-diagnose-integration.md)

---

## 后端：快速启动本服务

```bash
cd pythonProject_dingtai
source .dingtai_env/bin/activate
cp .env.example .env          # 首次
# 编辑 .env：DIFY_API_BASE、DIFY_API_KEY
pip install -r requirements.txt
python -m app.main
```

- Swagger：http://127.0.0.1:8000/docs  
- 探活：`GET http://127.0.0.1:8000/api/equipment/health`

### 已部署（外网，复用 Dify 已开放端口 19770）

- Base：`http://113.90.149.166:19770/dingtai-api`
- Swagger：http://113.90.149.166:19770/dingtai-api/docs
- 探活：`GET http://113.90.149.166:19770/dingtai-api/api/equipment/health`
- 诊断：`POST http://113.90.149.166:19770/dingtai-api/api/equipment/ai-diagnose`

> 由 Dify Nginx 增加独立路径 `/dingtai-api/` 反代，不改 Dify 原有 `/v1` 等路由。配置备份在服务器 `/opt/dingtai-project/backups/`。

### 环境变量

| 变量 | 说明 |
|------|------|
| `DIFY_API_BASE` | Dify 根路径，须带 `/v1`。自建若未开 TLS 用 `http://`，勿误写 `https://` |
| `DIFY_API_KEY` | 应用 API Key（`app-...`），只放服务端 |
| `DIFY_TIMEOUT_SECONDS` | 调 Dify 超时，建议 ≥ 60，默认 90 |
| `DIFY_SSL_VERIFY` | HTTPS 自签证书可设 `false`；纯 HTTP 可忽略 |
| `APP_HOST` / `APP_PORT` | 默认 `0.0.0.0:8000` |

### 给 MES 的接口摘要

- `POST /api/equipment/ai-diagnose` — AI 诊断（详见对接文档）
- `GET /api/equipment/health` — 探活

---

## 设备故障告警采集（并入本服务）

原 `pythonProject_EquipmentFailure` 独立 Node 服务的能力已并入本应用：**同一进程、同一端口**完成
「入站 → 落账 → 排队 → 降噪 → AI 诊断 → 企业微信推送」。不再需要单独的 18901 监听。

### 接口

| Method | Path | 鉴权 | 说明 |
|--------|------|------|------|
| `POST` | `/hooks/mes/alarms` | `Authorization: Bearer <token>` 或 `X-Alarm-Token` | 故障事件入站；先落账立即 200 ACK |
| `GET` | `/hooks/mes/alarms/health` | 无 | 公开探活，返回 `service=equipment-failure-service` |
| `GET` | `/api/alarms/health` | 仅本机 | 运行状态、配置、队列与统计 |
| `GET` | `/api/alarms/events?limit=20` | 仅本机 | 最近事件（含 AI 诊断 `diagnosis`） |
| `GET` | `/api/alarms/ingest-token` | 仅本机 | 读入站 token（供本机调用方） |

- 「仅本机」= 请求来源须为 `127.0.0.1`/`::1`，且 `Origin` 为空、`null` 或本地地址，否则 403。
- 入站契约与状态机保持与原服务一致：`event_id` 幂等；同设备串行、全局并发 2；同设备同码只保留最新；
  非 critical 排队超时记 `expired`；重启后 `analyzing/analyzed` 自动回队列，`pushing` 记失败不重发。
- 请求体上限 256 KiB，超限 413；token 错误 401；字段/JSON 非法 400。

### 数据目录

默认 `~/.zhongruan/equipment-failure`，可用 `ALARM_DATA_HOME` 覆盖：

```
<data_home>/
  alarms/events/*.json          # 事件账本（幂等键 = sha256(event_id)[:40]）
  runtime-state.json            # 去噪状态、计数、摘要累计
  credentials/alarm_ingest.token# 入站 token（首次启动生成，0600）
```

容器部署必须把该目录挂载为持久卷（`docker-compose.yml` 已挂 `./data:/data`，
`ALARM_DATA_HOME=/data`），否则重启会丢失账本与 token。

> 队列与摘要运行在进程内，**uvicorn 只能开单 worker**（默认启动命令即是单进程）；
> 多 worker 会各自恢复队列，导致重复分析与重复推送。

### 环境变量

| 变量 | 默认 | 说明 |
|------|------|------|
| `ALARM_INGEST_ENABLED` | `1` | `0` 时告警子系统不启动（不影响 AI 诊断） |
| `ALARM_DATA_HOME` | `~/.zhongruan/equipment-failure` | 账本 / 状态 / token 目录 |
| `ALARM_MIN_SEVERITY_TO_PUSH` | `medium` | 推送门槛 `critical/high/medium/low` |
| `ALARM_COOLDOWN_SEC` | `300` | 同设备同故障码冷却 |
| `ALARM_MAX_PUSHES_PER_EQUIPMENT_HOUR` | `4` | 单设备小时配额（critical 不受限） |
| `ALARM_QUIET_HOURS` | 空 | 如 `22:00-07:00`，跨零点，服务器本地时区 |
| `ALARM_DIGEST_INTERVAL_MIN` | `15` | 抑制摘要周期 |
| `ALARM_ACTIVE_RESET_SEC` | `1800` | 活跃故障静默超时后允许重新推送 |
| `ALARM_MAX_INFLIGHT_PER_EQUIPMENT` | `1` | 单设备在途 |
| `ALARM_MAX_INFLIGHT_GLOBAL` | `2` | 全局并发 |
| `ALARM_QUEUE_TTL_SEC` | `900` | 非 critical 排队超时 |
| `ALARM_QUEUE_MAX_PER_EQUIPMENT` | `3` | 单设备排队上限 |
| `ALARM_ANALYSIS_RETRY` | `1` | AI 失败后追加重试次数 |
| `DEVICE_ALARM_AI_DIAGNOSE_USER` | `equipment-failure` | 调 Dify 的 user 标识 |
| `DEVICE_ALARM_AI_DIAGNOSE_TIMEOUT_MS` | `90000` | 告警 AI 诊断超时 |
| `WECOM_PUSH_ENABLED` | `0` | 推送总开关 |
| `WECOM_PUSH_DRY_RUN` | `0` | `1`=只记录不真发 |
| `WECOM_PUSH_CHANNEL` | `api` | `api`=消息中心 MessagePush；`webhook`=旧企微机器人 |
| `WECOM_MSG_API_URL` | 空 | 消息中心地址，如 `http://192.168.20.236:6685/api/msg/MessagePush/Push` |
| `WECOM_MSG_API_TITLE` | `设备故障告警` | 无事件时的兜底 Title；单事件为「故障码+描述」 |
| `WECOM_MSG_API_TOKEN` | 空 | 可选鉴权；无鉴权留空 |
| `WECOM_MSG_API_TIMEOUT_SEC` | `10` | 消息中心超时秒数 |
| `WECOM_WEBHOOK_KEY` | 空 | 旧通道机器人 key（仅 `webhook` 通道使用，保留） |

告警 AI 诊断直接复用本服务已有的 `DIFY_API_BASE` / `DIFY_API_KEY` / `DIFY_SSL_VERIFY`。

### 调用方迁移（原 18901 → 本服务）

| 调用方 | 原配置 | 新配置 |
|--------|--------|--------|
| MES / 任何 Webhook 发送方 | `http://<host>:18901/hooks/mes/alarms` | `http://<host>:8000/hooks/mes/alarms`（Docker 映射为 `:9000`；子路径部署为 `.../dingtai-api/hooks/mes/alarms`） |
| `pythonProject_zr_aicoding` | `DEVICE_ALARM_WEBHOOK_URL` 指向 18901 | 指向本服务入站地址 |
| zr 取 token | 回环 `GET /api/alarms/ingest-token` | 本机运行不变；**若本服务跑在 Docker/其它主机**，管理接口非回环会 403，需在 zr 侧显式设置 `DEVICE_ALARM_INGEST_TOKEN`（从 `./data/credentials/alarm_ingest.token` 读取），且 `/status` 的远程事件列表不可用 |

> 同一路 MES 推送只能指向一个服务，避免和旧 18901 服务重复告警；切换前先停掉旧 18901 服务，
> 且不要让两个进程共用同一个 `ALARM_DATA_HOME`。
> Nginx 无需新增 `location`：现有 `/dingtai-api/` 反代已覆盖 `/dingtai-api/hooks/mes/alarms`，仅需确认
> `proxy_read_timeout` 足够（入站本身快速 ACK，队列与 AI 在后台执行）。

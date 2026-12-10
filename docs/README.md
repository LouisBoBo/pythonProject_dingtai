# 鼎泰 MES · 设备 AI 诊断服务文档

## 文档导航

| 文档 | 给谁看 | 内容 |
|------|--------|------|
| **[MES「AI诊断」接口对接说明](./mes-ai-diagnose-integration.md)** | **MES 前端 / 对接开发（优先看这个）** | 怎么调接口、字段、示例代码、验收清单 |
| 本文下方 | 后端 / 运维 | 如何启动本中转服务、环境变量 |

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

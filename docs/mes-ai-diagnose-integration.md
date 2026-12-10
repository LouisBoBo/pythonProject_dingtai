# MES「AI诊断」接口对接说明（给开发）

> 目标：维修列表点击「AI诊断」→ 调本中转服务 → 弹窗展示故障分析与解决方案。  
> **禁止**前端直连 Dify（会暴露 API Key、易遇跨域）。

---

## 1. 先搞清调用链路

```
MES 前端「AI诊断」按钮
    │
    ▼
POST 本服务 /api/equipment/ai-diagnose
    │
    ▼
本服务拼 query，带 Key 调 Dify /v1/chat-messages
    │
    ▼
取 answer → 返回 data.diagnosis → 前端弹窗展示
```

你（MES 开发）**只需要对接本服务这一个接口**。

---

## 2. 服务地址

| 环境 | Base URL | 完整诊断地址 |
|------|----------|--------------|
| 本地联调 | `http://127.0.0.1:8000` | `http://127.0.0.1:8000/api/equipment/ai-diagnose` |
| 测试/生产（当前） | `http://113.90.149.166:19770/dingtai-api` | `http://113.90.149.166:19770/dingtai-api/api/equipment/ai-diagnose` |

建议前端把地址配成环境变量，例如：

```js
// .env.development
VITE_AI_DIAGNOSE_BASE=http://127.0.0.1:8000

// .env.production
VITE_AI_DIAGNOSE_BASE=http://10.x.x.x:8000
```

联调前可先打开 Swagger 确认服务已启动：  
`http://127.0.0.1:8000/docs`

探活：

```http
GET {BaseURL}/api/equipment/health
```

返回示例：

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "difyConfigured": true,
    "difyApiBase": "http://xxx/v1"
  }
}
```

`difyConfigured` 为 `true` 再测诊断接口。

---

## 3. 诊断接口（核心）

### 3.1 基本信息

| 项 | 值 |
|----|----|
| Method | `POST` |
| Path | `/api/equipment/ai-diagnose` |
| Content-Type | `application/json` |
| 超时建议 | **≥ 60 秒**（推荐 90 秒），Dify 生成较慢 |

### 3.2 请求体

```json
{
  "repairId": 12345,
  "equipmentCode": "DR-A3",
  "equipmentName": "钻孔机A3",
  "faultDesc": "主轴异常夹刀，手动清洗夹头无果",
  "user": "mes_user_001"
}
```

字段说明：

| 字段 | 类型 | 必填 | 来源建议 | 说明 |
|------|------|------|----------|------|
| `equipmentCode` | string | **是** | 当前行设备编号 | 不能为空 |
| `faultDesc` | string | **是** | 当前行故障描述 | 不能为空 |
| `equipmentName` | string | 否 | 当前行设备名称 | 有则传，诊断更准 |
| `repairId` | number | 否 | 当前行维修单/记录 ID | 便于日志与后续落库 |
| `user` | string | 否 | 当前登录账号/工号 | 用于 Dify 用户隔离 |

> 字段名用 **camelCase**（如上）。也兼容 snake_case，但请统一用表中写法。

### 3.3 成功响应（HTTP 200 且业务成功）

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "diagnosis": "**故障分析**\n1. …\n\n**解决方案**\n1. …",
    "conversationId": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
    "messageId": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
    "repairId": 12345
  }
}
```

| 字段 | 用法 |
|------|------|
| `code` | **必须先判断**：`0` = 成功 |
| `data.diagnosis` | **弹窗展示的正文**（Markdown 文本） |
| `data.conversationId` / `messageId` | 一般不用；需要审计可存库 |
| `data.repairId` | 回传的维修 ID |

### 3.4 失败响应（仍可能是 HTTP 200）

本接口用 **业务码 `code`** 表示成败，不要只看 HTTP 状态码。

```json
{
  "code": 1,
  "message": "诊断服务暂不可用",
  "data": null
}
```

前端统一处理：

- `code !== 0` → 提示 `message`（或固定文案「诊断服务暂不可用」）
- 网络错误 / 超时 → 同样提示「诊断服务暂不可用」
- **不要阻断**维修列表其它操作

---

## 4. 用 curl 先验证（推荐开发自测）

服务启动后，在本机执行：

```bash
curl -s -m 90 -X POST 'http://127.0.0.1:8000/api/equipment/ai-diagnose' \
  -H 'Content-Type: application/json' \
  -H 'accept: application/json' \
  -d '{
    "repairId": 12345,
    "equipmentCode": "DR-A3",
    "equipmentName": "钻孔机A3",
    "faultDesc": "主轴异常夹刀，手动清洗夹头无果",
    "user": "mes_user_001"
  }'
```

期望：`code` 为 `0`，且 `data.diagnosis` 有内容。  
若 `code` 为 `1`，把返回的 `message` 和运维/后端同学排查。

---

## 5. 前端接入步骤（照着做）

### 步骤 A：维修列表加按钮

在维修列表操作列增加「AI诊断」，点击时拿到**当前行**数据。

需要至少能取到：

- 设备编号 → `equipmentCode`
- 故障描述 → `faultDesc`
- （建议）设备名称、行 ID、当前用户

### 步骤 B：点击后调用接口

交互要求：

1. 点击后按钮 / 页面进入 **loading**（禁用重复点击）
2. 请求超时设为 **90000 ms**
3. 成功：弹窗展示 `data.diagnosis`（建议用 Markdown 渲染）
4. 失败：`message.error('诊断服务暂不可用')`，关闭 loading
5. 无论成败，结束 loading

### 步骤 C：示例代码（Vue 3 + axios）

```javascript
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus' // 按你们 UI 库替换

const AI_BASE = import.meta.env.VITE_AI_DIAGNOSE_BASE || 'http://127.0.0.1:8000'

/**
 * 维修列表「AI诊断」点击处理
 * @param {object} row 当前行：需含 equipmentCode、faultDesc 等
 * @param {string} currentUser 当前登录用户账号
 */
export async function handleAiDiagnose(row, currentUser) {
  if (!row?.equipmentCode || !row?.faultDesc) {
    ElMessage.warning('当前行缺少设备编号或故障描述，无法诊断')
    return
  }

  const loading = ElMessage({
    message: 'AI 诊断中，请稍候…',
    duration: 0,
    type: 'info',
  })

  try {
    const { data } = await axios.post(
      `${AI_BASE}/api/equipment/ai-diagnose`,
      {
        repairId: row.id ?? row.repairId,
        equipmentCode: row.equipmentCode,
        equipmentName: row.equipmentName,
        faultDesc: row.faultDesc,
        user: currentUser,
      },
      {
        timeout: 90000,
        headers: { 'Content-Type': 'application/json' },
      }
    )

    if (data?.code === 0 && data?.data?.diagnosis) {
      // 简单弹窗；若有 Markdown 组件，可改为渲染 Markdown
      await ElMessageBox.alert(data.data.diagnosis, 'AI 诊断结果', {
        confirmButtonText: '关闭',
        customClass: 'ai-diagnose-dialog',
      })
    } else {
      ElMessage.error(data?.message || '诊断服务暂不可用')
    }
  } catch (err) {
    console.error('AI诊断失败', err)
    ElMessage.error('诊断服务暂不可用')
  } finally {
    loading.close()
  }
}
```

列表里绑定：

```vue
<el-button
  type="primary"
  link
  :loading="diagnoseLoading"
  @click="onDiagnose(scope.row)"
>
  AI诊断
</el-button>
```

```javascript
const diagnoseLoading = ref(false)

async function onDiagnose(row) {
  diagnoseLoading.value = true
  try {
    await handleAiDiagnose(row, store.user.account)
  } finally {
    diagnoseLoading.value = false
  }
}
```

### 步骤 D：字段映射（按你们表结构调整）

把下面「MES 字段」改成真实列名即可：

| 本接口字段 | 你们列表字段（示例，请替换） |
|------------|------------------------------|
| `repairId` | `row.id` / `row.repairId` |
| `equipmentCode` | `row.equipmentCode` / `row.eqpCode` |
| `equipmentName` | `row.equipmentName` / `row.eqpName` |
| `faultDesc` | `row.faultDesc` / `row.faultDescription` |
| `user` | 登录态里的工号/账号 |

---

## 6. 跨域说明

- 本地：本服务已开 CORS，前端直连 `http://127.0.0.1:8000` 一般可通。
- 生产：**推荐 Nginx 同域反代**，前端只请求相对路径，例如：

```nginx
# MES 前端域名下
location /ai-api/ {
    proxy_pass http://诊断服务内网IP:8000/;
    proxy_read_timeout 90s;
    proxy_connect_timeout 10s;
}
```

前端则写成：

```js
const AI_BASE = '/ai-api'  // 实际请求 /ai-api/api/equipment/ai-diagnose
```

---

## 7. 验收清单（做完请自测打勾）

- [ ] 服务已启动，`GET /api/equipment/health` 返回 `difyConfigured: true`
- [ ] curl 调用诊断接口返回 `code: 0` 且有 `diagnosis`
- [ ] 列表「AI诊断」点击有 loading
- [ ] 成功弹窗能看到故障分析 / 解决方案正文
- [ ] 故意断网或改错地址时，提示「诊断服务暂不可用」，列表仍可操作
- [ ] 请求超时 ≥ 60s，不会过早失败
- [ ] 前端代码中**没有任何** Dify API Key

---

## 8. 常见问题

| 现象 | 原因 | 处理 |
|------|------|------|
| `code: 1` 未配置 Key | 中转服务 `.env` 未配好 | 找后端检查 `DIFY_API_KEY`，重启服务 |
| 一直超时 | 超时设太短 / Dify 慢 | 前端 timeout ≥ 90000；确认网络可达 Dify |
| CORS 报错 | 跨域未反代 | 用 Nginx 同域反代，或联系后端放行域名 |
| 连不上服务 | 地址/端口错，或服务没起 | 先打开 `{BaseURL}/docs` 确认 |
| HTTP 200 但 `code: 1` | 业务失败（Dify 不可用等） | 按 `message` 提示用户，不要当成功 |

---

## 9. 相关文档入口

| 文档 | 用途 |
|------|------|
| 本文 | **MES 前端/对接开发**按此接入 |
| [README.md](./README.md) | 中转服务启动与环境变量（偏后端） |
| 在线接口文档 | 服务启动后访问 `{BaseURL}/docs` |

有疑问时，把：**请求 URL、请求 JSON、完整响应 JSON、浏览器 Network 截图**发给后端，便于定位。

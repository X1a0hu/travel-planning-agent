# 行序 Web API 与故障处理

[返回首页](../README.md) · [模型与数据源](configuration.md) · [开发与验证](development.md)

保持单进程部署。FastAPI 提供首页 `GET /` 和 `/static` 静态资源。反向代理应允许流式响应并关闭响应缓冲。重启前保存所需行程，内存会话无法跨进程恢复。

以下示例说明请求和结果的结构。金额仅用于演算，实时票价、余票、天气和上游可用性需按目标日期核实。

## 发起一次规划

向 `POST /api/chat/stream` 提交 JSON，读取返回的 SSE 事件。在 Bash 中使用 `curl -N` 可以逐帧查看结果。

```bash
curl -sSN http://127.0.0.1:8000/api/chat/stream \
  -H 'Content-Type: application/json' \
  -d '{"thread_id":"demo","run_id":"r1","message":"去杭州玩三天","max_research_steps":4}'
```

同一趟旅行沿用 `thread_id`。每次新提问换一个 `run_id`，沿用上一轮的执行编号会触发幂等检查。下面的第二次请求补充出发地，请等第一次执行结束后再发出。

```bash
curl -sSN http://127.0.0.1:8000/api/chat/stream \
  -H 'Content-Type: application/json' \
  -d '{"thread_id":"demo","run_id":"r2","message":"上海","max_research_steps":4}'
```

**HTTP 200 表示已建流。** 每帧业务数据都带有 `thread_id`、`run_id` 和 `seq`。客户端要继续读取到终态。

| 事件 | 读取内容 |
| --- | --- |
| `stage`、`planner`、`strategy` | 当前阶段、提取出的需求与规划策略 |
| `tool_start`、`tool_result`、`cards` | 工具进度、结果和展示卡片 |
| `done` | `final_answer`、`trip_request`、`query_mode`、`scenario_type`、`research_steps`、`r1_strategy`、`r1_warning`、`tool_trace` 和 `cards`。完整行程还要核对 `itinerary`、`sources` 和 `result_version`。 |
| `error` | 读取 `code` 和 `error`，保留上一次有效结果。 |

普通新建和单项重查都需要 `message`。缺失或空字符串返回 422 `INVALID_MESSAGE`，纯空白返回 400 `INVALID_MESSAGE`。普通新建时，省略编号可由服务生成，显式提供空编号会返回 422 `INVALID_ID`。`max_research_steps` 超出 1 至 20 或请求包含未定义字段时返回 422。

## 常见问题

| 情况 | 排查与操作 |
| --- | --- |
| 建流前 503 `MODEL_NOT_CONFIGURED` | 按 `action=open_settings` 打开设置，保存输入，查看响应 `detail` 和 `GET /api/status` 的 `ready`、`model`、`mcp`、`kb`、`defaults`。在设置抽屉核对模型，修正本地配置后重载，再检查就绪状态。 |
| 修改配置 | 调用 `POST /api/reload`，检查返回状态和 `ready`。若收到 503 `RELOAD_FAILED`，修正配置后重新重载，旧实例继续服务。 |
| 清除会话 | 向 `POST /api/threads/reset` 提交 `{"thread_id":"demo"}`，核对 `ok=true` 和目标编号。若收到 503 `RESET_FAILED`，该会话仍暂停接收请求，排除清理故障后重新提交重置。 |
| 上传失败 | `POST /api/kb/upload` 使用 multipart/form-data，每个文件重复使用字段 `files`。检查文件格式及错误 `detail`，成功后核对 `ok`、`result` 和 `kb`。 |

## 核对行程、费用和来源

在同一会话依次发送「去杭州玩三天」「上海」「压缩预算」。首轮只追问出发地，`missing_fields=["出发地"]`、`missing_field_codes=["origin"]`。第二轮应生成上海出发的杭州三日行程。第三轮保留人数、天数、城市及原预算上限，按同币种、同人数、同天数和同一费用范围比较。例如上限 2000 元，估算从 1800 元降至 1500 元，差额为 300 元。示例金额仅用于演算。未知费用记为 `null`，原总额缺失时列出可比较的替换项和差额。无法证明降低时保留上次有效方案。

完整规划读取 `done.itinerary.days` 的逐日活动、交通和住宿，以及 `itinerary.budget` 的 `currency`、`limit`、`estimated_total`、`traveler_count` 和费用明细 `breakdown`。请用两次结果核算差额，`done` 不提供内部比较字段 `savings` 和 `savings_items`。明确三天时要求 `day_count_source=user` 且从第 1 天连续排到第 3 天。未指定天数的复杂或多城市规划可用 `suggested`，需求中的 `travel_days` 保持 0。天数不符或证据引用悬空时返回 `INVALID_ITINERARY`，保留原结果。

按同一 `result_version` 内的 `evidence_ids` 查找 `done.sources.items` 的 `evidence_id`，结合 `category`、`target`、`queried_at`、`target_date` 和 `valid_date` 核对城市、查询时间和适用日期。区分实时查询（`live`）、参考资料（`reference`）和行程生成建议（`generated`）。失败证据仅定位问题。参考车次不能证明目标日有余票。

`aggregate_status` 取 `not_queried`（未查）、`unavailable`（全部无法核实）、`conflict`（冲突）、`partial`（部分失败）或 `ok`。并列查看 `conflicts` 各方取值，仍须检查 `failed_ids` 中的空结果和错误。保留可用的其他证据。

## 新建、恢复和单项重查

下表每行均为独立的 `POST /api/chat/stream` JSON 请求体。恢复示例假设 t1/r1 的日志完整且终态序号为 5，r-old 不存在。实际执行的帧数可变。重查示例使用独立会话，提交时请从当前 `done` 原样复制 `run_id`、`result_version` 和对应的 `evidence_id`，勿自行推算版本号。

| 操作 | 请求体 | 预期 |
| --- | --- | --- |
| 普通新建 | `{"thread_id":"t1","run_id":"r1","message":"明天从上海去杭州玩三天","max_research_steps":4}` | 200，记录执行编号 |
| 从头恢复 | `{"thread_id":"t1","run_id":"r1","after_seq":0}` | 200，补发 1 至 5 |
| 中途恢复 | `{"thread_id":"t1","run_id":"r1","after_seq":3}` | 200，补发 4、5 |
| 终态已收 | `{"thread_id":"t1","run_id":"r1","after_seq":5}` | 200，空流正常关闭 |
| 记录过期 | `{"thread_id":"t1","run_id":"r-old","after_seq":3}` | 410 RUN_EXPIRED |
| 游标超前 | `{"thread_id":"t1","run_id":"r1","after_seq":6}` | 422 INVALID_CURSOR |
| 负数游标 | `{"thread_id":"t1","run_id":"r1","after_seq":-1}` | 422 INVALID_CURSOR |
| 缺少身份 | `{"thread_id":"t1","after_seq":0}` | 422 INVALID_RESUME |
| 输入冲突 | `{"thread_id":"t1","run_id":"r1","after_seq":3,"message":"改去南京"}` | 409 RUN_CONFLICT |
| 单项重查 | `{"thread_id":"t3","run_id":"r2","message":"重查天气","retry_source":{"base_run_id":"r1","base_result_version":"v1","evidence_id":"e2"}}` | 假设 t3/r1 当前版本 v1 的 e2 为可重试的天气错误，成功返回完整新版本 |

- **新建** 时省略 `after_seq`。旧客户端可省略两个编号，由服务生成。需要恢复时在发送前固定两个编号。后续提问沿用会话编号并换用新的 `run_id`。记录有效期内，同一 `(thread_id, run_id)` 与相同输入复用原执行，异输入返回 409 RUN_CONFLICT，同会话另有执行在途返回 409 THREAD_BUSY。模型未配置返回 503 MODEL_NOT_CONFIGURED。
- **恢复连接** 时显式提交原来的两个非空编号和最后连续消费的 `seq`。SSE 的 `id` 与业务序号相同，从 1 开始。游标必须是非负整数，字符串、布尔值和 null 均无效。省略消息与轮数即可，若提供须匹配原输入与有效轮数。同时提供 `retry_source` 返回 422 `INVALID_RESUME`。补发后跟随在途流，所有恢复分支均不新增规划或来源调用。日志缺口也返回 410 RUN_EXPIRED，保留已收内容，不自动重提。
- **重查天气** 时指定同会话、新执行编号、非空消息和原结果的三个标识。仅当 `status=error`、`error.retryable=true` 且服务端能还原原查询时才可重查。缺少会话或新执行编号返回 422 `INVALID_RETRY`。只查询服务端保存的失败目标，不传工具或供应商参数。重复点击复用同一执行键。成功更新原证据槽位及聚合，保留预算和时间线。再次超时仅发 `error/TIMEOUT`，保留原版本。上下文失效返回 410 RESULT_EXPIRED，旧版本返回 409 STALE_RESULT，目标缺失或不可重试返回 422 SOURCE_NOT_RETRYABLE。鉴权失败先检查授权。

## 断流、重置和重载

已完成日志默认保留 15 分钟，最多 64 个已完成执行、16 MiB 回放数据，可能提前淘汰。重启后无法保证回放。每次执行仅有一个 `done` 或 `error` 终态。空闲心跳间隔至多 15 秒，不占序号。服务端连续 120 秒无业务进展发出 `RUN_STALLED`，心跳和回放不续期。工作台 45 秒无帧、异常 EOF、序号缺口或 125 秒无新进展时进入中断状态。验收要求为终态、HTTP 错误或中断判定后 1 秒内解除忙碌。单次工具调用的 95 秒总期限另计，涵盖初始化、重试、退避、回退及取消。

**重置会话** 会取消并等待目标会话的任务，删除其检查点、结果版本、重查上下文和回放记录，其他会话可继续。清理完成前，同会话三种请求均优先返回 409 THREAD_RESETTING。重置先开始时旧执行若未结束，仅登记一次 `error/THREAD_RESET`。重查先提交时保留已登记的 `done`，已有终态均不可改写。仅在未重置且同代次时，已建流重查提交遇到版本失配才发 `error/STALE_RESULT`，保留当前版本。重置成功后清除目标会话上下文，旧执行恢复返回 410 RUN_EXPIRED，忽略迟到帧。

`POST /api/reload` 串行读取并校验新配置，初始化候选 MCP 连接、知识库和图，再一次性切换。检查点和执行记录由进程保留，在途任务继续使用旧实例，最后一个使用者释放后关闭旧连接。知识库配置不变时复用原实例，变更时检查上传内容和去重记录能否保留。

配置无效、初始化异常、无法保留上传资料或原有连接退化（移除已连接服务、断连或工具缺失）会返回 503 `RELOAD_FAILED`。若确需停用已连接服务，请保留同名条目并设置 `enabled=false`。重载成功后仍需查看 `GET /api/status` 中各可选服务的状态。

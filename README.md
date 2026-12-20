# 山海途研 · 智能旅行规划助手

通过 LangGraph 编排旅行需求提取、澄清、攻略检索、实时工具调用与行程汇总。Web 工作台（FastAPI + 定制极简浅色前端，SSE 实时进度推送）与命令行共享同一套图。

## 在 Windows 上运行

在仓库根目录使用 PowerShell，需要 Python 3.11 或更新版本以及 `uv`。

```powershell
uv sync --extra dev
Copy-Item -LiteralPath .env.example -Destination .env
```

仅首次配置时复制模板，避免覆盖已有配置，在 `.env` 填入 `OPENAI_API_KEY`。默认走 OpenAI 官方接口（主模型 `gpt-4o-mini`，向量模型 `text-embedding-3-small`）。

如需接入**第三方 OpenAI 兼容 API**（中转站 / OneAPI / OpenRouter / DeepSeek / 阿里云百炼 / 硅基流动 / 本地 Ollama 等），在 `.env` 额外设置 `OPENAI_BASE_URL` 和 `OPENAI_MODEL` 即可，Embedding 和推理模型默认自动继承；本地无鉴权服务（如 Ollama）可仅填 `OPENAI_BASE_URL` 不填 Key。若要为多城市或复杂约束行程启用独立推理模型，设置 `REASONING_MODEL`（如 `o3-mini` 或配合 `REASONING_API_KEY` / `REASONING_BASE_URL` 混搭 `deepseek-reasoner`）。修改配置后，CLI 需重新启动，Web 可在设置中重载。

```powershell
uv run travel-web
# 或直接运行：
uv run python app.py
```

启动后浏览器打开 `http://127.0.0.1:8000`（支持 `--port 8080` 指定端口）。配置重载会保留会话和上传资料，进程重启会清空内存状态。右上角可打开侧边抽屉查看模型/MCP 实时状态、上传攻略文档、调整最大调研轮数，或一键点击「重载配置与 MCP」热重载 `.env` 与 `config/servers_config.json`（免重启终端）。

命令行支持单次查询和连续对话。

```powershell
uv run travel-agent --query "杭州有什么好玩的？"
uv run travel-agent
```

在交互模式中输入「去杭州玩三天」，助手会追问出发地。直接回答「上海」即可继续规划。`/reset` 清除当前会话，`/quit` 退出。网页端支持多会话切换与新建对话（自动分配新 `thread_id`）。重启应用会清除内存中的对话。

## 工作流程

```mermaid
flowchart TD
    start([START]) --> planner
    planner -->|信息不足| clarify --> stop([END])
    planner -->|复杂或多目的地完整行程| r1_strategy
    planner -->|快速查询或普通完整行程| research_agent
    r1_strategy --> research_agent
    research_agent -->|有工具请求且尚有轮数| execute_tools
    execute_tools -->|并发批次结果| research_agent
    research_agent -->|信息已足或到达轮数上限| synthesizer --> stop
```

- `planner` 读取历史对话和上一轮 `TripRequest`，优先提取结构化输出。新行程重置需求，澄清回复补全已有条件。缺目的地时追问目的地。只提供一个目的地时可直接查景点，完整规划需要出发地。
- `research_agent` 在快速查询中只绑定 `rag_search` 和 `gaode_poi_search`。完整规划还可使用 `train_query`、`flight_query`、`gaode_driving`、`gaode_geo`、`gaode_weather`、`gaode_hotel_search`、`lucky_day`、`web_search`。R1 缺少密钥或调用失败时，由主模型继续调研。
- `execute_tools` 并发执行同批调用，图节点对单次工具调用设置 95 秒等待超时。`tool_trace` 记录工具、参数、成功状态、耗时和返回摘要。`synthesizer` 根据本轮证据生成答复。
- `TravelAgentState.messages` 保存用户提问和最终答复或追问。内部调研消息存于 `research_messages`，每次新提问都会重置。Web 前端通过 SSE 实时展示规划阶段与工具结果，完成后可折叠展开查阅。
- 最大调研轮数统计调研模型调用次数。最后一轮即使提出新工具请求，也直接使用已有证据汇总。`invoke_travel_graph` 与 SSE 接口均设置 `recursion_limit = max(50, 2 * 轮数 + 15)`。前端抽屉滑块范围为 3 至 20，初始值为 10。Web API 显式传入 `max_research_steps` 时范围为 1 至 20，省略时读取 `DEFAULT_MAX_RESEARCH_STEPS`。图配置可设为 31，模板默认 10。

## Web API 与故障处理

以下说明依据候选代码静态核对。请求及金额示例用于说明接口，实际运行、并发时序、浏览器表现及外部来源仍待独立验证。

保持单进程部署。FastAPI 提供首页 `GET /` 和 `/static` 静态资源。反向代理应允许流式响应并关闭响应缓冲。重启前保存所需行程，内存会话无法跨进程恢复。

向 `POST /api/chat/stream` 发送 JSON。同一行程后续提问沿用 `thread_id`，省略时服务生成编号。以下命令适用于 Bash。

```bash
curl -sSN -H 'Content-Type: application/json' -d '{"thread_id":"demo","message":"去杭州玩三天","max_research_steps":4}' http://127.0.0.1:8000/api/chat/stream
```

普通创建和单项重查缺少 `message` 或传空字符串返回 422 `INVALID_MESSAGE`，纯空白返回 400 `INVALID_MESSAGE`。显式轮数越界或含未定义字段返回 422。成功建流后按 SSE 事件名读取 JSON，进度包括 `stage`、`planner`、`strategy`、`tool_start`、`tool_result`、`cards`。读取 `done` 的 `thread_id`、`final_answer`、`trip_request`、`query_mode`、`scenario_type`、`research_steps`、`r1_strategy`、`r1_warning`、`tool_trace` 和 `cards`。每帧业务数据带 `thread_id`、`run_id`、`seq`。流内异常读取 `error` 事件的 `code` 和 `error` 字符串，HTTP 200 仅说明已建流。

| 情况 | 排查与操作 |
| --- | --- |
| 建流前 503 `MODEL_NOT_CONFIGURED` | 按 `action=open_settings` 打开设置，保存输入，查看响应 `detail` 和 `GET /api/status` 的 `ready`、`model`、`mcp`、`kb`、`defaults`。在设置抽屉核对模型，修正本地配置后重载，再检查就绪状态。 |
| 修改配置 | 调用 `POST /api/reload`，检查返回状态和 `ready`。若收到 503 `RELOAD_FAILED`，修正配置后重新重载，旧实例继续服务。 |
| 清除会话 | 向 `POST /api/threads/reset` 提交 `{"thread_id":"demo"}`，核对 `ok=true` 和目标编号。若收到 503 `RESET_FAILED`，该会话仍暂停接收请求，排除清理故障后重新提交重置。 |
| 上传失败 | `POST /api/kb/upload` 使用 multipart/form-data，每个文件重复使用字段 `files`。检查文件格式及错误 `detail`，成功后核对 `ok`、`result` 和 `kb`。 |

## 结构化规划与执行恢复

### 如何核对行程和费用

在同一会话依次发送「去杭州玩三天」「上海」「压缩预算」。首轮只追问出发地，`missing_fields=["出发地"]`、`missing_field_codes=["origin"]`。第二轮应生成上海出发的杭州三日行程。第三轮保留人数、天数、城市及原预算上限，按同币种、同人数、同天数和同一费用范围比较。例如上限 2000 元，估算从 1800 元降至 1500 元，差额为 300 元。示例金额仅用于演算。未知费用记为 `null`，原总额缺失时列出可比较的替换项和差额。无法证明降低时保留上次有效方案。

完整规划读取 `done.itinerary.days` 的逐日活动、交通和住宿，以及 `itinerary.budget` 的 `currency`、`limit`、`estimated_total`、`traveler_count` 和费用明细 `breakdown`。请用两次结果核算差额，`done` 不提供内部比较字段 `savings` 和 `savings_items`。明确三天时要求 `day_count_source=user` 且从第 1 天连续排到第 3 天。未指定天数的复杂或多城市规划可用 `suggested`，需求中的 `travel_days` 保持 0。天数不符或证据引用悬空时返回 `INVALID_ITINERARY`，保留原结果。

按同一 `result_version` 内的 `evidence_ids` 查找 `done.sources.items` 的 `evidence_id`，结合 `category`、`target`、`queried_at`、`target_date` 和 `valid_date` 核对城市、查询时间和适用日期。区分实时查询（`live`）、参考资料（`reference`）和行程生成建议（`generated`）。失败证据仅定位问题。参考车次不能证明目标日有余票。

`aggregate_status` 取 `not_queried`（未查）、`unavailable`（全部无法核实）、`conflict`（冲突）、`partial`（部分失败）或 `ok`。并列查看 `conflicts` 各方取值，仍须检查 `failed_ids` 中的空结果和错误。保留可用的其他证据。

### 同一流接口的三种请求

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

- **新建**时省略 `after_seq`。旧客户端可省略两个编号。需要恢复时在发送前固定两个编号。后续提问沿用会话编号并换用新的 `run_id`。记录有效期内，同一 `(thread_id, run_id)` 与相同输入复用原执行，异输入返回 409 RUN_CONFLICT，同会话另有执行在途返回 409 THREAD_BUSY。模型未配置返回 503 MODEL_NOT_CONFIGURED。
- **恢复连接**时显式提交原来的两个非空编号和最后连续消费的 `seq`。SSE 的 `id` 与业务序号相同，从 1 开始。游标必须是非负整数，字符串、布尔值和 null 均无效。省略消息与轮数即可，若提供须匹配原输入与有效轮数。同时提供 `retry_source` 返回 422 `INVALID_RESUME`。补发后跟随在途流，所有恢复分支均不新增规划或来源调用。日志缺口也返回 410 RUN_EXPIRED，保留已收内容，不自动重提。
- **重查天气**时指定同会话、新执行编号、非空消息和原结果的三个标识。仅当 `status=error`、`error.retryable=true` 且服务端能还原原查询时才可重查。缺少会话或新执行编号返回 422 `INVALID_RETRY`。只查询服务端保存的失败目标，不传工具或供应商参数。重复点击复用同一执行键。成功更新原证据槽位及聚合，保留预算和时间线。再次超时仅发 `error/TIMEOUT`，保留原版本。上下文失效返回 410 RESULT_EXPIRED，旧版本返回 409 STALE_RESULT，目标缺失或不可重试返回 422 SOURCE_NOT_RETRYABLE。鉴权失败先检查授权。

### 断流、重置和重载

已完成日志默认保留 15 分钟，最多 64 个已完成执行、16 MiB 回放数据，可能提前淘汰。重启后无法保证回放。每次执行仅有一个 `done` 或 `error` 终态。空闲心跳间隔至多 15 秒，不占序号。服务端连续 120 秒无业务进展发出 `RUN_STALLED`，心跳和回放不续期。工作台 45 秒无帧、异常 EOF、序号缺口或 125 秒无新进展时进入中断状态。验收要求为终态、HTTP 错误或中断判定后 1 秒内解除忙碌。单次工具调用的 95 秒总期限另计，涵盖初始化、重试、退避、回退及取消。

重置会取消并等待目标会话的任务，删除其检查点、结果版本、重查上下文和回放记录，其他会话可继续。清理完成前，同会话三种请求均优先返回 409 THREAD_RESETTING。重置先开始时旧执行若未结束，仅登记一次 `error/THREAD_RESET`。重查先提交时保留已登记的 `done`，已有终态均不可改写。仅在未重置且同代次时，已建流重查提交遇到版本失配才发 `error/STALE_RESULT`，保留当前版本。重置成功后清除目标会话上下文，旧执行恢复返回 410 RUN_EXPIRED，忽略迟到帧。

`POST /api/reload` 串行读取并校验新配置，初始化候选 MCP 连接、知识库和图，再一次性切换。检查点和执行记录由进程保留，在途任务继续使用旧实例，最后一个使用者释放后关闭旧连接。知识库配置不变时复用原实例，变更时检查上传内容和去重记录能否保留。

配置无效、初始化异常、无法保留上传资料或原有连接退化（移除已连接服务、断连或工具缺失）会返回 503 `RELOAD_FAILED`。若确需停用已连接服务，请保留同名条目并设置 `enabled=false`。重载成功后仍需查看 `GET /api/status` 中各可选服务的状态。

## MCP 服务

首次配置时将 `config/servers_config.json.example` 复制为 `config/servers_config.json`，只填写获准使用的服务地址，或用 `.env` 中的 `MCP_CONFIG_PATH` 指向自己的配置。`config/servers_config.json.example` 给出远程服务的字段示例。保留下列服务名称，旅行工具按名称查找连接。

| 服务名称 | 用途 |
| --- | --- |
| `12306 Server` | 站点代码、火车票 |
| `Gaode Server` | 景点、酒店、天气、地理编码、自驾 |
| `bazi Server` | 农历和黄历 |
| `flight Server` | 国内航班 |
| `biying Server` | 联网搜索 |

顶层 `mcp_servers` 是服务列表。每个条目设置 `name`、`transport` 和 `enabled`。`sse` 和 `streamable_http` 使用 `url` 及可选的 `headers`，`stdio` 使用 `command`、`args` 及可选的 `env`。省略传输时，有 `command` 推断为 `stdio`，否则为 `sse`。模板五个 URL 均为空，前四项启用但未配置，最后一项禁用。健康检查会连接已配置的服务，可能启动本地子进程，请先核实命令、参数和授权。

```powershell
uv run python check_mcp_health.py
```

输出包含 `transport`、`status`、`tools_count`、`sample_tools` 和 `error`。四种状态为 `connected`（已连接）、`unconfigured`（未配置）、`disabled`（已禁用）和 `failed`（连接失败）。Web 服务在 FastAPI 生命周期内复用 MCP 连接与攻略知识库，改配置后可在右侧抽屉一键热重载。

检查输出中 `unconfigured` 项的地址或命令，按需启用 `disabled` 项。对 `failed` 项核对协议、网络和凭据，分享错误前移除密钥、请求头和敏感参数。不带 `--probe` 时脚本仅初始化连接并列出工具，`connected` 无法证明业务查询成功。

### 可选来源与显式业务探测

候选代码中，`Travel Public Sources` 通过本地 stdio 模块 `travel_agent.tools.public_mcp` 提供两个只读工具。桥接本身不另计来源。下表列出代码中的检查条件和返回署名。当前缺少授权及联网核验记录，模板仅列既有服务。完成核验前保持新增来源关闭，不执行探测。

| 工具 | 适用范围与子进程环境检查 | 条款与署名 |
| --- | --- | --- |
| `open_meteo_weather` | 检查 `OPEN_METEO_ENABLED` 是否为字符串 `1`，否则返回 `DISABLED`。按 `city` 唯一匹配中国城市，`target_date` 为北京时间当天至第 16 天（含当天）的 ISO 日期。查询日最高、最低气温。 | 免费端点限获准的非商业用途。核对 [Open-Meteo 条款](https://open-meteo.com/en/terms)和[地理编码说明](https://open-meteo.com/en/docs/geocoding-api)，保留 Weather data by Open-Meteo.com (CC BY 4.0), location by GeoNames。 |
| `wikidata_destination` | `WIKIDATA_USER_AGENT` 应含应用名、版本及真实联系邮箱或 HTTPS 联系页。非 ASCII 或缺少 `@` 和 `https://` 时返回 `NOT_CONFIGURED`。按 `city` 搜索唯一匹配的中文城市实体。 | 核对 [Wikidata 数据访问说明](https://www.wikidata.org/wiki/Wikidata:Data_access)和 [User-Agent 政策](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy)，保留 Wikidata (CC0) 和实体链接。 |

接入前逐项记录授权依据、核验日期、用途、署名、当前配额、请求标识和可达性。核对本地解释器与 stdio 子进程的 `env`，只向获准上游发送必要字段，遵守限流与 `Retry-After`。发现工具不代表已启用对应上游。

授权且配置完成后，按需选择一条命令。前两条分别查询杭州当天（北京时间）的天气、杭州目的地资料，第三条依次探测两项。业务探测可能产生外部请求并消耗配额。

```powershell
uv run --frozen python check_mcp_health.py --probe weather
uv run --frozen python check_mcp_health.py --probe destination
uv run --frozen python check_mcp_health.py --probe all
```

检查输出的 `statuses`、`server`、`tools/list` 和 `tools/call`。未发现工具时记录 `called=false`。即使 `called=true`，仍须检查 `result.status`、目标、日期、返回数据或错误。任一所选项未取得 `ok` 时脚本返回退出码 1。探测报告只摘录部分字段，独立验收还需关联真实上游响应、行程和页面展示。

## 攻略知识库

默认资料位于 `data/travel_docs/`。配置好 `OPENAI_API_KEY`（或 `EMBEDDING_*` / 第三方 `OPENAI_BASE_URL`）且 `EMBEDDING_MODEL` 非空时，可将 TXT、MD、PDF 或 CSV 分块、通过 OpenAI 兼容向量接口生成向量并写入本地 Chroma 集合 `travel_knowledge`。若所用第三方服务不提供向量接口，可将 `EMBEDDING_MODEL` 留空以自动回退到本地文本检索。

```powershell
uv run python scripts/build_kb.py
uv run python scripts/build_kb.py --source data/travel_docs/sample_guides.txt
uv run python scripts/build_kb.py --source data/travel_docs --force
```

普通构建跳过已有分块。目录文件和上传文件先按攻略分节，再按 `RAG_CHUNK_SIZE` 和 `RAG_CHUNK_OVERLAP` 分块。多城资料建议每城用一个一级标题（如 `# 上海旅游攻略`、`# 南京旅游攻略`），也可用独占一行的 `---` 分隔。城市、标题和来源会随分块保留。

原有 `travel_knowledge` 集合可直接查询，无须清空、迁移或强制重建。旧分块缺少元数据时，检索会尽量从正文标题和来源文件名识别城市。普通增量构建只追加新分块，分节边界变化时可能产生新块。`--force` 按指定来源重新嵌入并移除该集合中已不属于来源的旧分块，其中可能包括网页上传的资料。更换向量维度时使用新的 `CHROMA_PERSIST_DIR`。磁盘向量库可跨进程重启复用。

**上传前请确认向量服务地址。** 上传时是否使用向量服务取决于 `has_embedding_model`。即使未填写密钥，只要 `EMBEDDING_MODEL` 非空且配置了兼容端点（`EMBEDDING_BASE_URL` 或继承的 `OPENAI_BASE_URL`），上传文档的文本分块仍可能发送到该服务。若只需本地文本检索，请在 `.env` 中显式设置 `EMBEDDING_MODEL=`，确认配置生效后再上传。此时上传内容进入当前进程的文本缓存。

在网页侧边栏选择或拖入文件即可开始导入。相同文件名和内容在同一进程中只处理一次。侧边栏显示当前模式和来源。

### 混合检索与本地降级

规划工具 `rag_search` 和直接调用 `TravelRAG.search` 使用同一条检索链路。即使向量库可用，也会一起检索本地攻略。系统按目的地排除异地内容，结合景点名称、美食、交通、住宿、预约等需求排序，合并重复片段后再取前 k 条。例如「上海南京路步行街」中的「南京路」按街名处理，不会切换到南京市。

在异步代码中可直接查询内置资料：

```python
from travel_agent.tools import TravelRAG

rag = TravelRAG()
result = await rag.search("南京博物院怎么预约", k=1)
if result.hits:
    print(result)
```

示例首条会显示 `sample_guides.txt`、南京旅游攻略及实名预约说明。`search` 不传 `k` 时使用 `RAG_SEARCH_K`（默认 4）。结果是可当作字符串使用的 `SearchText`，每条展示来源、可用标题和命中段落摘要，长文从匹配处选取上下文。`hits` 是实际展示的条数；无匹配时为 0，规划工具返回 `EMPTY_RESULT`，不把提示语当作攻略。

未配置 Embedding、未建库、向量服务异常、召回为空或候选不相关时，仍会查询 `TRAVEL_DOCS_DIR` 下的 TXT、MD、PDF、CSV 和当前实例已导入的上传分块。每次检索检查文件状态，只重新解析新增或修改的文件，删除后下次查询即移出本地缓存。**本地刷新不会改写 Chroma**：已持久化的旧分块仍可能被召回；如需从库中删除，请先核对上面的 `--force` 影响范围。

## 配置项

| `.env` 配置 | 默认值或说明 |
| --- | --- |
| `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_TEMPERATURE` | 主模型密钥、端点（留空走 OpenAI 官方，填写即切第三方兼容 API）、`gpt-4o-mini`、默认留空不传 `temperature` |
| `OPENAI_EXTRA_HEADERS`、`LLM_TIMEOUT`、`LLM_MAX_RETRIES` | 附加 JSON 请求头（如 OpenRouter 头）、60 秒、最多重试 2 次 |
| `REASONING_MODEL`、`REASONING_API_KEY`、`REASONING_BASE_URL`、`REASONING_MAX_TOKENS` | 可选独立推理模型（留空由主模型直出；只填模型名时自动继承主配置，也可填独立 Key/URL 混搭如 DeepSeek R1） |
| `EMBEDDING_MODEL`、`EMBEDDING_API_KEY`、`EMBEDDING_BASE_URL`、`EMBEDDING_CHECK_CTX_LENGTH` | `text-embedding-3-small`（留空则降级本地文本检索）；Key/URL 默认继承主配置，第三方 URL 自动关闭 token ID 预分词 |
| `CHROMA_PERSIST_DIR`、`TRAVEL_DOCS_DIR` | `data/travel_vectordb`、`data/travel_docs` |
| `RAG_CHUNK_SIZE`、`RAG_CHUNK_OVERLAP`、`RAG_SEARCH_K`、`RAG_BATCH_SIZE` | 分块 500 字符、重叠 80 字符、默认取 4 条、每批 10 块 |
| `MCP_CONFIG_PATH`、`MCP_TOOL_TIMEOUT`、`MCP_MAX_RETRIES` | `config/servers_config.json`、60 秒、最多重试 2 次 |
| `DEFAULT_MAX_RESEARCH_STEPS` | CLI 和图的默认调研轮数，初始值 10 |
| `LANGCHAIN_TRACING_V2`、`LANGCHAIN_API_KEY` | 可选 LangSmith 追踪，默认关闭 |

### 第三方与本地配置

只在本机填写凭据。推理和向量模型默认继承主服务配置。仅更换端点可能沿用主密钥，仅填写独立密钥会使用官方端点。跨服务商时请核对密钥和端点的配对。以下示例适用于已启动且无需鉴权的本地兼容服务。

```dotenv
OPENAI_API_KEY=
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_MODEL=qwen2.5:14b
EMBEDDING_MODEL=
```

## 仓库结构

```text
app.py                          Web 工作台便捷启动入口（等价于 travel-web）
check_mcp_health.py             MCP 健康检查
langgraph.json                  Studio 图入口
pyproject.toml / uv.lock        依赖、锁文件与 travel-agent / travel-web 命令
config/                         MCP 配置及示例
data/travel_docs/               示例攻略（11 城内置攻略）
scripts/build_kb.py             构建本地向量库
src/travel_agent/
  config.py / prompts.py        设置、模型工厂与提示词
  cli.py                        单次查询与交互会话
  web/
    server.py                   FastAPI 接口、热重载与 LangGraph SSE 流式服务
    static/                     极简浅色工作台前端（HTML / CSS / 离线 Markdown / JS）
  graph/
    state.py / routing.py       状态定义、行程分类与条件边
    nodes.py / builder.py       节点实现、编译和调用入口
  tools/
    mcp_client.py / rag.py      MCPManager 与 TravelRAG
    r1.py                       ReasoningPlanner（复杂推理模型）
    airports.py / travel_tools.py 机场代码、参数标准化与工具装配
tests/                          图端到端、路由、配置、工具与 Web SSE 测试
```

`build_travel_graph` 可注入模型、R1、MCP、RAG、工具和检查点存储，默认使用 `MemorySaver`。传入 `checkpointer=False` 可交由 LangGraph API 管理会话。Studio 使用 `langgraph.json` 中的 `travel_agent` 图，工厂为 `make_studio_graph`。模型在建图时初始化。

## 测试

```powershell
uv sync --extra dev
uv run pytest -v
```

`tests/test_routing.py` 检查往返、多城市与澄清路由。`tests/test_graph.py` 将测试模型与工具注入真实编译图，覆盖公开对话隔离、并发、失败降级及轮数上限。`tests/test_tools.py` 使用临时资料、离线向量和本地 stdio MCP 子进程验证工具及存储。这些离线测试无需在线服务密钥。

### 工作台测试条件

`tests/test_workbench.py` 包含以下用例。查看 pytest 报告时请单独核对跳过项，离线结果不能替代真实服务验收。

| 用例 | 运行条件与跳过规则 |
| --- | --- |
| 原生 ES 模块 | 准备 Node.js 18.19+。在 PATH 中找不到 `node` 时，调用 JavaScript 的用例跳过。版本过低可能导致执行失败。 |
| 离线浏览器 `test_browser_workbench` | 使用 Python Playwright 和 Chromium，通过进程内 ASGI 应用模拟断流，无需启动独立服务。无法导入 `playwright.async_api` 时跳过。已安装 Playwright 但缺少 Chromium 时，浏览器启动会失败。 |
| 真实服务 `test_live_workbench` | 仅在获准上传文件和调用真实模型的隔离服务上运行。准备 Python Playwright 和 Chromium，启动服务后将 `TRAVEL_WORKBENCH_QA_PORT` 设为其数字端口。用例访问 `http://127.0.0.1:<端口>/`，分别在 375、768、1440px 下上传攻略并进行多轮规划。端口变量未设置或为空时三项均跳过。设置后缺少 Playwright、Chromium 或服务不可达会导致失败。 |

## 验收证据索引

冻结后由独立验收人员在仓库外以 `snapshot_hash / criteria_id / case_id` 索引证据，归档清单绑定不可变候选 H 的实际哈希及脱敏文件位置。下表定义查找范围，不代表已有验收结果。

| 编号 | 应归档的证据 |
| --- | --- |
| AC-01 | Web 与 CLI 三轮对话、逐日结构、证据引用、预算差额及无天数路由 |
| AC-02 | 375、768、1440px 真实浏览器截图及操作记录，含焦点、切换、上传、打印与减少动态效果 |
| AC-03 | 两个独立新增上游的授权、真实请求时间、脱敏响应、行程及页面关联，至少一组关联 MCP `tools/list`、`tools/call` 与上游响应 |
| AC-04 | 故障注入、同日跨城市、冲突与超时、全部失败、参考日期及单项重查的页面记录 |
| AC-05 | 幂等、恢复、唯一终态、重置竞争、503、超时与退出加载的时序和调用计数 |
| AC-06 | 基线与候选逐例回归差异、两个 Web 启动入口、CLI、Studio、旧接口、日期边界、知识库和重载 |
| AC-07 | README 与模板核对、测试覆盖、替代清单、引用搜索和回归记录，以及七项证据版本核对 |

每条记录包含 `case_id`、`criteria_ids`、`snapshot_hash`、环境、命令或步骤、输入、预期、实际、差异、时间、状态和脱敏 `evidence_refs`。状态限 PASS、FAIL、BLOCKED、NOT_RUN。未执行记 NOT_RUN，授权或证据缺失、版本不符记 BLOCKED。模拟和健康检查不能替代真实业务记录。仅在确认已有替代、无引用且回归通过后清理旧实现。H 变化后重新取得全部七项证据，只有同一 H 上七项均独立实测通过且证据齐全才可建议放行。

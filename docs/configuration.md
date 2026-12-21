# 行序的模型与数据源

[返回首页](../README.md) · [Web API](api.md) · [开发指南](development.md)

基本规划需要一个对话模型。独立推理、向量检索和实时查询可以分别配置。所有相对路径按项目根目录解析，环境变量示例见 [`.env.example`](../.env.example)。

## 模型和密钥

- **对话模型**负责理解需求、调用工具和生成行程。默认使用 OpenAI 的 `gpt-4o-mini`。使用其他兼容服务时，填写该服务的 `OPENAI_BASE_URL`、`OPENAI_MODEL` 和所需的 `OPENAI_API_KEY`。
- **推理模型**用于多城市或复杂约束的策略规划。设置 `REASONING_MODEL` 后可以复用主服务，也可以用 `REASONING_API_KEY` 和 `REASONING_BASE_URL` 单独配置。未配置或调用失败时，由主模型继续规划。
- **向量模型**用于嵌入和检索攻略。主服务不提供向量接口时，可以指定独立的 `EMBEDDING_*` 配置，或设置 `EMBEDDING_MODEL=` 使用本地文本检索。

只在本机填写凭据，不要提交 `.env` 和 `config/servers_config.json`。推理和向量服务默认继承主服务配置。仅更换端点时可能沿用主密钥，仅填写独立密钥时会使用 OpenAI 官方端点。切换服务商时，请同时核对密钥与地址。

### 本地模型

以下示例假设本机已启动兼容服务、安装了指定模型并且无需鉴权。请按实际服务调整模型名和端口。

```dotenv
OPENAI_API_KEY=
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_MODEL=qwen2.5:14b
EMBEDDING_MODEL=
```

更新配置后，重启命令行会话，或在网页的 **设置 → 重载配置与 MCP** 中应用。重载失败时旧实例继续工作，详见 [重置和重载](api.md#断流重置和重载)。

## 环境变量

| 变量 | 默认值和用途 |
| --- | --- |
| `OPENAI_API_KEY`、`OPENAI_BASE_URL` | 对话模型密钥和服务地址。地址留空时使用 OpenAI 官方接口。 |
| `OPENAI_MODEL`、`OPENAI_TEMPERATURE` | 默认 `gpt-4o-mini`。温度留空时不传 `temperature`。 |
| `OPENAI_EXTRA_HEADERS` | 附加请求头，使用 JSON 对象。 |
| `LLM_TIMEOUT`、`LLM_MAX_RETRIES` | 模型请求超时 60 秒，最多重试 2 次。 |
| `REASONING_MODEL`、`REASONING_MAX_TOKENS` | 独立推理模型和输出上限，默认留空。 |
| `REASONING_API_KEY`、`REASONING_BASE_URL` | 独立推理服务的密钥和端点。 |
| `EMBEDDING_MODEL` | 默认 `text-embedding-3-small`。留空时使用本地文本检索。 |
| `EMBEDDING_API_KEY`、`EMBEDDING_BASE_URL` | 独立向量服务的密钥和端点。 |
| `EMBEDDING_CHECK_CTX_LENGTH` | 留空时自动判断，使用第三方地址时默认关闭 token ID 预分词。 |
| `CHROMA_PERSIST_DIR`、`TRAVEL_DOCS_DIR` | 默认 `data/travel_vectordb` 和 `data/travel_docs`。 |
| `RAG_CHUNK_SIZE`、`RAG_CHUNK_OVERLAP` | 每块 500 字符，相邻块重叠 80 字符。 |
| `RAG_SEARCH_K`、`RAG_BATCH_SIZE` | 默认取 4 条，每批处理 10 块。 |
| `MCP_CONFIG_PATH` | 默认 `config/servers_config.json`。 |
| `MCP_TOOL_TIMEOUT`、`MCP_MAX_RETRIES` | 工具请求超时 60 秒，最多重试 2 次。单次工具调用另有 95 秒总期限。 |
| `DEFAULT_MAX_RESEARCH_STEPS` | 调研轮数默认 10。界面可选 3 至 20，Web 请求显式填写时支持 1 至 20。 |
| `LANGCHAIN_TRACING_V2`、`LANGCHAIN_API_KEY` | 可选 LangSmith 追踪，默认关闭。 |

## MCP 服务

首次使用时，将 [服务模板](../config/servers_config.json.example) 复制到 `config/servers_config.json`，或用 `MCP_CONFIG_PATH` 指定自己的配置。只填写获准使用的地址。工具按名称查找服务，请保留下表中的拼写。

| 服务名称 | 用途 |
| --- | --- |
| `12306 Server` | 站点代码、火车票 |
| `Gaode Server` | 景点、酒店、天气、地理编码、自驾 |
| `bazi Server` | 农历和黄历 |
| `flight Server` | 国内航班 |
| `biying Server` | 联网搜索 |

顶层 `mcp_servers` 是服务列表。每个条目设置 `name`、`transport` 和 `enabled`。`sse` 和 `streamable_http` 使用 `url` 及可选的 `headers`，`stdio` 使用 `command`、`args` 及可选的 `env`。省略传输时，有 `command` 推断为 `stdio`，否则为 `sse`。模板五个 URL 均为空，前四项启用但未配置，最后一项禁用。健康检查会连接已配置的服务，可能启动本地子进程，请先核实命令、参数和授权。

```powershell
uv run --locked python check_mcp_health.py
```

输出包含 `transport`、`status`、`tools_count`、`sample_tools` 和 `error`。四种状态为 `connected`（已连接）、`unconfigured`（未配置）、`disabled`（已禁用）和 `failed`（连接失败）。Web 服务在 FastAPI 生命周期内复用 MCP 连接与攻略知识库，改配置后可在设置中重载。

检查输出中 `unconfigured` 项的地址或命令，按需启用 `disabled` 项。对 `failed` 项核对协议、网络和凭据，分享错误前移除密钥、请求头和敏感参数。不带 `--probe` 时脚本仅初始化连接并列出工具，`connected` 无法证明业务查询成功。

### 可选来源与业务探测

`Travel Public Sources` 通过本地 stdio 模块 [`travel_agent.tools.public_mcp`](../src/travel_agent/tools/public_mcp.py) 提供两个只读工具。桥接本身不另计来源。示例配置未启用这两个上游，仓库也未附授权和联网验收记录。完成核验前请保持关闭。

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

可以直接检索 [内置攻略](../data/travel_docs/sample_guides.txt)，也可以从首页或设置中上传 TXT、MD、PDF 和 CSV。同一进程内，相同文件名和内容只处理一次。设置中会显示当前检索模式和已有资料。

> **先核对文档将发往哪里。** 当 `EMBEDDING_MODEL` 非空并且存在可用的密钥或端点时，上传文件的文本分块可能被发送给向量服务。即使未填写密钥，`EMBEDDING_BASE_URL` 或继承的 `OPENAI_BASE_URL` 也可能启用向量检索。若只需文本检索，显式设置 `EMBEDDING_MODEL=` 并确认配置生效。此时上传资料保存在当前进程的内存中。规划时，相关检索结果仍会交给对话模型。

### 构建本地向量库

配置好向量服务后，在仓库根目录执行以下命令之一。前两条分别读取整个资料目录、单份示例文件。

```bash
uv run --locked python scripts/build_kb.py
uv run --locked python scripts/build_kb.py --source data/travel_docs/sample_guides.txt
```

普通构建跳过已有分块。目录文件和上传文件先按攻略分节，再按 `RAG_CHUNK_SIZE` 和 `RAG_CHUNK_OVERLAP` 分块。多城资料建议每城用一个一级标题（如 `# 上海旅游攻略`、`# 南京旅游攻略`），也可用独占一行的 `---` 分隔。城市、标题和来源会随分块保留。

**重建前检查来源和备份。** 下面的命令会移除 `travel_knowledge` 集合中不属于当前来源的旧分块，其中可能包括网页上传的资料。更换向量维度时，请指定新的 `CHROMA_PERSIST_DIR`。

```bash
uv run --locked python scripts/build_kb.py --source data/travel_docs --force
```

旧集合可以直接查询，磁盘向量库可跨进程使用。旧分块缺少元数据时，检索会尽量从正文标题和来源文件名识别城市。普通增量构建只追加新分块，分节边界变化时可能产生新块。

### 混合检索与本地降级

规划工具 `rag_search` 和直接调用 `TravelRAG.search` 使用同一条检索链路。即使向量库可用，也会一起检索本地攻略。系统按目的地排除异地内容，结合景点名称、美食、交通、住宿、预约等需求排序，合并重复片段后再取前 k 条。例如「上海南京路步行街」中的「南京路」按街名处理，不会切换到南京市。

在项目的 Python 环境下运行这个示例。它显式停用向量模型，直接查询本地资料。

```python
import asyncio

from travel_agent.config import Settings
from travel_agent.tools import TravelRAG


async def main():
    rag = TravelRAG(settings=Settings(_env_file=None, embedding_model=""))
    result = await rag.search("南京博物院怎么预约", k=1)
    if result.hits:
        print(result)


asyncio.run(main())
```

示例首条会显示 `sample_guides.txt`、南京旅游攻略及实名预约说明。`search` 不传 `k` 时使用 `RAG_SEARCH_K`（默认 4）。结果是可当作字符串使用的 `SearchText`，每条展示来源、可用标题和命中段落摘要，长文从匹配处选取上下文。`hits` 是实际展示的条数。无匹配时为 0，规划工具返回 `EMPTY_RESULT`，不把提示语当作攻略。

未配置 Embedding、未建库、向量服务异常、召回为空或候选不相关时，仍会查询 `TRAVEL_DOCS_DIR` 下的 TXT、MD、PDF、CSV 和当前实例已导入的上传分块。每次检索检查文件状态，只重新解析新增或修改的文件，删除后下次查询即移出本地缓存。本地文件刷新后，Chroma 中已持久化的旧分块仍可能被召回。如需从库中删除，请先核对上面的 `--force` 影响范围。

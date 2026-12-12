# 智能旅行规划助手

通过 LangGraph 编排旅行需求提取、澄清、攻略检索、实时工具调用与行程汇总。Web 工作台（FastAPI + 定制极简浅色前端，SSE 实时进度推送）与命令行共享同一套图。

## 在 Windows 上运行

在仓库根目录使用 PowerShell，需要 Python 3.11 或更新版本以及 `uv`。

```powershell
uv sync --extra dev
Copy-Item -LiteralPath .env.example -Destination .env
```

首次配置时复制模板，在 `.env` 填入 `OPENAI_API_KEY`。默认走 OpenAI 官方接口（主模型 `gpt-4o-mini`，向量模型 `text-embedding-3-small`）。

如需接入**第三方 OpenAI 兼容 API**（中转站 / OneAPI / OpenRouter / DeepSeek / 阿里云百炼 / 硅基流动 / 本地 Ollama 等），在 `.env` 额外设置 `OPENAI_BASE_URL` 和 `OPENAI_MODEL` 即可，Embedding 和推理模型默认自动继承；本地无鉴权服务（如 Ollama）可仅填 `OPENAI_BASE_URL` 不填 Key。若要为多城市或复杂约束行程启用独立推理模型，设置 `REASONING_MODEL`（如 `o3-mini` 或配合 `REASONING_API_KEY` / `REASONING_BASE_URL` 混搭 `deepseek-reasoner`）。修改配置后重启应用。

```powershell
uv run travel-web
# 或直接运行：
uv run python app.py
```

启动后浏览器打开 `http://127.0.0.1:8000`（支持 `--port 8080` 指定端口）。右上角可打开侧边抽屉查看模型/MCP 实时状态、上传攻略文档、调整最大调研轮数，或一键点击「重载配置与 MCP」热重载 `.env` 与 `config/servers_config.json`（免重启终端）。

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
- `execute_tools` 并发执行同批调用，每个调用最多等待 95 秒。`tool_trace` 记录工具、参数、成功状态、耗时和返回摘要。`synthesizer` 根据本轮证据生成答复。
- `TravelAgentState.messages` 保存用户提问和最终答复或追问。内部调研消息存于 `research_messages`，每次新提问都会重置。Web 前端通过 SSE 实时展示每一步节点进展与并发工具结果，完成后可折叠展开查阅。
- 最大调研轮数统计调研模型调用次数。最后一轮即使提出新工具请求，也直接使用已有证据汇总。`invoke_travel_graph` 与 SSE 接口均设置 `recursion_limit = max(50, 2 * 轮数 + 15)`。前端抽屉滑块范围为 3 至 20，初始值为 10。

## MCP 服务

编辑 `config/servers_config.json`，或用 `.env` 中的 `MCP_CONFIG_PATH` 指向自己的配置。`config/servers_config.json.example` 给出远程服务的字段示例。保留下列服务名称，旅行工具按名称查找连接。

| 服务名称 | 用途 |
| --- | --- |
| `12306 Server` | 站点代码、火车票 |
| `Gaode Server` | 景点、酒店、天气、地理编码、自驾 |
| `bazi Server` | 农历和黄历 |
| `flight Server` | 国内航班 |
| `biying Server` | 联网搜索 |

顶层 `mcp_servers` 是服务列表。每个条目设置 `name`、`transport` 和 `enabled`。`sse` 和 `streamable_http` 使用 `url` 及可选的 `headers`，`stdio` 使用 `command`、`args` 及可选的 `env`。默认五台服务的 URL 均为空。

```powershell
uv run python check_mcp_health.py
```

输出包含 `transport`、`status`、`tools_count`、`sample_tools` 和 `error`。四种状态为 `connected`（已连接）、`unconfigured`（未配置）、`disabled`（已禁用）和 `failed`（连接失败）。Web 服务在 FastAPI 生命周期内复用 MCP 连接与攻略知识库，改配置后可在右侧抽屉一键热重载。

## 攻略知识库

默认资料位于 `data/travel_docs/`。配置好 `OPENAI_API_KEY`（或 `EMBEDDING_*` / 第三方 `OPENAI_BASE_URL`）且 `EMBEDDING_MODEL` 非空时，可将 TXT、MD、PDF 或 CSV 分块、通过 OpenAI 兼容向量接口生成向量并写入本地 Chroma 集合 `travel_knowledge`。若所用第三方服务不提供向量接口，可将 `EMBEDDING_MODEL` 留空以自动回退到本地文本检索。

```powershell
uv run python scripts/build_kb.py
uv run python scripts/build_kb.py --source data/travel_docs/sample_guides.txt
uv run python scripts/build_kb.py --source data/travel_docs --force
```

普通构建跳过已有分块。`--force` 按指定来源重新嵌入并移除该集合中已不属于来源的旧分块，其中可能包括网页上传的资料。更换向量维度时使用新的 `CHROMA_PERSIST_DIR`。磁盘向量库可跨进程重启复用。

网页侧边栏中选择文件，点击「导入所选文件」即可增量入库。相同文件名和内容在同一进程中只处理一次。未建向量库时，`TravelRAG` 可通过本地 TXT/MD 进行文本匹配。无密钥时上传的文档加入当前进程的文本缓存，侧边栏显示当前模式和来源。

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

### 常见第三方 API `.env` 示例

```dotenv
# 示例 1：OpenAI 官方（最简配置）
OPENAI_API_KEY=sk-xxx

# 示例 2：第三方中转站 / OpenRouter / 硅基流动 / 百炼（一处修改全局生效）
OPENAI_API_KEY=sk-third-party
OPENAI_BASE_URL=https://openrouter.ai/api/v1
OPENAI_MODEL=openai/gpt-4o-mini
OPENAI_EXTRA_HEADERS={"HTTP-Referer":"https://example.com","X-Title":"travel-agent"}

# 示例 3：混搭服务商（OpenAI 主模型 + DeepSeek R1 复杂推理）
OPENAI_API_KEY=sk-openai
REASONING_MODEL=deepseek-reasoner
REASONING_API_KEY=sk-deepseek
REASONING_BASE_URL=https://api.deepseek.com/v1

# 示例 4：本地 Ollama（免 Key，不支持远程向量时把 EMBEDDING_MODEL 留空即可本地检索）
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

`tests/test_routing.py` 检查往返、多城市与澄清路由。`tests/test_graph.py` 将测试模型与工具注入真实编译图，覆盖公开对话隔离、并发、失败降级及轮数上限。`tests/test_tools.py` 使用临时资料、离线向量和本地 stdio MCP 子进程验证工具及存储。测试无需在线服务密钥。

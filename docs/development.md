# 行序开发与验证

[返回首页](../README.md) · [模型与数据源](configuration.md) · [Web API](api.md) · [运行测试](#运行测试)

## 工作流程

网页和 CLI 通过 [同一张 LangGraph 图](../src/travel_agent/graph/builder.py) 处理请求。只问一个城市有哪些景点时可以直接查询。带天数、预算或多个目的地的完整规划需要出发地。

```mermaid
flowchart TD
    start([收到需求]) --> planner[提取需求 planner]
    planner -->|信息不足| clarify[追问 clarify] --> stop([回复用户])
    planner -->|复杂或多城市行程| strategy[策略规划 r1_strategy]
    planner -->|快速查询或普通行程| research[调研 research_agent]
    strategy --> research
    research -->|需要工具且还有轮数| tools[并发查询 execute_tools]
    tools --> research
    research -->|信息已足或达到轮数上限| summary[汇总与校验 synthesizer]
    summary -->|按城市和日期补查天气| dates[补全资料 complete_dates]
    dates --> stop
    summary -->|无需补查| stop
```

- `planner` 读取历史对话和上一轮 `TripRequest`，优先提取结构化输出。新行程重置需求，澄清回复补全已有条件。缺目的地时追问目的地。只提供一个目的地时可直接查景点，完整规划需要出发地。
- `research_agent` 在快速查询中只绑定 `rag_search` 和 `gaode_poi_search`。完整规划还可使用 `train_query`、`flight_query`、`gaode_driving`、`gaode_geo`、`gaode_weather`、`gaode_hotel_search`、`lucky_day`、`web_search`。独立推理模型未配置或调用失败时，由主模型继续调研。
- `execute_tools` 并发执行同批调用，图节点对单次工具调用设置 95 秒等待超时。`tool_trace` 记录工具、参数、成功状态、耗时和返回摘要。`synthesizer` 根据本轮证据生成答复。完整行程的草案通过校验后，`complete_dates` 按需补查行程中尚未覆盖的城市和日期，避免把首日天气套用到其他日期。
- `TravelAgentState.messages` 保存用户提问和最终答复或追问。内部调研消息存于 `research_messages`，每次新提问都会重置。Web 前端通过 SSE 实时展示规划阶段与工具结果，完成后可折叠展开查阅。
- 最大调研轮数统计调研模型调用次数。最后一轮即使提出新工具请求，也直接使用已有证据汇总。`invoke_travel_graph` 与 SSE 接口均设置 `recursion_limit = max(50, 2 * 轮数 + 15)`。前端抽屉滑块范围为 3 至 20，默认值为 10。Web API 显式传入 `max_research_steps` 时范围为 1 至 20，省略时读取 `DEFAULT_MAX_RESEARCH_STEPS`。图配置可设为 31，模板默认 10。

### 在 Studio 中使用

[`langgraph.json`](../langgraph.json) 将 `travel_agent` 指向 `make_studio_graph`。模型在建图时初始化。`build_travel_graph` 可注入对话模型、推理模型、MCP、RAG、工具和检查点存储。默认使用 `MemorySaver`，Studio 工厂传入 `checkpointer=False`，由 LangGraph API 管理会话。

## 代码入口

| 路径 | 职责 |
| --- | --- |
| [`app.py`](../app.py) · [`cli.py`](../src/travel_agent/cli.py) | Web 便捷入口和单次、交互式命令行 |
| [`pyproject.toml`](../pyproject.toml) · [`uv.lock`](../uv.lock) | 项目依赖、锁文件和 `travel-agent`、`travel-web` 入口 |
| [`config.py`](../src/travel_agent/config.py) · [`prompts.py`](../src/travel_agent/prompts.py) | 配置、模型工厂与提示词 |
| [`graph/`](../src/travel_agent/graph/) | 需求合并、条件路由、节点、行程校验和预算比较 |
| [`web/`](../src/travel_agent/web/) | FastAPI、连接重载、SSE 事件和执行回放 |
| [`web/static/`](../src/travel_agent/web/static/) | HTML、CSS、原生 JS 模块和 [项目图标](../src/travel_agent/web/static/mark.svg) |
| [`tools/`](../src/travel_agent/tools/) | MCP、向量与文本检索、独立推理、交通工具和来源整理 |
| [`check_mcp_health.py`](../check_mcp_health.py) · [`config/`](../config/) | MCP 健康检查和服务模板 |
| [`scripts/build_kb.py`](../scripts/build_kb.py) · [`data/travel_docs/`](../data/travel_docs/) | 构建向量库和内置的 11 城攻略 |

更换带版本号的静态资源后，同步更新引用中的 `?v=`，取对应文件 SHA-256 的前 10 位。`test_static_module_contract` 会核对这些资源链接。

## 运行测试

从仓库根目录运行离线测试。加上 `-rs` 可以看到哪些用例因缺少可选依赖或独立服务而跳过。

```bash
uv sync --locked --extra dev
uv run --locked --extra dev python -m pytest -q -rs
```

`tests/test_routing.py` 检查往返、多城市与澄清路由。`tests/test_graph.py` 将测试模型与工具注入真实编译图，覆盖公开对话隔离、并发、失败降级及轮数上限。`tests/test_tools.py` 使用临时资料、离线向量和本地 stdio MCP 子进程验证工具及存储。这些离线测试无需在线服务密钥。

### 工作台测试条件

测试原生 JavaScript 需要 Node.js 18.19+。要覆盖离线浏览器用例，请在同一个账户下使用匹配的 Playwright 和 Chromium。下面的命令将 Playwright 作为临时依赖，并安装对应的 Chromium 无头浏览器。Linux 还需具备浏览器所需的系统库。

```bash
uv run --locked --extra dev --with playwright python -m playwright install chromium --only-shell
uv run --locked --extra dev --with playwright python -m pytest -q -rs
```

`tests/test_workbench.py` 覆盖以下场景。查看 pytest 报告时请单独核对跳过项，离线结果不能替代真实服务验收。

| 用例 | 运行条件与跳过规则 |
| --- | --- |
| 原生 ES 模块 | 准备 Node.js 18.19+。在 PATH 中找不到 `node` 时，调用 JavaScript 的用例跳过。版本过低可能导致执行失败。 |
| 离线浏览器 `test_browser_*` | 使用 Python Playwright 和 Chromium，通过进程内 ASGI 应用模拟断流，无需启动独立服务。无法导入 `playwright.async_api` 时跳过。已安装 Playwright 但缺少 Chromium 时，浏览器启动会失败。 |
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

## 摄影作品署名

网页和 [README 截图](images/planner.webp) 使用以下 Wikimedia Commons 摄影作品。网页对照片做了裁切、缩放和 WebP 转换。各张照片沿用其原许可，详情亦见 [网页署名页](../src/travel_agent/web/static/credits.html)。

| 作品与原始链接 | 摄影者 | 许可 |
| --- | --- | --- |
| [杭州西湖晨景](https://commons.wikimedia.org/wiki/File:Hangzhou_%2815730606661%29.jpg) · [Flickr](https://www.flickr.com/photos/cadampol/15730606661/) | Carlos Adampol Galindo | [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0/) |
| [南京秦淮河](https://commons.wikimedia.org/wiki/File:%E7%A7%A6%E6%B7%AE%E6%B2%B3%E5%A4%9C%E6%99%AF.jpg) | 汮汐 | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| [杭州西湖与雷峰塔](https://commons.wikimedia.org/wiki/File:West_Lake_-_Hangzhou%2C_China.jpg) | Louisa Salazar | [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) |
| [青岛海滨](https://commons.wikimedia.org/wiki/File:Qingdao_Zhanqiao.jpg) | Vitsuha | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| [西安钟楼夜景](https://commons.wikimedia.org/wiki/File:202403_%E8%A5%BF%E5%AE%89%E9%92%9F%E6%A5%BC%E5%A4%9C%E6%99%AF.jpg) | Liuxingy | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |

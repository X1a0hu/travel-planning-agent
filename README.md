<p align="center">
  <img src="src/travel_agent/web/static/mark.svg" width="88" height="88" alt="">
</p>

<h1 align="center">行序 · AI 旅行规划</h1>

<p align="center">把「杭州玩三天」变成每天的路线、住宿和预算。想少走路或省点钱，接着聊就能改。</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#规划第一趟旅行">行程示例</a> ·
  <a href="docs/configuration.md">配置</a> ·
  <a href="docs/api.md">API</a> ·
  <a href="docs/development.md">开发</a>
</p>

<img src="docs/images/planner.webp" alt="行序首页。输入上海到杭州的三日旅行需求，或从南京、杭州、青岛与大连、西安到成都的路线里选择灵感。">

## 快速开始

需要 Python 3.11+、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和一个支持工具调用的 OpenAI 兼容对话模型。网页和命令行共用同一套 LangGraph 流程，无需单独构建前端。

```bash
git clone https://github.com/X1a0hu/travel-planning-agent.git
cd travel-planning-agent
uv sync --locked
```

### 配置模型

在仓库根目录将 [`.env.example`](.env.example) 复制为 `.env`。已有配置时直接编辑，保留原有密钥和服务地址。

| 终端 | 首次创建配置文件 |
| --- | --- |
| macOS / Linux · Bash | `if [ ! -f .env ]; then cp .env.example .env; fi` |
| Windows · PowerShell | `if (!(Test-Path .env)) { Copy-Item .env.example .env }` |

使用 OpenAI 时，只需填写 `OPENAI_API_KEY`，默认对话模型为 `gpt-4o-mini`。使用其他兼容服务时，把 `OPENAI_BASE_URL` 和 `OPENAI_MODEL` 一起改成对应的地址和模型名。已在本机运行免鉴权模型的用户可以参考 [本地配置](docs/configuration.md#本地模型)。

> **上传攻略前先检查向量服务。** 默认向量模型会沿用主服务配置。若希望攻略只做本地文本检索，在 `.env` 中设置 `EMBEDDING_MODEL=`。生成行程时，模型仍会收到与问题相关的检索片段。

### 启动网页

```bash
uv run --locked travel-web
```

打开 [127.0.0.1:8000](http://127.0.0.1:8000)。端口被占用时可加 `--port 8080`，也可用 `uv run --locked python app.py` 启动。修改配置后，在右上角 **设置 → 重载配置与 MCP** 刷新服务。

## 规划第一趟旅行

在首页选择 **杭州 · 烟雨西湖寻茶**，按需修改旅行条件，或直接输入下面的需求。

> 从上海出发，去杭州玩三天。预算 1500 元，想在西湖边看日出，去龙井村喝茶。

1. 点击 **开始规划**，在 **每日行程** 中查看交通、游览安排和住宿。缺少出发地等必要信息时，直接在对话中补充。
2. 在同一会话追问「第二天减少步行」或「压缩预算」。打开 **预算与来源**，按相同人数和天数核对前后两版的费用明细，未知费用不能按零元计算。
3. 核对资料的来源和适用日期。满意后可以复制方案、导出 Markdown 或打印。**服务重启会清空内存中的会话**，请提前保存行程。

行序自带 [11 座城市的示例攻略](data/travel_docs/sample_guides.txt)，也支持上传 TXT、Markdown、PDF 和 CSV。车票、航班、天气等实时查询需要另行配置 [MCP 服务](docs/configuration.md#mcp-服务)。参考车次无法证明出行当天有余票。

## 命令行

```bash
uv run --locked travel-agent --query "南京博物院怎么预约？"
uv run --locked travel-agent --json --query "从上海出发去杭州玩三天，预算 1500 元"
uv run --locked travel-agent
```

最后一条命令开启连续对话。依次输入「去杭州玩三天」「上海」「压缩预算」即可体验补充条件和调整行程。输入 `/reset` 开始新行程，`/quit` 退出。修改 `.env` 后请重启命令行会话。

## 进一步使用

| 想做什么 | 去哪里 |
| --- | --- |
| 接入独立推理模型、地图和交通服务，或导入自己的攻略 | [配置与知识库](docs/configuration.md) |
| 读取逐日行程、核对费用与来源、恢复断流或重查失败项 | [Web API 与故障处理](docs/api.md) |
| 查看 LangGraph 流程、使用 Studio、运行测试 | [开发与验证](docs/development.md) |

代码遵循 [MIT 许可证](LICENSE)。页面和截图中的照片沿用各自的许可，详见 [摄影作品署名](docs/development.md#摄影作品署名)。

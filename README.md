# MiniAgent Runtime

一个用 Python 从零实现的单进程 Agent。输入「杭州今天天气怎么样」，再追问「那明天呢？有雨就记一条带伞的待办」，可以在右侧观察模型如何沿用城市、读取预报并决定是否写入。主循环、工具调度、上下文压缩和故障恢复均由项目实现。

[快速开始](#快速开始) · [系统设计](#系统设计) · [Memory 的召回与放置](#memory-的召回与放置) · [测试](#测试) · [AI Prompt](docs/ai-prompts.md) · [问题解决记录](docs/problem-solving.md) · [架构题 4](docs/design-question.md)

![运行台首页，左侧切换会话，中间发送消息，右侧查看执行详情](docs/images/overview.png)

## 快速开始

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。首次安装需要联网。以下命令在仓库根目录执行。

```bash
git clone https://github.com/J53616/mini-agent-runtime.git
cd mini-agent-runtime
uv sync --frozen
uv run python -m miniagent.main --mock
```

浏览器打开 [本地运行台](http://127.0.0.1:8000/)，输入「计算 (28 + 14) * 3」，预期得到 126。Windows 也可双击 `start-mock.cmd`。直接打开 HTML 无法访问会话接口。

**无需密钥的演示范围**　`--mock` 通过本地规则产生有限的模型决策，支持示例对话和工具调用。两个模式共用 Runtime 和工具。计算与待办可离线使用，天气和检索都会访问公网。

### 使用真实模型

复制 [配置模板](.env.example) 为 `.env`，在本机填写自己的 `LLM_API_KEY`。模板默认使用 DeepSeek Flash。也可设置支持 Chat Completions 和工具调用的 `LLM_BASE_URL` 与 `LLM_MODEL`。服务会在基础地址后追加 `/chat/completions`。

```bash
uv run --env-file .env python -m miniagent.main --live --port 8001 --db miniagent-live.db
```

打开 [在线模型运行台](http://127.0.0.1:8001/)。Windows 可双击 `start-live.cmd`。两种启动方式均使用独立于默认演示库的 `miniagent-live.db`。按 Ctrl+C 停止服务。

在线模式会把本轮上下文和工具结果发送给模型服务，摘要也会产生额外请求。不要输入密钥或隐私数据。仓库只提供空密钥模板。

## 三个可复现的场景

| 场景 | 操作 | 验证点 |
| --- | --- | --- |
| 多轮追问 | 发送「我叫小林，查一下杭州今天的天气」，再问「那明天呢？有雨就记一条带伞的待办」 | 第二次查询沿用杭州。只有预报满足条件才应添加待办 |
| 会话隔离 | 在 A 发送「添加待办，准备技术分享」，新开标签页 B 发送「添加待办，整理周报」，分别发送「查看待办」 | 各自只看到本会话的记录，刷新后仍能继续 |
| 压缩后追问 | 在新会话说「我叫小林。以后代码优先使用 Java 21。」，随后发送六次计算请求，再问「我叫什么？」 | 首轮进入历史摘要，仍能回答小林 |

以下截图来自本地规则模式和临时数据库。右侧可展开工具事件，查看执行策略、耗时和结果摘要。

![计算器调用与待办查询的执行记录](docs/images/tool-calling.png)

## 系统设计

```mermaid
flowchart TD
    A[浏览器] --> B[FastAPI 校验会话归属]
    B --> C[事务创建 Run 并保存输入]
    C --> D[构建上下文]
    D --> E[模型决策]
    E --> F{解析响应}
    F -->|工具调用| G[注册表查找及参数校验]
    G --> H[只读并发或写入串行]
    H --> I[按调用 ID 保存结果]
    I --> D
    F -->|最终答案| J[保存答案和终态]
    F -->|格式异常| K[最多纠正一次]
    K --> D
    B --> L[(SQLite)]
    L --> D
    J --> L
```

一次用户提交对应一个 Run，一次模型决策对应一个 Step。HTTP 接口返回 202 和运行 ID，后台继续执行。浏览器通过消息和事件序号增量更新页面。每次决策前重新组装输入，模型可直接回复或发出一批工具调用。

在右侧展开「模型决策」可以看到这一步的用途。例如，模型调用 `weather` 时，可以在 `content` 中附上「根据天气判断是否需要添加待办」。单个调用的说明与工具和读写类型匹配时，页面显示「模型说明」。缺失或不匹配时，页面按实际调用推断用途。批量调用只显示次数。说明只用于 Trace，不参与工具执行，也不回填到下一轮。程序不记录模型的隐藏推理。

| 源码 | 职责 |
| --- | --- |
| [main.py](src/miniagent/main.py) / [storage.py](src/miniagent/storage.py) | 匿名身份、会话归属、SQLite 事务、操作记录和重启恢复 |
| [runtime.py](src/miniagent/runtime.py) / [ports.py](src/miniagent/ports.py) | 解析响应、关联调用 ID、执行预算、读写调度和 Trace |
| [models.py](src/miniagent/models.py) | 真实 HTTP 客户端、本地规则、无工具摘要请求 |
| [tools.py](src/miniagent/tools.py) / [providers.py](src/miniagent/providers.py) | 装饰器注册、Pydantic 生成参数 Schema、执行与外部接口 |
| [memory.py](src/miniagent/memory.py) / [facts.py](src/miniagent/facts.py) | 历史选择、结构化事实与滚动摘要 |

### 工具与数据来源

| 工具 | 行为与边界 |
| --- | --- |
| `calculator` | AST 白名单计算，限制长度、节点、深度、指数和结果范围 |
| `search` | 通过 [MediaWiki API](https://www.mediawiki.org/wiki/API:Search) 查询中文维基百科，返回 1～5 条标题、截短摘录和原文链接，也可能无结果。内容来自维基百科贡献者，遵循 [CC BY-SA](https://creativecommons.org/licenses/by-sa/4.0/) |
| `weather` | [Open-Meteo](https://open-meteo.com/) 与 GeoNames 定位并查询七日预报，天气代码转为中文，缓存 10 分钟。相对日期按北京时间解释。数据采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，[免费接口限非商业使用](https://open-meteo.com/en/pricing) |
| `todo` | 按会话添加或列出最近 20 条本地待办，不发送定时提醒 |

检索词和城市名会发给相应服务。外部接口失败时返回结构化错误。只读调用可以并发，按原始顺序回填。混合批次先读，写入返回 `DEFERRED`，模型拿到观测后再决定是否单独提交。

## Memory 的召回与放置

**召回时机**　每次主循环请求模型前，按当前会话读取 `memories`，再查询 `seq > covered` 的消息。工具执行后，下一次决策就能看到新的结果。首次对话没有摘要时直接使用完整原始消息。这里按会话和序号召回，不依赖向量库。

**放置顺序**　系统规则和日期在最前。若有摘要，将它标为历史数据，用一条 `user` 消息放在系统规则之后。随后依次放置近期完整轮次、当前用户输入和本轮工具交互。工具 Schema 单独通过 `tools` 发送。执行日志不进入模型。待办等可变状态由工具重新查询。

```text
system       行为约束、当前日期
user         历史摘要（含来源序号）  姓名小林，最近查询城市杭州
user         那明天呢？
assistant    weather(city=杭州, date=明天)   id=call_01
tool         当日预报结果                     tool_call_id=call_01
```

**压缩策略**　默认预算为 8192，预留输出 1024 和余量 512，可用输入约 6656 Token。序列化消息及 Schema 后按字符类型估算。超过输入预算的 85% 或超过六个历史轮次时，从最旧的完整 Run 开始压缩，尽量降到 70%。当前 Run 始终保留，避免拆开工具调用及结果。没有删除数据库中的原始历史。

1. 本地提取姓名、职业、语言偏好、天气城市和近期请求。事实附带来源序号，更新 `covered` 后下次只处理新增历史。
2. 在线模式可将旧摘要和本批最后八段对话片段交给模型。每段最多 240 字符，禁用工具，校验 JSON 和 160 字符的摘要上限。写回前再次核对水位。
3. 摘要失败保留本地事实。仍超限则裁剪旧轮次、临时省略记忆。当前轮次仍放不下时返回 `CONTEXT_TOO_LARGE`。

通过 [config.py](src/miniagent/config.py) 对应的环境变量调整参数，例如 `MINI_RECENT=6`、`MINI_WINDOW=8192`、`MINI_SUMMARY=false`。右栏区分本地估算与服务端报告的用量。

![多轮对话后从历史摘要召回姓名与语言偏好](docs/images/memory.png)

## 可靠性与取舍

- 默认每次运行最多 8 步、12 次工具调用、60 秒。模型协议异常可纠正一次，连续两批相同调用得到相同结果时停止。Trace 记录可观察的决策及结果，不依赖隐藏推理。
- 浏览器 Cookie 标识匿名用户，标签页保存当前 Session。服务端校验所有权，同会话只允许一个活动 Run。SQLite 由单线程执行器串行访问，适合本机单进程，未提供生产登录或多机协调。
- 相同会话和请求编号重放返回原 Run，同键异参返回 409。待办写入与操作成功状态在一个事务提交，提交后超时可查回原记录。重复操作的语义仍有歧义，详见[幂等与重试设计](docs/design-question.md)。
- 摘要可能丢失细节，估算也可能偏离真实 Token 数。真实天气随时间变化，验证条件分支请使用固定测试响应。

## 测试

```bash
uv run pytest -q
uv run ruff check src tests scripts
uv run pytest -q tests/test_storage.py -k post_commit
```

默认回归用临时数据库和 HTTP 测试替身，无需密钥。CPython 3.12 下最近一次结果为 **74 通过，1 项付费测试跳过**。

| 可选验证 | 命令 |
| --- | --- |
| 无头 Edge 多窗口与刷新，需要安装 Edge | `uv run --with playwright python scripts/check_ui.py` |
| 百科搜索、杭州天气和日期追问，需要联网 | `uv run python scripts/check_providers.py` |
| 同一场景使用 DeepSeek Flash，可能计费 | `uv run --env-file .env python scripts/check_providers.py --live` |
| 十轮压缩召回，需要 DeepSeek Flash 并显式设置 `RUN_LIVE=1`，可能计费 | `uv run --env-file .env python scripts/check_live.py` |

[AI Prompt](docs/ai-prompts.md) 按开发任务整理了提示词。[问题解决记录](docs/problem-solving.md) 介绍了姓名记错、条件写入、超时重试和历史压缩这四个例子，文末附有复现命令。

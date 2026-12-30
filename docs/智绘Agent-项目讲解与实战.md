# 智绘 Agent｜一张商品照片怎样变成四张电商图

**项目讲解 · 技术选型 · 源码导读 · 水瓶实战**

> 商家上传一张水瓶照片，说「给这款水瓶做一套商品图」。智绘先交付一份能改的分镜方案。商家把卖点标题改成「随手拎起」，要求水瓶靠左、细节图不放字。系统保存这些选择，在确认后完成排版、检查并打包交付。

这就是本文实际走过的案例。全程使用仓库自带的[水瓶样图](../examples/queries/bottle.png)、本地助手、本地合成和本地双库。实测通过工作台的 HTTP 接口进行，读取了真实执行记录，最后解压并逐张解码了交付文件。

| 想了解什么 | 从哪里开始 |
| --- | --- |
| 先看产品怎么用、有什么价值 | [01 · 商家视角](#product) · [02 · 实测过程](#walkthrough) |
| 想弄懂后端怎么组织 | [03 · 系统架构](#architecture) · [04 · 技术栈](#stack) |
| 想看 LangChain、LangGraph 和五个 Agent 的具体代码 | [05 · 协作机制](#agents) · [06 · 两个框架的分工](#frameworks) |
| 想知道图片参考、记忆、渲染和质检怎么做 | [07 · 检索与记忆](#retrieval) · [08 · 制作与质检](#render) |
| 关心重复点击、失败恢复和 MCP | [09 · 任务可靠性](#queue) · [10 · MCP 接入](#mcp) |
| 需要演示、排查或介绍这个项目 | [11 · 本机复现](#run) · [12 · 数据与讲解提纲](#talk) |

文中的源码链接相对于仓库的 `docs/` 目录。流程图使用 Mermaid 语法，每张图旁都配有文字说明。

<a id="product"></a>
## 01 · 商家最终拿到什么

一张商品图往往要同时回答「长什么样」「适合什么场景」「有什么卖点」。把这些信息都塞进同一张图，会让主体和文字争抢空间。智绘把任务拆成四个镜头，由商家先确认各自要表达什么。

| 镜头 | 要回答的问题 | 本次实际交付 |
| --- | --- | --- |
| 场景海报 `scene` | 顾客会在什么场景使用它？ | `01-场景海报.jpg`，标题「钥匙拿了，水呢」 |
| 白底主图 `white` | 商品轮廓和颜色是什么样？ | `02-白底主图.jpg`，白底、居中、无字 |
| 卖点展示 `feature` | 最想让顾客记住什么？ | `03-卖点展示.jpg`，水瓶靠左，标题「随手拎起」 |
| 细节特写 `detail` | 哪部分值得放大看？ | `04-细节特写.jpg`，按要求隐藏文字 |

四张图都为 **1600 × 1600 像素的 JPEG**。下载的 ZIP 里还有 `设计方案.json`，可以回看分镜、文案、构图选择与检查结果。

### 商家能控制三个不同的决定

| 页面选择 | 控制什么 | 本次怎么选 |
| --- | --- | --- |
| 先看方案 / 一键出图 | 是否停下来让商家确认分镜 | 先看方案 |
| 本地策划 / 在线增强 | 策划阶段能否按配置调用在线能力 | 本地策划 |
| 本地合成 / GLM-Image | 正式制作时用哪条图像处理路径 | 本地合成 |

选中 GLM-Image 后，仍可先在本地策划。确认进入在线制作，或选择一键出图直接进入在线制作时，才可能向相应服务上传素材并产生费用。对话模型可选 DeepSeek Flash，实际调用还受策划方式、模型配置和预算限制。

<a id="walkthrough"></a>
## 02 · 跟着一次真实请求走完流程

### 第一步，上传商品图

页面入口是 [Composer.tsx](../frontend/src/Composer.tsx) 和 [main.tsx](../frontend/src/main.tsx)。用户点发送，前端把图片和选项组成 `multipart/form-data`，提交给 [runs.py](../app/presentation/routers/runs.py) 的 `send()`。

| 字段 | 实际值 | 含义 |
| --- | --- | --- |
| `image` | `bottle.png`，576 × 576 | 商家提供的主体原图 |
| `message` | 给这款水瓶做一套商品图 | 用户目标 |
| `creation_mode` | `preview` | 先出方案 |
| `planning_mode` | `local` | 本地策划 |
| `chat_model_id` / `image_model_id` | `local` / `local` | 本地助手与本地合成 |
| `search_mode` | `local` | 从本地两个图库找参考 |

`POST /api/runs` 返回 **HTTP 202**，表示服务端已接单。前端随后订阅 `GET /api/runs/{run_id}/events` 接收进度。第一轮结束时，服务端已经把方案写入草稿，成品字段仍为空。

### 第二步，读懂四张方案卡

策划阶段识别商品、检索两类参考、写文案、确定分镜。前端 [PlanCard.tsx](../frontend/src/PlanCard.tsx) 用透明主体预览图搭配配色、锚点和文字展示布局。此时商家看到的是构图示意，四张交付图尚未渲染。

**实际观察**　第一轮用时约 24.1 秒，返回了版本 1 的草稿。执行记录中模型请求数为 0，预览图读取成功。这里的 0 指外部模型请求，本地仍执行了识别、检索与排版计算。

### 第三步，先点卡片，再用一句话修改

| 版本 | 操作 | 卖点标题 | 主体位置 | 细节图 |
| --- | --- | --- | --- | --- |
| v1 | 收到初稿 | 办公桌上，认准这抹色 | 自动 | 有文字 |
| v2 | 在卡片上修改卖点图 | 随手拎起 | 靠左 | 有文字 |
| v3 | 发送「整套换成暖调，细节图去掉文字」 | 随手拎起 | 靠左 | 无文字 |

这个例子有个细节。初稿本来就是暖调，所以第三版真正改变的是细节图的文字显示。重新读取会话后，卖点图仍保持第二版的标题和位置。

两种操作都走 `PATCH /api/drafts/{draft_id}`。下面省略真实会话标识，`<thread>` 应替换为服务器返回的对话 ID。

```json
{
  "thread": "<thread>",
  "version": 1,
  "shots": {
    "feature": { "headline": "随手拎起", "anchor": "left" }
  }
}
```

```json
{
  "thread": "<thread>",
  "version": 2,
  "message": "整套换成暖调，细节图去掉文字"
}
```

[草稿编辑逻辑](../app/application/usecases/drafts.py)会把常见中文修改指令解析成具体字段，只改本次提到的内容。范围不清的指令可能需要补充说明。手动改卡片和自然语言改稿共用一份草稿，所以第二次修改能保留第一次的结果。

### 第四步，确认第三版并制作

前端提交 `POST /api/drafts/{draft_id}/confirm`，请求体包含 `thread` 和 `version: 3`。后端返回 202，在同一会话创建一次新的执行，从已确认的分镜继续。此次制作记录里没有再次识别商品或起草文案。

```mermaid
sequenceDiagram
    autonumber
    actor U as 商家
    participant F as React 页面
    participant A as FastAPI
    participant W as 后台 Worker
    participant D as 草稿与作品存储
    U->>F: 上传水瓶，选择先看方案
    F->>A: POST /api/runs
    A-->>F: 202，返回会话和策划运行标识
    A->>W: 通过任务队列派发策划
    W->>D: 保存分镜、主体素材和草稿 v1
    A-->>F: SSE 通知策划完成
    U->>F: 改卖点标题和位置，再去掉细节图文字
    F->>A: 两次 PATCH，依次提交 v1 和 v2
    A->>D: 校验版本并保存修改
    A-->>F: 返回 v3
    U->>F: 确认出图
    F->>A: POST confirm，携带 v3
    A->>W: 派发制作任务
    W->>D: 恢复 v3，排版、质检并保存成品
    A-->>F: SSE 通知制作完成
    F->>A: GET /api/jobs/{job_id}/download
    A-->>F: ZIP，四张图片和一份方案
```

### 第五步，检查下载结果

本次从提交到读完 ZIP 共约 **42.1 秒**，包含两次自动提交的编辑请求和一次重新读取，未计入人工思考时间。两个图库各返回 3 条参考。对 ZIP 做完整性检查后，四张图片均可解码，尺寸全部达标。卖点标题与靠左锚点保留，白底图和细节图都没有文字。最终 `flags` 与 `layout_flags` 都为空。

这是一轮本机样例，不能据此承诺每件商品都能在同样时间内完成。换用复杂背景、额外素材或在线模型，耗时和结果都可能变化。

<a id="architecture"></a>
## 03 · 系统架构，谁负责哪一段

从页面到交付可以沿着一条主线阅读。页面负责让商家表达意图，API 负责接收和校验，队列把耗时工作交给后台进程，Agent 决定下一步，具体工具处理图片和数据。

```mermaid
flowchart TB
    UI["React 工作台 · 18136"] -->|请求| API["FastAPI 路由"]
    API -->|保存输入与运行记录| DB[("SQLite 任务账本")]
    API -->|投递任务 ID| Q[("Redis Streams")]
    Q --> W["Worker 进程"]
    W --> G["LangGraph 选择下一角色"]
    G --> T["LangChain 工具与业务函数"]
    T --> V["商品识别、双库检索、知识检索"]
    T --> R["文案、渲染、质量检查"]
    T -.->|按用户选择与配置| L["在线模型适配器"]
    V --> IX[("本地图库与向量索引")]
    M[("MySQL 商品与图片")] -->|同步与建索引| IX
    W -->|状态和事件| DB
    R --> O["工作卷中的草稿素材与成品"]
    DB -->|读取进度| API
    API -->|SSE 与下载响应| UI
    API -->|读取成品| O
```

### 从根目录认识代码

| 目录或文件 | 负责什么 | 建议先打开 |
| --- | --- | --- |
| `frontend/src/` | 上传、模型选择、展示方案、编辑与下载 | [main.tsx](../frontend/src/main.tsx) · [PlanCard.tsx](../frontend/src/PlanCard.tsx) |
| `app/presentation/` | HTTP 接口、数据校验、响应格式、SSE | [server.py](../app/presentation/server.py) · [routers/drafts.py](../app/presentation/routers/drafts.py) |
| `app/application/` | 组织 Agent、业务用例、工作流和工具 | [main_agent.py](../app/application/agents/main_agent.py) · [fulfillment.py](../app/application/workflows/fulfillment.py) |
| `app/domain/` | 定义商品、分镜、文案、草稿和版本等数据契约 | [models.py](../app/domain/design/models.py) · [drafts.py](../app/domain/session/drafts.py) |
| `app/infrastructure/` | 连接模型、数据库、向量索引、任务队列和图像合成器 | [model_registry.py](../app/infrastructure/llm/model_registry.py) · [compositor.py](../app/infrastructure/rendering/compositor.py) |
| `app/composition.py` | 把上面用到的存储、模型、视觉与工作流组装成 `Studio` | [Studio 构造函数](../app/composition.py) |
| `configs/` 与 `knowledge/` | 角色预算、模型目录、设计知识卡片 | [agents.toml](../configs/agents.toml) · [设计知识](../knowledge/design/) |
| `scripts/`、`tests/`、`eval/` | 启动、端到端验收、自动化测试及离线评测 | [smoke_demo.py](../scripts/smoke_demo.py) · [test_drafts.py](../tests/test_drafts.py) |

**一个常见误解**　`compose.yaml` 中的五个服务和五个 Agent 是两组不同的概念。`keys` 生成数据库凭据，`bootstrap` 校验模型并初始化样例库，这两个一次性任务成功退出属于正常状态。`mysql`、`redis`、`studio` 长期运行。`studio` 内的 [app.launch](../app/launch.py) 管理 API 与 Worker。当前配置有两个后台 Worker，每个都能处理由多个角色协作的一次任务。

<a id="stack"></a>
## 04 · 技术栈与选型理由

下面的 Python 包版本取自本次运行的 Docker 容器。前端依赖范围见 [package.json](../frontend/package.json)，运行依赖及锁定版本见 [pyproject.toml](../pyproject.toml) 和 [uv.lock](../uv.lock)。

| 技术 | 在智绘里解决的问题 | 项目中的具体用法 |
| --- | --- | --- |
| React 18、TypeScript、Vite | 四张图要分别展示、编辑，还要同步任务进度 | React 管理卡片状态，TypeScript 约束前后端数据，Vite 构建静态页面，FastAPI 托管产物 |
| Python 3.12、FastAPI 0.168.4、Uvicorn | 统一接收图片、文字及任务请求 | 异步提交、查询、草稿编辑、事件流和 ZIP 下载 |
| Pydantic 2.14.4 | 限制输入范围和数据形状 | 校验工具参数、草稿版本、主体位置、文案长度与方案结构 |
| LangGraph 1.3.6 | 根据当前结果判断下一步 | 条件路由、回到决策节点、按需返工、结束运行 |
| LangChain 1.7.1 | 统一工具的名称、参数及执行方式 | `tool`、`.invoke()`、`RunnableLambda`、函数调用格式转换 |
| MCP Python SDK 2.4.1 | 让外部客户端复用已有能力 | 独立的 stdio 服务，暴露三项只读工具 |
| ONNX Runtime 1.32.0、NumPy 2.5.5 | 本机推理与向量计算 | 图像及文本编码、相似度计算、多路结果重排 |
| Pillow 12.3.0 | 让商品主体、文字、背景按指定位置合成 | 透明主体处理、候选构图、文字排版、JPEG 输出 |
| Redis 7.2、SQLite、MySQL 8.4 | 分开处理排队、应用状态和商品数据 | Redis Streams 分发任务，SQLite 保存运行与草稿等记录，MySQL 保存商品目录与图片 |
| SSE、OpenTelemetry | 让用户看到进度，让开发者追查问题 | 单向事件推送、分阶段追踪、模型请求与预算记录 |
| Docker Compose、uv、npm | 一起交付前后端和依赖 | [Dockerfile](../Dockerfile) 分阶段构建，[compose.yaml](../compose.yaml) 管理服务、健康检查和持久卷 |

### 数据放在哪里

- **MySQL** 保存商品目录、图片和关联，初始化或同步任务从这里读取商品素材。
- **SQLite 和索引文件** 保存会话、草稿、执行记录及检索数据。工作台账本主要在 `studio.sqlite3`，图库在 `visual-library.sqlite3`，增强特征另有索引文件。
- **Redis Streams** 负责告诉 Worker 去领哪个任务。业务状态要回到任务账本核对。
- **Docker 工作卷** 保存工作台使用的数据库文件、模型和作品。Windows 源码目录下的 `runtime/` 供原生运行使用。排查 Docker 成品时要进入对应的工作卷。

<a id="agents"></a>
## 05 · 五个 Agent 怎样协作

先区分三个动作。**主 Agent** 决定这轮用户要做什么，**Supervisor** 检查谁有权限做这一步以及还剩多少预算，**专业角色** 调用工具并交回实际结果。五个角色在代码中是五个有独立工具集合和决策策略的类，同一套图的任务按依赖串行推进。

| 角色与类名 | 工具数 | 输入与输出 | 代表工具 |
| --- | ---: | --- | --- |
| 商品分析 `ProductAnalyst` | 4 | 从实拍图和描述得到主体、颜色、轮廓及来源检查结果 | `inspect_product`、`verify_source` |
| 竞品检索 `CompetitorResearcher` | 6 | 从商品特征找到同类主体、版式和参考证据 | `search_subjects`、`search_designs`、`analyze_references` |
| 营销文案 `MarketingWriter` | 5 | 把商品事实、商家诉求和参考信息转成卖点与各图文案 | `draft_copy`、`plan_campaign`、`selling_copy` |
| 视觉设计 `VisualDesigner` | 6 | 把分镜变成候选布局、白底图和可交付图像 | `direct_shots`、`compose_candidates`、`repair_layout` |
| 质量评审 `QualityReviewer` | 5 | 检查版式、全套一致性和交付文件，给出风险与返工依据 | `evaluate_layout`、`review_campaign`、`check_delivery` |

**26 个工具**是 [specialists.py](../app/application/agents/specialists.py) 中五个角色声明的专属动作合计。每次请求只执行当前需要的部分。主对话工具、委派工具、MCP 对外工具属于不同接口层，统计时不能直接相加。

### 这只水瓶实际经过了谁

下面按执行记录 `execution.delegations` 排列，相邻的同角色动作合并展示。两轮分别记录了 10 次与 9 次角色工具执行。

| 阶段 | 角色接力 | 实际发生的事情 |
| --- | --- | --- |
| 策划 1 | 商品分析 | `inspect_product` 读图并提取主体 |
| 策划 2 | 竞品检索 | `search_subjects → search_designs → analyze_references`，取得两组参考并分析 |
| 策划 3 | 营销文案 → 商品分析 | `draft_copy → verify_source`，先起草文案，再核验可用主体 |
| 策划 4 | 营销文案 | `plan_campaign → edit_campaign → selling_copy`，组织四张图的信息和卖点 |
| 策划 5 | 视觉设计 | `direct_shots` 给出分镜，保存后让商家编辑 |
| 制作 1 | 视觉设计 → 质量评审 | `compose_candidates → evaluate_layout`，制作并评估第一张非白底图 |
| 制作 2 | 视觉设计 | `compose_white` 单独制作白底图 |
| 制作 3 | 视觉设计 ↔ 质量评审 | 再执行两组 `compose_candidates → evaluate_layout` |
| 制作 4 | 质量评审 | `review_campaign → check_delivery`，整套复核和交付检查 |

**为什么这里没有调用 `repair_layout`？** 本次没有待修正的镜头。若某张图出现可修复的布局问题，任务依赖会加入该镜头的修正步骤，已完成的其他图可以沿用。开启在线生图时，还可能出现本地合成记录里没有的 `generate_plate` 等动作。

<a id="frameworks"></a>
## 06 · LangChain 和 LangGraph 各自做了什么

可以用三个问题读代码。**LangGraph 决定接下来走向哪个节点，LangChain 给节点提供标准的工具调用方式，业务代码规定每一步到底能做什么。**

### 6.1 LangGraph 负责下一步走到哪里

[graph.py](../app/application/agents/graph.py) 的 `build_graph()` 只编译一张可复用的串行状态图。每次先到 `decide`，选一个角色或交付节点。该节点执行完毕后，再回到 `decide`。当上层回调没有下一步时，流程结束。

```mermaid
flowchart TD
    S([START]) --> D{"decide<br/>哪一步已经具备条件？"}
    D -->|product| P["商品分析"]
    D -->|retrieval| R["竞品检索"]
    D -->|marketing| M["营销文案"]
    D -->|visual| V["视觉设计"]
    D -->|quality| Q["质量评审"]
    D -->|fulfillment| F["交付操作"]
    P --> D
    R --> D
    M --> D
    V --> D
    Q --> D
    F --> D
    D -->|已完成| E([END])
```

图中的多条出边代表可选去向，单次决策只选一条。`fulfillment` 负责创建、修改、展示作品等交付动作，五个专业角色另由 `TEAM` 定义。

**源码节选**　读懂这里的「回到决策点」就能解释为什么同一个角色能被多次调用。

```python
def build_graph():
    graph = StateGraph(State, context_schema=Session)
    graph.add_node("decide", decide)
    graph.add_edge(START, "decide")
    nodes = [role.role for role in TEAM] + ["fulfillment"]
    for name in nodes:
        graph.add_node(name, handler(name))
        graph.add_edge(name, "decide")
    graph.add_conditional_edges("decide", lambda state: state["node"], [*nodes, END])
    return graph.compile(name="mopian")
```

有三处容易混在一起。

| 层次 | 保存或决定的内容 | 源码入口 |
| --- | --- | --- |
| 图的 `State` | 当前节点 `node` 与已执行步数 `steps` | [graph.py](../app/application/agents/graph.py) |
| 本轮 `Session` | `decide` 和 `execute` 两个回调，具体业务对象由调用方持有 | [main_agent.py](../app/application/agents/main_agent.py) 的 `_reply`、[design_tools.py](../app/application/tools/design_tools.py) 的 `run` |
| 业务任务依赖 | 哪些动作要等前置任务完成，哪里需要追加返工 | [planning.py](../app/application/agents/planning.py) 的 `Graph.ready`、`design_graph` |

主对话用这张图选择「查参考还是创建套图」，制作阶段又用同一张图选择「排哪一张、评哪一张」。两次调用传入不同的决策与执行函数。图片、草稿、工具预算和断点各自存放在相应的业务对象或持久层中。

### 6.2 LangChain 负责把业务函数变成可调工具

以「检索设计参考」为例，程序需要知道工具名、可接收哪些参数、何时有权执行，以及执行结果是否真的返回了。[ProductTools._bind](../app/application/tools/product_tools.py) 里的绑定代码如下。

```python
return tool(
    name, description=spec.description, args_schema=spec.schema.model_json_schema()
)(execute)
```

1. **声明输入**。Pydantic 生成参数结构，`tool` 把名称、说明、结构和执行函数绑定在一起。
2. **收窄选择**。`allowed()` 依据当前状态决定可用工具。需要对接支持工具调用的在线模型时，`schemas()` 用 `convert_to_openai_tool` 转换定义。
3. **校验再执行**。主程序用 `validate()` 核对工具名、参数和业务前置条件，再用 `registry.toolkit[name].invoke(args)` 执行。
4. **核对结果**。主程序检查是否新增一条真实观察，角色还要交回与自身身份和工具相符的结果记录。后续决策以这些记录为依据。

[react.py](../app/application/agents/react.py) 还把单个角色的动作和委派封装成 LangChain 工具。[orchestrator.py](../app/application/agents/orchestrator.py) 和 [supervisor.py](../app/application/agents/supervisor.py) 使用 `RunnableLambda` 包装可选的模型决策。具体通信、调用计量和错误处理保留在 [ModelProvider](../app/infrastructure/llm/provider.py) 中。本地模式可以用规则选动作，五个角色都能工作，无需分别申请五份模型密钥。

### 6.3 ReAct 和 Harness 怎样约束执行

**ReAct** 在这里体现为「根据观察选行动 → 执行工具 → 读取新观察」。比如确认主体后才搜索参考，得到候选后才分析版式。**Harness** 是管理这次执行的控制代码，负责权限、计数、重复请求检查与异常处理。

- [角色权限](../app/application/agents/supervisor.py)通过 `OWNER` 把每个角色工具分配给唯一负责者。只有视觉设计角色能分配在线生图额度。
- [角色预算](../configs/agents.toml)分别限制步骤、请求、Token 和图片数。例如视觉设计角色的 `images = 2` 限制模型生图额度。Pillow 本地排版输出四张 JPG 不受这个数字直接限制。
- [主流程限制](../app/application/harness/__init__.py)中的 `MAX_STEPS = 8` 约束主对话工具步骤。一次主工具可以触发多个内部角色动作，所以策划记录里出现 10 次角色调用完全合理。
- LangGraph 的 `recursion_limit=48` 是图执行保护上限。相同工具和参数的无效循环还会由业务层提前拦截。在线模型缺少可执行决策时，程序只在条件允许的情况下切换为本地方案。

<a id="retrieval"></a>
## 07 · 参考图、设计知识和历史偏好从哪里来

### 7.1 为什么建两个图库

一张白底水瓶图很适合判断瓶盖、提手和轮廓，却几乎没有标题排版信息。项目把「商品像不像」和「画面怎么设计」分开检索。

| | 商品主体库 `subject` | 设计参考库 `design` |
| --- | --- | --- |
| 重点 | 同类商品的形状、材质、局部结构 | 构图、留白、配色、信息层级 |
| 水瓶示例 | 关注瓶身比例和提手轮廓 | 关注主体靠哪一侧、标题放哪里 |
| 使用边界 | 辅助识别商品，不替换商家实物 | 提供版式参考，不把别家的宣传语当成本品事实 |

[语义索引](../app/infrastructure/vector/semantic_index.py)在完整模型和索引可用时，可以结合 CLIP、SigLIP 2、DINOv2 和包装 OCR。前两者提供图文语义信号，DINOv2 补充外观与结构线索，OCR 为包装文字提供线索。是否启用某路召回取决于当前配置、查询内容和索引是否就绪。

### 7.2 多个检索结果怎样排成一个榜

不同模型的分数尺度会有差异。项目在 [fusion.py](../app/application/retrieval/fusion.py) 里实现了加权 RRF，即倒数排名融合。核心计算可以写成下面这行。

```text
某候选的融合分 = 各有效通道的「权重 ÷ (30 + 该候选在本通道的名次)」之和
```

用一个**简化算例**理解。假设两路权重都为 1，候选 A 在两路分别排第 2、第 3，得分约为 `1/32 + 1/33 = 0.0616`。B 仅在一路排第 1，得分约为 `1/31 = 0.0323`。A 能凭多路一致性排到前面。真实实现还会过滤不符合条件的候选，并按图库类型、品类与可用线索调整权重。

### 7.3 设计知识 RAG 解决「这张图该怎么排」

[RAG 检索器](../app/application/retrieval/design_rag.py)先按商品类别、主体宽高比、镜头用途等筛选知识卡片，再结合 BM25 关键词匹配和可用的 BGE 语义相似度评分。项目把取回的指导内容和来源记录交给后续设计逻辑。

例如细长水瓶与扁平包装盒需要的留白不同。水瓶特写可以优先取近景、细节方向的知识，场景图还要考虑布景和标题空间。对应内容在 [构图](../knowledge/design/composition.toml)、[镜头方向](../knowledge/design/direction.toml)、[布景](../knowledge/design/scenery.toml) 三组知识文件里。

### 7.4 连续改稿为什么还能记住前面的要求

| 信息 | 例子 | 实现 |
| --- | --- | --- |
| 当前方案 | 「卖点图靠左」「细节图不放字」 | 保存在版本化草稿中。确认时直接恢复这些字段 |
| 同一会话的上下文 | 「沿用上一版的场景，但标题更短」 | [SessionContext](../app/application/context/__init__.py) 先给当前输入、工具定义和回复预留预算，必要时压缩历史，[滚动摘要](../app/application/context/summary.py)保留有效约束，[语义召回](../app/application/context/recall.py)找相关旧片段 |
| 跨会话的设计偏好 | 某品牌常用暖色，商家对某套图点过喜欢 | [记忆选择器](../app/application/memory/selector.py)在启用时按作用域、品类、主体比例及反馈选取历史设计，合并个人和品牌规则 |

本轮明确指定的位置或配色会优先得到保护。水瓶案例中，标题能从第二版保留到成品，直接原因是草稿字段和确认校验，不能把它归功于大模型记忆。

<a id="render"></a>
## 08 · 确认之后，怎样排版、质检和返工

### 8.1 为什么能够放心让系统自动排版

在 [fulfillment.py](../app/application/workflows/fulfillment.py) 里，`prepare()` 执行到创意分镜。`preview` 分支把方案存下来并返回，`instant` 分支直接调用 `produce()`。商家稍后点击确认时，`confirm()` 从持久化草稿中恢复已认领的版本，再进入同一个 `produce()`。

```mermaid
flowchart TD
    A["商品分析、检索、文案与分镜"] --> B{"选择制作方式"}
    B -->|先看方案| C["保存带版本的草稿"]
    C -->|修改并保存| C
    C -->|确认当前版本| D["恢复草稿，锁定确认内容"]
    B -->|一键出图| E["保留明确要求，直接制作"]
    D --> F["核对文案依据"]
    E --> F
    F -->|通过| G["按模式准备背景"]
    F -->|缺少依据| H["保留方案，提示商家修改"]
    G --> I["白底图单独合成<br/>其余镜头生成候选布局"]
    I --> J{"排版需要修正吗？"}
    J -->|可局部调整| K["修正有问题的镜头"]
    K --> L["全套与交付检查"]
    J -->|无需修正| L
    L -->|无法保留确认要求| H
    H --> C
    L -->|通过| M["保存作品，开放 ZIP 下载"]
```

| 商家已确认的内容 | 系统可以自动处理的部分 |
| --- | --- |
| 文案正文、哪些镜头不显示文字、确认的色调、明确指定的主体位置 | 在约束内选择候选构图、调整字号和断行、改变留白、处理文字与主体的冲突 |

例如「水瓶靠左」意味着不能为了塞进标题就把水瓶移到右边。系统可以缩短单行长度、调整标题区域或选择另一个候选布局。如果仍无法保留已确认的内容，会把问题和方案一起交还给商家。

### 8.2 一张图要过哪些检查

1. **制作前查商品依据**。`check_copy()` 核对受保护的文案。只有水瓶外观图时，「保温 24 小时」之类缺少材料支持的承诺需要先核实。
2. **按镜头走不同路径**。白底图走 `compose_white`。其他三张走 `compose_candidates → evaluate_layout`，必要时加入 `repair_layout`。选在线模型制作时，按条件生成或筛选背景底片，已有可用底片时可以复用。
3. **检查整套交付**。检查主体占比、边缘洁净度、居中偏移、图片间差异及排版风险。某些检查输出风险提示，是否阻止交付要看具体规则。
4. **比对确认版本**。`review_approval()` 会核验受保护文案、锚点、色调与主体匹配。已测得的文字对比度低于 4.5 也会触发冲突。发生 `LayoutConflict` 时保留草稿和问题提示，条件允许时保留底片，商家修改后可以再确认。

本次水瓶样例的白底边缘洁净度 `border_clean = 1.0`，居中偏移 `center_offset = 0.00195`。这些指标反映画面的可测属性，无法单独判断商品上架后的点击率与成交率。

**对照代码**　[任务依赖](../app/application/agents/planning.py) · [设计工具](../app/application/tools/design_tools.py) · [确认内容校验](../app/application/usecases/drafts.py) · [成品指标](../app/application/evaluation/commercial.py) · [ZIP 打包](../app/application/usecases/works.py)

<a id="queue"></a>
## 09 · 任务怎样避免重复，断线后怎么继续

### 9.1 先分清四种标识

| 标识 | 用途 | 水瓶案例里的含义 |
| --- | --- | --- |
| `thread` | 一段对话 | 从上传到确认一直使用同一会话 |
| `run_id` | 一次执行 | 策划和确认制作各有一轮执行，各自有进度事件 |
| `draft_id + version` | 一份可修改的方案及其修订号 | 同一份草稿从 v1 保存到 v3 |
| `job_id` | 可查询和下载的作品 | 本次确认制作成功后才有成品 |

即使部分标识在实现里复用了同一个字符串，也要按接口语义传参。特别是看到 `run.state = done` 时，要检查本轮返回的是 `draft` 还是 `job`。

### 9.2 一次提交如何安全落地

- **先登记，再派发**。[任务提交](../app/application/usecases/submission.py)和[队列分发器](../app/infrastructure/queue/dispatcher.py)把会话、任务与输入登记到账本，再向 Redis Streams 投递任务 ID。投递中断时可以根据账本补投。
- **领取任务后要续租**。[Worker](../app/worker.py) 领取消息后，由[任务账本](../app/infrastructure/queue/task_ledger.py)校验执行令牌和租约。进程异常退出后，其他 Worker 可以检查过期任务，避免多个进程同时发布结果。
- **检查点记录执行进度**。[checkpoints.py](../app/infrastructure/queue/checkpoints.py)保存可恢复步骤和外部调用记录。有已确认的结果时可复用。外部服务可能已扣费但结果未知时，停止自动重发，等待人工核实。
- **SSE 传递进度**。事件包括 `RUN_STARTED`、`TOOL_CALL_RESULT`、`RUN_FINISHED` 等。断线后可通过事件游标续读，或重新拉取会话。刷新页面无需再次上传同一份商品图。

### 9.3 商家最可能遇到的三种情况

| 情况 | 系统怎么处理 |
| --- | --- |
| 两个页面同时打开方案，旧页面拿 v1 确认，另一页已经保存为 v2 | 返回 HTTP 409，先读取最新版本再确认 |
| 商家连续点击两次确认 | 同一草稿版本关联已认领的制作任务，复用已有执行 |
| 保存方案后关掉浏览器 | 有效期内可从待确认的对话继续。默认保留 7 天，有效修改刷新期限，仅浏览不会延期 |

这里有两个独立的恢复机制。**商家等待确认**靠 [DraftStore](../app/infrastructure/persistence/drafts.py) 保存业务文档和素材。**Worker 中断续作**靠任务租约和检查点。当前实现没有依靠 LangGraph 的 `interrupt()` 把整个进程挂起七天。

开发排障时，可先用 `run_id` 查事件记录，再用 `trace_id` 对照 [OpenTelemetry 追踪](../app/infrastructure/observability/tracing.py)和 [Harness 计量](../app/application/harness/meter.py)。重点看卡在哪个工具、失败次数、Token 统计和外部调用状态。估算费用与服务商实际账单要分开看。

<a id="mcp"></a>
## 10 · 加入 MCP 后，外部客户端能做什么

**MCP（模型上下文协议）提供了一条外部工具调用路径。** 网页工作台继续在应用进程内使用业务模块。外部客户端则按需启动 [app.mcp_server](../app/mcp_server.py)，通过标准输入输出 `stdio` 交换协议消息。当前实现无需另开 HTTP 端口。

| 只读工具 | 输入 | 返回 | 可以怎样使用 |
| --- | --- | --- | --- |
| `inspect_product` | 商品图 Base64，可选名称和 `include_cutout` | 主色、尺寸、主体边界、风险提示，可选透明 PNG | 上传前检查商品是否容易抠图 |
| `search_references` | 商品图 Base64，可选风格和 `top_k` | 主体库和设计库的候选、品类、分数 | 外部助手先列出可用的设计参考 |
| `evaluate_design` | 已完成的 `job_id` 或 `demo` | 白底、位置、组图差异、文案与排版风险 | 复检已经生成的套图 |

[示例客户端](../scripts/mcp_client.py)复用 LangGraph 的角色节点。传图时依次走商品分析和检索，传入作品编号时再调用质检。MCP 检索用轻量视觉特征，完整工作台还具备多路语义检索。三项接口都只读，不能通过它们确认草稿、提交渲染或覆盖作品。

### 在这台 Windows 电脑上验证

在项目根目录打开 PowerShell。以下命令使用 Docker 工作台现有的数据卷，第一条分析项目自带的水瓶，第二条复检内置的 `demo` 示例作品。

```powershell
wsl.exe -d MopianAgent --exec docker compose exec -T studio python -m scripts.mcp_client
wsl.exe -d MopianAgent --exec docker compose exec -T studio python -m scripts.mcp_client --job-id demo
```

**本次验证结果**　水瓶被识别为「水瓶」，主体库与设计库各返回 3 条。独立的 `demo` 质检返回 0 条一般风险和 0 条排版风险。这里的 `demo` 与前面新做的水瓶是两个不同的质检对象。

外部客户端要建立长期会话时，启动模块为 `app.mcp_server`，示例调用模块为 `scripts.mcp_client`。连接参数和输入限制见 [MCP 接入说明](mcp.md)。

<a id="run"></a>
## 11 · 在自己电脑上复现

### 11.1 启动与日常操作

项目目录为 `D:\电商图片设计agent`，已配置的 WSL 发行版为 `MopianAgent`。日常访问地址是 [http://127.0.0.1:18136/](http://127.0.0.1:18136/)。

| 想做什么 | 操作 |
| --- | --- |
| 启动已构建的工作台 | 双击根目录的 [启动商品图工作台.cmd](../启动商品图工作台.cmd) |
| 修改源码后重新构建 | 在 PyCharm 选择「智绘 Agent 工作台」，或右键运行 [scripts/run_local.py](../scripts/run_local.py)。返回码为 0 后，容器继续在后台运行 |
| 检查状态 | PowerShell 执行 `wsl.exe -d MopianAgent -- mopian status`，再查看[任务队列](http://127.0.0.1:18136/api/queue) |
| 核对模型选项 | 查看[模型列表](http://127.0.0.1:18136/api/model-options)。本次可见 DeepSeek Flash 和 GLM-Image，默认均走本地 |
| 停止服务并保留数据 | `wsl.exe -d MopianAgent -- mopian stop` |
| 在 Python 中打断点 | 从项目根目录运行 `.\.venv\Scripts\python.exe scripts\run_local.py --debug-local`。该模式使用本地线程池和 8126 端口，独立于 Docker 的工作卷 |

`.env` 保存本机配置和密钥，`.env.example` 供新环境参考。不要将真实密钥写入讲解材料、提交到 Git 或贴进截图。`MopianAgent`、`mopian` 是现有环境及命令名，使用时保持原样。

### 11.2 现场演示的五个动作

1. **先开本地模式**。选「本地助手」「本地合成」「仅本地双库」「先看方案」，不勾选在线增强。
2. **上传样图**。选择 [bottle.png](../examples/queries/bottle.png)，输入「给这款水瓶做一套商品图」。拿到方案后先停一下，说明这时还没有正式成品。
3. **给观众看两次修改**。先在卖点图写「随手拎起」并把主体改为靠左，再发送「整套换成暖调，细节图去掉文字」。保存后重新打开对话，检查改动是否都在。
4. **确认制作**。观察工具进度和检索参考。完成后检查商品外观、标题、主体位置和无字细节图。
5. **下载核验**。打开 ZIP，逐张查看四种用途的 JPG，再打开 `设计方案.json` 对照已确认的设计。

如果只需快速检查整条链路，可以用下面的自动验收命令。它会新增一条测试对话和一套作品，自动确认原始方案，跳过上面手动改稿的演示。

```powershell
wsl.exe -d MopianAgent --exec docker compose exec -T studio python -m scripts.smoke_demo --preview --kind bottle
```

[验收脚本](../scripts/smoke_demo.py)会检查队列、方案、SSE 结束事件、双库参考、ZIP 完整性和图片尺寸。需要单独验证改稿、并发确认和重启恢复时，可读 [test_drafts.py](../tests/test_drafts.py)。MCP 的接口和只读性测试在 [test_mcp.py](../tests/test_mcp.py)。

### 11.3 在 PyCharm 里按什么顺序读代码

| 顺序 | 建议断点 | 带着什么问题看 |
| --- | --- | --- |
| 1 | [runs.py](../app/presentation/routers/runs.py) 的 `send` | 页面提交了哪些字段，为什么先返回 202？ |
| 2 | [turn.py](../app/application/workflows/turn.py) 的 `ProductTurn` | 为什么能选择在线生图，同时先在本地策划？ |
| 3 | [main_agent.py](../app/application/agents/main_agent.py) 的 `run_agent` 与 `_reply` | 新图、确认和记忆命令怎样分流？ |
| 4 | [graph.py](../app/application/agents/graph.py) 的 `decide` 与 `handler` | 一个角色执行后，下一步由谁选？ |
| 5 | [fulfillment.py](../app/application/workflows/fulfillment.py) 的 `prepare` | 预览如何停在分镜阶段？ |
| 6 | [drafts.py](../app/application/usecases/drafts.py) 的 `edit_draft` | 「细节图去掉文字」如何只改一个镜头？ |
| 7 | [fulfillment.py](../app/application/workflows/fulfillment.py) 的 `confirm` 与 `produce` | 如何恢复版本、保留文案并开始制作？ |
| 8 | [design_tools.py](../app/application/tools/design_tools.py) 的 `run` | 哪些镜头要排版、评审或返工？ |
| 9 | [works.py](../app/application/usecases/works.py) 的 `archive` | 四张图和方案怎样汇总成一个文件？ |

默认的 PyCharm 运行项只负责启动 Docker。想让业务断点在本机命中，请给 `scripts/run_local.py` 配置 `--debug-local` 后选择 Debug。若要追踪 Redis 的领取、租约和恢复逻辑，应观察 Docker 中的 Worker，单进程调试看不到这部分路径。

<a id="talk"></a>
## 12 · 如何解释项目效果和技术取舍

### 12.1 两组离线评测该怎样读

以下数据来自项目已有的《本地离线复测》记录，存放在本机 `output/墨片Agent-20261230复测/复测结果.md`。下表保留了该记录的样本和统计口径，本次水瓶演示没有重跑这两组实验。

| 问题 | 评测条件 | 结果 | 能说明什么 |
| --- | --- | --- | --- |
| 双库能否找到同类商品？ | 16 张留出实拍图，覆盖手提包、水瓶和音箱。每图取前 5 条，空缺计未命中 | 主体库 80/80，**100%**。设计库 74/80，**92.50%** | 衡量这 3 类的同品类 Precision@5。设计库水瓶只有 9/15 命中，总分不能代表每类效果，也不能推断精确 SKU 匹配率 |
| 压缩历史能否少占上下文并保留要求？ | 24 组长对话，分别预置 12、32、64 轮，使用模拟模型响应，比较末轮输入 | 历史部分估算 Token 从 29,958 降到 15,403，减少 **48.58%**。末轮可见有效约束从 27/63 增至 63/63 | 衡量历史消息压缩与约束保留。完整请求估算输入只下降 **16.01%**，不能把 48.58% 当作实际费用降幅 |

可以从三个层面评价项目。先看工程链路能否交付，再看检索和约束保留是否有效，最后才是商家真实的改稿次数、采纳率和销售表现。表里的数据只覆盖前两项。

### 12.2 一分钟项目介绍

> 智绘 Agent 面向需要频繁做商品图的中小电商商家。商家上传一张实拍图，可以先看四张图各自的文案和构图，通过卡片或对话修改，确认后得到一套可下载的商品图。
>
> 我把任务分成商品分析、参考检索、营销文案、视觉设计和质量评审五个角色。LangGraph 根据已有结果决定下一步，LangChain 把业务能力封装成带参数约束的工具。商品主体来自商家素材，系统从两个图库找商品和版式参考，再结合设计知识完成构图。
>
> 比如这次水瓶案例，商家指定「随手拎起」、水瓶靠左、细节图无字。系统把这些要求保存到第三版草稿，确认后只继续做排版和检查。最后四张图全部通过交付验证。这个案例体现了项目最重要的设计取舍，就是让商家控制内容，让系统承担检索、排版和复核。

### 12.3 三个常见追问

**为什么使用 LangGraph，而不把所有动作写成一条固定流程？**

因为检索可以关闭，白底图和其他镜头的步骤不同，局部排版也可能需要修正。图处理角色之间的往返，业务依赖表决定当前哪些动作已经具备条件。

**本地模式没有调用在线大模型，还算用了 Agent 吗？**

这里可以从执行过程解释。程序读入目标，观察工具结果，按角色权限选择下一步，必要时调整或停止。决策可以来自本地策略，也可以来自已授权的模型。应清楚区分角色决策次数、外部模型请求次数与最终生成的文件数。

**如果商家要求字体更大、文字更长、商品也要占满画面，系统怎么办？**

先在允许范围内尝试候选布局和局部修正。若仍无法保持文字可读性与确认内容，系统把冲突交还商家，保留可以继续修改的方案。此时商家能决定缩短标题、改变主体位置或重新选择风格。

---

**继续阅读**　[项目首页](../README.md) · [系统架构](architecture.md) · [部署说明](deployment.md) · [异步队列](stream-queue.md) · [设计记忆](design-memory.md) · [执行追踪](execution-tracing.md) · [MCP 接口](mcp.md)

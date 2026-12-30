# 对话式商品图 Agent 的系统结构

![单机系统架构图](system.svg)

## 执行成功与故障接管

下图以队列模式为例。任务账本是状态依据，Redis 消费组负责分发。补投与回收过期待确认消息可以同时发生。写入权限仍需通过任务令牌和租约校验。

```mermaid
sequenceDiagram
    participant C as 对话页
    participant A as FastAPI
    participant D as 任务账本
    participant R as Redis Streams
    participant W as Worker A
    participant B as Worker B
    C->>A: POST /api/runs
    A->>D: 同一事务保存会话、任务与输入
    A->>R: 发布任务 ID，投递失败由 Worker 补投
    A-->>C: HTTP 202，返回会话与运行 ID
    W->>R: XREADGROUP 领取消息
    W->>D: 领取执行令牌与租约
    loop 每个步骤
        W->>D: 续租，提交事件、有效断点与可复用回执
        A-->>C: SSE 增量事件
    end
    alt 正常完成
        W->>D: 发布作品，结算任务
        W->>R: 确认并移除消息
    else Worker 退出且租约到期
        B->>R: XAUTOCLAIM 接管待确认消息
        B->>D: 核验完成状态、调用回执和执行令牌
        alt 成果已经提交
            B->>D: 修复终态，跳过重新生成
        else 有未确认的外部效果
            B->>D: 标记失败，等待人工核实
        else 可安全恢复
            B->>D: 领取新令牌并校验断点，继续未完成步骤
            B->>D: 提交结果并结算
        end
        B->>R: 确认消息，最终失败时记录死信
    end
    C->>A: 获取作品或下载套图
```

本次[隔离实验](performance.md)实测了带断点的进程接管和有消息时重启 Redis。集群时钟、异地共享、外部支付不确定性均不由这两项实验保证。具体约束见[队列说明](stream-queue.md)。

## 工具与数据流

```mermaid
flowchart TD
  UI[React 对话页] -->|POST /api/runs| API[FastAPI]
  API --> Route[模型目录与本轮配置]
  Route --> Chat[持久化会话与任务]
  Chat --> DB
  Chat -->|任务 ID| Stream[Redis Streams]
  Stream --> Worker[独立 Worker 消费组]
  Worker -->|租约、工具断点与回执| DB
  Worker --> Harness[单轮 Harness 与预算]
  Harness --> Main[LangGraph 主流程]
  Main --> Decide[Orchestrator 业务编排]
  Decide <-->|工具定义与观察摘要| LLM[对话模型或本地规则]
  Decide -->|每步一个操作| Tools[LangChain 工具与参数校验]
  LLM --> Gateway[模型适配器与预算预留]
  Registry[版本化 Prompt Registry] --> Gateway
  Tools --> Supervisor[Supervisor 与角色预算]
  Supervisor --> Analyst[商品分析]
  Analyst --> Vision[分离和识别底图]
  Supervisor --> Researcher[竞品检索]
  Researcher --> Subjects[主体前景检索]
  Researcher --> Designs[整图与目标配色检索]
  Subjects --> Library[(本地双向量库)]
  Designs --> Library
  Subjects --> Coverage[核对同品类的正式商品与设计图数量]
  Designs --> Coverage
  Coverage -->|样本足够| Study
  Coverage -->|需要补充| Discover[按品类与可见特征生成中英文短词]
  Discover --> Parse
  Parse -->|对话自动发现| Match[标题、底图余弦相似度与质量筛选]
  Match -->|合格候选| Study
  Match -->|允许持久化且启用 MySQL| SQL[(商品与图片原件)]
  SQL --> Ingest
  Match -->|允许持久化且只写向量| Ingest
  Library --> Turn
  Tools --> Search[平台图搜或品牌目录]
  Search -->|允许采集的平台候选| Ingest[来源和质量检查、图片去重]
  CLI[离线导入命令] --> Manifest[本地商品清单与已审核图片]
  Manifest -->|校验商品和 SKU、分段长详情图| Ingest
  Direct[商品页采集命令] --> Sites[公开 HTTPS 页面或离线网页归档]
  Sites --> Parse[淘宝、京东、Amazon 商品区解析]
  Parse -->|命令行采集| Ingest
  Ingest --> Staged[(采集来源与待编码任务)]
  Staged -->|领取任务| Encode[主图分离前景、详情与辅图保留版式]
  Encode -->|事务发布向量与缩略图| Library
  Researcher --> Study[参考图排序与构图、色调、文案分析]
  Supervisor --> Art[新建、修改或查看套图]
  Vision --> Turn[ProductTurn 本轮上下文]
  Search --> Turn
  Study --> Turn
  Turn -->|结构化结果| Main
  Art --> Flow[DesignAgent 与 GenerateSet]
  Knowledge[本地设计知识库] --> RAG[分镜检索与约束筛选]
  RAG --> Study
  RAG --> Creative[视觉分镜与本地策划]
  Flow -->|就绪任务| Supervisor
  Supervisor --> Writer[营销文案]
  Writer -->|商品事实与文案方案| Flow
  Supervisor --> Designer[视觉设计]
  Designer --> Creative
  Creative --> Gateway
  Creative -->|先看方案| Draft[保存分镜与素材，释放 Worker]
  Draft --> DB
  UI -->|卡片或对话编辑| Draft
  Draft -->|确认当前版本| Stream
  Creative -->|一键出图| Render[动态分区与分层合成]
  Flow -->|读取已确认分镜| Render
  Supervisor --> Reviewer[质量评审]
  Render --> Reviewer
  Reviewer -->|问题与目标图| Supervisor
  Reviewer -->|交付检查| Files[本地成图与方案]
  Tools -->|开始、进度、结果| Trace[RunTrace]
  Chat -->|启动、结束、中断| Trace
  Trace --> DB[(单机 SQLite 或集群 MySQL)]
  DB -->|SSE 增量与会话快照| UI
```

## 第十八阶段模块地图

[查看第十八阶段回归记录](regression-18.md)

参考 Globex 的分层方式，智绘按设计、商品、检索和会话组织业务。所有服务在本项目内装配。API 和 Worker 使用同一套应用用例与模型路由，启动时无需导入 Globex。

```mermaid
flowchart LR
  Browser[对话页] --> Routes[六组 FastAPI 路由]
  Routes --> Submit[任务提交]
  Submit -->|本机| Run[对话与套图工作流]
  Submit -->|队列| Dispatch[任务账本与 Redis Streams]
  Dispatch --> Worker[Worker 执行入口]
  Worker --> Run
  Run --> Agent[主 Agent 与 Harness]
  Agent --> Tools[按轮注册工具]
  Tools --> Roles[Supervisor 与五个角色工具]
  Roles --> Retrieval[检索与设计知识库]
  Roles --> Design[分镜与素材校验]
  Design --> Render[合成、排版与质检]
  Render --> Store[发布作品]
  Routes --> Works[读取、编辑、导出]
  Works --> Store
```

上图表示运行顺序。代码依赖由端口和[组合根](../app/composition.py)约束，具体实现由组合根传入。

| 层 | 入口与职责 | 依赖约定 |
| --- | --- | --- |
| 领域 | [design](../app/domain/design)、[catalog](../app/domain/catalog)、[retrieval](../app/domain/retrieval)、[session](../app/domain/session) 定义数据、规则与端口。[execution.py](../app/domain/execution.py) 保存通用预算和执行记录类型 | 只引用本层的项目模块 |
| 应用 | [agents](../app/application/agents)、[tools](../app/application/tools)、[workflows](../app/application/workflows)、[usecases](../app/application/usecases) 协调对话、工具、断点、作品和商品采集 | 可引用领域和应用模块。禁止直接依赖 HTTP 框架、数据库驱动与模型运行时 |
| 应用 | [retrieval](../app/application/retrieval)、[product](../app/application/product)、[design](../app/application/design)、[evaluation](../app/application/evaluation) 负责召回、真实素材、分镜和质检。[harness](../app/application/harness)、[prompts](../app/application/prompts)、[memory](../app/application/memory) 提供执行治理、模板和偏好 | 检索通过 DesignTextEncoder 获取语义向量，记忆通过 MemoryStore 读写 |
| 基础设施 | [llm](../app/infrastructure/llm)、[commerce](../app/infrastructure/commerce)、[embedding](../app/infrastructure/embedding)、[vector](../app/infrastructure/vector)、[vision](../app/infrastructure/vision)、[rendering](../app/infrastructure/rendering)、[composition](../app/infrastructure/composition)、[lighting](../app/infrastructure/lighting) 实现模型、采集、向量与图像处理 | 可使用领域和应用接口。图像合成目录与根目录的服务装配文件职责不同 |
| 基础设施 | [persistence](../app/infrastructure/persistence)、[queue](../app/infrastructure/queue)、[observability](../app/infrastructure/observability) 实现数据存取、投递、恢复与追踪 | 此层不导入路由、启动入口或组合根 |
| 接口 | [server.py](../app/presentation/server.py) 创建应用，管理生命周期，注册路由，最后挂载静态页面 | 具体服务经 [StudioDep](../app/presentation/dependencies.py) 从当前应用获取，路由不自行创建服务或访问数据库驱动 |

### 从页面定位后端

| 页面操作 | 路由模块 | 主要处理位置 |
| --- | --- | --- |
| 选择对话模型、生图模型、检索模式，查看队列 | [system.py](../app/presentation/routers/system.py) | [模型目录](../app/infrastructure/llm/model_registry.py)、[调度器](../app/infrastructure/queue/dispatcher.py) |
| 读写设计记忆和反馈 | [memory.py](../app/presentation/routers/memory.py) | [记忆规则](../app/application/memory)、[存储实现](../app/infrastructure/persistence/design_memory.py) |
| 历史对话、底图预览与删除 | [threads.py](../app/presentation/routers/threads.py) | [对话用例](../app/application/usecases/conversation.py)、[预览处理](../app/application/product/previews.py) |
| 上传底图、发消息、接收 SSE、查看参考图 | [runs.py](../app/presentation/routers/runs.py) | [任务提交](../app/application/usecases/submission.py)、[本轮上下文](../app/application/workflows/turn.py) |
| 方案卡与对话修改、确认或取消 | [drafts.py](../app/presentation/routers/drafts.py) | [增量修改与保护](../app/application/usecases/drafts.py)、[草稿存储](../app/infrastructure/persistence/drafts.py) |
| 风格预览和示例 | [assets.py](../app/presentation/routers/assets.py) | [合成器](../app/infrastructure/rendering/compositor.py) |
| 创建套图、复用实拍、修改文案与打包 | [jobs.py](../app/presentation/routers/jobs.py) | [作品用例](../app/application/usecases/works.py)、[套图工作流](../app/application/workflows/workflow.py) |

公共 HTTP 行为集中在 [middleware.py](../app/presentation/middleware.py)、[schemas.py](../app/presentation/schemas.py)、[uploads.py](../app/presentation/uploads.py) 和 [resources.py](../app/presentation/resources.py)。保留同步 `/api/chat`、异步 `/api/runs` 和旧客户端使用的 `/api/config`。模型目录与密钥的边界保持不变。

### 启动、兼容与测试

- [launch.py](../app/launch.py) 负责进程启动。[worker.py](../app/worker.py) 管理租约与子进程，[dispatch.py](../app/dispatch.py) 恢复执行上下文。任务的 SQL 和投递由 [queue/dispatcher.py](../app/infrastructure/queue/dispatcher.py) 负责。
- 原有 CLI、`app.presentation.server:app`、`create_app` 和 `Studio` 入口保持不变。项目内脚本和测试已更新导入路径。自行编写的脚本如直接导入旧的内部文件，需要按上表调整。保留旧 Worker 配置中的 [TraceConfig 导入路径](../app/infrastructure/tracing.py)。
- 不需要重建 SQLite、MySQL、Redis 或向量索引。已有集群不要重新执行 `init`。更新运行中的项目时，应在任务空闲后让 API 与所有 Worker 一起加载同一版本。
- [架构测试](../tests/test_architecture.py) 校验分层导入、请求字段、接口状态码、实例隔离和本地表名。完整回归需本机具有 Redis、MySQL 服务端程序和本地设计模型权重。集成用例使用独立临时目录和测试实例。

```bash
MOPIAN_TEST_REDIS=1 MOPIAN_TEST_CLUSTER=1 .venv/bin/python -m pytest -q
.venv/bin/ruff check app scripts tests
.venv/bin/ruff format --check app scripts tests
npm --prefix frontend run build
```

## 模块职责

[第十七阶段跨服务器调度](distributed-queue.md)将任务、会话、事件、记忆、模型回执、工具断点和成品保存在独立 MySQL。Redis 消费组按空闲进程分配工作。单机仍用 SQLite 和本地文件。两种方式共用任务状态机和 Agent，集群中的 Worker 通过主库时间、行锁和执行令牌防止旧进程重复提交。

[第十三阶段执行治理与追踪](execution-tracing.md)覆盖 API、对话、主工具、本地模型、设计调度及模型请求。页面事件和执行追踪使用同一条业务链路，追踪服务按应用实例隔离。

见[执行控制、提示词和设计检索](design-harness.md)。主 Agent 的适配层在 `main_agent.py`，下一步决策在 `orchestrator.py`，每步校验和分发在 `product_tools.py`。商品检索和作品交付分别由 [search.py](../app/application/retrieval/search.py) 和 [fulfillment.py](../app/application/workflows/fulfillment.py) 处理。

- `app/domain/design/models.py` 定义 Brief、Profile、DesignPlan、Shot、Copy 和图片大小边界。端口定义在 `ports.py`。
- `app/application/usecases/conversation.py` 加载最近六轮文字、当前商品摘要和当前对话最后成功的作品。后端接收主 Agent 的操作，校验、写入会话并提交至队列。每轮最多执行一次制图。
- `app/application/agents/agent.py` 选择图文模型或本地文案，挑选用户卖点，分配不同图片的内容。基础过滤拦截模型提出的数字和部分夸大用语，不能代替商家审核。
- `app/domain/retrieval/references.py` 定义品类映射、Catalog 端口、候选商品 Product、样本 Sample 和研究结果 Study。旧 DesignPlan 的 references 默认为空。
- `app/application/retrieval/research.py` 编排候选筛选、去重、视觉排序、构图与文案分析。adapt 根据结果调整设计，art_direction 只输出经过约束的留白和灯光建议。
- `app/infrastructure/commerce/shops.py` 读取固定店铺目录与公开商品图片。`app/infrastructure/vision/reference_vision.py` 调用本机 Vision 工具比较底图和图库，缺少工具时保留像素分析。
- `app/application/workflows/workflow.py` 管理识别、策划、场景、渲染的顺序与进度。作品状态为 queued、running、done 或 failed。每个 Worker 同时处理一个任务，任务库的唯一约束限制每个对话同时只能执行一轮。对话修改会复制上一版的主体，复用未变化的文件。
- `app/infrastructure/vision/vision.swift` 使用系统视觉框架。Python 适配器负责图片格式校验、EXIF 方向处理、主体提取、颜色与类别。Swift 程序不负责排版。
- `app/infrastructure/rendering/compositor.py` 用主体轮廓限制标题宽度，按实际字体测量行宽，白底主图等比居中。文案和商品分别合成。编辑时复用已保存的主体和背景。
- `app/infrastructure/config.py` 读取服务端环境。启动时 `app/infrastructure/llm/model_registry.py` 将可用模型绑定到只读的 Route 和 Settings。每次请求分别校验对话模型、生图模型和检索模式，组合只在当前轮有效的配置快照。对话模型决定工具决策与对话协议，生图模型决定场景服务和辅助视觉分析，检索模式决定可用来源。历史记录在 `run.selection` 中保存三个公开显示名。配置入口见 [后端环境示例](../.env.example) 与 [模型目录](../configs/models.toml)。
- `app/infrastructure/llm/model_connection.py` 校验外部地址，固定请求 IP 并保留原始 Host 与 TLS 主机名。图片下载使用独立的无认证请求。接口错误只报告类别与 HTTP 状态，不回显响应体。
- `app/infrastructure/llm/provider.py` 隔离 HTTP 服务合同，`storage.py` 持久化任务和对话。旧任务无需迁移，未关联对话的已完成作品可按原任务 ID 读取。组合根为 `app/composition.py`。
- `app/presentation/server.py` 负责创建应用和注册路由。作品路由检查文件白名单，[作品用例](../app/application/usecases/works.py)负责实拍复用、文案编辑和版本一致的压缩包。前端通过 SSE 订阅工具事件，旧任务保留轮询，以 `#chat/<id>` 恢复对话。
- `frontend/src/` 下的 Composer、ToolActivity、ReferenceReport、Artifacts、Sidebar 和 Dialog 分别负责消息输入、工具时间线、来源与分析展示、结果预览、会话导航和文案编辑。API 类型和文件 URL 生成集中在 api.ts。

## Globex 只读连接

`config.with_globex` 按两个独立开关加载 `STUDIO_GLOBEX_ENV` 指定的 dotenv 文件。禁用变量展开，不执行 shell，不将 Globex 凭据导入全局环境。只接受 `api.deepseek.com` 的对话连接和 `open.bigmodel.cn/api/paas/v4` 的智谱连接。显式配置的自有连接优先，缺少字段时整组校验失败。模型目录中的其他条目不会继承 Globex 的思考参数。

`STUDIO_MODEL_FAKE_IP` 默认关闭。开启后仅当解析结果全部位于代理虚拟段 `198.18.0.0/16`，并且请求属于指定 HTTPS 主机和默认端口时生效。模型请求仅限两个官方域名，取图限智谱返回的 `maas-watermark-prod-new.cn-wlcb.ufileos.com`。继续固定解析地址、校验原域名证书、禁止重定向。取图使用独立的无凭据 GET，短暂网络故障以及 502、503、504 最多重试一次，生图 POST 最长等待响应数据 360 秒，对话请求保持 150 秒。模型 POST 不自动重发。连接测试见 [test_globex_backend.py](../tests/test_globex_backend.py)。

## 主 Agent 与工具

[LangGraph 工作流](../app/application/agents/graph.py) 只编译一次。对话和镜头制作共用这张图。决策节点根据可用工具和执行回执选择商品分析、竞品检索、营销文案、视觉设计、质量评审或交付节点。节点完成后重新决策，直到任务结束。图状态只有节点名和步数，文件、预算和运行时对象留在本轮上下文。五个角色都在同一任务进程内执行，增加角色不会增加 Worker。

LangChain 用 Pydantic 入参注册对话工具及角色工具，通过 `RunnableLambda` 接入已配置的模型适配器。[Supervisor](../app/application/agents/supervisor.py) 校验授权、可用动作和剩余预算。每轮保留独立的角色记录，文件路径和密钥由服务端掌握。

1. `conversation.py` 锁定本轮对话并占用任务名额，`turn.py` 绑定当前底图、最近六轮、上一版作品和服务端配置。图片、店铺响应、候选链接和任务目录留在服务端。
2. `main_agent.py` 的主流程 在有图时先调用识别工具。原生模型逐步读取文字和结构化摘要，选择下一项工具或直接回答。模型可从候选数量、来源可用性、主体位置、色调和文案结构判断下一步。对话接口不接收图片、商品页原句、OCR 原文或访问凭据。独立图文服务与图搜仍按配置接收缩略图。
3. `product_tools.py` 每步重新计算允许的工具及来源。模型一次返回多项独立检索时，先校验整批工具、参数和来源，再逐项调用 LangChain 工具并发送事件。本地库先于平台检索，每个工具执行前重新校验。重复调用或混入分析、制图时整批拒绝。Pydantic 拒绝额外字段，模型不能控制服务器地址、文件路径、凭据或任务编号。整轮上限 8 次工具调用，制图至多一次。制图或查看完成即结束。
4. JSON 兼容模型返回一次 Direction，规则模式直接解析文字。这两条路径使用相同工具，按候选及分析状态推进。对话选 `local` 使用本地规则，仍按本轮指定的生图服务和检索范围执行。对话选 `auto` 优先自定义连接，再按目录顺序选择可用模型，缺少对话模型时启用规则。
5. 原生模型返回空文本或文本被截断时，仅对附新底图且明确要求制图的请求尝试本地合成。只读、采集、尚需外部检索或下载、已有制图任务等情形不自动恢复。拒答、异常协议和非法工具调用均停止。恢复过程使用已有底图和本地背景，不重发模型请求。

| 工具 | 使用条件和返回结果 |
| --- | --- |
| `inspect_product` | 有新图，先分离主体，返回品类、颜色和尺寸。按配置增加图文识别 |
| `search_subjects` | 主体库有素材且本轮允许。用商品前景查同品类邻居，按商品 ID 去重 |
| `search_designs` | 设计库有素材且本轮允许。用完整画面和可选目标色调查找设计构图 |
| `search_products` | 允许检索且有新图。来源为 auto、brand 或启用的平台，受用户要求约束。返回商品数、图数、平台状态和可选的采集统计。跨平台没有可用样本且未限定平台时，最多再查一次品牌目录 |
| `analyze_references` | 本轮有候选图才可调用。选出可用主图和详情图，返回构图、色调及文案结构。如只要求分析，单独保存报告与参考缩略图 |
| `create_product_set` | 允许制图且已完成必要的检索和分析。复用识别结果及选中的参考，应用用户指定的文案和风格，按模式保存待确认分镜或继续制作四张图片 |
| `revise_product_set`、`show_product_image` | 未传新图且有已完成作品，修改或查看当前会话最近的作品。纯查看不创建任务 |

### MCP 只读工具

[命令行客户端](../scripts/mcp_client.py)复用同一张 LangGraph 图，按输入选择商品分析、检索和质量评审节点。各节点通过 MCP 客户端调用[本地 stdio 服务](../app/mcp_server.py)。工作台继续在进程内执行原有工具，两条路径共用视觉、检索和质量评估代码。MCP 进程不创建 `Studio` 或 `JobStore`，连接时不会触发任务恢复。详见[运行示例与数据边界](mcp.md)。

## 方案确认与恢复

工作台上传时向 `/api/runs` 发送 `creation_mode=preview` 和 `planning_mode=local`。选 `instant` 跳过人工确认，选 `online` 才允许策划使用已选的在线模型和检索能力。明确要求离线或禁止检索时继续收紧范围。只分析不会建草稿。旧脚本省略 `creation_mode` 时，`/api/runs` 和 `/api/chat` 沿用原逻辑。`/api/jobs` 仍直接制作。

1. [分镜](../app/application/tools/design_tools.py)完成 `direct_shots` 时，先看方案模式把当前 `DesignPlan`、制作配置的公开 ID 和素材存入现有数据库。此轮状态为 `done`，返回 `turn.draft`，不占用 Worker。卡片只预览抠图、色调和位置。
2. [方案卡](../frontend/src/PlanCard.tsx)和对话共用 PATCH 接口。JSON 带 `thread` 和 `version`。手工修改可传 `style` 及 `shots`，对话只传 `message`。文字指令在本地按子句解析。无法确定图种时返回 422，整批不写入。
3. 确认时在同一个事务中认领版本、登记制作任务。重复提交同一版本复用任务。旧版、已提交后修改或未经修改再次提交质检问题均返回 409。草稿已取消、已过期或不属于该对话时返回 404。
4. [制作流程](../app/application/workflows/fulfillment.py)直接读取已确认方案，不重新识别和策划。质检保护文案、显隐、风格和指定位置。排版仍冲突时退回问题图片和原因，保留可用背景。改风格会使原背景失效。确认后产生独立制作轮次，按新 `run.id` 订阅 SSE。
5. `design_drafts` 只维护当前版本，素材位于 `studio_files` 的 `drafts` 范围。有效修改和质检退回按 `STUDIO_DRAFT_DAYS` 重新计时，默认 7 天。访问和启动时清理过期数据，服务空闲时每小时回收。制作中不回收。交付后只暂留版本和任务的关联，清理草稿不会删除作品。
6. 队列仍使用原租约、业务断点和外部调用回执。非队列模式重启时，[运行日志](../app/infrastructure/persistence/journal.py)会把已经完成的套图重新关联到对话。若确认后尚未完成，系统保留可用草稿，作废旧确认版本，等待用户核对后重新提交。

以第 1 版卖点图为例，向 `PATCH /api/drafts/{id}` 发送以下 JSON，替换实际对话 ID。

```json
{
  "thread": "0123456789abcdef0123456789abcdef",
  "version": 1,
  "shots": {"feature": {"headline": "随手拎起", "anchor": "left"}}
}
```

每次使用返回的最新版本。下一次 PATCH 带 `message` 为「整套换成暖调，细节图去掉文字」。确认和取消只传当前 `thread`、`version`。风格可选 `garden / warm / cool`，位置可选 `auto / left / center / right`。三张宣传图 `scene / feature / detail` 可修改 `headline / subtitle / hidden / anchor`。白底图 `white` 固定无字居中。

## 混合检索

模型可用时，CLIP 提供基准语义，SigLIP 2 和 DINOv2 分别补充语义与外观证据，PP-OCRv5 提取包装短词。主体与设计在各自候选集中使用[加权 RRF](../app/application/retrieval/fusion.py)合并通道名次。缺少多路权重或可用缓存时允许回退。用[检索配对评测](../eval/multichannel.md)比较同类率，用[性能评测](performance.md)查看实际执行的工具、检索耗时与恢复行为。两个评测的筛选条件和分母不同。

主 Agent 的自动检索分支在 [ProductTurn](../app/application/workflows/turn.py) 内绑定本轮品类、允许的平台和写入范围。[主流程](../app/application/agents/main_agent.py) 根据可用工具和真实命中量依次调度识别、双库查询、按需补搜和参考分析。切换到原生工具模型后，检索前置步骤仍由后端约束，模型只看到结构化摘要，无法指定 URL、文件或权限。

[检索词生成](../app/application/retrieval/search_terms.py) 结合用户指定的品名和视觉模型推断，由 [SearchTerms](../app/domain/catalog/discovery.py) 校验。已有品类保留 CLIP 原型，新品类按名称精确分组，不参与旧品类投票。[CategorySearch](../app/infrastructure/commerce/category_search.py) 复核商品身份和标题。[DiscoverProducts](../app/application/usecases/discovery.py) 调用 [CandidateMatcher](../app/infrastructure/vector/candidate_match.py) 按图筛选，再通过 [DiscoveryStore](../app/infrastructure/commerce/discovery_store.py) 提交 MySQL，复用现有队列写入向量并记录同步进度。合格画面直接交给当轮 `ReferenceSearch`，无需再次下载。详见[自动采集配置](product-collection.md#对话中自动发现同类商品)与[集成测试](../tests/test_open_discovery.py)。

参照 Globex 将图片编码、索引和工具分层。领域端口见 [visual.py](../app/domain/retrieval/visual.py)。[VisualLibrary](../app/application/retrieval/library.py) 负责组织入库与查询，组合根注入 [VisualEncoder](../app/infrastructure/embedding/visual_encoder.py) 和 [SQLiteVectorIndex](../app/infrastructure/vector/vector_index.py)。智绘独立运行，不依赖 Globex 进程、外部向量 API 或 Qdrant。

两个本地工具每轮各可调用一次，参数只有 `top_k` 和设计库可选的 `style`。服务端绑定本轮图片与检索范围。明确要求混合检索时，工具集会等选定且可用的检索渠道返回后再开放分析。新版菜单通过 `next_reference_tool` 统一约束原生工具和本地规则的执行顺序。选择仅本地双库时依次查询主体和设计，不访问平台。只指定单库或平台时缩小工具范围。

[ReferenceSearch](../app/application/retrieval/research.py) 将本地命中缩略图与外部候选放进同一次分析。本地按各库余弦排序，网络候选保留视觉距离与构图排序。轮流从各路选取，按 20 × 20 灰度缩略图差异排除近重复，最多 6 张。布局与色调优先统计完整画面，避免抠图白边干扰。入选素材参与分析和报告，原图与参考文案不会拼进作品。只查网络时保留原有流程。旧版非对话入口 `POST /api/jobs` 保持原来的检索方式。

详见[本地图库](visual-library.md)和[离线回归测试](../tests/test_visual_library.py)。

## 采集和向量发布

[商品页采集命令](../scripts/collect_products.py) 支持批量链接和网页归档。[公开读取器](../app/infrastructure/commerce/public_catalog.py) 处理访问规则、限流与响应上限，[归档读取器](../app/infrastructure/commerce/page_archive.py) 仅读取文件内资源。两个入口共用[商品链接与页面解析器](../app/infrastructure/commerce/product_pages.py)，每个平台单独定义主图、详情、标题和品牌区域。[采集应用层](../app/application/usecases/product_collection.py) 将每页转换为一条 `ProductRecord`，逐图交给第一阶段 `CatalogImporter`，不依赖付费图搜客户端。来源记录使用去掉分享参数的商品链接，队列只保留图片来源摘要。入口由本地操作者调用，模型无法指定访问目标或文件路径。详见[采集边界与验证](product-collection.md)。

离线入口 [import_products](../scripts/import_products.py) 直接装配本地读取器、视觉编码器和 SQLite，独立于 FastAPI、对话模型与平台客户端。[清单读取器](../app/infrastructure/commerce/local_catalog.py) 将 JSON、JSONL、CSV 转为 [ProductRecord](../app/domain/catalog/catalog.py)。[CatalogImporter](../app/application/usecases/catalog_import.py) 处理审核、品类、图片分段和批次报告。平台适配器与离线导入共用 `CatalogProduct`、`image_candidate`、`ImageIngestion` 与同一队列。下一轮检索直接查询已发布的素材，模型没有本地文件导入权限。

商品档案用平台、商品编号和可选 SKU 标识，`catalog_products` 通过 `market_origins` 与一到多张图片关联。图像内容相同的多个商品可以共用向量。既有库在正式导入时按需建表，保留原来的素材 ID 和向量。试运行在临时快照中走完整流程，可预览批内及跨批重复。见[批量导入说明](visual-library.md#按商品批量导入)与[离线集成测试](../tests/test_catalog_import.py)。

参考 Globex 的商品媒体、来源和待编码任务分层。[平台适配器](../app/infrastructure/commerce/marketplaces.py) 绑定平台和商品 ID。组合根仅对允许入库的平台装配 [MarketIngestion](../app/application/usecases/ingestion.py)。模型只能在本轮范围内选择检索来源，无法传入采集权限、原始链接、文件路径、数据库标识或重试指令。用户只要求采集时，来源限于同时允许检索和保存的平台，后台不会回退到品牌目录或执行渲染。

`ReferenceSearch.retrieve` 在启用采集时提前读取本轮候选，`analyze` 复用同一批解码结果。采集覆盖搜索工具返回的候选，参考图报告从中另行筛选。对话和旧版 `POST /api/jobs` 共用这一路径。平台请求失败、单图抠图失败或写入异常不会取消其他图片的分析。

[MarketQueue](../app/infrastructure/commerce/market_queue.py) 在本地 SQLite 内登记来源、分配任务租约并提交编码结果。编码在事务之外执行。本地版本在搜索步骤内逐张处理本批队列，因此本轮会增加编码时间，完成后下一次检索即可命中。详见[队列管理](visual-library.md#平台采集与来源追溯)和[采集测试](../tests/test_market_ingestion.py)。

## 实时进度与恢复

`activity.py` 在实际工具执行的边界产生 `TOOL_CALL_START`、`TOOL_CALL_PROGRESS` 和 `TOOL_CALL_RESULT`。每条事件有轮内递增的 seq，同一次工具的事件共享 call_id。结果含状态、摘要和毫秒耗时。每轮从 `RUN_STARTED` 开始，以 `RUN_FINISHED` 或 `RUN_ERROR` 结束。流中只传展示字段，不传原始工具入参、模型推理或服务响应。

`journal.py` 以轮次 ID 和 turns.seq 关联任务库中的 runs 快照。API 每 250 毫秒检查活跃订阅的增量，空闲约 12 秒发送 SSE 心跳。前端以最后收到的序号续读，发现序号不连续、断线或终态时重新拉取会话。只读重连不重发任务。刷新和切换会话不会取消后台执行。API 重启保留已入队轮次，Worker 接管规则见[异步任务队列](stream-queue.md)。回归测试见[实时事件与恢复](../tests/test_run_events.py)、[独立 Worker](../tests/test_stream_queue.py) 和[主 Agent](../tests/test_main_agent.py)。

## 跨平台图搜

- `app/infrastructure/commerce/marketplaces.py` 实现 `ImageSearch` 端口。适配器按请求配置快照构建。只在有新图且启用同类参考时运行，旧方案的 `platforms` 默认为空，旧图片的 `role` 默认为展示图。图搜不依赖本地品类命中。
- 在白底上合成 768 像素的主体缩略图，仅在内存中转成 Base64。万邦 `tglobal` 和 `jd` 分别提交 `upload_img` 和 `item_search_img`。按首件商品的 ID 请求 `item_get` 或 `item_get_desc`，提取详情 HTML 中的图片路径，不执行 HTML。Scrapely 使用 `/v1/structured/amazon/image-search` 并请求 `/v1/products` 的 full 档，排除标明为纯文字匹配的结果，图集首项为主图。
- 三个平台并行，互相独立。每家最多读取前三件主图和首件的两张详情或辅图。过滤外部地址，只从指定平台的图片 CDN 下载，凭据不参与图片请求。主图与详情图分别排序，跨平台按缩略图去重，最多保存 6 张参考缩略图。组合参考时根据主图确定布局，优先使用详情或辅图的光线及文案写法。
- `plan.references.platforms` 记录平台名、状态、有效候选数、提示。状态有 ready、partial、empty 和 unavailable。全部不可用时保留平台报告，未限定平台时可回退到品牌店铺。详情接口不返回图片时不虚构详情。回归测试参见 [test_marketplaces.py](../tests/test_marketplaces.py)，使用模拟 HTTP 传输、合成图片和临时数据目录。

## 品牌店铺检索与共用处理

1. **品类召回**。新底图先分离主体，按用户提供的商品名和识别品类匹配目录。每家店每个集合最多读取 12 个商品，过滤配件与无效条目。只访问代码中指定的 HTTPS 店铺和商品图片 CDN，不跟随重定向，不接受外部传入的检索地址。
2. **筛选与去重**。按名称、颜色提示和店铺交替取样，优先选择主图和场景辅图，共读取至多 8 张图片。macOS 工具的 `--study` 模式计算图像特征距离、显著区域和 OCR。结合形状、画面跨度、店铺和色调排序，再按商品链接和灰度缩略图差异去重，最多保留 3 个样本。
3. **分析与设计**。本机估算每张图的视觉重心、主体跨度和边缘色调。文案按图中文字、商品描述、标题的顺序选取信息源，用关键词规则区分参数、功能、场景、设计等表达方式。以样本多数位置和跨度中位数安排商品和标题，宽幅主体优先居中。自动风格结合样本色调和底图主色，指定要求优先。卖点图展示底图细节，白底图与细节图沿用原主体。
4. **数据边界**。网页原文和 OCR 结果不会加入生图提示或用作商品事实。报告保留店铺、商品标题、链接、特征及文字信息来源。只有入选缩略图保留在任务目录，ZIP 包含方案和四张成图。对话改图复用原报告及缩略图，不再访问店铺。启动时预制的 demo 不查询店铺。
5. **状态与关闭方式**。没有请求检索时 `plan.references` 为空。已分析为 `ready`，品类未知为 `unknown`，没有可用样本为 `empty`，检索失败为 `unavailable`。后三种继续原有制图流程。服务启动时默认开启检索，设置 `STUDIO_SHOPPING=0` 可禁用外部检索，`STUDIO_VECTOR_SEARCH=0` 可禁用本地检索。页面只保存三个选项 ID，识别到「不要搜索」时禁用检索工具。API 调用方也可传 `search_mode=off`。

## HTTP 接口

| 方法和路径 | 用途 |
| --- | --- |
| GET /api/model-options | 返回 defaults、chat_models、image_models、search_modes。选项只含 id 和 name，默认值由服务端生成 |
| GET /api/models | 兼容旧版。返回 default_id 和 models，每项仅 id、name。兼容读取 /api/config 时返回同一份公开目录 |
| POST /api/runs | multipart 的 message、image、thread、chat_model_id、image_model_id、search_mode，可选 style、creation_mode 和 planning_mode。首次省略 thread。返回 202 与会话快照，最后一轮的 run.id 用于订阅 |
| GET /api/runs/{run_id}/events | SSE。可用 ?after=序号 或 Last-Event-ID 请求头续读，头部格式为 轮次ID:序号。无新事件且已结束返回 204，游标不匹配返回 409 |
| GET /api/runs/{run_id}/references/{index} | 取仅分析时入选的参考缩略图，序号从 0 起 |
| POST /api/chat | 同一套表单和工具流程，同步等待本轮结束后返回会话。长任务推荐使用 /api/runs |
| GET /api/drafts/{id}/preview?thread={thread} | 获取方案卡的透明主体预览 |
| PATCH /api/drafts/{id} | 保存卡片或对话修改，返回带最新草稿的会话 |
| POST /api/drafts/{id}/confirm | 确认当前版本，返回 202 与会话快照 |
| DELETE /api/drafts/{id} | 取消尚未提交的方案并清理临时素材 |
| GET /api/threads | 按更新时间排列的对话、所含任务 ID 和运行状态。有待确认方案时返回 has_draft |
| GET /api/threads/{id} | 对话历史和各轮任务进度。查看消息携带 reference，指向当时版本与图种 |
| GET /api/threads/{id}/turns/{seq}/preview | 新上传的底图消息携带 preview_url。按对话 ID 和消息序号读取本地 WebP 预览，追加 ?small=true 读取缩略图 |
| DELETE /api/threads/{id} | 删除整条对话、预览及事件。执行中返回 409，找不到返回 404。保留已生成作品，阻止其作为独立旧对话重新出现 |
| GET /api/sample | 本地示例底图 |
| GET /api/styles/{style} | 背景样片，garden、warm 或 cool |
| POST /api/jobs | multipart 的 image、name、selling_points、style、chat_model_id、image_model_id、search_mode。直接制图复用检索和场景生成流程，跳过对话决策，返回 202 和 id。省略 style 自动选风格 |
| GET /api/jobs/{id} | 进度、错误或完整设计方案 |
| GET /api/jobs | 最近 60 个完成任务，不含只读 demo |
| GET /api/jobs/{id}/takes/{index} | 读取当前发布版本的实拍视角预览，越界时返回 404 |
| GET /api/jobs/{id}/files/{file} | cutout.png、scene.jpg、white.jpg、feature.jpg、detail.jpg、四张 -small.jpg 缩略图和实际入选的 reference-0.jpg 至 reference-5.jpg |
| PATCH /api/jobs/{id}/shots/{kind} | JSON 的 headline 和 subtitle，kind 支持 scene、feature、detail |
| GET /api/jobs/{id}/download | 四张高清 JPG 与设计方案 JSON 的 ZIP |

新表单同时提交三个 ID。检索值 `auto` 按样本量决定是否补搜，`local` 仅查双库，`web` 仅检索线上来源，`off` 跳过检索。可用范围以目录为准。未知 ID、缺项、重复字段、连接字段和新旧参数混用返回 422。旧客户端仍可单独使用 `model_id` 和 `search`，都省略时沿用服务端旧版默认路由。

以下命令使用本地助手和本地合成。复制第一次响应里的 id，等作品完成后再发送第二条。

```bash
curl -F 'chat_model_id=local' -F 'image_model_id=local' -F 'search_mode=off' -F 'image=@assets/headphones.png' -F 'message=商品名是头戴式耳机，突出柔和配色、弧形头梁' http://127.0.0.1:8126/api/chat
curl -F 'chat_model_id=local' -F 'image_model_id=local' -F 'search_mode=off' -F 'thread=<会话 ID>' -F 'message=换成暖调影棚' http://127.0.0.1:8126/api/chat
```

## 增加搜索来源

增加同类公开集合时，更新 `STORES`、`COLLECTIONS` 和 `KEYWORDS`，同步验证图片域名限制、目录可用性和去重效果。其他平台可实现 `Catalog.find` 与 `Catalog.photos`，在组合根注入。可使用 `tests/test_references.py` 中的离线替身验证检索、模型提示、版本复用和下载包。

# 第十三阶段 · 执行治理和链路追踪

## 本机查看

使用现有启动脚本。正常通过 FastAPI 启动时，智绘在数据目录的 `traces/spans.jsonl` 写入本机日志，单文件约 5 MiB，保留 3 份轮转历史。项目默认不外发追踪。页面展开本轮工具过程或「查看本轮用量」，可核对已确认 Token、未结算预留、按当前费率能估算的部分以及 Trace ID。没有请求远端模型的本地任务也可通过创建请求返回的 `X-Trace-Id` 查询。历史记录不补造链路。

在项目根目录执行以下命令，把 TRACE_ID 替换成一次请求的追踪编号。

```sh
.venv/bin/python -m scripts.trace_report TRACE_ID
```

报告默认保存在 `runtime/traces/TRACE_ID.html`，可在浏览器离线查看。使用自定义数据目录时传入 `--directory 数据目录/traces`。已有报告不会覆盖，可指定新的 `--output 文件名.html`。运行尚未结束或日志已轮转时报告可能不完整。运行中各步骤的耗时有重叠，不能相加。报告文件由使用者单独管理，不随日志轮转。

## 开启 Langfuse 或 Collector

所有配置均来自智绘自己的后端环境。更改后重启服务。默认值见 [环境模板](../.env.example)。不开启远程导出也能使用页面及本机追踪。追踪配置和模型选择互相独立。

| 变量 | 用途 |
| --- | --- |
| STUDIO_TRACE_LOCAL | 1 开启本机追踪文件，0 关闭。对话和作品原有的执行摘要仍会保留 |
| STUDIO_TRACE_EXPORT | off 关闭网络导出，langfuse 直连，otlp 连接 Collector |
| STUDIO_LANGFUSE_URL | 当前项目的 Langfuse 根地址，如本机 http://127.0.0.1:3000 |
| STUDIO_LANGFUSE_SECRET_KEY | 智绘专用的项目 Secret Key |
| STUDIO_LANGFUSE_PROJECT_ID | 使用 Project ID 与 Secret Key 时采用 Bearer 认证 |
| STUDIO_LANGFUSE_PUBLIC_KEY | 仅在兼容 Basic 鉴权的实例使用，与 Project ID 二选一 |
| STUDIO_OTLP_ENDPOINT | 仅用于 otlp 模式，如 http://127.0.0.1:4318/v1/traces，不发送 Langfuse 凭据 |

直连模式自动附加 `/api/public/otel/v1/traces`。只允许 HTTPS 或本机回环 HTTP。配置无效会阻止启动，接收端在运行中故障则记录告警，不中断出图。批量上报队列最多 1024 个节点，每批最多 128 个，每秒尝试发送，正常关闭时排空。失败批次不重放，外部追踪可能缺失，保留本机记录用于排查。参见 [Langfuse OTLP 接入说明](https://langfuse.com/integrations/native/opentelemetry)。

每个应用使用独立 Provider 和固定服务名 `mopian-agent`，不安装全局探针，不读取 Globex 的追踪配置。会话使用加前缀的摘要，业务编号使用服务端生成的随机值。出站字段包含模型名、工具名、状态、计量及 Prompt 版本，禁止提交图片、提示词、响应正文、下载地址或异常堆栈。模型 ID 仅用于标识模型，不能填写凭据或用户信息。业务作品和会话仍按原有规则在本机存储。

## 运行边界

- API 入口建立本轮上下文，显式传递到聊天和渲染线程。HTTP 接收任务后可能先结束，异步任务继续记录同一条链。订阅进度及历史回放继续由 RunTrace 和 SQLite 负责。
- 主工具仍执行本轮可用集合、参数、来源、批次和终态限制。执行前核对只读意图、已提交作品和主体依赖。执行后验证结构、尺寸、数量、长度及部分危险内容。该过滤只处理已知模式，授权仍由服务端控制。
- 最多 8 次主工具调用和 17 个内部设计步骤。现有请求数、生图张数与 Token 限额继续生效。STUDIO_BUDGET_SECONDS 默认 900 秒，在进入下一次工具、设计步骤或模型请求时检查，当前网络请求按自身超时时间结束。
- STUDIO_BUDGET_FAILURE_LIMIT 默认 3。按本轮服务主机及模型统计连续失败，成功后清零，超限后阻止相同服务与模型的后续请求。原有明确拒绝的视觉限流重试仍计入预算。生图 POST 超时不自动重放，临时图片下载失败可单独重试。
- model.* 记录模型请求，provider.* 覆盖响应解析。供应商给出有效 usage 后，即使后续下载、解析或质检失败也保留计量。design.* 标识设计环节，harness.* 标识拒绝与降级。仅请求级失败计入模型 failures。查看异常时同时核对父级与子级，避免将本地降级误认为外部调用成功。

## 用量及费用

[费率表](../configs/pricing.toml)按服务主机和模型精确匹配。按[DeepSeek 费率](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)区分缓存命中、输入、输出和北京时间忙闲时段，节假日需要在 holidays 中手工维护。缺缓存字段时按普通输入估算。按[智谱费率](https://docs.bigmodel.cn/cn/guide/start/pricing)为 GLM-Image 按请求计价，为 GLM-4.6V-Flash 配置零价。套餐、折扣、节假日及后续调价会影响估算，请以账号账单为准。

- confirmed_tokens 累计服务端确认值，缺总数但有输入和输出时相加。cached_tokens 属于输入的一部分。estimated 仅表示仍占用预算的预留值，不能直接当成消耗。
- cost_cny 只累计已知部分。unpriced 表示未定价请求数，包括超时、费率缺失，以及按 Token 计费却缺少明细的情况。未定价不会补零。仅涵盖远端模型，不含采集、硬件和存储成本。
- [Langfuse 费用字段以美元计](https://langfuse.com/docs/observability/features/token-and-cost-tracking)。人民币估算始终保留为 estimated_cny 元数据。只有在费率表顶部填写 usd_cny 汇率后才显式发送美元 cost_details，否则 Langfuse 可能按自身配置推算。不要把本地预估当成已扣款。

## 验收

```sh
.venv/bin/python -m pytest -q tests/test_execution_tracing.py
```

测试使用模拟模型、隔离存储和模拟导出端，不需要生产密钥。实际接入时用页面 Trace ID 在智绘对应的 Langfuse 项目中查找，核对 model、tool、design 节点及费用币种。需要停止外发时把 STUDIO_TRACE_EXPORT 改回 off 并重启。

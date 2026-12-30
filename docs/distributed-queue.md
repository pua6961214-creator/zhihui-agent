# 第十七阶段 · 跨服务器任务调度

智绘可以在一台机器上运行 API，在其他机器上运行多个 Worker。默认单机启动方式见[异步任务队列](stream-queue.md)。集群模式使用自有的 Redis 和 MySQL，无需 Globex 的代码、服务、凭据或数据目录。

```mermaid
flowchart LR
  UI[浏览器] --> API[智绘 API]
  API -->|会话、任务、底图| DB[(独立 MySQL 任务库)]
  API -->|任务 ID| Stream[Redis Streams 消费组]
  Stream --> A[节点 A 的空闲 Worker]
  Stream --> B[节点 B 的空闲 Worker]
  A <-->|租约、快照、回执、成品| DB
  B <-->|租约、快照、回执、成品| DB
  DB -->|事件、预览、下载| API
```

## 部署准备

1. 在各机器部署同一版本的智绘和 Python 依赖。保留各自的 `STUDIO_DATA_DIR`，无需挂载同一目录。每个节点的 `runtime/models`、字体、视觉工具、设计资源、检索索引和模型配置应一致。已有双向量库仍是每台机器的本地检索索引，需分发相同的索引快照。在线采集后的索引变更不会自动广播。运行中不要切换索引版本。
2. 准备一个仅供智绘使用的 Redis 7.2+ 服务，使用可写端点，启用持久化并保留待确认消息。建议内网访问、独立凭据和 TLS。Redis 只保存任务 ID、消息索引、节点心跳、调度锁和失败摘要。集群使用同一消费组，每个进程拥有独立消费标识。
3. 准备专用的空 MySQL 8.4 库，例如 `mopian_tasks`，使用 InnoDB 和同一主库的读写端点。不要使用商品库、Globex 库或只读副本。将 `max_allowed_packet` 设为 `256M`，为归一化图片和回执预留空间。初始化账号在此库需要建表、建视图和增删改查权限。日常运行可改用仅有该库增删改查权限的账号。使用加密网络和定期备份。
4. 在每台机器的后端环境填写以下配置。下面使用示意地址，密码中的特殊字符需要 URL 编码。正式密钥只配置在服务器端。每台机器使用不同的节点 ID，使用相同的集群 ID 和共享库地址。未配置集群变量的本机启动仍使用 SQLite。不要在多个主机之间挂载 SQLite 文件。

```dotenv
STUDIO_QUEUE_BACKEND=redis
STUDIO_REDIS_URL=rediss://mopian:REPLACE_ME@redis.internal:6379/0
STUDIO_CLUSTER_ID=mopian-prod
STUDIO_NODE_ID=render-01
STUDIO_CLUSTER_MYSQL_URL=mysql://mopian:REPLACE_ME@mysql.internal:3306/mopian_tasks
STUDIO_CLUSTER_MYSQL_CA=/etc/mopian/mysql-ca.pem
STUDIO_QUEUE_WORKERS=2
STUDIO_QUEUE_CAPACITY=24
STUDIO_QUEUE_LEASE=30
STUDIO_QUEUE_ATTEMPTS=3
STUDIO_QUEUE_TIMEOUT=960
```

集群 ID 和节点 ID 可包含字母、数字、下划线及短横线，最长 48 个字符。节点 ID 会显示在队列状态和追踪中，避免写入真实 IP 或密钥。使用本地隔离测试服务时可使用 `redis://` 并留空 MySQL CA。跨机应校验服务证书，Redis 使用受信任的 CA，MySQL 指定签发服务端证书的 CA 文件。

## 初始化和启动

在项目根目录运行以下命令。只有首次创建空集群时执行一次 `init`。它检查目标库是否为空，创建[表和视图](../app/infrastructure/persistence/cluster.sql)，写入随机存储标识。已有表时会拒绝初始化。若已完成建表但 Redis 连通性检查失败，修复连接后只运行 `check`。应用启动不会自动建表或修改旧库。

```sh
.venv/bin/python -m app.cluster init
.venv/bin/python -m app.cluster check
```

在 API 机器把节点 ID 设为 `api-01`，执行以下命令。

```sh
.venv/bin/python -m app.launch --role api
```

API 仍绑定本机 `127.0.0.1:8126`，未放开浏览器来源限制。可以在 API 机器打开页面，或使用 SSH 本地端口转发。不要将未配置用户鉴权的服务暴露到公网。Worker 直接连接 Redis 和 MySQL，无需访问 API 的 HTTP 端口。

在两台渲染机分别配置 `render-01`、`render-02` 后，各自执行以下命令。

```sh
.venv/bin/python -m app.cluster check
.venv/bin/python -m app.launch --role workers
```

启动器会拉起并监督本机的 Worker 进程。配置了集群后，默认的 `python -m app.launch` 仍可在同一台机器同时运行 API 和 Worker。每个数据目录只能有一个启动器。已有进程管理器也可直接运行 `python -m app.worker` 管理单个消费者。

查看 [队列状态](http://127.0.0.1:8126/api/queue)。`mode=distributed`、`storage=mysql` 表示已使用共享库。`workers` 是集群在线进程总数，`nodes` 按节点返回在线和忙碌数量。`configured_workers` 是 API 所在机器的配置值，纯 API 模式不启动消费者。失联进程的最后一次心跳最多保留一个租约周期。只在配置相同的节点之间扩缩容，建议先跑本地合成验证，检查任务完成、下载及修订，再接入付费模型。

## 调度与恢复语义

- 全局容量和会话并发在 MySQL 事务内检查。同一对话同时只处理一轮。不同任务按行加锁，渲染和推理在事务外执行。每个进程一次领取一个任务，空闲后继续领取。较快或进程数较多的机器会承接更多任务。可按各台机器可用内存把进程数设为 1 到 8。此策略按空闲进程分配，不感知 GPU 类型或显存。
- Redis 按集群 ID 与数据库存储标识隔离队列，节点目录不影响分发。任务先写 MySQL，投递失败时由空闲 Worker 补投，短期调度锁限制并发扫描。Redis 恢复后会重建缺失的消费组和到期消息。不要手工重复提交原请求。
- MySQL 主库时间决定任务的到期和重试。Worker 通过 Redis 心跳报告负载并刷新待确认消息。其他节点通过 XAUTOCLAIM 领取失联消息，只有原数据库租约过期后才能获得新的执行令牌。旧令牌无法续租、开始新的模型调用、覆盖断点或提交成品。Redis 续期及确认也检查当前消费者归属。
- 任务输入、已完成工具的快照、图像及调用回执保存在共享库。接管节点将已提交的文件恢复到本次独有的临时目录，复用已确认结果。原目录不可访问也能恢复。终态清理临时快照和输入，保留作品、事件和供用户查看的预览。原机器恢复后会检查失效的渲染目录。
- 成品、设计方案和版本号在同一事务提交，图片以 LONGBLOB 存放并校验 SHA-256。改字时使用版本号避免多入口互相覆盖。用户偏好、评价和品牌规范随共享库读取。预览和下载无需回到最初接单的节点。
- 模型路由、预算与检索配置摘要不一致时停止执行，防止相同模型 ID 在不同节点指向不同服务。未提交的本地步骤可能重新计算。付费请求已发出但没有完整回执时停止自动重试，需核实供应商记录。只对同一任务 ID 防重，手动重发会创建新任务。
- 故障接管覆盖执行节点。Redis 与 MySQL 自身的可用性和备份由部署环境提供。MySQL 不可用时不会退回本机另建任务。恢复时应先确认主库数据完整，再恢复消费者，特别注意回滚备份可能丢失最新调用记录。

## 切换与回退

先停止接收新任务，确认没有 queued、running 或 retry，再停止原启动器并备份数据目录。集群使用独立空库，不会自动迁移原有 SQLite 历史、作品或运行中的任务。需要保留旧数据时可继续用原单机配置查看。回退前同样排空集群，停止各节点并备份共享库，恢复原来的 Redis 配置、数据目录和空白集群变量，再启动单机服务。保留集群数据，避免两套环境分别提交同一付费请求。

## 隔离验证

安装可用的 `mysqld` 和 `redis-server`，使用普通用户执行。测试创建临时数据目录和随机回环端口，不读取生产连接，不调用真实生图服务。

```sh
MOPIAN_TEST_CLUSTER=1 .venv/bin/python -m pytest -q tests/test_distributed_queue.py
MOPIAN_TEST_REDIS=1 .venv/bin/python -m pytest -q tests/test_stream_queue.py tests/test_tool_resume.py
```

[跨节点集成测试](../tests/test_distributed_queue.py)使用不同数据目录、独立进程与真实 TCP 连接。故障用例在模拟生图回执入库后强制终止 Worker，验证其他节点完成四张成图且模拟模型总计仅调用一次。此测试不覆盖多台物理服务器、跨网延迟或数据库主从切换。

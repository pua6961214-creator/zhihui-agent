# 公开版复现验收

这套验收回答一个问题。只拿到仓库和可从公开源下载的依赖，能否在一台空机器上生成并导出一套商品图？

## 环境与输入

验证主机为 Apple Silicon。临时 Linux ARM64 虚拟机使用 3 个虚拟 CPU、约 5 GiB 内存，关闭宿主机目录挂载。Docker Compose 5.8.1 在独立网络和命名卷中部署。基础镜像锁定到清单摘要，前端用 npm 锁文件，后端用 Python 3.12 和 uv 锁文件。后续不同模式的构建允许复用同一虚拟机的镜像层。

未复制开发机的 `.env`、原数据目录、模型目录、Python 虚拟环境或前端依赖。没有使用原来的业务 MySQL、已有工作台或 Globex。独立下载的模型用于验证离线预取路径。没有请求远程对话、评审或生图。

| 验收环节 | 怎样复查 | 通过条件 |
| --- | --- | --- |
| 资源与代码 | `python3.12 scripts/restore_resources.py` | 12 个场景、字体及道具等资源摘要匹配 |
| 模型 | 查看本次 bootstrap 的 `profile`。例如标准版执行 `docker compose exec -T studio python -m scripts.bootstrap_models --profile standard --offline` | standard 校验 6 个文件，full 校验 17 个，lite 无外置大权重 |
| 关系库 | `docker compose logs bootstrap` | 首次导入 15 款、30 条图片关联，无失败和过滤 |
| 双库 | 查看 `vectors` 和 `probes` | 每个空间各 15 款，三个品类在两库均有实际命中 |
| 语义向量 | 查看 `semantic-v1.npz` 和 `multichannel-v1.npz` 的构建日志 | full 的 CLIP 和多路向量各覆盖 30 张图 |
| 队列 | `GET /api/queue` | Redis 已连接，默认两名 Worker 心跳有效 |
| 完整交付 | `make demo-test` | 三个任务都返回双库参考、预览和有效的四图 ZIP |

## 完整模式实测

首次在空卷从公开源下载并校验 17 个文件，其中 SAM 2 的外置数据和计算图都从上游 onnx 目录取得。修改手提包详情样例后，另建项目、全新的 MySQL、Redis 与向量库，从本次下载的只读模型缓存再次校验、导入并运行 `make demo-test`。

| 留出商品 | 主体候选 | 设计候选 | 最终参考 | 交付图片 | 验收用时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 水瓶 | 4 | 4 | 6 | 4 | 26.53 秒 |
| 音箱 | 4 | 4 | 6 | 4 | 21.31 秒 |
| 手提包 | 4 | 4 | 5 | 4 | 23.30 秒 |

候选数来自工具执行事件，最终参考数来自设计方案。计时从就绪后的工作台检查开始，包含上传、轮询、成图、预览与 ZIP 解码，不含环境构建和首次权重下载。这是同一台机器上依次执行的三个样例，无法用作吞吐量或线上时延承诺。

## 复查示例导入和断点复用

在一个新项目名下首次执行。完成后再用保留的卷重启。将端口改为本机空闲端口。

```bash
export COMPOSE_PROJECT_NAME=mopian-check MOPIAN_MODELS=full MOPIAN_PORT=18127
make demo-test
docker compose logs --tail 12 bootstrap
docker compose down
MOPIAN_OFFLINE=1 docker compose up --no-build -d --wait --wait-timeout 600
docker compose logs --tail 12 bootstrap
docker compose down
```

实测重启时新增商品为 0，图片关联跳过 30、处理 0，CLIP 新增 0，多路待编码 0。还可从重启后的作品库再次下载重启前的页面作品。关闭权重下载只验证模型缓存，未模拟彻底断网。

## 结果的含义

测试使用未入库的配色，输入文本明确给出品类。双库命中要求最终成图的 `job.plan.references.samples` 同时包含主体和设计参考。对话独立研究任务才可能使用 `run.report`。首次完整模式下，手提包详情样例因画面类似平面图标被剔除。改进了程序生成的缝线、包扣和陈列背景，保留原有质量筛选门槛。

脚本校验接口、事件、参考来源、下载包和图像尺寸。它没有验证商家转化率、无提示的品类识别精度或线上模型质量。对话工作台的首次启动和自动验收都会保存示例记录。需要手工复查时，可将 [queries 目录](../examples/queries/) 的图片拖入工作台。

## LangChain 与 LangGraph 迁移验收

本轮在 Windows 的 WSL 2 环境中使用独立的 Docker Compose 项目和轻量版模型配置。沿用演示商品库与 Redis 队列。切换镜像后，原版水瓶作品仍能回放进度和下载。对话与生图服务使用本地配置，在线分支使用模拟服务测试。

| 操作 | 实测结果 |
| --- | --- |
| 按[水瓶示例](../README.md#一条命令启动)先改卡片，再发送对话 | [第 3 版方案](plan-card.png)保留「随手拎起」和靠左位置，整套改为暖调，细节图无字。重启后可继续编辑 |
| 对同一版本并发确认三次 | 返回同一制作任务。旧版本确认返回 409 |
| 手提包直接确认默认冷调，指定卖点图靠右 | 海报、卖点、细节三张图使用同一冷色色板，卖点图主体靠右 |
| 音箱选择一键出图 | 无需确认，生成整套作品 |
| 在水瓶海报里写入没有商品依据的「全网第一」 | 退回原方案，提示核对海报文案。改成「轻松带出门」后可直接确认并下载 |

三种商品的压缩包均含四张 1600 × 1600 JPG 和一份 JSON 方案。运行以下命令可分别检查确认流程与旧版接口。每条命令都会新增一套演示作品。

```bash
docker compose exec -T studio python -m scripts.smoke_demo --preview --kind tote
docker compose exec -T studio python -m scripts.smoke_demo --kind speaker
```

## 开发回归与打包

在全新副本执行。普通测试不需要外部模型。Redis 与集群测试需本机有 `redis-server` 和 `mysqld`，仅在显式设置测试开关时建立临时实例。模型相关可选用例需预装本地权重。

```bash
uv sync --frozen --python 3.12
.venv/bin/python -m pytest -q
MOPIAN_TEST_REDIS=1 MOPIAN_TEST_CLUSTER=1 .venv/bin/python -m pytest -q
```

发布检查从 Git 暂存区读取文件，过滤异常路径、常见凭据模式和超出预期的大文件，复核资源摘要。没有 Git 元数据的压缩包无需执行此步骤。检查不替代人工审核。输出目录不能已有同名归档和校验清单。

```bash
git diff --cached --stat
.venv/bin/python -m scripts.package_release
.venv/bin/python -m scripts.package_release --out ../mopian-export
cd ../mopian-export
shasum -a 256 -c SHA256SUMS
```

归档只含开源工作树，不附带 Git 历史或运行卷。模型和数据在目标机器上重建。历史商品评测文件说明见 [Eval](../eval/README.md)。

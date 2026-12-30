# 从空目录部署智绘 Agent

适合本机演示、开发和复现实验。解压包后在包含 `compose.yaml` 的目录执行。Docker 需要运行 Linux 容器并支持 Compose 的健康条件、`--wait` 和 `--wait-timeout`。本次验证使用 3 个虚拟 CPU 和约 5 GiB 内存。建议完整模式留出更多内存和至少 10 GB 的空间，避免首次构建、下载和推理同时占满磁盘。

## 启动与检查

```bash
docker compose up --build -d --wait --wait-timeout 1800
```

打开 [工作台](http://127.0.0.1:18136/) 或 [队列状态](http://127.0.0.1:18136/api/queue)。`keys` 和 `bootstrap` 是一次性任务，成功后显示 `Exited (0)`。MySQL、Redis 和 studio 应显示健康，两个 Worker 由 studio 内的启动器托管。首次启动会渲染一套耳机示例，容器刚启动时 API 仍可能未就绪。

日常使用可以双击项目根目录的 [Windows 启动脚本](../启动商品图工作台.cmd) 或 [macOS 启动脚本](../启动商品图工作台.command)。Windows 脚本使用已配置的 WSL 发行版 `MopianAgent`。macOS 需要先启动 Docker。修改代码后，在 PyCharm 运行「智绘 Agent 工作台」或 [scripts/run_local.py](../scripts/run_local.py) 可重新构建 Docker 服务。

在已配置的 Windows 电脑上，PowerShell 中的以下三条命令分别用于启动、查询状态和停止。停止后保留作品、模型和数据库。

```powershell
wsl.exe -d MopianAgent -- mopian start
wsl.exe -d MopianAgent -- mopian status
wsl.exe -d MopianAgent -- mopian stop
```

以下检查命令在 Docker 所在环境的项目根目录执行。前两条用于排查 Compose 版本和配置，最后一条只检查 Redis 及 Worker 的健康状态。

```bash
docker compose version
docker compose config --quiet
docker compose ps -a
docker compose logs --tail 20 bootstrap
docker compose exec -T studio python -m scripts.smoke_demo --health
```

| 参数 | 默认值 | 作用 |
| --- | --- | --- |
| `MOPIAN_PORT` | 18136 | 宿主机回环端口，容器内部始终是 8126 |
| `MOPIAN_WORKERS` | 2 | 独立工作进程数，1 到 8，内存有限时先用 1 |
| `MOPIAN_MODELS` | auto | auto 优先 standard，lite 只建基础向量，standard 加 CLIP 和 BGE，full 加多路索引及可选视觉模型 |
| `MOPIAN_OFFLINE` | 0 | 1 禁止初始化器下载缺少的权重。构建依赖和镜像需要另外准备 |

可以把上表四项写入项目根目录的 `.env`。单独使用 `compose.yaml` 时，不挂载宿主机目录，不注入已有 API Key。已配置的 Windows 环境通过 `compose.cloud.yaml` 读取 `.env` 中选定的模型设置，首次使用默认本地助手和本地合成。服务端监听仅通过 `127.0.0.1` 映射。不要把本地演示直接暴露到公网。

## 从数据到成图

1. Node 阶段用 `npm ci` 构建工作台。Python 阶段用 `uv sync --frozen --no-dev` 安装运行依赖。基础镜像使用镜像索引摘要。最终容器内以普通用户运行，构建时校验字体、场景和道具。
2. `keys` 首次生成两个随机密码，MySQL 官方入口创建 `mopian_catalog` 和应用用户。仅初始化容器与 MySQL 挂载凭据，长期运行的 studio 没有该卷。MySQL 与 Redis 不映射宿主机端口。
3. `bootstrap` 下载当前模式所需的权重，验证后按文件原子替换。应用用户执行 [表结构](../configs/mysql-catalog.sql) 中的幂等建表语句。导入器在同一事务内写入单款商品和图片。三张[测试查询图](../examples/queries/)与图库中的 30 张图片分开。
4. 真实同步管线从 MySQL 读取 BLOB，校验摘要，进行质量筛选、去重和向量化。检查 `subject` 与 `design` 中各 15 条基础向量，并用留出颜色运行六次同类过滤查询。standard 和 full 随后额外构建 CLIP，full 再构建 SigLIP 2 与 DINOv2。样例鲜明、简单，不能据此估计商业检索精度。
5. studio 启动时初始化对话、任务、检查点及记忆表。验收工具通过 FastAPI 上传本地查询图，检查任务接受、Redis 心跳、SSE 完成事件、双库引用、预览与 ZIP。逐图完整解码，验证 4 张 1600 × 1600 JPEG 和设计方案。

以下第一条命令走完本地策划、确认出图和下载校验。每次执行 `smoke_demo` 的制图流程都会新增一条测试对话和一套作品。最后一条命令离线校验当前配置需要的模型。

```bash
docker compose exec -T studio python -m scripts.smoke_demo --preview
docker compose exec -T studio python -m scripts.smoke_demo --kind speaker
docker compose exec -T studio python -m scripts.smoke_demo --kind tote
docker compose exec -T studio python -m scripts.bootstrap_models --offline
```

## 升级已有工作台

新部署沿用上面的启动命令。LangChain 和 LangGraph 随 Python 依赖安装。草稿默认保留 7 天，设置 `STUDIO_DRAFT_DAYS=14` 可让新建或再次保存的方案保留 14 天。修改部署配置后重新创建工作台容器。仅浏览不会延长保留期。

1. 升级前暂停提交，等旧队列和制作任务结束，备份工作目录、数据库与数据卷，保留上一版代码和镜像。
2. 常规 Docker Compose 和单机部署会自动为 SQLite 增加草稿表。仅使用独立 MySQL 保存分布式任务的旧集群，需在原集群配置下由管理员运行一次 `python -m app.cluster upgrade`，再用 `python -m app.cluster check` 验证。商品库不需要执行这个命令。
3. 一起更新 API 和 Worker。打开一份旧作品检查下载，再试一份本地方案，保存后刷新并确认出图。旧客户端不传出图方式时仍走原流程。
4. 如需回退，停止新任务，核对所有结果不明的在线请求后再切回旧镜像。保留新增表和作品卷，旧版不会展示待确认方案。不要为回退清空数据卷。

## 持久化与隔离

| 命名卷 | 内容 |
| --- | --- |
| credentials | 容器生成的凭据文件，需限制 Docker 管理权限 |
| mysql-data | 商品、图片、商品图片关系 |
| redis-data | Redis Streams 与 AOF |
| workspace | `runtime/models`、`visual-library.sqlite3`、语义索引、`studio.sqlite3`、作品和任务 |

`docker compose down` 保留卷，下次启动会校验已有模型、跳过已有样例并复用已完成的同步记录。不要单独删除密码卷。`down -v` 会删除数据库、历史作品和模型。

切换至轻量模式不会清除卷中的增强模型。不要将演示初始化器连接到业务库。示例以 `mopian_demo_v1` 标识，检测到其他平台商品时拒绝继续。自己的图库使用[原生导入与索引工具](visual-library.md)，并为其设置单独数据目录。

## 模型来源

版本及 SHA-256 取自程序使用的同一份[安装清单](../scripts/bootstrap_models.py)。权重不随仓库分发。使用或再分发前请核对对应上游许可。

| 模型 | 上游 | 用途 |
| --- | --- | --- |
| CLIP ViT-B/32 | [Xenova](https://huggingface.co/Xenova/clip-vit-base-patch32) | 图文向量与审美特征 |
| BGE-small-zh-v1.5 | [Xenova](https://huggingface.co/Xenova/bge-small-zh-v1.5) | 中文语义与历史召回 |
| SigLIP 2、DINOv2 | [SigLIP 2](https://huggingface.co/onnx-community/siglip2-base-patch16-256-ONNX) · [DINOv2](https://huggingface.co/onnx-community/dinov2-small) | 语义和外观特征 |
| PaddleOCR v5 Mobile | [RapidOCR](https://www.modelscope.cn/models/RapidAI/RapidOCR) | 包装文字提取 |
| SAM 2.1 Tiny | [ONNX Community](https://huggingface.co/onnx-community/sam2.1-hiera-tiny-ONNX) | 提示分割 |
| ESPCN | [ONNX Models](https://github.com/onnx/models/tree/main/validated/vision/super_resolution/sub_pixel_cnn_2016) | 小图超分 |

默认 `auto` 为每个文件最多尝试三次。连接故障、HTTP 408、429 或 5xx 持续出现时，初始化器记录 WARNING 并用 lite 构建基础双库。已校验的文件留在卷中。联网恢复后，等待任务完成，执行 `docker compose down` 再运行启动命令，补齐标准版并增建语义索引。请查看本次 `bootstrap` 日志最后一行的 `profile`。

显式指定 standard、full 或 `MOPIAN_OFFLINE=1` 时不自动降级。auto 配合离线校验时要求标准版权重齐全。任何模式遇到已下载文件的摘要不匹配都会停止。需要确保只使用某一组模型时，请为不同模式选用单独的项目名和空卷，避免加载之前已安装的可选模型。不同商品会按条件选择工具，下载全部权重不代表一次请求调用了全部模型。

## 权重预取

可在可联网机器上用 Python 3.12 和 uv 预取，复制目录到目标机后通过只读挂载导入到卷。请保留原有目录结构并遵守模型许可。这里以 full 为例，下面的相对路径均在仓库根目录。

```bash
uv sync --frozen --python 3.12
.venv/bin/python -m scripts.bootstrap_models --profile full --root model-cache
docker compose build keys
docker compose run --rm --no-deps -v "$PWD/model-cache:/weights:ro" bootstrap python -m scripts.bootstrap_models --profile full --source /weights --offline
MOPIAN_MODELS=full MOPIAN_OFFLINE=1 docker compose up -d --wait --wait-timeout 1800
```

这条路径解决模型站点不可达的问题。完全断网时，目标机还须已经准备好本项目的应用镜像、MySQL 和 Redis 镜像。

## 自选外部模型

默认的本地演示可以直接出图。需要外部对话、视觉或背景生成时才使用以下配置。特定模型可能计费，开启前请确认可发送的商品图片和文案范围。

1. 参考 [.env.example](../.env.example) 编辑项目根目录的 `.env`，文件不存在时再新建。对话用 `STUDIO_DEEPSEEK_KEY` 或 `STUDIO_QWEN_KEY`，生图用 `STUDIO_IMAGE_URL`、`STUDIO_IMAGE_MODEL` 和 `STUDIO_IMAGE_KEY`。请核对 [models.toml](../configs/models.toml) 中的模型名是否适用于自己的账户。
2. 执行 `docker compose -f compose.yaml -f compose.cloud.yaml up --build -d --wait --wait-timeout 1800`。只有 [覆盖配置](../compose.cloud.yaml) 指定的字段进入后端，未传给前端构建。不要分享带密钥的 Compose 配置展开结果、容器检查输出或 `.env`。
3. 返回本地模式时用相同项目名，单独加载 `compose.yaml` 重新创建工作台。不要在演示项目中启用采集或指向自己的商品库。

如果希望菜单显示已配置的在线模型，同时默认使用本地助手和本地合成，可在启动环境或 `.env` 中设置 `STUDIO_DEFAULT_MODEL=local`。重建工作台时仍需加载 `compose.cloud.yaml`。刷新页面后，在「对话模型」里选 DeepSeek，在「生图模型」里选 GLM-Image。浏览器会优先恢复上次的选择。新建套图时，如需让在线模型参与确认前的策划，另勾选「在线增强」。

## 排查

- **工作台端口冲突**。修改 `MOPIAN_PORT`，保留原生应用端口。浏览器使用 `127.0.0.1` 或 `localhost`。
- **等待初始化**。运行 `docker compose logs -f bootstrap`。网络中断后重跑启动命令，已经通过校验的文件会复用。无权重需求时换新项目名使用 lite。
- **资源不足或出图超时**。先用 `docker compose logs --tail 100 studio` 和 `docker stats --no-stream` 检查进程，把 `MOPIAN_WORKERS` 设为 1 后重新启动。诊断阶段不要清空卷。
- **构建失败**。检查 Docker 是否能访问基础镜像、Debian、npm 和 PyPI。若 `--wait` 不可用，更新 Compose，或先执行 `docker compose up --build -d`，等待 `/api/queue` 返回已连接的 Worker 后再做验收。

# 智绘 Agent

为中小电商商家制作商品套图。上传一张商品底图，用一句话描述需求，智绘会先在本地策划四张图。可以在卡片上改文案和构图，也可以用对话调整。确认后生成四张 1600 × 1600 的 JPG 和一份设计方案。想直接制作，上传时选「一键出图」。

| 场景海报 | 白底主图 | 卖点展示 | 细节特写 |
| --- | --- | --- | --- |
| ![海报](examples/verified-local/scene.jpg) | ![白底](examples/verified-local/white.jpg) | ![卖点](examples/verified-local/feature.jpg) | ![细节](examples/verified-local/detail.jpg) |

上图来自[历史耳机样例](docs/model-verification.md)。公开验收使用单独的合成样本，结果见[复现记录](docs/reproduction.md)。

## 一条命令启动

准备支持 `--wait` 的 Docker Compose 和可用网络。在项目根目录运行以下命令，无需在本机安装 Python、Node、MySQL、Redis，也无需填 API Key。

```bash
docker compose up --build -d --wait --wait-timeout 1800
```

服务就绪后，打开 [http://127.0.0.1:18136](http://127.0.0.1:18136/)。首次构建会下载依赖和模型。默认 `auto` 优先安装标准版，模型站点暂时不可达时用轻量版启动。运行 `docker compose logs -f bootstrap` 查看下载、建表、入库及最后一行的实际索引模式 `profile`。

也可以通过以下入口启动同一套 Docker 服务。

- **Windows** 上已配置 WSL 发行版 `MopianAgent` 时，双击 [启动商品图工作台.cmd](启动商品图工作台.cmd)。这台电脑的 `.env` 已配置 DeepSeek Flash 和 GLM-Image，首次使用默认选择本地助手和本地合成。
- **macOS** 上先启动 Docker，再双击 [启动商品图工作台.command](启动商品图工作台.command)。
- **PyCharm** 中选择「智绘 Agent 工作台」并点运行，或右键运行 [scripts/run_local.py](scripts/run_local.py)。它会通过 Compose 重新构建前后端。看到退出代码 0 后，容器会继续在后台运行。

在已配置 `MopianAgent` 的 Windows 电脑上，也可以用 PowerShell 管理工作台。按需执行其中一条。

```powershell
wsl.exe -d MopianAgent -- mopian start
wsl.exe -d MopianAgent -- mopian status
wsl.exe -d MopianAgent -- mopian stop
```

### 试做一套商品图

1. 选择「本地助手」「本地合成」和「仅本地双库」。
2. 上传 [水瓶测试图](examples/queries/bottle.png)，输入「给这款水瓶做一套商品图」。还可试试[音箱](examples/queries/speaker.png)与[手提包](examples/queries/tote.png)。
3. 保持默认的「先看方案」。点「卖点展示」，把主标题改为「随手拎起」，主体选「靠左」。再发送「整套换成暖调，细节图去掉文字」，检查卖点图保留刚改的标题和位置。
4. 点「确认出图」。完成后展开参考，查看商品主体库和设计库的候选。下载套图，核对四张成图和设计方案。

[查看水瓶方案卡实测截图](docs/plan-card.png)。卡片展示分镜示意。改完后点「保存修改」就可以关闭页面，稍后从「待确认」对话继续。草稿默认从最后一次有效修改起保留 7 天，可用 `STUDIO_DRAFT_DAYS` 调整。

新建套图时，只有勾选「在线增强」才会在策划阶段使用已配置的在线服务。选择在线生图后，正式制作可能上传素材并计费。质检发现问题时，工作台会保留方案并提示需要修改的图片。

也可以用脚本检查方案、自动确认并核验下载。去掉 `--preview` 可检查旧客户端直接制图的流程。每次执行会在本项目的演示卷中新增一条对话和一套作品。

```bash
docker compose exec -T studio python -m scripts.smoke_demo --preview
docker compose down
```

最后一条命令用于停止，保留数据。下次用相同的启动命令恢复。安装了 Make 时可执行 `make demo-test`，一次启动并验收全部三个品类。

## 按网络和电脑配置选择

| 模式 | 首次下载的额外权重 | 能力 |
| --- | ---: | --- |
| `lite` | 0 | 本地图像特征、双库检索、合成和导出 |
| `standard` | 约 315 MiB | 增加 CLIP 语义检索和 BGE 中文向量 |
| `full` | 约 1007 MiB | 另含 SigLIP 2、DINOv2、PaddleOCR、SAM 2.1 Tiny 和 ESPCN |

需要固定实验条件时可显式选择模式。指定 `standard` 或 `full` 后缺权重会报错。以下命令任选一条。

```bash
MOPIAN_MODELS=standard docker compose up --build -d --wait --wait-timeout 1800
MOPIAN_MODELS=full docker compose up --build -d --wait --wait-timeout 1800
MOPIAN_MODELS=lite docker compose up --build -d --wait --wait-timeout 1800
```

上述写法适用于 Bash。Windows 或需要固定配置时，可修改项目根目录 `.env` 中的部署参数。首次配置时可复制 `.env.example` 为 `.env`，请保留已有文件中的设置。详见[部署说明](docs/deployment.md)，包括离线权重、故障排查和自选外部模型。

## 系统如何运行

![系统架构](docs/system.svg)

- **工作台与调度**。React 前端由 FastAPI 托管。Redis Streams 分派任务，默认两个独立 Worker。SQLite 记录对话、任务状态和断点。
- **分析与创作**由 LangGraph 的一张工作流图协调商品分析、竞品检索、文案、视觉和评审五个角色。LangChain 连接工具与模型，保留本地规则和原有渲染器。两个库都运行在现有 Python 进程中。
- **[MCP 接入](docs/mcp.md)**。外部客户端可按需启动一个 stdio 子进程，调用商品分析与抠图、双库检索、成品质检。工作台沿用原来的进程内调用，无需新增服务或端口。
- **商品与检索**。MySQL 8.4 保留商品和图像。主体库、设计库在同一个 SQLite 文件中分空间保存。增强配置另建 NumPy 索引。检索只提供参考，实物主体来自上传图。
- **示例数据**。随附[生成程序](scripts/demo_catalog.py)，自动导入 3 类 15 款商品，每款各 1 张主图和详情图。查询图另留，不进入样例库。几何示例用于验证数据流，无法用来衡量真实商品识别准确率。

[架构与代码入口](docs/architecture.md) · [开发指南](GUIDE.md) · [原生调试](GUIDE.md#原生调试) · [自有授权素材导入](docs/visual-library.md) · [历史评测](eval/README.md)

## 复现范围与授权

公开版可以从空库完成一次本地套图交付。历史 100 款和 42 款评测的私有原图、业务库、用户作品、个人配置和密钥不分发。历史汇总可供检查，无法据此重放原始实验。Linux 容器不提供 macOS 的 Apple Vision。安装 SAM 2.1 Tiny（含 `full` 模型包）后，复杂背景的主图可自动尝试本地抠图。建议单件商品居中、四周留边。若无法可靠分离，请使用透明图或纯色底图。

自有代码和程序生成的示例以 [MIT](LICENSE) 许可提供。字体、场景素材、第三方模型和商品资料有各自的授权范围，参见[资源说明](assets/README.md)和[模型清单](docs/deployment.md#模型来源)。本配置供本机使用，端口只绑定回环地址。

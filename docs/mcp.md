# 用 MCP 调用智绘 Agent

在项目根目录执行。已安装 uv 时，第一条命令按锁文件准备依赖，第二条用一张合成水瓶图验证商品分析和检索。无需模型密钥。

```bash
uv sync --frozen
uv run --frozen python -m scripts.mcp_client
```

换成自己的底图时，文件由客户端读取。需要复检时，传工作台中已完成套图的任务编号，支持单独传入。以下 `demo` 需要工作台已经生成示例套图。

```bash
uv run --frozen python -m scripts.mcp_client --image assets/headphones.png --name 头戴式耳机
uv run --frozen python -m scripts.mcp_client --job-id demo
```

如果工作台通过 Docker 部署，先按 [README](../README.md#一条命令启动) 构建包含此版本的镜像，再在相同 Compose 项目里执行。这样就能读取工作台所在的数据卷。

```bash
docker compose exec -T studio python -m scripts.mcp_client
docker compose exec -T studio python -m scripts.mcp_client --job-id demo
```

## 连接外部客户端

支持 stdio 的客户端可用 `python -m app.mcp_server` 启动服务。标准输入输出专用于协议消息，直接在终端运行会等待客户端连接。下面是使用 `mcpServers` 配置的例子，请将目录换成实际项目根目录，并确保 uv 在客户端的 PATH 中。

```json
{
  "mcpServers": {
    "mopian": {
      "command": "uv",
      "args": ["--directory", "D:/电商图片设计agent", "run", "--frozen", "--no-sync", "python", "-m", "app.mcp_server"]
    }
  }
}
```

使用 Docker 时，把启动命令换成 `docker compose exec -T studio python -m app.mcp_server`，设置工作目录为 Compose 项目根目录。无需映射新端口。只将服务连接给可信客户端，客户端可查询该数据目录中的商品参考和已知任务的质检结果。

## 三项工具

| 工具 | 输入 | 返回 |
| --- | --- | --- |
| `inspect_product` | `image_base64`，可选 `name` 和 `include_cutout` | 主色、尺寸、主体边界和风险提示。开启预览时另附最长边 512 像素的透明 PNG |
| `search_references` | `image_base64`，可选 `name`、`style` 和 `top_k` | 主体库 `subject` 和设计库 `design` 各返回最多 1～6 条，默认 3 条。包含素材 ID、标题、品类、相似度和示例标识 |
| `evaluate_design` | `job_id`，32 位小写十六进制编号或 `demo` | 读取四张 JPG 和已保存的方案，复算白底边缘、主体位置、组图差异，结合排版记录和文案检查给出 `flags` 与 `layout_flags` |

- 图片传纯 Base64，支持单张 JPG、PNG 或 WebP，原文件最多 16 MiB、短边至少 128 像素、长边不超过 10000 像素且总像素不超过 2000 万。服务端不接受用户传入的文件路径或 URL。商品名称可用于推断品类，最多 24 个字符。
- 检索使用本地轻量视觉特征，风格可选 `garden`、`warm`、`cool`。未建库或无匹配时返回空数组。默认数据目录是项目下的 `runtime`，可用进程环境变量 `STUDIO_DATA_DIR` 指定。服务不会加载项目的 `.env`。
- 质检仅支持本地 SQLite 任务账本与对应的成品目录，包括默认 Compose 部署。未完成任务、缺图和无效输入返回工具错误。服务不写回结果，不提交渲染任务，也不访问集群模式的 MySQL 任务库。

[示例客户端](../scripts/mcp_client.py)复用 LangGraph 的角色节点，通过 [MCP Python SDK](https://py.sdk.modelcontextprotocol.io/) 调用[服务端](../app/mcp_server.py)。只传图片时依次分析、检索，传入任务编号才执行质检。网页工作台仍在进程内直接调用业务模块。通过 `uv run --frozen python -m pytest -q tests/test_mcp.py` 可在临时目录中验证三项工具和数据隔离。

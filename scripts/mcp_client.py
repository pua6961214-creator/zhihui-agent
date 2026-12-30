"""用已有 LangGraph 角色节点调用本地 MCP 工具。运行 python -m scripts.mcp_client。"""

import argparse
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

from app.application.agents.graph import run_graph
from app.domain.design.models import MAX_BYTES
from app.infrastructure.config import ROOT
from scripts.demo_catalog import N, encoded, fixture


def connect(data: Path) -> Client:
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.mcp_server"],
            cwd=ROOT,
            env={
                "STUDIO_DATA_DIR": str(data.resolve()),
                "PYTHONUTF8": "1",
                "PYTHON_DOTENV_DISABLED": "1",
            },
        ),
        read_timeout_seconds=90,
    )


async def analyze(client: Client, image: bytes | None, name: str = "", job_id: str | None = None):
    """按输入选择商品分析、参考检索和成品质检。图片仅在本次调用中传递。"""
    loop = asyncio.get_running_loop()
    product = (
        {"image_base64": base64.b64encode(image).decode("ascii"), "name": name}
        if image is not None
        else None
    )
    results = {}

    def decide():
        if product and "inspect_product" not in results:
            return "product"
        if product and "search_references" not in results:
            return "retrieval"
        if job_id and "evaluate_design" not in results:
            return "quality"

    def execute(role):
        tool, args = {
            "product": ("inspect_product", product),
            "retrieval": ("search_references", product),
            "quality": ("evaluate_design", {"job_id": job_id}),
        }[role]
        # 工作流为同步图，stdio 会话须在创建它的事件循环中使用。
        result = asyncio.run_coroutine_threadsafe(client.call_tool(tool, args), loop).result()
        if result.is_error:
            raise ValueError(result.content[0].text)
        results[tool] = result.structured_content

    await asyncio.to_thread(run_graph, decide, execute)
    return results


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, help="本地商品图，不传任何参数时使用示例水瓶")
    parser.add_argument("--name", default="", help="商品名称")
    parser.add_argument("--job-id", help="另行复检已完成的本地任务，可单独使用")
    args = parser.parse_args()
    image = None
    if args.image:
        if not args.image.is_file() or args.image.stat().st_size > MAX_BYTES:
            parser.error("请选择不超过 16 MiB 的商品图片。")
        image = args.image.read_bytes()
    elif not args.job_id:
        image = encoded(fixture("bottle", N))
        args.name = args.name or "水瓶"
    async with connect(Path(os.getenv("STUDIO_DATA_DIR") or ROOT / "runtime")) as client:
        try:
            result = await analyze(client, image, args.name, args.job_id)
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())

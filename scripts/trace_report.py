"""从智绘本地脱敏追踪日志中导出一轮静态 HTML。无需启动服务。"""

import argparse
import json
import re
from decimal import Decimal
from html import escape
from pathlib import Path


def load_trace(directory, trace_id):
    if not re.fullmatch("[a-f0-9]{32}", trace_id):
        raise ValueError("请提供 32 位小写十六进制 Trace ID")
    found = {}
    for suffix in (".3", ".2", ".1", ""):
        file = directory / ("spans.jsonl" + suffix)
        if not file.is_file():
            continue
        with file.open(encoding="utf-8") as lines:
            for line in lines:
                if trace_id not in line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row["trace_id"] == trace_id:
                    found[row["span_id"]] = row
    if not found:
        raise ValueError("本地追踪文件中未找到该 ID，请检查数据目录和日志保留时间")
    return sorted(found.values(), key=lambda item: item["start_ns"])


def report(rows, demo=False):
    start = rows[0]["start_ns"]
    total = max(1, max((r["start_ns"] - start) / 1e6 + r["ms"] for r in rows))
    generations = [
        r["attributes"]
        for r in rows
        if r["attributes"].get("langfuse.observation.type") == "generation"
    ]
    costs = [Decimal(a["mopian.estimated_cny"]) for a in generations if "mopian.estimated_cny" in a]
    tokens = sum(
        json.loads(a.get("langfuse.observation.usage_details", "{}")).get("total", 0)
        for a in generations
    )
    price = f"¥{sum(costs):f}" if costs else "—"
    missing = len(generations) - len(costs)
    if missing:
        price += f" · {missing} 次未知"
    by_id = {r["span_id"]: r for r in rows}
    items = []
    for row in rows:
        attributes = row["attributes"]
        ancestor = row["parent_id"]
        seen = set()
        while ancestor in by_id and ancestor not in seen:
            seen.add(ancestor)
            ancestor = by_id[ancestor]["parent_id"]
        level = min(len(seen), 10)
        offset = (row["start_ns"] - start) / 1e6
        state = "fail" if row["status"] == "ERROR" else "ok"
        if (
            attributes.get("mopian.warning")
            or attributes.get("langfuse.observation.level") == "WARNING"
        ):
            state = "warn"
        if attributes.get("langfuse.observation.type") == "generation" and state == "ok":
            state = "model"
        label = escape(row["name"])
        role = escape(str(attributes.get("mopian.role", "")))
        info = escape(json.dumps(attributes, indent=2, ensure_ascii=False))
        items.append(f"""<details class="{state}">
        <summary><span style="padding-left:{level * 12}px">{label} <small>{role}</small></span>
        <b>{row["ms"]:,.2f} ms</b><i><em style="left:{100 * offset / total:.4f}%;width:{100 * row["ms"] / total:.4f}%"></em></i></summary>
        <pre>{info}</pre></details>""")
    text = "模拟模型 · 本机 OTLP 接收验证" if demo else "智绘 Agent · 本机追踪"
    page = Path(__file__).with_name("trace_report.html").read_text(encoding="utf-8")
    return (
        page.replace("@TITLE@", text)
        .replace("@ID@", escape(rows[0]["trace_id"]))
        .replace("@DURATION@", f"{total / 1000:.2f} 秒")
        .replace("@CALLS@", str(len(generations)))
        .replace("@TOKENS@", f"{tokens:,}")
        .replace("@COST@", price)
        .replace("@ROWS@", "".join(items))
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trace_id")
    p.add_argument("--directory", type=Path, default=Path("runtime/traces"))
    p.add_argument("--demo", action="store_true", help="标记为模拟验证")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    try:
        rows = load_trace(args.directory, args.trace_id)
        dest = args.output or args.directory / f"{args.trace_id}.html"
        with dest.open("x", encoding="utf-8") as out:
            out.write(report(rows, args.demo))
        print(dest.resolve())
    except (OSError, ValueError) as error:
        p.error(str(error))


if __name__ == "__main__":
    main()

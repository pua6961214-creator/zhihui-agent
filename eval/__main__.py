"""Run from the project root with python -m eval."""

import argparse
import os


def main():
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    from .runner import PROFILES, run
    from .suite import prepare

    parser = argparse.ArgumentParser(description="智绘商品套图离线回归")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare", help="只读核验测试集并冻结本地图像和向量快照")
    execute = commands.add_parser("run", help="运行离线评估或续跑同一批次")
    execute.add_argument("name")
    execute.add_argument("--profile", choices=(*PROFILES, "both"), default="both")
    execute.add_argument("--workers", type=int, choices=range(1, 5), default=2)
    execute.add_argument("--limit", type=int, default=100, metavar="N")
    compare = commands.add_parser("compare", help="对比运行编号/策略，生成回归报告")
    compare.add_argument("before")
    compare.add_argument("after")
    compare.add_argument("--out", required=True)
    compare.add_argument("--check", action="store_true", help="回归检查未通过时退出码为 2")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare()
    elif args.command == "run":
        if not args.workers <= args.limit <= 100:
            parser.error("需要 workers ≤ N ≤ 100")
        run(
            args.name,
            PROFILES if args.profile == "both" else (args.profile,),
            args.workers,
            args.limit,
        )
    else:
        from .report import compare_runs

        ok = compare_runs(args.before, args.after, args.out)
        if args.check and not ok:
            raise SystemExit(2)


if __name__ == "__main__":
    main()

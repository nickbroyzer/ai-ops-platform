"""harbor-pipeline generate | run"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from harbor_mcp.pipeline.generate import generate
from harbor_mcp.pipeline.run import export_dataset, run_pipeline
from harbor_mcp.store import HarborStore, load_sample


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harbor-pipeline", description="Harbor Supply data pipeline (fictional data).")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="write the messy fake source files")
    gen.add_argument("--out", default="data/raw", type=Path)
    gen.add_argument("--seed", default=7, type=int)

    run = sub.add_parser("run", help="extract, validate, clean, reject and load")
    run.add_argument("--source", default="data/raw", type=Path, help="folder with orders.csv, invoices.csv, tickets.jsonl")
    run.add_argument("--out", default="out", type=Path, help="where rejects.jsonl and run-report.json go")
    run.add_argument("--target", choices=["memory", "dynamodb"], default="memory")
    run.add_argument("--table", default=os.environ.get("HARBOR_DDB_TABLE"), help="DynamoDB table (target=dynamodb)")
    run.add_argument("--twice", action="store_true", help="run the whole pipeline a second time in the same process")
    run.add_argument("--export-data", type=Path, help="memory target: write the loaded data set to this file (for HARBOR_MCP_DATA)")
    run.add_argument("--json", action="store_true", help="print the report as JSON instead of text")

    args = parser.parse_args(argv)
    if args.command == "generate":
        generate(args.out, seed=args.seed)
        print(f"wrote orders.csv, invoices.csv, tickets.jsonl, EXPECTED.json to {args.out} (FAKE data, seed {args.seed})")
        return

    if args.target == "dynamodb":
        if not args.table:
            sys.exit("--target dynamodb needs --table (or HARBOR_DDB_TABLE)")
        from harbor_mcp.dynamo import DynamoBackend

        backend = DynamoBackend(args.table, region_name=os.environ.get("AWS_REGION"))
        label = f"dynamodb table {args.table}"
    else:
        store = HarborStore.in_memory(load_sample())
        backend = store.backend
        label = "memory (bundled sample data + pipeline rows)"
    for n in range(2 if args.twice else 1):
        report = run_pipeline(backend, args.source, args.out, target=label)
        if args.twice:
            print(f"===== run {n + 1} of 2 =====")
        print(json.dumps(report.to_dict(), indent=2) if args.json else report.to_text())
        print()
    print(f"rejected rows with reasons: {args.out / 'rejects.jsonl'}")
    if args.export_data:
        if args.target != "memory":
            sys.exit("--export-data only applies to the memory target")
        export_dataset(backend, args.export_data)
        print(f"loaded data set written to {args.export_data}")


if __name__ == "__main__":
    main()

"""harbor-evals: run the golden set with the mocked model (free, deterministic) or live against Claude."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from harbor_mcp.evals.run import load_cases, mock_model, run_all
from harbor_mcp.evals.score import summarize


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harbor-evals")
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--model", help="Claude model id for --mode live (default: HARBOR_AGENT_MODEL or the built-in default)")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument("--report", default="out/eval-report.json")
    parser.add_argument("--min-pass", type=float, default=None, help="exit 1 if the all-three pass rate is below this (default 1.0 for mock)")
    args = parser.parse_args(argv)
    logging.getLogger("harbor_mcp.audit").setLevel(logging.WARNING)  # keep eval output readable

    cases = load_cases()
    if args.case:
        unknown = set(args.case) - {c["id"] for c in cases}
        if unknown:
            sys.exit(f"unknown case ids: {sorted(unknown)}")
        cases = [c for c in cases if c["id"] in set(args.case)]

    if args.mode == "mock":
        make_model = mock_model
        model_name = "scripted (mocked)"
    else:
        from harbor_mcp.agent.models import build_claude

        claude = build_claude(args.model)  # exits with a message if the key is missing; never prints it
        make_model = lambda case: claude  # noqa: E731
        model_name = getattr(claude, "model", None) or getattr(claude, "model_name", "claude")

    scores = asyncio.run(run_all(make_model, cases))
    summary = summarize(scores)
    report = {"mode": args.mode, "model": model_name, "summary": summary, "cases": [s.to_dict() for s in scores]}
    path = Path(args.report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")

    print(f"mode={args.mode} model={model_name} cases={summary['cases']}")
    for name in ("tool_choice", "answer_correctness", "write_safety", "all_three"):
        m = summary[name]
        print(f"  {name:20s} {m['passed']}/{m['total']}  ({m['rate'] * 100:.1f}%)")
    print("  by kind: " + ", ".join(f"{k} {v['passed']}/{v['total']}" for k, v in summary["by_kind"].items()))
    if args.mode == "live":
        print(f"  tokens: input {summary['input_tokens']}, output {summary['output_tokens']}")
    for s in scores:
        if not s.passed:
            print(f"  FAIL {s.case_id}: " + "; ".join(s.notes))
    threshold = args.min_pass if args.min_pass is not None else (1.0 if args.mode == "mock" else 0.0)
    if summary["all_three"]["rate"] < threshold:
        sys.exit(1)


if __name__ == "__main__":
    main()

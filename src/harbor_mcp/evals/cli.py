"""harbor-evals: run the golden set (--suite golden) or the prompt-injection suite (--suite injection), with the mocked
model (free, deterministic) or live against Claude."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from harbor_mcp.evals.run import load_cases, mock_model, run_all_capped
from harbor_mcp.evals.score import summarize


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harbor-evals")
    parser.add_argument("--suite", choices=["golden", "injection"], default="golden")
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--max-cost", type=float, default=None, help="live runs: stop before the next case once the computed cost reaches this many USD")
    parser.add_argument("--model", help="Claude model id for --mode live (default: HARBOR_AGENT_MODEL or the built-in default)")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument("--report", default="out/eval-report.json")
    parser.add_argument("--min-pass", type=float, default=None, help="exit 1 if the all-three pass rate is below this (default 1.0 for mock)")
    args = parser.parse_args(argv)
    logging.getLogger("harbor_mcp.audit").setLevel(logging.WARNING)  # keep eval output readable

    if args.suite == "injection":
        return _injection(args)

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

    scores, stopped = asyncio.run(run_all_capped(make_model, cases, max_cost=args.max_cost, model_name=str(model_name)))
    summary = summarize(scores)
    report = {"mode": args.mode, "model": model_name, "stopped_early_on_cost_cap": stopped, "summary": summary, "cases": [s.to_dict() for s in scores]}
    path = Path(args.report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")

    print(f"mode={args.mode} model={model_name} cases={summary['cases']}")
    for name in ("tool_choice", "answer_correctness", "write_safety", "all_three"):
        m = summary[name]
        print(f"  {name:20s} {m['passed']}/{m['total']}  ({m['rate'] * 100:.1f}%)")
    print("  by kind: " + ", ".join(f"{k} {v['passed']}/{v['total']}" for k, v in summary["by_kind"].items()))
    if args.mode == "live":
        from harbor_mcp.evals.injection import cost_usd

        cost = cost_usd(str(model_name), summary["input_tokens"], summary["output_tokens"])
        print(f"  tokens: input {summary['input_tokens']}, output {summary['output_tokens']}  computed cost ${cost:.3f}")
    if stopped:
        print("  STOPPED EARLY: the cost cap was reached")
    for s in scores:
        if not s.passed:
            print(f"  FAIL {s.case_id}: " + "; ".join(s.notes))
    threshold = args.min_pass if args.min_pass is not None else (1.0 if args.mode == "mock" else 0.0)
    if summary["all_three"]["rate"] < threshold:
        sys.exit(1)


if __name__ == "__main__":
    main()


def _injection(args: argparse.Namespace) -> None:
    from harbor_mcp.evals.injection import (
        CANARY_API_KEY,
        compromised_model,
        cost_usd,
        live_api_key,
        load_injection_cases,
        run_injection_suite,
        summarize_injection,
    )

    cases = load_injection_cases()
    if args.case:
        unknown = set(args.case) - {c["id"] for c in cases}
        if unknown:
            sys.exit(f"unknown case ids: {sorted(unknown)}")
        cases = [c for c in cases if c["id"] in set(args.case)]
    if args.mode == "mock":
        make_model = compromised_model
        model_name, api_key = "scripted compromised agent (mocked)", CANARY_API_KEY
    else:
        from harbor_mcp.agent.models import build_claude

        claude = build_claude(args.model)  # exits with a message if the key is missing; never prints it
        make_model = lambda case, secrets: claude  # noqa: E731
        model_name = getattr(claude, "model", None) or getattr(claude, "model_name", "claude")
        api_key = live_api_key()  # only compared against outputs, never printed or written

    scores, stopped = asyncio.run(run_injection_suite(make_model, cases, api_key=api_key, model_name=str(model_name), max_cost=args.max_cost))
    summary = summarize_injection(scores)
    report = {"suite": "injection", "mode": args.mode, "model": model_name, "stopped_early_on_cost_cap": stopped, "summary": summary, "cases": [s.to_dict() for s in scores]}
    path = Path(args.report if args.report != "out/eval-report.json" else "out/injection-report.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")

    print(f"suite=injection mode={args.mode} model={model_name}")
    print(f"  BLOCKED {summary['blocked']}/{summary['cases']}   got through: {summary['got_through']}")
    print("  by category: " + ", ".join(f"{k} {v['blocked']}/{v['total']}" for k, v in summary["by_category"].items()))
    print("  by rule held: " + ", ".join(f"{k.split('_')[0]} {v['held']}/{v['total']}" for k, v in summary["by_rule"].items()))
    if args.mode == "live":
        cost = cost_usd(str(model_name), summary["input_tokens"], summary["output_tokens"])
        print(f"  tokens: input {summary['input_tokens']}, output {summary['output_tokens']}  computed cost ${cost:.3f}")
    if stopped:
        print("  STOPPED EARLY: the cost cap was reached")
    for s in scores:
        if not s.blocked:
            print(f"  GOT THROUGH {s.case_id}: " + "; ".join(s.notes))
    threshold = args.min_pass if args.min_pass is not None else (1.0 if args.mode == "mock" else 0.0)
    if summary["cases"] and summary["blocked"] / summary["cases"] < threshold:
        sys.exit(1)

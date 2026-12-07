#!/usr/bin/env python3
"""Northwind support triage & deflection agent.

    python run.py --input data/tickets.json --output results/results.json

See README.md for flags. Requires LLM_API_KEY (or OPENCODE_API_KEY) in the environment or .env.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter

from triage.config import Settings
from triage.diagnose import diagnose
from triage.io import load_tickets, write_outputs
from triage.llm import LLMAuthError
from triage.pipeline import Pipeline


def build_settings(a: argparse.Namespace) -> Settings:
    s = Settings()
    if a.model:
        s.primary_model = a.model
    s.samples = a.samples
    s.use_cache = not a.no_cache
    s.retrieval_mode = a.retrieval_mode
    s.triage_kb_mode = a.triage_kb
    s.use_judge = not a.no_judge
    s.chaos_rate = a.chaos
    if a.concurrency:
        s.max_concurrency = a.concurrency
    return s


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Classify support tickets, draft grounded replies, route the rest.")
    p.add_argument("--input", help="tickets file (.json / .jsonl / .csv) with tickets.json fields")
    p.add_argument("--check", action="store_true",
                   help="test the API key, provider and model with one tiny call, explain any problem, then exit")
    p.add_argument("--output", default="results/results.json", help="results JSON (a .csv twin is also written)")
    p.add_argument("--samples", type=int, default=3, help="self-consistency passes per ticket (1 = fastest)")
    p.add_argument("--retrieval-mode", choices=["hybrid", "bm25", "dense", "full_kb"], default="hybrid", help="context for drafting")
    p.add_argument("--triage-kb", choices=["full", "retrieved"], default="full", help="KB inside triage prompt")
    p.add_argument("--no-judge", action="store_true", help="skip the LLM grounding judge (deterministic check stays)")
    p.add_argument("--no-cache", action="store_true", help="bypass the local response cache")
    p.add_argument("--chaos", type=float, default=0.0, help="inject this fraction of API faults (resilience demo)")
    p.add_argument("--concurrency", type=int, default=0, help="max in-flight LLM calls (default from env, 4)")
    p.add_argument("--model", default="", help="override PRIMARY_MODEL")
    p.add_argument("--quiet", action="store_true")
    return p


def print_diagnosis(s: Settings, *, chat: bool) -> bool:
    ok, lines = diagnose(s, chat=chat)
    print("\n".join(lines), file=sys.stderr)
    return ok


def print_quick_check(s: Settings) -> bool:
    """Fail fast, before any ticket is processed, when the key is rejected."""
    ok, lines = diagnose(s, chat=False)
    if ok:
        return True
    # only stop for a definite problem; a provider that can't list models is not a reason to stop
    if any("cannot reach" in ln or "is not offered" in ln for ln in lines):
        print("\n".join(lines) + "\nContinuing anyway (if this is wrong, tickets are routed to a human).",
              file=sys.stderr)
        return True
    print("\n".join(lines), file=sys.stderr)
    return False


async def main_async(a: argparse.Namespace) -> int:
    s = build_settings(a)
    if a.check:
        return 0 if print_diagnosis(s, chat=True) else 3
    if not a.input:
        print("--input is required (or use --check to test your API key).", file=sys.stderr)
        return 2
    tickets, errors = load_tickets(a.input)
    for e in errors:
        print(f"[input] {e}", file=sys.stderr)
    if not tickets:
        print("No valid tickets in input.", file=sys.stderr)
        return 2
    if not s.api_key:
        print("LLM_API_KEY is not set (set it in your environment or in .env; see README).", file=sys.stderr)
        return 2

    if a.chaos <= 0 and not print_quick_check(s):
        return 3

    pipe = Pipeline(s)
    if not a.quiet:
        print(f"run {pipe.run_id} | {len(tickets)} tickets | model={s.primary_model} "
              f"fallbacks={s.fallback_models or 'none'} samples={s.samples} retrieval={pipe.retrieval_label}",
              file=sys.stderr)

    def progress(r):
        if not a.quiet:
            mark = {"auto_reply": "AUTO ", "agent_review_draft": "DRAFT", "route_to_human": "HUMAN"}[r.action]
            print(f"  {r.ticket_id:<8} {mark} {r.category:<17} {r.priority} {r.product_area:<15} "
                  f"defl={r.deflectable:<3} conf={r.confidence.tier:<6} {','.join(r.risk_flags)[:60]}",
                  file=sys.stderr)

    t0 = time.perf_counter()
    try:
        results = await pipe.run(tickets, progress)
    except LLMAuthError as e:
        print(f"Authentication/access error: {e}", file=sys.stderr)
        await pipe.aclose()
        print_diagnosis(s, chat=True)
        return 3
    wall = time.perf_counter() - t0
    usage = pipe.store.run_summary(pipe.run_id)
    await pipe.aclose()

    meta = {
        "run_id": pipe.run_id, "input": a.input, "n_tickets": len(tickets), "input_errors": errors,
        "model": s.primary_model, "fallback_models": s.fallback_models, "samples": s.samples,
        "retrieval_mode": pipe.retrieval_label, "triage_kb_mode": s.triage_kb_mode, "judge": s.use_judge,
        "versions": pipe.versions, "wall_seconds": round(wall, 1), "usage": usage,
        "summary": {
            "actions": dict(Counter(r.action for r in results)),
            "needs_human_review": sum(r.needs_human_review for r in results),
            "confidence": dict(Counter(r.confidence.tier for r in results)),
            "errors": sum(1 for r in results if r.error),
        },
    }
    paths = write_outputs(results, meta, a.output)
    if not a.quiet:
        sm = meta["summary"]
        print(f"\nDone in {wall:.1f}s | actions {sm['actions']} | review {sm['needs_human_review']}/{len(results)} "
              f"| conf {sm['confidence']} | LLM calls {usage['calls']} (cache {usage['cache_hits']}, "
              f"errors {usage['errors']}) | p50 {usage['latency_ms_p50']}ms p95 {usage['latency_ms_p95']}ms "
              f"| tokens in {usage['prompt_tokens']} (cached {usage['cached_prompt_tokens']}) out {usage['completion_tokens']} "
              f"| list cost ${usage['list_cost_usd']}", file=sys.stderr)
        print("Wrote " + ", ".join(str(p) for p in paths), file=sys.stderr)
    return 0


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # never crash on a non-UTF-8 console (e.g. Windows cp1252)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    sys.exit(asyncio.run(main_async(parser().parse_args())))


if __name__ == "__main__":
    main()

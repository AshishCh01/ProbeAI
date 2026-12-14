"""Micro-benchmark for deterministic fallback critics and the async LangGraph `decide` node.

Times 2,000 runs each (after 50 warmup iterations) with realistic inputs and reports
p50 and p95 latency in milliseconds alongside CPU model, RAM, OS, and Python version.
"""

import asyncio
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Awaitable, Any

# Ensure project root is importable when executed directly
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.ai.critics import (
    evaluate_behavioral_fallback,
    evaluate_dsa_technical_fallback,
    evaluate_system_design_fallback,
)
from backend.ai.nodes import decide
from backend.ai.state import create_initial_state

RUNS = 2000
WARMUP = 50


def _get_machine_specs() -> dict[str, str]:
    cpu = platform.processor() or "Unknown CPU"
    ram_gb = "Unknown"
    if sys.platform == "win32":
        try:
            ps = (
                "$cpu=(Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name);"
                "$ram=[math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB,2);"
                "Write-Output \"$cpu||$ram\""
            )
            out = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps], text=True, timeout=5).strip()
            if "||" in out:
                c, r = out.split("||", 1)
                cpu = c.strip() or cpu
                ram_gb = f"{r.strip()} GB"
        except Exception:
            pass
    return {
        "cpu": cpu,
        "ram": ram_gb,
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "python": platform.python_version(),
    }


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = int(pct * (len(sorted_vals) - 1))
    return sorted_vals[idx]


def _bench_sync(name: str, fn: Callable[[], Any], runs: int = RUNS, warmup: int = WARMUP) -> tuple[float, float]:
    for _ in range(warmup):
        fn()
    timings_ms: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        timings_ms.append((time.perf_counter() - t0) * 1000.0)
    timings_ms.sort()
    return _percentile(timings_ms, 0.50), _percentile(timings_ms, 0.95)


async def _bench_async(
    name: str,
    coro_fn: Callable[[], Awaitable[Any]],
    runs: int = RUNS,
    warmup: int = WARMUP,
) -> tuple[float, float]:
    for _ in range(warmup):
        await coro_fn()
    timings_ms: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        await coro_fn()
        timings_ms.append((time.perf_counter() - t0) * 1000.0)
    timings_ms.sort()
    return _percentile(timings_ms, 0.50), _percentile(timings_ms, 0.95)


def main() -> None:
    specs = _get_machine_specs()

    dsa_args = dict(
        question="Detect cycles and traverse a directed graph.",
        answer=(
            "Use DFS with a three-color visited state (unvisited, visiting, visited) rather than BFS alone "
            "because back-edges identify cycles cleanly. Time complexity is O(V + E) and auxiliary space "
            "complexity is O(V) for the recursion stack and visited set. Edge cases: handle empty graph, "
            "disconnected components, self-loops, and duplicate edges."
        ),
        round_type="dsa",
        code_snapshot="def has_cycle(n, adj):\n    state = [0] * n\n    return False\n",
        code_language="python",
        target_company="Google",
    )

    beh_args = dict(
        question="Tell me about a time you owned a critical migration.",
        answer=(
            "Situation: During peak holiday traffic in our legacy billing service, cron queues backed up daily. "
            "Task: My responsibility was to migrate processing to RabbitMQ workers without dropping any invoices. "
            "Action: I designed idempotency keys, shadow-published events, profiled consumer lag, and rolled out canary workers. "
            "Result: I cut queue backlog to zero, reduced p95 latency by 64% from 420ms to 150ms, and hit 99.98% SLA."
        ),
        round_type="behavioral",
        target_company="Amazon",
    )

    sd_args = dict(
        question="Design a distributed URL shortener at 100M daily redirects.",
        answer=(
            "NFRs: Target 10k read QPS, <20ms p99 latency, and high availability for 100M daily redirects. "
            "API: Expose REST POST /shorten and GET /{code} through an API gateway with rate limiting. "
            "Data model: Shard DynamoDB by short_code with consistent hashing and read replicas. "
            "Caching: Use Redis cache-aside with LRU eviction and TTL because reads dominate 100:1. "
            "Failure modes: Add circuit breakers, retries with backoff, health checks, and alerts to avoid SPOF."
        ),
        diagram_snapshot={
            "nodes": [
                {"id": "n1", "type": "gateway", "label": "API Gateway"},
                {"id": "n2", "type": "cache", "label": "Redis Cache"},
                {"id": "n3", "type": "db", "label": "Sharded DB"},
            ],
            "edges": [{"from": "n1", "to": "n2", "label": "lookup"}],
        },
        prior_pillars=["nfrs_scale"],
        target_company="Netflix",
    )

    decide_state = create_initial_state(
        session_id="bench-session-1",
        round_type="technical",
        topic_pool=["graph traversal", "cache design", "API rate limiting"],
        target_company="Google",
        target_role="Backend Developer",
        difficulty="medium",
        max_questions=5,
    )
    decide_state["last_score"] = 84
    decide_state["good_streak"] = 1
    decide_state["question_num"] = 2
    decide_state["critic_type"] = "dsa_technical_critic"
    decide_state["probe_hint"] = "Test boundary behavior on empty/null input with a concrete counterexample."

    results = [
        ("evaluate_dsa_technical_fallback", *_bench_sync("dsa", lambda: evaluate_dsa_technical_fallback(**dsa_args))),
        ("evaluate_behavioral_fallback", *_bench_sync("beh", lambda: evaluate_behavioral_fallback(**beh_args))),
        ("evaluate_system_design_fallback", *_bench_sync("sd", lambda: evaluate_system_design_fallback(**sd_args))),
        ("decide (async node)", *asyncio.run(_bench_async("decide", lambda: decide(decide_state)))),
    ]

    print(f"Environment: CPU={specs['cpu']} | RAM={specs['ram']} | Python={specs['python']} | OS={specs['os']}")
    print(f"Runs per function: {RUNS} (warmup={WARMUP})")
    print("-" * 78)
    print(f"{'Function':<36} | {'p50 (ms)':>10} | {'p95 (ms)':>10}")
    print("-" * 78)
    for name, p50, p95 in results:
        print(f"{name:<36} | {p50:>10.4f} | {p95:>10.4f}")


if __name__ == "__main__":
    main()

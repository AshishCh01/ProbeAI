"""Analyze Phase 1 batch JSONL logs (Batches A, B, C) and emit summary tables + sanity checks."""

import argparse
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PHASE1_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase1"
FULL_METRICS_JSONL = PROJECT_ROOT / "docs" / "metrics" / "interview_metrics.jsonl"

REQUIRED_FIELDS = (
    "session_id",
    "turn",
    "transport",
    "round_type",
    "topic",
    "difficulty",
    "score",
    "action",
    "source",
    "eval_source",
    "fallback_used",
    "json_repair_used",
    "critic_type",
    "eval_latency_ms",
    "gen_latency_ms",
    "total_latency_ms",
    "ttft_ms",
    "timestamp",
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def quantile_linear(vals: list[float], q: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return float(s[0])
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    return float(s[lo] * (1.0 - frac) + s[hi] * frac)


def bootstrap_median_ci(vals: list[float], n_boot: int = 1000, seed: int = 42) -> Optional[tuple[float, float]]:
    if len(vals) < 2:
        return None
    rng = random.Random(seed)
    n = len(vals)
    medians = []
    for _ in range(n_boot):
        sample = [vals[rng.randrange(n)] for _ in range(n)]
        medians.append(statistics.median(sample))
    medians.sort()
    lo = quantile_linear(medians, 0.025)
    hi = quantile_linear(medians, 0.975)
    assert lo is not None and hi is not None
    return (lo, hi)


def difficulty_changes_per_run(rows: list[dict[str, Any]]) -> dict[str, int]:
    by_sess: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_sess[str(r["session_id"])].append(r)
    changes: dict[str, int] = {}
    for sid, sess_rows in by_sess.items():
        sess_rows.sort(key=lambda x: int(x.get("turn", 0)))
        diffs = [str(x.get("difficulty", "")) for x in sess_rows]
        cnt = sum(1 for i in range(1, len(diffs)) if diffs[i] != diffs[i - 1])
        changes[sid] = cnt
    return changes


def summarize_subset(rows: list[dict[str, Any]], include_ttft: bool = False) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    totals = [float(r["total_latency_ms"]) for r in rows]
    p50 = quantile_linear(totals, 0.50)
    p95 = quantile_linear(totals, 0.95)
    ci = bootstrap_median_ci(totals)

    by_critic: dict[str, dict[str, Any]] = {}
    critic_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        critic_groups[str(r.get("critic_type") or "unknown")].append(r)
    for ctype, grows in sorted(critic_groups.items()):
        evals = [float(r["eval_latency_ms"]) for r in grows]
        gens = [float(r["gen_latency_ms"]) for r in grows]
        gens_non_finish = [float(r["gen_latency_ms"]) for r in grows if r.get("action") != "finish"]
        by_critic[ctype] = {
            "n": len(grows),
            "median_eval_ms": round(statistics.median(evals), 2),
            "median_gen_ms_all": round(statistics.median(gens), 2),
            "median_gen_ms_non_finish": round(statistics.median(gens_non_finish), 2) if gens_non_finish else None,
        }

    scores = [int(r["score"]) for r in rows if r.get("score") is not None]
    out: dict[str, Any] = {
        "n": len(rows),
        "total_p50_ms": round(p50, 2) if p50 is not None else None,
        "total_p50_ci95_ms": [round(ci[0], 2), round(ci[1], 2)] if ci else None,
        "total_p95_ms": round(p95, 2) if p95 is not None else None,
        "total_max_ms": round(max(totals), 2),
        "fallback_rate": round(sum(1 for r in rows if r.get("fallback_used")) / len(rows), 4),
        "json_repair_rate": round(sum(1 for r in rows if r.get("json_repair_used")) / len(rows), 4),
        "by_critic": by_critic,
        "score_min": min(scores) if scores else None,
        "score_median": round(statistics.median(scores), 2) if scores else None,
        "score_max": max(scores) if scores else None,
    }

    if include_ttft:
        ttfts = [float(r["ttft_ms"]) for r in rows if r.get("ttft_ms") is not None]
        null_ttft = sum(1 for r in rows if r.get("ttft_ms") is None)
        out["ttft_n"] = len(ttfts)
        out["ttft_null_count"] = null_ttft
        out["ttft_p50_ms"] = round(quantile_linear(ttfts, 0.50), 2) if ttfts else None
        out["ttft_p95_ms"] = round(quantile_linear(ttfts, 0.95), 2) if ttfts else None

    return out


def analyze_batch(name: str, manifest_batch: dict[str, Any], phase1_dir: Path) -> dict[str, Any]:
    rows = load_jsonl(phase1_dir / f"batch_{name}.jsonl")
    warmup_sids = {
        sid
        for run in manifest_batch.get("runs", [])
        if run.get("is_warmup")
        for sid in run.get("session_ids", [])
    }

    warmup_rows = [r for r in rows if str(r.get("session_id")) in warmup_sids]
    main_rows = [r for r in rows if str(r.get("session_id")) not in warmup_sids]
    llm_only_rows = [r for r in main_rows if not r.get("fallback_used")]

    is_ws = (manifest_batch.get("transport") == "ws")
    diff_changes = difficulty_changes_per_run(main_rows)
    over_10s = [
        {
            "session_id": r["session_id"],
            "turn": r["turn"],
            "total_latency_ms": r["total_latency_ms"],
            "eval_source": r.get("eval_source"),
            "source": r.get("source"),
            "fallback_used": r.get("fallback_used"),
        }
        for r in main_rows
        if float(r.get("total_latency_ms") or 0) > 10000.0
    ]

    failed_runs = [
        run for run in manifest_batch.get("runs", [])
        if run.get("exit_code", 0) != 0
    ]

    return {
        "batch": name,
        "transport": manifest_batch.get("transport"),
        "disable_gemini": manifest_batch.get("disable_gemini"),
        "total_rows": len(rows),
        "warmup_session_ids": sorted(warmup_sids),
        "warmup_summary": summarize_subset(warmup_rows, include_ttft=is_ws),
        "main_summary": summarize_subset(main_rows, include_ttft=is_ws),
        "llm_only_summary": summarize_subset(llm_only_rows, include_ttft=is_ws),
        "difficulty_changes_per_run": diff_changes,
        "difficulty_changes_total": sum(diff_changes.values()),
        "turns_over_10s": over_10s,
        "failed_runs": failed_runs,
    }


def run_sanity_checks(manifest: dict[str, Any], phase1_dir: Path) -> dict[str, Any]:
    t_start = datetime.fromisoformat(manifest["t_start"])
    t_end = datetime.fromisoformat(manifest["t_end"])
    all_batch_sids = set()
    batch_rows_all: list[tuple[str, dict[str, Any]]] = []

    for b in ("A", "B", "C"):
        all_batch_sids.update(manifest["batches"][b]["session_ids"])
        for r in load_jsonl(phase1_dir / f"batch_{b}.jsonl"):
            batch_rows_all.append((b, r))

    # 1. Duplicates by (session_id, turn)
    seen_keys = Counter((str(r.get("session_id")), r.get("turn")) for _, r in batch_rows_all)
    duplicates = [{"session_id": k[0], "turn": k[1], "count": c} for k, c in seen_keys.items() if c > 1]

    # 2. Missing fields
    missing_fields_rows = []
    for b, r in batch_rows_all:
        missing = [f for f in REQUIRED_FIELDS if f not in r]
        if missing:
            missing_fields_rows.append({"batch": b, "session_id": r.get("session_id"), "turn": r.get("turn"), "missing": missing})

    # 3. Timestamps outside [t_start, t_end]
    out_of_window = []
    for b, r in batch_rows_all:
        ts = datetime.fromisoformat(r["timestamp"])
        if ts < t_start or ts > t_end:
            out_of_window.append({"batch": b, "session_id": r.get("session_id"), "turn": r.get("turn"), "timestamp": r["timestamp"]})

    # 4. Rows from other sessions in docs/metrics/interview_metrics.jsonl after t_start
    other_session_rows = []
    for r in load_jsonl(FULL_METRICS_JSONL):
        ts = datetime.fromisoformat(r["timestamp"])
        if ts >= t_start and str(r.get("session_id")) not in all_batch_sids:
            other_session_rows.append({"session_id": r.get("session_id"), "turn": r.get("turn"), "timestamp": r["timestamp"]})

    return {
        "total_batch_rows": len(batch_rows_all),
        "duplicates": duplicates,
        "missing_fields_rows": missing_fields_rows,
        "timestamps_outside_window": out_of_window,
        "other_session_rows_after_t_start": other_session_rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze Phase 1 REST/WS/Fallback batch metrics.")
    parser.add_argument("--phase1-dir", type=Path, default=PHASE1_DIR)
    args = parser.parse_args()

    manifest = json.loads((args.phase1_dir / "batch_manifest.json").read_text(encoding="utf-8"))
    results = {}
    for b in ("A", "B", "C"):
        results[b] = analyze_batch(b, manifest["batches"][b], args.phase1_dir)

    sanity = run_sanity_checks(manifest, args.phase1_dir)

    # REST (A) vs WS (B) comparison
    a_main = results["A"]["main_summary"]
    b_main = results["B"]["main_summary"]
    a_llm = results["A"]["llm_only_summary"]
    b_llm = results["B"]["llm_only_summary"]

    comparison = {
        "all_non_warmup": {
            "rest_total_p50_ms": a_main.get("total_p50_ms"),
            "rest_total_p95_ms": a_main.get("total_p95_ms"),
            "ws_total_p50_ms": b_main.get("total_p50_ms"),
            "ws_total_p95_ms": b_main.get("total_p95_ms"),
            "ws_ttft_p50_ms": b_main.get("ttft_p50_ms"),
            "ws_ttft_p95_ms": b_main.get("ttft_p95_ms"),
        },
        "llm_only": {
            "rest_n": a_llm.get("n"),
            "rest_total_p50_ms": a_llm.get("total_p50_ms"),
            "rest_total_p95_ms": a_llm.get("total_p95_ms"),
            "ws_n": b_llm.get("n"),
            "ws_total_p50_ms": b_llm.get("total_p50_ms"),
            "ws_total_p95_ms": b_llm.get("total_p95_ms"),
            "ws_ttft_n": b_llm.get("ttft_n"),
            "ws_ttft_p50_ms": b_llm.get("ttft_p50_ms"),
            "ws_ttft_p95_ms": b_llm.get("ttft_p95_ms"),
        },
    }

    report = {
        "t_start": manifest["t_start"],
        "t_end": manifest["t_end"],
        "baseline_jsonl_lines": manifest["baseline_jsonl_lines"],
        "end_jsonl_lines": manifest["end_jsonl_lines"],
        "batches": results,
        "comparison": comparison,
        "sanity_checks": sanity,
    }

    out_json = args.phase1_dir / "phase1_analysis.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Pretty-print concise tables
    print("=== PHASE 1 BATCH SUMMARY (excluding warm-up Run 1) ===")
    print(f"{'Batch':<6} | {'n':>3} | {'p50 (ms)':>10} | {'95% CI p50':>18} | {'p95 (ms)':>10} | {'max (ms)':>10} | {'FB rate':>8} | {'Repair':>7}")
    print("-" * 92)
    for b in ("A", "B", "C"):
        m = results[b]["main_summary"]
        ci = f"[{m['total_p50_ci95_ms'][0]}, {m['total_p50_ci95_ms'][1]}]" if m.get("total_p50_ci95_ms") else "n/a"
        print(
            f"{b:<6} | {m['n']:>3} | {str(m.get('total_p50_ms')):>10} | {ci:>18} | "
            f"{str(m.get('total_p95_ms')):>10} | {str(m.get('total_p95_ms') and m.get('total_max_ms')):>10} | "
            f"{m['fallback_rate']*100:>7.1f}% | {m['json_repair_rate']*100:>6.1f}%"
        )

    print("\n=== LLM-ONLY SUBSET (fallback_used == False, excluding warm-up) ===")
    for b in ("A", "B"):
        lm = results[b]["llm_only_summary"]
        print(f"Batch {b}: {lm}")

    print("\n=== COLD START (Run 1 warm-up per batch) ===")
    for b in ("A", "B", "C"):
        wm = results[b]["warmup_summary"]
        print(f"Batch {b} warm-up: {wm}")

    print("\n=== SANITY CHECKS ===")
    print(json.dumps(sanity, indent=2))
    print(f"\nSaved full JSON analysis to {out_json}")


if __name__ == "__main__":
    main()

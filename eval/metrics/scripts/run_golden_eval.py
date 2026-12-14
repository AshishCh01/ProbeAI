"""Phase 2 Task 1: Evaluate the 20 golden cases across 3 Gemini passes and rule-based fallback."""

import asyncio
import csv
import json
import logging
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.ai.critics import (
    evaluate_behavioral_fallback,
    evaluate_dsa_technical_fallback,
    evaluate_system_design_fallback,
    evaluate_with_critic,
    route_critic_type,
)
from backend.ai.tests.test_golden_eval_harness import GOLDEN_CASES
from backend.core import gemini_service
from eval.metrics.scripts.rate_limiter import GeminiErrorCapture, SlidingWindowRateLimiter

DATA_DIR = PROJECT_ROOT / "eval" / "metrics" / "data"
OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase2"
TIERS = ("weak", "borderline", "strong")
ROUNDS = ("behavioral", "hr", "system_design", "dsa", "technical")
PASSES = 3
PACING_MAX_CALLS = 10
PACING_WINDOW_S = 62.0


def score_to_band(score: int) -> str:
    if score < 45:
        return "weak"
    if score < 70:
        return "borderline"
    return "strong"


def run_rule_based_case(case: dict[str, Any]) -> dict[str, Any]:
    rt = case["round_type"]
    ctype = route_critic_type(rt)
    t0 = time.perf_counter()
    if ctype == "behavioral_critic":
        res = evaluate_behavioral_fallback(case["question"], case["answer"], round_type=rt)
    elif ctype == "system_design_critic":
        res = evaluate_system_design_fallback(
            case["question"],
            case["answer"],
            diagram_snapshot=case.get("diagram_snapshot"),
        )
    else:
        res = evaluate_dsa_technical_fallback(
            case["question"],
            case["answer"],
            round_type=rt,
            code_snapshot=case.get("code_snapshot"),
        )
    lat_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    score = int(res.score)
    pred_band = score_to_band(score)
    return {
        "case_id": case["case_id"],
        "round_type": rt,
        "tier": case["tier"],
        "expected_band": case["tier"],
        "score": score,
        "predicted_band": pred_band,
        "correct": pred_band == case["tier"],
        "eval_source": "fallback",
        "fallback_used": True,
        "json_repair_used": False,
        "latency_ms": lat_ms,
    }


def summarize_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [r for r in records if not r.get("excluded")]
    n = len(valid)
    overall_acc = (sum(1 for r in valid if r["correct"]) / n) if n else 0.0

    by_tier = {}
    for tier in TIERS:
        sub = [r for r in valid if r["tier"] == tier]
        by_tier[tier] = {
            "n": len(sub),
            "accuracy": round(sum(1 for r in sub if r["correct"]) / len(sub), 4) if sub else None,
            "mean_score": round(statistics.mean(r["score"] for r in sub), 2) if sub else None,
        }

    by_round = {}
    ordering = {}
    for rt in ROUNDS:
        sub = [r for r in valid if r["round_type"] == rt]
        by_round[rt] = {
            "n": len(sub),
            "accuracy": round(sum(1 for r in sub if r["correct"]) / len(sub), 4) if sub else None,
        }
        tier_means = {}
        for t in TIERS:
            tsub = [r["score"] for r in sub if r["tier"] == t]
            tier_means[t] = round(statistics.mean(tsub), 2) if tsub else None
        ordering[rt] = {
            "means": tier_means,
            "passes": (
                all(v is not None for v in tier_means.values())
                and tier_means["weak"] < tier_means["borderline"] < tier_means["strong"]
            ),
        }

    cm = {true_t: {pred_t: 0 for pred_t in TIERS} for true_t in TIERS}
    for r in valid:
        cm[r["tier"]][r["predicted_band"]] += 1

    return {
        "n_valid": n,
        "n_excluded": len(records) - n,
        "overall_accuracy": round(overall_acc, 4),
        "by_tier": by_tier,
        "by_round": by_round,
        "confusion_matrix": cm,
        "ordering_per_round": ordering,
    }


async def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Save fixed copy of golden cases
    cases = [asdict(c) for c in GOLDEN_CASES]
    (DATA_DIR / "golden_cases.json").write_text(json.dumps(cases, indent=2), encoding="utf-8")

    if not gemini_service.HAS_GEMINI:
        raise RuntimeError("HAS_GEMINI is False; Task 1 requires Gemini enabled.")

    err_capture = GeminiErrorCapture()
    err_capture.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logging.getLogger("backend").addHandler(err_capture)

    # 1. Rule-based baseline
    fb_records = [run_rule_based_case(c) for c in cases]
    with (OUT_DIR / "golden_fallback_runs.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(fb_records[0].keys()))
        writer.writeheader()
        writer.writerows(fb_records)

    # 2. Gemini 3 passes with shared <=10 calls/min rate limiter
    limiter = SlidingWindowRateLimiter(max_calls=PACING_MAX_CALLS, window_seconds=PACING_WINDOW_S, min_gap_s=1.5)
    gemini_records: list[dict[str, Any]] = []
    api_errors_log: list[dict[str, Any]] = []
    rerun_count = 0
    excluded_count = 0

    for p_idx in range(1, PASSES + 1):
        print(f"=== Golden Pass {p_idx}/{PASSES} ===", flush=True)
        for c in cases:
            await limiter.acquire(1)
            err_capture.pop_all()
            t0 = time.perf_counter()
            res = await evaluate_with_critic(
                round_type=c["round_type"],
                question=c["question"],
                answer=c["answer"],
                code_snapshot=c.get("code_snapshot"),
                diagram_snapshot=c.get("diagram_snapshot"),
            )
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            errs = err_capture.pop_all()
            for e in errs:
                api_errors_log.append({"pass": p_idx, "case_id": c["case_id"], "attempt": 1, **e})

            eval_source = res["eval_source"]
            fallback_used = bool(res["fallback_used"])
            retried = False
            excluded = False

            if fallback_used or eval_source != "gemini":
                rerun_count += 1
                retried = True
                print(
                    f"  [Pass {p_idx}] {c['case_id']} fell back (eval_source={eval_source}); sleeping 60s and retrying once...",
                    flush=True,
                )
                await asyncio.sleep(60.0)
                await limiter.acquire(1)
                err_capture.pop_all()
                t0 = time.perf_counter()
                res = await evaluate_with_critic(
                    round_type=c["round_type"],
                    question=c["question"],
                    answer=c["answer"],
                    code_snapshot=c.get("code_snapshot"),
                    diagram_snapshot=c.get("diagram_snapshot"),
                )
                lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                errs2 = err_capture.pop_all()
                for e in errs2:
                    api_errors_log.append({"pass": p_idx, "case_id": c["case_id"], "attempt": 2, **e})
                eval_source = res["eval_source"]
                fallback_used = bool(res["fallback_used"])
                if fallback_used or eval_source != "gemini":
                    excluded = True
                    excluded_count += 1

            score = int(res["evaluation"]["score"])
            pred_band = score_to_band(score)
            rec = {
                "pass": p_idx,
                "case_id": c["case_id"],
                "round_type": c["round_type"],
                "tier": c["tier"],
                "expected_band": c["tier"],
                "score": score,
                "predicted_band": pred_band,
                "correct": (pred_band == c["tier"]) if not excluded else False,
                "eval_source": eval_source,
                "fallback_used": fallback_used,
                "json_repair_used": bool(res["json_repair_used"]),
                "latency_ms": lat_ms,
                "retried": retried,
                "excluded": excluded,
                "status": "excluded: Gemini unavailable" if excluded else "ok",
            }
            gemini_records.append(rec)
            print(
                f"  [Pass {p_idx}] {c['case_id']:<18} tier={c['tier']:<10} score={score:>3} "
                f"pred={pred_band:<10} src={eval_source} repair={rec['json_repair_used']} "
                f"lat={lat_ms:.0f}ms status={rec['status']}",
                flush=True,
            )

    # Save raw per-case Gemini runs
    with (OUT_DIR / "golden_gemini_runs.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(gemini_records[0].keys()))
        writer.writeheader()
        writer.writerows(gemini_records)

    with (OUT_DIR / "golden_gemini_runs.jsonl").open("w", encoding="utf-8") as f:
        for r in gemini_records:
            f.write(json.dumps(r) + "\n")

    # Compute per-pass summaries + mean / min-max across 3 passes
    per_pass = {}
    for p_idx in range(1, PASSES + 1):
        per_pass[str(p_idx)] = summarize_records([r for r in gemini_records if r["pass"] == p_idx])

    def _agg(vals: list[float]) -> dict[str, float]:
        return {
            "mean": round(statistics.mean(vals), 4),
            "min": round(min(vals), 4),
            "max": round(max(vals), 4),
        }

    acc_list = [per_pass[str(p)]["overall_accuracy"] for p in range(1, PASSES + 1)]
    tier_agg = {}
    for t in TIERS:
        t_accs = [per_pass[str(p)]["by_tier"][t]["accuracy"] for p in range(1, PASSES + 1) if per_pass[str(p)]["by_tier"][t]["accuracy"] is not None]
        t_scores = [per_pass[str(p)]["by_tier"][t]["mean_score"] for p in range(1, PASSES + 1) if per_pass[str(p)]["by_tier"][t]["mean_score"] is not None]
        tier_agg[t] = {
            "accuracy": _agg(t_accs) if t_accs else None,
            "mean_score": _agg(t_scores) if t_scores else None,
        }

    round_agg = {}
    for rt in ROUNDS:
        r_accs = [per_pass[str(p)]["by_round"][rt]["accuracy"] for p in range(1, PASSES + 1) if per_pass[str(p)]["by_round"][rt]["accuracy"] is not None]
        round_agg[rt] = {
            "accuracy": _agg(r_accs) if r_accs else None,
            "ordering_pass_count": sum(1 for p in range(1, PASSES + 1) if per_pass[str(p)]["ordering_per_round"][rt]["passes"]),
        }

    pooled_gemini = summarize_records(gemini_records)
    fb_summary = summarize_records(fb_records)

    # Compare Gemini vs rule-based (>25 pt diff)
    fb_by_id = {r["case_id"]: r for r in fb_records}
    gem_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in gemini_records:
        if not r["excluded"]:
            gem_by_id[r["case_id"]].append(r)

    diffs_over_25_mean = []
    diffs_over_25_any_pass = []
    for c in cases:
        cid = c["case_id"]
        fb_s = fb_by_id[cid]["score"]
        g_rows = gem_by_id.get(cid, [])
        if not g_rows:
            continue
        g_scores = [r["score"] for r in g_rows]
        g_mean = round(statistics.mean(g_scores), 2)
        if abs(g_mean - fb_s) > 25:
            diffs_over_25_mean.append(
                {
                    "case_id": cid,
                    "round_type": c["round_type"],
                    "tier": c["tier"],
                    "gemini_scores": g_scores,
                    "gemini_mean": g_mean,
                    "rule_based_score": fb_s,
                    "diff_mean_minus_rb": round(g_mean - fb_s, 2),
                }
            )
        for r in g_rows:
            if abs(r["score"] - fb_s) > 25:
                diffs_over_25_any_pass.append(
                    {
                        "pass": r["pass"],
                        "case_id": cid,
                        "tier": c["tier"],
                        "gemini_score": r["score"],
                        "rule_based_score": fb_s,
                        "diff": r["score"] - fb_s,
                    }
                )

    summary = {
        "model": gemini_service.DEFAULT_MODEL,
        "pacing": {"max_calls": PACING_MAX_CALLS, "window_seconds": PACING_WINDOW_S},
        "passes": PASSES,
        "rerun_count": rerun_count,
        "excluded_count": excluded_count,
        "api_errors_count": len(api_errors_log),
        "api_errors": api_errors_log,
        "gemini_per_pass": per_pass,
        "gemini_across_passes": {
            "overall_accuracy": _agg(acc_list),
            "by_tier": tier_agg,
            "by_round": round_agg,
        },
        "gemini_pooled_3_passes": pooled_gemini,
        "rule_based": fb_summary,
        "diffs_over_25_by_case_mean": diffs_over_25_mean,
        "diffs_over_25_by_pass": diffs_over_25_any_pass,
    }

    (OUT_DIR / "golden_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== GOLDEN SUMMARY ===", flush=True)
    print(f"Gemini overall accuracy (mean [min-max]): {summary['gemini_across_passes']['overall_accuracy']}", flush=True)
    print(f"Rule-based overall accuracy: {fb_summary['overall_accuracy']}", flush=True)
    print(f"Reruns={rerun_count}, Excluded={excluded_count}, API error log lines={len(api_errors_log)}", flush=True)
    print(f"Cases >25pt diff (by 3-pass mean): {len(diffs_over_25_mean)}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())

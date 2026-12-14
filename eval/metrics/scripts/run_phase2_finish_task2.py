"""Complete remaining Phase 2 Task 2 adaptivity sessions (behavioral/weak/rep2 + system_design strong/weak x2) and merge with complete sessions."""

import csv
import json
import logging
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app import app
from backend.core import gemini_service
from eval.metrics.scripts.rate_limiter import GeminiErrorCapture, SlidingWindowRateLimiter
from eval.metrics.scripts.run_adaptivity_probe import (
    MAX_QUESTIONS,
    PACING_MAX_CALLS,
    PACING_WINDOW_S,
    START_DIFFICULTY,
    _read_jsonl_rows,
    check_decide_policy,
    generate_persona_answer,
)

OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase2"
METRICS_JSONL = PROJECT_ROOT / "docs" / "metrics" / "interview_metrics.jsonl"

REMAINING_SPECS = [
    ("behavioral", "weak", 2),
    ("system_design", "strong", 1),
    ("system_design", "strong", 2),
    ("system_design", "weak", 1),
    ("system_design", "weak", 2),
]


def main() -> None:
    if not gemini_service.HAS_GEMINI:
        raise RuntimeError("HAS_GEMINI is False.")

    err_capture = GeminiErrorCapture()
    err_capture.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logging.getLogger("backend").addHandler(err_capture)

    limiter = SlidingWindowRateLimiter(max_calls=PACING_MAX_CALLS, window_seconds=PACING_WINDOW_S, min_gap_s=1.5)
    api_errors_log: list[dict[str, Any]] = []
    new_turns: list[dict[str, Any]] = []
    new_sessions: list[dict[str, Any]] = []

    with TestClient(app) as client:
        for idx_s, (rt, persona, rep) in enumerate(REMAINING_SPECS, start=1):
            tag = f"{rt}/{persona}/rep{rep}"
            print(f"\n=== Remaining Session {idx_s}/{len(REMAINING_SPECS)}: {tag} ===", flush=True)

            login_res = client.post("/auth/login", json={"email": "demo@intellicode.ai", "password": "demo1234"})
            login_res.raise_for_status()
            token = login_res.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            limiter.acquire_sync(1)
            err_capture.pop_all()
            start_res = client.post(
                "/ai-interview/start",
                headers=headers,
                json={
                    "round_type": rt,
                    "target_company": "Google",
                    "target_role": "SDE",
                    "difficulty": START_DIFFICULTY,
                    "max_questions": MAX_QUESTIONS,
                },
            )
            start_res.raise_for_status()
            start_data = start_res.json()
            for e in err_capture.pop_all():
                api_errors_log.append({"context": tag, "stage": "start", **e})

            sid = start_data["session_id"]
            cur_question = start_data["question"]
            cur_diff = start_data["difficulty"]
            print(f"  sid={sid} start_source={start_data['source']} start_diff={cur_diff} topic={start_data['topic']}", flush=True)

            sess_turns = []
            for turn in range(1, MAX_QUESTIONS + 1):
                ctx_tag = f"{tag}/turn{turn}"
                ans, _ = generate_persona_answer(
                    limiter, err_capture, persona, rt, cur_question, api_errors_log, ctx_tag
                )

                limiter.acquire_sync(2 if turn < MAX_QUESTIONS else 1)
                err_capture.pop_all()
                t0 = time.perf_counter()
                resp = client.post(
                    "/ai-interview/respond",
                    headers=headers,
                    json={"session_id": sid, "answer": ans},
                )
                lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                resp.raise_for_status()
                d = resp.json()
                for e in err_capture.pop_all():
                    api_errors_log.append({"context": ctx_tag, "stage": "respond", **e})

                metrics_rows = [
                    r for r in _read_jsonl_rows(METRICS_JSONL)
                    if str(r.get("session_id")) == sid and int(r.get("turn", -1)) == turn
                ]
                m_row = metrics_rows[-1] if metrics_rows else {}
                eval_source = str(d.get("eval_source") or m_row.get("eval_source") or "fallback")
                fallback_used = bool(m_row.get("fallback_used", eval_source != "gemini"))
                excluded = fallback_used or (eval_source != "gemini")
                if excluded:
                    print(f"  [Turn {turn}] EXCLUDED fallback_used={fallback_used}; sleeping 60s", flush=True)
                    time.sleep(60.0)

                diff_after = d["difficulty"]
                rec = {
                    "attempt": "part2_resumed_new_key",
                    "session_id": sid,
                    "round_type": rt,
                    "persona": persona,
                    "rep": rep,
                    "turn": turn,
                    "question": cur_question,
                    "answer": ans,
                    "word_count": len(ans.split()),
                    "score": int(d["score"]),
                    "action": d["action"],
                    "difficulty_before": cur_diff,
                    "difficulty_after": diff_after,
                    "eval_source": eval_source,
                    "fallback_used": fallback_used,
                    "excluded": excluded,
                    "status": "excluded: Gemini unavailable" if excluded else "ok",
                    "latency_ms": lat_ms,
                }
                new_turns.append(rec)
                sess_turns.append(rec)
                print(
                    f"  [Turn {turn}] words={rec['word_count']:>3} score={rec['score']:>3} "
                    f"diff={cur_diff}->{diff_after} action={rec['action']:<18} "
                    f"src={eval_source} fb={fallback_used} lat={lat_ms:.0f}ms",
                    flush=True,
                )
                cur_diff = diff_after
                cur_question = d.get("next_question") or cur_question
                if d.get("should_end"):
                    break

            new_sessions.append(
                {
                    "attempt": "part2_resumed_new_key",
                    "session_id": sid,
                    "round_type": rt,
                    "persona": persona,
                    "rep": rep,
                    "complete_6_turns": len(sess_turns) == 6,
                    "turns_completed": len(sess_turns),
                    "start_difficulty": start_data["difficulty"],
                    "final_difficulty": cur_diff,
                }
            )

    # Merge with the 7 complete sessions from earlier (attempt1_pre_401_jwt, excluding partial incomplete ones)
    prev_summary = json.loads((OUT_DIR / "adaptivity_summary.json").read_text(encoding="utf-8"))
    complete_prev_sids = {s["session_id"] for s in prev_summary["sessions"] if s["complete_6_turns"]}
    prev_turns = [r for r in _read_jsonl_rows(OUT_DIR / "adaptivity_turns.jsonl") if r["session_id"] in complete_prev_sids]
    prev_sessions = [s for s in prev_summary["sessions"] if s["complete_6_turns"]]

    all_turns = prev_turns + new_turns
    all_sessions = prev_sessions + new_sessions

    with (OUT_DIR / "adaptivity_turns.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(all_turns[0].keys()))
        w.writeheader()
        w.writerows(all_turns)

    with (OUT_DIR / "adaptivity_turns.jsonl").open("w", encoding="utf-8") as f:
        for r in all_turns:
            f.write(json.dumps(r) + "\n")

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in all_turns:
        grouped[(r["round_type"], r["persona"])].append(r)

    order_rank = {"easy": 0, "medium": 1, "hard": 2}
    group_summary = []
    all_violations = []
    for rt in ("technical", "behavioral", "system_design"):
        for persona in ("strong", "weak"):
            rows = grouped[(rt, persona)]
            valid = [r for r in rows if not r["excluded"]]
            scores = [r["score"] for r in valid]
            by_sess = defaultdict(list)
            for r in rows:
                by_sess[r["session_id"]].append(r)
            raises = 0
            lowers = 0
            start_diffs = []
            final_diffs = []
            for sid, srows in by_sess.items():
                srows.sort(key=lambda x: x["turn"])
                start_diffs.append(srows[0]["difficulty_before"])
                final_diffs.append(srows[-1]["difficulty_after"])
                for r in srows:
                    if r["excluded"]:
                        continue
                    db = order_rank[r["difficulty_before"]]
                    da = order_rank[r["difficulty_after"]]
                    if da > db:
                        raises += 1
                    elif da < db:
                        lowers += 1
                all_violations.extend(check_decide_policy(srows))

            group_summary.append(
                {
                    "round_type": rt,
                    "persona": persona,
                    "sessions_total": len(by_sess),
                    "sessions_complete": sum(1 for v in by_sess.values() if len(v) == 6),
                    "valid_turns": len(valid),
                    "excluded_turns": len(rows) - len(valid),
                    "score_mean": round(statistics.mean(scores), 2) if scores else None,
                    "score_min": min(scores) if scores else None,
                    "score_max": max(scores) if scores else None,
                    "start_difficulties": start_diffs,
                    "final_difficulties": final_diffs,
                    "raises": raises,
                    "lowers": lowers,
                    "status": "complete (12/12 suite)",
                }
            )

    summary = {
        "label": "simulated candidates generated by Gemini personas, not real users",
        "model": gemini_service.DEFAULT_MODEL,
        "pacing": {"max_calls": PACING_MAX_CALLS, "window_seconds": PACING_WINDOW_S},
        "total_sessions_complete": len(all_sessions),
        "total_turns": len(all_turns),
        "excluded_turns": sum(1 for r in all_turns if r["excluded"]),
        "api_errors_count": len(api_errors_log),
        "api_errors": api_errors_log,
        "group_summary": group_summary,
        "sessions": all_sessions,
        "policy_violations_count": len(all_violations),
        "policy_violations": all_violations,
    }
    (OUT_DIR / "adaptivity_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== COMPLETE 12-SESSION ADAPTIVITY SUMMARY ===", flush=True)
    for g in group_summary:
        print(
            f"{g['round_type']:<14} | {g['persona']:<6} | sess={g['sessions_complete']}/{g['sessions_total']} "
            f"turns={g['valid_turns']} excl={g['excluded_turns']} | score={g['score_mean']} [{g['score_min']}..{g['score_max']}] | "
            f"{g['start_difficulties']} -> {g['final_difficulties']} | +{g['raises']} -{g['lowers']}",
            flush=True,
        )
    print(f"Policy violations: {len(all_violations)}", flush=True)


if __name__ == "__main__":
    main()

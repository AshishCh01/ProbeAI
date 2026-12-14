"""Phase 2 Task 2: Adaptivity probe with Gemini-simulated strong/weak candidate personas."""

import asyncio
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

OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase2"
METRICS_JSONL = PROJECT_ROOT / "docs" / "metrics" / "interview_metrics.jsonl"

ROUND_TYPES = ("technical", "behavioral", "system_design")
PERSONAS = ("strong", "weak")
REPETITIONS = 2
MAX_QUESTIONS = 6
START_DIFFICULTY = "medium"
PACING_MAX_CALLS = 10
PACING_WINDOW_S = 62.0

PERSONA_PROMPTS = {
    "strong": (
        "You are role-playing as an experienced software engineering candidate in a mock interview. "
        "Write a clear, structured, technical answer to the interviewer's question. "
        "Include time/space complexity, edge cases, and architectural trade-offs where relevant (or concrete STAR Situation/Task/Action/Result with metrics for behavioral questions). "
        "Keep your answer between 80 and 120 words. Plain prose only, no markdown headings."
    ),
    "weak": (
        "You are role-playing as an unprepared candidate in a mock interview. "
        "Write a vague, shallow, partly wrong answer to the interviewer's question without concrete details, metrics, complexity, or trade-offs. "
        "Keep your answer to about 20 words (15 to 25 words). Plain prose only."
    ),
}


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return rows


def generate_persona_answer(
    limiter: SlidingWindowRateLimiter,
    err_capture: GeminiErrorCapture,
    persona: str,
    round_type: str,
    question: str,
    api_errors_log: list[dict[str, Any]],
    ctx_tag: str,
) -> tuple[str, list[dict[str, Any]]]:
    prompt = f"Interview round: {round_type}\nInterviewer question: {question}\n\nYour answer:"
    sys_inst = PERSONA_PROMPTS[persona]
    for attempt in (1, 2):
        limiter.acquire_sync(1)
        err_capture.pop_all()
        try:
            ans = asyncio.run(gemini_service.generate_text_response(prompt, system_instruction=sys_inst))
            errs = err_capture.pop_all()
            for e in errs:
                api_errors_log.append({"context": ctx_tag, "stage": "persona_answer", "attempt": attempt, **e})
            if ans and ans.strip():
                return ans.strip(), errs
        except Exception as exc:
            errs = err_capture.pop_all()
            for e in errs:
                api_errors_log.append({"context": ctx_tag, "stage": "persona_answer", "attempt": attempt, **e})
            api_errors_log.append({"context": ctx_tag, "stage": "persona_answer", "attempt": attempt, "message": str(exc)})
            if attempt == 1:
                print(f"  [Persona error on {ctx_tag}] sleeping 60s before retry: {exc}", flush=True)
                time.sleep(60.0)
    raise RuntimeError(f"Failed to generate persona answer for {ctx_tag}")


def check_decide_policy(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Verify decide node raises only after 2 consecutive >=70 and lowers only after 2 consecutive <40."""
    violations: list[dict[str, Any]] = []
    order = {"easy": 0, "medium": 1, "hard": 2}
    good_streak = 0
    weak_streak = 0

    for t in sorted(turns, key=lambda x: x["turn"]):
        score = int(t["score"])
        db = t["difficulty_before"]
        da = t["difficulty_after"]
        action = t["action"]

        if score >= 70:
            good_streak += 1
            weak_streak = 0
        elif score < 40:
            weak_streak += 1
            good_streak = 0
        else:
            good_streak = 0
            weak_streak = 0

        delta = order.get(da, 1) - order.get(db, 1)

        if delta > 0 and good_streak < 2:
            violations.append({"session_id": t["session_id"], "turn": t["turn"], "reason": f"Raised {db}->{da} with good_streak={good_streak} (score={score})"})
        if delta < 0 and weak_streak < 2:
            violations.append({"session_id": t["session_id"], "turn": t["turn"], "reason": f"Lowered {db}->{da} with weak_streak={weak_streak} (score={score})"})

        # Check expected raise/lower wasn't missed on non-finish turns (when not already at hard/easy cap)
        if action != "finish":
            if good_streak >= 2 and db != "hard" and delta <= 0:
                violations.append({"session_id": t["session_id"], "turn": t["turn"], "reason": f"Missed raise from {db} after good_streak={good_streak}"})
            if weak_streak >= 2 and db != "easy" and delta >= 0:
                violations.append({"session_id": t["session_id"], "turn": t["turn"], "reason": f"Missed lower from {db} after weak_streak={weak_streak}"})

        # Streak resets in decide() on threshold trigger or topic switch
        if good_streak >= 2 or weak_streak >= 2 or action == "switch_topic":
            good_streak = 0
            weak_streak = 0

    return violations


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not gemini_service.HAS_GEMINI:
        raise RuntimeError("HAS_GEMINI is False; Task 2 requires Gemini enabled.")

    err_capture = GeminiErrorCapture()
    err_capture.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logging.getLogger("backend").addHandler(err_capture)

    limiter = SlidingWindowRateLimiter(max_calls=PACING_MAX_CALLS, window_seconds=PACING_WINDOW_S, min_gap_s=1.5)
    t_start = datetime.now(timezone.utc).isoformat()
    t_start_dt = datetime.fromisoformat(t_start)

    all_turns: list[dict[str, Any]] = []
    session_records: list[dict[str, Any]] = []
    api_errors_log: list[dict[str, Any]] = []
    excluded_turns = 0

    with TestClient(app) as client:
        turns_jsonl_path = OUT_DIR / "adaptivity_turns.jsonl"
        turns_jsonl_path.write_text("", encoding="utf-8")

        sess_counter = 0
        for rt in ROUND_TYPES:
            for persona in PERSONAS:
                for rep in range(1, REPETITIONS + 1):
                    sess_counter += 1
                    tag = f"{rt}/{persona}/rep{rep}"
                    print(f"\n=== Session {sess_counter}/12: {tag} ===", flush=True)

                    # Re-login per session to avoid 15-minute access token expiry mid-batch
                    login_res = client.post("/auth/login", json={"email": "demo@intellicode.ai", "password": "demo1234"})
                    login_res.raise_for_status()
                    token = login_res.json()["access_token"]
                    headers = {"Authorization": f"Bearer {token}"}

                    limiter.acquire_sync(1)  # ask_opening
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

                        # Turn 1..5: critic + next_question (2 calls); Turn 6: critic only (1 call)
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

                        # Look up exact fallback_used from MetricsLogger JSONL
                        metrics_rows = [
                            r for r in _read_jsonl_rows(METRICS_JSONL)
                            if str(r.get("session_id")) == sid and int(r.get("turn", -1)) == turn
                        ]
                        m_row = metrics_rows[-1] if metrics_rows else {}
                        eval_source = str(d.get("eval_source") or m_row.get("eval_source") or "fallback")
                        fallback_used = bool(m_row.get("fallback_used", eval_source != "gemini"))
                        excluded = fallback_used or (eval_source != "gemini")

                        if excluded:
                            excluded_turns += 1
                            print(
                                f"  [Turn {turn}] EXCLUDED fallback_used={fallback_used} eval_source={eval_source}; sleeping 60s",
                                flush=True,
                            )
                            time.sleep(60.0)

                        diff_after = d["difficulty"]
                        rec = {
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
                            "streak_good": (d.get("streak") or {}).get("good"),
                            "streak_weak": (d.get("streak") or {}).get("weak"),
                            "eval_source": eval_source,
                            "fallback_used": fallback_used,
                            "question_source": d.get("source"),
                            "excluded": excluded,
                            "status": "excluded: Gemini unavailable" if excluded else "ok",
                            "latency_ms": lat_ms,
                            "should_end": bool(d.get("should_end")),
                        }
                        all_turns.append(rec)
                        sess_turns.append(rec)
                        with turns_jsonl_path.open("a", encoding="utf-8") as tf:
                            tf.write(json.dumps(rec) + "\n")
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

                    session_records.append(
                        {
                            "session_id": sid,
                            "round_type": rt,
                            "persona": persona,
                            "rep": rep,
                            "start_difficulty": start_data["difficulty"],
                            "final_difficulty": cur_diff,
                            "turns_logged": len(sess_turns),
                            "excluded_turns": sum(1 for x in sess_turns if x["excluded"]),
                        }
                    )

    t_end = datetime.now(timezone.utc).isoformat()

    # Save turn-level CSV & JSONL
    csv_fields = list(all_turns[0].keys())
    with (OUT_DIR / "adaptivity_turns.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields)
        w.writeheader()
        w.writerows(all_turns)

    with (OUT_DIR / "adaptivity_turns.jsonl").open("w", encoding="utf-8") as f:
        for r in all_turns:
            f.write(json.dumps(r) + "\n")

    # Aggregate per round x persona (excluding fallback turns) and policy check
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in all_turns:
        grouped[(r["round_type"], r["persona"])].append(r)

    group_summary = []
    order_rank = {"easy": 0, "medium": 1, "hard": 2}
    all_violations = []

    for rt in ROUND_TYPES:
        for persona in PERSONAS:
            rows = grouped[(rt, persona)]
            valid_rows = [r for r in rows if not r["excluded"]]
            scores = [r["score"] for r in valid_rows]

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
                    d_before = order_rank.get(r["difficulty_before"], 1)
                    d_after = order_rank.get(r["difficulty_after"], 1)
                    if d_after > d_before:
                        raises += 1
                    elif d_after < d_before:
                        lowers += 1
                all_violations.extend(check_decide_policy(srows))

            group_summary.append(
                {
                    "round_type": rt,
                    "persona": persona,
                    "sessions": len(by_sess),
                    "valid_turns": len(valid_rows),
                    "excluded_turns": len(rows) - len(valid_rows),
                    "score_mean": round(statistics.mean(scores), 2) if scores else None,
                    "score_min": min(scores) if scores else None,
                    "score_max": max(scores) if scores else None,
                    "start_difficulties": start_diffs,
                    "final_difficulties": final_diffs,
                    "raises": raises,
                    "lowers": lowers,
                }
            )

    summary = {
        "label": "simulated candidates generated by Gemini personas, not real users",
        "model": gemini_service.DEFAULT_MODEL,
        "pacing": {"max_calls": PACING_MAX_CALLS, "window_seconds": PACING_WINDOW_S},
        "t_start": t_start,
        "t_end": t_end,
        "total_sessions": len(session_records),
        "total_turns": len(all_turns),
        "excluded_turns": excluded_turns,
        "api_errors_count": len(api_errors_log),
        "api_errors": api_errors_log,
        "group_summary": group_summary,
        "sessions": session_records,
        "policy_violations_count": len(all_violations),
        "policy_violations": all_violations,
    }
    (OUT_DIR / "adaptivity_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("\n=== ADAPTIVITY PROBE SUMMARY (simulated Gemini personas, not real users) ===", flush=True)
    for g in group_summary:
        print(
            f"{g['round_type']:<14} | {g['persona']:<6} | valid={g['valid_turns']:>2} excl={g['excluded_turns']} | "
            f"score={g['score_mean']} [{g['score_min']}..{g['score_max']}] | "
            f"start={g['start_difficulties']} -> final={g['final_difficulties']} | "
            f"raises={g['raises']} lowers={g['lowers']}",
            flush=True,
        )
    print(f"Policy violations: {len(all_violations)}", flush=True)


if __name__ == "__main__":
    main()

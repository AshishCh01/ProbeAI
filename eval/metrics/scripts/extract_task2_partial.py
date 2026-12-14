"""Reconstruct clean adaptivity_turns.csv/.jsonl and adaptivity_summary.json from completed Task 2 sessions."""

import asyncio
import certifi
import csv
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.config import get_settings
from eval.metrics.scripts.run_adaptivity_probe import check_decide_policy

OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase2"
METRICS_JSONL = PROJECT_ROOT / "docs" / "metrics" / "interview_metrics.jsonl"


def parse_raw_sessions(raw_path: Path, attempt_label: str) -> list[dict[str, Any]]:
    raw_bytes = raw_path.read_bytes()
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw_bytes.decode("utf-16", errors="replace")
    else:
        text = raw_bytes.decode("utf-8", errors="replace")
    sessions: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        m_hdr = re.match(r"^=== Session (\d+)/12: (\w+)/(\w+)/rep(\d+) ===$", line.strip())
        if m_hdr:
            if cur:
                sessions.append(cur)
            cur = {
                "attempt": attempt_label,
                "round_type": m_hdr.group(2),
                "persona": m_hdr.group(3),
                "rep": int(m_hdr.group(4)),
                "turns": [],
            }
            continue
        if cur is None:
            continue
        m_sid = re.match(r"^\s*sid=(\S+)\s+start_source=(\S+)\s+start_diff=(\S+)\s+topic=(.+)$", line)
        if m_sid:
            cur["session_id"] = m_sid.group(1)
            cur["start_source"] = m_sid.group(2)
            cur["start_diff"] = m_sid.group(3)
            cur["start_topic"] = m_sid.group(4)
            continue
        m_turn = re.match(
            r"^\s*\[Turn (\d+)\]\s+words=\s*(\d+)\s+score=\s*(\d+)\s+diff=(\w+)->(\w+)\s+action=(\S+)\s+src=(\S+)\s+fb=(\S+)\s+lat=([\d.]+)ms",
            line,
        )
        if m_turn:
            cur["turns"].append(
                {
                    "turn": int(m_turn.group(1)),
                    "word_count": int(m_turn.group(2)),
                    "score": int(m_turn.group(3)),
                    "difficulty_before": m_turn.group(4),
                    "difficulty_after": m_turn.group(5),
                    "action": m_turn.group(6),
                    "eval_source": m_turn.group(7),
                    "fallback_used": m_turn.group(8) == "True",
                    "latency_ms": float(m_turn.group(9)),
                }
            )
    if cur:
        sessions.append(cur)
    return sessions


async def fetch_session_qa(sids: list[str]) -> dict[str, list[dict[str, str]]]:
    s = get_settings()
    db_name = s.MONGODB_URI.split("/")[-1].split("?")[0] or "aicareercoach"
    client = AsyncIOMotorClient(s.MONGODB_URI, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=10000)
    try:
        db = client[db_name]
        msgs = await db["ai_interview_messages"].find({"session_id": {"$in": sids}}).sort("created_at", 1).to_list(length=5000)
        by_sid: dict[str, list[dict[str, str]]] = defaultdict(list)
        last_q: dict[str, str] = {}
        for m in msgs:
            sid = str(m["session_id"])
            role = m.get("role")
            content = (m.get("content") or "").strip()
            if role == "interviewer":
                last_q[sid] = content
            elif role == "candidate":
                by_sid[sid].append({"question": last_q.get(sid, ""), "answer": content})
        return by_sid
    finally:
        client.close()


async def main() -> None:
    s1 = parse_raw_sessions(OUT_DIR / "task2_attempt1_401_raw.txt", "attempt1_pre_401_jwt")
    s2 = parse_raw_sessions(OUT_DIR / "task2_adaptivity_raw.txt", "attempt2_pre_500_rpd")
    all_sessions = [s for s in (s1 + s2) if s.get("session_id") and s.get("turns")]

    sids = [s["session_id"] for s in all_sessions]
    qa_map = await fetch_session_qa(sids)

    all_turns: list[dict[str, Any]] = []
    session_records: list[dict[str, Any]] = []
    for s in all_sessions:
        sid = s["session_id"]
        qa_list = qa_map.get(sid, [])
        for idx, t in enumerate(s["turns"]):
            qa = qa_list[idx] if idx < len(qa_list) else {"question": "", "answer": ""}
            excluded = bool(t["fallback_used"] or t["eval_source"] != "gemini")
            all_turns.append(
                {
                    "attempt": s["attempt"],
                    "session_id": sid,
                    "round_type": s["round_type"],
                    "persona": s["persona"],
                    "rep": s["rep"],
                    "turn": t["turn"],
                    "question": qa["question"],
                    "answer": qa["answer"],
                    "word_count": t["word_count"],
                    "score": t["score"],
                    "action": t["action"],
                    "difficulty_before": t["difficulty_before"],
                    "difficulty_after": t["difficulty_after"],
                    "eval_source": t["eval_source"],
                    "fallback_used": t["fallback_used"],
                    "excluded": excluded,
                    "status": "excluded: Gemini unavailable" if excluded else "ok",
                    "latency_ms": t["latency_ms"],
                }
            )
        session_records.append(
            {
                "attempt": s["attempt"],
                "session_id": sid,
                "round_type": s["round_type"],
                "persona": s["persona"],
                "rep": s["rep"],
                "complete_6_turns": len(s["turns"]) == 6,
                "turns_completed": len(s["turns"]),
                "start_difficulty": s["start_diff"],
                "final_difficulty": s["turns"][-1]["difficulty_after"],
            }
        )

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
            rows = grouped.get((rt, persona), [])
            if not rows:
                group_summary.append(
                    {
                        "round_type": rt,
                        "persona": persona,
                        "sessions_total": 0,
                        "sessions_complete": 0,
                        "valid_turns": 0,
                        "status": "not measured (daily 500 RPD quota exhausted)",
                    }
                )
                continue
            valid = [r for r in rows if not r["excluded"]]
            scores = [r["score"] for r in valid]
            by_sess = defaultdict(list)
            for r in rows:
                by_sess[r["session_id"]].append(r)
            raises = 0
            lowers = 0
            complete_count = 0
            start_diffs = []
            final_diffs = []
            for sid, srows in by_sess.items():
                srows.sort(key=lambda x: x["turn"])
                if len(srows) == 6:
                    complete_count += 1
                start_diffs.append(srows[0]["difficulty_before"])
                final_diffs.append(srows[-1]["difficulty_after"])
                for r in srows:
                    d_before = order_rank[r["difficulty_before"]]
                    d_after = order_rank[r["difficulty_after"]]
                    if d_after > d_before:
                        raises += 1
                    elif d_after < d_before:
                        lowers += 1
                all_violations.extend(check_decide_policy(srows))

            group_summary.append(
                {
                    "round_type": rt,
                    "persona": persona,
                    "sessions_total": len(by_sess),
                    "sessions_complete": complete_count,
                    "valid_turns": len(valid),
                    "excluded_turns": len(rows) - len(valid),
                    "score_mean": round(statistics.mean(scores), 2) if scores else None,
                    "score_min": min(scores) if scores else None,
                    "score_max": max(scores) if scores else None,
                    "start_difficulties": start_diffs,
                    "final_difficulties": final_diffs,
                    "raises": raises,
                    "lowers": lowers,
                    "status": "ok" if complete_count == 2 else "partial (interrupted by JWT expiry / 500 RPD quota)",
                }
            )

    summary = {
        "label": "simulated candidates generated by Gemini personas, not real users",
        "total_sessions_started": len(session_records),
        "complete_sessions": sum(1 for s in session_records if s["complete_6_turns"]),
        "total_turns_completed": len(all_turns),
        "excluded_turns": sum(1 for r in all_turns if r["excluded"]),
        "group_summary": group_summary,
        "sessions": session_records,
        "policy_violations_count": len(all_violations),
        "policy_violations": all_violations,
    }
    (OUT_DIR / "adaptivity_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(main())

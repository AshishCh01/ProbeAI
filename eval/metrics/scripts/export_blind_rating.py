"""Phase 2 Task 3: Export blind human-rating sheet (rating_sheet.csv) and hidden key (rating_key.csv) from MongoDB."""

import asyncio
import certifi
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.config import get_settings
from scripts.e2e_interview_run import MIXED_ANSWERS

METRICS_JSONL = PROJECT_ROOT / "docs" / "metrics" / "interview_metrics.jsonl"
OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase2"
TARGET_TOTAL = 30


def score_to_band(score: float) -> str:
    if score < 45:
        return "weak"
    if score < 70:
        return "borderline"
    return "strong"


async def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    s = get_settings()
    db_name = s.MONGODB_URI.split("/")[-1].split("?")[0] or "aicareercoach"
    client = AsyncIOMotorClient(s.MONGODB_URI, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=10000)

    try:
        db = client[db_name]

        # Exclude all session_ids logged in docs/metrics/interview_metrics.jsonl (pytest, e2e, Phase 1, Phase 2)
        excluded_sids: set[str] = set()
        if METRICS_JSONL.exists():
            for line in METRICS_JSONL.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        excluded_sids.add(str(json.loads(line).get("session_id")))
                    except Exception:
                        pass

        # Also exclude any session containing canned MIXED_ANSWERS from scripts/e2e_interview_run.py
        canned_texts = {a.strip() for a in MIXED_ANSWERS}
        all_msgs = await db["ai_interview_messages"].find({}).sort("created_at", 1).to_list(length=20000)
        for m in all_msgs:
            if m.get("role") == "candidate" and (m.get("content") or "").strip() in canned_texts:
                excluded_sids.add(str(m.get("session_id")))

        sess_docs = await db["ai_interview_sessions"].find({}, {"_id": 1, "round_type": 1}).to_list(length=5000)
        sess_round = {str(d["_id"]): str(d.get("round_type") or "unknown") for d in sess_docs}

        # Group messages per session chronologically to pair each candidate answer with the preceding interviewer question
        by_sess: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for m in all_msgs:
            by_sess[str(m.get("session_id"))].append(m)

        candidates_by_round: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for sid, smgs in by_sess.items():
            if sid in excluded_sids:
                continue
            last_question = ""
            for m in smgs:
                role = m.get("role")
                content = (m.get("content") or "").strip()
                if role == "interviewer":
                    last_question = content
                elif role == "candidate" and content:
                    rt = sess_round.get(sid, "unknown")
                    candidates_by_round[rt].append(
                        {
                            "message_id": str(m["_id"]),
                            "session_id": sid,
                            "round_type": rt,
                            "question": last_question,
                            "answer": content,
                            "model_score": m.get("score"),
                        }
                    )

        # Round-robin sample up to TARGET_TOTAL as evenly as possible across round types
        selected: list[dict[str, Any]] = []
        round_queues = {rt: list(items) for rt, items in sorted(candidates_by_round.items())}
        while len(selected) < TARGET_TOTAL and any(round_queues.values()):
            for rt in sorted(round_queues.keys()):
                if round_queues[rt] and len(selected) < TARGET_TOTAL:
                    selected.append(round_queues[rt].pop(0))

        sheet_path = OUT_DIR / "rating_sheet.csv"
        key_path = OUT_DIR / "rating_key.csv"

        with sheet_path.open("w", encoding="utf-8", newline="") as sf, key_path.open("w", encoding="utf-8", newline="") as kf:
            sw = csv.DictWriter(sf, fieldnames=["id", "round_type", "question", "answer", "human_score"])
            kw = csv.DictWriter(kf, fieldnames=["id", "message_id", "session_id", "round_type", "model_score", "band"])
            sw.writeheader()
            kw.writeheader()

            for idx, item in enumerate(selected, start=1):
                rid = f"R{idx:02d}"
                sw.writerow(
                    {
                        "id": rid,
                        "round_type": item["round_type"],
                        "question": item["question"],
                        "answer": item["answer"],
                        "human_score": "",
                    }
                )
                ms = item["model_score"]
                kw.writerow(
                    {
                        "id": rid,
                        "message_id": item["message_id"],
                        "session_id": item["session_id"],
                        "round_type": item["round_type"],
                        "model_score": ms,
                        "band": score_to_band(float(ms)) if ms is not None else "",
                    }
                )

        counts = dict(Counter(item["round_type"] for item in selected))
        meta = {
            "excluded_session_ids_count": len(excluded_sids),
            "available_by_round": {rt: len(items) for rt, items in sorted(candidates_by_round.items())},
            "exported_total": len(selected),
            "exported_by_round": counts,
        }
        (OUT_DIR / "rating_export_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(f"Exported {len(selected)} blind rating items to {sheet_path}")
        print("Counts by round_type:", counts)
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())

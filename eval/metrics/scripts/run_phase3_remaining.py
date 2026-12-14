"""Run remaining Phase 3 benchmarks (Task 3+5 sessions, Task 4 double-submit, Task 2 POST /start)."""

import asyncio
import certifi
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
from motor.motor_asyncio import AsyncIOMotorClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.config import get_settings
from eval.metrics.scripts.phase3_common import (
    BASE_URL,
    PHASE3_DIR,
    TEST_USER_EMAIL,
    TokenManager,
    get_process_tree_pids,
    start_uvicorn_server,
    stop_uvicorn_server,
    wait_for_server_ready,
)
from eval.metrics.scripts.run_phase3_all import (
    run_concurrent_sessions,
    run_double_submit_task4,
    run_rest_endpoint_load,
)


async def fetch_all_loadtest_sessions() -> list[dict[str, str]]:
    s = get_settings()
    db_name = s.MONGODB_URI.split("/")[-1].split("?")[0] or "aicareercoach"
    c = AsyncIOMotorClient(s.MONGODB_URI, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=10000)
    try:
        db = c[db_name]
        u = await db["users"].find_one({"email": TEST_USER_EMAIL}, {"_id": 1})
        if not u:
            return []
        uid = str(u["_id"])
        docs = await db["ai_interview_sessions"].find(
            {"user_id": uid},
            {"_id": 1, "round_type": 1, "status": 1, "created_at": 1},
        ).sort("created_at", 1).to_list(length=10000)
        return [
            {
                "session_id": str(d["_id"]),
                "round_type": str(d.get("round_type", "")),
                "status": str(d.get("status", "")),
                "created_at": d["created_at"].isoformat() if d.get("created_at") else "",
            }
            for d in docs
        ]
    finally:
        c.close()


async def main() -> None:
    PHASE3_DIR.mkdir(parents=True, exist_ok=True)
    uvicorn_log = PHASE3_DIR / "uvicorn_server_part2.log"
    created_sids: list[dict[str, str]] = []

    print("Starting uvicorn (1 worker, 127.0.0.1:8011, Gemini disabled)...", flush=True)
    proc = start_uvicorn_server(uvicorn_log)
    try:
        await wait_for_server_ready(90.0)
        if proc.poll() is not None:
            raise RuntimeError(f"uvicorn exited early with code {proc.returncode}")
        tm = TokenManager()
        token = await tm.ensure_token()

        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30.0, trust_env=False) as c:
            cap = (await c.get(f"{BASE_URL}/ai-interview/capabilities")).json()
        print(f"Preflight capabilities={cap}, uvicorn_tree_pids={get_process_tree_pids(proc.pid)}", flush=True)
        assert cap.get("live_voice_available") is False, f"Expected Gemini disabled, got {cap}"

        t_start = datetime.now(timezone.utc).isoformat()

        # Task 3 + Task 5: Concurrent interview sessions + 1s CPU/RAM sampling
        print("\n=== TASK 3 & 5: CONCURRENT SESSIONS + RESOURCE USE ===", flush=True)
        rest_sessions = await run_concurrent_sessions(tm, proc.pid, "rest", (10, 25, 50), created_sids)
        await asyncio.sleep(5.0)
        ws_sessions = await run_concurrent_sessions(tm, proc.pid, "ws", (10, 25), created_sids)
        task3_results = {"rest": rest_sessions, "ws": ws_sessions}
        (PHASE3_DIR / "task3_sessions.json").write_text(json.dumps(task3_results, indent=2), encoding="utf-8")

        await asyncio.sleep(5.0)

        # Task 4: Double-submit protection (3 runs x 50 sessions)
        print("\n=== TASK 4: DOUBLE-SUBMIT PROTECTION ===", flush=True)
        task4_results = await run_double_submit_task4(tm, created_sids)
        (PHASE3_DIR / "task4_double_submit.json").write_text(json.dumps(task4_results, indent=2), encoding="utf-8")

        await asyncio.sleep(5.0)

        # Task 2 (Write): POST /ai-interview/start (n=100, warmup=10, conc=10, 50, 100; stops if >5% error)
        print("\n=== TASK 2 (WRITE): POST /ai-interview/start ===", flush=True)
        get_results = json.loads((PHASE3_DIR / "task2_get_saved.json").read_text(encoding="utf-8"))
        start_results = await run_rest_endpoint_load(
            tm, "POST", "/ai-interview/start", 100, 10, (10, 50, 100), created_sids, "t2_ai_start"
        )
        all_task2 = get_results + start_results
        (PHASE3_DIR / "task2_rest_load.json").write_text(json.dumps(all_task2, indent=2), encoding="utf-8")

        t_end = datetime.now(timezone.utc).isoformat()

        # Fetch complete list of all sessions owned by loadtest_phase3@example.com from MongoDB
        db_sessions = await fetch_all_loadtest_sessions()
        (PHASE3_DIR / "created_sessions.json").write_text(
            json.dumps(
                {
                    "test_user_email": TEST_USER_EMAIL,
                    "total_sessions_in_db": len(db_sessions),
                    "part2_tracked_sessions": len(created_sids),
                    "db_sessions": db_sessions,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        summary = {
            "t_start": t_start,
            "t_end": t_end,
            "test_user_email": TEST_USER_EMAIL,
            "total_sessions_in_db": len(db_sessions),
            "preflight_capabilities": cap,
            "task2_rest_load": all_task2,
            "task3_sessions": task3_results,
            "task4_double_submit": task4_results,
        }
        (PHASE3_DIR / "phase3_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"\nPhase 3 completed! Total DB sessions for {TEST_USER_EMAIL}: {len(db_sessions)}", flush=True)
    finally:
        stop_uvicorn_server(proc)
        print("Stopped uvicorn server.", flush=True)


if __name__ == "__main__":
    asyncio.run(main())

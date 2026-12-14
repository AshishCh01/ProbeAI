"""Phase 3 benchmark suite against a live single-worker uvicorn server (Gemini disabled)."""

import asyncio
import certifi
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import websockets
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
    WS_BASE_URL,
    WindowsProcessSampler,
    median_and_range,
    quantile_linear,
    start_uvicorn_server,
    stop_uvicorn_server,
    wait_for_server_ready,
)
from scripts.e2e_interview_run import MIXED_ANSWERS

RUNS_PER_CASE = 3


def _summarize_rest_run(latencies_ms: list[float], dur_s: float, statuses: Counter, exceptions: Counter, total_n: int) -> dict[str, Any]:
    err_count = sum(c for code, c in statuses.items() if code >= 400) + sum(exceptions.values())
    return {
        "n": total_n,
        "duration_s": round(dur_s, 3),
        "rps": round(total_n / max(1e-6, dur_s), 2),
        "p50_ms": round(quantile_linear(latencies_ms, 0.50) or 0.0, 2),
        "p95_ms": round(quantile_linear(latencies_ms, 0.95) or 0.0, 2),
        "p99_ms": round(quantile_linear(latencies_ms, 0.99) or 0.0, 2),
        "error_count": err_count,
        "error_rate": round(err_count / max(1, total_n), 4),
        "status_counts": {str(k): v for k, v in sorted(statuses.items())},
        "exceptions": dict(exceptions),
    }


async def run_rest_endpoint_load(
    tm: TokenManager,
    method: str,
    path: str,
    n_requests: int,
    warmup_n: int,
    concurrencies: tuple[int, ...],
    created_sids: list[dict[str, str]],
    tag: str,
) -> list[dict[str, Any]]:
    results_by_conc: list[dict[str, Any]] = []
    start_payload = {
        "round_type": "technical",
        "target_company": "Google",
        "target_role": "SDE",
        "difficulty": "easy",
        "max_questions": 6,
    }

    for conc in concurrencies:
        token = await tm.ensure_token()
        limits = httpx.Limits(max_connections=max(120, conc + 20), max_keepalive_connections=max(120, conc + 20))

        # Warmup (discarded)
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            limits=limits,
            timeout=30.0,
            trust_env=False,
        ) as client:
            sem = asyncio.Semaphore(conc)

            async def _warm_one() -> None:
                async with sem:
                    try:
                        if method == "GET":
                            await client.get(f"{BASE_URL}{path}")
                        else:
                            r = await client.post(f"{BASE_URL}{path}", json=start_payload)
                            if r.status_code == 200:
                                sid = r.json().get("session_id")
                                if sid:
                                    created_sids.append({"task": f"{tag}_c{conc}_warmup", "session_id": sid})
                    except Exception:
                        pass

            await asyncio.gather(*[_warm_one() for _ in range(warmup_n)])

        runs: list[dict[str, Any]] = []
        for run_idx in range(1, RUNS_PER_CASE + 1):
            token = await tm.ensure_token()
            latencies_ms: list[float] = []
            statuses: Counter = Counter()
            exceptions: Counter = Counter()
            sem = asyncio.Semaphore(conc)

            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {token}"},
                limits=limits,
                timeout=30.0,
                trust_env=False,
            ) as client:
                async def _one() -> None:
                    async with sem:
                        t0 = time.perf_counter()
                        try:
                            if method == "GET":
                                r = await client.get(f"{BASE_URL}{path}")
                            else:
                                r = await client.post(f"{BASE_URL}{path}", json=start_payload)
                                if r.status_code == 200:
                                    sid = r.json().get("session_id")
                                    if sid:
                                        created_sids.append({"task": f"{tag}_c{conc}_r{run_idx}", "session_id": sid})
                            statuses[r.status_code] += 1
                        except Exception as exc:
                            exceptions[type(exc).__name__] += 1
                        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

                t_batch = time.perf_counter()
                await asyncio.gather(*[_one() for _ in range(n_requests)])
                dur_s = time.perf_counter() - t_batch

            run_stat = _summarize_rest_run(latencies_ms, dur_s, statuses, exceptions, n_requests)
            run_stat["run"] = run_idx
            runs.append(run_stat)
            print(
                f"[Task2 {method} {path} conc={conc} run={run_idx}/3] rps={run_stat['rps']} "
                f"p50={run_stat['p50_ms']} p95={run_stat['p95_ms']} p99={run_stat['p99_ms']}ms "
                f"err={run_stat['error_rate']:.2%} statuses={run_stat['status_counts']}",
                flush=True,
            )

            if run_stat["error_rate"] > 0.05:
                await asyncio.sleep(10.0)

        med_err = statistics.median([r["error_rate"] for r in runs])
        summary = {
            "method": method,
            "path": path,
            "concurrency": conc,
            "n_requests": n_requests,
            "warmup_n": warmup_n,
            "runs": runs,
            "rps": median_and_range([r["rps"] for r in runs]),
            "p50_ms": median_and_range([r["p50_ms"] for r in runs]),
            "p95_ms": median_and_range([r["p95_ms"] for r in runs]),
            "p99_ms": median_and_range([r["p99_ms"] for r in runs]),
            "error_rate": median_and_range([r["error_rate"] for r in runs]),
            "stopped_after_this": med_err > 0.05,
        }
        results_by_conc.append(summary)
        if med_err > 0.05:
            print(f"[Task2 {method} {path}] Median error rate {med_err:.2%} > 5%; stopping concurrency ramp.", flush=True)
            break

    return results_by_conc


async def _run_single_rest_session(
    client: httpx.AsyncClient,
    created_sids: list[dict[str, str]],
    tag: str,
) -> dict[str, Any]:
    turn_latencies: list[float] = []
    errors: list[str] = []
    sources: list[str] = []
    completed_turns = 0
    sid = None
    try:
        r = await client.post(
            f"{BASE_URL}/ai-interview/start",
            json={
                "round_type": "technical",
                "target_company": "Google",
                "target_role": "SDE",
                "difficulty": "easy",
                "max_questions": 6,
            },
        )
        if r.status_code != 200:
            errors.append(f"start HTTP {r.status_code}: {r.text[:160]}")
            return {"started": False, "completed": False, "turns": 0, "turn_latencies_ms": [], "errors": errors, "sources": []}
        sid = r.json()["session_id"]
        created_sids.append({"task": tag, "session_id": sid})

        for idx, ans in enumerate(MIXED_ANSWERS, start=1):
            t0 = time.perf_counter()
            resp = await client.post(
                f"{BASE_URL}/ai-interview/respond",
                json={"session_id": sid, "answer": ans},
            )
            lat_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code != 200:
                errors.append(f"turn {idx} HTTP {resp.status_code}: {resp.text[:160]}")
                break
            d = resp.json()
            turn_latencies.append(lat_ms)
            sources.append(str(d.get("eval_source", "")))
            completed_turns += 1
            if d.get("should_end"):
                break
        return {
            "started": True,
            "completed": completed_turns == 6 and not errors,
            "turns": completed_turns,
            "turn_latencies_ms": turn_latencies,
            "errors": errors,
            "sources": sources,
        }
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
        return {
            "started": sid is not None,
            "completed": False,
            "turns": completed_turns,
            "turn_latencies_ms": turn_latencies,
            "errors": errors,
            "sources": sources,
        }


async def _run_single_ws_session(
    client: httpx.AsyncClient,
    token: str,
    created_sids: list[dict[str, str]],
    tag: str,
) -> dict[str, Any]:
    turn_latencies: list[float] = []
    errors: list[str] = []
    sources: list[str] = []
    completed_turns = 0
    sid = None
    try:
        r = await client.post(
            f"{BASE_URL}/ai-interview/start",
            json={
                "round_type": "technical",
                "target_company": "Google",
                "target_role": "SDE",
                "difficulty": "easy",
                "max_questions": 6,
            },
        )
        if r.status_code != 200:
            errors.append(f"start HTTP {r.status_code}: {r.text[:160]}")
            return {"started": False, "completed": False, "turns": 0, "turn_latencies_ms": [], "errors": errors, "sources": []}
        sid = r.json()["session_id"]
        created_sids.append({"task": tag, "session_id": sid})

        async with websockets.connect(f"{WS_BASE_URL}/ws/ai-interview/{sid}", open_timeout=30.0, close_timeout=10.0, proxy=None) as ws:
            await ws.send(json.dumps({"type": "auth", "token": token}))
            snap = json.loads(await asyncio.wait_for(ws.recv(), timeout=30.0))
            if snap.get("type") != "session_state":
                errors.append(f"unexpected ws auth reply: {snap}")
                return {"started": True, "completed": False, "turns": 0, "turn_latencies_ms": [], "errors": errors, "sources": []}

            for idx, ans in enumerate(MIXED_ANSWERS, start=1):
                t0 = time.perf_counter()
                await ws.send(json.dumps({"type": "answer", "answer": ans}))
                fb_src = ""
                done_ev = None
                while True:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=30.0))
                    etype = ev.get("type")
                    if etype == "feedback":
                        fb_src = str(ev.get("source", ""))
                    elif etype == "question_done":
                        done_ev = ev
                        break
                    elif etype == "error":
                        errors.append(f"ws turn {idx} error event: {ev}")
                        return {
                            "started": True,
                            "completed": False,
                            "turns": completed_turns,
                            "turn_latencies_ms": turn_latencies,
                            "errors": errors,
                            "sources": sources,
                        }
                lat_ms = (time.perf_counter() - t0) * 1000.0
                turn_latencies.append(lat_ms)
                sources.append(fb_src)
                completed_turns += 1
                if (done_ev or {}).get("should_end"):
                    break

        return {
            "started": True,
            "completed": completed_turns == 6 and not errors,
            "turns": completed_turns,
            "turn_latencies_ms": turn_latencies,
            "errors": errors,
            "sources": sources,
        }
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
        return {
            "started": sid is not None,
            "completed": False,
            "turns": completed_turns,
            "turn_latencies_ms": turn_latencies,
            "errors": errors,
            "sources": sources,
        }


async def run_concurrent_sessions(
    tm: TokenManager,
    uvicorn_pid: int,
    transport: str,
    n_values: tuple[int, ...],
    created_sids: list[dict[str, str]],
) -> list[dict[str, Any]]:
    summaries = []
    sampler = WindowsProcessSampler(uvicorn_pid, interval_s=1.0)

    for n_sess in n_values:
        # Warmup 1 session (discarded)
        token = await tm.ensure_token()
        limits = httpx.Limits(max_connections=max(120, n_sess * 2 + 20), max_keepalive_connections=max(120, n_sess * 2 + 20))
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, limits=limits, timeout=120.0, trust_env=False) as client:
            if transport == "rest":
                await _run_single_rest_session(client, created_sids, f"task3_{transport}_n{n_sess}_warmup")
            else:
                await _run_single_ws_session(client, token, created_sids, f"task3_{transport}_n{n_sess}_warmup")

        runs: list[dict[str, Any]] = []
        for run_idx in range(1, RUNS_PER_CASE + 1):
            token = await tm.ensure_token()
            sampler.start()
            t0 = time.perf_counter()
            async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, limits=limits, timeout=120.0, trust_env=False) as client:
                if transport == "rest":
                    sess_res = await asyncio.gather(
                        *[_run_single_rest_session(client, created_sids, f"task3_rest_n{n_sess}_r{run_idx}") for _ in range(n_sess)]
                    )
                else:
                    sess_res = await asyncio.gather(
                        *[_run_single_ws_session(client, token, created_sids, f"task3_ws_n{n_sess}_r{run_idx}") for _ in range(n_sess)]
                    )
            dur_s = time.perf_counter() - t0
            res_stats = await sampler.stop()

            started_cnt = sum(1 for r in sess_res if r["started"])
            completed_cnt = sum(1 for r in sess_res if r["completed"])
            turns_done = sum(r["turns"] for r in sess_res)
            turns_attempted = n_sess * 6
            all_lats = [lat for r in sess_res for lat in r["turn_latencies_ms"]]
            all_errs = [e for r in sess_res for e in r["errors"]]
            all_srcs = Counter(src for r in sess_res for src in r["sources"])
            err_rate = 1.0 - (turns_done / max(1, turns_attempted))

            run_stat = {
                "run": run_idx,
                "duration_s": round(dur_s, 2),
                "started_sessions": started_cnt,
                "completed_sessions": completed_cnt,
                "attempted_turns": turns_attempted,
                "completed_turns": turns_done,
                "turn_error_rate": round(err_rate, 4),
                "p50_ms": round(quantile_linear(all_lats, 0.50) or 0.0, 2),
                "p95_ms": round(quantile_linear(all_lats, 0.95) or 0.0, 2),
                "p99_ms": round(quantile_linear(all_lats, 0.99) or 0.0, 2),
                "sources": dict(all_srcs),
                "error_samples": all_errs[:10],
                "error_count": len(all_errs),
                "resource_use": res_stats,
            }
            runs.append(run_stat)
            print(
                f"[Task3 {transport.upper()} N={n_sess} run={run_idx}/3] "
                f"sess={completed_cnt}/{started_cnt} turns={turns_done}/{turns_attempted} "
                f"p50={run_stat['p50_ms']} p95={run_stat['p95_ms']} p99={run_stat['p99_ms']}ms "
                f"cpu_peak={res_stats.get('cpu_single_core_peak_pct')}% mem_peak={res_stats.get('mem_peak_mb')}MB",
                flush=True,
            )

        summaries.append(
            {
                "transport": transport,
                "n_sessions": n_sess,
                "runs": runs,
                "completed_sessions_med": median_and_range([r["completed_sessions"] for r in runs]),
                "completed_turns_med": median_and_range([r["completed_turns"] for r in runs]),
                "turn_error_rate_med": median_and_range([r["turn_error_rate"] for r in runs]),
                "p50_ms": median_and_range([r["p50_ms"] for r in runs]),
                "p95_ms": median_and_range([r["p95_ms"] for r in runs]),
                "p99_ms": median_and_range([r["p99_ms"] for r in runs]),
                "cpu_single_core_avg_pct": median_and_range([r["resource_use"]["cpu_single_core_avg_pct"] for r in runs if r["resource_use"].get("samples")]),
                "cpu_single_core_peak_pct": median_and_range([r["resource_use"]["cpu_single_core_peak_pct"] for r in runs if r["resource_use"].get("samples")]),
                "mem_avg_mb": median_and_range([r["resource_use"]["mem_avg_mb"] for r in runs if r["resource_use"].get("samples")]),
                "mem_peak_mb": median_and_range([r["resource_use"]["mem_peak_mb"] for r in runs if r["resource_use"].get("samples")]),
            }
        )

    return summaries


async def run_double_submit_task4(
    tm: TokenManager,
    created_sids: list[dict[str, str]],
) -> dict[str, Any]:
    s = get_settings()
    db_name = s.MONGODB_URI.split("/")[-1].split("?")[0] or "aicareercoach"
    mongo_client = AsyncIOMotorClient(s.MONGODB_URI, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=10000)
    db = mongo_client[db_name]

    try:
        # Warmup 1 session (discarded)
        token = await tm.ensure_token()
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=120.0, trust_env=False) as client:
            r = await client.post(
                f"{BASE_URL}/ai-interview/start",
                json={"round_type": "technical", "target_company": "Google", "target_role": "SDE", "difficulty": "easy", "max_questions": 5},
            )
            r.raise_for_status()
            wsid = r.json()["session_id"]
            created_sids.append({"task": "task4_warmup", "session_id": wsid})
            await asyncio.gather(
                *[client.post(f"{BASE_URL}/ai-interview/respond", json={"session_id": wsid, "answer": MIXED_ANSWERS[0]}) for _ in range(3)]
            )

        runs = []
        for run_idx in range(1, RUNS_PER_CASE + 1):
            token = await tm.ensure_token()
            trial_sids: list[str] = []
            status_counts: Counter = Counter()
            exceptions: Counter = Counter()

            limits = httpx.Limits(max_connections=60, max_keepalive_connections=60)
            async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, limits=limits, timeout=120.0, trust_env=False) as client:
                for trial in range(1, 51):
                    r = await client.post(
                        f"{BASE_URL}/ai-interview/start",
                        json={
                            "round_type": "technical",
                            "target_company": "Google",
                            "target_role": "SDE",
                            "difficulty": "easy",
                            "max_questions": 5,
                        },
                    )
                    r.raise_for_status()
                    sid = r.json()["session_id"]
                    trial_sids.append(sid)
                    created_sids.append({"task": f"task4_r{run_idx}", "session_id": sid})

                    async def _submit() -> None:
                        try:
                            resp = await client.post(
                                f"{BASE_URL}/ai-interview/respond",
                                json={"session_id": sid, "answer": MIXED_ANSWERS[0]},
                            )
                            status_counts[resp.status_code] += 1
                        except Exception as exc:
                            exceptions[type(exc).__name__] += 1

                    await asyncio.gather(_submit(), _submit(), _submit())

            # Read-only MongoDB verification of candidate messages per trial session
            docs = await db["ai_interview_messages"].find(
                {"session_id": {"$in": trial_sids}, "role": "candidate"},
                {"session_id": 1},
            ).to_list(length=5000)
            per_sid_counts = Counter(str(d["session_id"]) for d in docs)
            msg_hist = Counter(per_sid_counts.get(sid, 0) for sid in trial_sids)
            duplicate_turns = sum(max(0, per_sid_counts.get(sid, 0) - 1) for sid in trial_sids)
            accepted = status_counts.get(200, 0)
            rejected = sum(c for code, c in status_counts.items() if code != 200) + sum(exceptions.values())

            run_stat = {
                "run": run_idx,
                "trials": 50,
                "submissions_sent": 150,
                "accepted_http_200": accepted,
                "rejected_non_200": rejected,
                "status_counts": {str(k): v for k, v in sorted(status_counts.items())},
                "exceptions": dict(exceptions),
                "candidate_msgs_per_session_hist": {str(k): v for k, v in sorted(msg_hist.items())},
                "duplicate_turns_processed": duplicate_turns,
            }
            runs.append(run_stat)
            print(
                f"[Task4 run={run_idx}/3] accepted={accepted}/150 rejected={rejected} "
                f"statuses={run_stat['status_counts']} mongo_hist={run_stat['candidate_msgs_per_session_hist']} "
                f"dup_turns={duplicate_turns}",
                flush=True,
            )

        return {
            "runs": runs,
            "accepted_http_200": median_and_range([r["accepted_http_200"] for r in runs]),
            "rejected_non_200": median_and_range([r["rejected_non_200"] for r in runs]),
            "duplicate_turns_processed": median_and_range([r["duplicate_turns_processed"] for r in runs]),
        }
    finally:
        mongo_client.close()


async def main() -> None:
    PHASE3_DIR.mkdir(parents=True, exist_ok=True)
    uvicorn_log = PHASE3_DIR / "uvicorn_server.log"
    created_sids: list[dict[str, str]] = []

    print("Starting uvicorn (1 worker, 127.0.0.1:8000, Gemini disabled)...", flush=True)
    proc = start_uvicorn_server(uvicorn_log)
    try:
        await wait_for_server_ready(90.0)
        tm = TokenManager()
        token = await tm.ensure_token()

        # Preflight checks against running uvicorn
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=15.0, trust_env=False) as c:
            h = (await c.get(f"{BASE_URL}/health")).json()
            me = await c.get(f"{BASE_URL}/users/me")
            me.raise_for_status()
            cap = (await c.get(f"{BASE_URL}/ai-interview/capabilities")).json()
        print(f"Preflight OK: health={h}, user={me.json().get('email')}, capabilities={cap}", flush=True)

        t_start = datetime.now(timezone.utc).isoformat()

        # Task 2: REST load
        print("\n=== TASK 2: REST ENDPOINT LOAD ===", flush=True)
        task2_results = []
        for method, path, n_req, warm_n, tag in [
            ("GET", "/users/me", 1000, 50, "t2_users_me"),
            ("GET", "/ai-interview/history", 1000, 50, "t2_ai_history"),
            ("GET", "/coding/problems", 1000, 50, "t2_coding_problems"),
            ("POST", "/ai-interview/start", 200, 20, "t2_ai_start"),
        ]:
            res = await run_rest_endpoint_load(tm, method, path, n_req, warm_n, (10, 50, 100), created_sids, tag)
            task2_results.extend(res)
            (PHASE3_DIR / "task2_rest_load.json").write_text(json.dumps(task2_results, indent=2), encoding="utf-8")

        # Task 3 + Task 5: Concurrent interview sessions + CPU/RAM sampling
        print("\n=== TASK 3 & 5: CONCURRENT SESSIONS + RESOURCE USE ===", flush=True)
        rest_sessions = await run_concurrent_sessions(tm, proc.pid, "rest", (10, 25, 50), created_sids)
        ws_sessions = await run_concurrent_sessions(tm, proc.pid, "ws", (10, 25), created_sids)
        task3_results = {"rest": rest_sessions, "ws": ws_sessions}
        (PHASE3_DIR / "task3_sessions.json").write_text(json.dumps(task3_results, indent=2), encoding="utf-8")

        # Task 4: Double-submit protection
        print("\n=== TASK 4: DOUBLE-SUBMIT PROTECTION ===", flush=True)
        task4_results = await run_double_submit_task4(tm, created_sids)
        (PHASE3_DIR / "task4_double_submit.json").write_text(json.dumps(task4_results, indent=2), encoding="utf-8")

        t_end = datetime.now(timezone.utc).isoformat()

        # Save created sessions list
        (PHASE3_DIR / "created_sessions.json").write_text(
            json.dumps({"test_user_email": TEST_USER_EMAIL, "total_sessions": len(created_sids), "sessions": created_sids}, indent=2),
            encoding="utf-8",
        )

        summary = {
            "t_start": t_start,
            "t_end": t_end,
            "test_user_email": TEST_USER_EMAIL,
            "total_sessions_created": len(created_sids),
            "preflight_capabilities": cap,
            "task2_rest_load": task2_results,
            "task3_sessions": task3_results,
            "task4_double_submit": task4_results,
        }
        (PHASE3_DIR / "phase3_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"\nPhase 3 completed! Total created sessions: {len(created_sids)}", flush=True)
    finally:
        stop_uvicorn_server(proc)
        print("Stopped uvicorn server.", flush=True)


if __name__ == "__main__":
    asyncio.run(main())

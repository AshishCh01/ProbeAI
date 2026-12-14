"""Phase 4e (Run from an unproxied Windows PowerShell terminal):
Measure Gemini Live voice response latency over 20 active turns (4 sessions x 5 active question turns + closing turn).
Spins up a local loopback uvicorn server automatically so no separate server terminal is needed.
"""

import asyncio
import csv
import json
import math
import socket
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
import uvicorn
import websockets

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core import gemini_service
from eval.metrics.scripts.rate_limiter import SlidingWindowRateLimiter
from scripts.e2e_interview_run import MIXED_ANSWERS

OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase4"
SESSIONS_TO_RUN = 4
PACING_MAX_CALLS = 10
PACING_WINDOW_S = 62.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def quantile_linear(vals: list[float], q: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return float(s[0])
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    frac = pos - lo
    return float(s[lo] * (1.0 - frac) + s[hi] * frac)


async def _wait_server_ready(base_url: str, timeout_s: float = 20.0) -> None:
    deadline = time.perf_counter() + timeout_s
    async with httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=5.0) as client:
        while time.perf_counter() < deadline:
            try:
                r = await client.get("/docs")
                if r.status_code == 200:
                    return
            except Exception:
                pass
            await asyncio.sleep(0.25)
    raise RuntimeError(f"Local uvicorn server failed to become ready at {base_url}")


async def _drain_opening(ws: Any, max_wait_s: float = 10.0) -> None:
    """Wait for Live handshake status=listening and drain opening question audio before Turn 1."""
    saw_listening = False
    saw_audio = False
    deadline = time.perf_counter() + max_wait_s
    while time.perf_counter() < deadline:
        idle_timeout = 1.2 if saw_audio else max(0.5, deadline - time.perf_counter())
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=idle_timeout)
        except asyncio.TimeoutError:
            if saw_listening:
                return
            continue
        ev = json.loads(raw)
        et = ev.get("type")
        if et == "error":
            raise RuntimeError(f"Live handshake error: {ev}")
        if et == "status" and ev.get("status") == "listening":
            saw_listening = True
        elif et == "audio":
            saw_audio = True
        elif et == "interviewer_transcript" and ev.get("final") and saw_audio:
            return


async def run_measurement() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not gemini_service.HAS_GEMINI:
        raise RuntimeError("HAS_GEMINI is False in backend/.env")

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    ws_base = f"ws://127.0.0.1:{port}"

    config = uvicorn.Config("backend.app:app", host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    limiter = SlidingWindowRateLimiter(max_calls=PACING_MAX_CALLS, window_seconds=PACING_WINDOW_S, min_gap_s=1.5)
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    try:
        await _wait_server_ready(base_url)
        print(f"Local server ready on {base_url} (LIVE_MODEL={gemini_service.DEFAULT_LIVE_MODEL})", flush=True)

        async with httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=30.0) as http:
            for sess_idx in range(1, SESSIONS_TO_RUN + 1):
                login_r = await http.post("/auth/login", json={"email": "demo@intellicode.ai", "password": "demo1234"})
                login_r.raise_for_status()
                token = login_r.json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}

                await limiter.acquire(1)
                start_r = await http.post(
                    "/ai-interview/start",
                    headers=headers,
                    json={
                        "round_type": "technical",
                        "target_company": "Google",
                        "target_role": "SDE",
                        "difficulty": "easy",
                        "max_questions": 6,
                    },
                )
                start_r.raise_for_status()
                sid = start_r.json()["session_id"]
                print(f"\n[Session {sess_idx}/{SESSIONS_TO_RUN}] sid={sid}", flush=True)

                async with websockets.connect(f"{ws_base}/ws/ai-interview/{sid}/live", proxy=None, open_timeout=20) as ws:
                    await ws.send(json.dumps({"type": "auth", "token": token}))
                    await _drain_opening(ws)

                    for turn_idx, ans in enumerate(MIXED_ANSWERS, start=1):
                        # 2 text calls (eval + gen) + 1 Live audio turn
                        await limiter.acquire(3 if turn_idx < 6 else 2)
                        t_sent = time.perf_counter()
                        t_feedback: Optional[float] = None
                        t_qdone: Optional[float] = None
                        t_speaking: Optional[float] = None
                        t_first_audio: Optional[float] = None
                        last_audio: Optional[float] = None
                        audio_chunks = 0
                        should_end = False
                        turn_err: Optional[str] = None

                        await ws.send(json.dumps({"type": "text_answer", "text": ans}))

                        turn_deadline = time.perf_counter() + 25.0
                        while time.perf_counter() < turn_deadline:
                            wait_s = 1.2 if last_audio is not None else max(0.5, turn_deadline - time.perf_counter())
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=wait_s)
                            except asyncio.TimeoutError:
                                if last_audio is not None:
                                    break
                                continue

                            now = time.perf_counter()
                            ev = json.loads(raw)
                            et = ev.get("type")

                            if et == "error":
                                turn_err = f"{ev.get('code')}: {ev.get('message')}"
                                errors.append({"session": sess_idx, "sid": sid, "turn": turn_idx, "error": turn_err})
                                break
                            elif et == "feedback" and t_feedback is None:
                                t_feedback = now
                            elif et == "question_done":
                                t_qdone = now
                                should_end = bool(ev.get("should_end"))
                            elif et == "status" and ev.get("status") == "speaking":
                                t_speaking = now
                            elif et == "audio" and (t_qdone is not None or t_speaking is not None):
                                if t_first_audio is None:
                                    t_first_audio = now
                                last_audio = now
                                audio_chunks += 1
                            elif et == "interviewer_transcript" and ev.get("final") and last_audio is not None:
                                break

                        turn_to_audio = round((t_first_audio - t_sent) * 1000.0, 2) if t_first_audio else None
                        tts_ttfa = round((t_first_audio - t_speaking) * 1000.0, 2) if (t_first_audio and t_speaking) else None
                        eval_qdone = round((t_qdone - t_sent) * 1000.0, 2) if t_qdone else None

                        row = {
                            "session_index": sess_idx,
                            "session_id": sid,
                            "turn": turn_idx,
                            "is_finish_turn": should_end,
                            "eval_qdone_ms": eval_qdone,
                            "tts_ttfa_ms": tts_ttfa,
                            "turn_to_first_audio_ms": turn_to_audio,
                            "audio_chunks": audio_chunks,
                            "error": turn_err or "",
                        }
                        rows.append(row)
                        print(
                            f"  [Turn {turn_idx}] end={should_end} eval_qdone={eval_qdone}ms "
                            f"tts_ttfa={tts_ttfa}ms turn_to_audio={turn_to_audio}ms chunks={audio_chunks} err={turn_err}",
                            flush=True,
                        )
                        if should_end or turn_err:
                            break
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

    if rows:
        with (OUT_DIR / "live_voice_turns.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    active = [r for r in rows if not r["is_finish_turn"] and not r["error"] and r["turn_to_first_audio_ms"] is not None]
    t2a_vals = [float(r["turn_to_first_audio_ms"]) for r in active]
    tts_vals = [float(r["tts_ttfa_ms"]) for r in active if r["tts_ttfa_ms"] is not None]

    summary = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "live_model": gemini_service.DEFAULT_LIVE_MODEL,
        "text_model": gemini_service.DEFAULT_MODEL,
        "sessions": SESSIONS_TO_RUN,
        "total_turns_recorded": len(rows),
        "active_question_turns_measured": len(active),
        "errors_count": len(errors),
        "errors": errors,
        "turn_to_first_audio_ms": {
            "n": len(t2a_vals),
            "min": round(min(t2a_vals), 2) if t2a_vals else None,
            "p50": round(quantile_linear(t2a_vals, 0.50), 2) if t2a_vals else None,
            "p95": round(quantile_linear(t2a_vals, 0.95), 2) if t2a_vals else None,
            "max": round(max(t2a_vals), 2) if t2a_vals else None,
        },
        "tts_ttfa_ms": {
            "n": len(tts_vals),
            "min": round(min(tts_vals), 2) if tts_vals else None,
            "p50": round(quantile_linear(tts_vals, 0.50), 2) if tts_vals else None,
            "p95": round(quantile_linear(tts_vals, 0.95), 2) if tts_vals else None,
            "max": round(max(tts_vals), 2) if tts_vals else None,
        },
    }
    (OUT_DIR / "live_voice_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== LIVE VOICE SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    asyncio.run(run_measurement())

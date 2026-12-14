"""Phase 2 Task 4 (Optional): Paced 6-run REST & 6-run WS latency benchmark under <=10 calls/min."""

import csv
import json
import logging
import math
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app import app
from backend.core import gemini_service
from eval.metrics.scripts.rate_limiter import GeminiErrorCapture, SlidingWindowRateLimiter
from scripts.e2e_interview_run import MIXED_ANSWERS

OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase2"
METRICS_JSONL = PROJECT_ROOT / "docs" / "metrics" / "interview_metrics.jsonl"

RUNS_PER_TRANSPORT = 6
PACING_MAX_CALLS = 10
PACING_WINDOW_S = 62.0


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


def run_transport(
    client: TestClient,
    transport: str,
    limiter: SlidingWindowRateLimiter,
    err_capture: GeminiErrorCapture,
    api_errors_log: list[dict[str, Any]],
) -> tuple[list[str], list[dict[str, Any]]]:
    sids: list[str] = []
    client_turn_rows: list[dict[str, Any]] = []

    for run_idx in range(1, RUNS_PER_TRANSPORT + 1):
        # Re-login per session so 15-min JWT expiry never interrupts paced runs
        login_res = client.post("/auth/login", json={"email": "demo@intellicode.ai", "password": "demo1234"})
        login_res.raise_for_status()
        token = login_res.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        limiter.acquire_sync(1)  # /start
        err_capture.pop_all()
        start_res = client.post(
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
        start_res.raise_for_status()
        start_data = start_res.json()
        sid = start_data["session_id"]
        sids.append(sid)
        for e in err_capture.pop_all():
            api_errors_log.append({"transport": transport, "run": run_idx, "turn": 0, **e})
        print(f"[{transport.upper()}] Run {run_idx}/{RUNS_PER_TRANSPORT} sid={sid} start_src={start_data['source']}", flush=True)

        if transport == "ws":
            with client.websocket_connect(f"/ws/ai-interview/{sid}") as ws:
                ws.send_json({"type": "auth", "token": token})
                snap = ws.receive_json()
                assert snap["type"] == "session_state"

                for turn_idx, ans in enumerate(MIXED_ANSWERS, start=1):
                    limiter.acquire_sync(2 if turn_idx < 6 else 1)
                    err_capture.pop_all()
                    t_turn = time.perf_counter()
                    client_ttft_ms = None
                    feedback_ev = None
                    done_ev = None
                    token_count = 0

                    ws.send_json({"type": "answer", "answer": ans})
                    while True:
                        ev = ws.receive_json()
                        ev_type = ev.get("type")
                        if ev_type == "feedback":
                            feedback_ev = ev
                        elif ev_type == "token":
                            token_count += 1
                            if client_ttft_ms is None:
                                client_ttft_ms = round((time.perf_counter() - t_turn) * 1000.0, 2)
                        elif ev_type == "question_done":
                            done_ev = ev
                            break
                        elif ev_type == "error":
                            raise RuntimeError(f"WS error on turn {turn_idx}: {ev}")

                    total_client_ms = round((time.perf_counter() - t_turn) * 1000.0, 2)
                    for e in err_capture.pop_all():
                        api_errors_log.append({"transport": transport, "run": run_idx, "turn": turn_idx, **e})

                    fb_used = (feedback_ev or {}).get("source") != "gemini"
                    if fb_used:
                        print(f"  [WS Turn {turn_idx}] fallback detected, sleeping 60s", flush=True)
                        time.sleep(60.0)

                    client_turn_rows.append(
                        {
                            "session_id": sid,
                            "run": run_idx,
                            "turn": turn_idx,
                            "transport": "ws",
                            "client_total_ms": total_client_ms,
                            "client_ttft_ms": client_ttft_ms,
                            "tokens": token_count,
                            "eval_source": (feedback_ev or {}).get("source"),
                        }
                    )
                    print(
                        f"  [WS Turn {turn_idx}] client_total={total_client_ms:.0f}ms client_ttft={client_ttft_ms} "
                        f"tokens={token_count} src={(feedback_ev or {}).get('source')}",
                        flush=True,
                    )
                    if (done_ev or {}).get("should_end"):
                        break
        else:
            for turn_idx, ans in enumerate(MIXED_ANSWERS, start=1):
                limiter.acquire_sync(2 if turn_idx < 6 else 1)
                err_capture.pop_all()
                t_turn = time.perf_counter()
                resp = client.post(
                    "/ai-interview/respond",
                    headers=headers,
                    json={"session_id": sid, "answer": ans},
                )
                resp.raise_for_status()
                d = resp.json()
                total_client_ms = round((time.perf_counter() - t_turn) * 1000.0, 2)
                for e in err_capture.pop_all():
                    api_errors_log.append({"transport": transport, "run": run_idx, "turn": turn_idx, **e})

                if d.get("eval_source") != "gemini":
                    print(f"  [REST Turn {turn_idx}] fallback detected, sleeping 60s", flush=True)
                    time.sleep(60.0)

                client_turn_rows.append(
                    {
                        "session_id": sid,
                        "run": run_idx,
                        "turn": turn_idx,
                        "transport": "rest",
                        "client_total_ms": total_client_ms,
                        "client_ttft_ms": None,
                        "tokens": None,
                        "eval_source": d.get("eval_source"),
                    }
                )
                print(
                    f"  [REST Turn {turn_idx}] client_total={total_client_ms:.0f}ms src={d.get('eval_source')}",
                    flush=True,
                )
                if d.get("should_end"):
                    break

    return sids, client_turn_rows


def summarize_metrics(rows: list[dict[str, Any]], client_rows: list[dict[str, Any]], is_ws: bool) -> dict[str, Any]:
    totals = [float(r["total_latency_ms"]) for r in rows]
    evals = [float(r["eval_latency_ms"]) for r in rows]
    gens_non_finish = [float(r["gen_latency_ms"]) for r in rows if r.get("action") != "finish"]
    fb_rate = sum(1 for r in rows if r.get("fallback_used")) / len(rows) if rows else 0.0
    rep_rate = sum(1 for r in rows if r.get("json_repair_used")) / len(rows) if rows else 0.0
    out: dict[str, Any] = {
        "n": len(rows),
        "total_p50_ms": round(quantile_linear(totals, 0.50), 2) if totals else None,
        "total_p95_ms": round(quantile_linear(totals, 0.95), 2) if totals else None,
        "total_max_ms": round(max(totals), 2) if totals else None,
        "eval_median_ms": round(statistics.median(evals), 2) if evals else None,
        "gen_median_non_finish_ms": round(statistics.median(gens_non_finish), 2) if gens_non_finish else None,
        "fallback_rate": round(fb_rate, 4),
        "json_repair_rate": round(rep_rate, 4),
    }
    if is_ws:
        srv_ttft = [float(r["ttft_ms"]) for r in rows if r.get("ttft_ms") is not None]
        cli_ttft = [float(r["client_ttft_ms"]) for r in client_rows if r.get("client_ttft_ms") is not None]
        out["server_ttft_n"] = len(srv_ttft)
        out["server_ttft_null"] = sum(1 for r in rows if r.get("ttft_ms") is None)
        out["server_ttft_p50_ms"] = round(quantile_linear(srv_ttft, 0.50), 2) if srv_ttft else None
        out["server_ttft_p95_ms"] = round(quantile_linear(srv_ttft, 0.95), 2) if srv_ttft else None
        out["client_ttft_n"] = len(cli_ttft)
        out["client_ttft_p50_ms"] = round(quantile_linear(cli_ttft, 0.50), 2) if cli_ttft else None
        out["client_ttft_p95_ms"] = round(quantile_linear(cli_ttft, 0.95), 2) if cli_ttft else None
    return out


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not gemini_service.HAS_GEMINI:
        raise RuntimeError("HAS_GEMINI is False; Task 4 requires Gemini enabled.")

    err_capture = GeminiErrorCapture()
    err_capture.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logging.getLogger("backend").addHandler(err_capture)

    limiter = SlidingWindowRateLimiter(max_calls=PACING_MAX_CALLS, window_seconds=PACING_WINDOW_S, min_gap_s=1.5)
    t_start = datetime.now(timezone.utc).isoformat()
    t_start_dt = datetime.fromisoformat(t_start)
    api_errors_log: list[dict[str, Any]] = []

    with TestClient(app) as client:
        rest_sids, rest_client = run_transport(client, "rest", limiter, err_capture, api_errors_log)
        ws_sids, ws_client = run_transport(client, "ws", limiter, err_capture, api_errors_log)

    t_end = datetime.now(timezone.utc).isoformat()

    all_rows = _read_jsonl_rows(METRICS_JSONL)
    rest_rows = [
        r for r in all_rows
        if str(r.get("session_id")) in set(rest_sids) and datetime.fromisoformat(r["timestamp"]) >= t_start_dt
    ]
    ws_rows = [
        r for r in all_rows
        if str(r.get("session_id")) in set(ws_sids) and datetime.fromisoformat(r["timestamp"]) >= t_start_dt
    ]

    (OUT_DIR / "paced_rest.jsonl").write_text("\n".join(json.dumps(r) for r in rest_rows) + "\n", encoding="utf-8")
    (OUT_DIR / "paced_ws.jsonl").write_text("\n".join(json.dumps(r) for r in ws_rows) + "\n", encoding="utf-8")

    with (OUT_DIR / "paced_client_timings.csv").open("w", encoding="utf-8", newline="") as f:
        combined_cli = rest_client + ws_client
        w = csv.DictWriter(f, fieldnames=list(combined_cli[0].keys()))
        w.writeheader()
        w.writerows(combined_cli)

    rest_llm = [r for r in rest_rows if not r.get("fallback_used")]
    ws_llm = [r for r in ws_rows if not r.get("fallback_used")]
    ws_client_llm = [c for c in ws_client if c.get("eval_source") == "gemini"]

    summary = {
        "model": gemini_service.DEFAULT_MODEL,
        "pacing": {"max_calls": PACING_MAX_CALLS, "window_seconds": PACING_WINDOW_S},
        "t_start": t_start,
        "t_end": t_end,
        "rest_sids": rest_sids,
        "ws_sids": ws_sids,
        "api_errors_count": len(api_errors_log),
        "api_errors": api_errors_log,
        "rest_all": summarize_metrics(rest_rows, rest_client, is_ws=False),
        "rest_llm_only": summarize_metrics(rest_llm, rest_client, is_ws=False),
        "ws_all": summarize_metrics(ws_rows, ws_client, is_ws=True),
        "ws_llm_only": summarize_metrics(ws_llm, ws_client_llm, is_ws=True),
    }
    (OUT_DIR / "paced_latency_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== PACED LATENCY SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()

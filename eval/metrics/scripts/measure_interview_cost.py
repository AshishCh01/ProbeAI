"""Phase 4a: Measure exact token usage (usage_metadata) and USD cost per 6-turn REST and WS interview."""

import csv
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core import gemini_service
from backend.app import app
from eval.metrics.scripts.rate_limiter import SlidingWindowRateLimiter
from scripts.e2e_interview_run import MIXED_ANSWERS

OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase4"

# Official Gemini 3.5 Flash-Lite standard paid-tier pricing (USD per 1M tokens)
PRICE_INPUT_PER_1M = 0.30
PRICE_OUTPUT_PER_1M = 2.50
PRICE_CACHED_PER_1M = 0.03


def _extract_usage(um: Any) -> dict[str, int]:
    if um is None:
        return {
            "prompt_token_count": 0,
            "candidates_token_count": 0,
            "thoughts_token_count": 0,
            "cached_content_token_count": 0,
            "total_token_count": 0,
            "has_usage": 0,
        }
    return {
        "prompt_token_count": int(getattr(um, "prompt_token_count", 0) or 0),
        "candidates_token_count": int(getattr(um, "candidates_token_count", 0) or 0),
        "thoughts_token_count": int(getattr(um, "thoughts_token_count", 0) or 0),
        "cached_content_token_count": int(getattr(um, "cached_content_token_count", 0) or 0),
        "total_token_count": int(getattr(um, "total_token_count", 0) or 0),
        "has_usage": 1,
    }


def _compute_cost_usd(prompt_toks: int, cached_toks: int, out_toks: int) -> float:
    non_cached_input = max(0, prompt_toks - cached_toks)
    return (
        (non_cached_input / 1_000_000.0) * PRICE_INPUT_PER_1M
        + (cached_toks / 1_000_000.0) * PRICE_CACHED_PER_1M
        + (out_toks / 1_000_000.0) * PRICE_OUTPUT_PER_1M
    )


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not gemini_service.HAS_GEMINI or gemini_service.client is None:
        raise RuntimeError("HAS_GEMINI is False; cannot measure Gemini cost.")

    call_logs: list[dict[str, Any]] = []
    ctx = {"transport": "init", "session_id": "", "turn": 0}

    models_obj = gemini_service.client.aio.models
    orig_gen = models_obj.generate_content
    orig_stream = models_obj.generate_content_stream

    async def wrapped_generate_content(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        resp = await orig_gen(*args, **kwargs)
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        um = _extract_usage(getattr(resp, "usage_metadata", None))
        call_logs.append(
            {
                "call_index": len(call_logs) + 1,
                "transport": ctx["transport"],
                "session_id": ctx["session_id"],
                "turn": ctx["turn"],
                "method": "generate_content",
                "model": str(kwargs.get("model") or (args[0] if args else gemini_service.DEFAULT_MODEL)),
                "latency_ms": lat_ms,
                **um,
            }
        )
        return resp

    async def wrapped_generate_content_stream(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        stream = await orig_stream(*args, **kwargs)
        model_name = str(kwargs.get("model") or (args[0] if args else gemini_service.DEFAULT_MODEL))
        captured_meta = {"um": None}
        tr_snap = ctx["transport"]
        sid_snap = ctx["session_id"]
        turn_snap = ctx["turn"]

        async def _iter():
            try:
                async for chunk in stream:
                    chunk_um = getattr(chunk, "usage_metadata", None)
                    if chunk_um is not None:
                        captured_meta["um"] = chunk_um
                    yield chunk
            finally:
                lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                um = _extract_usage(captured_meta["um"])
                call_logs.append(
                    {
                        "call_index": len(call_logs) + 1,
                        "transport": tr_snap,
                        "session_id": sid_snap,
                        "turn": turn_snap,
                        "method": "generate_content_stream",
                        "model": model_name,
                        "latency_ms": lat_ms,
                        **um,
                    }
                )

        return _iter()

    models_obj.generate_content = wrapped_generate_content  # type: ignore[method-assign]
    models_obj.generate_content_stream = wrapped_generate_content_stream  # type: ignore[method-assign]

    limiter = SlidingWindowRateLimiter(max_calls=10, window_seconds=62.0, min_gap_s=1.5)
    run_meta: dict[str, Any] = {}

    try:
        with TestClient(app) as client:
            for transport in ("rest", "ws"):
                login_res = client.post("/auth/login", json={"email": "demo@intellicode.ai", "password": "demo1234"})
                login_res.raise_for_status()
                token = login_res.json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}

                ctx["transport"] = transport
                ctx["session_id"] = "starting"
                ctx["turn"] = 0
                limiter.acquire_sync(1)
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
                sd = start_res.json()
                sid = sd["session_id"]
                ctx["session_id"] = sid
                for row in call_logs:
                    if row["session_id"] == "starting":
                        row["session_id"] = sid

                turn_sources: list[str] = []
                if transport == "rest":
                    for turn_idx, ans in enumerate(MIXED_ANSWERS, start=1):
                        ctx["turn"] = turn_idx
                        limiter.acquire_sync(2 if turn_idx < 6 else 1)
                        resp = client.post(
                            "/ai-interview/respond",
                            headers=headers,
                            json={"session_id": sid, "answer": ans},
                        )
                        resp.raise_for_status()
                        d = resp.json()
                        turn_sources.append(str(d.get("eval_source")))
                        print(
                            f"[REST] turn={turn_idx} src={d.get('eval_source')} score={d.get('score')}",
                            flush=True,
                        )
                        if d.get("should_end"):
                            break
                else:
                    with client.websocket_connect(f"/ws/ai-interview/{sid}") as ws:
                        ws.send_json({"type": "auth", "token": token})
                        snap = ws.receive_json()
                        assert snap["type"] == "session_state"
                        for turn_idx, ans in enumerate(MIXED_ANSWERS, start=1):
                            ctx["turn"] = turn_idx
                            limiter.acquire_sync(2 if turn_idx < 6 else 1)
                            ws.send_json({"type": "answer", "answer": ans})
                            eval_src = None
                            while True:
                                ev = ws.receive_json()
                                if ev.get("type") == "feedback":
                                    eval_src = ev.get("source")
                                elif ev.get("type") == "question_done":
                                    should_end = bool(ev.get("should_end"))
                                    break
                                elif ev.get("type") == "error":
                                    raise RuntimeError(f"WS error: {ev}")
                            turn_sources.append(str(eval_src))
                            print(f"[WS] turn={turn_idx} src={eval_src}", flush=True)
                            if should_end:
                                break

                run_meta[transport] = {
                    "session_id": sid,
                    "start_source": sd.get("source"),
                    "turn_eval_sources": turn_sources,
                }
    finally:
        models_obj.generate_content = orig_gen  # type: ignore[method-assign]
        models_obj.generate_content_stream = orig_stream  # type: ignore[method-assign]

    with (OUT_DIR / "cost_calls.csv").open("w", encoding="utf-8", newline="") as f:
        if call_logs:
            w = csv.DictWriter(f, fieldnames=list(call_logs[0].keys()))
            w.writeheader()
            w.writerows(call_logs)

    summary_by_transport: dict[str, Any] = {}
    for tr in ("rest", "ws"):
        sub = [r for r in call_logs if r["transport"] == tr]
        prompt_sum = sum(r["prompt_token_count"] for r in sub)
        cand_sum = sum(r["candidates_token_count"] for r in sub)
        thoughts_sum = sum(r["thoughts_token_count"] for r in sub)
        cached_sum = sum(r["cached_content_token_count"] for r in sub)
        total_sum = sum(r["total_token_count"] for r in sub)
        # Gemini API bills candidates + thoughts as output tokens; check whether total == prompt + cand + thoughts
        output_plus_thoughts = cand_sum + thoughts_sum
        cost_cand_only = _compute_cost_usd(prompt_sum, cached_sum, cand_sum)
        cost_incl_thoughts = _compute_cost_usd(prompt_sum, cached_sum, output_plus_thoughts)
        summary_by_transport[tr] = {
            **run_meta.get(tr, {}),
            "calls_count": len(sub),
            "calls_with_usage": sum(r["has_usage"] for r in sub),
            "prompt_tokens": prompt_sum,
            "candidates_tokens": cand_sum,
            "thoughts_tokens": thoughts_sum,
            "cached_tokens": cached_sum,
            "total_tokens_reported": total_sum,
            "cost_usd_cand_only": round(cost_cand_only, 6),
            "cost_usd_incl_thoughts": round(cost_incl_thoughts, 6),
            "cost_per_1k_interviews_usd_incl_thoughts": round(cost_incl_thoughts * 1000.0, 4),
        }

    summary = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model": gemini_service.DEFAULT_MODEL,
        "pricing_usd_per_1m": {
            "input": PRICE_INPUT_PER_1M,
            "output": PRICE_OUTPUT_PER_1M,
            "cached_input": PRICE_CACHED_PER_1M,
        },
        "transports": summary_by_transport,
    }
    (OUT_DIR / "cost_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== COST SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()

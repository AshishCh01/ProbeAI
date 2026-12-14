"""Phase 1 batch runner for scripts/e2e_interview_run.py (Batches A, B, C)."""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PYTHON_EXE = PROJECT_ROOT / "backend" / "venv" / "Scripts" / "python.exe"
E2E_SCRIPT = PROJECT_ROOT / "scripts" / "e2e_interview_run.py"
METRICS_JSONL = PROJECT_ROOT / "docs" / "metrics" / "interview_metrics.jsonl"
OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase1"

RUNS_PER_BATCH = 10
SLEEP_BETWEEN_RUNS_S = 3.0


def _read_jsonl_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_batch(
    batch_name: str,
    transport: str,
    disable_gemini: bool,
    t_start: str,
    raw_log_f,
) -> dict:
    runs_meta = []
    batch_session_ids: list[str] = []

    for run_idx in range(1, RUNS_PER_BATCH + 1):
        before_lines = _read_jsonl_lines(METRICS_JSONL)
        before_count = len(before_lines)

        env = os.environ.copy()
        env["PYTHONPATH"] = str(PROJECT_ROOT)
        env["PYTHONIOENCODING"] = "utf-8"
        if disable_gemini:
            env["GEMINI_API_KEY"] = "your-gemini-key"

        run_started = _utc_now_iso()
        t0 = time.perf_counter()
        proc = subprocess.run(
            [str(PYTHON_EXE), str(E2E_SCRIPT), "--transport", transport],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        run_finished = _utc_now_iso()

        after_lines = _read_jsonl_lines(METRICS_JSONL)
        new_lines = after_lines[before_count:]
        new_rows = []
        for raw_line in new_lines:
            try:
                new_rows.append(json.loads(raw_line))
            except json.JSONDecodeError:
                pass

        sids = list(dict.fromkeys(str(r["session_id"]) for r in new_rows if r.get("session_id")))
        batch_session_ids.extend(sid for sid in sids if sid not in batch_session_ids)

        error_lines = [
            line for line in (proc.stderr or "").splitlines()
            if "Error in Gemini" in line or "failed, using" in line or "Traceback" in line or "Error" in line
        ]

        raw_log_f.write(f"\n{'=' * 80}\n")
        raw_log_f.write(
            f"BATCH {batch_name} | RUN {run_idx}/{RUNS_PER_BATCH} | transport={transport} | "
            f"disable_gemini={disable_gemini} | exit={proc.returncode} | wall_ms={wall_ms} | "
            f"sids={sids} | new_rows={len(new_rows)}\n"
        )
        raw_log_f.write(f"started={run_started} | finished={run_finished}\n")
        raw_log_f.write("--- STDOUT ---\n")
        raw_log_f.write(proc.stdout or "")
        raw_log_f.write("\n--- STDERR ---\n")
        raw_log_f.write(proc.stderr or "")
        raw_log_f.write("\n")
        raw_log_f.flush()

        runs_meta.append(
            {
                "run_index": run_idx,
                "is_warmup": run_idx == 1,
                "transport": transport,
                "disable_gemini": disable_gemini,
                "started_at": run_started,
                "finished_at": run_finished,
                "wall_ms": wall_ms,
                "exit_code": proc.returncode,
                "session_ids": sids,
                "new_rows_count": len(new_rows),
                "stderr_error_count": len(error_lines),
            }
        )

        print(
            f"[Batch {batch_name}] Run {run_idx:02d}/{RUNS_PER_BATCH} exit={proc.returncode} "
            f"wall={wall_ms:.0f}ms sids={sids} rows={len(new_rows)} errs={len(error_lines)}",
            flush=True,
        )

        if run_idx < RUNS_PER_BATCH:
            time.sleep(SLEEP_BETWEEN_RUNS_S)

    return {
        "batch": batch_name,
        "transport": transport,
        "disable_gemini": disable_gemini,
        "session_ids": batch_session_ids,
        "runs": runs_meta,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    baseline_lines = len(_read_jsonl_lines(METRICS_JSONL))
    t_start = _utc_now_iso()
    print(f"t_start={t_start} | baseline_jsonl_lines={baseline_lines}", flush=True)

    raw_path = OUT_DIR / "batches_raw.txt"
    batches_info = {}
    with raw_path.open("w", encoding="utf-8") as raw_log_f:
        raw_log_f.write(f"t_start={t_start}\nbaseline_jsonl_lines={baseline_lines}\n")

        batches_info["A"] = run_batch("A", "rest", False, t_start, raw_log_f)
        time.sleep(SLEEP_BETWEEN_RUNS_S)
        batches_info["B"] = run_batch("B", "ws", False, t_start, raw_log_f)
        time.sleep(SLEEP_BETWEEN_RUNS_S)
        batches_info["C"] = run_batch("C", "rest", True, t_start, raw_log_f)

    end_lines = _read_jsonl_lines(METRICS_JSONL)
    t_end = _utc_now_iso()

    # Filter docs/metrics/interview_metrics.jsonl by timestamp >= t_start AND session_id in batch's session_ids
    t_start_dt = datetime.fromisoformat(t_start)
    for batch_name in ("A", "B", "C"):
        sids = set(batches_info[batch_name]["session_ids"])
        out_jsonl = OUT_DIR / f"batch_{batch_name}.jsonl"
        kept: list[str] = []
        for raw_line in end_lines:
            try:
                obj = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            ts = obj.get("timestamp")
            sid = str(obj.get("session_id") or "")
            if not ts or sid not in sids:
                continue
            try:
                if datetime.fromisoformat(ts) >= t_start_dt:
                    kept.append(raw_line)
            except ValueError:
                continue
        out_jsonl.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
        batches_info[batch_name]["filtered_row_count"] = len(kept)
        print(f"Wrote {out_jsonl.name}: {len(kept)} rows across {len(sids)} sessions", flush=True)

    manifest = {
        "t_start": t_start,
        "t_end": t_end,
        "baseline_jsonl_lines": baseline_lines,
        "end_jsonl_lines": len(end_lines),
        "batches": batches_info,
    }
    manifest_path = OUT_DIR / "batch_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Done. Manifest saved to {manifest_path}", flush=True)


if __name__ == "__main__":
    main()

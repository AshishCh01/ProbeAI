"""Parse pytest-cov JSON output and report scoped production-only line coverage."""

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_COV_PATH = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase0" / "cov.json"


def summarize(items: list[tuple[str, dict]]) -> tuple[int, int, int, float]:
    covered = sum(v["summary"]["covered_lines"] for _, v in items)
    stmts = sum(v["summary"]["num_statements"] for _, v in items)
    pct = (covered / stmts * 100.0) if stmts else 0.0
    return len(items), covered, stmts, pct


def main() -> None:
    parser = argparse.ArgumentParser(description="Compute production-only line coverage from cov.json.")
    parser.add_argument("--cov-file", type=Path, default=DEFAULT_COV_PATH, help="Path to cov.json")
    parser.add_argument("--top-n", type=int, default=5, help="Number of least-covered production files to list")
    args = parser.parse_args()

    if not args.cov_file.exists():
        print(f"Coverage file not found: {args.cov_file}", file=sys.stderr)
        raise SystemExit(1)

    data = json.loads(args.cov_file.read_text(encoding="utf-8"))
    files = {k.replace("\\", "/"): v for k, v in data["files"].items()}

    prod = [(k, v) for k, v in files.items() if "/tests/" not in k]
    ai_prod = [(k, v) for k, v in prod if k.startswith("backend/ai/")]
    other_prod = [(k, v) for k, v in prod if not k.startswith("backend/ai/")]

    for label, group in [
        ("Whole backend (tests excluded)", prod),
        ("backend/ai only (tests excluded)", ai_prod),
        ("Everything except backend/ai (tests excluded)", other_prod),
    ]:
        n_files, cov, stmts, pct = summarize(group)
        print(f"{label}: {pct:.2f}% ({cov}/{stmts} statements across {n_files} files)")

    nonempty = [(k, v) for k, v in prod if v["summary"]["num_statements"] > 0]
    ranked = sorted(
        nonempty,
        key=lambda kv: (
            kv[1]["summary"]["covered_lines"] / kv[1]["summary"]["num_statements"],
            -kv[1]["summary"]["num_statements"],
        ),
    )

    print(f"\nTop {args.top_n} least-covered production files (num_statements > 0):")
    for idx, (path, info) in enumerate(ranked[: args.top_n], start=1):
        s = info["summary"]
        pct = s["covered_lines"] / s["num_statements"] * 100.0
        print(f"  {idx}. {path}: {pct:.1f}% ({s['covered_lines']}/{s['num_statements']})")


if __name__ == "__main__":
    main()

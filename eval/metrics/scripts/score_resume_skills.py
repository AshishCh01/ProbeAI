"""Phase 4b helper: Compute Precision, Recall, and F1 after human_verdict is filled in resume_skill_review.csv."""

import csv
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
REVIEW_CSV = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase4" / "resume_skill_review.csv"
OUT_JSON = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase4" / "resume_f1_summary.json"


def _pr_f1(tp: int, fp: int, fn: int) -> dict[str, Any]:
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
    }


def main() -> None:
    if not REVIEW_CSV.exists():
        raise FileNotFoundError(f"Missing {REVIEW_CSV}")
    with REVIEW_CSV.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    missing = [r for r in rows if (r.get("human_verdict") or "").strip().upper() not in {"TP", "FP", "FN"}]
    if missing:
        print(f"Cannot score yet: {len(missing)}/{len(rows)} rows need human_verdict in {{TP, FP, FN}}.")
        sys.exit(1)

    # Gold positives = rows marked TP (present in >=1 extractor and confirmed valid) OR FN (missed by both, added manually)
    # Note: rule_based uses rule_based_skills OR rule_based_tech; gemini uses gemini_skills OR gemini_tech.
    modes = {
        "rule_based_combined": lambda r: r["rule_based_skills"] == "yes" or r["rule_based_tech"] == "yes",
        "rule_based_skills_only": lambda r: r["rule_based_skills"] == "yes",
        "rule_based_tech_only": lambda r: r["rule_based_tech"] == "yes",
        "gemini_combined": lambda r: r["gemini_skills"] == "yes" or r["gemini_tech"] == "yes",
        "gemini_skills_only": lambda r: r["gemini_skills"] == "yes",
        "gemini_tech_only": lambda r: r["gemini_tech"] == "yes",
    }

    summary: dict[str, Any] = {"total_rows": len(rows), "models": {}}
    for name, pred_fn in modes.items():
        tp = fp = fn = 0
        for r in rows:
            verdict = r["human_verdict"].strip().upper()
            gold_pos = verdict in {"TP", "FN"}
            pred_pos = pred_fn(r)
            if pred_pos and gold_pos:
                tp += 1
            elif pred_pos and not gold_pos:
                fp += 1
            elif not pred_pos and gold_pos:
                fn += 1
        summary["models"][name] = _pr_f1(tp, fp, fn)

    OUT_JSON.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

"""Phase 4b: Run rule-based and Gemini resume extractors on sample PDFs and export CSV for human verification."""

import asyncio
import csv
import json
import re
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core import gemini_service
from backend.services.resume_ai_engine import (
    extract_resume_sections,
    extract_resume_sections_structured,
    extract_text_from_resume,
)
from eval.metrics.scripts.rate_limiter import SlidingWindowRateLimiter

RESUMES_DIR = PROJECT_ROOT / "eval" / "metrics" / "sample_resumes"
OUT_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase4"


def _split_skill_strings(raw_items: list[Any]) -> list[str]:
    """Split newline/category-prefixed skill strings into atomic display items while preserving canonical matching."""
    out: list[str] = []
    for item in raw_items or []:
        if not isinstance(item, str):
            continue
        for line in item.splitlines():
            line = line.strip()
            if not line:
                continue
            if ":" in line:
                # e.g., "Languages: Python" -> strip category prefix if short label
                prefix, rest = line.split(":", 1)
                if len(prefix.strip().split()) <= 4 and rest.strip():
                    line = rest.strip()
            for part in re.split(r"\s*,\s*", line):
                cleaned = part.strip(" \t\r\n•-*")
                if cleaned:
                    out.append(cleaned)
    return out


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


async def main_async() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(RESUMES_DIR.glob("*.pdf"))
    if not pdfs:
        raise RuntimeError(f"No PDFs found in {RESUMES_DIR}")

    limiter = SlidingWindowRateLimiter(max_calls=10, window_seconds=62.0, min_gap_s=2.0)

    raw_records: list[dict[str, Any]] = []
    review_rows: list[dict[str, Any]] = []

    for pdf in pdfs:
        text = extract_text_from_resume(str(pdf))
        rb = extract_resume_sections(text)

        if gemini_service.HAS_GEMINI:
            await limiter.acquire(1)
            gem = await extract_resume_sections_structured(text)
        else:
            gem = {"parse_source": "unavailable", "skills": [], "technologies": []}

        rb_skills = _split_skill_strings(rb.get("skills") or [])
        rb_tech = [str(t.get("name", "")).strip() for t in (rb.get("technologies") or []) if isinstance(t, dict) and t.get("name")]

        gem_skills = _split_skill_strings(gem.get("skills") or [])
        gem_tech = [str(t.get("name", "")).strip() for t in (gem.get("technologies") or []) if isinstance(t, dict) and t.get("name")]

        raw_records.append(
            {
                "resume_file": pdf.name,
                "text_length": len(text),
                "rule_based": {
                    "parse_source": rb.get("parse_source"),
                    "raw_skills": rb.get("skills"),
                    "split_skills": rb_skills,
                    "technologies": rb_tech,
                },
                "gemini": {
                    "parse_source": gem.get("parse_source"),
                    "raw_skills": gem.get("skills"),
                    "split_skills": gem_skills,
                    "technologies": gem_tech,
                },
            }
        )

        # Build deduplicated union table per resume for one-pass human TP/FP verification
        by_key: dict[str, dict[str, Any]] = {}
        for field_name, items in (
            ("rule_based_skills", rb_skills),
            ("rule_based_tech", rb_tech),
            ("gemini_skills", gem_skills),
            ("gemini_tech", gem_tech),
        ):
            for it in items:
                k = _norm(it)
                if not k:
                    continue
                if k not in by_key:
                    by_key[k] = {
                        "resume_file": pdf.name,
                        "skill_candidate": it,
                        "norm_key": k,
                        "rule_based_skills": "no",
                        "rule_based_tech": "no",
                        "gemini_skills": "no",
                        "gemini_tech": "no",
                        "human_verdict": "",
                    }
                by_key[k][field_name] = "yes"

        review_rows.extend(by_key.values())
        print(
            f"[{pdf.name}] rb_src={rb.get('parse_source')} gem_src={gem.get('parse_source')} "
            f"rb_skills={len(rb_skills)} rb_tech={len(rb_tech)} "
            f"gem_skills={len(gem_skills)} gem_tech={len(gem_tech)} union={len(by_key)}",
            flush=True,
        )

    (OUT_DIR / "resume_extraction_raw.json").write_text(
        json.dumps(raw_records, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    with (OUT_DIR / "resume_skill_review.csv").open("w", encoding="utf-8", newline="") as f:
        fields = [
            "resume_file",
            "skill_candidate",
            "norm_key",
            "rule_based_skills",
            "rule_based_tech",
            "gemini_skills",
            "gemini_tech",
            "human_verdict",
        ]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(review_rows)
    print(f"\nSaved {len(review_rows)} union candidate rows to {OUT_DIR / 'resume_skill_review.csv'}", flush=True)


if __name__ == "__main__":
    asyncio.run(main_async())

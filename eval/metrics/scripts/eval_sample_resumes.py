"""Offline resume-aware topic planning check across sample resumes in eval/metrics/sample_resumes/."""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.ai.prompts import get_topic_pool
from backend.ai.resume_context import build_resume_aware_topics_plan, extract_compact_resume_context
from backend.services.resume_ai_engine import extract_resume_sections, extract_text_from_resume

DEFAULT_RESUMES_DIR = PROJECT_ROOT / "eval" / "metrics" / "sample_resumes"


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate offline resume-aware topic plans on sample resumes.")
    parser.add_argument("--resumes-dir", type=Path, default=DEFAULT_RESUMES_DIR)
    parser.add_argument("--role", default="Backend Developer")
    parser.add_argument("--max-questions", type=int, default=5)
    args = parser.parse_args()

    if not args.resumes_dir.exists():
        print(f"Sample resumes folder not found: {args.resumes_dir}")
        return

    files = sorted(p for p in args.resumes_dir.iterdir() if p.is_file() and p.suffix.lower() in {".pdf", ".docx"})
    if not files:
        print(f"No .pdf/.docx files found in {args.resumes_dir}")
        return

    pool = get_topic_pool(None, "technical")
    print(f"Default technical topic pool: {pool}\n")

    for path in files:
        text = extract_text_from_resume(str(path))
        sections = extract_resume_sections(text)
        ctx = extract_compact_resume_context(sections)

        plan_tech = build_resume_aware_topics_plan(
            topic_pool=pool,
            round_type="technical",
            role=args.role,
            resume_context=ctx,
            max_questions=args.max_questions,
        )
        plan_grill = build_resume_aware_topics_plan(
            topic_pool=pool,
            round_type="resume_grill",
            role=args.role,
            resume_context=ctx,
            max_questions=args.max_questions,
        )

        print(f"=== {path.name} ===")
        print(f"  Compact skills ({len((ctx or {}).get('skills', []))}): {(ctx or {}).get('skills', [])}")
        print(f"  Technologies ({len(sections.get('technologies', []))}): {[t.get('name') for t in sections.get('technologies', [])]}")
        print(f"  Project names: {(ctx or {}).get('project_names', [])}")
        print(f"  Top 3 planned topics (technical): {[p['topic'] for p in plan_tech[:3]]}")
        print(f"  Top 3 planned topics (resume_grill): {[p['topic'] for p in plan_grill[:3]]}")
        print()


if __name__ == "__main__":
    main()

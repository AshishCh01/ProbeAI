"""Collect deterministic repository scale facts (routes, models, graph nodes, problems, LOC)."""

import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.data.coding_problems import PROBLEMS
from backend.data.problem_test_cases import PROBLEM_TEST_HARNESSES

ROUTE_RE = re.compile(r"^\s*@(router|ws_router)\.(get|post|put|patch|delete|websocket|api_route|head|options)\b", re.MULTILINE)
DOC_CLASS_RE = re.compile(r"^\s*class\s+(\w+)\s*\([^)]*Document[^)]*\)\s*:", re.MULTILINE)
NODE_RE = re.compile(r'builder\.add_node\(\s*"([^"]+)"')


def count_lines(paths: list[Path]) -> tuple[int, int]:
    return len(paths), sum(sum(1 for _ in p.open("r", encoding="utf-8", errors="replace")) for p in paths)


def main() -> None:
    print("== API Endpoints (backend/routers/*.py) ==")
    total_endpoints = 0
    for p in sorted((PROJECT_ROOT / "backend" / "routers").glob("*.py")):
        count = len(ROUTE_RE.findall(p.read_text(encoding="utf-8")))
        total_endpoints += count
        print(f"  {p.name:<26} {count}")
    print(f"  TOTAL: {total_endpoints}\n")

    docs_text = (PROJECT_ROOT / "backend" / "models" / "documents.py").read_text(encoding="utf-8")
    doc_classes = DOC_CLASS_RE.findall(docs_text)
    print(f"== MongoDB Collections ({len(doc_classes)}) ==")
    print("  " + ", ".join(doc_classes) + "\n")

    graph_text = (PROJECT_ROOT / "backend" / "ai" / "graph.py").read_text(encoding="utf-8")
    nodes = NODE_RE.findall(graph_text)
    print(f"== LangGraph Nodes ({len(nodes)}) ==")
    print("  " + ", ".join(nodes) + "\n")

    problem_ids = {p["id"] for p in PROBLEMS}
    matched = len(problem_ids & set(PROBLEM_TEST_HARNESSES))
    print("== Coding Problems ==")
    print(f"  Total: {len(PROBLEMS)} | Automated harnesses: {len(PROBLEM_TEST_HARNESSES)} ({matched} matched)\n")

    py_all = [p for p in (PROJECT_ROOT / "backend").rglob("*.py") if "venv" not in p.parts and "__pycache__" not in p.parts]
    py_nontest = [p for p in py_all if "tests" not in p.parts]
    py_backend_tests = [p for p in py_all if "tests" in p.parts]
    py_root_tests = [p for p in (PROJECT_ROOT / "tests").rglob("*.py") if "__pycache__" not in p.parts]
    fe_src = [
        p
        for p in (PROJECT_ROOT / "frontend" / "src").rglob("*")
        if p.is_file() and p.suffix.lower() in {".ts", ".tsx", ".js", ".jsx"}
    ]

    print("== Lines of Code ==")
    for label, files in [
        ("Backend non-test (.py)", py_nontest),
        ("Backend tests (backend/ai/tests + tests)", py_backend_tests + py_root_tests),
        ("Frontend src (ts/tsx/js/jsx)", fe_src),
    ]:
        n_files, loc = count_lines(files)
        print(f"  {label}: {loc:,} lines across {n_files} files")


if __name__ == "__main__":
    main()

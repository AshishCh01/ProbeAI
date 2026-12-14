"""Compute Phase 2b human vs. model agreement (Spearman rho, Cohen's kappa, MAE) from rating_sheet.csv and rating_key.csv."""

import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PHASE2_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase2"
BANDS = ("weak", "borderline", "strong")


def to_band(score: float) -> str:
    if score < 45:
        return "weak"
    if score < 70:
        return "borderline"
    return "strong"


def average_ranks(vals: list[float]) -> list[float]:
    n = len(vals)
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def pearson(x: list[float], y: list[float]) -> float:
    mx = statistics.mean(x)
    my = statistics.mean(y)
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    den_x = math.sqrt(sum((a - mx) ** 2 for a in x))
    den_y = math.sqrt(sum((b - my) ** 2 for b in y))
    return num / (den_x * den_y) if den_x > 0 and den_y > 0 else 0.0


def spearman_rho(x: list[float], y: list[float]) -> float:
    return pearson(average_ranks(x), average_ranks(y))


def cohen_kappa(y1: list[str], y2: list[str], labels: tuple[str, ...] = BANDS) -> float:
    n = len(y1)
    if n == 0:
        return 0.0
    cm = {a: {b: 0 for b in labels} for a in labels}
    for a, b in zip(y1, y2):
        cm[a][b] += 1
    po = sum(cm[k][k] for k in labels) / n
    pe = sum(
        (sum(cm[k][b] for b in labels) / n) * (sum(cm[a][k] for a in labels) / n)
        for k in labels
    )
    return (po - pe) / (1.0 - pe) if pe < 1.0 else 1.0


def main() -> None:
    with (PHASE2_DIR / "rating_sheet.csv").open(encoding="utf-8", newline="") as f:
        sheet_rows = {r["id"]: r for r in csv.DictReader(f)}
    with (PHASE2_DIR / "rating_key.csv").open(encoding="utf-8", newline="") as f:
        key_rows = {r["id"]: r for r in csv.DictReader(f)}

    paired = []
    for rid in sorted(sheet_rows.keys()):
        h_raw = str(sheet_rows[rid].get("human_score") or "").strip()
        if not h_raw:
            raise ValueError(f"Missing human_score for {rid}")
        h = float(h_raw)
        if not (0.0 <= h <= 100.0):
            raise ValueError(f"Out-of-range human_score for {rid}: {h}")
        m = float(key_rows[rid]["model_score"])
        paired.append(
            {
                "id": rid,
                "round_type": sheet_rows[rid]["round_type"],
                "human_score": h,
                "human_band": to_band(h),
                "model_score": m,
                "model_band": to_band(m),
                "abs_err": abs(h - m),
            }
        )

    humans = [p["human_score"] for p in paired]
    models = [p["model_score"] for p in paired]
    h_bands = [p["human_band"] for p in paired]
    m_bands = [p["model_band"] for p in paired]

    rho = spearman_rho(humans, models)
    kappa = cohen_kappa(h_bands, m_bands)
    mae = statistics.mean(p["abs_err"] for p in paired)
    exact_band_acc = sum(1 for a, b in zip(h_bands, m_bands) if a == b) / len(paired)

    cm = {hb: {mb: 0 for mb in BANDS} for hb in BANDS}
    for hb, mb in zip(h_bands, m_bands):
        cm[hb][mb] += 1

    by_round = {}
    grp = defaultdict(list)
    for p in paired:
        grp[p["round_type"]].append(p)
    for rt, items in sorted(grp.items()):
        by_round[rt] = {
            "n": len(items),
            "mae": round(statistics.mean(x["abs_err"] for x in items), 2),
            "band_match": sum(1 for x in items if x["human_band"] == x["model_band"]),
        }

    out = {
        "n": len(paired),
        "spearman_rho": round(rho, 4),
        "cohen_kappa": round(kappa, 4),
        "mae": round(mae, 2),
        "exact_band_agreement": round(exact_band_acc, 4),
        "human_mean": round(statistics.mean(humans), 2),
        "model_mean": round(statistics.mean(models), 2),
        "confusion_matrix_human_vs_model": cm,
        "by_round": by_round,
        "items": paired,
    }
    (PHASE2_DIR / "human_agreement_summary.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "items"}, indent=2))


if __name__ == "__main__":
    main()

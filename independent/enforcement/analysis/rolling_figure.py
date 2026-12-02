"""Rolling-period interval log-score differences (figure)."""
from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from ..config import FIGURES, TABLES
from ..io import read_json

INK = "#1f3b5c"
GRID = "#c9ccd1"


def run() -> list[str]:
    fc = read_json(TABLES / "forecast.json")
    FIGURES.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False})
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.6), sharex=True)
    for ax, chain, title in zip(axes, ("eth", "tron"), ("Ethereum", "Tron")):
        rows = fc[chain]["rolling"]["periods"]
        y = list(range(len(rows)))
        d = [r["diff"] for r in rows]
        lo = [r["diff"] - r["ci95"]["block28"][0] for r in rows]
        hi = [r["ci95"]["block28"][1] - r["diff"] for r in rows]
        ax.axvline(0, color=GRID, lw=1, zorder=0)
        ax.errorbar(d, y, xerr=[lo, hi], fmt="o", ms=5, color=INK, ecolor=INK, elinewidth=1.4, capsize=0)
        ax.set_yticks(y, [r["start"] for r in rows])
        ax.set_title(title, fontsize=10, loc="left")
        ax.set_xlabel("B0 minus Q4 (nats/proposal)")
        ax.grid(axis="x", color=GRID, lw=0.5, alpha=0.6)
    fig.tight_layout()
    out = []
    for ext in ("pdf", "png"):
        p = FIGURES / f"rolling_scores.{ext}"
        meta = {"CreationDate": None} if p.suffix == ".pdf" else {"Software": None}
        fig.savefig(p, dpi=300, bbox_inches="tight", metadata=meta)
        out.append(str(p))
    plt.close(fig)
    return out


if __name__ == "__main__":
    print(run())

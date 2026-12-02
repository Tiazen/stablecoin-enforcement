#!/usr/bin/env python3
"""Regenerate every table and figure the manuscript uses, from first-party derived tables only.

Consumes nothing that depends on the invalidated third-party timestamp column. Predicates are
computed from PRE-SUBMISSION information only: defining address activity over an interval that
includes the outcome window makes every draining address active by construction, which was a
defect of an earlier version.

Inputs
  results/eth_windows_derived.csv        (scripts/derive_eth_windows.py)
  data/tron_freeze_windows_input.csv     (scripts/derive_tron_freeze_windows.py)
  results/drain_tron_final.csv           (scripts/derive_drain_tables.py; per-freeze outflow
                                          and the pre-submission activity flag)
  data/eth_added.csv, eth_removed.csv, eth_destroyed.csv  (scripts/fetch_eth_events.py)
  data/tron_blacklist_events.csv         (scripts/fetch_tron_blacklist_events.py)
  results/drain_summary.json             (scripts/derive_drain_tables.py; merged in verbatim
                                          as outputs.json["drain_detail"] — run that first)

Outputs
  results/table_windows.csv, results/table_gradient.csv, results/table_lifecycle.csv
  results/outputs.json  (every number the manuscript quotes)
  latex/fig-windows.pdf, latex/fig-drain-gradient.pdf,
  latex/fig-lifecycle-data.pdf, latex/fig-ban-counts.pdf

Run: python3 scripts/make_outputs.py
"""
import json, os, sys
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lifecycle_order  # noqa: E402  (sibling module, not an installed package)

NAVY, ACCENT, GREY = "#1E3A5F", "#B93228", "#888888"
BUCKETS = [-0.001, 59.999, 3600, 86400, 7 * 86400, 1e12]
LABELS = ["<1min", "1min-1h", "1-24h", "1-7d", ">7d"]

def load():
    """Window tables only; the transfer store is consumed by derive_drain_tables.py."""
    eth = pd.read_csv("results/eth_windows_derived.csv")
    tron = pd.read_csv("data/tron_freeze_windows_input.csv")
    return eth, tron

def window_stats(w, n_label):
    return {"n": int(len(w)), "median_s": float(w.median()), "median_h": round(float(w.median()) / 3600, 2),
            "p25_s": float(w.quantile(.25)), "p75_h": round(float(w.quantile(.75)) / 3600, 2),
            "p90_h": round(float(w.quantile(.9)) / 3600, 1),
            "share_under_60s": round(float((w < 60).mean()) * 100, 1),
            "share_over_24h": round(float((w > 86400).mean()) * 100, 1), "label": n_label}

def gradient():
    """Drain by window length, conditioning ONLY on pre-submission activity.

    The per-freeze outflow and the pre-submission activity flag are read from
    results/drain_tron_final.csv rather than recomputed here, so exactly one script owns
    the predicate. Recomputing it separately produced two different pre-active counts
    (2,870 against 2,863) because an address-level min(submit_ts) marks every freeze of a
    re-frozen address by its FIRST window; the flag in that table is evaluated against each
    freeze's own submission time, which is the intended definition.
    """
    d = pd.read_csv("results/drain_tron_final.csv")
    d["bucket"] = pd.cut(d.window_s, BUCKETS, labels=LABELS)
    d["win_h"] = d.window_s / 3600

    tab = d.groupby("bucket", observed=True).agg(
        freezes=("addr", "size"), pre_active=("pre_active", "sum"))
    tab["pre_active_pct"] = (100 * tab.pre_active / tab.freezes).round(1)
    sub = d[d.pre_active]
    cond = sub.groupby("bucket", observed=True).agg(
        n=("win_out", "size"), exposure_h=("win_h", "sum"))
    cond["drained_pct"] = sub.groupby("bucket", observed=True).win_out.apply(
        lambda s: round(100 * (s > 0).mean(), 1))
    # exposure-normalised hazard: the cumulative share rises mechanically with window length,
    # so the per-hour rate is reported alongside it and the text must not conflate them.
    cond["per_100_active_h"] = (100 * sub.groupby("bucket", observed=True).win_out.apply(
        lambda s: (s > 0).sum()) / cond.exposure_h).round(2)
    return d, tab.join(cond)

def lifecycle():
    add = pd.read_csv("data/eth_added.csv")
    rem = pd.read_csv("data/eth_removed.csv")
    dst = pd.read_csv("data/eth_destroyed.csv")
    dst["amt"] = pd.to_numeric(dst.amount_raw, errors="coerce") / 1e6
    tbl = pd.read_csv("data/tron_blacklist_events.csv")
    tdst = tbl[tbl.event == "DestroyedBlackFunds"].copy()
    tdst["amt"] = pd.to_numeric(tdst.amount_raw, errors="coerce") / 1e6
    trem = tbl[tbl.event == "RemovedBlackList"]

    # Pair each release and each burn with the last ban PRECEDING it in chain order, not in
    # timestamp order: 425 Ethereum blocks carry several lifecycle events and every event in
    # a block shares its timestamp, so merge_asof on `ts` resolves 17 ban/burn ties by luck.
    # scripts/lifecycle_order.py owns the ordering; see its docstring for the tie-break.
    ev = lifecycle_order.load_eth()
    ju = (lifecycle_order.pair_to_ban(ev, "rem")
          .rename(columns={"ts": "rem_ts"})[["address", "rem_ts", "ban_ts", "days"]])
    jb = lifecycle_order.pair_to_ban(ev, "des").rename(columns={"ts": "burn_ts"})
    jb["amt"] = pd.to_numeric(jb.amount_raw, errors="coerce") / 1e6
    jb = jb[["address", "burn_ts", "amt", "ban_ts", "days"]]
    ju.to_csv("results/eth_unban_latency.csv", index=False)
    jb.to_csv("results/eth_burn_latency.csv", index=False)
    ok = jb.dropna(subset=["days"])
    return {
        "eth_added_events": int(len(add)), "eth_unique_banned": int(add.address.nunique()),
        "eth_rebanned_addresses": int((add.groupby("address").size() > 1).sum()),
        "eth_burn_events": int(len(dst)), "eth_burn_usd_m": round(float(dst.amt.sum()) / 1e6, 1),
        "eth_burn_addrs": int(dst.address.nunique()),
        "eth_burned_share_pct": round(100 * dst.address.nunique() / add.address.nunique(), 1),
        "eth_burn_median_usd": round(float(dst.amt.median()), 0),
        "eth_burn_max_usd_m": round(float(dst.amt.max()) / 1e6, 1),
        "eth_burn_usd_m_by_year": {int(k): round(float(v) / 1e6, 1) for k, v in dst.assign(
            y=pd.to_datetime(dst.ts, unit="s").dt.year).groupby("y").amt.sum().items()},
        "eth_burn_median_days": round(float(ok.days.median()), 1),
        "eth_burn_same_day_pct": round(100 * float((ok.days < 1).mean()), 1),
        "eth_burn_within_30d_pct": round(100 * float((ok.days < 30).mean()), 1),
        "eth_burn_beyond_1y_pct": round(100 * float((ok.days > 365).mean()), 1),
        "eth_burn_max_days": round(float(ok.days.max()), 0),
        "eth_releases": int(len(rem)),
        "eth_releases_matched": int(ju.ban_ts.notna().sum()),
        "eth_release_median_days": round(float(ju.days.median()), 0),
        "eth_release_p10_days": round(float(ju.days.quantile(.1)), 1),
        "eth_release_p90_days": round(float(ju.days.quantile(.9)), 0),
        "eth_release_max_days": round(float(ju.days.max()), 0),
        "eth_releases_by_year": {int(k): int(v) for k, v in rem.assign(
            y=pd.to_datetime(rem.ts, unit="s").dt.year).groupby("y").size().items()},
        "tron_burn_events": int(len(tdst)), "tron_burn_usd_m": round(float(tdst.amt.sum()) / 1e6, 1),
        "tron_releases": int(len(trem)),
    }, ju, jb

def save(fig, path):
    """Write a figure without the wall-clock CreationDate, so reruns are byte-identical
    and results/MANIFEST.md can pin a checksum per figure."""
    fig.tight_layout()
    fig.savefig(path, metadata={"CreationDate": None})
    plt.close(fig)

def figures(eth, tron, grad, ju, jb):
    plt.rcParams.update({"font.size": 8, "figure.dpi": 150, "axes.grid": True, "grid.alpha": .3,
                         "axes.spines.top": False, "axes.spines.right": False})
    eth = eth.assign(year=pd.to_datetime(eth.submit_ts, unit="s").dt.year)
    tron = tron.assign(year=pd.to_datetime(tron.submit_ts, unit="s").dt.year)

    fig, ax = plt.subplots(1, 2, figsize=(7.0, 2.6))
    for w, c, lab in [(eth.window_s, NAVY, "Ethereum"), (tron.window_s, ACCENT, "Tron")]:
        s = w.clip(lower=1).sort_values()
        ax[0].step(s, np.arange(1, len(s) + 1) / len(s), color=c, lw=1.4, label=f"{lab} (n={len(s):,})")
    ax[0].set_xscale("log")
    for t, lbl in [(60, "1 min"), (3600, "1 h"), (86400, "1 d")]:
        ax[0].axvline(t, color=GREY, lw=.6, ls=":")
        ax[0].text(t, 1.03, lbl, ha="center", fontsize=6, color=GREY)
    ax[0].set_xlabel("enforcement window (s, log scale)")
    ax[0].set_ylabel("cumulative share of freezes")
    ax[0].legend(frameon=False, loc="lower right")
    for d, c, lab in [(eth, NAVY, "Ethereum"), (tron, ACCENT, "Tron")]:
        m = d.groupby("year").window_s.median() / 3600
        ax[1].plot(m.index.astype(int), m.values, "o-", color=c, lw=1.4, ms=3.5, label=lab)
    ax[1].set_yscale("log"); ax[1].set_xlabel("year"); ax[1].set_ylabel("median window (hours)")
    ax[1].legend(frameon=False)
    save(fig, "latex/fig-windows.pdf")

    g = grad.reset_index()
    fig, ax = plt.subplots(figsize=(3.4, 2.5))
    xs = np.arange(len(g))
    ax.bar(xs, g.drained_pct.fillna(0), color=ACCENT, width=.6)
    for x, v, n in zip(xs, g.drained_pct.fillna(0), g.n.fillna(0)):
        ax.text(x, v + 1.2, f"n={int(n):,}", ha="center", fontsize=6, color="#333")
    ax.set_xticks(xs); ax.set_xticklabels(g.bucket, fontsize=7)
    ax.set_xlabel("enforcement window length")
    ax.set_ylabel("pre-active addresses draining (%)")
    ax.set_ylim(0, max(55, float(g.drained_pct.max() or 0) + 8))
    ax2 = ax.twinx()
    ax2.plot(xs, g.per_100_active_h.fillna(0), "s--", color=NAVY, lw=1.1, ms=3.5)
    ax2.set_ylabel("drains per 100 active address-hours", color=NAVY, fontsize=6.5)
    ax2.tick_params(axis="y", colors=NAVY, labelsize=7); ax2.grid(False)
    save(fig, "latex/fig-drain-gradient.pdf")

    fig, ax = plt.subplots(figsize=(3.4, 2.4))
    for d, c, lab in [(jb, NAVY, "freeze to burn"), (ju, ACCENT, "freeze to release")]:
        s = d.dropna(subset=["days"]); s = s[s.days >= 0].days.sort_values()
        ax.step(s, np.arange(1, len(s) + 1) / len(s), color=c, lw=1.4, label=f"{lab} (n={len(s):,})")
    ax.set_xscale("symlog", linthresh=1)
    ax.set_xlabel("days after freeze"); ax.set_ylabel("cumulative share")
    ax.legend(frameon=False, loc="lower right")
    save(fig, "latex/fig-lifecycle-data.pdf")

    fig, ax = plt.subplots(figsize=(3.4, 2.3))
    ec, tc = eth.groupby("year").size(), tron.groupby("year").size()
    yrs = sorted(set(ec.index) | set(tc.index))
    ax.bar([y - .2 for y in yrs], [ec.get(y, 0) for y in yrs], width=.4, color=NAVY, label="Ethereum")
    ax.bar([y + .2 for y in yrs], [tc.get(y, 0) for y in yrs], width=.4, color=ACCENT, label="Tron")
    ax.set_xlabel("year"); ax.set_ylabel("addresses blacklisted"); ax.legend(frameon=False)
    ax.set_xticks(yrs); ax.set_xticklabels([str(y) for y in yrs], fontsize=6.5, rotation=45)
    save(fig, "latex/fig-ban-counts.pdf")

def main():
    os.makedirs("results", exist_ok=True)
    eth, tron = load()
    out = {"windows": {"eth": window_stats(eth.window_s, "Ethereum"),
                       "tron": window_stats(tron.window_s, "Tron")}}
    out["windows"]["eth"]["same_block_pct"] = round(100 * float(eth.same_block.mean()), 1)

    d, grad = gradient()
    grad.to_csv("results/table_gradient.csv")
    out["gradient"] = json.loads(grad.reset_index().to_json(orient="records"))
    out["drain"] = {
        "tron_pre_active": int(d.pre_active.sum()),
        "tron_pre_active_pct": round(100 * float(d.pre_active.mean()), 1),
        "tron_in_window_movers": int((d.win_out > 0).sum()),
        "tron_in_window_usd_m": round(float(d.win_out.sum()) / 1e6, 1),
        "note": "cumulative shares are descriptive; longer windows mechanically offer more "
                "opportunity, so per_100_active_h is the exposure-normalised comparison",
    }
    # Per-year medians (the right panel of fig-windows) and the multisig-level series the
    # text quotes; both were previously read off a chart or a notebook.
    ey = pd.to_datetime(eth.submit_ts, unit="s").dt.year
    ty = pd.to_datetime(tron.submit_ts, unit="s").dt.year
    out["by_year"] = {
        "cut": "submission year",
        "eth_median_h": {int(k): round(float(v) / 3600, 2)
                         for k, v in eth.assign(y=ey).groupby("y").window_s.median().items()},
        "eth_n": {int(k): int(v) for k, v in eth.assign(y=ey).groupby("y").size().items()},
        "tron_median_h": {int(k): round(float(v) / 3600, 2)
                          for k, v in tron.assign(y=ty).groupby("y").window_s.median().items()},
        "tron_n": {int(k): int(v) for k, v in tron.assign(y=ty).groupby("y").size().items()},
    }
    msig = pd.read_csv("results/tron_windows_derived.csv")
    out["tron_multisig_all_proposals"] = {
        "executions": int(len(msig)),
        "median_h": round(float(msig.window_s.median()) / 3600, 2),
        "p90_h": round(float(msig.window_s.quantile(.9)) / 3600, 1),
        "share_over_24h": round(100 * float((msig.window_s > 86400).mean()), 1),
        "max_days": round(float(msig.window_s.max()) / 86400, 1),
        "note": "all proposal types, not only blacklistings; never use for per-freeze statistics",
    }
    out["crosschecks"] = {
        "freezes_2025_both_chains": int((ey == 2025).sum() + (ty == 2025).sum()),
        "blocksec_published_2025": 4163,
        "paired_freezes_total": int(len(eth) + len(tron)),
    }

    life, ju, jb = lifecycle()
    out["lifecycle"] = life
    # scripts/derive_drain_tables.py owns the per-freeze drain tables and the Ethereum drain
    # series; merge its block so results/outputs.json is the single file the manuscript and
    # the stale-number sweep quote from. Run that script first.
    try:
        with open("results/drain_summary.json") as f:
            out["drain_detail"] = json.load(f)
    except FileNotFoundError:
        out["drain_detail"] = None
        print("WARNING: results/drain_summary.json absent — run scripts/derive_drain_tables.py "
              "first; outputs.json will carry no Ethereum drain block")
    pd.DataFrame([out["windows"]["eth"], out["windows"]["tron"]]).to_csv("results/table_windows.csv", index=False)
    # Keep the CSV machine-readable: the two by-year series are dicts, so they go to their
    # own long-format file rather than being repr'd into a cell.
    scalars = {k: v for k, v in life.items() if not isinstance(v, dict)}
    pd.DataFrame({"metric": list(scalars), "value": list(scalars.values())}).to_csv(
        "results/table_lifecycle.csv", index=False)
    series = [{"series": name, "year": int(y), "value": v}
              for name in ("eth_burn_usd_m_by_year", "eth_releases_by_year")
              for y, v in sorted(life[name].items())]
    pd.DataFrame(series).to_csv("results/table_lifecycle_by_year.csv", index=False)
    figures(eth, tron, grad, ju, jb)
    with open("results/outputs.json", "w") as f:
        json.dump(out, f, indent=2)
    print(json.dumps(out["windows"], indent=2))
    print("\ngradient (pre-submission activity only):")
    print(grad.to_string())
    print("\n-> results/outputs.json, table_*.csv, latex/fig-*.pdf")

if __name__ == "__main__":
    main()

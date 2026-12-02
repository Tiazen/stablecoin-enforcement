#!/usr/bin/env python3
"""Diagnose the anomalies a reader will notice in the window/lifecycle tables.

Read-only over derived CSVs. Writes results/anomaly_diagnostics.json and prints a
human-readable digest. Each block answers one question about those tables.
"""
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "anomaly_diagnostics.json"
D = {}


def yr(s):
    return pd.to_datetime(s, unit="s", utc=True).dt.year


eth = pd.read_csv(ROOT / "results/eth_windows_derived.csv")
# Freeze-level Tron series (8,273 blacklist freezes). results/tron_windows_derived.csv is the
# multisig-level series (10,631 executions of all proposal types) and must not be used here.
tron = pd.read_csv(ROOT / "data/tron_freeze_windows_input.csv")
eth["h"] = eth.window_s / 3600.0
tron["h"] = tron.window_s / 3600.0

# --- A. Ethereum p90 = 337 h: is the tail a few identifiable batches? ----------
p90 = eth.h.quantile(0.90)
tail = eth[eth.h >= p90].copy()
tail["submit_day"] = pd.to_datetime(tail.submit_ts, unit="s", utc=True).dt.date
by_sub = tail.groupby("submit_ts").size().sort_values(ascending=False)
by_exec = tail.groupby("exec_ts").size().sort_values(ascending=False)
D["eth_p90"] = {
    "p90_hours": round(float(p90), 1),
    "n_at_or_above_p90": int(len(tail)),
    "n_total": int(len(eth)),
    "distinct_submit_ts_in_tail": int(tail.submit_ts.nunique()),
    "distinct_exec_ts_in_tail": int(tail.exec_ts.nunique()),
    "largest_shared_submission_batches": [
        {"submit_ts": int(t), "n": int(n),
         "date": str(pd.to_datetime(t, unit="s", utc=True).date())}
        for t, n in by_sub.head(8).items() if n > 1
    ],
    "largest_shared_execution_batches": [
        {"exec_ts": int(t), "n": int(n),
         "date": str(pd.to_datetime(t, unit="s", utc=True).date())}
        for t, n in by_exec.head(8).items() if n > 1
    ],
    "share_of_tail_in_multi_freeze_submissions": round(
        float((tail.groupby("submit_ts").size() > 1).reindex(tail.submit_ts).mean()), 3),
    "tail_by_year": {int(k): int(v) for k, v in yr(tail.submit_ts).value_counts().sort_index().items()},
}

# --- B. Median window by year, both chains (submission-year cut) --------------
for name, df in (("eth", eth), ("tron", tron)):
    g = df.assign(y=yr(df.submit_ts)).groupby("y").h
    D[f"{name}_window_by_year"] = {
        int(y): {"n": int(g.size()[y]), "median_h": round(float(g.median()[y]), 3),
                 "median_min": round(float(g.median()[y]) * 60, 1),
                 "p90_h": round(float(g.quantile(0.9)[y]), 2), "max_h": round(float(g.max()[y]), 2)}
        for y in g.size().index
    }
    # execution-year cut, to show the choice of cut is not load-bearing
    ge = df.assign(y=yr(df.exec_ts)).groupby("y").h
    D[f"{name}_window_by_exec_year"] = {
        int(y): {"n": int(ge.size()[y]), "median_h": round(float(ge.median()[y]), 3)}
        for y in ge.size().index
    }

# 2018 Ethereum: what drives the spike?
e18 = eth[yr(eth.submit_ts) == 2018].sort_values("h", ascending=False)
D["eth_2018_detail"] = {
    "n": int(len(e18)),
    "median_h": round(float(e18.h.median()), 2),
    "top_windows_h": [round(float(x), 1) for x in e18.h.head(10)],
    "share_over_30d": round(float((e18.h > 720).mean()), 3),
    "distinct_submit_ts": int(e18.submit_ts.nunique()),
    "distinct_exec_ts": int(e18.exec_ts.nunique()),
}

# --- C. Ban counts by year, both chains ---------------------------------------
added_e = pd.read_csv(ROOT / "data/eth_added.csv")
tb = pd.read_csv(ROOT / "data/tron_blacklist_events.csv")
added_t = tb[tb.event == "AddedBlackList"]
D["bans_by_year"] = {
    "eth": {int(k): int(v) for k, v in yr(added_e.ts).value_counts().sort_index().items()},
    "tron": {int(k): int(v) for k, v in yr(added_t.ts).value_counts().sort_index().items()},
}
# Tron bans per executing transaction: batching or one-per-tx?
t_per_tx = added_t.groupby("tx_hash").size()
D["tron_ban_batching"] = {
    "events": int(len(added_t)),
    "distinct_tx": int(t_per_tx.size),
    "mean_bans_per_tx": round(float(t_per_tx.mean()), 3),
    "max_bans_per_tx": int(t_per_tx.max()),
    "share_of_events_in_multi_ban_tx": round(float((t_per_tx[added_t.tx_hash].values > 1).mean()), 3),
}
e_per_tx = added_e.groupby("tx_hash").size()
D["eth_ban_batching"] = {
    "events": int(len(added_e)),
    "distinct_tx": int(e_per_tx.size),
    "mean_bans_per_tx": round(float(e_per_tx.mean()), 3),
    "max_bans_per_tx": int(e_per_tx.max()),
}

# Pairing: which ban years fail to pair with a multisig proposal? Compare by EXECUTION year,
# since a ban's timestamp is its execution. Addresses cannot be joined directly: the Tron
# blacklist log carries hex addresses and the window table base58.
D["pairing_by_exec_year"] = {}
for name, adds, win in (("eth", added_e, eth), ("tron", added_t, tron)):
    bans = yr(adds.ts).value_counts().sort_index()
    paired = yr(win.exec_ts).value_counts().sort_index()
    years = sorted(set(bans.index) | set(paired.index))
    D["pairing_by_exec_year"][name] = {
        int(y): {"bans": int(bans.get(y, 0)), "paired": int(paired.get(y, 0)),
                 "unpaired": int(bans.get(y, 0) - paired.get(y, 0))}
        for y in years
    }

# --- D. 2025 release surge and destruction surge (Ethereum) -------------------
rem = pd.read_csv(ROOT / "data/eth_removed.csv")
des = pd.read_csv(ROOT / "data/eth_destroyed.csv")
rem["y"] = yr(rem.ts)
des["y"] = yr(des.ts)
r25 = rem[rem.y == 2025]
r_per_tx = r25.groupby("tx_hash").size().sort_values(ascending=False)
D["eth_releases"] = {
    "by_year": {int(k): int(v) for k, v in rem.y.value_counts().sort_index().items()},
    "2025_n": int(len(r25)),
    "2025_distinct_tx": int(r_per_tx.size),
    "2025_max_per_tx": int(r_per_tx.max()) if len(r25) else 0,
    "2025_top_tx": [{"tx": t, "n": int(n)} for t, n in r_per_tx.head(5).items()],
    "2025_distinct_days": int(pd.to_datetime(r25.ts, unit="s", utc=True).dt.date.nunique()),
    "2025_top_days": [
        {"date": str(d), "n": int(n)} for d, n in
        pd.to_datetime(r25.ts, unit="s", utc=True).dt.date.value_counts().head(5).items()
    ],
}
des["usd"] = pd.to_numeric(des.amount_raw, errors="coerce") / 1e6
d25 = des[des.y == 2025].sort_values("usd", ascending=False)
D["eth_destruction"] = {
    "by_year_usd_m": {int(k): round(float(v) / 1e6, 1) for k, v in des.groupby("y").usd.sum().items()},
    "2025_n": int(len(d25)),
    "2025_total_usd_m": round(float(d25.usd.sum()) / 1e6, 1),
    "2025_top10_usd_m": [round(float(x) / 1e6, 2) for x in d25.usd.head(10)],
    "2025_top10_share": round(float(d25.usd.head(10).sum() / d25.usd.sum()), 3),
    "2025_top1_share": round(float(d25.usd.iloc[0] / d25.usd.sum()), 3),
    "2025_distinct_tx": int(d25.tx_hash.nunique()),
}

# --- D2. Tron block quantisation and the recent sub-two-minute mode -----------
w = tron.window_s.dropna().astype("int64")
sub_incl = tron[tron.window_s <= 120]
sub_strict = tron[tron.window_s < 120]
D["tron_quantisation"] = {
    "share_divisible_by_3": round(float((w % 3 == 0).mean()), 4),
    "n": int(len(w)),
    "top_small_values_s": {int(k): int(v) for k, v in
                           tron.window_s[tron.window_s <= 120].value_counts().head(6).items()},
    "n_in_57_96s_band": int(((tron.window_s >= 57) & (tron.window_s <= 96)).sum()),
    "n_exactly_60s": int((tron.window_s == 60).sum()),
    "n_exactly_60s_in_2026": int((yr(tron.submit_ts)[tron.window_s == 60] == 2026).sum()),
    "sub_120s_inclusive": {"n": int(len(sub_incl)),
                           "by_year": {int(k): int(v) for k, v in
                                       yr(sub_incl.submit_ts).value_counts().sort_index().items()}},
    "sub_120s_strict": {"n": int(len(sub_strict)),
                        "by_year": {int(k): int(v) for k, v in
                                    yr(sub_strict.submit_ts).value_counts().sort_index().items()}},
}

# --- E. Tron activity coverage and the >7 d bucket ----------------------------
tw = pd.read_csv(ROOT / "data/tron_freeze_windows_input.csv")
tr = pd.read_csv(ROOT / "data/tron_drain_transfers.csv")
tr = tr[tr.type == "Transfer"].drop_duplicates(subset=["tx_id", "from", "to", "value"])
active = set(tr["from"]) | set(tr["to"])
tw["active"] = tw.address.isin(active)
bins = [(0, 60, "<1min"), (60, 3600, "1min-1h"), (3600, 86400, "1-24h"),
        (86400, 604800, "1-7d"), (604800, 10**12, ">7d")]


def bucket(w):
    for lo, hi, name in bins:
        if lo <= w < hi:
            return name
    return "?"


tw["bucket"] = tw.window_s.map(bucket)
g = tw.groupby("bucket")
D["tron_activity_by_bucket"] = {
    b: {"n_freezes": int(g.size()[b]), "n_active": int(g.active.sum()[b]),
        "activity_share": round(float(g.active.mean()[b]), 4)}
    for b in g.size().index
}
D["tron_activity_overall"] = {
    "n": int(len(tw)), "n_active": int(tw.active.sum()),
    "share": round(float(tw.active.mean()), 4),
    "transfers_rows_used": int(len(tr)),
}
# Sender-only activity, the restrictive predicate, for comparison with the inclusive one
senders = set(tr["from"])
tw["active_out"] = tw.address.isin(senders)
D["tron_activity_overall"]["n_active_sender_only"] = int(tw.active_out.sum())
D["tron_activity_overall"]["share_sender_only"] = round(float(tw.active_out.mean()), 4)
# Which predicate reproduces which published figure? The window-scoped predicates below are
# RETIRED: conditioning on an interval that contains the outcome window makes every draining
# address active by construction. The canonical predicate is pre-submission only.
bounds = tw.set_index("address")[["submit_ts", "exec_ts"]]
long = pd.concat([tr[["from", "ts"]].rename(columns={"from": "addr"}),
                  tr[["to", "ts"]].rename(columns={"to": "addr"})]).join(bounds, on="addr", how="inner")
in_bounds = long[(long.ts >= long.submit_ts - 86400) & (long.ts <= long.exec_ts + 3600)]
D["tron_activity_predicates"] = {
    "any_fetched_transfer_either_side": int(tw.active.sum()),
    "sender_only_any_fetched": int(tw.active_out.sum()),
    "either_side_within_submit_minus_24h_to_exec_plus_1h": int(in_bounds.addr.nunique()),
    "either_side_strictly_inside_window": int(
        long[(long.ts >= long.submit_ts) & (long.ts <= long.exec_ts)].addr.nunique()),
    "pre_submission_only_canonical": int(
        long[(long.ts >= long.submit_ts - 86400) & (long.ts < long.submit_ts)].addr.nunique()),
    # Retired. The published 3,074 is not reproducible: it deduplicated transfers globally on
    # (tx_id, from, to, value) and then grouped by the per-address fetch key, which deletes the
    # second freeze target's only copy of a shared transfer. Clean recomputation is 3,114.
    "retired_window_scoped_published": 3074,
    "denominator": int(len(tw)),
}
# Re-ban / repeat targets: does the same address appear more than once?
D["tron_repeat_targets"] = {
    "distinct_addresses": int(tw.address.nunique()),
    "rows": int(len(tw)),
}

OUT.write_text(json.dumps(D, indent=2))
print(json.dumps(D, indent=2))

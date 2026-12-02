#!/usr/bin/env python3
"""Per-freeze drain tables for both chains, and the Ethereum drain series.

SCOPE. This script does exactly three things and claims nothing more:

  1. Reconstructs, per freeze, the USDT outflow inside the enforcement window and in the
     24 h before submission, on Ethereum and on Tron.
  2. Reconstructs the Ethereum USDT balance at submission and the transfer-history
     coverage of the freeze set.
  3. Emits the Ethereum drain-by-window-length series.

It does NOT compute enforcement-window statistics, the Tron drain gradient, the freeze
lifecycle, the drain taxonomy, or any figure. Those live in scripts/make_outputs.py and
scripts/classify_drain.py. It replaces the deleted scripts/analyze.py, whose docstring
claimed to reproduce every empirical result while deriving windows from a third-party
`ts` column that was shown not to be a submission time.

Inputs (first-party only)
  results/eth_windows_derived.csv     scripts/derive_eth_windows.py
  data/tron_freeze_windows_input.csv  scripts/derive_tron_freeze_windows.py
  data/tron_drain_transfers.csv       scripts/fetch_tron_drain.py
  data/eth_histories/                 scripts/fetch_eth_histories.py, under the first
                                      reading's rule of scripts/eth_histories.py

Outputs
  results/drain_eth_final.csv    per-freeze Ethereum table
  results/drain_tron_final.csv   per-freeze Tron table
  results/table_drain_eth.csv    Ethereum drain by window bucket
  results/drain_summary.json     scalars; merged into results/outputs.json by make_outputs.py

Run: python3 scripts/derive_drain_tables.py
"""
import json
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eth_histories

USDT_DEC = 1e6
PRE_S = 24 * 3600
# Strict lower-closed / upper-open buckets. A window of exactly 60 s is a 20-block Tron
# quorum, not a sub-minute one; an inclusive edge here doubled the sub-minute bucket.
EDGES = [0.0, 60.0, 3600.0, 86400.0, 7 * 86400.0, float("inf")]
LABELS = ["<1min", "1min-1h", "1-24h", "1-7d", ">7d"]

# DEDUPLICATION / GROUPING PAIRING RULE — the trap this script exists to avoid.
# Both transfer stores are keyed by the address the history was fetched FOR, so one
# on-chain transfer between two freeze targets is stored twice, once under each. The
# dedupe key and the grouping key must therefore agree:
#   global dedupe (tx, from, to, value)  MUST pair with grouping on from/to
#   address-qualified dedupe             MUST pair with grouping on the fetch key
# Mixing them is silently wrong in both directions. Grouping by from/to over an
# address-qualified store double-counts every freeze-target-to-freeze-target transfer
# (on Ethereum: 1,875 such rows, inflating in-window outflow by ~36%). Grouping by the
# fetch key over a globally deduped store deletes the second address's only copy and
# empties its activity record. This script uses the first pairing throughout.


def strict_bucket(w):
    for k in range(len(LABELS)):
        if EDGES[k] <= w < EDGES[k + 1]:
            return LABELS[k]
    return LABELS[-1]


def bucketed(frame):
    return pd.Categorical(frame.window_s.map(strict_bucket), LABELS, ordered=True)


def flows(group_out, group_in, burns, addr, submit_ts, exec_ts, want_balance):
    """Outflow in [submit, exec], outflow in [submit-24h, submit), and pre-submission balance."""
    o = group_out.get(addr)
    i = group_in.get(addr) if want_balance else None
    if o is None:
        win, win_txs, pre = 0.0, 0, 0.0
    else:
        m = (o.ts >= submit_ts) & (o.ts <= exec_ts)
        win = float(o.loc[m, "value"].sum()) / USDT_DEC
        win_txs = int(m.sum())
        p = (o.ts >= submit_ts - PRE_S) & (o.ts < submit_ts)
        pre = float(o.loc[p, "value"].sum()) / USDT_DEC
    bal = None
    if want_balance:
        credit = float(i.loc[i.ts < submit_ts, "value"].sum()) if i is not None else 0.0
        debit = float(o.loc[o.ts < submit_ts, "value"].sum()) if o is not None else 0.0
        # destroyBlackFunds zeroes a balance and emits no Transfer, so an address frozen,
        # burned and re-frozen reconstructs with the burned amount still in it. Subtract
        # every burn that landed before this submission.
        b = burns.get(addr)
        burned = float(b[b.ts < submit_ts].amount.sum()) if b is not None else 0.0
        bal = (credit - debit - burned) / USDT_DEC
    return win, win_txs, pre, bal


def prior_burns():
    """Per-address DestroyedBlackFunds amounts, for the balance correction above."""
    dst = pd.read_csv("data/eth_destroyed.csv")
    dst["address"] = dst.address.str.lower()
    dst["amount"] = pd.to_numeric(dst.amount_raw, errors="coerce").fillna(0)
    dst["ts"] = pd.to_numeric(dst.ts, errors="coerce")
    return {a: g[["ts", "amount"]] for a, g in dst.groupby("address")}


def active_index(frame, left, right):
    """Timestamps at which each address appears on either side of a transfer."""
    stacked = pd.concat([frame[[left, "ts"]].rename(columns={left: "a"}),
                         frame[[right, "ts"]].rename(columns={right: "a"})])
    return {a: g.ts.values for a, g in stacked.groupby("a")}


def tron():
    windows = pd.read_csv("data/tron_freeze_windows_input.csv")
    raw = pd.read_csv("data/tron_drain_transfers.csv")
    # TronGrid interleaves Approval events (2^256-1 allowances) into the transfer endpoint,
    # and failed pages leave rows with every field blank but `address`. Both drop here.
    tf = raw[raw["type"] == "Transfer"].copy()
    tf["value"] = pd.to_numeric(tf["value"], errors="coerce").fillna(0)
    tf["ts"] = pd.to_numeric(tf["ts"], errors="coerce")
    tf = tf.dropna(subset=["ts"])
    # (tx_id, from, to, value) is NOT a provably unique key on Tron: one transaction can
    # emit several identical USDT Transfer logs and TronGrid's TRC20 endpoint exposes no log
    # index, so deduplicating on it could delete genuine transfers. Deduplicate on the whole
    # row instead, which removes only exact pagination re-fetches, and group outflow by the
    # fetch key with a role filter — the address-qualified half of the pairing rule above.
    # Measured on this store: 8 within-address duplicate rows, all byte-identical, together
    # worth $133.9k of $169.3M. Both pairings give 502 movers / $169.3M / 7,641 transfers, so
    # no reported number turns on this choice; the safer key is used because it cannot delete
    # a real transfer. The residual limitation stands: without a log index, two genuinely
    # identical logs in one transaction are indistinguishable from a re-fetch.
    tf = tf.drop_duplicates()

    out_g = {a: g[g["from"] == a] for a, g in tf.groupby("address")}
    # The activity predicate is an indicator over either-side membership, so transfer
    # multiplicity cannot affect it; it is computed over the pooled store.
    act = active_index(tf, "from", "to")
    rows = []
    for r in windows.itertuples():
        win, win_txs, pre, _ = flows(out_g, {}, {}, r.address, r.submit_ts, r.exec_ts, False)
        seen = act.get(r.address)
        pre_active = bool(seen is not None
                          and ((seen >= r.submit_ts - PRE_S) & (seen < r.submit_ts)).any())
        rows.append((r.address, float(r.window_s), win, pre, win_txs, pre_active))
    d = pd.DataFrame(rows, columns=["addr", "window_s", "win_out", "pre24_out",
                                    "win_txs", "pre_active"])
    d.to_csv("results/drain_tron_final.csv", index=False)
    return d


def ethereum():
    windows = pd.read_csv("results/eth_windows_derived.csv")
    windows["address"] = windows.address.str.lower()
    # The first reading's rule, so the published tables stay what they were.
    tf = pd.DataFrame(
        [(a, r["ts"], r["tx_hash"], r["from"], r["to"], r["value_raw"])
         for a, rows in eth_histories.first_reading() for r in rows],
        columns=["address", "ts", "hash", "from_address", "to_address", "value"])
    fetched = set(tf.address)                      # coverage is a property of the fetch list
    tf = tf.dropna(subset=["ts"])
    tf = tf.drop_duplicates(subset=["hash", "from_address", "to_address", "value"])

    out_g = {a: g for a, g in tf.groupby("from_address")}
    in_g = {a: g for a, g in tf.groupby("to_address")}
    act = active_index(tf, "from_address", "to_address")
    burns = prior_burns()
    rows = []
    for r in windows.itertuples():
        win, _, pre, bal = flows(out_g, in_g, burns, r.address, r.submit_ts, r.exec_ts, True)
        seen = act.get(r.address)
        rows.append((r.address, int(r.window_s), r.address in fetched, win, pre, bal,
                     seen is not None,
                     bool(seen is not None
                          and ((seen >= r.submit_ts - PRE_S) & (seen < r.submit_ts)).any())))
    d = pd.DataFrame(rows, columns=["addr", "window_s", "covered", "win_out", "pre24_out",
                                    "bal_at_sub", "any_activity", "pre_active"])
    d.to_csv("results/drain_eth_final.csv", index=False)
    return d


def eth_series(d):
    d = d.assign(bucket=bucketed(d))
    rows = []
    for bucket, x in d.groupby("bucket", observed=True):
        cov = x[x.covered]
        funded = cov[cov.bal_at_sub > 1]
        pre = cov[cov.pre_active]
        hours = float(pre.window_s.sum()) / 3600
        rows.append({
            "bucket": bucket,
            "freezes": len(x),
            "covered": len(cov),
            "funded_at_submission": len(funded),
            "pre_active": len(pre),
            "drain_events_pre_active": int((pre.win_out > 0).sum()),
            "exposure_active_h": round(hours, 2),
            "drained_pct_of_funded": round(100 * float((funded.win_out > 0).mean()), 1) if len(funded) else None,
            "drained_pct_of_pre_active": round(100 * float((pre.win_out > 0).mean()), 1) if len(pre) else None,
            # exposure normalisation: a longer window mechanically offers more opportunity,
            # so the cumulative share above is descriptive only. Read this column next to
            # drain_events_pre_active: the sub-minute bucket carries a single event.
            "per_100_active_h": round(100 * int((pre.win_out > 0).sum()) / hours, 2) if hours > 0 else None,
            "usd_m": round(float(x.win_out.sum()) / 1e6, 1),
        })
    table = pd.DataFrame(rows)
    table.to_csv("results/table_drain_eth.csv", index=False)
    return table


def main():
    os.makedirs("results", exist_ok=True)
    t = tron()
    e = ethereum()
    series = eth_series(e)
    cov = e[e.covered]

    summary = {
        "tron": {
            "freezes": int(len(t)),
            "movers_in_window": int((t.win_out > 0).sum()),
            "movers_in_window_pct": round(100 * float((t.win_out > 0).mean()), 1),
            "usd_in_window_m": round(float(t.win_out.sum()) / 1e6, 1),
            "transfers_in_window": int(t.win_txs.sum()),
            "movers_pre24h": int((t.pre24_out > 0).sum()),
            "movers_pre24h_pct": round(100 * float((t.pre24_out > 0).mean()), 1),
            "usd_pre24h_m": round(float(t.pre24_out.sum()) / 1e6, 1),
            "pre_active": int(t.pre_active.sum()),
            "pre_active_pct": round(100 * float(t.pre_active.mean()), 1),
        },
        "eth": {
            "freezes": int(len(e)),
            "covered": int(cov.shape[0]),
            "covered_pct": round(100 * float(e.covered.mean()), 1),
            "any_activity": int(e.any_activity.sum()),
            "movers_in_window": int((cov.win_out > 0).sum()),
            "movers_in_window_pct_of_covered": round(100 * float((cov.win_out > 0).mean()), 1),
            "usd_in_window_m": round(float(cov.win_out.sum()) / 1e6, 1),
            "movers_pre24h": int((cov.pre24_out > 0).sum()),
            "movers_pre24h_pct_of_covered": round(100 * float((cov.pre24_out > 0).mean()), 1),
            "usd_pre24h_m": round(float(cov.pre24_out.sum()) / 1e6, 1),
            "balance_at_submission_m": round(float(cov.bal_at_sub.sum()) / 1e6, 1),
            "pre_active": int(cov.pre_active.sum()),
            "pre_active_pct_of_covered": round(100 * float(cov.pre_active.mean()), 1),
            "series": json.loads(series.to_json(orient="records")),
        },
        "limits": [
            "Coverage is not randomly missing: 562 Ethereum freezes have no fetched transfer "
            "history, so every Ethereum share is conditional on coverage.",
            "The Tron store is window-scoped, so no Tron balance at submission exists and no "
            "Tron drain fraction of holdings can be computed.",
            "An address with no observed transfer is unobserved, not dormant.",
            "Cumulative drain shares rise with window length partly because longer windows "
            "offer more opportunity; per_100_active_h is the exposure-normalised comparison.",
        ],
    }
    with open("results/drain_summary.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps({k: v for k, v in summary["tron"].items()}, indent=2))
    print(json.dumps({k: v for k, v in summary["eth"].items() if k != "series"}, indent=2))
    print(series.to_string(index=False))
    print("\n-> results/drain_{eth,tron}_final.csv, results/table_drain_eth.csv, "
          "results/drain_summary.json")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Regression check for page-boundary log loss in the Ethereum event fetchers.

The bug this pins: scripts/fetch_eth_events.py paginated with fromBlock = last_block + 1,
so whenever a 1000-log page boundary fell inside a block, the rest of that block's logs
were dropped silently. Block 25,400,387 carries seven AddedBlackList logs and the file had
six; the missing freeze target was absent from every downstream table with no error anywhere.

Two layers, because the cheap one runs everywhere:

  OFFLINE (always) — the structural invariants whose absence allowed the loss:
      * a log_index column exists and is complete; without it a partial block cannot even
        be detected, let alone deduplicated
      * (tx_hash, log_index) is unique, so a resume that re-reads a block is idempotent
      * log_index parses as an integer >= 0. Etherscan returns "0x" rather than "0x0" for
        index zero, which int(x, 16) rejects, so a fetcher that mishandles it silently
        drops exactly the first log of a block.

  ONLINE (only with ETHERSCAN_API_KEY) — the direct check requested: for each stream, query
      the single highest block present and assert our row count for that block equals what
      the chain returns. A truncating paginator fails here by construction, because the
      block it truncates is the last one it wrote.

  BEHAVIOURAL (always) — two groups that pin, on shipped numbers rather than on source
      text, defects that were fixed and could be reverted silently:
        A. the lifecycle cohorts must equal the chain-ordered recomputation and must NOT
           equal the `ts`-keyed recomputation that discards same-timestamp exits
        B. the multisig census must stay complete, and every AddedBlackList event must
           still pair into results/eth_windows_derived.csv

Run: python3 scripts/verify_event_coverage.py      (add a key for the online layer)
Exit status 0 if every check passes, 1 otherwise.
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lifecycle_order                                   # noqa: E402  sibling module, not a package

DAY = 86400

USDT = "0xdAC17F958D2ee523a2206206994597C13D831ec7"
STREAMS = {
    "data/eth_added.csv": "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc",
    "data/eth_removed.csv": "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c",
    "data/eth_destroyed.csv": "0x61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6",
}

# Group A: shipped cohorts, the chain-ordered truth, and the `ts`-keyed defect they must not
# equal. Counts are {rows, censored, released, destroyed}.
COHORTS = {
    "ethereum": "results/lifecycle_cohort_ethereum.csv",
    "tron": "results/lifecycle_cohort_tron.csv",
}
SURVIVAL = "results/lifecycle_survival.json"
EXPECT_ORDERED = {
    "ethereum": {"rows": 3099, 0: 1585, 1: 335, 2: 1179, "day0_destroyed": 17},
    "tron": {"rows": 8272, 0: 6179, 1: 964, 2: 1129, "day0_destroyed": 2},
}
# The defect, must NOT be shipped. Tron was {rows 8271, censored 6180} while follow-up ended
# at the last event of either chain: the address frozen at that instant had zero follow-up.
EXPECT_TS_KEYED = {
    "ethereum": {"rows": 3099, 0: 1602, 1: 335, 2: 1162},
    "tron": {"rows": 8272, 0: 6181, 1: 964, 2: 1127},
}

# Group B: the authoritative multisig census and its two lossy provenance sidecars.
CENSUS = "data/eth_multisig_events.csv"
CENSUS_EXPECT = {"Submission": 5693, "Execution": 5338}
SIDECARS = {"Submission": "data/eth_multisig_submissions.csv",
            "Execution": "data/eth_multisig_executions.csv"}
WINDOWS = "results/eth_windows_derived.csv"
ADDED = "data/eth_added.csv"


def logs_in_block(topic, block, key):
    url = "https://api.etherscan.io/v2/api?chainid=1&" + urllib.parse.urlencode({
        "module": "logs", "action": "getLogs", "address": USDT,
        "fromBlock": block, "toBlock": block, "topic0": topic, "apikey": key})
    with urllib.request.urlopen(url, timeout=30) as r:
        body = json.load(r)
    if body.get("status") == "0" and "No records" in str(body.get("message", "")):
        return 0
    result = body.get("result")
    if not isinstance(result, list):
        raise RuntimeError(f"unexpected response for block {block}: {body.get('message')}")
    return len(result)


def ts_keyed_spells(ev, snapshot):
    """The defect, reimplemented here so the check does not depend on the fixed module.

    Keys entry and exit on `ts` alone: an exit sharing its ban's timestamp fails `> t0`
    and vanishes, and `min(ts)` can pick a release that predates the first ban.
    """
    t0 = ev[ev.event == "add"].groupby("address").ts.min()
    rel = ev[ev.event == "rem"].groupby("address").ts.min().reindex(t0.index)
    des = ev[ev.event == "des"].groupby("address").ts.min().reindex(t0.index)
    rel, des = rel.where(rel > t0), des.where(des > t0)   # NaN out ties and pre-ban events
    rs, ds = ((rel - t0) / DAY).fillna(np.inf), ((des - t0) / DAY).fillna(np.inf)
    reached = np.isfinite(np.fmin(rs, ds))
    code = np.where(~reached, 0, np.where(rs < ds, 1, 2))
    time_ = np.where(~reached, (snapshot - t0) / DAY, np.fmin(rs, ds))
    out = pd.DataFrame({"address": t0.index, "time": np.asarray(time_, float),
                        "code": np.asarray(code, int)})
    return out[out.time > 0].sort_values("address").reset_index(drop=True)


def shape(cohort):
    """Row count plus per-code counts, the fingerprint the cohorts are compared on."""
    counts = cohort.code.value_counts()
    out = {"rows": len(cohort)}
    out.update({c: int(counts.get(c, 0)) for c in (0, 1, 2)})
    return out


def group_a(bad):
    """Lifecycle cohorts: equal to the chain-ordered recomputation, unequal to the defect."""
    checks = 0
    ledgers = {"ethereum": lifecycle_order.load_eth(ROOT),
               "tron": lifecycle_order.load_tron(ROOT)}
    if not os.path.exists(ROOT / SURVIVAL):
        bad.append(f"{SURVIVAL}: absent — the per-chain snapshot cannot be read")
        return checks
    # Follow-up ends at each chain's verified snapshot block, not at a shared last event.
    with open(ROOT / SURVIVAL) as fh:
        snapshots = {row["chain"].lower(): int(row["snapshot"]) for row in json.load(fh)}
    for chain, ev in ledgers.items():
        want = EXPECT_ORDERED[chain]
        snapshot = snapshots[chain]
        ordered = lifecycle_order.spells(ev, snapshot)
        defect = ts_keyed_spells(ev, snapshot)
        path = COHORTS[chain]
        checks += 5

        if int(ev.ts.max()) > snapshot:
            bad.append(f"{chain}: the event ledger holds an event after the snapshot "
                       f"{snapshot} recorded in {SURVIVAL}")

        got = shape(ordered)
        if got != {k: v for k, v in want.items() if k != "day0_destroyed"}:
            bad.append(f"{path}: chain-ordered recomputation drifted, {got} not {want}")
        if shape(defect) != EXPECT_TS_KEYED[chain]:
            bad.append(f"{path}: the `ts`-keyed defect no longer reproduces as "
                       f"{EXPECT_TS_KEYED[chain]}, got {shape(defect)}")

        if not os.path.exists(ROOT / path):
            bad.append(f"{path}: absent")
            continue
        ship = shape(pd.read_csv(ROOT / path))
        if ship != got:
            bad.append(f"{path}: shipped cohort {ship} does not match the chain-ordered "
                       f"recomputation {got}")
        if ship == shape(defect):
            bad.append(f"{path}: shipped cohort matches the `ts`-keyed recomputation "
                       f"{ship} — same-timestamp exits have been dropped again")

        s = pd.read_csv(ROOT / path)
        day0 = int(((s.time == 0) & (s.code == 2)).sum())
        if day0 != want["day0_destroyed"]:
            bad.append(f"{path}: {day0} same-block burns at day 0, expected "
                       f"{want['day0_destroyed']}")
    return checks


def group_b(bad):
    """Multisig census completeness, and one derived window per AddedBlackList event."""
    checks = 0
    if not os.path.exists(ROOT / CENSUS):
        bad.append(f"{CENSUS}: absent — the authoritative multisig census is missing")
        return checks
    census = pd.read_csv(ROOT / CENSUS)
    for event, want in CENSUS_EXPECT.items():
        checks += 1
        got = int((census.event == event).sum())
        if got != want:
            bad.append(f"{CENSUS}: {got} {event} rows, expected {want}")
    checks += 1
    dupes = int(census.duplicated(subset=["tx_hash", "log_index"]).sum())
    if dupes:
        bad.append(f"{CENSUS}: {dupes} duplicate (tx_hash, log_index) census rows")

    checks += 1
    if not os.path.exists(ROOT / WINDOWS) or not os.path.exists(ROOT / ADDED):
        bad.append(f"{WINDOWS}: absent")
        return checks
    w, added = pd.read_csv(ROOT / WINDOWS), pd.read_csv(ROOT / ADDED)
    if len(w) != len(added):
        bad.append(f"{WINDOWS}: {len(w)} rows for {len(added)} AddedBlackList events — "
                   f"short by {len(added) - len(w)}; a lossy refetch dropped a Submission")
    checks += 2
    off = int((w.window_s != w.exec_ts - w.submit_ts).sum())
    if off:
        bad.append(f"{WINDOWS}: {off} rows where window_s != exec_ts - submit_ts")
    neg = int((w.window_s < 0).sum())
    if neg:
        bad.append(f"{WINDOWS}: {neg} rows with a negative window")

    for event, path in SIDECARS.items():                  # provenance only, reported not failed
        if os.path.exists(ROOT / path):
            short = int((census.event == event).sum()) - len(pd.read_csv(ROOT / path))
            print(f"  note {path}: {short} rows short of the census "
                  f"({event}) — lossy sidecar, kept for provenance only")
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true",
                        help="never query a provider, even if credentials are present")
    args = parser.parse_args(argv)
    bad = []
    checks = 0
    for path, topic in STREAMS.items():
        if not os.path.exists(path):
            bad.append(f"{path}: absent")
            continue
        d = pd.read_csv(path)
        checks += 3

        if "log_index" not in d.columns:
            bad.append(f"{path}: no log_index column — page-boundary loss is undetectable")
            continue
        if d.log_index.isna().any():
            bad.append(f"{path}: {int(d.log_index.isna().sum())} rows with no log_index")
        idx = pd.to_numeric(d.log_index, errors="coerce")
        if idx.isna().any() or (idx < 0).any():
            bad.append(f"{path}: log_index does not parse as a non-negative integer "
                       f"(check the Etherscan '0x' vs '0x0' case for index zero)")
        dupes = int(d.duplicated(subset=["tx_hash", "log_index"]).sum())
        if dupes:
            bad.append(f"{path}: {dupes} duplicate (tx_hash, log_index) rows — a resume is "
                       f"not idempotent")

    checks += group_a(bad)
    checks += group_b(bad)

    key = os.environ.get("ETHERSCAN_API_KEY")
    if args.offline:
        print("note: --offline — skipping the single-block chain comparison")
    elif not key:
        print("note: ETHERSCAN_API_KEY unset — skipping the single-block chain comparison")
    else:
        for path, topic in STREAMS.items():
            if not os.path.exists(path):
                continue
            d = pd.read_csv(path)
            block = int(d.block.max())
            ours = int((d.block == block) .sum())
            checks += 1
            try:
                theirs = logs_in_block(topic, block, key)
            except Exception as exc:                      # network or rate limit
                bad.append(f"{path}: could not query block {block}: {exc}")
                continue
            if ours != theirs:
                bad.append(f"{path}: block {block} holds {theirs} logs on chain but "
                           f"{ours} in the file — the paginator truncated its last block")
            else:
                print(f"  ok  {path}: block {block} complete, {ours} logs")
            time.sleep(0.25)                              # 5 req/s free tier

    if bad:
        print(f"FAIL {len(bad)} of {checks} checks")
        for msg in bad:
            print(f"  {msg}")
        return 1
    print(f"PASS all {checks} event-coverage checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())

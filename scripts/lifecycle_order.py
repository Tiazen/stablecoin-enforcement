#!/usr/bin/env python3
"""Total order over blacklist lifecycle events, and the first-ban spells derived from it.

A block timestamp is not an ordering key. 425 Ethereum blocks carry more than one USDT
lifecycle event (1,256 of 4,732 events sit in such a block), and every event in a block
shares that block's timestamp. Seventeen Ethereum addresses are banned and burned inside
the same block; two more on Tron. Any join that keys on `ts` alone therefore either drops
those events or orders them arbitrarily.

The order used here, per chain:

  Ethereum   (block, log_index).  `logIndex` from `eth_getLogs` is the position of the log
             within the BLOCK, not within its transaction, so the pair is already a total
             order. Verified: 0 duplicate (block, log_index) over all 4,732 events.

  Tron       (block, transaction_index, event_index).  TronGrid's event endpoint exposes
             `event_index` but no transaction index, and `scripts/fetch_tron_blacklist_events.py`
             persisted neither. Intra-block transaction order is recovered from
             `/wallet/getblockbynum` into `data/tron_blacklist_tx_index.csv` for every block
             that carries more than one event for one address — the only blocks where the
             order can change an answer.

Where a Tron tie has no fetched transaction index, order falls back to contract semantics:

  add < des < rem

`TetherToken.destroyBlackFunds` requires `isBlackListed[_user]`, and `removeBlackList`
clears that flag, so a burn can only sit strictly after the ban that enabled it and
strictly before the release that ends it. That is a precedence the contract enforces, not a
convention. It is also testable, and it holds in every tie observed on chain: 17/17 on
Ethereum by `log_index`, 2/2 on Tron by transaction index. The fallback is counted in the
diagnostics so a future refetch that introduces an unresolved tie is visible rather than
silent.

Usage:  python3 scripts/lifecycle_order.py
Output: results/lifecycle_order.json  (tie census and the events any ts-keyed join loses)

Imported by `scripts/lifecycle_survival.py` and `scripts/make_outputs.py`, which must both
see the same ordering.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DAY = 86400
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

# Contract-enforced precedence within one timestamp for one address; see the module docstring.
PRECEDENCE = {"add": 0, "des": 1, "rem": 2}
TRON_EVENT = {"AddedBlackList": "add", "RemovedBlackList": "rem",
              "DestroyedBlackFunds": "des"}


def hex_to_b58(h):
    """Tron hex address (41-prefixed, 20-byte body) to base58check."""
    h = str(h).lower().replace("0x", "")
    if len(h) != 40:
        return None
    raw = bytes.fromhex("41" + h)
    chk = hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4]
    n = int.from_bytes(raw + chk, "big")
    s = ""
    while n > 0:
        n, r = divmod(n, 58)
        s = B58[r] + s
    return s


def _order(ev):
    """Assign `seq`, the chain's own total order, and return the frame sorted by it."""
    ev = ev.copy()
    ev["prec"] = ev.event.map(PRECEDENCE)
    ev = ev.sort_values(["block", "tx_index", "log_index", "prec"],
                        kind="stable", na_position="last").reset_index(drop=True)
    ev["seq"] = np.arange(len(ev), dtype=np.int64)
    return ev


def load_eth(root=ROOT):
    """Ethereum lifecycle events as one ordered ledger."""
    frames = []
    for kind, path in (("add", "data/eth_added.csv"),
                       ("rem", "data/eth_removed.csv"),
                       ("des", "data/eth_destroyed.csv")):
        d = pd.read_csv(root / path)
        d["event"] = kind
        frames.append(d)
    ev = pd.concat(frames, ignore_index=True)
    ev["address"] = ev.address.astype(str).str.lower()
    ev["tx_index"] = np.nan  # log_index is block-scoped on Ethereum, so this is unused
    return _order(ev)


def load_tron(root=ROOT):
    """Tron lifecycle events as one ordered ledger, base58 addresses."""
    ev = pd.read_csv(root / "data/tron_blacklist_events.csv")
    ev["event"] = ev.event.map(TRON_EVENT)
    ev = ev.dropna(subset=["event"]).copy()
    ev["address"] = ev.address.map(hex_to_b58)
    ev = ev.dropna(subset=["address"]).copy()
    idx_path = root / "data/tron_blacklist_tx_index.csv"
    if idx_path.exists():
        idx = pd.read_csv(idx_path)
        ev = ev.merge(idx[["tx_hash", "transaction_index"]], on="tx_hash", how="left")
        ev = ev.rename(columns={"transaction_index": "tx_index"})
    else:
        ev["tx_index"] = np.nan
    if "log_index" not in ev.columns:      # the fetcher now persists event_index; older
        ev["log_index"] = np.nan           # exports do not, and never had within-tx ties
    return _order(ev)


def unresolved_ties(ev):
    """(address, block) groups holding several events with no fetched intra-block order.

    These are the only groups where the contract-semantics fallback decides anything.
    """
    g = ev.groupby(["address", "block"])
    out = []
    for keys, sub in g:
        if len(sub) < 2:
            continue
        if sub.tx_index.isna().any() and sub.log_index.isna().any():
            out.append(keys)
    return out


def spells(ev, snapshot):
    """First-ban spell per address: entry at the first ban, exit at the first of the
    absorbing events that FOLLOWS it in chain order.

    code 0 censored at `snapshot`, 1 released, 2 destroyed. Keying the exit on chain order
    rather than on `ts` is the whole point: a burn in the ban's own block is an event at
    day 0, not an event to discard for failing `ts > ban_ts`.
    """
    first_ban = (ev[ev.event == "add"].groupby("address")
                 .agg(t0_seq=("seq", "min")).reset_index())
    seq_ts = ev.set_index("seq").ts
    first_ban["t0"] = first_ban.t0_seq.map(seq_ts)

    for kind, col in (("rem", "rel"), ("des", "des")):
        cand = ev[ev.event == kind][["address", "seq", "ts"]]
        j = first_ban[["address", "t0_seq"]].merge(cand, on="address", how="inner")
        j = j[j.seq > j.t0_seq]
        first = (j.sort_values("seq").groupby("address", as_index=False).first()
                 .rename(columns={"seq": f"{col}_seq", "ts": f"t_{col}"}))
        first_ban = first_ban.merge(first[["address", f"{col}_seq", f"t_{col}"]],
                                    on="address", how="left")

    rel = (first_ban.t_rel - first_ban.t0) / DAY
    des = (first_ban.t_des - first_ban.t0) / DAY
    cens = (snapshot - first_ban.t0) / DAY
    # first absorbing event in CHAIN order wins; ties on ts no longer decide anything
    rs = first_ban.rel_seq.fillna(np.inf)
    ds = first_ban.des_seq.fillna(np.inf)
    reached = np.isfinite(np.fmin(rs, ds))
    code = np.where(~reached, 0, np.where(rs < ds, 1, 2))
    time = np.where(~reached, cens, np.where(rs < ds, rel, des))
    out = pd.DataFrame({"address": first_ban.address,
                        "time": np.asarray(time, float),
                        "code": np.asarray(code, int)})
    # A same-block exit is time 0, which is a real event at day 0 and must be kept.
    out = out[out.time >= 0].sort_values("address").reset_index(drop=True)
    return out


def pair_to_ban(ev, kind):
    """Every event of `kind` paired with the last ban preceding it in chain order.

    One row per event, in ascending event `ts` — the ban-to-release and ban-to-burn
    latency tables. Unmatched events (no prior ban on record) keep a null `ban_ts`.
    """
    left = ev[ev.event == kind][["address", "seq", "ts", "amount_raw"]].copy()
    bans = ev[ev.event == "add"][["address", "seq", "ts"]].rename(
        columns={"seq": "ban_seq", "ts": "ban_ts"})
    j = left[["address", "seq"]].merge(bans, on="address", how="inner")
    j = j[j.ban_seq < j.seq]
    j = j.sort_values("ban_seq").groupby(["address", "seq"], as_index=False).last()
    out = left.merge(j[["address", "seq", "ban_ts"]], on=["address", "seq"], how="left")
    out["days"] = (out.ts - out.ban_ts) / DAY
    return out.sort_values(["ts", "seq"], kind="stable").reset_index(drop=True)


def ts_keyed_losses(ev):
    """What a `ts`-keyed join loses, per chain.

    Two mechanisms, both live in the shipped code before this repair:
      dropped_same_ts   an absorbing event sharing its ban's timestamp, discarded by a
                        strict `t_event > t_ban` test.
      hidden_by_min     an absorbing event hidden because `min(ts)` over the address
                        selected an earlier event that precedes the first ban, so the
                        address was scored as if the later event did not exist.
    """
    add = ev[ev.event == "add"]
    t0 = add.groupby("address").ts.min()
    stats = {}
    for kind, lab in (("rem", "release"), ("des", "destruction")):
        sub = ev[ev.event == kind]
        if sub.empty:
            stats[lab] = {"events": 0, "dropped_same_ts": 0, "hidden_by_min": 0}
            continue
        first_ts = sub.groupby("address").ts.min()
        idx = first_ts.index.intersection(t0.index)
        same = int((first_ts[idx] == t0[idx]).sum())
        before = first_ts[idx][first_ts[idx] < t0[idx]].index
        hidden = 0
        for a in before:
            if (sub.address == a).any() and (sub[sub.address == a].ts > t0[a]).any():
                hidden += 1
        stats[lab] = {"events": int(len(sub)), "dropped_same_ts": same,
                      "hidden_by_min": hidden}
    return stats


def tie_census(ev):
    """How much of the ledger a timestamp cannot order."""
    per_ts = ev.groupby("ts").size()
    per_addr_ts = ev.groupby(["address", "ts"]).event.agg(list)
    multi = per_addr_ts[per_addr_ts.map(len) > 1]
    kinds = {}
    for v in multi:
        k = "+".join(sorted(v))
        kinds[k] = kinds.get(k, 0) + 1
    # does chain order ever contradict the contract-semantics precedence?
    contradictions = 0
    for _, sub in ev[ev.address.isin({a for a, _ in multi.index})].groupby(["address", "ts"]):
        if len(sub) < 2:
            continue
        p = sub.sort_values("seq").prec.tolist()
        if p != sorted(p):
            contradictions += 1
    return {"events": int(len(ev)),
            "distinct_ts": int(ev.ts.nunique()),
            "ts_values_with_multiple_events": int((per_ts > 1).sum()),
            "events_sharing_a_ts": int(per_ts[per_ts > 1].sum()),
            "same_address_same_ts_groups": int(len(multi)),
            "same_address_same_ts_kinds": kinds,
            "chain_order_contradicting_contract_precedence": contradictions,
            "unresolved_intra_block_ties": len(unresolved_ties(ev))}


def main():
    eth, tron = load_eth(), load_tron()
    snap = int(max(eth.ts.max(), tron.ts.max()))
    report = {"snapshot": snap}
    for name, ev in (("ethereum", eth), ("tron", tron)):
        report[name] = {"ties": tie_census(ev), "ts_keyed_losses": ts_keyed_losses(ev)}
        coh = spells(ev, snap)
        report[name]["cohort"] = {
            "addresses": int(len(coh)),
            "released": int((coh.code == 1).sum()),
            "destroyed": int((coh.code == 2).sum()),
            "censored": int((coh.code == 0).sum()),
            "exits_at_day_zero": int(((coh.time == 0) & (coh.code > 0)).sum()),
        }
    with open(ROOT / "results/lifecycle_order.json", "w") as f:
        json.dump(report, f, indent=1)
    print("[done] results/lifecycle_order.json")
    for name in ("ethereum", "tron"):
        t = report[name]["ties"]
        c = report[name]["cohort"]
        print(f"  {name}: {t['events_sharing_a_ts']:,}/{t['events']:,} events share a ts with "
              f"another; {t['same_address_same_ts_groups']} same-address ties; "
              f"{t['unresolved_intra_block_ties']} unresolved; cohort n={c['addresses']:,} "
              f"rel={c['released']:,} des={c['destroyed']:,} cens={c['censored']:,} "
              f"day0={c['exits_at_day_zero']}")


if __name__ == "__main__":
    main()

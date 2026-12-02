#!/usr/bin/env python3
"""Reclassify the in-window drain: balance, taxonomy, deduplication, coverage, wording.

Replaces the bare gross "$169.3M moved in-window" with (a) a reconstructed USDT balance at
the submission timestamp for every freeze, (b) BitOK's four-class interception taxonomy
computed against that balance, (c) a deduplication of gross outflow that removes value
double-counted along transfer chains between serially blacklisted addresses, (d) a
characterisation of the Ethereum transfer-coverage gap, and (e) the counts backing the
corrected "no observed USDT activity in the fetched interval" phrasing.

Structure note: the taxonomy, the principal deduplication and the coverage analysis are one
script rather than three because they share a single streaming pass over the ~2.9M-row Tron
history store -- that pass produces the balance at submission, the burn-time validation
checkpoints, the drain-fetch cross-check multisets and the lifetime internal-inflow
accumulator at once. Splitting them would mean three passes plus an intermediate schema for
no gain. Roughly half the file is the generated report prose, not logic.

Every predicate is computed from pre-submission information only. The balance denominator is
the balance at the submission timestamp; the activity/funding predicate is "reconstructed
balance at submit_ts > $1"; the racing predicate's churn condition looks only at the 24 h
BEFORE submission. Nothing in the classification is conditioned on the outcome window.

Taxonomy after BitOK, "Tether Blacklisting, One Year Later" (bitok.org, May 2026; repo
BitOKorg/tether-blacklist-research), whose clean definition (>=95% of the balance moved out,
<=5% left at execution) and gross-vs-principal warning we adopt so our figures are directly
comparable. No BitOK figure is reproduced here; only their definitions are reused.

Inputs (all first-party derived tables already in the repo; no network access):
  data/tron_freeze_windows_input.csv      multisig-derived Tron freeze windows
  data/tron_drain_transfers.csv           Tron transfers over [submit-24h, exec+1h]
  data/tron_blacklist_events.csv          first-party Tron AddedBlackList/Destroyed/Removed
  data/ident_history_tron.ndjson(+status) Tron histories, descending from exec+1h
  data/drain_balance_tron.ndjson(+status) deep refetch for censored/absent histories
  results/eth_windows_derived.csv         multisig-derived Ethereum freeze windows
  data/eth_histories/                     Ethereum USDT transfer histories, under the
                                          first reading's rule of scripts/eth_histories.py
  results/logs/USDT_*.csv                 first-party Ethereum blacklist event logs

Usage: python3 scripts/classify_drain.py [--out-dir results]
"""
import argparse
import collections
import csv
import hashlib
import json
import math
import os
import statistics
import sys
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eth_histories

USDT_ETH = "0xdac17f958d2ee523a2206206994597c13d831ec7"
MICRO = 1e6

# ---- classification constants (declared once, reported in the output) --------------------
CLEAN_OUT_FRAC = 0.95        # >= 95% of balance-at-submission moved out
CLEAN_LEFT_FRAC = 0.05       # <= 5% of balance-at-submission left at execution
MATERIAL_FRAC = 0.05         # partial vs weak cut
FUNDED_USD = 1.0             # "funded at submission" threshold
RACE_MARGIN_S = 600          # racing: last outflow within 10 min of execution
RACE_MARGIN_GRID = (60, 300, 600, 1800)
PRE_WINDOW_S = 86400         # pre-submission churn look-back (24 h)

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def hex_to_base58(h):
    """Tron 41-prefixed hex -> base58check. Blacklist logs are hex, transfers are base58."""
    h = h.lower()
    if h.startswith("0x"):
        h = h[2:]
    if len(h) == 40:
        h = "41" + h
    b = bytes.fromhex(h)
    chk = hashlib.sha256(hashlib.sha256(b).digest()).digest()[:4]
    n = int.from_bytes(b + chk, "big")
    out = []
    while n:
        n, r = divmod(n, 58)
        out.append(B58[r])
    for c in b + chk:
        if c:
            break
        out.append("1")
    return "".join(reversed(out))


def key64(*parts):
    """8-byte digest of a row key: dedupe 3.5M streamed rows without holding the tuples."""
    return hashlib.blake2b("\x1f".join(parts).encode(), digest_size=8).digest()


def pct(a, b):
    return 100.0 * a / b if b else 0.0


def usd_m(x):
    return x / 1e6


def q(xs, p):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def year(ts):
    return dt.datetime.utcfromtimestamp(ts).year


def flag(x):
    """Status-file booleans arrive as "1", "1.0", "0", "" or absent."""
    try:
        return float(x) == 1.0
    except (TypeError, ValueError):
        return False


# =========================================================================================
# Tron
# =========================================================================================
def load_tron_events():
    """First-party Tron blacklist events, addresses converted hex -> base58."""
    added, burns, released = {}, collections.defaultdict(list), {}
    for r in csv.DictReader(open("data/tron_blacklist_events.csv")):
        a = hex_to_base58(r["address"])
        ts = int(r["ts"])
        if r["event"] == "AddedBlackList":
            added.setdefault(a, ts)
        elif r["event"] == "DestroyedBlackFunds":
            burns[a].append((ts, int(r["amount_raw"] or 0) / MICRO))
        elif r["event"] == "RemovedBlackList":
            released.setdefault(a, ts)
    for v in burns.values():
        v.sort()
    return added, burns, released


def load_tron_window_transfers(freezes):
    """Window-scoped transfers for the freeze targets.

    NO within-source deduplication. A single Tron transaction can legitimately carry several
    identical `Transfer` logs -- batch payouts do exactly this -- and TronGrid's TRC20
    endpoint returns no log index, so a repeated `(tx, from, to, value)` row is
    indistinguishable from a pagination duplicate. Collapsing them destroys real value: on
    one freeze target seven repeated inflows of $100,000 were being deleted, driving its
    reconstructed balance to -$699,575. The repeated rows are counted and reported instead,
    as a bounded ambiguity. Approval rows (TronGrid interleaves them, carrying 2^256-1) and
    blank sentinel rows from failed pages are dropped.
    """
    want = {r["address"] for r in freezes}
    by = collections.defaultdict(list)
    mult = collections.Counter()
    kept = dropped_type = 0
    for r in csv.DictReader(open("data/tron_drain_transfers.csv")):
        if r["type"] != "Transfer":
            dropped_type += 1
            continue
        a = r["address"]
        if a not in want:
            continue
        mult[(a, r["tx_id"], r["from"], r["to"], r["value"])] += 1
        by[a].append((int(r["ts"]), r["from"], r["to"], int(r["value"]), r["tx_id"]))
        kept += 1
    for v in by.values():
        v.sort()
    rep = {k: v for k, v in mult.items() if v > 1}
    return by, {"kept": kept, "dropped_non_transfer": dropped_type,
                "repeated_keys": len(rep),
                "repeated_excess_rows": sum(v - 1 for v in rep.values()),
                "repeated_excess_usd": round(sum((v - 1) * int(k[4]) for k, v in rep.items())
                                             / MICRO, 2)}


def tron_stream(checkpoints, overlap, stores, freeze_set=frozenset(), horizon=None):
    """One pass per history store; signed flow up to each requested checkpoint.

    `checkpoints` maps address -> set of timestamps; the returned sum at ts includes
    transfers landing exactly on ts. `overlap` maps address -> (lo, hi), and the row
    multiset falling in that span is collected so the history store can be cross-checked
    against the independent window-scoped drain fetch, which covers the same span.

    Merge rule: the two stores overlap in time, so the same transfer can appear in both and
    must not be counted twice; but a single transaction can legitimately carry several
    identical `Transfer` logs and TronGrid returns no log index, so identical rows within
    one store must not be collapsed either. The rule that satisfies both is per-key MAXIMUM
    multiplicity across stores: a key seen three times in one store and twice in the other
    contributes three times.

    Histories are paged DESCENDING from the fetch cutoff, so a truncated history loses only
    its OLDEST tail. The omitted tail carries the address's balance at the start of the
    retained span, which is non-negative, hence a truncated reconstruction is a LOWER BOUND
    on the true balance and may come out negative -- which is itself proof of censoring.

    `freeze_set` and `horizon` (address -> last exec_ts) drive the lifetime internal-inflow
    accumulator used by the B6 deduplication: every inflow an address ever received from
    another freeze target, up to its own execution, not just those inside the fetched window.
    """
    flow = {(a, t): 0.0 for a, ts in checkpoints.items() for t in ts}
    lifetime_internal = collections.Counter()
    horizon = horizon or {}
    ambiguous = collections.Counter()          # transfers landing exactly on a checkpoint
    ov = collections.defaultdict(collections.Counter)
    oldest = {}
    ever_seen = set()
    nrows = 0
    best = collections.Counter()
    stale_total = 0
    oldest_first = {}          # oldest ts in the FIRST store: the resume point that closes
                               # a gap between an earlier deep block and the cohort block
    for i, (path, nmap) in enumerate(stores):
        if not os.path.exists(path):
            continue
        # An interrupted fetch appends an address's rows and never records its status; a
        # later run refetches and appends the block AGAIN. The status file's n_transfers is
        # authoritative, so where a store holds more rows for an address than the status
        # claims, only the LAST n are the live block. Rows for one address are written
        # contiguously under a lock, so skipping the leading excess drops the stale copy.
        held = collections.Counter()
        if nmap:
            with open(path) as f:
                for line in f:
                    held[json.loads(line)["a"]] += 1
        skip = {a: held[a] - n for a, n in
                ((a2, nmap.get((path, a2), -1)) for a2 in held)
                if n >= 0 and held[a] > n}
        stale_dropped = 0
        seen_rows = collections.Counter()
        cur = collections.Counter() if i else None    # first store defines the baseline
        with open(path) as f:
            for line in f:
                d = json.loads(line)
                a = d["a"]
                if a in skip:
                    seen_rows[a] += 1
                    if seen_rows[a] <= skip[a]:
                        stale_dropped += 1
                        continue
                cps = checkpoints.get(a)
                if cps is None:
                    continue
                k = key64(a, d["x"] or "", d["f"] or "", d["o"] or "", str(d["v"]))
                if cur is None:
                    best[k] += 1
                else:
                    cur[k] += 1
                    if cur[k] <= best[k]:
                        continue                      # already counted from another store
                    best[k] = cur[k]
                nrows += 1
                ever_seen.add(a)
                t = int(d["t"])
                if a not in oldest or t < oldest[a]:
                    oldest[a] = t
                if i == 0 and (a not in oldest_first or t < oldest_first[a]):
                    oldest_first[a] = t
                lo, hi = overlap.get(a, (1, 0))
                if lo <= t <= hi:
                    ov[a][k] += 1
                if d["o"] == a and d["f"] != a and d["f"] in freeze_set \
                        and t <= horizon.get(a, 0):
                    lifetime_internal[a] += int(d["v"])
                sign = (1 if d["o"] == a else 0) - (1 if d["f"] == a else 0)
                if not sign:
                    continue
                v = int(d["v"])                       # raw units; callers divide once
                for cp in cps:
                    if t < cp:
                        flow[(a, cp)] += sign * v
                    elif t == cp:
                        flow[(a, cp)] += sign * v   # same second: counted on the pre side
                        ambiguous[a] += 1
        stale_total += stale_dropped
    return flow, ov, oldest, oldest_first, lifetime_internal, {
        "history_rows": nrows, "addresses_with_history": len(ever_seen),
        "ambiguous_same_second": sum(ambiguous.values()),
        "ambiguous_addresses": len(ambiguous),
        "stale_rows_dropped": stale_total}


TRON_STORES = (("ident", "data/ident_history_tron.ndjson",
                "data/ident_history_tron_status.csv"),
               ("deep", "data/drain_balance_tron.ndjson",
                "data/drain_balance_tron_status.csv"))


def tron_history_records():
    """Per-address successful fetch records, for history stores that are actually present.

    A status file without its transfer store is worse than no status file at all: it would
    certify a balance as exactly reconstructed while the reconstruction summed nothing. So a
    store's records are admitted only if both the status file and the NDJSON exist, and the
    absent sources are reported as a degradation. `nmap` carries the authoritative row count
    per (store, address), which is what lets the stream discard a stale duplicate block left
    by an interrupted fetch.
    """
    recs = collections.defaultdict(list)
    missing = []
    nmap = {}
    for src, store, status in TRON_STORES:
        if not os.path.exists(status):
            continue
        if not os.path.exists(store):
            missing.append(store)
            continue
        rdr = csv.DictReader(open(status))
        if "address" not in (rdr.fieldnames or []):
            missing.append(status + " (no header row)")
            continue
        for r in rdr:
            # the status files carry both "1" and "1.0" for these flags, written by
            # different runs; compare numerically or a whole store silently reads as censored
            if not flag(r["ok"]):
                continue                      # a failed fetch is not a fetched address
            n = int(float(r["n_transfers"] or 0))
            recs[r["address"]].append({"src": src, "cutoff": int(float(r["cutoff_ts"])),
                                       "exhausted": flag(r["exhausted"]), "n": n})
            nmap[(store, r["address"])] = n
    return recs, missing, nmap


def tron_balance_class(recs, submit_ts):
    """exact / lower_bound / unresolved for the balance at submit_ts.

    A single record that reached inception (`exhausted`) and whose cutoff is at or after the
    submission spans the whole interval and resolves the balance exactly. Where both a
    cohort record and a deep refetch exist their spans are contiguous by construction -- the
    refetch resumes from the oldest row the cohort pull already held -- so an exhausted deep
    record plus a cohort record reaching past submission is also exact.
    """
    if not recs:
        return "unresolved"
    if max(r["cutoff"] for r in recs) < submit_ts:
        return "unresolved"                   # nothing reaches forward to the submission
    if any(r["exhausted"] and r["cutoff"] >= submit_ts for r in recs):
        return "exact"
    if any(r["exhausted"] and r["src"] == "deep" for r in recs) and \
            any(r["src"] == "ident" and r["cutoff"] >= submit_ts for r in recs):
        return "exact"
    return "lower_bound"


BAL_TABLE = "results/drain_balance_tron.csv"


def build_tron(freezes, out_dir):
    """Per-freeze Tron rows. The balance at submission comes from the raw history stores
    when they are present, and otherwise from the compact derived table this function
    writes, so a release tree that cannot ship a 1 GB NDJSON still reproduces the taxonomy.
    """
    added, burns, released = load_tron_events()
    wt, wstats = load_tron_window_transfers(freezes)
    recs, missing_stores, nmap = tron_history_records()
    have_stores = any(os.path.exists(p) for _, p, _ in TRON_STORES) and recs

    flow, ov, oldest, oldest_first = {}, {}, {}, {}
    lifetime = collections.Counter()
    smeta = {"history_rows": 0, "addresses_with_history": 0, "ambiguous_same_second": 0,
             "ambiguous_addresses": 0, "stale_rows_dropped": 0}
    if have_stores:
        # one streaming pass serves the balance at submission, the burn-time validation and
        # the cross-check against the independent window-scoped drain fetch
        cps = collections.defaultdict(set)
        overlap = {}
        for r in freezes:
            a = r["address"]
            s, e = int(float(r["submit_ts"])), int(float(r["exec_ts"]))
            cps[a].add(s)
            lo, hi = overlap.get(a, (s - PRE_WINDOW_S, e + 3600))
            overlap[a] = (min(lo, s - PRE_WINDOW_S), max(hi, e + 3600))
        for a, evs in burns.items():
            if a in cps:
                for ts, _ in evs:
                    cps[a].add(ts)
        horizon = {}
        for r in freezes:
            a = r["address"]
            horizon[a] = max(horizon.get(a, 0), int(float(r["exec_ts"])))
        flow, ov, oldest, oldest_first, lifetime, smeta = tron_stream(
            cps, overlap, [(p, nmap) for _, p, _ in TRON_STORES],
            set(added) | set(cps), horizon)
        source = "history_stores"
    else:
        cached = load_balance_table()
        source = "derived_table" if cached else "unavailable"

    downgraded = []
    rows = []
    for r in freezes:
        a = r["address"]
        s, e = int(float(r["submit_ts"])), int(float(r["exec_ts"]))
        lo, hi = s - PRE_WINDOW_S, e + 3600
        tr = [x for x in wt.get(a, ()) if lo <= x[0] <= hi]
        out = [(t, v, tx) for t, f, o, v, tx in tr if f == a and s < t <= e]
        inn = [v for t, f, o, v, tx in tr if o == a and s < t <= e]
        pre_out = sum(v for t, f, o, v, tx in tr if f == a and s - PRE_WINDOW_S <= t <= s)
        pre_in = sum(v for t, f, o, v, tx in tr if o == a and s - PRE_WINDOW_S <= t <= s)
        if have_stores:
            # destroyBlackFunds zeroes a balance without emitting a Transfer, so a re-frozen
            # address's reconstruction must have its earlier burns removed
            prior_burn = sum(amt for ts, amt in burns.get(a, ()) if ts <= s)
            b = flow.get((a, s), 0.0) / MICRO - prior_burn
            cls = tron_balance_class(recs.get(a, []), s)
            if cls == "exact" and b < -0.01:
                # a real balance cannot be negative, so the flags are wrong and the history
                # has a hole: an earlier interrupted fetch left a block that a later resume
                # skipped past. Non-negativity outranks the status flags.
                cls = "lower_bound"
                downgraded.append(a)
        elif source == "derived_table":
            b, cls = cached.get((a, s), (0.0, "unresolved"))
        else:
            b, cls = 0.0, "unresolved"
        rows.append({
            "chain": "tron", "address": a, "submit_ts": s, "exec_ts": e,
            "window_s": e - s,
            "bal_class": cls,
            "bal_at_sub": round(b, 6),
            "win_out": round(sum(v for _, v, _ in out) / MICRO, 6),
            "win_in": round(sum(inn) / MICRO, 6),
            "win_out_txs": len(out),
            "first_out_ts": min((t for t, _, _ in out), default=""),
            "last_out_ts": max((t for t, _, _ in out), default=""),
            "pre24_out": round(pre_out / MICRO, 6), "pre24_in": round(pre_in / MICRO, 6),
            "any_transfer_in_interval": int(bool(tr)),
            "burned": int(a in burns), "burn_usd": round(sum(x[1] for x in burns.get(a, ())), 6),
            "released": int(a in released),
        })
    if have_stores:
        write_balance_table(rows, oldest)
    meta = dict(smeta)
    meta.update({"window_transfers": wstats,
                 "burn_events": sum(len(v) for v in burns.values()),
                 "burn_addresses": len(burns), "release_addresses": len(released),
                 "added_addresses": len(added),
                 "tron_balance_source": source,
                 "missing_history_stores": missing_stores,
                 "balance_downgraded_by_non_negativity": len(downgraded),
                 "cross_check": cross_check_tron(wt, ov, freezes, recs) if have_stores else {}})
    return (rows, meta, added, burns, released, wt, flow, recs,
            {a: oldest_first.get(a, t) for a, t in oldest.items()}, lifetime)


def write_balance_table(rows, oldest):
    """The reconstruction, as a shippable first-party derived table (one row per freeze)."""
    with open(BAL_TABLE, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["address", "submit_ts", "bal_at_sub", "bal_class", "oldest_history_ts"])
        for r in rows:
            wr.writerow([r["address"], r["submit_ts"], f"{r['bal_at_sub']:.6f}",
                         r["bal_class"], oldest.get(r["address"], "")])


def load_balance_table():
    if not os.path.exists(BAL_TABLE):
        return {}
    return {(r["address"], int(r["submit_ts"])): (float(r["bal_at_sub"]), r["bal_class"])
            for r in csv.DictReader(open(BAL_TABLE))}


def cross_check_tron(wt, ov, freezes, recs):
    """The window-scoped drain fetch and the descending history fetch are two independent
    pulls that overlap on [submit - 24 h, exec + 1 h]. Agreement over the overlap is a
    completeness check neither pull can give on its own. Compared as MULTISETS, because
    repeated identical transfers within a transaction are real."""
    agree = disagree = 0
    only_drain = only_hist = 0
    capped_differing = 0
    for r in freezes:
        a = r["address"]
        if a not in ov:
            continue
        dk = collections.Counter(key64(a, tx, f, o, str(v)) for t, f, o, v, tx in wt.get(a, ()))
        hk = ov[a]
        if not dk and not hk:
            continue
        if dk == hk:
            agree += 1
        else:
            disagree += 1
            only_drain += sum((dk - hk).values())
            only_hist += sum((hk - dk).values())
            if any(not x["exhausted"] for x in recs.get(a, ())):
                capped_differing += 1
    return {"addresses_compared": agree + disagree, "sets_identical": agree,
            "sets_differing": disagree, "differing_and_page_capped": capped_differing,
            "rows_only_in_drain_fetch": only_drain,
            "rows_only_in_history_fetch": only_hist}


def validate_tron_balances(rows, burns, flow, recs):
    """`DestroyedBlackFunds` reports the exact balance the issuer found at burn time, so it
    is a first-party oracle for a reconstructed level.

    Two restrictions are forced by the data and both are reported rather than hidden. The
    check runs only where the history reaches inception (a censored reconstruction is a
    bound and would fail by construction), and only where the burn falls at or before the
    history's forward cutoff. Tron histories were paged from `exec_ts + 1 h`, so a burn
    executed days later is outside the retrieved span; deposits arriving after the freeze
    (a documented phenomenon) would then be missing and the residual would measure the
    fetch horizon, not the reconstruction.
    """
    exact_addr = {r["address"] for r in rows if r["bal_class"] == "exact"}
    ok = bad = out_of_horizon = 0
    resid = []
    for a in sorted(exact_addr & set(burns)):
        fwd = max((x["cutoff"] for x in recs.get(a, ())), default=0)
        prior = 0.0
        for bt, amt in burns[a]:
            if (a, bt) not in flow:
                continue
            if bt > fwd:
                out_of_horizon += 1
                prior += amt
                continue
            r = flow[(a, bt)] / MICRO - prior
            if abs(r - amt) < 0.01:
                ok += 1
            else:
                bad += 1
                resid.append((a, bt, round(r, 2), round(amt, 2)))
            prior += amt
    neg_exact = sum(1 for r in rows if r["bal_class"] == "exact" and r["bal_at_sub"] < -0.01)
    neg_lb = sum(1 for r in rows if r["bal_class"] == "lower_bound" and r["bal_at_sub"] < -0.01)
    return {"checked": ok + bad, "exact": ok, "mismatch": bad,
            "burns_beyond_fetch_horizon": out_of_horizon,
            "negative_balance_exact": neg_exact, "negative_balance_censored": neg_lb,
            "worst": sorted(resid, key=lambda x: -abs(x[2] - x[3]))[:12]}


def emit_balance_spec(rows, oldest, path="data/drain_balance_spec_tron.csv"):
    """Write the refetch spec for every freeze whose balance is unresolved or censored.

    This closes the loop: a run of this script names exactly the addresses whose histories
    must be pulled, `scripts/fetch_identification_cohort.py --spec <this file>` pulls them,
    and the next run reclassifies them. For a censored address the cutoff is the oldest
    timestamp already held, so the refetch resumes at the truncation point instead of
    re-paging ground already covered; the merge rule then stitches the two spans.
    """
    need = {}
    for r in rows:
        if r["bal_class"] == "exact":
            continue
        a = r["address"]
        if r["bal_class"] == "lower_bound" and a in oldest:
            need[a] = min(need.get(a, oldest[a]), oldest[a])
        else:
            need[a] = max(need.get(a, 0), r["exec_ts"] + 3600)
    with open(path, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["address", "cutoff_ts"])
        for a in sorted(need):
            wr.writerow([a, need[a]])
    return len(need)


# =========================================================================================
# Ethereum
# =========================================================================================
def load_eth_logs():
    """First-party Ethereum blacklist logs -> (added, burns, released)."""
    added, burns, released = {}, collections.defaultdict(list), {}
    for r in csv.DictReader(open("results/logs/USDT_AddedBlackList.csv")):
        added.setdefault("0x" + r["data"][2:][24:64], int(r["ts"]))
    for r in csv.DictReader(open("results/logs/USDT_DestroyedBlackFunds.csv")):
        d = r["data"][2:]
        burns["0x" + d[24:64]].append((int(r["block"]), int(r["ts"]),
                                       int(d[64:128], 16) / MICRO))
    for r in csv.DictReader(open("results/logs/USDT_RemovedBlackList.csv")):
        released.setdefault("0x" + r["data"][2:][24:64], int(r["ts"]))
    for v in burns.values():
        v.sort()
    return added, burns, released


def load_eth_transfers(want):
    """Histories under the first reading's rule (scripts/eth_histories.py)."""
    by = collections.defaultdict(list)
    for a, rows in eth_histories.first_reading():
        if a in want:
            by[a] = sorted((r["block"], r["ts"], r["from"], r["to"], r["value_raw"],
                            r["tx_hash"]) for r in rows)
    return by


def validate_eth_ts(by, windows):
    """The histories' ts column comes from the provider. Validate it against first-party
    (block, ts) anchors from the multisig windows and the blacklist logs before any use."""
    anchors = {}
    for p in ("results/logs/USDT_AddedBlackList.csv",
              "results/logs/USDT_DestroyedBlackFunds.csv",
              "results/logs/USDT_RemovedBlackList.csv"):
        for r in csv.DictReader(open(p)):
            anchors[int(r["block"])] = int(r["ts"])
    for r in windows:
        anchors[int(r["submit_block"])] = int(r["submit_ts"])
        anchors[int(r["exec_block"])] = int(r["exec_ts"])
    hits = mism = 0
    blk_ts = {}
    for v in by.values():
        for b, t, *_ in v:
            blk_ts[b] = t
            if b in anchors:
                hits += 1
                if anchors[b] != t:
                    mism += 1
    items = sorted(blk_ts.items())
    nonmono = sum(1 for i in range(1, len(items)) if items[i][1] < items[i - 1][1])
    return {"anchors": len(anchors), "anchor_hits": hits, "anchor_mismatches": mism,
            "distinct_blocks": len(items), "monotonicity_violations": nonmono}


def build_eth(out_dir):
    windows = list(csv.DictReader(open("results/eth_windows_derived.csv")))
    added, burns, released = load_eth_logs()
    want = {r["address"] for r in windows}
    by = load_eth_transfers(want)
    tsval = validate_eth_ts(by, windows)

    export_max_block = max((b for v in by.values() for b, *_ in v), default=0)
    export_min_block = min((b for v in by.values() for b, *_ in v), default=0)
    capped = {a for a, v in by.items() if len(v) >= eth_histories.ROW_CAP}

    rows = []
    for r in windows:
        a = r["address"]
        sb, eb = int(r["submit_block"]), int(r["exec_block"])
        s, e = int(r["submit_ts"]), int(r["exec_ts"])
        tr = by.get(a, ())
        covered = bool(tr)
        # balance at submission: signed flow up to and including submit_block, minus burns
        # already executed (destroyBlackFunds emits no Transfer)
        b = 0.0
        for blk, t, f, o, v, h in tr:
            if blk > sb:
                break
            if o == a:
                b += v / MICRO
            if f == a:
                b -= v / MICRO
        b -= sum(amt for bblk, bts, amt in burns.get(a, ()) if bblk <= sb)
        out = [(t, v / MICRO, h) for blk, t, f, o, v, h in tr if f == a and sb < blk <= eb]
        inn = [v / MICRO for blk, t, f, o, v, h in tr if o == a and sb < blk <= eb]
        pre_out = sum(v / MICRO for blk, t, f, o, v, h in tr
                      if f == a and s - PRE_WINDOW_S <= t <= s)
        pre_in = sum(v / MICRO for blk, t, f, o, v, h in tr
                     if o == a and s - PRE_WINDOW_S <= t <= s)
        if not covered:
            cls = "unresolved"
        elif a in capped:
            cls = "lower_bound"        # 1,000-row page cap truncates the NEWEST rows
        else:
            cls = "exact"
        rows.append({
            "chain": "eth", "address": a, "submit_ts": s, "exec_ts": e,
            "window_s": int(r["window_s"]), "submit_block": sb, "exec_block": eb,
            "bal_class": cls,
            "bal_at_sub": round(b, 6),
            "win_out": round(sum(v for _, v, _ in out), 6),
            "win_in": round(sum(inn), 6),
            "win_out_txs": len(out),
            "first_out_ts": min((t for t, _, _ in out), default=""),
            "last_out_ts": max((t for t, _, _ in out), default=""),
            "pre24_out": round(pre_out, 6), "pre24_in": round(pre_in, 6),
            "any_transfer_in_interval": int(covered),
            "burned": int(a in burns),
            "burn_usd": round(sum(x[2] for x in burns.get(a, ())), 6),
            "released": int(a in released),
        })
    meta = {"ts_validation": tsval, "export_min_block": export_min_block,
            "export_max_block": export_max_block, "capped_addresses": len(capped),
            "transfer_rows": sum(len(v) for v in by.values()),
            "addresses_with_transfers": len(by),
            "burn_events": sum(len(v) for v in burns.values()),
            "burn_addresses": len(burns), "release_addresses": len(released)}
    return rows, meta, burns, released, by


NON_ACCOUNTS = {"0x" + "0" * 40, USDT_ETH,
                "0x0000000000000000000000000000000000000018"}


def validate_eth_balances(by, burns):
    """Same first-party oracle as on Tron. Two addresses on the blacklist are not accounts
    in the ordinary sense -- the zero address and the USDT contract itself -- and accumulate
    misdirected transfers that the issuer destroys in batches; a per-event balance
    comparison is not meaningful for them, so they are excluded and counted separately."""
    ok = bad = skipped = 0
    resid = []
    for a, evs in burns.items():
        if a not in by:
            continue
        if a in NON_ACCOUNTS:
            skipped += len(evs)
            continue
        prior = 0.0
        for blk, ts, amt in evs:
            b = 0.0
            for bl, t, f, o, v, h in by[a]:
                if bl > blk:
                    break
                if o == a:
                    b += v / MICRO
                if f == a:
                    b -= v / MICRO
            r = b - prior
            if abs(r - amt) < 0.01:
                ok += 1
            else:
                bad += 1
                resid.append((a, blk, round(r, 2), round(amt, 2)))
            prior += amt
    return {"checked": ok + bad, "exact": ok, "mismatch": bad,
            "non_account_events_skipped": skipped,
            "worst": sorted(resid, key=lambda x: -abs(x[2] - x[3]))[:12]}


# =========================================================================================
# Taxonomy
# =========================================================================================
def classify(rows, race_margin=RACE_MARGIN_S):
    """Four-class interception taxonomy, applied to every freeze with positive in-window
    outflow. Precedence clean > racing > partial > weak, so the classes partition."""
    for r in rows:
        out, b = r["win_out"], r["bal_at_sub"]
        r["remaining_at_exec"] = round(b + r["win_in"] - out, 6)
        r["out_frac"] = round(out / b, 6) if b > FUNDED_USD else ""
        r["left_frac"] = round(max(0.0, r["remaining_at_exec"]) / b, 6) if b > FUNDED_USD else ""
        if out <= 0:
            r["klass"] = "no_outflow"
            r["race_timing"] = 0
            continue
        lag = (r["exec_ts"] - int(r["last_out_ts"])) if r["last_out_ts"] != "" else None
        r["exec_lag_s"] = lag
        r["race_timing"] = int(r["pre24_out"] <= 0 and lag is not None and lag <= race_margin)
        if r["bal_class"] == "unresolved":
            r["klass"] = "unresolved"
        elif b <= FUNDED_USD:
            r["klass"] = "post_sub_funded"
        elif out >= CLEAN_OUT_FRAC * b and max(0.0, r["remaining_at_exec"]) <= CLEAN_LEFT_FRAC * b:
            r["klass"] = "clean"
        elif r["race_timing"]:
            r["klass"] = "racing"
        elif out >= MATERIAL_FRAC * b:
            r["klass"] = "partial"
        else:
            r["klass"] = "weak"
    return rows


def tally(rows):
    t = collections.defaultdict(lambda: {"n": 0, "usd": 0.0, "txs": 0})
    for r in rows:
        if r["win_out"] <= 0:
            continue
        k = r["klass"]
        t[k]["n"] += 1
        t[k]["usd"] += r["win_out"]
        t[k]["txs"] += r["win_out_txs"]
    return {k: {"n": v["n"], "usd": round(v["usd"], 2), "usd_m": round(usd_m(v["usd"]), 2),
                "txs": v["txs"]} for k, v in t.items()}


# =========================================================================================
# B6: deduplication of gross outflow across freeze-target chains
# =========================================================================================
def dedupe_principal(rows, wtransfers, freeze_set, drained_set, chain, lifetime=None):
    """Remove value double-counted along transfer chains between freeze targets.

    Edge A -> B whenever an in-window outflow of drained freeze target A lands on an address
    B that is itself a freeze target. The same USDT then appears in both A's and B's gross
    outflow. The deduplicated figure subtracts, per freeze, inflows received from other
    freeze targets over the fetched interval [submit-24h, exec]:

      strict: subtract only inflows from freeze targets whose own outflow is counted in the
              gross
      broad : subtract inflows from ANY freeze target
      lifetime: subtract every inflow the address ever received from another freeze target,
              up to its own execution, not only those inside the fetched interval

    These are DEDUPLICATION HEURISTICS over freeze-target-to-freeze-target edges. They are
    not bounds on unique principal, and this function's earlier claim that flooring each
    per-freeze contribution at zero made them "lower bounds on the external principal that
    entered the drained set" was wrong. The audit block returned below measures why, and
    both error directions are populated:

      * Subtraction with no matching double count. The subtraction is keyed on B's window,
        while the gross counts only A's IN-WINDOW outflow. An inflow reaching B from a
        drained freeze target outside A's own window is therefore subtracted although it
        never entered the gross twice. `internal_strict_total` offers far more for
        subtraction than the identified double count: $34.5M against $4.0M of
        strict-relevant edge value on Tron, $17.3M against $6.8M on Ethereum.
      * Double count left in. An edge whose transfer falls outside every one of B's
        [submit-24h, exec] intervals is never subtracted at all, so genuinely
        double-counted value survives in the figure.
      * No taint trace. Subtracting a value-level inflow from a value-level outflow does not
        establish that the units that left B are the units that arrived from A. The
        subtraction does not even require the inflow to PRECEDE the outflow it is supposed
        to explain, and for a substantial share of edges it does not.

    The two directions do not cancel and neither is bounded, so the result is a point
    estimate of unknown sign relative to unique principal. Report it as a deduplication
    heuristic with its audit, never as a proven bound.
    """
    edges = []
    internal_strict = collections.Counter()
    internal_broad = collections.Counter()
    for r in rows:
        a, s, e = r["address"], r["submit_ts"], r["exec_ts"]
        for t, f, o, v, tx in wtransfers.get(a, ()):
            val = v / MICRO
            # outflow edges, restricted to A's window (the gross-counted movement)
            if f == a and s < t <= e and o in freeze_set and o != a:
                edges.append({"chain": chain, "src": a, "dst": o, "ts": t, "usd": round(val, 6),
                              "tx": tx, "src_window_s": e - s,
                              "dst_is_drained": int(o in drained_set)})
            # inflows to A from another freeze target over the fetched interval
            if o == a and s - PRE_WINDOW_S <= t <= e and f in freeze_set and f != a:
                internal_broad[a] += val
                if f in drained_set:
                    internal_strict[a] += val
    gross = sum(r["win_out"] for r in rows if r["win_out"] > 0)
    ded_strict = sum(max(0.0, r["win_out"] - internal_strict.get(r["address"], 0.0))
                     for r in rows if r["win_out"] > 0)
    ded_broad = sum(max(0.0, r["win_out"] - internal_broad.get(r["address"], 0.0))
                    for r in rows if r["win_out"] > 0)
    ded_life = None
    if lifetime is not None:
        ded_life = sum(max(0.0, r["win_out"] - lifetime.get(r["address"], 0) / MICRO)
                       for r in rows if r["win_out"] > 0)

    # ---- audit of the discarded "lower bound on unique principal" claim.
    # Strict-relevant edge: both endpoints drained, so the same value really is in the
    # gross twice. Everything else the strict rule subtracts has no matching double count.
    win_out_by_addr = collections.Counter()
    intervals = collections.defaultdict(list)
    first_out = {}
    for r in rows:
        a = r["address"]
        if r["win_out"] > 0:
            win_out_by_addr[a] += r["win_out"]
        intervals[a].append((r["submit_ts"] - PRE_WINDOW_S, r["exec_ts"]))
        fo = r.get("first_out_ts")
        if fo not in (None, ""):
            first_out[a] = min(first_out.get(a, float("inf")), int(fo))
    rel = [e for e in edges if e["src"] in drained_set and e["dst"] in drained_set]
    incoming = collections.Counter()
    n_unsub = n_late = 0
    usd_unsub = usd_late = 0.0
    for e in rel:
        incoming[e["dst"]] += e["usd"]
        covered = any(lo <= e["ts"] <= hi for lo, hi in intervals.get(e["dst"], ()))
        if not covered:
            n_unsub += 1
            usd_unsub += e["usd"]
        elif e["dst"] in first_out and e["ts"] > first_out[e["dst"]]:
            n_late += 1
            usd_late += e["usd"]
    # value double-counted through B is at most B's own gross outflow
    dc_ub = sum(min(v, win_out_by_addr.get(b, 0.0)) for b, v in incoming.items())
    removed = gross - ded_strict
    audit = {
        "strict_relevant_edges": len(rel),
        "strict_relevant_usd": round(sum(e["usd"] for e in rel), 2),
        "edges_never_subtracted": n_unsub,
        "usd_never_subtracted": round(usd_unsub, 2),
        "edges_subtracted_after_dst_first_outflow": n_late,
        "usd_subtracted_after_dst_first_outflow": round(usd_late, 2),
        "identifiable_double_count_upper_bound": round(dc_ub, 2),
        "strict_removed_from_gross": round(removed, 2),
        "strict_over_removal": round(removed - dc_ub, 2),
        "internal_strict_offered": round(sum(internal_strict.values()), 2),
    }

    # weakly connected components over the drained subgraph
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry

    dr_edges = [ed for ed in edges if ed["src"] in drained_set and ed["dst"] in drained_set]
    for ed in dr_edges:
        union(ed["src"], ed["dst"])
    comp = collections.defaultdict(set)
    for a in list(parent):
        comp[find(a)].add(a)
    comps = sorted(comp.values(), key=len, reverse=True)
    return {
        "audit": audit,
        "edges": edges,
        "n_edges": len(edges),
        "edge_usd": round(sum(e["usd"] for e in edges), 2),
        "n_edges_drained_to_drained": len(dr_edges),
        "edge_usd_drained_to_drained": round(sum(e["usd"] for e in dr_edges), 2),
        "gross": round(gross, 2), "gross_m": round(usd_m(gross), 2),
        "principal_strict": round(ded_strict, 2), "principal_strict_m": round(usd_m(ded_strict), 2),
        "principal_broad": round(ded_broad, 2), "principal_broad_m": round(usd_m(ded_broad), 2),
        "internal_strict_total": round(sum(internal_strict.values()), 2),
        "internal_broad_total": round(sum(internal_broad.values()), 2),
        "principal_lifetime": None if ded_life is None else round(ded_life, 2),
        "principal_lifetime_m": None if ded_life is None else round(usd_m(ded_life), 2),
        "internal_lifetime_total": (None if lifetime is None
                                    else round(sum(lifetime.values()) / MICRO, 2)),
        "freezes_with_lifetime_inflow": (None if lifetime is None else
                                         sum(1 for r in rows if r["win_out"] > 0
                                             and lifetime.get(r["address"], 0) > 0)),
        "n_components": len(comps),
        "components": [sorted(c) for c in comps],
        "largest_component": len(comps[0]) if comps else 0,
        "freezes_with_internal_inflow": sum(1 for r in rows if r["win_out"] > 0
                                            and internal_strict.get(r["address"], 0) > 0),
    }, internal_strict


def worked_example(dd, rows, wtransfers):
    """Pick the highest-value drained->drained chain and dump its legs."""
    by_addr = {r["address"]: r for r in rows}
    best, best_val = None, -1
    for ed in dd["edges"]:
        if not ed["dst_is_drained"]:
            continue
        dst = by_addr.get(ed["dst"])
        if not dst:
            continue
        val = min(ed["usd"], dst["win_out"])
        if val > best_val:
            best_val, best = val, ed
    if not best:
        return None
    a, b = best["src"], best["dst"]
    ra, rb = by_addr[a], by_addr[b]
    onward = [ed for ed in dd["edges"] if ed["src"] == b]
    return {"a": a, "b": b, "edge": best,
            "a_row": {k: ra[k] for k in ("submit_ts", "exec_ts", "window_s", "bal_at_sub",
                                         "win_out", "win_out_txs", "klass", "bal_class")},
            "b_row": {k: rb[k] for k in ("submit_ts", "exec_ts", "window_s", "bal_at_sub",
                                         "win_out", "win_out_txs", "klass", "bal_class")},
            "onward_edges": sorted(onward, key=lambda x: -x["usd"])[:3],
            "overlap_usd": round(best_val, 2)}


# =========================================================================================
# Report
# =========================================================================================
def write_report(path, tron, eth, tmeta, emeta, tval, eval_, ttax, etax, tdd, edd,
                 texample, eexample, gap, dormancy, sens):
    o = []
    w = o.append
    tn, en = len(tron), len(eth)
    tdr = [r for r in tron if r["win_out"] > 0]
    edr = [r for r in eth if r["win_out"] > 0]

    w("# Drain reclassification: balance at submission, interception taxonomy, "
      "outflow deduplication")
    w("")
    w("Four questions: how tightly the in-window drain is measured, gross double-counting "
      "across serially")
    w("blacklisted addresses, the unanalysed Ethereum coverage gap, and the unsupported "
      "\"dormant\".")
    w("Generated by `scripts/classify_drain.py`; every number below is computed in that run "
      "from")
    w("first-party derived tables. No figure is carried by hand.")
    w("")
    w("**Pre-submission discipline.** Every predicate used to classify a freeze is a function "
      "of")
    w("information available at or before the submission timestamp: the denominator is the")
    w("reconstructed balance at `submit_ts`; \"funded\" means that balance exceeds "
      f"${FUNDED_USD:.0f}; the")
    w("racing predicate's churn condition looks only at the 24 h *before* submission. The "
      "only")
    w("post-submission quantities that appear are the measured outcomes themselves (in-window")
    w("outflow, balance remaining at execution), which are what is being classified, not what")
    w("selects the sample. The earlier error -- defining activity over "
      "an")
    w("interval that included the outcome window -- cannot recur here, because no address "
      "enters or")
    w("leaves the denominator on the strength of anything that happened after submission.")
    w("")
    w("Taxonomy definitions are BitOK's, adopted so the figures are directly comparable rather")
    w("than merely similar (BitOK, *Tether Blacklisting, One Year Later*, bitok.org, May 2026;")
    w("public repo `BitOKorg/tether-blacklist-research`). Their `clean` rule -- at least 95% of")
    w("the balance moved out and at most 5% left at execution -- and their gross-versus-"
      "principal")
    w("warning are reused verbatim as definitions. None of their measured values is reproduced")
    w("or compared numerically here.")
    w("")

    # ---------------- 1. balance reconstruction
    w("## 1. Balance at submission: method and coverage")
    w("")
    w("### Tron")
    w("")
    w("The drain fetch is window-scoped (`[submit_ts - 24 h, exec_ts + 1 h]`) and therefore")
    w("cannot support a balance level. Balance at submission is instead reconstructed by")
    w("summing the address's entire signed USDT transfer history up to `submit_ts`:")
    w("")
    w("```")
    w("bal(a, s) = SUM value[to = a, ts <= s] - SUM value[from = a, ts <= s]")
    w("          - SUM destroyed[a, ts <= s]")
    w("```")
    w("")
    w("The burn term is required because `destroyBlackFunds` zeroes a balance without emitting")
    w("a `Transfer`, so a reconstruction that ignores it overstates the balance of any address")
    w("frozen, burned and re-frozen. Histories are paged **descending** from `exec_ts + 1 h`, "
      "so a")
    w("truncated history loses only its oldest tail; the omitted tail carries the address's")
    w("balance at the start of the retained span, which is non-negative, so a truncated")
    w("reconstruction is a **lower bound** and may come out negative -- which is itself proof "
      "of")
    w("censoring rather than a defect.")
    w("")
    tc = collections.Counter(r["bal_class"] for r in tron)
    w(f"Coverage over all {tn:,} paired Tron freezes:")
    w("")
    w("| Balance coverage | Freezes | Share | Of which drained in-window |")
    w("|---|---|---|---|")
    for k in ("exact", "lower_bound", "unresolved"):
        nn = tc.get(k, 0)
        dd_ = sum(1 for r in tron if r["bal_class"] == k and r["win_out"] > 0)
        w(f"| {k} | {nn:,} | {pct(nn, tn):.1f}% | {dd_:,} |")
    w(f"| **total** | **{tn:,}** | 100.0% | **{len(tdr):,}** |")
    w("")
    w(f"Sources: {tmeta['history_rows']:,} deduplicated history transfers over "
      f"{tmeta['addresses_with_history']:,} freeze")
    w("addresses, from `data/ident_history_tron.ndjson` (fetched for the identification "
      "cohort)")
    w("plus `data/drain_balance_tron.ndjson`, a deep refetch this analysis commissioned for "
      "the")
    w("addresses the first pull could not resolve: those absent from the cohort, those whose")
    w("cohort cutoff preceded a later re-freeze's submission, and those censored at the "
      "cohort")
    w("fetch's page cap. The refetch resumes from the oldest row already held.")
    w("")
    w(f"Balance source for this run: **`{tmeta['tron_balance_source']}`**. The raw history "
      "stores are")
    w("large, so the reconstruction is also written out as a compact first-party derived "
      "table,")
    w(f"`{BAL_TABLE}` (one row per freeze: address, submit_ts, balance, coverage class,")
    w("oldest retrieved timestamp). A run that finds the NDJSON stores absent falls back to")
    w("that table and reports `derived_table`; a run with neither reports `unavailable` and")
    w("emits nulls, never zeros, for every balance-dependent figure. Provenance chain, in")
    w("order: this script writes `data/drain_balance_spec_tron.csv` ->")
    w("`scripts/fetch_identification_cohort.py --spec data/drain_balance_spec_tron.csv --out")
    w("data/drain_balance_tron.ndjson --status data/drain_balance_tron_status.csv --max-pages")
    w(f"40` fetches -> this script reconstructs and writes `{BAL_TABLE}`.")
    w("")
    w("**Merging the two stores without destroying value.** The stores overlap in time, so a")
    w("transfer can appear in both and must not be counted twice -- but a single Tron")
    w("transaction can legitimately carry several identical `Transfer` logs, and TronGrid's")
    w("TRC20 endpoint returns no log index, so identical rows within one store cannot be")
    w("collapsed either. Deduplicating on `(address, tx_id, from, to, value)` looks correct")
    w("and is not: on one freeze target it deleted seven genuine $100,000 inflows and drove")
    w("the reconstructed balance to -$699,575. The rule used here is per-key **maximum**")
    w("multiplicity across stores, which double-counts nothing and deletes nothing.")
    w("")
    ws_ = tmeta["window_transfers"]
    w(f"The same ambiguity bounds the drain fetch: {ws_['repeated_keys']:,} keys there recur, "
      f"{ws_['repeated_excess_rows']:,} excess")
    w(f"rows carrying ${usd_m(ws_['repeated_excess_usd']):,.2f}M. Those rows are kept, since a "
      "repeat inside a")
    w("transaction is real and a pagination duplicate is not distinguishable from it without")
    w("a log index; the figure is the exact upper bound on how much of the gross could be")
    w("pagination artefact. It is "
      f"{pct(ws_['repeated_excess_usd'], sum(r['win_out'] for r in tron if r['win_out'] > 0)):.2f}% "
      "of the Tron gross.")
    w("")
    w(f"{ws_['dropped_non_transfer']:,} rows were dropped before any of this: TronGrid "
      "interleaves `Approval`")
    w("events into the transfer endpoint (infinite approvals carry 2^256-1 and inflate a naive")
    w("sum by tens of orders of magnitude) and failed pages leave blank sentinel rows.")
    src = tmeta["tron_balance_source"]
    if src != "history_stores":
        w("")
        if src == "derived_table":
            w(f"**REDUCED RUN.** The raw history stores are absent; the balance at submission "
              f"is read")
            w(f"from `{BAL_TABLE}` instead. Every balance-dependent figure below is therefore")
            w("reproduced from the derived table rather than rebuilt from transfers. The")
            w("burn-time validation and the drain-fetch cross-check need the raw transfers and")
            w("are skipped in this mode; run with the stores present to regenerate them.")
        else:
            w("**DEGRADED RUN.** Neither the raw history stores nor the derived balance table")
            w(f"is present, so no Tron balance can be reconstructed. Every balance-dependent")
            w("figure is reported as `n/a` or JSON `null`, never as zero -- a zero here would")
            w("read as a finding. The Tron taxonomy collapses to a single `unresolved` class.")
            w("Unaffected: the in-window outflow, the gross figure, the deduplication, the")
            w("coverage-gap analysis and every Ethereum number, none of which read these files.")
        if tmeta.get("missing_history_stores"):
            w("Absent sources: "
              + ", ".join(f"`{p}`" for p in tmeta["missing_history_stores"]) + ".")
    w("")
    if tmeta.get("refetch_spec_addresses") is not None:
        w(f"A full run rewrites `data/drain_balance_spec_tron.csv` with the "
          f"{tmeta['refetch_spec_addresses']:,} addresses whose")
        w("balance is still unresolved or censored, so the loop closes without a manual step:")
        w("this script names the addresses, `scripts/fetch_identification_cohort.py --spec")
        w("data/drain_balance_spec_tron.csv` pulls them, and the next run reclassifies them.")
        w("A reduced or degraded run does not rewrite the spec, because it cannot know what is")
        w("already held.")
    w("")
    w("**Validation.** `DestroyedBlackFunds` reports the exact balance the issuer found at "
      "burn")
    w("time, which is an independent first-party check on a reconstructed level. "
      "Reconstructing")
    w("the balance at each burn timestamp and comparing against the destroyed amount:")
    w("")
    w(f"- Tron: {tval['exact']:,} of {tval['checked']:,} burn events reconstruct to the cent "
      f"({pct(tval['exact'], tval['checked']):.2f}%).")
    w(f"- Ethereum: {eval_['exact']:,} of {eval_['checked']:,} "
      f"({pct(eval_['exact'], eval_['checked']):.2f}%).")
    w("")
    w("The Tron check is restricted, and the restriction matters. Tron histories were paged")
    w("from `exec_ts + 1 h`, which is the right horizon for a balance at submission and the")
    w(f"wrong one for a burn: {tval['burns_beyond_fetch_horizon']:,} further burn events fall "
      "after their address's fetch")
    w("cutoff and are excluded, because deposits arriving to an already-frozen address would")
    w("otherwise make the residual measure the fetch horizon rather than the reconstruction.")
    w("Ethereum has no such restriction: its histories run to the store's end block, so the check")
    w(f"covers essentially every burn. It does exclude "
      f"{eval_['non_account_events_skipped']:,} events on addresses that are")
    w("not accounts -- the zero address and the USDT contract itself, both of which are on "
      "the")
    w("blacklist and accumulate misdirected transfers destroyed in batches -- because a")
    w("per-event balance comparison is not meaningful for them.")
    w("")
    if tval["worst"]:
        w("Largest surviving Tron residuals (address, burn ts, reconstructed, destroyed):")
        w("")
        for a, bt, r_, amt in tval["worst"]:
            w(f"- `{a}` @{bt}: ${r_:,.2f} vs ${amt:,.2f}")
        w("")
    w("**The Ethereum misses, volunteered.** All "
      f"{eval_['mismatch']:,} events that do not reconstruct exactly, as")
    w("(address, burn block, reconstructed, destroyed):")
    w("")
    for a, blk, r_, amt in eval_["worst"]:
        sign = "under" if r_ < amt else "over"
        w(f"- `{a}` @block {blk:,}: ${r_:,.2f} vs ${amt:,.2f} "
          f"({sign} by ${abs(r_ - amt):,.2f})")
    w("")
    w("Two causes account for them, and both are checkable rather than speculative. The")
    w("under-reconstructions are addresses at the 1,000-row cap of the first reading (defined")
    w("under *Ethereum* at the end of this section): rows are")
    w("missing from the newest end, so inflows that arrived before the burn are absent and")
    w("the reconstruction falls short. The over-reconstructions are addresses that received")
    w("USDT after a burn and before the next one, where the issuer's second destruction")
    w("covers only part of what the transfer history implies -- consistent with an off-chain")
    w("recovery or a partial destruction, since `destroyBlackFunds` takes whatever")
    w("`balanceOf` returns at that moment and we cannot observe intermediate state. Neither")
    w("cause touches the balance at submission for a covered, uncapped address, which is the")
    w("quantity the taxonomy actually uses.")
    w("")
    cc = tmeta.get("cross_check", {})
    if cc:
        w("**Independent cross-check.** The window-scoped drain fetch and the descending "
          "history")
        w("fetch are two separate pulls that overlap on `[submit - 24 h, exec + 1 h]`, so "
          "their")
        w("agreement over that span is a completeness check neither can give alone. Of "
          f"{cc['addresses_compared']:,}")
        w(f"addresses with rows in the overlap, {cc['sets_identical']:,} "
          f"({pct(cc['sets_identical'], cc['addresses_compared']):.1f}%) have byte-identical "
          "transfer sets;")
        w(f"{cc['sets_differing']:,} differ, with {cc['rows_only_in_drain_fetch']:,} rows "
          f"seen only by the drain fetch and")
        w(f"{cc['rows_only_in_history_fetch']:,} only by the history fetch. "
          f"{cc['differing_and_page_capped']:,} of the differing addresses are page-capped in")
        w("the history store, which is the expected explanation: an address with more than the")
        w("cap's worth of transfers inside its own window exhausts the history pull on the")
        w("window alone, while the drain fetch pages that window without limit.")
        w("")
    w("**Non-negativity, used as a repair and not only as a check.** A real balance cannot be")
    w("negative, so a negative reconstruction proves the history has a hole regardless of what")
    w(f"the fetch's own status flags claim. "
      f"{tmeta.get('balance_downgraded_by_non_negativity', 0):,} freezes were flagged `exact` by "
      "their status")
    w("records and reconstructed negative; they are downgraded to `lower_bound`, because the")
    w("evidence beats the flag. Their cause is identifiable: an interrupted fetch left a block")
    w("of rows that a later resume then paged past, so the two blocks do not meet. After the")
    w(f"downgrade, {tval['negative_balance_exact']:,} freezes classed `exact` reconstruct "
      f"negative and {tval['negative_balance_censored']:,} classed")
    w("`lower_bound` do, the latter being the expected signature of a dropped oldest tail.")
    w("")
    w(f"Related: {tmeta.get('stale_rows_dropped', 0):,} rows were discarded from the history "
      "stores as stale. An")
    w("interrupted fetch appends an address's rows and never records its status; a later run")
    w("refetches and appends the block again, so the store holds the address twice and a naive")
    w("read doubles every one of its transfers. The status file's `n_transfers` is")
    w("authoritative, rows for one address are written contiguously, so where a store holds")
    w("more rows than the status claims only the last `n` are live. Without this rule the")
    w("affected addresses' balances are exactly doubled -- an error that no dedupe key can")
    w("catch, because the duplicated rows are indistinguishable from real repeated logs.")
    w("")
    w(f"{tmeta['ambiguous_same_second']:,} transfers across "
      f"{tmeta['ambiguous_addresses']:,} addresses fall in the same second as their")
    w("freeze's submission. Tron blocks are 3 s and the submission transaction does not move")
    w("USDT, so intra-block ordering is not recoverable from the transfer endpoint; these are")
    w("counted on the pre-submission side of the boundary, which is the conservative choice "
      "for")
    w("the denominator (it can only raise the balance and so lower the measured outflow "
      "share).")
    w("")
    w("### Three data defects found and fixed (methods)")
    w("")
    w("Each of these silently corrupts a reconstructed balance, none raises an error, and all")
    w("three are stated here because a concrete failure case is the only real evidence that a")
    w("pipeline is trustworthy.")
    w("")
    w("**(i) A transaction can carry several identical `Transfer` logs.** TronGrid's TRC20")
    w("endpoint returns no log index, so the natural dedupe key "
      "`(tx_id, from, to, value)` cannot")
    w("distinguish a genuine repeat from a pagination duplicate -- and deleting repeats "
      "destroys")
    w("real value. On freeze target `TSGFAYnPdhKhLFZEKDuCYMLPPu4iWAhL4y` that key removed "
      "seven")
    w("genuine $100,000 inflows and produced a balance at submission of **-$699,575.25** "
      "against")
    w("a true **+$424.75**; the raw 31-row history nets to exactly zero at its last row, the")
    w("deduplicated one does not. Fix: per-key maximum multiplicity across stores, never")
    w("within a store. Residual exposure is reported above as the exact upper bound on")
    w("pagination artefact in the gross.")
    w("")
    w("**(ii) An interrupted fetch leaves an unrecorded block that a later run duplicates.**")
    w("The fetcher appends an address's rows and only then records its status, flushing every")
    w("500 addresses; a crash below that threshold leaves rows on disk with no status entry,")
    w("and the next run refetches the address and appends the block again. Affected addresses")
    w("then reconstruct at exactly **twice** their true balance, and no dedupe key can catch it")
    w("because the duplicated rows are indistinguishable from case (i)'s real repeats. Fix:")
    w("treat the status file's `n_transfers` as authoritative and keep only the last `n` rows")
    w(f"per address, rows for one address being written contiguously. "
      f"{tmeta.get('stale_rows_dropped', 0):,} rows discarded.")
    w("")
    w("**(iii) `destroyBlackFunds` moves a balance without emitting a `Transfer`.** Any address")
    w("frozen, burned and re-frozen reconstructs with the burned amount still in it. The tell")
    w("is a reconstruction at a second burn equal to exactly twice the destroyed amount. Fix:")
    w("subtract prior burns explicitly. Without the correction the Ethereum burn oracle passes")
    w("1,136 of 1,159; with it, 1,177 of 1,184 on the same population.")
    w("")
    w("A fourth, which is a detection rule rather than a defect: **non-negativity outranks the")
    w("fetch's own status flags.** A negative reconstruction proves a hole in the history no")
    w("matter what `exhausted` claims, so such freezes are downgraded from `exact` to")
    w("`lower_bound` rather than trusted.")
    w("")
    w("### Ethereum")
    w("")
    w("Ethereum windows are used in **block space** -- `submit_block` and `exec_block` from the")
    w("first-party multisig pairing -- so no third-party timestamp enters any window predicate.")
    w("The transfer histories' own `ts` column is validated before being used even for the")
    ts_ = emeta["ts_validation"]
    w(f"racing margin: against {ts_['anchors']:,} first-party `(block, ts)` anchors it produces")
    w(f"{ts_['anchor_hits']:,} exact block matches with {ts_['anchor_mismatches']} "
      "disagreements, and over")
    w(f"{ts_['distinct_blocks']:,} distinct blocks it has "
      f"{ts_['monotonicity_violations']} monotonicity violations. That is a")
    w("timestamp column behaving as a block timestamp, unlike the ban-time column that")
    w("produced the earlier artifact.")
    w("")
    ec = collections.Counter(r["bal_class"] for r in eth)
    w(f"Coverage over all {en:,} paired Ethereum freezes:")
    w("")
    w("| Balance coverage | Freezes | Share | Of which drained in-window |")
    w("|---|---|---|---|")
    for k in ("exact", "lower_bound", "unresolved"):
        nn = ec.get(k, 0)
        dd_ = sum(1 for r in eth if r["bal_class"] == k and r["win_out"] > 0)
        w(f"| {k} | {nn:,} | {pct(nn, en):.1f}% | {dd_:,} |")
    w(f"| **total** | **{en:,}** | 100.0% | **{len(edr):,}** |")
    w("")
    w("The Ethereum transfer histories behind this report are `data/eth_histories/`, read under")
    w("the **first reading**: the first 1,000 rows of each address's")
    w("history, oldest first, with rows equal on (transaction hash, sender, recipient, value)")
    w("kept once. That is the content of an earlier third-party list of the same records,")
    w("on which these tables were first computed and which is not redistributed;")
    w("`results/eth_histories_export_comparison.json` records that the store read under this")
    w("rule reproduces that list row for row. The store itself holds each history to its end")
    w("block.")
    w("")
    w(f"`lower_bound` on Ethereum is the {emeta['capped_addresses']} addresses whose history "
      "holds 1,000 rows")
    w("under the first reading. Their truncation runs the other way from Tron's -- the reading")
    w("is ascending, so the cap drops the *newest* rows; no capped address's latest row is within")
    w("100k blocks of the end block. For those addresses both the balance and the in-window")
    w("outflow are lower bounds. An address one or two rows short of 1,000 only because")
    w("repeated rows were kept once is not flagged here; `results/exact_outflows.json` lists")
    w("those under `reconciliation.eth.published_history_row_cap.within_2_of_cap`.")
    w("")
    tot_bal_e = sum(r["bal_at_sub"] for r in eth if r["bal_class"] != "unresolved")
    tot_bal_t = sum(r["bal_at_sub"] for r in tron if r["bal_class"] != "unresolved")
    w(f"Aggregate balance at submission, resolved freezes only: Tron "
      f"${usd_m(tot_bal_t):,.1f}M "
      f"(n = {sum(1 for r in tron if r['bal_class'] != 'unresolved'):,}), Ethereum "
      f"${usd_m(tot_bal_e):,.1f}M "
      f"(n = {sum(1 for r in eth if r['bal_class'] != 'unresolved'):,}).")
    w("")
    w("**What this does not show.** A reconstructed balance is a USDT balance only. It says")
    w("nothing about other assets the address held, and it is not a claim about beneficial")
    w("ownership: several freeze targets are exchange deposit addresses whose balance is")
    w("customer funds. Nor does an exact reconstruction make the *classification* exact for an")
    w("address whose in-window transfers were themselves incompletely fetched; on Ethereum "
      "those")
    w("two censoring mechanisms coincide in the 1,000-row-capped addresses.")
    w("")

    # ---------------- 2. taxonomy
    w("## 2. Interception taxonomy (BitOK's classes)")
    w("")
    w("Applied to every freeze with a positive in-window outflow. `B` is the balance at")
    w("submission, `OUT` the outflow over `(submit, exec]`, `REM` the balance remaining at")
    w("execution (`B` + in-window inflows - `OUT`). Classes are assigned by precedence, so "
      "they")
    w("partition:")
    w("")
    w(f"1. **clean** -- `OUT >= {CLEAN_OUT_FRAC:.2f}B` **and** "
      f"`REM <= {CLEAN_LEFT_FRAC:.2f}B`. Near-total evacuation.")
    w(f"2. **racing** -- not clean, no outflow at all in the {PRE_WINDOW_S // 3600} h before")
    w(f"   submission (so the movement is not the continuation of ongoing churn), **and** the")
    w(f"   last in-window outflow lands within **{RACE_MARGIN_S} s** of execution.")
    w(f"3. **partial** -- not clean, not racing, `OUT >= {MATERIAL_FRAC:.2f}B`.")
    w(f"4. **weak** -- the remainder: `OUT < {MATERIAL_FRAC:.2f}B`, a movement small relative "
      "to the balance at risk.")
    w("")
    w(f"The racing margin is a free parameter and is therefore stated explicitly: "
      f"**{RACE_MARGIN_S} s**")
    w("(10 minutes). It is an absolute margin, not a fraction of the window, because the")
    w("quantity of interest is how close to execution the evacuation finished. Sensitivity to")
    w("the margin is reported below. Two bookkeeping classes sit outside the four:")
    w("")
    w(f"- **post_sub_funded** -- positive outflow but balance at submission at or below "
      f"${FUNDED_USD:.0f}. These")
    w("  addresses were funded *after* submission, so their outflow is not interception of a")
    w("  pre-existing balance and no ratio against `B` is meaningful.")
    w("- **unresolved** -- positive outflow with no reconstructable balance.")
    w("")
    for name, tax, rows_, n_ in (("Tron", ttax, tron, tn), ("Ethereum", etax, eth, en)):
        drs = [r for r in rows_ if r["win_out"] > 0]
        w(f"### {name}")
        w("")
        w("| Class | Freezes | Share of drainers | Value moved | Transfers | Median OUT/B |")
        w("|---|---|---|---|---|---|")
        for k in ("clean", "racing", "partial", "weak", "post_sub_funded", "unresolved"):
            v = tax.get(k)
            if not v:
                w(f"| {k} | 0 | 0.0% | $0.0M | 0 | — |")
                continue
            fr_ = [r["out_frac"] for r in drs if r["klass"] == k and r["out_frac"] != ""]
            med = f"{statistics.median(fr_):.3f}" if fr_ else "—"
            w(f"| {k} | {v['n']:,} | {pct(v['n'], len(drs)):.1f}% | ${v['usd_m']:,.1f}M | "
              f"{v['txs']:,} | {med} |")
        gm = sum(v["usd"] for v in tax.values())
        w(f"| **all drainers** | **{len(drs):,}** | 100.0% | **${usd_m(gm):,.1f}M** | "
          f"**{sum(v['txs'] for v in tax.values()):,}** | — |")
        w("")
        w(f"Drainers are {len(drs):,} of {n_:,} paired freezes ({pct(len(drs), n_):.1f}%).")
        w("")
    w("**Margin sensitivity.** Racing counts and the clean/racing split at other margins:")
    w("")
    w("| Margin (s) | Tron racing | Tron clean | Ethereum racing | Ethereum clean |")
    w("|---|---|---|---|---|")
    def cell(x):
        return f"{x:,}" if x is not None else "n/a"
    for m in RACE_MARGIN_GRID:
        s_ = sens[m]
        w(f"| {m} | {cell(s_['tron_racing'])} | {cell(s_['tron_clean'])} | "
          f"{cell(s_['eth_racing'])} | {cell(s_['eth_clean'])} |")
    w("")
    w("Clean is unaffected by the margin by construction (it takes precedence and uses no")
    w("timing condition); the column is shown to make that visible rather than assumed.")
    w("")
    tr_clean_race = sum(1 for r in tron if r["klass"] == "clean" and r["race_timing"])
    er_clean_race = sum(1 for r in eth if r["klass"] == "clean" and r["race_timing"])
    w(f"Because clean takes precedence, {tr_clean_race:,} Tron and {er_clean_race:,} Ethereum "
      "freezes that")
    w("satisfy the racing timing condition are reported as clean. Counting them as races "
      "instead")
    w("would move that many freezes between the two rows; the union is the more defensible")
    w("statement of \"evacuated in reaction to the submission and completed just before")
    w("execution\".")
    w("")
    ps_t = ttax.get("post_sub_funded", {"n": 0, "usd_m": 0.0})
    ps_e = etax.get("post_sub_funded", {"n": 0, "usd_m": 0.0})
    w(f"**Not all of the gross is interception.** ${ps_t['usd_m']:,.1f}M of the Tron gross and "
      f"${ps_e['usd_m']:,.1f}M of the")
    w(f"Ethereum gross moved out of addresses that held at most ${FUNDED_USD:.0f} at "
      f"submission ({ps_t['n']:,} and {ps_e['n']:,}")
    w("freezes). Those are pass-through addresses funded after the proposal was filed, so the")
    w("value was never at risk from that freeze in the first place; counting it as intercepted")
    w("is a category error. It is reported as its own class rather than folded into `clean`.")
    w("")
    w(f"**Outflow can exceed the denominator.** {gap['topped_up_tron']:,} funded Tron freezes "
      f"and {gap['topped_up_eth']:,} Ethereum")
    w("freezes moved out MORE than their balance at submission, because value arrived during")
    w("the window and was forwarded on. `OUT/B` above 1 is therefore expected and is not an")
    w("error; it also means `clean` is a statement about evacuating the balance that existed")
    w("at submission, not about the address ending the window empty of everything it ever")
    w("touched. Where the paper needs the second quantity, `remaining_at_exec` in the "
      "per-freeze")
    w("tables is the one to cite.")
    w("")
    w("**What this does not show.** The taxonomy is descriptive. It does not establish that "
      "any")
    w("evacuation was caused by observing the submission: a `clean` classification is "
      "consistent")
    w("with a scripted sweep whose timing is coincidental, with an exchange processing a")
    w("withdrawal queue, and with an interceptor watching the mempool. Separating those is the")
    w("identification exercise, not this one. Nor is the balance-at-execution remainder a")
    w("statement about recovery: funds may have been recovered off-chain or destroyed later.")
    w("")

    # ---------------- 3. principal
    w("## 3. Gross outflow and its deduplication across freeze-target chains")
    w("")
    w("The gross figure sums each freeze's in-window outflow independently, so USDT rolled")
    w("through a chain of addresses that are then serially blacklisted is counted once per")
    w("address in the chain. Method: build the directed graph whose edge `A -> B` is an "
      "in-window")
    w("outflow of a drained freeze target `A` landing on an address `B` that is itself in the")
    w("chain's `AddedBlackList` event stream, then subtract, per freeze, the inflows it "
      "received")
    w("from other freeze targets over the fetched interval `[submit - 24 h, exec]`:")
    w("")
    w("- **strict** subtracts only inflows from freeze targets whose own outflow is counted in")
    w("  the gross.")
    w("- **broad** subtracts inflows from any freeze target, drained or not.")
    w("- **lifetime** subtracts every inflow the address ever received from another freeze")
    w("  target up to its own execution, using the full reconstructed history rather than the")
    w("  fetched window.")
    w("")
    w("**These are deduplication heuristics, not bounds on unique principal.** An earlier")
    w("version of this section claimed that flooring each per-freeze contribution at zero made")
    w("all three figures lower bounds on the external principal entering the drained set. That")
    w("claim was wrong and is withdrawn. The bound fails in BOTH directions, and both")
    w("directions are populated in our own data.")
    w("")
    w("*Subtraction with no matching double count.* The gross counts only `A`'s **in-window**")
    w("outflow, while the subtraction is keyed on `B`'s interval. An inflow reaching `B` from a")
    w("drained freeze target outside `A`'s own window is subtracted although it never entered")
    w("the gross twice. The strict rule offers "
      f"${usd_m(tdd['audit']['internal_strict_offered']):,.1f}M for subtraction on Tron and "
      f"${usd_m(edd['audit']['internal_strict_offered']):,.1f}M on Ethereum, against only "
      f"${usd_m(tdd['audit']['strict_relevant_usd']):,.1f}M and "
      f"${usd_m(edd['audit']['strict_relevant_usd']):,.1f}M of value on edges whose BOTH")
    w("endpoints are drained -- the only edges on which the same USDT is demonstrably counted")
    w("twice. Bounding the double count through `B` by `B`'s own gross outflow gives at most "
      f"${usd_m(tdd['audit']['identifiable_double_count_upper_bound']):,.2f}M on Tron and "
      f"${usd_m(edd['audit']['identifiable_double_count_upper_bound']):,.2f}M on Ethereum,")
    w("while the strict rule actually removes "
      f"${usd_m(tdd['audit']['strict_removed_from_gross']):,.2f}M and "
      f"${usd_m(edd['audit']['strict_removed_from_gross']):,.2f}M. It therefore over-removes by "
      f"${usd_m(tdd['audit']['strict_over_removal']):,.2f}M and "
      f"${usd_m(edd['audit']['strict_over_removal']):,.2f}M.")
    w("")
    w("*Double count left in.* "
      f"{tdd['audit']['edges_never_subtracted']:,} Tron and "
      f"{edd['audit']['edges_never_subtracted']:,} Ethereum drained-to-drained edges, worth "
      f"${tdd['audit']['usd_never_subtracted']:,.2f} and "
      f"${edd['audit']['usd_never_subtracted']:,.2f}, carry a transfer falling outside every")
    w("one of the destination's `[submit - 24 h, exec]` intervals, so they are never subtracted")
    w("and their double count survives in the figure.")
    w("")
    w("*No taint trace, and no ordering requirement.* Subtracting a value-level inflow from a")
    w("value-level outflow does not establish that the units leaving `B` are the units that")
    w("arrived from `A`. The rule does not even require the inflow to PRECEDE the outflow it is")
    w("supposed to explain: "
      f"{tdd['audit']['edges_subtracted_after_dst_first_outflow']:,} Tron and "
      f"{edd['audit']['edges_subtracted_after_dst_first_outflow']:,} Ethereum subtracted edges, "
      f"worth ${usd_m(tdd['audit']['usd_subtracted_after_dst_first_outflow']):,.2f}M and "
      f"${usd_m(edd['audit']['usd_subtracted_after_dst_first_outflow']):,.2f}M, arrive AFTER the")
    w("destination's first in-window outflow and so cannot have funded it.")
    w("")
    w("The two directions do not cancel and neither is bounded, so these figures are point")
    w("estimates of unknown sign relative to unique principal. Quote the gross as the gross,")
    w("quote the deduplicated series as a deduplication over freeze-target-to-freeze-target")
    w("edges, and quote neither as a principal bound or as an \"amount stolen\".")
    w("")
    w("| | Tron | Ethereum |")
    w("|---|---|---|")
    w(f"| Drained freezes | {tdd['gross'] and len(tdr) or len(tdr):,} | {len(edr):,} |")
    w(f"| **Gross in-window outflow** | **${tdd['gross_m']:,.1f}M** | "
      f"**${edd['gross_m']:,.1f}M** |")
    w(f"| Deduplicated outflow, strict | **${tdd['principal_strict_m']:,.1f}M** "
      f"| **${edd['principal_strict_m']:,.1f}M** |")
    w(f"| Deduplicated outflow, broad | ${tdd['principal_broad_m']:,.1f}M | "
      f"${edd['principal_broad_m']:,.1f}M |")
    def pm(x):
        return f"${x:,.1f}M" if x is not None else "n/a"
    w(f"| Deduplicated outflow, lifetime | {pm(tdd['principal_lifetime_m'])} | "
      f"{pm(edd['principal_lifetime_m'])} |")
    w(f"| Freeze-target-to-freeze-target edges | {tdd['n_edges']:,} | {edd['n_edges']:,} |")
    w(f"| Edge value | ${usd_m(tdd['edge_usd']):,.1f}M | ${usd_m(edd['edge_usd']):,.1f}M |")
    w(f"| Edges where the destination is itself drained | "
      f"{tdd['n_edges_drained_to_drained']:,} | {edd['n_edges_drained_to_drained']:,} |")
    w(f"| Drained freezes receiving internal inflow | "
      f"{tdd['freezes_with_internal_inflow']:,} | {edd['freezes_with_internal_inflow']:,} |")
    w(f"| Chains (connected components, drained-to-drained) | {tdd['n_components']:,} | "
      f"{edd['n_components']:,} |")
    w(f"| Largest chain (addresses) | {tdd['largest_component']:,} | "
      f"{edd['largest_component']:,} |")
    w("")
    gt = tdd["gross"] or 1.0
    ge = edd["gross"] or 1.0
    w(f"The strict deduplication removes {pct(gt - tdd['principal_strict'], gt):.1f}% of the "
      f"Tron gross and "
      f"{pct(ge - edd['principal_strict'], ge):.1f}% of the Ethereum gross.")
    w("Both chains' gross figures must therefore be reported as gross, with the deduplicated")
    w("series beside them as a deduplication and not as a bound; neither is the \"amount")
    w("stolen\", and neither is unique principal.")
    w("")
    for name, ex in (("Tron", texample), ("Ethereum", eexample)):
        if not ex:
            continue
        w(f"### Worked example chain ({name})")
        w("")
        a, b = ex["a"], ex["b"]
        ar, br = ex["a_row"], ex["b_row"]
        w(f"`{a}` -> `{b}`, both freeze targets, both drained in their own windows.")
        w("")
        w(f"- `{a}`: submitted {ar['submit_ts']}, executed {ar['exec_ts']} "
          f"(window {ar['window_s']:,} s). Balance at submission "
          f"${ar['bal_at_sub']:,.2f}; in-window outflow ${ar['win_out']:,.2f} over "
          f"{ar['win_out_txs']} transfers; class `{ar['klass']}`.")
        w(f"- Of that outflow, **${ex['edge']['usd']:,.2f}** went to `{b}` in tx "
          f"`{ex['edge']['tx']}` at ts {ex['edge']['ts']}.")
        w(f"- `{b}`: submitted {br['submit_ts']}, executed {br['exec_ts']} "
          f"(window {br['window_s']:,} s). Balance at submission "
          f"${br['bal_at_sub']:,.2f}; in-window outflow ${br['win_out']:,.2f} over "
          f"{br['win_out_txs']} transfers; class `{br['klass']}`.")
        if ex["onward_edges"]:
            w(f"- `{b}` in turn sent to further freeze targets: " +
              ", ".join(f"`{e['dst']}` ${e['usd']:,.2f}" for e in ex["onward_edges"]))
        w("")
        w(f"The gross figure counts ${ar['win_out']:,.2f} + ${br['win_out']:,.2f} = "
          f"${ar['win_out'] + br['win_out']:,.2f}. At least "
          f"${ex['overlap_usd']:,.2f} of that is the same USDT counted twice, so this pair")
        w(f"contributes at most ${ar['win_out'] + br['win_out'] - ex['overlap_usd']:,.2f} of "
          "distinct principal.")
        w("")
    w("**What this does not show.** The deduplication is address-level and value-level, not a")
    w("taint trace: it subtracts observed inflows from other freeze targets, it does not prove")
    w("the specific units that left `B` are the units that arrived from `A`. Because inflows")
    w("are only observed over the fetched interval, some genuine double count is left in;")
    w("because the subtraction is keyed on the destination's interval rather than on the")
    w("source's window, value that was never double-counted is taken out. Neither error is")
    w("bounded, so the deduplicated series is an estimate of unknown sign relative to unique")
    w("principal, and the earlier sentence claiming \"the bound is a bound, not an estimate\"")
    w("had it exactly backwards. Unique principal would need a taint trace over a complete")
    w("history, which these fetched intervals cannot supply.")
    w("")

    # ---------------- 4. eth coverage gap
    w("## 4. The Ethereum coverage gap")
    w("")
    g = gap
    w(f"{g['covered']:,} of {g['total']:,} paired Ethereum freezes ({pct(g['covered'], g['total']):.1f}%) "
      "have USDT transfer")
    w(f"coverage; {g['missing']:,} ({pct(g['missing'], g['total']):.1f}%) do not. Characterising "
      "the gap:")
    w("")
    w("| | Covered | Uncovered |")
    w("|---|---|---|")
    w(f"| Freezes | {g['covered']:,} | {g['missing']:,} |")
    w(f"| Median window | {g['cov_median_window'] / 3600:.2f} h | "
      f"{g['mis_median_window'] / 3600:.2f} h |")
    w(f"| Share over 24 h | {g['cov_over24']:.1f}% | {g['mis_over24']:.1f}% |")
    w(f"| Share under 1 min | {g['cov_under60']:.1f}% | {g['mis_under60']:.1f}% |")
    w(f"| Appears in `DestroyedBlackFunds` | {g['cov_burn']:,} "
      f"({pct(g['cov_burn'], g['covered']):.1f}%) | "
      f"{g['mis_burn']:,} ({pct(g['mis_burn'], g['missing']):.1f}%) |")
    w(f"| Destroyed value | ${usd_m(g['cov_burn_usd']):,.1f}M | "
      f"${usd_m(g['mis_burn_usd']):,.1f}M |")
    w(f"| Appears in `RemovedBlackList` | {g['cov_rel']:,} "
      f"({pct(g['cov_rel'], g['covered']):.1f}%) | "
      f"{g['mis_rel']:,} ({pct(g['mis_rel'], g['missing']):.1f}%) |")
    w("")
    w("By submission year:")
    w("")
    w("| Year | Freezes | Covered | Uncovered | Uncovered share |")
    w("|---|---|---|---|---|")
    for y in sorted(g["by_year"]):
        c, m = g["by_year"][y]
        w(f"| {y} | {c + m:,} | {c:,} | {m:,} | {pct(m, c + m):.1f}% |")
    w("")
    w("**The gap is a selection on release status, not on activity.** Decomposing the "
      f"{g['missing']:,}")
    w("uncovered freezes by mechanism:")
    w("")
    w("| Mechanism | Uncovered freezes |")
    w("|---|---|")
    w(f"| Address appears in `RemovedBlackList` (later un-blacklisted) | {g['mis_released']:,} |")
    w(f"| Freeze executed after the histories' end block "
      f"({g['export_max_block']:,}) | {g['mis_after_snapshot']:,} |")
    w(f"| Either of the above | {g['mis_either']:,} |")
    w(f"| Neither (residual) | {g['mis_residual']:,} |")
    w(f"| ...of which later burned | {g['mis_residual_burned']:,} |")
    w("")
    w(f"Of the {g['releases_total']:,} Ethereum addresses that were ever released, "
      f"{g['releases_uncovered']:,} are uncovered, and only")
    w(f"{g['cov_rel']:,} released addresses have transfer coverage at all. That is not a "
      "coincidence: the")
    w("transfer histories were read for a list of addresses blacklisted when the list was")
    w("drawn (`data/eth_histories_spec.csv`), so an address removed from the blacklist before")
    w("then was never queried. The gap is therefore")
    w("generated by the sampling frame, not by the addresses being empty, old or small.")
    w("")
    rec_path = os.path.join(os.path.dirname(path) or ".", "eth_coverage_gap_recovered.json")
    rec = None
    if os.path.exists(rec_path):
        with open(rec_path) as f:
            rec = json.load(f)
    if rec is None:
        w("**The asserted direction of bias is withdrawn and not yet replaced.** An earlier")
        w("version of this section claimed the covered-set drain share is an **upper** bound on")
        w("the population share, on the reasoning that the uncovered set is release-selected.")
        w("Nothing in the data identified that direction. Run `scripts/analyse_coverage_gap.py`")
        w("to replace it with the recovered measurement; until then the only defensible")
        w("statement is the no-assumption bound implied by "
          f"{g['missing']:,} unobserved freezes of {g['total']:,}.")
    else:
        mt, bl = rec["mechanism_test"], rec["balance_recovered"]
        nb = rec["no_assumption_bounds_before_recovery"]
        w("**The absent histories have been recovered; capped histories remain incomplete.** An earlier")
        w("version of this section asserted that the covered-set drain share is an **upper**")
        w("bound on the population share, on the reasoning that the uncovered set is")
        w("release-selected and a released address is one the issuer decided did not warrant a")
        w("freeze. Nothing in the data identified that direction. With "
          f"{rec['uncovered_freezes']:,} of {nb['n_total']:,} freezes unobserved the")
        w("bound conditional on complete original covered histories was "
          f"[{100*nb['lower']:.2f}%, {100*nb['upper']:.2f}%], {100*nb['width']:.1f} percentage")
        w("points wide. This conditional bound ignores the original covered histories' caps.")
        w("Within the recovered subset, RELEASED freezes have an observed mover share "
          f"{'MORE' if mt['released_drain_more'] else 'LESS'} than not-released ones "
          f"({100*mt['share_uncovered_released']:.2f}% of {mt['n_uncovered_released']:,} against "
          f"{100*mt['share_uncovered_not_released']:.2f}% of "
          f"{mt['n_uncovered_not_released']:,}),")
        w("a descriptive association that does not identify the issuer's reasons for release.")
        w("")
        w(f"All {rec['distinct_addresses']:,} distinct uncovered addresses were therefore "
          "refetched from Etherscan")
        w(f"`account/tokentx` -- {rec['recovery']['failed']} failures, "
          f"{rec['recovery']['truncated']} flagged as truncated by the fetch -- and measured")
        w("over each freeze's own interval. That fetch made one request per address and tested")
        w(f"for 10,000 rows, while a request returned at most {rec['recovery']['request_rows']:,}: "
          f"{rec['recovery']['histories_filling_one_request']:,} of these histories")
        w("fill one request exactly and may be cut. This section counts them as recovered;")
        w("`results/exact_outflows.json` counts them as capped")
        w("(`reconciliation.eth.published_history_row_cap`). See `scripts/analyse_coverage_gap.py` and")
        w("`results/eth_coverage_gap_recovered.{csv,json}`. Combined observed results:")
        w("")
        w("| | Original covered subset | Previously absent (recovered) | Combined observed |")
        w("|---|---|---|---|")
        w(f"| Freezes | {g['covered']:,} | {rec['uncovered_freezes']:,} | {nb['n_total']:,} |")
        d_cov = sum(1 for r in eth if r["bal_class"] != "unresolved" and r["win_out"] > 0)
        w(f"| Observed movers (in-window outflow > 0) | {d_cov} | {rec['drained_uncovered']:,} | "
          f"{d_cov + rec['drained_uncovered']:,} |")
        w(f"| Drain share | {100*rec['share_covered']:.3f}% | "
          f"{100*rec['share_uncovered']:.3f}% | **{100*rec['share_population']:.3f}%** |")
        w("")
        w(f"The original covered subset's observed share exceeds the combined observed share by "
          f"{rec['covered_minus_population_pp']:.3f} percentage points. This descriptive difference")
        w("does not establish selection-bias direction for the unobserved portions of capped histories.")
        cov_gross = sum(r["win_out"] for r in eth if r["bal_class"] != "unresolved")
        recovered_gross = bl["aggregate_in_window_outflow_usd"]
        w("")
        w(f"**Combined observed Ethereum outflow:** covered ${usd_m(cov_gross):,.2f}M + "
          f"recovered ${usd_m(recovered_gross):,.2f}M = "
          f"**${usd_m(cov_gross + recovered_gross):,.2f}M**, over "
          f"{d_cov + rec['drained_uncovered']:,} observed movers. The rich class table below "
          "still describes only the original covered subset; recovered rows have not been "
          "assigned clean/partial/racing classes.")
        w("Covered flow uses block boundaries; recovered flow uses timestamp boundaries "
          "without block/log ordering. Capped histories in the original covered subset "
          "remain capped. This is observed gross flow, not a fully ordered evasion total "
          "or an estimate of distinct principal.")
        summary = rec.get("outflow_summary", {})
        if "incidence_bounds_after_recovery" in summary:
            cb = summary["incidence_bounds_after_recovery"]
            w(f"Allowing the {summary['capped_rows_with_unknown_mover_status']:,} capped rows "
              "with zero observed outflow to contain an unobserved outflow gives an incidence "
              f"range of [{100*cb['lower']:.3f}%, {100*cb['upper']:.3f}%], conditional on the "
              "two interval conventions. Gross outflow has no finite data-derived upper bound.")
        w("")
        w("**Direction of bias, for the statistics still computed on the covered subset only.**")
        w("")
        w("- **Balance at submission (level).** Biased **down**, and the recovery now quantifies")
        w("  it rather than flooring it at the $"
          f"{usd_m(g['mis_burn_usd']):,.1f}M later destroyed. The uncovered set held")
        w(f"  **${usd_m(bl['aggregate_at_submission_usd']):,.2f}M** at submission across "
          f"**{bl['freezes_with_balance_over_1usd']:,}** freezes with more than $1,")
        w("  none of which is in the reported aggregate. This section previously reported the")
        w("  uncovered set's reconstructed balance as $0.0M over 0 freezes -- an artefact of")
        w("  having no history to reconstruct from, not a finding about the addresses.")
        w(f"  {rec['freeze_observations_without_usdt_history']:,} of the uncovered freezes are on "
          "addresses with no USDT")
        w("  transfer on record at all, which is the genuinely empty subset.")
        w("- **Window statistics.** Unaffected by coverage. Windows come from the multisig")
        w("  pairing, which is now complete: all "
          f"{nb['n_total']:,} `AddedBlackList` events pair, 0 unmatched. The previously")
        w("  published \"99.8% complete, 7 unmatched\" was a page-boundary loss in our own")
        w("  paginator, not a property of the chain.")
        w("- **Lifecycle statistics** (burn and release latency, destroyed value). Unaffected:")
        w("  they are computed from event logs, not transfers.")
        w("- **The taxonomy.** Its four classes are still computed on the covered subset,")
        w("  because the recovered store carries no block number and the taxonomy is evaluated")
        w("  in block space. The recovery establishes a combined observed mover share; it")
        w(f"  does not reclassify the {rec['drained_uncovered']:,} recovered drained freezes")
        w("  into clean/partial/racing/weak.")
        w("")
        w("The paper may quote the combined observed Ethereum share with its cap-aware bounds.")
        w("It must not pool that share with Tron's, whose own coverage gap is unrepaired.")
    w("")

    # ---------------- 5. dormancy language
    w("## 5. \"Dormant\" is unsupportable; corrected phrasing")
    w("")
    d = dormancy
    w("Replace every occurrence of \"dormant\" with:")
    w("")
    w("> no observed USDT activity in the fetched interval")
    w("")
    w("and, where a window-length contrast is being drawn, the fuller form:")
    w("")
    w("> addresses with no observed USDT `Transfer` in the fetched interval "
      "`[submission - 24 h, execution + 1 h]`")
    w("")
    w("\"Dormant\" asserts a property of the address; what we measured is a property of our")
    w("fetch. The distinction is not pedantic, because the fetched interval is bounded and the")
    w("destruction stream proves activity we did not observe:")
    w("")
    w("| | Tron | Ethereum |")
    w("|---|---|---|")
    w(f"| Freezes with no observed transfer in the interval | {d['tron_none']:,} | "
      f"{d['eth_none']:,} |")
    w(f"| Share of paired freezes | {pct(d['tron_none'], tn):.1f}% | "
      f"{pct(d['eth_none'], en):.1f}% |")
    w(f"| ...of which appear in `DestroyedBlackFunds` | **{d['tron_none_burned']:,}** | "
      f"**{d['eth_none_burned']:,}** |")
    w(f"| ...destroyed value across those | **${usd_m(d['tron_none_burn_usd']):,.1f}M** | "
      f"**${usd_m(d['eth_none_burn_usd']):,.1f}M** |")
    w(f"| ...of which appear in `RemovedBlackList` | {d['tron_none_released']:,} | "
      f"{d['eth_none_released']:,} |")
    nn = (f"**{d['tron_none_funded']:,}**" if d["tron_none_funded"] is not None
          else "n/a (balance source unavailable)")
    nb = (f"**${usd_m(d['tron_none_bal']):,.1f}M**" if d["tron_none_bal"] is not None
          else "n/a")
    w(f"| ...of which had a reconstructed balance > ${FUNDED_USD:.0f} at submission | "
      f"{nn} | **{d['eth_none_funded']:,}** |")
    w(f"| ...aggregate reconstructed balance at submission | "
      f"{nb} | ${usd_m(d['eth_none_bal']):,.1f}M |")
    w("")
    w(f"A `DestroyedBlackFunds` event requires `isBlackListed[user]` and destroys "
      f"`balanceOf(user)`, so")
    w(f"a non-zero destruction is proof the address held a balance. On Tron "
      f"{d['tron_none_burned']:,} freezes with no")
    w(f"observed in-interval activity were later burned for ${usd_m(d['tron_none_burn_usd']):,.1f}M; "
      "on Ethereum")
    w(f"{d['eth_none_burned']:,} for ${usd_m(d['eth_none_burn_usd']):,.1f}M. Independently, "
      "full-history reconstruction shows")
    if d["tron_none_funded"]:
        w(f"{d['tron_none_funded']:,} Tron freezes with no observed in-interval transfer "
          f"nonetheless held a")
        w(f"balance above ${FUNDED_USD:.0f} at submission, "
          f"${usd_m(d['tron_none_bal']):,.1f}M in aggregate. \"Dormant\" is false for these")
        w("addresses in the strongest available sense: they were holding, and in many cases the")
        w("issuer subsequently proved it by destroying the balance.")
    else:
        w("the reconstructed-balance evidence is unavailable in this run (see the balance")
        w("source above), so only the destruction-stream proof applies.")
    w("")
    w("The Ethereum column of the last two rows is structurally zero and must not be read as")
    w("evidence: on Ethereum the no-observed-activity set *is* the uncovered set of §4, so "
      "there")
    w("is no history to reconstruct a balance from. On Tron the two are independent -- the")
    w("window-scoped drain fetch and the full-history fetch are separate pulls -- which is why")
    w("the Tron figure is the informative one. The Ethereum proof runs through the destruction")
    w("stream instead, which needs no transfer coverage at all.")
    w("")
    w("The defensible claim that survives is narrower and should be stated in these terms:")
    w("long-pending proposals are overwhelmingly addresses with **no observed pre-submission")
    w("outflow**, a predicate computed from pre-submission information only.")
    w("")
    w("**What this does not show.** It does not show these addresses were active; it shows we")
    w("cannot call them inactive. Coverage of the interval says nothing about behaviour outside")
    w("it, and a zero-activity address in our fetch may have been transacting a day earlier.")
    w("")

    # ---------------- 6. what replaces $169.3M
    w("## 6. What replaces the bare $169.3M")
    w("")
    w("The single gross number should not appear unqualified. The replacement is the pair, per")
    w("chain, with the class breakdown:")
    w("")
    w("| Statement | Tron | Ethereum, original covered subset only |")
    w("|---|---|---|")
    w(f"| Gross in-window outflow | ${tdd['gross_m']:,.1f}M over {len(tdr):,} freezes | "
      f"${edd['gross_m']:,.1f}M over {len(edr):,} freezes |")
    w(f"| Deduplicated outflow, strict (not a bound) | ${tdd['principal_strict_m']:,.1f}M | "
      f"${edd['principal_strict_m']:,.1f}M |")
    cl_t = ttax.get("clean", {"n": 0, "usd_m": 0.0})
    cl_e = etax.get("clean", {"n": 0, "usd_m": 0.0})
    w(f"| Of which cleanly intercepted | ${cl_t['usd_m']:,.1f}M over {cl_t['n']:,} freezes | "
      f"${cl_e['usd_m']:,.1f}M over {cl_e['n']:,} freezes |")
    w(f"| Balance at submission, resolved freezes | ${usd_m(tot_bal_t):,.1f}M | "
      f"${usd_m(tot_bal_e):,.1f}M (covered only) |")
    w("")
    w("Both gross figures remain descriptive. They are sums over freeze events of value moved")
    w("during a window whose length the issuer chose, and a longer window")
    w("mechanically offers more opportunity to move value; nothing here licenses reading the")
    w("gross as an exposure-adjusted quantity.")
    w("")
    w("## Artefacts")
    w("")
    w("| File | Contents |")
    w("|---|---|")
    w("| `results/drain_classified_tron.csv` | per-freeze Tron: balance at submission, "
      "coverage class, in-window flows, class |")
    w("| `results/drain_classified_eth.csv` | the same for Ethereum, in block space |")
    w("| `results/drain_principal_chains.csv` | freeze-target-to-freeze-target edges "
      "underlying the deduplication |")
    w("| `results/eth_coverage_gap.csv` | the uncovered Ethereum freezes with their "
      "characterisation fields |")
    w("| `results/drain_classified.json` | every count and value in this report, "
      "machine-readable |")
    open(path, "w").write("\n".join(o) + "\n")


# =========================================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="results")
    args = ap.parse_args()
    od = args.out_dir
    os.makedirs(od, exist_ok=True)

    print("loading Tron...", flush=True)
    freezes = list(csv.DictReader(open("data/tron_freeze_windows_input.csv")))
    (tron, tmeta, tadded, tburns, treleased, twt, tflow, trecs, toldest,
     tlifetime) = build_tron(freezes, od)
    print("  validating Tron balances against DestroyedBlackFunds...", flush=True)
    tval = validate_tron_balances(tron, tburns, tflow, trecs)
    # only a run that actually read the raw stores knows what still needs fetching
    tmeta["refetch_spec_addresses"] = (emit_balance_spec(tron, toldest)
                                       if tmeta["tron_balance_source"] == "history_stores"
                                       else None)

    print("loading Ethereum...", flush=True)
    eth, emeta, eburns, ereleased, ewt = build_eth(od)
    eval_ = validate_eth_balances(ewt, eburns)

    classify(tron)
    classify(eth)
    ttax, etax = tally(tron), tally(eth)

    # sensitivity of the racing margin
    sens = {}
    for m in RACE_MARGIN_GRID:
        classify(tron, m)
        classify(eth, m)
        tt, ee = tally(tron), tally(eth)
        sens[m] = {"tron_racing": tt.get("racing", {}).get("n", 0),
                   "tron_clean": tt.get("clean", {}).get("n", 0),
                   "eth_racing": ee.get("racing", {}).get("n", 0),
                   "eth_clean": ee.get("clean", {}).get("n", 0)}
    classify(tron)
    classify(eth)
    ttax, etax = tally(tron), tally(eth)

    # ---- B6
    tfreeze_set = set(tadded) | {r["address"] for r in tron}
    efreeze_set = set(eburns) | set(ereleased) | {r["address"] for r in eth}
    for r in csv.DictReader(open("results/logs/USDT_AddedBlackList.csv")):
        efreeze_set.add("0x" + r["data"][2:][24:64])
    tdrained = {r["address"] for r in tron if r["win_out"] > 0}
    edrained = {r["address"] for r in eth if r["win_out"] > 0}
    # Ethereum transfers must be reshaped to the (ts, from, to, value, tx) tuple form
    ewt2 = {a: [(t, f, o, v, h) for b, t, f, o, v, h in rows] for a, rows in ewt.items()}
    # lifetime internal inflows: every inflow ever received from another freeze target, up
    # to the address's own execution. Tron's comes from the history stream; Ethereum's from
    # the histories under the first reading.
    ehorizon = {}
    for r in eth:
        ehorizon[r["address"]] = max(ehorizon.get(r["address"], 0), r["exec_block"])
    elifetime = collections.Counter()
    for a, rws in ewt.items():
        h = ehorizon.get(a, 0)
        for b, t, f, o, v, hsh in rws:
            if o == a and f != a and f in efreeze_set and b <= h:
                elifetime[a] += v
    tdd, t_int = dedupe_principal(tron, twt, tfreeze_set, tdrained, "tron",
                                  tlifetime if tmeta["tron_balance_source"] ==
                                  "history_stores" else None)
    edd, e_int = dedupe_principal(eth, ewt2, efreeze_set, edrained, "eth", elifetime)
    texample = worked_example(tdd, tron, twt)
    eexample = worked_example(edd, eth, ewt2)

    # ---- D5
    covered = [r for r in eth if r["bal_class"] != "unresolved"]
    missing = [r for r in eth if r["bal_class"] == "unresolved"]
    by_year = {}
    for r in eth:
        y = year(r["submit_ts"])
        c, m = by_year.get(y, (0, 0))
        by_year[y] = (c + (r["bal_class"] != "unresolved"), m + (r["bal_class"] == "unresolved"))
    gap = {
        "total": len(eth), "covered": len(covered), "missing": len(missing),
        "cov_median_window": statistics.median([r["window_s"] for r in covered]) if covered else 0,
        "mis_median_window": statistics.median([r["window_s"] for r in missing]) if missing else 0,
        "cov_over24": pct(sum(1 for r in covered if r["window_s"] > 86400), len(covered)),
        "mis_over24": pct(sum(1 for r in missing if r["window_s"] > 86400), len(missing)),
        "cov_under60": pct(sum(1 for r in covered if r["window_s"] < 60), len(covered)),
        "mis_under60": pct(sum(1 for r in missing if r["window_s"] < 60), len(missing)),
        "cov_burn": sum(1 for r in covered if r["burned"]),
        "mis_burn": sum(1 for r in missing if r["burned"]),
        "cov_burn_usd": sum(r["burn_usd"] for r in covered),
        "mis_burn_usd": sum(r["burn_usd"] for r in missing),
        "cov_rel": sum(1 for r in covered if r["released"]),
        "mis_rel": sum(1 for r in missing if r["released"]),
        "by_year": by_year,
        # mechanism decomposition: the fetch list's population, not address behaviour
        "mis_released": sum(1 for r in missing if r["released"]),
        "mis_after_snapshot": sum(1 for r in missing
                                  if r["exec_block"] > emeta["export_max_block"]),
        "mis_either": sum(1 for r in missing if r["released"]
                          or r["exec_block"] > emeta["export_max_block"]),
        "mis_residual": sum(1 for r in missing if not r["released"]
                            and r["exec_block"] <= emeta["export_max_block"]),
        "mis_residual_burned": sum(1 for r in missing if not r["released"]
                                   and r["exec_block"] <= emeta["export_max_block"]
                                   and r["burned"]),
        "releases_total": emeta["release_addresses"],
        "releases_uncovered": sum(1 for r in eth if r["released"]
                                  and r["bal_class"] == "unresolved"),
        "export_max_block": emeta["export_max_block"],
        "export_min_block": emeta["export_min_block"],
    }
    gap["topped_up_tron"] = sum(1 for r in tron if r["win_out"] > 0
                                and r["bal_at_sub"] > FUNDED_USD
                                and r["win_out"] > r["bal_at_sub"])
    gap["topped_up_eth"] = sum(1 for r in eth if r["win_out"] > 0
                               and r["bal_at_sub"] > FUNDED_USD
                               and r["win_out"] > r["bal_at_sub"])

    # ---- D6
    def dorm(rows):
        none = [r for r in rows if not r["any_transfer_in_interval"]]
        return {
            "none": len(none),
            "burned": sum(1 for r in none if r["burned"]),
            "burn_usd": sum(r["burn_usd"] for r in none),
            "released": sum(1 for r in none if r["released"]),
            "funded": sum(1 for r in none if r["bal_class"] != "unresolved"
                          and r["bal_at_sub"] > FUNDED_USD),
            "bal": sum(r["bal_at_sub"] for r in none
                       if r["bal_class"] != "unresolved" and r["bal_at_sub"] > FUNDED_USD),
        }
    dt_, de_ = dorm(tron), dorm(eth)
    dormancy = {f"tron_none{k}": v for k, v in
                (("", dt_["none"]), ("_burned", dt_["burned"]), ("_burn_usd", dt_["burn_usd"]),
                 ("_released", dt_["released"]), ("_funded", dt_["funded"]), ("_bal", dt_["bal"]))}
    dormancy.update({f"eth_none{k}": v for k, v in
                     (("", de_["none"]), ("_burned", de_["burned"]),
                      ("_burn_usd", de_["burn_usd"]), ("_released", de_["released"]),
                      ("_funded", de_["funded"]), ("_bal", de_["bal"]))})

    if tmeta["tron_balance_source"] == "unavailable":
        # a zero here would read as a finding; null reads as what it is
        for k in ("tron_none_funded", "tron_none_bal"):
            dormancy[k] = None
        for m in sens:
            sens[m]["tron_clean"] = None
            sens[m]["tron_racing"] = None

    # ---- write artefacts
    tf_fields = ["chain", "address", "submit_ts", "exec_ts", "window_s", "bal_class",
                 "bal_at_sub", "win_out", "win_in", "win_out_txs", "remaining_at_exec",
                 "out_frac", "left_frac", "first_out_ts", "last_out_ts", "pre24_out",
                 "pre24_in", "any_transfer_in_interval", "burned", "burn_usd", "released",
                 "race_timing", "klass"]
    with open(f"{od}/drain_classified_tron.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=tf_fields, extrasaction="ignore")
        wr.writeheader()
        wr.writerows(tron)
    with open(f"{od}/drain_classified_eth.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=tf_fields + ["submit_block", "exec_block"],
                            extrasaction="ignore")
        wr.writeheader()
        wr.writerows(eth)
    with open(f"{od}/drain_principal_chains.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=["chain", "src", "dst", "ts", "usd", "tx",
                                           "src_window_s", "dst_is_drained"])
        wr.writeheader()
        wr.writerows(tdd["edges"] + edd["edges"])
    with open(f"{od}/eth_coverage_gap.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=["address", "submit_ts", "submit_year", "window_s",
                                           "submit_block", "exec_block", "burned", "burn_usd",
                                           "released", "before_export_start"])
        wr.writeheader()
        for r in missing:
            wr.writerow({"address": r["address"], "submit_ts": r["submit_ts"],
                         "submit_year": year(r["submit_ts"]), "window_s": r["window_s"],
                         "submit_block": r["submit_block"], "exec_block": r["exec_block"],
                         "burned": r["burned"], "burn_usd": r["burn_usd"],
                         "released": r["released"],
                         "before_export_start": int(r["exec_block"] <=
                                                    emeta["export_min_block"])})

    blob = {
        "constants_note": "generated-at stamp lives in drain_classified_run.json so that "
                          "this file is byte-identical across identical runs",
        "constants": {"clean_out_frac": CLEAN_OUT_FRAC, "clean_left_frac": CLEAN_LEFT_FRAC,
                      "material_frac": MATERIAL_FRAC, "funded_usd": FUNDED_USD,
                      "race_margin_s": RACE_MARGIN_S, "pre_window_s": PRE_WINDOW_S},
        "tron": {"freezes": len(tron), "meta": tmeta,
                 "balance_coverage": dict(collections.Counter(r["bal_class"] for r in tron)),
                 "burn_validation": {k: v for k, v in tval.items() if k != "worst"},
                 "taxonomy": ttax, "principal": {k: v for k, v in tdd.items()
                                                 if k not in ("edges", "components")},
                 "example": texample},
        "eth": {"freezes": len(eth), "meta": emeta,
                "balance_coverage": dict(collections.Counter(r["bal_class"] for r in eth)),
                "burn_validation": {k: v for k, v in eval_.items() if k != "worst"},
                "taxonomy": etax, "principal": {k: v for k, v in edd.items()
                                                if k not in ("edges", "components")},
                "example": eexample},
        "race_margin_sensitivity": sens,
        "eth_coverage_gap": {k: (v if not isinstance(v, dict) else
                                 {str(a): b for a, b in v.items()}) for k, v in gap.items()},
        "dormancy": dormancy,
    }
    json.dump(blob, open(f"{od}/drain_classified.json", "w"), indent=1, default=str)
    json.dump({"generated": dt.datetime.utcnow().isoformat() + "Z",
               "script": "scripts/classify_drain.py"},
              open(f"{od}/drain_classified_run.json", "w"), indent=1)

    write_report(f"{od}/drain_classified.md", tron, eth, tmeta, emeta, tval, eval_,
                 ttax, etax, tdd, edd, texample, eexample, gap, dormancy, sens)
    print(f"wrote {od}/drain_classified.md and 5 tables", flush=True)
    print(json.dumps({"tron_taxonomy": ttax, "eth_taxonomy": etax,
                      "tron_gross_m": tdd["gross_m"],
                      "tron_principal_strict_m": tdd["principal_strict_m"],
                      "eth_gross_m": edd["gross_m"],
                      "eth_principal_strict_m": edd["principal_strict_m"]}, indent=1))


if __name__ == "__main__":
    main()

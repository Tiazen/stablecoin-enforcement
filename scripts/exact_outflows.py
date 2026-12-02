#!/usr/bin/env python3
"""Exact in-window USDT outflows for every paired freeze on Ethereum and Tron.

Window   From the multisig Submission log of a freeze's proposal to the AddedBlackList log
         that executes it. A Transfer sent by the frozen address is in the window when its
         ledger position (block, transaction index, log index) is strictly after the
         Submission log and strictly before the AddedBlackList log. Timestamps decide nothing.
Mover    A freeze with at least one positive-value in-window Transfer. Zero-value transfers
         are counted separately and never make a mover.
Refusal  No total is emitted while the fetch status of any freeze is not complete, while a
         paired freeze has no status row, or while a status row and its logs disagree.

The script then reconciles freeze by freeze with what was published: Ethereum from
results/drain_classified_eth.csv (covered subset, block rule submit_block < b <= exec_block)
and results/eth_coverage_gap_recovered.csv (recovered subset, timestamp rule
submit_ts < t <= exec_ts); Tron from results/drain_classified_tron.csv (timestamp rule, rows
deduplicated on transaction, recipient and value). A difference is attributed by recomputing
the published rule on the exact logs:
  boundary        the published rule on the exact logs gives the published amount, so only
                  the submission-block or execution-block ordering moved it
  repeated key    Tron only: as above once identical (transaction, recipient, value) rows
                  are collapsed, as the published pull did
  row cap         the published history was flagged as a lower bound at its row cap
  truncated       the published history stops before the first in-window transfer although
                  nothing flagged it
  source rows     none of the above: the published source lacked or added transfers

The Tron logs are also compared, freeze by freeze and transfer by transfer, with a re-read of
every paired freeze from another provider (Tronscan), which gives block and transaction hash
but no position inside a block.

Inputs : data/exact_outflows_fetch_status.csv, data/exact_outflows_{eth,tron}.csv,
         data/exact_outflows_tronscan{,_status}.csv (scripts/fetch_exact_outflows.py), the
         published tables named above and the transfer stores they were computed from
         (data/eth_histories/ under its first reading, data/eth_coverage_gap_history.ndjson,
         data/tron_drain_transfers.csv)
Output : results/exact_outflows.json, results/exact_outflows.md
Run    : python3 scripts/exact_outflows.py            offline, deterministic
"""
import csv, json, sys
from decimal import Decimal
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eth_histories

ROOT = Path(__file__).resolve().parents[1]
STATUS = ROOT / "data/exact_outflows_fetch_status.csv"
LOGS = {"eth": ROOT / "data/exact_outflows_eth.csv", "tron": ROOT / "data/exact_outflows_tron.csv"}
PAIRED = {"eth": ROOT / "results/eth_windows_derived.csv",
          "tron": ROOT / "data/tron_freeze_windows_input.csv"}
TRONSCAN = {"logs": ROOT / "data/exact_outflows_tronscan.csv",
            "status": ROOT / "data/exact_outflows_tronscan_status.csv"}
TRONSCAN_PAGE = 50         # TS_PAGE of scripts/fetch_exact_outflows.py
TRONSCAN_END_EMPTY = 2     # TS_END_EMPTY of scripts/fetch_exact_outflows.py
TRONSCAN_PAGING_RULE = (
    "A page of this listing can be short without being the last (seen on this endpoint: 47 "
    "rows at offset 0, then 8 more at offset 50), so a short page ends nothing. Each window is "
    "read at successive offsets of one page size until two pages in a row are empty; two, so "
    "that an empty page is not trusted to be the last on the assumption that failed for a "
    "short one.")
# Two second-source comparisons exist for Tron; these labels say which one carries the claim.
PROVIDER_ROLE = ("Authoritative second-source comparison: every paired Tron freeze, re-read "
                 "from another provider. This is the comparison to cite.")
SAMPLE_ROLE = ("Earlier sample against a second interface of the primary provider (TronGrid's "
               "event indexer). Superseded as evidence by independent_provider.tron, which "
               "covers every freeze; kept as a record.")
TRONSCAN_NOTE = {
    "provider": "Tronscan",
    "endpoint": "https://apilist.tronscanapi.com/api/transfer/trc20 (address, trc20Id = USDT, "
                "direction = 1, start_timestamp and end_timestamp = the two boundary block "
                "timestamps, both inclusive; start, limit = 50), read without a key",
    "independence": "Tronscan is the block explorer's interface: another host and network "
                    "front end than TronGrid, another API and another row schema, with fields "
                    "TronGrid's indexer does not return. Both serve the TRON network; whether "
                    "they share an operator, full nodes or ingestion code was not established. "
                    "Agreement rules out an error private to TronGrid's node filter or indexer, "
                    "not one in data both would derive from.",
    "compared_on": "transaction hash, block, block timestamp, recipient and raw amount of "
                   "every transfer of the address in the freeze's block range. The provider "
                   "gives no position inside a block, so a transfer in a boundary block is "
                   "confirmed to be in that block and no further.",
}
OUT_JSON = ROOT / "results/exact_outflows.json"
OUT_MD = ROOT / "results/exact_outflows.md"

MICRO = 10 ** 6       # USDT has 6 decimals on both chains
# Same strict lower-closed, upper-open buckets as scripts/derive_drain_tables.py.
EDGES = [0, 60, 3600, 86400, 7 * 86400, float("inf")]
LABELS = ["<1min", "1min-1h", "1-24h", "1-7d", ">7d"]
# scripts/fetch_tron_drain.py stops after `pages > 40` at 200 rows a page.
TRON_OLD_CAP = 41 * 200
# Rows per address the earlier Ethereum histories were read to; the recovered store stops there too.
ETH_OLD_CAP = eth_histories.ROW_CAP
ETH_USDT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
INT_FIELDS = ("submit_block", "submit_tx_index", "submit_log_index", "submit_ts", "exec_block",
              "exec_tx_index", "exec_log_index", "exec_ts", "from_block", "to_block",
              "requests", "attempts", "logs")
# A block timestamp cannot order logs inside a block, so placing a transfer by timestamp takes
# each boundary block whole or not at all: name -> (rule, submission block in, execution block in).
PLACEMENTS = {
    "submission_block_out_execution_block_in": ("submit_ts < t <= exec_ts", False, True),
    "both_boundary_blocks_in": ("submit_ts <= t <= exec_ts", True, True),
    "both_boundary_blocks_out": ("submit_ts < t < exec_ts", False, False),
    "submission_block_in_execution_block_out": ("submit_ts <= t < exec_ts", True, False),
}
EARLIER_PLACEMENT = "submission_block_out_execution_block_in"
ROUNDING_RULE = ("Every amount is an integer number of base units (10^-6 USDT). Sums and "
                 "differences are taken in base units; only the result is converted to USDT "
                 "and rounded to 6 decimals. Components rounded further for display need not "
                 "add to the rounded total.")


class Incomplete(Exception):
    """The fetch does not cover every freeze, so no total may be reported."""


def usdt(raw):
    return round(raw / MICRO, 6)


def bucket(window_s):
    return next(LABELS[k] for k in range(len(LABELS)) if EDGES[k] <= window_s < EDGES[k + 1])


# ---------------------------------------------------------------- loading

def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def load_status(path=STATUS):
    rows = read_csv(path)
    for r in rows:
        r["complete"] = int(r["complete"] or 0)
        for k in INT_FIELDS:
            r[k] = int(r[k]) if r[k] != "" else None
    return rows


def load_logs(path, ints=("block", "tx_index", "log_index", "ts", "value_raw")):
    by = defaultdict(list)
    for r in read_csv(path):
        for k in ints:
            r[k] = int(r[k])
        by[(r["address"], r["tx_id"])].append(r)
    return by


# ---------------------------------------------------------------- measurement

def measure(status, logs):
    """One record per freeze. Raises Incomplete rather than return a partial population."""
    bad = [s for s in status if s["complete"] != 1]
    if bad:
        raise Incomplete(f"{len(bad)} of {len(status)} freezes have an incomplete fetch, "
                         f"first: {bad[0]['chain']} {bad[0]['address']} ({bad[0]['note']})")
    known = {(s["address"], s["tx_id"]) for s in status}
    if len(known) != len(status):
        raise Incomplete("duplicate freeze in the fetch status")
    if set(logs) - known:
        raise Incomplete("logs present for a freeze that has no status row")
    out = []
    for s in status:
        mine = logs.get((s["address"], s["tx_id"]), [])
        if len(mine) != s["logs"]:
            raise Incomplete(f"{s['chain']} {s['address']}: status reports {s['logs']} logs, "
                             f"file holds {len(mine)}")
        lo = (s["submit_block"], s["submit_tx_index"], s["submit_log_index"])
        hi = (s["exec_block"], s["exec_tx_index"], s["exec_log_index"])
        r = {"chain": s["chain"], "address": s["address"], "tx_id": s["tx_id"],
             "submit_ts": s["submit_ts"], "exec_ts": s["exec_ts"],
             "window_s": s["exec_ts"] - s["submit_ts"],
             "same_block": int(s["submit_block"] == s["exec_block"]),
             "out_raw": 0, "transfers": 0, "zero_value": 0,
             "before_raw": 0, "before_n": 0, "after_raw": 0, "after_n": 0,
             "edge_block_in_n": 0, "edge_block_in_raw": 0,
             "rule_block_raw": 0, "rule_ts_raw": 0, "rule_ts_dedup_raw": 0,
             "rule_ts_n": 0, "tx_rule_ts": set(), "first_rule_ts": None, "edge_logs": [],
             "logs_fetched": len(mine), "placement": {name: [0, 0, 0] for name in PLACEMENTS},
             "outside": {"before": [0, 0], "after": [0, 0], "other": [0, 0]}}
        seen = set()
        for lg in mine:
            pos = (lg["block"], lg["tx_index"], lg["log_index"])
            v = lg["value_raw"]
            if not lo[0] <= lg["block"] <= hi[0]:
                raise Incomplete(f"{s['chain']} {s['address']}: log outside the fetched range")
            if pos <= lo:
                where, side = "before the Submission log", "before"
                r["before_raw"] += v
                r["before_n"] += 1
            elif pos >= hi:
                where, side = "after the AddedBlackList log", "after"
                r["after_raw"] += v
                r["after_n"] += 1
            else:
                where, side = "in window", None
                r["out_raw"] += v
                r["transfers" if v > 0 else "zero_value"] += 1
                if lg["block"] in (lo[0], hi[0]):
                    r["edge_block_in_n"] += 1
                    r["edge_block_in_raw"] += v
            if side:
                # outside the window: only a log of that side's boundary block belongs here
                own = lg["block"] == (lo[0] if side == "before" else hi[0])
                tally = r["outside"][side if own else "other"]
                tally[0] += 1
                tally[1] += v
            for name, (_, lo_in, hi_in) in PLACEMENTS.items():
                if ((s["submit_ts"] < lg["ts"] or (lo_in and lg["ts"] == s["submit_ts"]))
                        and (lg["ts"] < s["exec_ts"] or (hi_in and lg["ts"] == s["exec_ts"]))):
                    r["placement"][name][0] += v
                    r["placement"][name][1 if v > 0 else 2] += 1
            if lg["block"] in (lo[0], hi[0]):
                r["edge_logs"].append({
                    "address": s["address"], "tx_id": s["tx_id"], "tx_hash": lg["tx_hash"],
                    "block": lg["block"], "tx_index": lg["tx_index"], "log_index": lg["log_index"],
                    "boundary": "/".join(n for n, b in (("submission", lo), ("execution", hi))
                                         if b[0] == lg["block"]) + " block",
                    "boundary_tx_index": (lo if lg["block"] == lo[0] else hi)[1],
                    "boundary_log_index": (lo if lg["block"] == lo[0] else hi)[2],
                    "position": where, "usdt": usdt(v)})
            # the two published rules, recomputed on the exact logs
            if lo[0] < lg["block"] <= hi[0]:
                r["rule_block_raw"] += v
            if s["submit_ts"] < lg["ts"] <= s["exec_ts"]:
                r["rule_ts_raw"] += v
                r["rule_ts_n"] += 1
                r["tx_rule_ts"].add(lg["tx_hash"])
                if r["first_rule_ts"] is None or lg["ts"] < r["first_rule_ts"]:
                    r["first_rule_ts"] = lg["ts"]
                key = (lg["tx_hash"], lg["to"], v)
                if key not in seen:
                    seen.add(key)
                    r["rule_ts_dedup_raw"] += v
        r["mover"] = int(r["transfers"] > 0)
        out.append(r)
    return out


def partition(recs):
    """Every fetched log in exactly one class; the classes must add up to what was fetched."""
    def cls(n, raw):
        return {"logs": n, "raw": raw, "usdt": usdt(raw)}
    def outside(side):
        return cls(sum(r["outside"][side][0] for r in recs), sum(r["outside"][side][1] for r in recs))
    p = {
        "inside_window_positive_value": cls(sum(r["transfers"] for r in recs),
                                            sum(r["out_raw"] for r in recs)),
        "inside_window_zero_value": cls(sum(r["zero_value"] for r in recs), 0),
        "boundary_block_before_submission_log": outside("before"),
        "boundary_block_after_blacklist_log": outside("after"),
        "other": outside("other"),
    }
    fetched = sum(r["logs_fetched"] for r in recs)
    total = sum(c["logs"] for c in p.values())
    if total != fetched:
        raise Incomplete(f"log classes hold {total} logs, {fetched} were fetched")
    return {"fetched_in_block_range": fetched, **p, "sum_of_classes": total,
            "classes_sum_to_fetched": total == fetched}


def placements(recs):
    """Totals when a transfer is placed by its block timestamp instead of its ledger position."""
    def totals(movers, pos, zero, raw):
        return {"movers": movers, "mover_share": round(movers / len(recs), 6), "transfers": pos,
                "zero_value_transfers": zero, "gross_outflow_raw": raw,
                "gross_outflow_usdt": usdt(raw)}
    base = totals(sum(r["mover"] for r in recs), sum(r["transfers"] for r in recs),
                  sum(r["zero_value"] for r in recs), sum(r["out_raw"] for r in recs))
    out = {"ledger_position": base, "block_timestamp": {}}
    for name, (rule, _, _) in PLACEMENTS.items():
        alt = [r["placement"][name] for r in recs]
        t = totals(sum(1 for a in alt if a[1]), sum(a[1] for a in alt), sum(a[2] for a in alt),
                   sum(a[0] for a in alt))
        raw = t["gross_outflow_raw"] - base["gross_outflow_raw"]
        out["block_timestamp"][name] = {
            "rule": rule, "rule_of_the_earlier_tables": name == EARLIER_PLACEMENT, **t,
            "change_from_ledger_position": {
                "movers": t["movers"] - base["movers"],
                "freezes_gaining_mover_status": sum(
                    1 for r, a in zip(recs, alt) if a[1] and not r["mover"]),
                "freezes_losing_mover_status": sum(
                    1 for r, a in zip(recs, alt) if r["mover"] and not a[1]),
                "freezes_with_a_different_amount": sum(
                    1 for r, a in zip(recs, alt) if a[0] != r["out_raw"]),
                "transfers": t["transfers"] - base["transfers"],
                "zero_value_transfers": t["zero_value_transfers"] - base["zero_value_transfers"],
                "gross_outflow_raw": raw, "gross_outflow_usdt": usdt(raw)}}
    return out


def summarise(recs):
    movers = [r for r in recs if r["mover"]]
    gross = sum(r["out_raw"] for r in recs)
    by_bucket = []
    for lab in LABELS:
        rs = [r for r in recs if bucket(r["window_s"]) == lab]
        ms = [r for r in rs if r["mover"]]
        by_bucket.append({"bucket": lab, "freezes": len(rs), "movers": len(ms),
                          "mover_share": round(len(ms) / len(rs), 6) if rs else None,
                          "gross_outflow_usdt": usdt(sum(r["out_raw"] for r in rs)),
                          "transfers": sum(r["transfers"] for r in rs),
                          "gross_outflow_raw": sum(r["out_raw"] for r in rs)})
    edge = [r for r in recs if r["before_n"] or r["after_n"] or r["edge_block_in_n"]]
    return {
        "freezes": len(recs),
        "distinct_addresses": len({r["address"] for r in recs}),
        "movers": len(movers),
        "mover_share": round(len(movers) / len(recs), 6),
        "distinct_mover_addresses": len({r["address"] for r in movers}),
        "gross_outflow_usdt": usdt(gross),
        "gross_outflow_raw": gross,
        "transfers": sum(r["transfers"] for r in recs),
        "zero_value_transfers": sum(r["zero_value"] for r in recs),
        "freezes_with_only_zero_value_transfers": sum(
            1 for r in recs if r["zero_value"] and not r["mover"]),
        "same_block_freezes": sum(r["same_block"] for r in recs),
        "same_block_movers": sum(r["same_block"] for r in movers),
        # a transaction repeating one (recipient, value) pair, which a key without log index merges
        "freezes_with_repeated_identical_transfer": sum(
            1 for r in recs if r["rule_ts_raw"] != r["rule_ts_dedup_raw"]),
        "boundary_blocks": {
            "freezes_with_a_transfer_in_a_boundary_block": len(edge),
            "in_window": {"transfers": sum(r["edge_block_in_n"] for r in recs),
                          "usdt": usdt(sum(r["edge_block_in_raw"] for r in recs))},
            "before_submission_log": {"transfers": sum(r["before_n"] for r in recs),
                                      "usdt": usdt(sum(r["before_raw"] for r in recs))},
            "after_execution_log": {"transfers": sum(r["after_n"] for r in recs),
                                    "usdt": usdt(sum(r["after_raw"] for r in recs))},
            "transfers": [e for r in recs for e in r["edge_logs"]],
        },
        "by_window_bucket": by_bucket,
        "log_partition": partition(recs),
        "boundary_placement": placements(recs),
    }


def fetch_summary(status):
    xc = [s for s in status if s["xcheck_source"]]
    out = {"freezes": len(status), "complete": sum(s["complete"] for s in status),
           # a Tron request serves every freeze whose range it overlaps and is counted for each
           "requests_summed_over_freezes": sum(s["requests"] for s in status),
           "attempts_summed_over_freezes": sum(s["attempts"] for s in status),
           "logs_in_block_range": sum(s["logs"] for s in status),
           "longest_range_blocks": max(s["to_block"] - s["from_block"] + 1 for s in status),
           "max_logs_one_freeze": max(s["logs"] for s in status)}
    if xc:
        out["second_source"] = {
            "source": sorted({s["xcheck_source"] for s in xc}),
            "freezes_checked": len(xc),
            "freezes_identical": sum(int(s["xcheck_match"]) for s in xc),
            "freezes_checked_with_transfers": sum(1 for s in xc if s["logs"]),
            "transfers_compared": sum(s["logs"] for s in xc),
            "differing": [{"address": s["address"], "tx_id": s["tx_id"], "logs": s["logs"],
                           "second_source_logs": int(s["xcheck_logs"])}
                          for s in xc if not int(s["xcheck_match"])],
            "role": SAMPLE_ROLE}
    return out


# ---------------------------------------------------------------- reconciliation

def old_histories(chain):
    """The published transfer stores as {subset: {fetch address: [(ts, tx hash, sent)]}}."""
    h = defaultdict(lambda: defaultdict(list))
    if chain == "eth":
        for a, rows in eth_histories.first_reading():
            h["covered"][a] = [(r["ts"], r["tx_hash"], r["from"] == a) for r in rows]
        with open(ROOT / "data/eth_coverage_gap_history.ndjson") as f:
            for line in f:
                r = json.loads(line)
                h["recovered"][r["a"]].append((r["t"], r["x"].lower(), r["f"] == r["a"]))
    else:
        for r in read_csv(ROOT / "data/tron_drain_transfers.csv"):
            if r["tx_id"]:      # an address with no row in its window holds one blank line
                h["window_pull"][r["address"]].append(
                    (int(r["ts"]), r["tx_id"], r["from"] == r["address"] and r["type"] == "Transfer"))
    return h


def published_eth(hist):
    """Published per-freeze outflow: covered rows as classified, uncovered rows as recovered."""
    rec = {(r["address"], int(r["submit_ts"]), int(r["exec_ts"])): r
           for r in read_csv(ROOT / "results/eth_coverage_gap_recovered.csv")}
    out = {}
    for r in read_csv(ROOT / "results/drain_classified_eth.csv"):
        k = (r["address"], int(r["submit_ts"]), int(r["exec_ts"]))
        subset = "recovered" if r["bal_class"] == "unresolved" else "covered"
        g = rec[k] if subset == "recovered" else r
        out[k] = {"subset": subset, "raw": round(float(g["win_out"]) * MICRO),
                  "txs": int(g["win_out_txs"]), "flagged_cap": r["bal_class"] == "lower_bound",
                  "history": hist[subset].get(r["address"], [])}
    return out


def published_tron(hist):
    out = {}
    for r in read_csv(ROOT / "results/drain_classified_tron.csv"):
        out[(r["address"], int(r["submit_ts"]), int(r["exec_ts"]))] = {
            "subset": "window_pull", "raw": round(float(r["win_out"]) * MICRO),
            "txs": int(r["win_out_txs"]), "flagged_cap": False,
            "history": hist["window_pull"].get(r["address"], [])}
    return out


def reconcile(chain, recs, published):
    """Every freeze whose published amount or mover status differs from the exact one."""
    if len(published) != len(recs):
        raise Incomplete(f"{chain}: {len(published)} published freezes, {len(recs)} exact")
    changed = []
    for r in recs:
        p = published[(r["address"], r["submit_ts"], r["exec_ts"])]
        if p["raw"] == r["out_raw"]:
            continue
        rule = r["rule_block_raw"] if p["subset"] == "covered" else r["rule_ts_raw"]
        last = max((t for t, _, _ in p["history"]), default=None)
        if p["raw"] == rule:
            reason = "boundary: " + ("same-block ordering" if p["subset"] == "covered"
                                     else "timestamp boundary")
        elif chain == "tron" and p["raw"] == r["rule_ts_dedup_raw"]:
            reason = "repeated key collapsed"
        elif p["flagged_cap"]:
            reason = "row cap, flagged as lower bound"
        elif last is not None and r["first_rule_ts"] is not None and last < r["first_rule_ts"]:
            # the published history stops before the first in-window transfer
            reason = "history truncated, not flagged"
        else:
            reason = "source rows"
        changed.append({
            "address": r["address"], "tx_id": r["tx_id"], "subset": p["subset"],
            "submit_ts": r["submit_ts"], "exec_ts": r["exec_ts"], "window_s": r["window_s"],
            "published_usdt": usdt(p["raw"]), "exact_usdt": usdt(r["out_raw"]),
            "delta_usdt": usdt(r["out_raw"] - p["raw"]),
            "published_mover": int(p["raw"] > 0), "exact_mover": r["mover"],
            "published_transfers": p["txs"], "exact_transfers": r["transfers"] + r["zero_value"],
            "reason": reason,
            "published_history_rows": len(p["history"]), "published_history_last_ts": last,
            "boundary_block_transfers_in_window": r["edge_block_in_n"],
            "transfers_before_submission_log": r["before_n"],
            "transfers_after_execution_log": r["after_n"]})
    # transaction sets under the published timestamp rule on both sides, for every freeze
    old_tx = {}
    for r in recs:
        p = published[(r["address"], r["submit_ts"], r["exec_ts"])]
        old_tx[(r["address"], r["tx_id"])] = {
            tx for t, tx, sent in p["history"] if sent and r["submit_ts"] < t <= r["exec_ts"]}
    diff = {}
    for r in recs:
        k = (r["address"], r["tx_id"])
        diff[k] = (len(r["tx_rule_ts"] - old_tx.get(k, set())),
                   len(old_tx.get(k, set()) - r["tx_rule_ts"]))
    for c in changed:
        c["tx_only_in_exact"], c["tx_only_in_published_source"] = diff[(c["address"], c["tx_id"])]
    changed.sort(key=lambda c: (-abs(c["delta_usdt"]), c["address"], c["tx_id"]))
    pub_movers = sum(1 for p in published.values() if p["raw"] > 0)
    pub_raw = sum(p["raw"] for p in published.values())
    ex_raw = sum(r["out_raw"] for r in recs)
    by_reason = {}
    for c in changed:
        b = by_reason.setdefault(c["reason"], {"freezes": 0, "delta_raw": 0, "became_mover": 0,
                                               "no_longer_mover": 0})
        b["freezes"] += 1
        b["delta_raw"] += round(c["delta_usdt"] * MICRO)
        b["became_mover"] += int(c["exact_mover"] and not c["published_mover"])
        b["no_longer_mover"] += int(c["published_mover"] and not c["exact_mover"])
    for b in by_reason.values():
        b["delta_usdt"] = usdt(b.pop("delta_raw"))
    pub_logs = sum(p["txs"] for p in published.values())
    ex_logs = sum(r["transfers"] + r["zero_value"] for r in recs)
    return {
        "published": {"freezes": len(published), "movers": pub_movers,
                      "gross_outflow_usdt": usdt(pub_raw), "gross_outflow_raw": pub_raw,
                      "in_window_logs": pub_logs},
        "exact": {"freezes": len(recs), "movers": sum(r["mover"] for r in recs),
                  "gross_outflow_usdt": usdt(ex_raw), "gross_outflow_raw": ex_raw,
                  "in_window_logs": ex_logs},
        "delta": {"movers": sum(r["mover"] for r in recs) - pub_movers,
                  "gross_outflow_usdt": usdt(ex_raw - pub_raw),
                  "gross_outflow_raw": ex_raw - pub_raw, "in_window_logs": ex_logs - pub_logs},
        "freezes_changed": len(changed),
        "freezes_unchanged": len(recs) - len(changed),
        "by_reason": dict(sorted(by_reason.items())),
        "sum_of_listed_deltas_usdt": usdt(sum(round(c["delta_usdt"] * MICRO) for c in changed)),
        "source_comparison": {
            "rule": "transactions with submit_ts < t <= exec_ts in the exact logs and in the "
                    "published source",
            "freezes_identical": sum(1 for d in diff.values() if d == (0, 0)),
            "freezes_exact_has_tx_absent_from_published_source": sum(
                1 for d in diff.values() if d[0]),
            "freezes_published_source_has_tx_absent_from_exact": sum(
                1 for d in diff.values() if d[1]),
            "tx_absent_from_published_source": sum(d[0] for d in diff.values()),
            "tx_absent_from_exact": sum(d[1] for d in diff.values())},
        "changed_freezes": changed,
    }


def near_cap(recs, published, cap):
    """Exact result for freezes whose published history held `cap` rows, or just under.

    A history that fills the cap may have lost its newest rows. One or two rows short of it is
    reported apart: the published flag (>= cap) passed those, and one of them proved truncated.
    """
    out = {}
    for name, lo, hi in (("at_cap", cap, float("inf")), ("within_2_of_cap", cap - 2, cap)):
        rows = [(r, p) for r in recs
                for p in [published[(r["address"], r["submit_ts"], r["exec_ts"])]]
                if lo <= len(p["history"]) < hi]
        out[name] = {
            "freezes": len(rows),
            "flagged_in_publication": sum(p["flagged_cap"] for _, p in rows),
            "history_ends_before_submission": sum(
                1 for r, p in rows if max(t for t, _, _ in p["history"]) <= r["submit_ts"]),
            "published_movers": sum(1 for _, p in rows if p["raw"] > 0),
            "exact_movers": sum(r["mover"] for r, _ in rows),
            "published_usdt": usdt(sum(p["raw"] for _, p in rows)),
            "exact_usdt": usdt(sum(r["out_raw"] for r, _ in rows)),
            "by_subset": dict(sorted(Counter(p["subset"] for _, p in rows).items())),
            "detail": [{"address": r["address"], "tx_id": r["tx_id"], "subset": p["subset"],
                        "history_rows": len(p["history"]),
                        "history_last_ts": max(t for t, _, _ in p["history"]),
                        "submit_ts": r["submit_ts"], "exec_ts": r["exec_ts"],
                        "published_usdt": usdt(p["raw"]), "exact_usdt": usdt(r["out_raw"]),
                        "exact_transfers": r["transfers"], "zero_value": r["zero_value"]}
                       for r, p in rows]}
    return {"row_cap": cap, **out}


def by_subset(recs, published):
    out = {}
    for r in recs:
        p = published[(r["address"], r["submit_ts"], r["exec_ts"])]
        b = out.setdefault(p["subset"], {"freezes": 0, "published_movers": 0, "exact_movers": 0,
                                         "pub_raw": 0, "ex_raw": 0})
        b["freezes"] += 1
        b["published_movers"] += int(p["raw"] > 0)
        b["exact_movers"] += r["mover"]
        b["pub_raw"] += p["raw"]
        b["ex_raw"] += r["out_raw"]
    for b in out.values():
        b["published_usdt"], b["exact_usdt"] = usdt(b.pop("pub_raw")), usdt(b.pop("ex_raw"))
    return dict(sorted(out.items()))


def provider_check(status, logs, their_status, theirs):
    """Every freeze's transfers against the other provider's re-read of the same freeze.

    A freeze counts as checked only if the re-read is complete, covers exactly the two boundary
    timestamps, and was read to the required run of empty pages.
    """
    def key(r):
        return (r["tx_hash"], r["block"], r["ts"], r["to"], r["value_raw"])

    def listed(s, k, n):
        return {"address": s["address"], "tx_id": s["tx_id"], "tx_hash": k[0], "block": k[1],
                "ts": k[2], "to": k[3], "value_raw": k[4], "usdt": usdt(k[4]), "count": n}
    seen = {(t["address"], t["tx_id"]): t for t in their_status}
    out = dict(TRONSCAN_NOTE, role=PROVIDER_ROLE, freezes=len(status))
    unchecked, only_ours, only_theirs, edge = [], [], [], []
    c = Counter()
    largest, labels = None, {}
    for s in status:
        k = (s["address"], s["tx_id"])
        t = seen.get(k)
        why = ("not re-read" if t is None else t["note"] or "incomplete" if t["complete"] != "1"
               else "re-read over another time range"
               if (int(t["from_ts"]), int(t["to_ts"])) != (s["submit_ts"], s["exec_ts"])
               else "not read to the end"
               if int(t["empty_pages_at_end"]) < TRONSCAN_END_EMPTY else None)
        if why:
            unchecked.append({"address": s["address"], "tx_id": s["tx_id"], "reason": why})
            continue
        mine, other = Counter(map(key, logs.get(k, []))), Counter(map(key, theirs.get(k, [])))
        if len(theirs.get(k, [])) != int(t["transfers"]):
            raise Incomplete(f"tron {s['address']}: provider status and rows disagree")
        for name in ("rows_after_a_short_page", "rows_after_an_empty_page",
                     "short_pages_followed_by_rows", "pages_with_rows"):
            c[name] += int(t[name])
            c["windows_with_" + name] += int(t[name]) > 0
        c["checked"] += 1
        c["requests"] += int(t["requests"])
        c["attempts"] += int(t["attempts"])
        c["provider_rows"] += int(t["rows"])
        c["agree"] += mine == other
        c["with_transfers"] += bool(mine or other)
        c["ours"] += sum(mine.values())
        c["theirs"] += sum(other.values())
        c["matched"] += sum((mine & other).values())
        for r in theirs.get(k, []):
            label = labels.setdefault(r.get("event_type") or "unlabelled", {"rows": 0, "matched": 0})
            label["rows"] += 1
            label["matched"] += mine[key(r)] > 0
        only_ours += [listed(s, x, n) for x, n in sorted((mine - other).items())]
        only_theirs += [listed(s, x, n) for x, n in sorted((other - mine).items())]
        if largest is None or int(t["rows"]) > largest["rows"]:
            largest = {"address": s["address"], "tx_id": s["tx_id"], "rows": int(t["rows"]),
                       "requests": int(t["requests"])}
        lo = (s["submit_block"], s["submit_tx_index"], s["submit_log_index"])
        hi = (s["exec_block"], s["exec_tx_index"], s["exec_log_index"])
        on_edge = False
        for lg in logs.get(k, []):
            inside = lo < (lg["block"], lg["tx_index"], lg["log_index"]) < hi
            c["in_window"] += inside
            c["in_window_matched"] += inside and other[key(lg)] > 0
            if lg["block"] in (lo[0], hi[0]):
                on_edge = True
                edge.append({"address": s["address"], "tx_id": s["tx_id"],
                             "tx_hash": lg["tx_hash"], "block": lg["block"],
                             "inside_window_by_ledger_position": inside,
                             "usdt": usdt(lg["value_raw"]),
                             "in_provider_in_that_block": other[key(lg)] > 0})
        on_edge = on_edge or any(r["block"] in (lo[0], hi[0]) for r in theirs.get(k, []))
        c["edge_freezes"] += on_edge
    out.update({
        "freezes_checked": c["checked"],
        "coverage": round(c["checked"] / len(status), 6),
        "freezes_not_checked": unchecked,
        "freezes_agreeing_exactly": c["agree"],
        "freezes_differing": c["checked"] - c["agree"],
        "freezes_checked_with_transfers": c["with_transfers"],
        "freezes_checked_empty_in_both": c["checked"] - c["with_transfers"],
        "transfers_compared": c["ours"],
        "transfers_in_provider": c["theirs"],
        "transfers_matched": c["matched"],
        "transfers_only_in_exact": only_ours,
        "transfers_only_in_provider": only_theirs,
        "in_window": {"logs": c["in_window"], "matched_in_provider": c["in_window_matched"]},
        "boundary_blocks": {
            # without one, the block range and the ledger-position window hold the same transfers
            "freezes_compared_as_the_ledger_window": c["checked"] - c["edge_freezes"],
            "freezes_with_a_transfer_in_a_boundary_block": c["edge_freezes"],
            "transfers": edge},
        "requests": c["requests"],
        "attempts": c["attempts"],
        "paging": {"page_size": TRONSCAN_PAGE,
                   "rule": TRONSCAN_PAGING_RULE,
                   "empty_pages_required_at_the_end": TRONSCAN_END_EMPTY,
                   "windows_read_to_the_end": c["checked"],
                   "pages_with_rows": c["pages_with_rows"],
                   "windows_with_rows_after_a_short_page": c["windows_with_rows_after_a_short_page"],
                   "short_pages_followed_by_rows": c["short_pages_followed_by_rows"],
                   "rows_after_a_short_page": c["rows_after_a_short_page"],
                   "windows_with_rows_after_an_empty_page":
                       c["windows_with_rows_after_an_empty_page"],
                   "rows_after_an_empty_page": c["rows_after_an_empty_page"],
                   "provider_rows": c["provider_rows"],
                   "provider_rows_not_successful_transfers": c["provider_rows"] - c["theirs"],
                   # the provider leaves some transfer rows without an event label
                   "provider_transfers_by_label": dict(sorted(labels.items())),
                   "largest_window": largest},
    })
    return out


def display_rounding(summary):
    """Why table rows in million USDT, 2 decimals, need not add to the total row."""
    def shown(raw):
        return Decimal(raw).scaleb(-12).quantize(Decimal("0.01"))
    buckets = {b["bucket"]: b["gross_outflow_raw"] for b in summary["by_window_bucket"]}
    total = summary["gross_outflow_raw"]
    rows = sum(shown(v) for v in buckets.values())
    return {"gross_outflow_raw": total, "by_window_bucket_raw": buckets,
            "sum_of_buckets_raw": sum(buckets.values()),
            "buckets_add_to_total_in_base_units": sum(buckets.values()) == total,
            "million_usdt_2dp": {
                "by_window_bucket": {k: float(shown(v)) for k, v in buckets.items()},
                "sum_of_rounded_buckets": float(rows), "rounded_total": float(shown(total)),
                "difference": float(rows - shown(total))}}


# ---------------------------------------------------------------- report

def build():
    status = load_status()
    result = {"definition": {
        "window": "strictly after the Submission log and strictly before the AddedBlackList "
                  "log, compared on (block, transaction index, log index)",
        "outflow": "USDT Transfer log whose sender is the frozen address",
        "mover": "freeze with at least one positive-value in-window outflow",
        "usdt_decimals": 6,
        "transfers": "in-window Transfer logs of positive value; zero-value logs are excluded "
                     "and counted in zero_value_transfers",
        "transfers_include_zero_value": False,
        "in_window_logs": "positive-value and zero-value in-window logs together. The earlier "
                          "tables' win_out_txs counted both, so reconciliation.<chain>."
                          "{published,exact}.in_window_logs and changed_freezes."
                          "{published,exact}_transfers compare like with like",
        "earlier_transfer_counts_include_zero_value": True,
        "boundary_block_counts": "boundary_blocks.*.transfers and log_partition.*.logs count "
                                 "logs of any value",
        "raw": "fields ending _raw are integers in base units, 10^-6 USDT",
        "rounding": ROUNDING_RULE},
        "fetch": {}, "chains": {}, "reconciliation": {}, "rounding": {"rule": ROUNDING_RULE}}
    for chain in ("eth", "tron"):
        st = [s for s in status if s["chain"] == chain]
        paired = len(read_csv(PAIRED[chain]))
        if len(st) != paired:
            raise Incomplete(f"{chain}: {paired} paired freezes but {len(st)} status rows")
        logs = load_logs(LOGS[chain])
        recs = measure(st, logs)
        hist = old_histories(chain)
        pub = published_eth(hist) if chain == "eth" else published_tron(hist)
        result["fetch"][chain] = fetch_summary(st)
        result["chains"][chain] = summarise(recs)
        rec = reconcile(chain, recs, pub)
        rec["by_published_subset"] = by_subset(recs, pub)
        rec["published_history_row_cap"] = near_cap(
            recs, pub, ETH_OLD_CAP if chain == "eth" else TRON_OLD_CAP)
        result["reconciliation"][chain] = rec
        result["rounding"][chain] = display_rounding(result["chains"][chain])
        if chain == "tron":
            if not all(p.exists() for p in TRONSCAN.values()):
                raise Incomplete("the Tronscan re-read is missing "
                                 "(scripts/fetch_exact_outflows.py --verify-tronscan)")
            result["independent_provider"] = {"tron": provider_check(
                st, logs, read_csv(TRONSCAN["status"]),
                load_logs(TRONSCAN["logs"], ("block", "ts", "value_raw")))}
    j = json.load(open(ROOT / "results/eth_coverage_gap_recovered.json"))
    claim = j["outflow_summary"]["combined_observed"]
    mine = result["reconciliation"]["eth"]["published"]
    result["reconciliation"]["eth"]["published_claim"] = {
        "source": "results/eth_coverage_gap_recovered.json outflow_summary.combined_observed",
        "movers": claim["movers"], "gross_outflow_usdt": claim["observed_gross_outflow_usd"],
        "reproduced_from_per_freeze_tables": bool(
            claim["movers"] == mine["movers"]
            and abs(claim["observed_gross_outflow_usd"] - mine["gross_outflow_usdt"]) < 1e-5)}
    t = json.load(open(ROOT / "results/drain_classified.json"))["tron"]
    claim = {"movers": sum(v["n"] for v in t["taxonomy"].values()), "gross": t["principal"]["gross"]}
    mine = result["reconciliation"]["tron"]["published"]
    result["reconciliation"]["tron"]["published_claim"] = {
        "source": "results/drain_classified.json tron.taxonomy[*].n and tron.principal.gross",
        "movers": claim["movers"], "gross_outflow_usdt": claim["gross"],
        "repeated_rows_dropped_usd": t["meta"]["window_transfers"]["repeated_excess_usd"],
        "reproduced_from_per_freeze_tables": bool(
            claim["movers"] == mine["movers"]
            and abs(claim["gross"] - mine["gross_outflow_usdt"]) < 0.01)}
    return result


def money(x):
    return f"{x:,.2f}"


def markdown(res):
    L = ["# Exact in-window USDT outflows", "",
         "Generated by `scripts/exact_outflows.py` from `data/exact_outflows_*.csv`. "
         "Every number below is a field of `results/exact_outflows.json`.", "",
         f"Window: {res['definition']['window']}. Mover: {res['definition']['mover']}. "
         f"Transfers: {res['definition']['transfers']}.", "",
         f"Rounding: {res['definition']['rounding']}", ""]
    L += ["## Totals", "",
          "| chain | freezes | movers | share | gross outflow, USDT | transfers | zero-value |",
          "|---|---:|---:|---:|---:|---:|---:|"]
    for c, s in res["chains"].items():
        L.append(f"| {c} | {s['freezes']:,} | {s['movers']:,} | {100 * s['mover_share']:.2f}% | "
                 f"{money(s['gross_outflow_usdt'])} | {s['transfers']:,} | "
                 f"{s['zero_value_transfers']:,} |")
    L += ["", "## Fetch", "",
          "| chain | freezes | complete | requests, summed over freezes | attempts, summed over freezes "
          "| logs in block range |",
          "|---|---:|---:|---:|---:|---:|"]
    for c, f in res["fetch"].items():
        L.append(f"| {c} | {f['freezes']:,} | {f['complete']:,} | "
                 f"{f['requests_summed_over_freezes']:,} | "
                 f"{f['attempts_summed_over_freezes']:,} | {f['logs_in_block_range']:,} |")
    for c, f in res["fetch"].items():
        x = f.get("second_source")
        if x:
            L += ["", f"Earlier sample check for {c} ({', '.join(x['source'])}; not the "
                      f"authoritative comparison, see \"Independent provider\" below): "
                      f"{x['freezes_identical']} of {x['freezes_checked']} sampled freezes identical, "
                      f"{x['transfers_compared']:,} transfers compared, "
                      f"{x['freezes_checked_with_transfers']} of the sampled freezes hold transfers. "
                      f"{x['role']}"]
    L += ["", "## Movers by window length", ""]
    for c, s in res["chains"].items():
        L += [f"### {c}", "", "| window | freezes | movers | share | gross outflow, USDT | transfers |",
              "|---|---:|---:|---:|---:|---:|"]
        for b in s["by_window_bucket"]:
            share = "" if b["mover_share"] is None else f"{100 * b['mover_share']:.2f}%"
            L.append(f"| {b['bucket']} | {b['freezes']:,} | {b['movers']:,} | {share} | "
                     f"{money(b['gross_outflow_usdt'])} | {b['transfers']:,} |")
        L.append("")
    L += ["## Transfers in a boundary block", "",
          "| chain | freezes affected | in window | before the Submission log | after the AddedBlackList log |",
          "|---|---:|---:|---:|---:|"]
    for c, s in res["chains"].items():
        b = s["boundary_blocks"]
        L.append(f"| {c} | {b['freezes_with_a_transfer_in_a_boundary_block']:,} | "
                 f"{b['in_window']['transfers']:,} ({money(b['in_window']['usdt'])}) | "
                 f"{b['before_submission_log']['transfers']:,} ({money(b['before_submission_log']['usdt'])}) | "
                 f"{b['after_execution_log']['transfers']:,} ({money(b['after_execution_log']['usdt'])}) |")
    L += ["", "| chain | address | proposal | boundary | transfer (tx index, log index) | "
              "boundary log (tx index, log index) | position | USDT |",
          "|---|---|---:|---|---:|---:|---|---:|"]
    for c, s in res["chains"].items():
        for e in s["boundary_blocks"]["transfers"]:
            L.append(f"| {c} | `{e['address']}` | {e['tx_id']} | {e['boundary']} {e['block']} | "
                     f"{e['tx_index']}, {e['log_index']} | "
                     f"{e['boundary_tx_index']}, {e['boundary_log_index']} | {e['position']} | "
                     f"{money(e['usdt'])} |")
    L += ["", "## Log accounting", "",
          "Every fetched log falls in exactly one class. Counts are logs of any value except "
          "where the class says otherwise; the transfer column of the tables above is the first "
          "row only.", "",
          "| class | eth logs | eth USDT | tron logs | tron USDT |", "|---|---:|---:|---:|---:|"]
    parts = {c: s["log_partition"] for c, s in res["chains"].items()}
    for key, label in (("inside_window_positive_value", "inside the window, positive value (transfers)"),
                       ("inside_window_zero_value", "inside the window, zero value"),
                       ("boundary_block_before_submission_log",
                        "submission block, before the Submission log"),
                       ("boundary_block_after_blacklist_log",
                        "execution block, after the AddedBlackList log"),
                       ("other", "any other position")):
        L.append(f"| {label} | " + " | ".join(
            f"{parts[c][key]['logs']:,} | {money(parts[c][key]['usdt'])}" for c in ("eth", "tron")) + " |")
    L.append("| all classes | " + " | ".join(f"{parts[c]['sum_of_classes']:,} | " for c in ("eth", "tron")) + "|")
    L.append("| fetched in block range | " + " | ".join(
        f"{parts[c]['fetched_in_block_range']:,} | " for c in ("eth", "tron")) + "|")
    L += ["", f"In-window logs: {res['definition']['in_window_logs']}."]
    L += ["", "## Boundary placement", "",
          "A block timestamp cannot order logs inside a block, so placing transfers by timestamp "
          "takes each boundary block whole or not at all. Totals under each choice, and the change "
          "from ledger position:", "",
          "| chain | placement | movers | transfers | zero-value | gross outflow, USDT | "
          "change: movers | transfers | zero-value | USDT | freezes with a different amount |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c, s in res["chains"].items():
        bp = s["boundary_placement"]
        t = bp["ledger_position"]
        L.append(f"| {c} | ledger position | {t['movers']:,} | {t['transfers']:,} | "
                 f"{t['zero_value_transfers']:,} | {money(t['gross_outflow_usdt'])} | | | | | |")
        for a in bp["block_timestamp"].values():
            d = a["change_from_ledger_position"]
            note = " (earlier tables)" if a["rule_of_the_earlier_tables"] else ""
            L.append(f"| {c} | `{a['rule']}`{note} | {a['movers']:,} | {a['transfers']:,} | "
                     f"{a['zero_value_transfers']:,} | {money(a['gross_outflow_usdt'])} | "
                     f"{d['movers']:+,} | {d['transfers']:+,} | {d['zero_value_transfers']:+,} | "
                     f"{d['gross_outflow_usdt']:+,.2f} | {d['freezes_with_a_different_amount']:,} |")
    L += ["", "## Rounding", "", res["rounding"]["rule"], "",
          "| chain | window | base units | million USDT, 2 decimals |", "|---|---|---:|---:|"]
    for c in res["chains"]:
        ro = res["rounding"][c]
        for k, raw in ro["by_window_bucket_raw"].items():
            L.append(f"| {c} | {k} | {raw:,} | {ro['million_usdt_2dp']['by_window_bucket'][k]:.2f} |")
        L.append(f"| {c} | sum of the rows above, in base units | {ro['sum_of_buckets_raw']:,} | |")
        L.append(f"| {c} | sum of displayed rounded components | | "
                 f"{ro['million_usdt_2dp']['sum_of_rounded_buckets']:.2f} |")
        L.append(f"| {c} | all windows | {ro['gross_outflow_raw']:,} | "
                 f"{ro['million_usdt_2dp']['rounded_total']:.2f} |")
    for c, x in res["independent_provider"].items():
        b, pg = x["boundary_blocks"], x["paging"]
        L += ["", f"## Independent provider: {c}", "", x["role"], "",
              f"{x['provider']}: {x['endpoint']}.", "", x["independence"], "",
              f"Compared on: {x['compared_on']}", "",
              "| | |", "|---|---:|",
              f"| freezes | {x['freezes']:,} |",
              f"| freezes checked | {x['freezes_checked']:,} ({100 * x['coverage']:.2f}%) |",
              f"| freezes agreeing exactly | {x['freezes_agreeing_exactly']:,} |",
              f"| freezes differing | {x['freezes_differing']:,} |",
              f"| checked freezes with transfers | {x['freezes_checked_with_transfers']:,} |",
              f"| checked freezes empty in both | {x['freezes_checked_empty_in_both']:,} |",
              f"| transfers compared (block range) | {x['transfers_compared']:,} |",
              f"| transfers in the provider | {x['transfers_in_provider']:,} |",
              f"| transfers matched | {x['transfers_matched']:,} |",
              f"| transfers only in the exact logs | {len(x['transfers_only_in_exact']):,} |",
              f"| transfers only in the provider | {len(x['transfers_only_in_provider']):,} |",
              f"| in-window logs, matched in the provider | {x['in_window']['logs']:,}, "
              f"{x['in_window']['matched_in_provider']:,} |",
              f"| requests (attempts) | {x['requests']:,} ({x['attempts']:,}) |",
              f"| largest window, rows (requests) | {pg['largest_window']['rows']:,} "
              f"({pg['largest_window']['requests']:,}) |",
              f"| provider rows that are not successful transfers | "
              f"{pg['provider_rows_not_successful_transfers']:,} |", "",
              f"Paging: {pg['rule']} {pg['windows_read_to_the_end']:,} windows were read to that end; "
              f"{pg['windows_with_rows_after_a_short_page']:,} returned further rows after a short page "
              f"({pg['rows_after_a_short_page']:,} rows) and "
              f"{pg['windows_with_rows_after_an_empty_page']:,} after an empty page "
              f"({pg['rows_after_an_empty_page']:,} rows).", "",
              f"{b['freezes_compared_as_the_ledger_window']:,} freezes have no transfer in a boundary "
              "block, so their block range and their ledger-position window hold the same transfers; "
              f"{b['freezes_with_a_transfer_in_a_boundary_block']} have one:", "",
              "| address | proposal | block | inside the window by ledger position | USDT | "
              "in the provider, in that block |", "|---|---:|---:|---|---:|---|"]
        for e in b["transfers"]:
            L.append(f"| `{e['address']}` | {e['tx_id']} | {e['block']} | "
                     f"{'yes' if e['inside_window_by_ledger_position'] else 'no'} | "
                     f"{money(e['usdt'])} | {'yes' if e['in_provider_in_that_block'] else 'NO'} |")
        for name, rows in (("only in the exact logs", x["transfers_only_in_exact"]),
                           ("only in the provider", x["transfers_only_in_provider"])):
            if rows:
                L += ["", f"Transfers {name}:", "", "| address | proposal | transaction | block | USDT |",
                      "|---|---:|---|---:|---:|"]
                L += [f"| `{r['address']}` | {r['tx_id']} | `{r['tx_hash']}` | {r['block']} | "
                      f"{money(r['usdt'])} |" for r in rows]
        if x["freezes_not_checked"]:
            L += ["", "Not checked: " + "; ".join(
                f"`{u['address']}` {u['tx_id']} ({u['reason']})" for u in x["freezes_not_checked"])]
    for c, r in res["reconciliation"].items():
        L += ["", f"## Reconciliation with the published figures: {c}", "",
              "| | freezes | movers | gross outflow, USDT |", "|---|---:|---:|---:|",
              f"| published | {r['published']['freezes']:,} | {r['published']['movers']:,} | "
              f"{money(r['published']['gross_outflow_usdt'])} |",
              f"| exact | {r['exact']['freezes']:,} | {r['exact']['movers']:,} | "
              f"{money(r['exact']['gross_outflow_usdt'])} |",
              f"| change | | {r['delta']['movers']:+,} | {r['delta']['gross_outflow_usdt']:+,.2f} |", "",
              f"In base units: published {r['published']['gross_outflow_raw']:,}, exact "
              f"{r['exact']['gross_outflow_raw']:,}, change {r['delta']['gross_outflow_raw']:+,}. "
              f"In-window logs of any value: published {r['published']['in_window_logs']:,}, exact "
              f"{r['exact']['in_window_logs']:,}, change {r['delta']['in_window_logs']:+,}.", ""]
        if "published_claim" in r:
            p = r["published_claim"]
            L += [f"Published claim ({p['source']}): {p['movers']} movers, "
                  f"{money(p['gross_outflow_usdt'])} USDT; reproduced from the per-freeze tables: "
                  f"{'yes' if p['reproduced_from_per_freeze_tables'] else 'NO'}.", ""]
        L += ["| published subset | freezes | published movers | exact movers | published USDT | exact USDT |",
              "|---|---:|---:|---:|---:|---:|"]
        for k, b in r["by_published_subset"].items():
            L.append(f"| {k} | {b['freezes']:,} | {b['published_movers']:,} | {b['exact_movers']:,} | "
                     f"{money(b['published_usdt'])} | {money(b['exact_usdt'])} |")
        L += ["", f"{r['freezes_changed']:,} freezes change, {r['freezes_unchanged']:,} do not. "
                  f"The listed changes sum to {r['sum_of_listed_deltas_usdt']:+,.2f} USDT.", "",
              "| reason | freezes | became mover | no longer mover | change, USDT |",
              "|---|---:|---:|---:|---:|"]
        for k, b in r["by_reason"].items():
            L.append(f"| {k} | {b['freezes']:,} | {b['became_mover']:,} | {b['no_longer_mover']:,} | "
                     f"{b['delta_usdt']:+,.2f} |")
        sc = r["source_comparison"]
        L += ["", f"Transaction sets under the published rule ({sc['rule']}): identical for "
                  f"{sc['freezes_identical']:,} freezes; the exact logs hold "
                  f"{sc['tx_absent_from_published_source']:,} transactions the published source lacks "
                  f"({sc['freezes_exact_has_tx_absent_from_published_source']:,} freezes); the published "
                  f"source holds {sc['tx_absent_from_exact']:,} the exact logs lack "
                  f"({sc['freezes_published_source_has_tx_absent_from_exact']:,} freezes).", "",
              f"Published histories near the {r['published_history_row_cap']['row_cap']:,}-row cap:", "",
              "| rows | freezes | flagged in publication | history ends before submission | "
              "published movers | exact movers | published USDT | exact USDT |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for k in ("at_cap", "within_2_of_cap"):
            g = r["published_history_row_cap"][k]
            L.append(f"| {k.replace('_', ' ')} | {g['freezes']} | {g['flagged_in_publication']} | "
                     f"{g['history_ends_before_submission']} | {g['published_movers']} | "
                     f"{g['exact_movers']} | {money(g['published_usdt'])} | {money(g['exact_usdt'])} |")
        rows = r["changed_freezes"]
        shown = rows if c == "eth" else rows[:40]
        L += ["", f"Changed freezes ({len(shown)} of {len(rows)} shown, largest change first; "
                  "the JSON lists all):", "",
              "| address | proposal | subset | published | exact | change | transfers pub/exact | "
              "reason | published history rows | tx only exact / only published |",
              "|---|---:|---|---:|---:|---:|---:|---|---:|---:|"]
        for x in shown:
            L.append(f"| `{x['address']}` | {x['tx_id']} | {x['subset']} | {money(x['published_usdt'])} | "
                     f"{money(x['exact_usdt'])} | {x['delta_usdt']:+,.2f} | "
                     f"{x['published_transfers']}/{x['exact_transfers']} | {x['reason']} | "
                     f"{x['published_history_rows']:,} | "
                     f"{x['tx_only_in_exact']} / {x['tx_only_in_published_source']} |")
    return "\n".join(L) + "\n"


def main():
    try:
        res = build()
    except Incomplete as e:
        sys.exit(f"refusing to report totals: {e}")
    OUT_JSON.write_text(json.dumps(res, indent=1) + "\n")
    OUT_MD.write_text(markdown(res))
    for c, s in res["chains"].items():
        print(f"{c}: {s['movers']} of {s['freezes']} freezes moved, "
              f"{money(s['gross_outflow_usdt'])} USDT in {s['transfers']} transfers")


if __name__ == "__main__":
    main()

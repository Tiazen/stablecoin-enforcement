#!/usr/bin/env python3
"""USDT balance of each frozen address at the proposal and at the freeze, and what share of
the funds at stake left during the window.

Definitions are fixed in DEFINITIONS, SIZE_CLASSES and EXACTNESS below, ahead of any result.

Ethereum  Balances are archive-state reads of balanceOf, each served identically by at least
          two endpoints (scripts/fetch_balances_at_freeze.py --eth). No balance is emitted
          for a chain while a read is missing, two endpoints disagree, or a block header
          does not carry the timestamp of the event files.
Tron      No historical read was obtained through the documented interface and the tested
          endpoints (results/authority_pinned_reads.json), and none is attempted here. A
          frozen balance is exact only where a complete address history reconstructs it;
          otherwise it is bounded or unknown, never imputed.

Inputs : data/exact_outflows_fetch_status.csv, data/exact_outflows_{eth,tron}.csv,
         data/eth_{added,destroyed,removed}.csv, data/tron_blacklist_events.csv,
         data/tron_blacklist_tx_index.csv, data/balance_at_freeze/*
Output : data/{eth,tron}_balance_at_freeze.csv, results/balance_at_freeze.{json,md}
Run    : python3 scripts/balance_at_freeze.py            offline, deterministic
"""
import calendar, csv, hashlib, json, random, sys, time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exact_outflows as EO                     # noqa: E402
import fetch_balances_at_freeze as FB           # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT_CSV = {"eth": ROOT / "data/eth_balance_at_freeze.csv",
           "tron": ROOT / "data/tron_balance_at_freeze.csv"}
OUT_JSON = ROOT / "results/balance_at_freeze.json"
OUT_MD = ROOT / "results/balance_at_freeze.md"
ETH_DESTROYED = ROOT / "data/eth_destroyed.csv"
ETH_REMOVED = ROOT / "data/eth_removed.csv"
TRON_TX_INDEX = ROOT / "data/tron_blacklist_tx_index.csv"
CHAIN_NAME = {"eth": "Ethereum", "tron": "Tron"}

MICRO = EO.MICRO
DEFINITIONS = {
    "window": "as in results/exact_outflows.json: strictly after the Submission log of the "
              "proposal and strictly before the AddedBlackList log that executes it, compared "
              "on (block, transaction index, log index)",
    "outflow": "sum of the positive-value USDT Transfer logs sent by the frozen address inside "
               "the window (results/exact_outflows.json)",
    "mover": "freeze with a positive in-window outflow",
    "balance_before_submission": "token balance of the address at the end of the block that "
                                 "precedes the block of the Submission log",
    "balance_at_execution_block": "token balance of the address at the end of the block that "
                                  "holds the AddedBlackList log",
    "frozen_balance": "balance_at_execution_block plus any amount destroyed from the address "
                      "in that block after the AddedBlackList log. Without the second term a "
                      "freeze destroyed in its own block would read as a freeze of nothing",
    "funds_at_stake": "outflow + frozen_balance, per freeze",
    "share_left": "outflow / funds_at_stake; undefined for a freeze with funds_at_stake = 0",
    "share_left_overall": "sum of outflow / sum of funds_at_stake over the freezes named; "
                          "among movers both sums run over movers only",
    "moved_everything": "mover with frozen_balance = 0, i.e. share_left = 1",
    "variant_balance_before_submission": "outflow / balance_before_submission, the same "
                                         "numerator over the balance held before the proposal",
    "difference_between_denominators": "funds_at_stake - balance_before_submission = "
        "transfers received in the blocks from the submission block to the execution block, "
        "less outflows in the submission block ahead of the Submission log, less amounts "
        "destroyed in those blocks before the AddedBlackList log. With no inflow during the "
        "window the two denominators are equal; an inflow that is sent on inside the window "
        "raises funds_at_stake and not balance_before_submission, so the variant can exceed 1",
    "first_freeze": "the freeze that is the first AddedBlackList event of its address",
    "raw": "fields ending _raw are integers in base units, 10^-6 USDT; sums are taken in base "
           "units and converted once",
}
# Lower-closed classes of the frozen balance in USDT. The zero class is exactly zero.
SIZE_EDGES_USDT = [1e3, 1e5, 1e6]
SIZE_LABELS = ["zero", "<1e3", "1e3-1e5", "1e5-1e6", ">=1e6"]
SIZE_CLASSES = {
    "basis": "frozen_balance of the address's first freeze",
    "classes": [
        {"label": "zero", "rule": "frozen_balance = 0"},
        {"label": "<1e3", "rule": "0 < frozen_balance < 1,000 USDT"},
        {"label": "1e3-1e5", "rule": "1,000 <= frozen_balance < 100,000 USDT"},
        {"label": "1e5-1e6", "rule": "100,000 <= frozen_balance < 1,000,000 USDT"},
        {"label": ">=1e6", "rule": "frozen_balance >= 1,000,000 USDT"}],
    "fixed": "The boundaries are round USDT thresholds held as constants of the generator. A "
             "class is a function of the frozen balance alone; no release or destruction "
             "outcome enters it.",
    "not_exact": "A freeze without an exact frozen balance has no size_class. Where a lower "
                 "and an upper bound fall in one class, that class is given apart in "
                 "size_class_from_bounds.",
}
EXACTNESS = {
    "exact_archive": "Ethereum: balanceOf read from archive state at the two blocks, the same "
                     "answer from at least two endpoints",
    "exact_history": "Tron: the fetch records of the address show a transfer history paged "
                     "back until the provider returned no further page and forward to the "
                     "execution block or later; the balance it reconstructs is never negative "
                     "at the end of any second up to the freeze; and its outflows in the "
                     "freeze's block range equal the exact outflow logs",
    "bounded": "Tron: not exact, but bounded. A lower bound is the net flow of a history that "
               "reaches forward to the execution block and was cut off at its old end, since "
               "the balance at the start of the retained span is not negative; or the balance "
               "of a complete history that ends inside the window, less the exact outflows "
               "after its end. An upper bound is the amount of the first DestroyedBlackFunds "
               "event after the freeze when no RemovedBlackList event lies between: a "
               "blacklisted address cannot send, so the balance can only have grown from the "
               "freeze to the destruction",
    "unknown": "Tron: no exact balance, no lower bound above zero and no upper bound",
}
QUANTILES = (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95)
BOOT_REPS = 2000
BOOT_SEED = {"eth": 20261201, "tron": 20261202}
CLUSTER_SEED = {"eth": 20261211, "tron": 20261212}
LISTED = 40           # rows of a long list shown in the report; the JSON holds all
NEGATIVE = "reconstructed balance negative before the freeze"
# History-completeness sample: address history lengths in merged rows, upper edges included.
STRATA = [("0", 0), ("1-10", 10), ("11-100", 100), ("101-1000", 1000), (">1000", None)]
SAMPLE_SEED = "balance-at-freeze/history-completeness/1"
SAMPLE_PER_STRATUM = 60
LARGE_YEAR, LARGE_RAW = 2025, 10 ** 6 * MICRO


class Refusal(Exception):
    """The evidence does not cover every freeze of a chain, so nothing is reported for it."""


def usdt(raw):
    return round(raw / MICRO, 6)


def size_class(raw):
    if raw == 0:
        return "zero"
    return SIZE_LABELS[1 + sum(raw >= int(e * MICRO) for e in SIZE_EDGES_USDT)]


def bounds_class(lower, upper):
    """The size class both bounds fall in, or none: a class from bounds is never a guess."""
    if lower is None or upper is None or lower > upper or size_class(lower) != size_class(upper):
        return ""
    return size_class(lower)


def quantile(ordered, p):
    """Linear interpolation between the two closest order statistics."""
    if not ordered:
        return None
    h = (len(ordered) - 1) * p
    lo = int(h)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (h - lo)


def distribution(values, digits=6):
    v = sorted(values)
    if not v:
        return {"n": 0}
    out = {"n": len(v), "min": round(v[0], digits)}
    for p in QUANTILES:
        out[f"p{int(p * 100):02d}"] = round(quantile(v, p), digits)
    out.update({"max": round(v[-1], digits), "mean": round(sum(v) / len(v), digits)})
    return out


def ratio(num, den):
    return round(num / den, 6) if den else None


def sha256_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---------------------------------------------------------------- Ethereum reads

def agreed(cache, method, params):
    """The value every answering endpoint gave, and which gave it; at least two must."""
    got = [(u, cache.get(u, method, params)) for u in FB.ENDPOINTS]
    got = [(u, hit["value"], hit["fetched_utc"]) for u, hit in got if hit is not None]
    if len(got) < 2:
        raise Refusal(f"{method} {params}: answered by {len(got)} endpoint(s), two are needed")
    if any(v != got[0][1] for _, v, _ in got):
        raise Refusal(f"endpoints disagree on {method} {params}: "
                      + "; ".join(f"{u} -> {v}" for u, v, _ in got))
    return got[0][1], [u for u, _, _ in got], [t for _, _, t in got]


def position_events(path):
    by = defaultdict(list)
    for r in EO.read_csv(path):
        by[r["address"]].append({"block": int(r["block"]), "log_index": int(r["log_index"]),
                                 "pos": (int(r["block"]), int(r["log_index"])),
                                 "amount_raw": int(r["amount_raw"] or 0)})
    return by


def later_destruction(pos, adds, destroys, removes):
    """The first destruction after the freeze at `pos` that belongs to it, with how it relates.

    A destruction belongs to the last freeze before it. `relation` is "same_block" when it
    is in the freeze's own block, "released_between" when a RemovedBlackList event separates
    the two, else "comparable"."""
    following = min((p for p in adds if p > pos), default=None)
    mine = sorted((d for d in destroys if d["pos"] > pos
                   and (following is None or d["pos"] < following)), key=lambda d: d["pos"])
    if not mine:
        return None, None
    d = mine[0]
    if d["pos"][0] == pos[0]:
        return d, "same_block"
    if any(pos < r <= d["pos"] for r in removes):
        return d, "released_between"
    return d, "comparable"


def eth_rows(cache, freezes, measured, destroyed, removed):
    adds = defaultdict(list)
    for f in freezes:
        adds[f["address"]].append((f["exec_block"], f["exec_log_index"]))
    rows, reads = [], {"served_by": Counter(), "by_method": Counter(), "fetched": []}
    seen = set()

    def read(method, params):
        value, by, when = agreed(cache, method, params)
        key = json.dumps([method, params])
        if key not in seen:
            seen.add(key)
            reads["by_method"][method] += 1
            reads["served_by"][" + ".join(by)] += 1
            reads["fetched"] += when
        return value

    def state(address, block, ts=None):
        header = read("eth_getBlockByNumber", FB.header_params(block))
        if int(header["number"], 16) != block:
            raise Refusal(f"header of block {block} carries number {header['number']}")
        if ts is not None and int(header["timestamp"], 16) != ts:
            raise Refusal(f"block {block}: header timestamp {int(header['timestamp'], 16)}, "
                          f"event files say {ts}")
        return int(read("eth_call", FB.balance_params(address, block)), 16), header["hash"]

    for f in freezes:
        a, pos = f["address"], (f["exec_block"], f["exec_log_index"])
        m = measured.get((a, f["tx_id"]))
        at_exec, exec_hash = state(a, f["exec_block"], f["exec_ts"])
        in_block = [d for d in destroyed.get(a, ()) if d["block"] == f["exec_block"]]
        after_add = sum(d["amount_raw"] for d in in_block if d["pos"] > pos)
        row = {"address": a, "tx_id": f["tx_id"], "first_freeze": f["first_freeze"],
               "submit_block": f["submit_block"], "exec_block": f["exec_block"],
               "exec_ts": f["exec_ts"], "exec_block_hash": exec_hash,
               "balance_exec_block_raw": at_exec, "destroyed_in_exec_block_raw": after_add,
               "frozen_balance_raw": at_exec + after_add, "exactness": "exact_archive",
               "pos": pos}
        if m is not None:
            before, pre_hash = state(a, f["submit_block"] - 1)
            row.update({
                "window_s": m["window_s"], "pre_block": f["submit_block"] - 1,
                "pre_block_hash": pre_hash, "balance_before_submission_raw": before,
                "outflow_raw": m["out_raw"], "mover": m["mover"],
                "outflow_before_submission_log_raw": m["before_raw"],
                "outflow_after_blacklist_log_raw": m["after_raw"],
                # destroyed in the freeze's blocks ahead of its AddedBlackList log
                "destroyed_before_blacklist_log_raw": sum(
                    d["amount_raw"] for d in destroyed.get(a, ())
                    if (f["submit_block"], -1) < d["pos"] < pos)})
        d, relation = later_destruction(pos, adds[a], destroyed.get(a, ()),
                                        [r["pos"] for r in removed.get(a, ())])
        row["destruction"] = None if d is None else {
            "relation": relation, "block": d["block"], "amount_raw": d["amount_raw"]}
        rows.append(row)
    return rows, reads


# ---------------------------------------------------------------- Tron histories

def parse_records(text):
    out = []
    for part in filter(None, text.split(";")):
        store, cutoff, exhausted, n = part.split(":")
        out.append({"store": store, "cutoff": int(cutoff), "exhausted": int(exhausted),
                    "rows": int(n)})
    return out


def history_class(records, ts, ident_oldest=None):
    """What the fetch records support for a balance at `ts`: complete, truncated, gapped, none.

    scripts/fetch_identification_cohort.py pages an address's transfers backwards from
    `cutoff` and sets `exhausted` when the provider returns no further page. One exhausted
    pull that starts at or after `ts` is a complete history. So is a cohort pull starting at
    or after `ts` joined to an exhausted deep pull that starts no earlier than the cohort
    pull's oldest row, which is how scripts/classify_drain.py requests the deep pulls. A deep
    pull that starts earlier than that row leaves a gap, and a sum across a gap bounds nothing."""
    if not records or max(r["cutoff"] for r in records) < ts:
        return "none"
    if any(r["exhausted"] and r["cutoff"] >= ts for r in records):
        return "complete"
    deep = [r for r in records if r["store"] == "deep"]
    if deep and any(r["store"] == "ident" and r["cutoff"] >= ts for r in records):
        if ident_oldest is not None and any(r["cutoff"] < ident_oldest for r in deep):
            return "gapped"
        if any(r["exhausted"] for r in deep):
            return "complete"
    return "truncated"


def tron_same_block_order(tx_index, block, add_tx, destroy_tx):
    """Whether a destruction in the freeze's own block comes after the AddedBlackList log."""
    try:
        return tx_index[(block, destroy_tx)] > tx_index[(block, add_tx)]
    except KeyError:
        raise Refusal(f"Tron block {block}: no transaction index for a freeze and a "
                      "destruction in one block") from None


def tron_rows(freezes, history, measured, events, tx_index):
    adds, add_tx = defaultdict(list), {}
    for e in events["AddedBlackList"]:
        adds[e["address"]].append((e["block"], 0))
        add_tx[(e["address"], e["block"])] = e["tx_hash"]
    destroys, removes = defaultdict(list), defaultdict(list)
    for e in events["DestroyedBlackFunds"]:
        destroys[e["address"]].append(e)
    for e in events["RemovedBlackList"]:
        removes[e["address"]].append((e["block"], 1))
    rows = []
    for f in freezes:
        a, block = f["address"], f["exec_block"]
        h = history.get((a, f["tx_id"], block))
        if h is None:
            raise Refusal(f"tron {a} block {block}: no row in the history table")
        m = measured.get((a, f["tx_id"]))
        # no position inside a Tron block: a destruction sorts after a freeze of another
        # block's number, and around the freeze of its own block by transaction index
        mine = [{**d, "pos": (d["block"], 1 if d["block"] != block or tron_same_block_order(
            tx_index, block, add_tx[(a, block)], d["tx_hash"]) else -1)} for d in destroys[a]]
        same = [d for d in mine if d["block"] == block]
        after_add = sum(d["amount_raw"] for d in same if d["pos"][1] == 1)
        before_add = sum(d["amount_raw"] for d in same) - after_add
        earlier = [d for d in mine if d["block"] < block]
        records = parse_records(h["records"])
        oldest = int(h["oldest_ts"]) if h["oldest_ts"] else None
        ident_oldest = int(h["ident_oldest_ts"]) if h["ident_oldest_ts"] else None
        flags = history_class(records, f["exec_ts"], ident_oldest)
        net_exec = int(h["net_through_exec_raw"])
        row = {"address": a, "tx_id": f["tx_id"], "first_freeze": f["first_freeze"],
               "submit_block": f["submit_block"], "exec_block": block,
               "submit_ts": f["submit_ts"], "exec_ts": f["exec_ts"],
               "history_flags": flags, "history_rows": int(h["rows"]),
               "destroyed_in_exec_block_raw": after_add, "pos": (block, 0),
               "frozen_balance_raw": None, "balance_before_submission_raw": None,
               "lower_bound_raw": None, "lower_bound_source": "",
               "upper_bound_raw": None, "upper_bound_source": "", "reasons": []}
        if m is not None:
            out_range = m["out_raw"] + m["before_raw"] + m["after_raw"]
            row.update({"window_s": m["window_s"], "outflow_raw": m["out_raw"],
                        "mover": m["mover"], "outflow_before_submission_log_raw": m["before_raw"],
                        "outflow_after_blacklist_log_raw": m["after_raw"],
                        "inflow_in_block_range_raw": int(h["in_range_raw"]),
                        "destroyed_before_blacklist_log_raw": before_add + sum(
                            d["amount_raw"] for d in earlier if d["ts"] >= f["submit_ts"]),
                        "history_outflow_matches_logs": int(
                            int(h["out_range_raw"]) == out_range) if flags != "none" else None})
        d, relation = later_destruction((block, 0), adds[a], mine, removes[a])
        row["destruction"] = None if d is None else {
            "relation": relation, "block": d["block"], "amount_raw": d["amount_raw"],
            "ts": d["ts"]}
        if flags == "complete":
            if int(h["min_balance_raw"]) < 0:
                row["reasons"].append(NEGATIVE)
            if m is not None and not row["history_outflow_matches_logs"]:
                row["reasons"].append("history outflows differ from the exact logs")
        if flags == "complete" and not row["reasons"]:
            row["exactness"] = "exact_history"
            row["frozen_balance_raw"] = (net_exec - sum(d["amount_raw"] for d in earlier)
                                         - before_add)
            if m is not None:
                row["balance_before_submission_raw"] = int(h["net_before_submit_raw"]) - sum(
                    d["amount_raw"] for d in destroys[a] if d["ts"] < f["submit_ts"])
        else:
            if flags == "truncated":
                # destructions before the retained span are already in its opening balance
                inside = sum(d["amount_raw"] for d in earlier if oldest and d["ts"] >= oldest)
                row["lower_bound_raw"] = max(0, net_exec - inside - before_add)
                row["lower_bound_source"] = "truncated history"
            elif (flags == "none" and m is not None and int(h["min_balance_raw"]) >= 0
                  and history_class(records, f["submit_ts"], ident_oldest) == "complete"):
                # the history stops inside the window: later inflows unknown, later outflows exact
                later_out = out_range - int(h["out_range_raw"])
                row["lower_bound_raw"] = max(0, net_exec - sum(d["amount_raw"] for d in earlier)
                                             - before_add - later_out)
                row["lower_bound_source"] = "history ending inside the window"
            if relation == "comparable":
                row["upper_bound_raw"] = d["amount_raw"]
                row["upper_bound_source"] = "later destruction"
            elif relation == "same_block" and after_add:
                row["lower_bound_raw"] = max(row["lower_bound_raw"] or 0, after_add)
                row["lower_bound_source"] = "destruction in the execution block"
            informative = row["upper_bound_raw"] is not None or (row["lower_bound_raw"] or 0) > 0
            row["exactness"] = "bounded" if informative else "unknown"
        rows.append(row)
    return rows


# ---------------------------------------------------------------- results

def stake(r):
    return r["outflow_raw"] + r["frozen_balance_raw"]


def totals(rows):
    movers = [r for r in rows if r["mover"]]
    out, at_stake = sum(r["outflow_raw"] for r in rows), sum(stake(r) for r in rows)
    m_stake = sum(stake(r) for r in movers)
    return {"freezes": len(rows), "movers": len(movers),
            "funds_at_stake_raw": at_stake, "funds_at_stake_usdt": usdt(at_stake),
            "outflow_raw": out, "outflow_usdt": usdt(out),
            "frozen_balance_raw": at_stake - out, "frozen_balance_usdt": usdt(at_stake - out),
            "share_left_overall": ratio(out, at_stake),
            "funds_at_stake_of_movers_raw": m_stake,
            "funds_at_stake_of_movers_usdt": usdt(m_stake),
            "share_left_among_movers": ratio(out, m_stake)}


def units_of(rows, cluster=None):
    """Per sampling unit: outflow, funds at stake, the latter two of movers only, and the
    balance before submission of all freezes and of movers."""
    cells = defaultdict(lambda: [0, 0, 0, 0, 0])
    for i, r in enumerate(rows):
        c = cells[cluster(r) if cluster else i]
        c[0] += r["outflow_raw"]
        c[1] += stake(r)
        c[2] += stake(r) * r["mover"]
        c[3] += r["balance_before_submission_raw"]
        c[4] += r["balance_before_submission_raw"] * r["mover"]
    return [tuple(c) for _, c in sorted(cells.items())]


def bootstrap(units, seed, reps=BOOT_REPS):
    """Percentile intervals of the four ratios of sums when whole units are redrawn."""
    rng, n = random.Random(seed), len(units)
    draws = {"share_left_overall": [], "share_left_among_movers": [],
             "variant_overall": [], "variant_among_movers": []}
    for _ in range(reps):
        out, at_stake, m_stake, before, m_before = map(
            sum, zip(*[units[int(rng.random() * n)] for _ in range(n)]))
        for name, den in (("share_left_overall", at_stake), ("share_left_among_movers", m_stake),
                          ("variant_overall", before), ("variant_among_movers", m_before)):
            if den:
                draws[name].append(out / den)
    res = {"units": n, "replicates": reps, "seed": seed, "interval": "percentile, 2.5 to 97.5"}
    for name, v in draws.items():
        v.sort()
        res[name] = {"lower": round(quantile(v, 0.025), 6), "upper": round(quantile(v, 0.975), 6),
                     "replicates_defined": len(v)}
    return res


def results(rows, chain, first_block, reps=BOOT_REPS):
    """Shares and distributions over paired freezes with an exact balance on both sides."""
    movers = [r for r in rows if r["mover"]]
    res = totals(rows)
    before = sum(r["balance_before_submission_raw"] for r in rows)
    m_before = sum(r["balance_before_submission_raw"] for r in movers)
    shares = [r["outflow_raw"] / stake(r) for r in movers]
    over = [r for r in movers if r["outflow_raw"] > r["balance_before_submission_raw"]]
    ranked = sorted((stake(r) for r in rows), reverse=True)
    gone = sorted((r["outflow_raw"] for r in movers), reverse=True)
    res.update({
        "per_freeze_share_among_movers": {
            **distribution(shares),
            "moved_everything": sum(1 for r in movers if r["frozen_balance_raw"] == 0),
            "moved_at_least_half": sum(1 for s in shares if s >= 0.5),
            "moved_under_one_percent": sum(1 for s in shares if s < 0.01)},
        "frozen_balance_distribution_usdt": distribution(
            [r["frozen_balance_raw"] / MICRO for r in rows]),
        "frozen_balance_zero": sum(1 for r in rows if r["frozen_balance_raw"] == 0),
        "zero_balance_at_proposal": sum(
            1 for r in rows if r["balance_before_submission_raw"] == 0),
        "zero_balance_at_proposal_and_at_freeze": sum(
            1 for r in rows if r["balance_before_submission_raw"] == 0
            and r["frozen_balance_raw"] == 0),
        "funds_at_stake_zero": sum(1 for r in rows if stake(r) == 0),
        "concentration": {
            "largest_freeze_share_of_funds_at_stake": ratio(ranked[0], res["funds_at_stake_raw"]),
            "largest_ten_share_of_funds_at_stake": ratio(sum(ranked[:10]),
                                                         res["funds_at_stake_raw"]),
            "largest_outflow_share_of_outflow": ratio(gone[0] if gone else 0,
                                                      res["outflow_raw"]),
            "largest_ten_outflows_share_of_outflow": ratio(sum(gone[:10]), res["outflow_raw"])},
        "variant_balance_before_submission": {
            "balance_before_submission_raw": before,
            "balance_before_submission_usdt": usdt(before),
            "share_left_overall": ratio(res["outflow_raw"], before),
            "balance_before_submission_of_movers_usdt": usdt(m_before),
            "share_left_among_movers": ratio(res["outflow_raw"], m_before),
            "funds_at_stake_minus_balance_before_submission_usdt": usdt(
                res["funds_at_stake_raw"] - before),
            "movers_whose_outflow_exceeds_the_balance_before_submission": len(over),
            "movers_with_zero_balance_before_submission": sum(
                1 for r in movers if r["balance_before_submission_raw"] == 0)},
        "by_window_bucket": [
            {"bucket": lab, **totals([r for r in rows if EO.bucket(r["window_s"]) == lab]),
             "frozen_balance_zero": sum(1 for r in rows if EO.bucket(r["window_s"]) == lab
                                        and r["frozen_balance_raw"] == 0)}
            for lab in EO.LABELS],
        "intervals": {
            "over_freezes": bootstrap(units_of(rows), BOOT_SEED[chain], reps),
            "over_first_freeze_blocks": bootstrap(
                units_of(rows, lambda r: first_block[r["address"]]), CLUSTER_SEED[chain], reps)},
    })
    return res


def window_identity(rows):
    """The two balances and the outflow logs of a freeze must be consistent."""
    assigned, ledger, inflow = [], [], []
    for r in rows:
        implied = (r["frozen_balance_raw"] - r["balance_before_submission_raw"]
                   + r["outflow_raw"] + r["outflow_before_submission_log_raw"]
                   + r["outflow_after_blacklist_log_raw"]
                   + r.get("destroyed_before_blacklist_log_raw", 0))
        inflow.append(implied)
        item = {"address": r["address"], "tx_id": r["tx_id"],
                "balance_before_submission_usdt": usdt(r["balance_before_submission_raw"]),
                "outflow_usdt": usdt(r["outflow_raw"]),
                "frozen_balance_usdt": usdt(r["frozen_balance_raw"]),
                "outflow_before_submission_log_usdt": usdt(
                    r["outflow_before_submission_log_raw"]),
                "destroyed_before_blacklist_log_usdt": usdt(
                    r.get("destroyed_before_blacklist_log_raw", 0)),
                "implied_inflow_usdt": usdt(implied)}
        if r["frozen_balance_raw"] < r["balance_before_submission_raw"] - r["outflow_raw"]:
            assigned.append({**item, "explained": implied >= 0})
        if implied < 0:
            ledger.append(item)
    positive = [x for x in inflow if x > 0]
    return {
        "frozen_balance_at_least_balance_before_minus_outflow": {
            "freezes": len(rows), "hold": len(rows) - len(assigned), "fail": len(assigned),
            "failures_explained_by_ledger": sum(1 for x in assigned if x["explained"]),
            "failures": assigned},
        "ledger_identity": {
            "rule": "frozen_balance - balance_before_submission + every outflow of the address "
                    "in the blocks from the submission block to the execution block + amounts "
                    "destroyed there before the AddedBlackList log = transfers received in "
                    "those blocks, which cannot be negative",
            "freezes": len(rows), "hold": len(rows) - len(ledger), "fail": len(ledger),
            "failures": ledger},
        "implied_inflow": {"freezes_with_inflow": len(positive), "usdt": usdt(sum(positive)),
                           "distribution_usdt": distribution([x / MICRO for x in positive])},
    }


def destruction_check(rows):
    """Destroyed amount against the frozen balance of the freeze the destruction belongs to."""
    out = {"freezes": len(rows), "not_destroyed": 0, "same_block": 0, "released_between": 0,
           "compared": 0, "equal": 0, "destroyed_larger": 0, "destroyed_smaller": 0,
           "failures": []}
    excess, relative, same_block_left = [], [], 0
    for r in rows:
        d = r["destruction"]
        if d is None:
            out["not_destroyed"] += 1
        elif d["relation"] != "comparable":
            out[d["relation"]] += 1
            if d["relation"] == "same_block":
                same_block_left += r["frozen_balance_raw"] != r["destroyed_in_exec_block_raw"]
        else:
            out["compared"] += 1
            diff = d["amount_raw"] - r["frozen_balance_raw"]
            out["equal" if diff == 0 else "destroyed_larger" if diff > 0
                else "destroyed_smaller"] += 1
            if diff > 0:
                excess.append(diff / MICRO)
                relative.append(diff / d["amount_raw"])
            if diff < 0:
                out["failures"].append({
                    "address": r["address"], "tx_id": r["tx_id"], "exec_block": r["exec_block"],
                    "destroy_block": d["block"], "destroyed_usdt": usdt(d["amount_raw"]),
                    "frozen_balance_usdt": usdt(r["frozen_balance_raw"])})
    out["equal_share_of_compared"] = ratio(out["equal"], out["compared"])
    out["same_block_with_a_balance_left_at_the_end_of_the_block"] = same_block_left
    out["excess_usdt"] = distribution(excess)
    out["excess_usdt_total"] = round(sum(excess), 6)
    out["excess_share_of_destroyed_amount"] = distribution(relative)
    return out


def size_counts(rows):
    first = [r for r in rows if r["first_freeze"]]
    exact = [r for r in first if r["frozen_balance_raw"] is not None]
    by = Counter(size_class(r["frozen_balance_raw"]) for r in exact)
    bounds = Counter(r["size_class_from_bounds"] for r in first
                     if r.get("size_class_from_bounds"))
    return {"first_freeze_addresses": len(first),
            "by_exactness": dict(sorted(Counter(r["exactness"] for r in first).items())),
            "size_class": {lab: by.get(lab, 0) for lab in SIZE_LABELS},
            "without_size_class": len(first) - len(exact),
            "size_class_from_bounds": {lab: bounds.get(lab, 0) for lab in SIZE_LABELS},
            "all_freezes_size_class": {lab: sum(
                1 for r in rows if r["frozen_balance_raw"] is not None
                and size_class(r["frozen_balance_raw"]) == lab) for lab in SIZE_LABELS}}


# ---------------------------------------------------------------- chains

def first_blocks(freezes):
    first = {}
    for f in freezes:
        if f["first_freeze"]:
            first[f["address"]] = f["exec_block"]
    return first


def build_eth(reps):
    status = [s for s in EO.load_status() if s["chain"] == "eth"]
    measured = {(r["address"], r["tx_id"]): r
                for r in EO.measure(status, EO.load_logs(EO.LOGS["eth"]))}
    freezes = FB.eth_freezes()
    rows, reads = eth_rows(FB.Cache(FB.ETH_CACHE), freezes, measured,
                           position_events(ETH_DESTROYED), position_events(ETH_REMOVED))
    for r in rows:
        r["size_class"], r["size_class_from_bounds"] = size_class(r["frozen_balance_raw"]), ""
    paired = [r for r in rows if r["tx_id"] != ""]
    if len(paired) != len(status):
        raise Refusal(f"eth: {len(status)} paired freezes, {len(paired)} with balances")
    blocks = {(r["exec_block"], r["exec_block_hash"]) for r in rows} | {
        (r["pre_block"], r["pre_block_hash"]) for r in paired}
    coverage = {
        "paired_freezes": len(paired), "paired_freezes_with_both_balances": len(paired),
        "first_freeze_addresses": sum(r["first_freeze"] for r in rows),
        "first_freeze_addresses_without_a_paired_proposal": len(rows) - len(paired),
        "by_exactness": {"exact_archive": len(rows)},
        "reads": {"distinct": sum(reads["by_method"].values()),
                  "by_method": dict(sorted(reads["by_method"].items())),
                  "served_identically_by": dict(sorted(reads["served_by"].items())),
                  # eth_rows refuses before either count could be other than zero
                  "answered_by_fewer_than_two_endpoints": 0, "disagreements": 0,
                  "blocks_with_number_and_hash": len(blocks),
                  "first_answer_utc": min(reads["fetched"]),
                  "last_answer_utc": max(reads["fetched"])}}
    checks = {**window_identity(paired), "destroyed_against_frozen_balance":
              destruction_check(rows)}
    return rows, coverage, checks, results(paired, "eth", first_blocks(freezes), reps)


def head_check(rows, head, events, later, later_meta):
    """Head-state balance against the reconstructed frozen balance, for addresses that no
    event up to the head read released, destroyed or froze again. A destruction after the
    event data is compared with the frozen balance instead, like the earlier ones."""
    last_add = {}
    for e in events["AddedBlackList"]:
        last_add[e["address"]] = max(last_add.get(e["address"], 0), e["block"])
    touched = defaultdict(int)
    for kind in ("DestroyedBlackFunds", "RemovedBlackList"):
        for e in events[kind]:
            touched[e["address"]] = max(touched[e["address"]], e["block"])
    after = defaultdict(list)
    for kind, evs in later.items():
        for e in evs:
            after[e["address"]].append((e["block"], kind, e["amount_raw"]))
    since = {"freezes": 0, "destroyed_first": 0, "destroyed_equal": 0, "destroyed_larger": 0,
             "destroyed_smaller": 0, "released_or_frozen_again_first": 0, "failures": []}
    out = {"event_re_read": later_meta, "exact_freezes": 0,
           "superseded_or_later_event_in_data": 0, "no_two_head_answers": 0,
           "event_after_the_event_data": since, "head_read_beyond_event_re_read": 0,
           "head_answers_differ": 0, "not_blacklisted_at_head": 0, "compared": 0, "equal": 0,
           "head_larger": 0, "head_smaller": 0, "head_smaller_and_zero": 0, "failures": [],
           "empty_history": {"compared": 0, "equal": 0}}
    excess, blocks = [], []
    for r in rows:
        if r["exactness"] != "exact_history":
            continue
        out["exact_freezes"] += 1
        a = r["address"]
        if last_add[a] != r["exec_block"] or touched[a] >= r["exec_block"]:
            out["superseded_or_later_event_in_data"] += 1
            continue
        got = [hit for hit in (head.get(u, "head", a) for u in FB.TRON_HEAD_ENDPOINTS) if hit]
        if len(got) < 2:
            out["no_two_head_answers"] += 1
            continue
        read_block = max(g["block_after"] for g in got)
        mine = sorted(e for e in after[a] if e[0] <= read_block)
        if mine:
            since["freezes"] += 1
            if mine[0][1] != "DestroyedBlackFunds":
                since["released_or_frozen_again_first"] += 1
                continue
            diff = mine[0][2] - r["frozen_balance_raw"]
            since["destroyed_first"] += 1
            since["destroyed_equal" if diff == 0 else "destroyed_larger" if diff > 0
                  else "destroyed_smaller"] += 1
            if diff < 0:
                since["failures"].append({
                    "address": a, "tx_id": r["tx_id"], "destroy_block": mine[0][0],
                    "destroyed_usdt": usdt(mine[0][2]),
                    "frozen_balance_usdt": usdt(r["frozen_balance_raw"])})
        elif read_block > later_meta["complete_through_block"]:
            out["head_read_beyond_event_re_read"] += 1
        elif len({(g["balance"], g["blacklisted"]) for g in got}) > 1:
            out["head_answers_differ"] += 1
        elif int(got[0]["blacklisted"], 16) != 1:
            out["not_blacklisted_at_head"] += 1
        else:
            out["compared"] += 1
            blocks += [g["block_before"] for g in got] + [g["block_after"] for g in got]
            diff = int(got[0]["balance"], 16) - r["frozen_balance_raw"]
            out["equal" if diff == 0 else "head_larger" if diff > 0 else "head_smaller"] += 1
            if r["history_rows"] == 0:
                out["empty_history"]["compared"] += 1
                out["empty_history"]["equal"] += diff == 0
            if diff > 0:
                excess.append(diff / MICRO)
            if diff < 0:
                out["head_smaller_and_zero"] += int(got[0]["balance"], 16) == 0
                out["failures"].append({
                    "address": a, "tx_id": r["tx_id"], "exec_block": r["exec_block"],
                    "frozen_balance_usdt": usdt(r["frozen_balance_raw"]),
                    "head_balance_usdt": usdt(int(got[0]["balance"], 16))})
    out["equal_share_of_compared"] = ratio(out["equal"], out["compared"])
    out["head_blocks"] = {"first": min(blocks), "last": max(blocks)} if blocks else None
    # the flag read with each balance must be what the last blacklist event of the address says
    last, flags = {}, {"addresses": 0, "agree": 0, "disagree": []}
    for source in (events, later):
        for kind, evs in source.items():
            for e in evs:
                last[e["address"]] = max(last.get(e["address"], (0, "")), (e["block"], kind))
    for a in sorted({r["address"] for r in rows}):
        got = [hit for hit in (head.get(u, "head", a) for u in FB.TRON_HEAD_ENDPOINTS) if hit]
        if len(got) == 2 and last[a][0] <= min(g["block_before"] for g in got):
            flags["addresses"] += 1
            listed = {int(g["blacklisted"], 16) for g in got}
            if listed == {int(last[a][1] != "RemovedBlackList")}:
                flags["agree"] += 1
            else:
                flags["disagree"].append(a)
    out["blacklist_flag_against_last_event"] = flags
    out["excess_usdt"] = distribution(excess)
    return out


def destroy_oracle(rows, at_destroy, history, events):
    """Where a complete history runs past a destruction, the balance it gives just before
    the destruction must be the amount destroyed."""
    exact = {r["address"] for r in rows if r["exactness"] == "exact_history"}
    reach = defaultdict(int)
    for h in history.values():
        for rec in parse_records(h["records"]):
            reach[h["address"]] = max(reach[h["address"]], rec["cutoff"])
    burns = defaultdict(list)
    for e in events["DestroyedBlackFunds"]:
        burns[e["address"]].append(e)
    out = {"destructions_of_exact_addresses": 0, "beyond_the_history": 0, "checked": 0,
           "equal": 0, "mismatch": 0, "failures": []}
    for d in at_destroy:
        a, ts = d["address"], int(d["destroy_ts"])
        if a not in exact:
            continue
        out["destructions_of_exact_addresses"] += 1
        if reach[a] < ts:
            out["beyond_the_history"] += 1
            continue
        prior = sum(e["amount_raw"] for e in burns[a] if e["ts"] < ts)
        amount = sum(e["amount_raw"] for e in burns[a] if e["ts"] == ts)
        out["checked"] += 1
        # transfers of the destruction's own second may fall on either side of it
        if amount in (int(d["net_before_raw"]) - prior, int(d["net_through_raw"]) - prior):
            out["equal"] += 1
        else:
            out["mismatch"] += 1
            out["failures"].append({
                "address": a, "destroy_block": int(d["destroy_block"]),
                "destroyed_usdt": usdt(amount),
                "history_balance_before_usdt": usdt(int(d["net_before_raw"]) - prior)})
    return out


def later_levels(rows, head, events, later, later_meta, exact=True):
    """The later on-chain level of each exact freeze (or, with exact=False, of each freeze
    without an exact balance), one at most: the first destruction that belongs to it, in the
    event file or after it, else the head balance of an address still blacklisted with no
    event since. Same selection as destruction_check and head_check, kept per freeze.
    `certain_block` is the last block whose transfers certainly precede the level; those up
    to `level_block` may fall on either side of it."""
    last_add = {}
    for e in events["AddedBlackList"]:
        last_add[e["address"]] = max(last_add.get(e["address"], 0), e["block"])
    touched = defaultdict(int)
    for kind in ("DestroyedBlackFunds", "RemovedBlackList"):
        for e in events[kind]:
            touched[e["address"]] = max(touched[e["address"]], e["block"])
    after = defaultdict(list)
    for kind, evs in later.items():
        for e in evs:
            after[e["address"]].append((e["block"], kind, e["amount_raw"], e["ts"]))
    out = []
    for r in rows:
        if (r["exactness"] == "exact_history") != exact:
            continue
        a, d, level = r["address"], r["destruction"], None
        if d is not None and d["relation"] == "comparable":
            level = ("destruction", d["amount_raw"], d["block"], d["block"] - 1, d["ts"])
        elif last_add[a] == r["exec_block"] and touched[a] < r["exec_block"]:
            got = [hit for hit in (head.get(u, "head", a) for u in FB.TRON_HEAD_ENDPOINTS)
                   if hit]
            if len(got) == 2:
                read_block = max(g["block_after"] for g in got)
                mine = sorted(e for e in after[a] if e[0] <= read_block)
                if mine and mine[0][1] == "DestroyedBlackFunds":
                    level = ("destruction_after_event_file", mine[0][2], mine[0][0],
                             mine[0][0] - 1, mine[0][3])
                elif (not mine and read_block <= later_meta["complete_through_block"]
                      and len({(g["balance"], g["blacklisted"]) for g in got}) == 1
                      and int(got[0]["blacklisted"], 16) == 1):
                    # the listing is read to ten minutes past the head read and cut by block
                    read_at = max(calendar.timegm(time.strptime(
                        g["fetched_utc"], "%Y-%m-%dT%H:%M:%SZ")) for g in got)
                    level = ("head", int(got[0]["balance"], 16), read_block,
                             min(g["block_before"] for g in got), read_at + 600)
        if level is not None:
            out.append({"address": a, "tx_id": r["tx_id"], "exec_block": r["exec_block"],
                        "exec_ts": r["exec_ts"], "frozen_balance_raw": r["frozen_balance_raw"],
                        **dict(zip(("kind", "level_raw", "level_block", "certain_block",
                                    "level_ts"), level))})
    return out


def inflow_targets(tables=None):
    """Exact freezes whose later level is above the frozen balance: what arrived in between?"""
    t = tables or tron_tables()
    return [x for x in later_levels(t["rows"], t["head"], t["events"], t["later"],
                                    t["later_meta"]) if x["level_raw"] > x["frozen_balance_raw"]]


def backward_targets(tables=None):
    """Freezes without an exact balance that have a later level to count back from."""
    t = tables or tron_tables()
    return later_levels(t["rows"], t["head"], t["events"], t["later"], t["later_meta"],
                        exact=False)


def listing_window(target, status):
    """Why the listing window of a target cannot be used, or nothing."""
    s = status.get((target["address"], target["tx_id"]))
    if s is None:
        return "no listing window"
    if s["complete"] != "1":
        return "listing window incomplete"
    if (int(s["from_ts"]), int(s["to_ts"]), int(s["level_block"])) != (
            target["exec_ts"] + 1, target["level_ts"], target["level_block"]):
        return "listing window is not the tested interval"
    return ""


def backward_balances(targets, rows, transfers, status):
    """Later level less the transfers received since the freeze, for freezes without an exact
    balance. Reported next to the published classes, which it does not change."""
    by = defaultdict(list)
    for x in transfers:
        by[(x["address"], x["tx_id"])].append((int(x["block"]), int(x["value_raw"])))
    st = {(s["address"], s["tx_id"]): s for s in status}
    row = {(r["address"], r["tx_id"], r["exec_block"]): r for r in rows}
    out = {"rule": "later level - incoming transfers after the execution block and up to the "
                   "level = balance at the end of the execution block, since a blacklisted "
                   "address cannot send. One listing, no second source; the same listing "
                   "closes the identity of checks.tron.inflows_after_the_freeze",
           "status": "not applied: exactness classes, size classes and results are unchanged",
           "freezes_without_an_exact_balance": sum(
               1 for r in rows if r["exactness"] != "exact_history"),
           "with_a_later_level": len(targets), "by_kind": {}, "resolved": 0,
           "not_resolved": {}, "negative": [], "within_the_published_bounds": 0,
           "outside_the_published_bounds": [], "resolved_usdt": 0, "values": []}
    reasons = Counter()
    for t in targets:
        key = (t["address"], t["tx_id"])
        why = listing_window(t, st)
        sure = sum(v for b, v in by[key] if b <= t["certain_block"])
        if not why and any(b > t["certain_block"] for b, _ in by[key]):
            why = "an inflow in the block of the level"
        if not why and int(st[key]["transfers"]) != len(by[key]):
            raise Refusal(f"tron {key[0]}: status and inflow file disagree")
        if why:
            reasons[why] += 1
            continue
        value, r = t["level_raw"] - sure, row[key + (t["exec_block"],)]
        item = {"address": t["address"], "tx_id": t["tx_id"], "exec_block": t["exec_block"],
                "exec_ts": t["exec_ts"], "kind": t["kind"], "later_level_raw": t["level_raw"],
                "inflows_since_raw": sure, "balance_raw": value,
                "published_class": r["exactness"], "lower_bound_raw": r["lower_bound_raw"],
                "upper_bound_raw": r["upper_bound_raw"], "mover": r.get("mover"),
                "outflow_raw": r.get("outflow_raw"), "first_freeze": r["first_freeze"]}
        if value < 0:
            out["negative"].append(item)
            continue
        if not ((r["lower_bound_raw"] or 0) <= value
                and (r["upper_bound_raw"] is None or value <= r["upper_bound_raw"])):
            out["outside_the_published_bounds"].append(item)
            continue
        out["within_the_published_bounds"] += 1
        out["by_kind"][t["kind"]] = out["by_kind"].get(t["kind"], 0) + 1
        out["resolved"] += 1
        out["values"].append(item)
    out["not_resolved"] = dict(sorted(reasons.items()))
    out["resolved_usdt"] = usdt(sum(v["balance_raw"] for v in out["values"]))
    return out


def inflow_identity(target, transfers):
    """Frozen balance + transfers received after the freeze = later level, in base units.

    `transfers` are (block, value) pairs. Returns the verdict and the shortfall, the part of
    the later level that neither the frozen balance nor a listed inflow accounts for. An
    inflow in the block of the level itself may precede the level or follow it, so the
    identity also holds when some of those close the gap exactly."""
    sure = sum(v for b, v in transfers if b <= target["certain_block"])
    edge = [v for b, v in transfers if target["certain_block"] < b <= target["level_block"]]
    gap = target["level_raw"] - target["frozen_balance_raw"] - sure
    if gap == 0:
        return "holds", 0
    sums = {0}
    for v in edge[:16]:
        sums |= {s + v for s in sums}
    if gap in sums or gap == sum(edge):
        return "holds_with_level_block", 0
    return "fails", gap


def later_inflow_check(targets, transfers, status, others=()):
    """The identity for every target, from the listing's incoming transfers. `others` are
    freezes whose inflows the file also holds, for backward_balances."""
    by = defaultdict(list)
    known = {(t["address"], t["tx_id"]) for t in targets}
    spare = {(t["address"], t["tx_id"]) for t in others}
    for x in transfers:
        by[(x["address"], x["tx_id"])].append((int(x["block"]), int(x["value_raw"])))
    if set(by) - known - spare:
        raise Refusal("the inflow file holds transfers of a freeze that is not tested")
    st = {(s["address"], s["tx_id"]): s for s in status}
    out = {"rule": "frozen balance + incoming transfers after the execution block and up to "
                   "the later level = later level, in base units; a blacklisted address "
                   "cannot send and a destruction resets the balance to zero",
           "listing": FB.TRONSCAN + ", direction = 2 (incoming), keyless",
           "freezes_with_a_higher_later_level": len(targets),
           "by_kind": {}, "tested": 0, "holds": 0, "holds_counting_inflows_of_the_level_block": 0,
           "fails": 0, "failures": [], "not_testable": 0, "not_testable_reasons": {},
           "requests": 0, "listing_rows_not_transfers": 0, "transfers": 0, "inflow_usdt": 0}
    reasons, total = Counter(), 0
    for t in targets:
        key = (t["address"], t["tx_id"])
        kind = out["by_kind"].setdefault(t["kind"], {"freezes": 0, "holds": 0, "fails": 0,
                                                     "not_testable": 0})
        kind["freezes"] += 1
        s, why = st.get(key), listing_window(t, st)
        if why:
            reasons[why] += 1
            kind["not_testable"] += 1
            continue
        if int(s["transfers"]) != len(by[key]):
            raise Refusal(f"tron {key[0]}: status reports {s['transfers']} later inflows, "
                          f"file holds {len(by[key])}")
        verdict, shortfall = inflow_identity(t, by[key])
        out["tested"] += 1
        out["requests"] += int(s["requests"])
        out["listing_rows_not_transfers"] += int(s["rows_not_transfers"])
        out["transfers"] += len(by[key])
        total += sum(v for _, v in by[key])
        if verdict == "fails":
            out["fails"] += 1
            kind["fails"] += 1
            out["failures"].append({
                "address": t["address"], "tx_id": t["tx_id"], "kind": t["kind"],
                "frozen_balance_raw": t["frozen_balance_raw"], "later_level_raw": t["level_raw"],
                "inflows_raw": sum(v for _, v in by[key]), "shortfall_raw": shortfall,
                "shortfall_usdt": usdt(shortfall)})
        else:
            out["holds"] += 1
            kind["holds"] += 1
            out["holds_counting_inflows_of_the_level_block"] += verdict != "holds"
    out["not_testable"] = sum(reasons.values())
    out["not_testable_reasons"] = dict(sorted(reasons.items()))
    out["inflow_usdt"] = usdt(total)
    out["shortfall_usdt"] = usdt(sum(f["shortfall_raw"] for f in out["failures"]))
    return out


def stratum(n):
    return next(label for label, top in STRATA if top is None or n <= top)


def completeness_targets(tables=None, failures=None, levels=None):
    """Freezes whose address history is compared with the second listing up to the freeze:
    a seeded sample of exact addresses by history length (the address's earliest exact
    freeze), every exact 2025 freeze of at least LARGE_RAW, every exact 2025 freeze that no
    later level tests, and every freeze the inflow identity fails for. The sample order is
    the sha256 of seed and address, so it does not depend on a random number generator."""
    t = tables or tron_tables()
    exact = sorted((r for r in t["rows"] if r["exactness"] == "exact_history"),
                   key=lambda r: (r["exec_block"], r["address"]))
    if levels is None:
        levels = later_levels(t["rows"], t["head"], t["events"], t["later"], t["later_meta"])
    tested = {(x["address"], x["tx_id"]) for x in levels}
    if failures is None:
        failures = [(f["address"], f["tx_id"]) for f in later_inflow_check(
            inflow_targets(t), EO.read_csv(FB.LATER_INFLOWS),
            EO.read_csv(FB.LATER_STATUS), backward_targets(t))["failures"]]
    first, picked = {}, defaultdict(list)
    for r in exact:
        first.setdefault(r["address"], r)
    for label, _ in STRATA:
        pool = sorted((a for a, r in first.items() if stratum(r["history_rows"]) == label),
                      key=lambda a: hashlib.sha256(f"{SAMPLE_SEED}:{a}".encode()).hexdigest())
        for a in pool[:SAMPLE_PER_STRATUM]:
            picked[(a, first[a]["tx_id"])].append("sample")
    for r in exact:
        if time.gmtime(r["exec_ts"]).tm_year == LARGE_YEAR:
            if r["frozen_balance_raw"] >= LARGE_RAW:
                picked[(r["address"], r["tx_id"])].append("large_2025")
            if (r["address"], r["tx_id"]) not in tested:
                picked[(r["address"], r["tx_id"])].append("no_later_level_2025")
    for key in failures:
        picked[tuple(key)].append("inflow_identity_fails")
    by = {(r["address"], r["tx_id"]): r for r in exact}
    return [{"address": a, "tx_id": tx, "exec_ts": by[(a, tx)]["exec_ts"],
             "exec_block": by[(a, tx)]["exec_block"], "reason": "+".join(why),
             "stratum": stratum(by[(a, tx)]["history_rows"])}
            for (a, tx), why in sorted(picked.items())]


def completeness_check(targets, compared, differences, history, failures):
    """Local histories against the second listing, transfer by transfer up to the freeze."""
    got = {(c["address"], c["tx_id"]): c for c in compared}
    if set(got) != {(t["address"], t["tx_id"]) for t in targets}:
        raise Refusal("the history comparison does not cover exactly the freezes selected "
                      "for it; rerun scripts/fetch_balances_at_freeze.py --tronscan")
    listed = Counter((d["address"], d["tx_id"], d["only_in"]) for d in differences)

    def tally(sub):
        done = [got[(t["address"], t["tx_id"])] for t in sub]
        done = [c for c in done if c["complete"] == "1"]
        same = [c for c in done if c["only_local"] == "0" and c["only_listing"] == "0"]
        return {"freezes": len(sub), "compared": len(done), "identical": len(same),
                "differing": len(done) - len(same),
                "transfers_matched": sum(int(c["matched"]) for c in done),
                "only_in_local_history": sum(int(c["only_local"]) for c in done),
                "only_in_listing": sum(int(c["only_listing"]) for c in done),
                "net_flow_equal": sum(1 for c in done
                                      if c["local_net_raw"] == c["listing_net_raw"])}
    out = {"listing": FB.TRONSCAN + ", direction = 0 (both), keyless",
           "rule": "every USDT transfer of the address up to the end of the execution block, "
                   "as a multiset of (transaction, sender, recipient, value)",
           "sample": {"seed": SAMPLE_SEED, "per_stratum": SAMPLE_PER_STRATUM,
                      "strata_by_history_rows": [label for label, _ in STRATA],
                      "large": f"every exact {LARGE_YEAR} freeze of at least "
                               f"{LARGE_RAW // MICRO:,} USDT",
                      "untested": f"every exact {LARGE_YEAR} freeze without a later level"},
           "all": tally(targets), "by_reason": {}, "sample_by_stratum": {}, "differing": [],
           "local_side_equals_history_table": 0, "requests": 0, "listing_rows_not_transfers": 0}
    for why in ("sample", "large_2025", "no_later_level_2025", "inflow_identity_fails"):
        out["by_reason"][why] = tally([t for t in targets if why in t["reason"].split("+")])
    for label, _ in STRATA:
        out["sample_by_stratum"][label] = tally(
            [t for t in targets if "sample" in t["reason"].split("+") and t["stratum"] == label])
    for t in targets:
        key = (t["address"], t["tx_id"])
        c = got[key]
        if c["complete"] != "1":
            continue
        if (int(c["only_local"]), int(c["only_listing"])) != (
                listed[key + ("local",)], listed[key + ("listing",)]):
            raise Refusal(f"tron {key[0]}: the difference file does not hold the transfers "
                          "the comparison counts")
        out["requests"] += int(c["requests"])
        out["listing_rows_not_transfers"] += int(c["listing_rows_not_transfers"])
        h = history[(t["address"], t["tx_id"], t["exec_block"])]
        out["local_side_equals_history_table"] += (
            int(c["local_net_raw"]) == int(h["net_through_exec_raw"]))
        if c["only_local"] != "0" or c["only_listing"] != "0":
            out["differing"].append({
                "address": t["address"], "tx_id": t["tx_id"], "reason": t["reason"],
                "only_in_local_history": int(c["only_local"]),
                "only_in_listing": int(c["only_listing"]),
                "listing_net_minus_local_net_usdt": usdt(
                    int(c["listing_net_raw"]) - int(c["local_net_raw"]))})
    # where the identity fails: is the missing inflow in the listing before the freeze?
    out["incoming_before_the_freeze_where_the_identity_fails"] = [
        {"address": a, "tx_id": tx, "local_n": int(got[(a, tx)]["local_in_n"]),
         "listing_n": int(got[(a, tx)]["listing_in_n"]),
         "local_usdt": usdt(int(got[(a, tx)]["local_in_raw"])),
         "listing_usdt": usdt(int(got[(a, tx)]["listing_in_raw"])),
         "listing_minus_local_usdt": usdt(int(got[(a, tx)]["listing_in_raw"])
                                          - int(got[(a, tx)]["local_in_raw"]))}
        for a, tx in failures if got[(a, tx)]["complete"] == "1"]
    return out


def cohort_verification(exact, level, transfers, windows, compared):
    """How each exact cohort address is verified, one way each: its balance equals a later
    on-chain level; or reaches it exactly with the listed inflows; or, with no later level,
    its history equals the second listing transfer by transfer. Refuses unless that covers
    the cohort."""
    by = defaultdict(list)
    for x in transfers:
        by[(x["address"], x["tx_id"])].append((int(x["block"]), int(x["value_raw"])))
    st = {(s["address"], s["tx_id"]): s for s in windows}
    same = {(c["address"], c["tx_id"]) for c in compared if c["complete"] == "1"
            and c["only_local"] == "0" and c["only_listing"] == "0"}
    out = {"addresses": len(exact), "equal_a_later_level": 0,
           "reach_it_with_listed_inflows": 0, "compared_transfer_by_transfer": 0}
    for r in exact:
        key = (r["address"], r["tx_id"])
        x = level.get(key)
        if x is None:
            out["compared_transfer_by_transfer"] += key in same
        elif x["level_raw"] == r["frozen_balance_raw"]:
            out["equal_a_later_level"] += 1
        elif x["level_raw"] > r["frozen_balance_raw"] and not listing_window(x, st):
            out["reach_it_with_listed_inflows"] += inflow_identity(x, by[key])[0] != "fails"
    verified = sum(out.values()) - len(exact)
    if verified != len(exact):
        raise Refusal(f"{len(exact)} exact cohort addresses, but {verified} verified by a "
                      "later level, by listed inflows or by a history comparison")
    return out


def external_total_candidates(rows, events, levels, transfers, counted_back, windows, compared,
                              year=LARGE_YEAR):
    """Figures of one year's cohort that an outside total for that year can be set against:
    what arrived after the freeze, other measures of the same addresses, and the addresses
    without an exact balance. Description only; nothing here says how an outside figure
    was made."""
    first = {}
    for e in sorted(events["AddedBlackList"], key=lambda e: e["block"]):
        if time.gmtime(e["ts"]).tm_year == year:
            first.setdefault(e["address"], e["block"])
    cohort = [r for r in rows if first.get(r["address"]) == r["exec_block"]]
    exact = [r for r in cohort if r["exactness"] == "exact_history"]
    level = {(x["address"], x["tx_id"]): x for x in levels}
    by = defaultdict(list)
    for x in transfers:
        by[(x["address"], x["tx_id"])].append((int(x["ts"]), int(x["value_raw"])))
    cuts = {
        "received_by_the_end_of_the_utc_day": lambda r: (r["exec_ts"] // 86400 + 1) * 86400 - 1,
        "received_within_24_hours": lambda r: r["exec_ts"] + 86400,
        "received_up_to_the_later_level": lambda r: float("inf")}

    def end_of_block(r):
        return r["frozen_balance_raw"] - r["destroyed_in_exec_block_raw"]

    def destroyed_else_end_of_block(r):
        x = level.get((r["address"], r["tx_id"]))
        return x["level_raw"] if x and x["kind"] != "head" else end_of_block(r)
    measures = {
        "balance_before_submission": lambda r: r["balance_before_submission_raw"],
        "funds_at_stake": stake,
        "destroyed_amount_where_later_destroyed_else_end_of_block": destroyed_else_end_of_block}

    def block(sub):
        return {"addresses": len(sub),
                "balance_at_the_end_of_the_freezing_block_usdt": usdt(
                    sum(end_of_block(r) for r in sub)),
                **{name + "_usdt": usdt(sum(
                    v for r in sub for t, v in by[(r["address"], r["tx_id"])] if t <= cut(r)))
                    for name, cut in cuts.items()}}
    months = list(enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
                             "Oct", "Nov", "Dec"), 1))
    not_exact = [r for r in cohort if r["exactness"] != "exact_history"]
    back = {(v["address"], v["tx_id"]): v for v in counted_back["values"]}
    resolved = [back[(r["address"], r["tx_id"])] for r in not_exact
                if (r["address"], r["tx_id"]) in back]
    return {
        "status": "description, not explanation: the figures say what could differ between "
                  "the balance at the end of the freezing block and a total measured otherwise; "
                  "they do not establish how any outside total was measured",
        "cohort": f"addresses by their first AddedBlackList event of {year} (UTC)",
        "cohort_addresses": len(cohort),
        "received_after_the_freeze": {
            "rule": "incoming transfers of data/tron_later_inflows.csv after the freezing "
                    "block and up to the cut-off or the later level, whichever is earlier",
            "addresses_with_a_later_level": sum(
                1 for r in exact if (r["address"], r["tx_id"]) in level),
            "addresses_without_a_later_level_no_transfers_read": sum(
                1 for r in exact if (r["address"], r["tx_id"]) not in level),
            "exact_cohort": block(exact),
            "by_month": {name: block([r for r in exact
                                      if time.gmtime(r["exec_ts"]).tm_mon == m])
                         for m, name in months}},
        "other_measures_of_the_exact_cohort": {
            name + "_usdt": usdt(sum(f(r) for r in exact)) for name, f in measures.items()},
        "other_measures_by_month": {
            name: {k + "_usdt": usdt(sum(f(r) for r in exact
                                         if time.gmtime(r["exec_ts"]).tm_mon == m))
                   for k, f in measures.items()} for m, name in months},
        "addresses_without_an_exact_balance": {
            "addresses": len(not_exact), "counted_back_from_a_later_level": len(resolved),
            "counted_back_usdt": usdt(sum(v["balance_raw"] for v in resolved)),
            "counted_back": [{"address": v["address"], "exec_ts": v["exec_ts"],
                              "later_level": v["kind"], "balance_usdt": usdt(v["balance_raw"])}
                             for v in resolved],
            "not_resolved": [{"address": r["address"], "exec_ts": r["exec_ts"],
                              "class": r["exactness"],
                              "lower_bound_usdt": None if r["lower_bound_raw"] is None
                              else usdt(r["lower_bound_raw"]),
                              "upper_bound_usdt": None if r["upper_bound_raw"] is None
                              else usdt(r["upper_bound_raw"])}
                             for r in not_exact if (r["address"], r["tx_id"]) not in back]},
        "exact_cohort_verification": cohort_verification(exact, level, transfers, windows,
                                                         compared),
    }


def tron_tables():
    """Per-freeze Tron rows and the evidence their balances are checked against."""
    status = [s for s in EO.load_status() if s["chain"] == "tron"]
    measured = {(r["address"], r["tx_id"]): r
                for r in EO.measure(status, EO.load_logs(EO.LOGS["tron"]))}
    freezes = FB.tron_freezes()
    events = FB.tron_events()
    history = {(h["address"], h["tx_id"], int(h["exec_block"])): h
               for h in EO.read_csv(FB.TRON_HISTORY)}
    tx_index = {(int(r["block"]), r["tx_hash"]): int(r["transaction_index"])
                for r in EO.read_csv(TRON_TX_INDEX)}
    rows = tron_rows(freezes, history, measured, events, tx_index)
    for r in rows:
        exact = r["frozen_balance_raw"] is not None
        r["size_class"] = size_class(r["frozen_balance_raw"]) if exact else ""
        r["size_class_from_bounds"] = bounds_class(r["lower_bound_raw"], r["upper_bound_raw"])
    return {"status": status, "freezes": freezes, "events": events, "history": history,
            "rows": rows, "head": FB.Cache(FB.TRON_HEAD), "later": FB.tron_events(FB.TRON_LATER),
            "later_meta": json.loads(FB.TRON_LATER_META.read_text())}


def build_tron(reps):
    t = tron_tables()
    status, freezes, events, history, rows = (
        t[k] for k in ("status", "freezes", "events", "history", "rows"))
    paired = [r for r in rows if r["tx_id"] != ""]
    if len(paired) != len(status):
        raise Refusal(f"tron: {len(status)} paired freezes, {len(paired)} in the history table")
    exact = [r for r in paired if r["exactness"] == "exact_history"]
    not_exact = [r for r in rows if r["exactness"] != "exact_history"]
    meta = json.loads(FB.TRON_META.read_text())

    def kinds(sub):
        return dict(sorted(Counter(
            (" and ".join(filter(None, [
                "lower: " + r["lower_bound_source"] if (r["lower_bound_raw"] or 0) > 0 else "",
                "upper: " + r["upper_bound_source"] if r["upper_bound_raw"] is not None else ""]))
             ) for r in sub if r["exactness"] == "bounded").items()))

    def cover(sub):
        got = [r for r in sub if r["exactness"] == "exact_history"]
        return {"freezes": len(sub), "exact": len(got), "exact_share": ratio(len(got), len(sub)),
                "outflow_usdt": usdt(sum(r["outflow_raw"] for r in sub)),
                "outflow_of_exact_usdt": usdt(sum(r["outflow_raw"] for r in got)),
                "outflow_share_of_exact": ratio(sum(r["outflow_raw"] for r in got),
                                                sum(r["outflow_raw"] for r in sub))}
    reasons = Counter(x for r in rows for x in r["reasons"])
    coverage = {
        "paired_freezes": len(paired),
        "by_exactness": dict(sorted(Counter(r["exactness"] for r in paired).items())),
        "first_freeze_addresses": sum(r["first_freeze"] for r in rows),
        "first_freeze_addresses_without_a_paired_proposal": len(rows) - len(paired),
        "first_freeze_by_exactness": dict(sorted(Counter(
            r["exactness"] for r in rows if r["first_freeze"]).items())),
        "unpaired_first_freeze_by_exactness": dict(sorted(Counter(
            r["exactness"] for r in rows if r["tx_id"] == "").items())),
        "history_flags_of_paired_freezes": dict(sorted(Counter(
            r["history_flags"] for r in paired).items())),
        "complete_by_flags_but_not_exact": dict(sorted(reasons.items())),
        "bounded_by_kind": kinds(rows),
        "exact_with_an_empty_history": sum(1 for r in exact if r["history_rows"] == 0),
        "exact_coverage": {"all": cover(paired), "movers": cover([r for r in paired if r["mover"]]),
                           "non_movers": cover([r for r in paired if not r["mover"]]),
                           "by_window_bucket": [
                               {"bucket": lab, **cover([r for r in paired
                                                        if EO.bucket(r["window_s"]) == lab])}
                               for lab in EO.LABELS]},
        "history_stores": meta,
    }
    matched = [r for r in paired if r["history_outflow_matches_logs"] is not None]
    bad_bounds = [r for r in not_exact if r["lower_bound_raw"] is not None
                  and r["upper_bound_raw"] is not None
                  and r["lower_bound_raw"] > r["upper_bound_raw"]]
    checks = {
        "history_outflows_equal_exact_logs": {
            "rule": "outflows of the history between the two boundary block timestamps, both "
                    "included, against every exact outflow log of the freeze's block range",
            "freezes": len(matched),
            "equal": sum(r["history_outflow_matches_logs"] for r in matched),
            "differ": sum(1 - r["history_outflow_matches_logs"] for r in matched),
            "differing": [{"address": r["address"], "tx_id": r["tx_id"]} for r in matched
                          if not r["history_outflow_matches_logs"]]},
        "non_negative_reconstruction": {
            "complete_by_flags": sum(1 for r in rows if r["history_flags"] == "complete"),
            "negative_before_the_freeze": reasons[NEGATIVE],
            "addresses": sorted({r["address"] for r in rows if any(
                "negative" in x for x in r["reasons"])})},
        **window_identity(exact),
        "destroyed_against_frozen_balance": destruction_check(
            [r for r in rows if r["exactness"] == "exact_history"]),
        "history_balance_at_destruction": destroy_oracle(
            rows, EO.read_csv(FB.TRON_DESTROY), history, events),
        "head_state": head_check(rows, t["head"], events, t["later"], t["later_meta"]),
        "bounds_consistent": {"freezes_with_both_bounds": sum(
            1 for r in not_exact if r["lower_bound_raw"] is not None
            and r["upper_bound_raw"] is not None), "lower_above_upper": len(bad_bounds),
            "lower_equals_upper": sum(1 for r in not_exact if r["lower_bound_raw"] is not None
                                      and r["lower_bound_raw"] == r["upper_bound_raw"]),
            "failures": [{"address": r["address"], "tx_id": r["tx_id"]} for r in bad_bounds]},
    }
    d, h = checks["destroyed_against_frozen_balance"], checks["head_state"]
    s = h["event_after_the_event_data"]
    equal = d["equal"] + s["destroyed_equal"] + h["equal"]
    larger = d["destroyed_larger"] + s["destroyed_larger"] + h["head_larger"]
    smaller = d["destroyed_smaller"] + s["destroyed_smaller"] + h["head_smaller"]
    checks["later_level_against_exact_balance"] = {
        "rule": "each exact freeze at most once: the first destruction that belongs to it, in "
                "the event data or after it, else the head balance of an address still "
                "blacklisted with no event since. A blacklisted address cannot send, so the "
                "later level cannot be below the frozen balance",
        "exact_freezes": d["freezes"],
        "tested": equal + larger + smaller, "equal": equal, "later_level_larger": larger,
        "later_level_smaller": smaller,
        "equal_share_of_exact_freezes": ratio(equal, d["freezes"]),
        "not_tested": d["freezes"] - equal - larger - smaller}
    levels = later_levels(rows, t["head"], events, t["later"], t["later_meta"])
    if (len(levels), sum(1 for x in levels if x["level_raw"] > x["frozen_balance_raw"])) != (
            equal + larger + smaller, larger):
        raise Refusal("the per-freeze later levels are not those of the level checks")
    targets = [x for x in levels if x["level_raw"] > x["frozen_balance_raw"]]
    back = later_levels(rows, t["head"], events, t["later"], t["later_meta"], exact=False)
    inflows, windows = EO.read_csv(FB.LATER_INFLOWS), EO.read_csv(FB.LATER_STATUS)
    checks["inflows_after_the_freeze"] = later_inflow_check(targets, inflows, windows, back)
    counted_back = backward_balances(back, rows, inflows, windows)
    checks["balance_counted_back_from_a_later_level"] = counted_back
    compared = EO.read_csv(FB.COMPLETENESS)
    checks["external_total_candidates"] = external_total_candidates(
        rows, events, levels, inflows, counted_back, windows, compared)
    failed = [(f["address"], f["tx_id"]) for f in checks["inflows_after_the_freeze"]["failures"]]
    checks["history_against_second_listing"] = completeness_check(
        completeness_targets(t, failed, levels), compared,
        EO.read_csv(FB.DIFFERENCES), history, failed)
    res = results(exact, "tron", first_blocks(freezes), reps)
    # Every paired freeze, with a non-exact frozen balance set to its lower bound or to zero:
    # the true funds at stake are at least this, so the true overall share is at most this.
    floor = sum(r["outflow_raw"] + (r["frozen_balance_raw"] if r["frozen_balance_raw"] is not None
                                    else r["lower_bound_raw"] or 0) for r in paired)
    out_all = sum(r["outflow_raw"] for r in paired)
    res["all_paired_freezes_bound"] = {
        "freezes": len(paired), "outflow_usdt": usdt(out_all),
        "funds_at_stake_at_least_usdt": usdt(floor),
        "share_left_overall_at_most": ratio(out_all, floor),
        "note": "a freeze without an exact frozen balance enters with its lower bound, or zero; "
                "no upper bound exists for all of them, so no lower limit of the share is given"}
    # What the results would be with the balances counted back from a later level: not applied.
    more = [{"outflow_raw": v["outflow_raw"], "frozen_balance_raw": v["balance_raw"],
             "mover": v["mover"]} for v in counted_back["values"] if v["tx_id"] != ""]
    sizes = Counter(size_class(v["balance_raw"]) for v in counted_back["values"]
                    if v["first_freeze"])
    res["if_balances_counted_back_were_used"] = {
        "status": counted_back["status"], "freezes_added": len(more),
        **{k: v for k, v in totals(exact + more).items() if not k.endswith("_raw")},
        "first_freeze_size_classes_added": {lab: sizes.get(lab, 0) for lab in SIZE_LABELS}}
    return rows, coverage, checks, res


# ---------------------------------------------------------------- output

ETH_FIELDS = ["address", "tx_id", "first_freeze", "submit_block", "exec_block", "exec_ts",
              "window_s",
              "pre_block", "pre_block_hash", "exec_block_hash", "balance_before_submission_raw",
              "balance_exec_block_raw", "destroyed_in_exec_block_raw", "frozen_balance_raw",
              "outflow_raw", "mover", "funds_at_stake_raw", "share_left", "exactness",
              "size_class"]
TRON_FIELDS = ["address", "tx_id", "first_freeze", "submit_block", "exec_block", "submit_ts",
               "exec_ts", "window_s", "exactness", "history_flags",
               "balance_before_submission_raw", "destroyed_in_exec_block_raw",
               "frozen_balance_raw", "lower_bound_raw", "lower_bound_source", "upper_bound_raw",
               "upper_bound_source", "outflow_raw", "mover", "funds_at_stake_raw", "share_left",
               "size_class", "size_class_from_bounds"]


def csv_rows(rows, fields):
    out = []
    for r in sorted(rows, key=lambda r: (r["pos"], r["address"], r["tx_id"])):
        row = dict(r)
        paired = r.get("outflow_raw") is not None
        if paired and r["frozen_balance_raw"] is not None:
            row["funds_at_stake_raw"] = stake(r)
            row["share_left"] = f"{r['outflow_raw'] / stake(r):.6f}" if stake(r) else ""
        out.append({k: "" if row.get(k) is None else row[k] for k in fields})
    return out


def write_csv(path, rows, fields):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(csv_rows(rows, fields))


INPUTS = [EO.STATUS, EO.LOGS["eth"], EO.LOGS["tron"], FB.ETH_ADDED, ETH_DESTROYED, ETH_REMOVED,
          FB.TRON_EVENTS, TRON_TX_INDEX, FB.ETH_CACHE, FB.TRON_HISTORY, FB.TRON_DESTROY,
          FB.TRON_META, FB.TRON_HEAD, FB.TRON_LATER, FB.TRON_LATER_META, FB.LATER_INFLOWS,
          FB.LATER_STATUS, FB.COMPLETENESS, FB.DIFFERENCES]
# What was and was not tried for a read at a past Tron block; the probes are not repeated here.
HISTORICAL_READ = (
    "On Tron no historical read was obtained through the documented interface and the tested "
    "endpoints: the probes are those of `results/authority_pinned_reads.json` "
    "(`.tron.historical_read_probe_summary`), which asked for a contract counter at past "
    "blocks. No balance read at a past block was attempted for this artefact; it reads Tron "
    "balances at the head only.")


LIMITS = [
    "Ethereum balances are state reads at two blocks. They do not order events inside a block: "
    "a transfer received in the execution block after the AddedBlackList log is part of the "
    "frozen balance, and one received in the submission block is part of the window's inflow.",
    "The two Ethereum endpoints are different operators; that their upstream nodes are "
    "independent was not established.",
    "A Tron frozen balance is exact only as far as the address history is complete. The "
    "outflow side is checked against the exact logs and the level against later destructions "
    "and head state. Where the later level is higher, a transfer received before the freeze "
    "and missing from the history would look like a later inflow; that is ruled out only as "
    "far as the second listing's transfers after the freeze account for the whole difference "
    "(checks.tron.inflows_after_the_freeze). Exact freezes without a later level are tested "
    "by neither, and histories are compared with the second listing on a sample "
    "(checks.tron.history_against_second_listing), not on every address.",
    "The second listing is one more provider of the same chain data, read without a key. A "
    "page of it can be short without being the last, so a window is read until an empty page; "
    "an empty page that is not the end would go unnoticed, except that the inflow identity "
    "then fails.",
    "A balance counted back from a later level rests on that one listing and is reported, not "
    "used: the published classes, size classes and results do not include it.",
    "Tron results cover the freezes with an exact balance only. The others are not a random "
    "subset: nearly all are addresses whose history was cut off at the page cap of the fetch, "
    "the most active addresses (coverage.tron.history_flags_of_paired_freezes).",
    "A destroyed amount bounds the frozen balance from above, not from below: an address can "
    "still receive after it is blacklisted.",
    "The overall share is a ratio of sums in which a few large freezes weigh heavily "
    "(results.<chain>.concentration); the bootstrap intervals describe that sensitivity and "
    "are not forecast intervals.",
    "Head-state Tron balances are read at the chain head, not at a pinned block, and test the "
    "reconstruction only for addresses still blacklisted there.",
]


REPRODUCTION = [
    "`python3 scripts/balance_at_freeze.py` is offline and deterministic. It reads the files "
    "listed under `inputs` and nothing else: the event and outflow CSVs, the four Tron listing "
    "CSVs under `data/`, and every file of `data/balance_at_freeze/` except the two Tronscan "
    "page caches.",
    "Neither the generator nor `tests/test_balance_at_freeze.py` reads the Tronscan page "
    "caches (`data/balance_at_freeze/tronscan_later_inflows.jsonl.gz`, "
    "`data/balance_at_freeze/tronscan_histories.jsonl.gz`) or the Tron history stores; both "
    "run in a tree without them.",
    "`python3 scripts/fetch_balances_at_freeze.py --eth --offline` checks that every Ethereum "
    "read is in `data/balance_at_freeze/eth_rpc.jsonl.gz`.",
    "`python3 scripts/fetch_balances_at_freeze.py --tronscan --offline` rewrites the four Tron "
    "listing CSVs from the two page caches. Only this replay needs the page caches; its "
    "history comparison also needs the Tron history stores named in "
    "`coverage.tron.history_stores`. Where a page cache or the stores are absent, as in a tree "
    "that leaves out `tronscan_histories.jsonl.gz`, it says so and leaves the CSVs as they are.",
    "`--tron-histories` needs the history stores. `--tron-head` reads head state at the time "
    "it runs. No read at a past block was obtained on Tron, so its answers were not read "
    "again at the same blocks; they are kept in `data/balance_at_freeze/tron_head.jsonl.gz`.",
]


def build(reps=BOOT_REPS):
    absent = [str(p.relative_to(ROOT)) for p in INPUTS if not p.exists()]
    if absent:
        raise Refusal("missing input: " + ", ".join(absent))
    doc = {"definitions": DEFINITIONS, "size_classes": SIZE_CLASSES, "exactness": EXACTNESS,
           "method": {
               "eth": {"contract": FB.ETH_USDT, "call": "balanceOf(address)",
                       "endpoints": FB.ENDPOINTS,
                       "rule": "each read and each block header answered identically by at "
                               "least two endpoints; the header's timestamp equals the "
                               "timestamp of the event files",
                       "cache": str(FB.ETH_CACHE.relative_to(ROOT))},
               "tron": {"history_table": str(FB.TRON_HISTORY.relative_to(ROOT)),
                        "built_by": "scripts/fetch_balances_at_freeze.py --tron-histories from "
                                    "the stores named in coverage.tron.history_stores",
                        "merge": "a (transaction, sender, recipient, value) counts as often as "
                                 "the store that holds it most often",
                        "boundaries": "a block timestamp identifies a Tron block, so transfers "
                                      "before the submission block and up to the end of the "
                                      "execution block are selected by timestamp",
                        "head_endpoints": FB.TRON_HEAD_ENDPOINTS,
                        "historical_read": HISTORICAL_READ},
               "bootstrap": {"replicates": reps,
                             "first_freeze_block": "freezes are grouped by the block of their "
                                                   "address's first freeze"},
               "reproduction": REPRODUCTION},
           "inputs": {str(p.relative_to(ROOT)): sha256_of(p) for p in INPUTS},
           "coverage": {}, "checks": {}, "results": {}, "size_class_counts": {},
           "limits": LIMITS}
    tables = {}
    for chain, builder in (("eth", build_eth), ("tron", build_tron)):
        rows, coverage, checks, res = builder(reps)
        tables[chain] = rows
        doc["coverage"][chain], doc["checks"][chain] = coverage, checks
        doc["results"][chain], doc["size_class_counts"][chain] = res, size_counts(rows)
    return doc, tables


def money(x):
    return f"{x:,.2f}"


def pct(x):
    return "n/a" if x is None else f"{100 * x:.2f}%"


def interval(b, name):
    return f"{pct(b[name]['lower'])} to {pct(b[name]['upper'])}"


def second_listing_lines(c):
    """Report lines of the two checks against the second listing."""
    i, h = c["inflows_after_the_freeze"], c["history_against_second_listing"]
    L = [f"Inflows after the freeze, from a second listing ({i['listing']}). Rule: {i['rule']}. "
         f"{i['freezes_with_a_higher_later_level']:,} exact freezes have a later level above "
         f"the frozen balance; {i['tested']:,} are tested with {i['transfers']:,} incoming "
         f"transfers worth {money(i['inflow_usdt'])} USDT ({i['requests']:,} requests): the "
         f"identity holds for {i['holds']:,} "
         f"({i['holds_counting_inflows_of_the_level_block']} of them when an inflow in the "
         f"block of the level itself is placed before it) and fails for {i['fails']}, with "
         f"{money(i['shortfall_usdt'])} USDT unaccounted for; {i['not_testable']} are not "
         "testable" + ("".join(f"; {k}: {n}" for k, n in i["not_testable_reasons"].items()))
         + ".", "", "| later level | freezes | holds | fails | not testable |",
         "|---|---:|---:|---:|---:|"]
    for k, v in i["by_kind"].items():
        L.append(f"| {k.replace('_', ' ')} | {v['freezes']:,} | {v['holds']:,} | {v['fails']} | "
                 f"{v['not_testable']} |")
    L.append("")
    if i["failures"]:
        L += ["| address | proposal | later level | frozen balance, USDT | later level, USDT | "
              "listed inflows, USDT | shortfall, USDT |", "|---|---:|---|---:|---:|---:|---:|"]
        for x in i["failures"]:
            L.append(f"| `{x['address']}` | {x['tx_id']} | {x['kind'].replace('_', ' ')} | "
                     f"{money(x['frozen_balance_raw'] / MICRO)} | "
                     f"{money(x['later_level_raw'] / MICRO)} | "
                     f"{money(x['inflows_raw'] / MICRO)} | {money(x['shortfall_usdt'])} |")
        L.append("")
    s = h["sample"]
    L += [f"Local histories against the second listing ({h['listing']}): {h['rule']}. "
          f"Compared: {s['per_stratum']} exact addresses per stratum of history length, drawn "
          f"in the order of sha256(\"{s['seed']}:address\"); {s['large']}; {s['untested']}; "
          f"and every freeze the identity above fails for. {h['requests']:,} requests; the "
          "local side of the "
          "comparison gives the net flow of the history table for "
          f"{h['local_side_equals_history_table']:,} of {h['all']['compared']:,} freezes.", "",
          "| group | freezes | compared | identical | differing | transfers matched | "
          "only in local history | only in listing | net flow equal |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    groups = ([("all", h["all"])] + [(k.replace("_", " "), v) for k, v in h["by_reason"].items()]
              + [(f"sample, {k} rows", v) for k, v in h["sample_by_stratum"].items()])
    for name, v in groups:
        L.append(f"| {name} | {v['freezes']:,} | {v['compared']:,} | {v['identical']:,} | "
                 f"{v['differing']} | {v['transfers_matched']:,} | "
                 f"{v['only_in_local_history']:,} | {v['only_in_listing']:,} | "
                 f"{v['net_flow_equal']:,} |")
    L.append("")
    if h["differing"]:
        shown = h["differing"][:LISTED]
        L += [f"Differing histories ({len(shown)} of {len(h['differing'])} shown):", "",
              "| address | proposal | group | only in local history | only in listing | "
              "listing net minus local net, USDT |", "|---|---:|---|---:|---:|---:|"]
        for x in shown:
            L.append(f"| `{x['address']}` | {x['tx_id']} | {x['reason']} | "
                     f"{x['only_in_local_history']} | {x['only_in_listing']} | "
                     f"{money(x['listing_net_minus_local_net_usdt'])} |")
        L.append("")
    before = h["incoming_before_the_freeze_where_the_identity_fails"]
    if before:
        L += ["Incoming transfers before the freeze where the identity fails:", "",
              "| address | proposal | local n | listing n | local USDT | listing USDT | "
              "listing minus local |", "|---|---:|---:|---:|---:|---:|---:|"]
        for x in before:
            L.append(f"| `{x['address']}` | {x['tx_id']} | {x['local_n']:,} | "
                     f"{x['listing_n']:,} | {money(x['local_usdt'])} | "
                     f"{money(x['listing_usdt'])} | {money(x['listing_minus_local_usdt'])} |")
        L.append("")
    b = c["balance_counted_back_from_a_later_level"]
    L += [f"Balance counted back from a later level ({b['status']}). Rule: {b['rule']}. Of "
          f"{b['freezes_without_an_exact_balance']} freezes without an exact balance "
          f"{b['with_a_later_level']} have a later level; {b['resolved']} resolve to a "
          f"balance, {money(b['resolved_usdt'])} USDT in all ("
          + ", ".join(f"{k.replace('_', ' ')} {n}" for k, n in b["by_kind"].items())
          + f"); {b['within_the_published_bounds']} lie within the published bounds of their "
          f"freeze and {len(b['outside_the_published_bounds'])} outside; {len(b['negative'])} "
          "come out negative; not resolved: "
          + (", ".join(f"{k} ({n})" for k, n in b["not_resolved"].items()) or "none") + ".", ""]
    e = c["external_total_candidates"]
    r, n = e["received_after_the_freeze"], e["addresses_without_an_exact_balance"]
    L += [f"Figures an outside total can be set against ({e['status']}). Cohort: {e['cohort']}, "
          f"{e['cohort_addresses']:,} addresses, {r['exact_cohort']['addresses']:,} with an "
          f"exact balance. Received after the freeze: {r['rule']}; "
          f"{r['addresses_with_a_later_level']:,} exact addresses have a later level, for the "
          f"other {r['addresses_without_a_later_level_no_transfers_read']} no transfers after "
          "the freeze were read.", "",
          "| month | exact addresses | balance at the end of the freezing block, USDT | "
          "received by the end of the UTC day | within 24 hours | up to the later level |",
          "|---|---:|---:|---:|---:|---:|"]
    for name, v in [("all", r["exact_cohort"])] + list(r["by_month"].items()):
        L.append(f"| {name} | {v['addresses']:,} | "
                 f"{money(v['balance_at_the_end_of_the_freezing_block_usdt'])} | "
                 f"{money(v['received_by_the_end_of_the_utc_day_usdt'])} | "
                 f"{money(v['received_within_24_hours_usdt'])} | "
                 f"{money(v['received_up_to_the_later_level_usdt'])} |")
    L += ["", "Other measures of the exact cohort, USDT: "
          + "; ".join(f"{k[:-5].replace('_', ' ')} {money(v)}"
                      for k, v in e["other_measures_of_the_exact_cohort"].items()) + ".", "",
          f"Cohort addresses without an exact balance: {n['addresses']}; "
          f"{n['counted_back_from_a_later_level']} have a balance counted back from a later "
          f"level, {money(n['counted_back_usdt'])} USDT together; not resolved: "
          + (", ".join(f"`{x['address']}` ({x['class']}"
                       + (f", at least {money(x['lower_bound_usdt'])}"
                          if x["lower_bound_usdt"] else "") + ")"
                       for x in n["not_resolved"]) or "none") + ".", ""]
    v = e["exact_cohort_verification"]
    L += [f"Verification of the {v['addresses']:,} exact cohort addresses, one way each: "
          f"{v['equal_a_later_level']:,} equal a later on-chain level, "
          f"{v['reach_it_with_listed_inflows']:,} reach it exactly with the listed inflows, "
          f"{v['compared_transfer_by_transfer']:,} have no later level and equal the second "
          "listing transfer by transfer.", ""]
    return L


def markdown(doc):
    L = ["# Balance at the proposal and at the freeze", "",
         "Generated by `scripts/balance_at_freeze.py` from `data/exact_outflows_*.csv`, the "
         "blacklist event files and `data/balance_at_freeze/`. Every number below is a field of "
         "`results/balance_at_freeze.json`.", "",
         "## Definitions", ""]
    for k, v in doc["definitions"].items():
        L.append(f"- **{k.replace('_', ' ')}**: {v}.")
    L += ["", "Exactness classes:", ""]
    for k, v in doc["exactness"].items():
        L.append(f"- `{k}`: {v}.")
    L += ["", f"Size classes ({doc['size_classes']['basis']}):", ""]
    for c in doc["size_classes"]["classes"]:
        L.append(f"- `{c['label']}`: {c['rule']}")
    L += ["", doc["size_classes"]["fixed"] + " " + doc["size_classes"]["not_exact"], "",
          "## Method", ""]
    e, t = doc["coverage"]["eth"], doc["coverage"]["tron"]
    rd = e["reads"]
    L += [f"Ethereum. `{doc['method']['eth']['call']}` of `{doc['method']['eth']['contract']}` "
          f"at the block before the submission block and at the execution block of each paired "
          f"freeze: {rd['distinct']:,} distinct reads ("
          + ", ".join(f"{n:,} {m}" for m, n in rd["by_method"].items())
          + f"), {rd['blocks_with_number_and_hash']:,} blocks recorded with number and hash. "
          f"Rule: {doc['method']['eth']['rule']}. Answered by fewer than two endpoints: "
          f"{rd['answered_by_fewer_than_two_endpoints']}; disagreements: {rd['disagreements']}. "
          f"Answers were taken between {rd['first_answer_utc']} and {rd['last_answer_utc']} and "
          f"are replayed from `{doc['method']['eth']['cache']}`.", "",
          "| endpoints giving the same answer | reads |", "|---|---:|"]
    for k, n in rd["served_identically_by"].items():
        L.append(f"| {k} | {n:,} |")
    hs = t["history_stores"]
    L += ["", doc["method"]["tron"]["historical_read"]
          + " A balance is therefore the sum of an "
          "address's transfer history up to a boundary, less earlier destroyed amounts (a "
          "destruction emits no Transfer). Boundaries: " + doc["method"]["tron"]["boundaries"]
          + f". The table `{doc['method']['tron']['history_table']}` holds those sums for "
          f"{hs['freezes']:,} freezes of {hs['addresses']:,} addresses, from "
          f"{hs['merged_rows_of_frozen_addresses']:,} merged history rows; "
          f"{doc['method']['tron']['merge']}.", "",
          "| store | rows of frozen addresses | addresses with rows | stale rows dropped | sha256 |",
          "|---|---:|---:|---:|---|"]
    for s in hs["stores"]:
        L.append(f"| `{s['transfers']}` | {s['rows_of_frozen_addresses']:,} | "
                 f"{s['frozen_addresses_with_rows']:,} | {s['stale_rows_dropped']:,} | "
                 f"`{s['sha256'][:16]}…` |")
    L += ["", f"Of {hs['addresses_in_both_stores']:,} addresses whose deep pull resumes at the "
          f"oldest second of the cohort pull, {hs['deep_pull_holds_a_row_at_its_cutoff_second']:,} "
          "hold a row at exactly that second in the deep pull, so the resume point is read "
          "again and not skipped.", "",
          f"Intervals: {doc['method']['bootstrap']['replicates']:,} bootstrap replicates, "
          "percentile 2.5 to 97.5, redrawing freezes and, separately, whole first-freeze blocks "
          f"({doc['method']['bootstrap']['first_freeze_block']}).", "",
          "## Coverage", "",
          f"Ethereum: {e['paired_freezes']:,} paired freezes, both balances for "
          f"{e['paired_freezes_with_both_balances']:,}, all `exact_archive`; "
          f"{e['first_freeze_addresses']:,} first-freeze addresses, "
          f"{e['first_freeze_addresses_without_a_paired_proposal']} without a paired proposal.", "",
          f"Tron: {t['paired_freezes']:,} paired freezes; {t['first_freeze_addresses']:,} "
          f"first-freeze addresses, {t['first_freeze_addresses_without_a_paired_proposal']} "
          "without a paired proposal.", "",
          "| Tron class | paired freezes | first-freeze addresses | of them unpaired |",
          "|---|---:|---:|---:|"]
    for k in ("exact_history", "bounded", "unknown"):
        L.append(f"| `{k}` | {t['by_exactness'].get(k, 0):,} | "
                 f"{t['first_freeze_by_exactness'].get(k, 0):,} | "
                 f"{t['unpaired_first_freeze_by_exactness'].get(k, 0):,} |")
    L += ["", "Fetch-record class of the paired freezes: "
          + ", ".join(f"{k} {n:,}" for k, n in t["history_flags_of_paired_freezes"].items())
          + ". Complete by the records but not exact: "
          + (", ".join(f"{k} ({n})" for k, n in t["complete_by_flags_but_not_exact"].items())
             or "none")
          + ". Bounded freezes by kind of bound: "
          + (", ".join(f"{k} ({n})" for k, n in t["bounded_by_kind"].items()) or "none")
          + f". {t['exact_with_an_empty_history']:,} exact freezes rest on a history with no "
          "transfer at all up to the freeze (frozen balance zero).", "",
          "| Tron subset | freezes | exact | share | exact outflow, USDT | outflow, USDT | share of outflow |",
          "|---|---:|---:|---:|---:|---:|---:|"]
    cov = t["exact_coverage"]
    for name, c in ([("all paired", cov["all"]), ("movers", cov["movers"]),
                     ("non-movers", cov["non_movers"])]
                    + [(b["bucket"], b) for b in cov["by_window_bucket"]]):
        L.append(f"| {name} | {c['freezes']:,} | {c['exact']:,} | {pct(c['exact_share'])} | "
                 f"{money(c['outflow_of_exact_usdt'])} | {money(c['outflow_usdt'])} | "
                 f"{pct(c['outflow_share_of_exact'])} |")
    L += ["", "## Checks", ""]
    for chain in ("eth", "tron"):
        c = doc["checks"][chain]
        a, g = c["frozen_balance_at_least_balance_before_minus_outflow"], c["ledger_identity"]
        L += [f"### {CHAIN_NAME[chain]}", ""]
        if chain == "tron":
            h, n = c["history_outflows_equal_exact_logs"], c["non_negative_reconstruction"]
            L += [f"History against the exact logs ({h['rule']}): {h['freezes']:,} freezes, "
                  f"{h['equal']:,} equal, {h['differ']} differ.", "",
                  f"Non-negative reconstruction: of {n['complete_by_flags']:,} freezes complete "
                  f"by their fetch records, {n['negative_before_the_freeze']} give a negative "
                  "balance at some second before the freeze and are not exact: "
                  + (", ".join(f"`{x}`" for x in n["addresses"]) or "none") + ".", ""]
        L += [f"Frozen balance at least balance before submission minus outflow: "
              f"{a['freezes']:,} freezes, {a['hold']:,} hold, {a['fail']} fail"
              + (f" ({a['failures_explained_by_ledger']} explained by the ledger identity below)"
                 if a["fail"] else "") + ("." if chain == "eth" else
                                         " (an identity of the reconstruction on this chain)."),
              ""]
        if a["failures"]:
            L += ["| address | proposal | balance before | outflow | frozen balance | "
                  "outflow ahead of the Submission log | destroyed before the freeze | "
                  "implied inflow |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
            for x in a["failures"]:
                L.append(f"| `{x['address']}` | {x['tx_id']} | "
                         f"{money(x['balance_before_submission_usdt'])} | "
                         f"{money(x['outflow_usdt'])} | {money(x['frozen_balance_usdt'])} | "
                         f"{money(x['outflow_before_submission_log_usdt'])} | "
                         f"{money(x['destroyed_before_blacklist_log_usdt'])} | "
                         f"{money(x['implied_inflow_usdt'])} |")
            L.append("")
        i = c["implied_inflow"]
        L += [f"Ledger identity ({g['rule']}): {g['freezes']:,} freezes, {g['hold']:,} hold, "
              f"{g['fail']} fail" + (": " + ", ".join(
                  f"`{x['address']}` proposal {x['tx_id']}" for x in g["failures"])
                  if g["fail"] else "") + f". {i['freezes_with_inflow']:,} freezes received "
              f"funds in their block range, {money(i['usdt'])} USDT in all.", ""]
        d = c["destroyed_against_frozen_balance"]
        L += [f"Destroyed amount against frozen balance: of {d['freezes']:,} freezes "
              f"{d['not_destroyed']:,} have no destruction, {d['same_block']} are destroyed in "
              f"their own block ({d['same_block_with_a_balance_left_at_the_end_of_the_block']} "
              f"with a balance left at the end of it), {d['released_between']} have a release "
              f"in between; {d['compared']:,} are compared: equal {d['equal']:,} "
              f"({pct(d['equal_share_of_compared'])}), destroyed larger "
              f"{d['destroyed_larger']:,}, destroyed smaller {d['destroyed_smaller']}.", ""]
        if d["destroyed_larger"]:
            x, s = d["excess_usdt"], d["excess_share_of_destroyed_amount"]
            L += ["| destroyed minus frozen, where larger | n | p05 | p25 | median | p75 | p95 | "
                  "max | total |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
                  f"| USDT | {x['n']:,} | {money(x['p05'])} | {money(x['p25'])} | "
                  f"{money(x['p50'])} | {money(x['p75'])} | {money(x['p95'])} | "
                  f"{money(x['max'])} | {money(d['excess_usdt_total'])} |",
                  f"| share of destroyed amount | {s['n']:,} | {pct(s['p05'])} | {pct(s['p25'])} | "
                  f"{pct(s['p50'])} | {pct(s['p75'])} | {pct(s['p95'])} | {pct(s['max'])} | |", ""]
        if d["failures"]:
            L += ["| address | proposal | execution block | destruction block | destroyed | "
                  "frozen balance |", "|---|---:|---:|---:|---:|---:|"]
            for x in d["failures"]:
                L.append(f"| `{x['address']}` | {x['tx_id']} | {x['exec_block']} | "
                         f"{x['destroy_block']} | {money(x['destroyed_usdt'])} | "
                         f"{money(x['frozen_balance_usdt'])} |")
            L.append("")
        if chain == "tron":
            o, hd, b = c["history_balance_at_destruction"], c["head_state"], c["bounds_consistent"]
            sn, fl = hd["event_after_the_event_data"], hd["blacklist_flag_against_last_event"]
            L += [f"History balance at a destruction: {o['destructions_of_exact_addresses']:,} "
                  f"destructions of exact addresses, {o['beyond_the_history']:,} later than the "
                  f"history reaches, {o['checked']:,} checked: {o['equal']:,} equal the amount "
                  f"destroyed, {o['mismatch']} do not"
                  + (": " + ", ".join(f"`{x['address']}`" for x in o["failures"])
                     if o["failures"] else "") + ".", "",
                  f"Head state (blocks {hd['head_blocks']['first']:,} to "
                  f"{hd['head_blocks']['last']:,}; blacklist events re-read from block "
                  f"{hd['event_re_read']['after_block']:,} through block "
                  f"{hd['event_re_read']['complete_through_block']:,}: "
                  + ", ".join(f"{n:,} {k}" for k, n in hd["event_re_read"]["events"].items())
                  + f"): of {hd['exact_freezes']:,} exact freezes, "
                  f"{hd['superseded_or_later_event_in_data']:,} are followed in the event data "
                  "by another freeze, a release or a destruction of the address and "
                  f"{hd['no_two_head_answers']} have fewer than two head answers. "
                  f"{sn['freezes']:,} are followed by an event after the event data: a "
                  f"destruction first for {sn['destroyed_first']:,} (amount equal to the frozen "
                  f"balance {sn['destroyed_equal']:,}, larger {sn['destroyed_larger']:,}, "
                  f"smaller {sn['destroyed_smaller']}), a release or another freeze first for "
                  f"{sn['released_or_frozen_again_first']:,}. "
                  f"{hd['head_read_beyond_event_re_read']} were read at the head later than the "
                  f"event re-read covers, {hd['head_answers_differ']} got different answers "
                  f"from the two endpoints and {hd['not_blacklisted_at_head']} are not "
                  f"blacklisted at the head. For the other {hd['compared']:,} the head balance "
                  f"equals the frozen balance in {hd['equal']:,} "
                  f"({pct(hd['equal_share_of_compared'])}), is larger in "
                  f"{hd['head_larger']:,} and smaller in {hd['head_smaller']:,} "
                  f"({hd['head_smaller_and_zero']:,} of them zero at the head). The blacklist "
                  "flag read with each balance agrees with the last blacklist event of the "
                  f"address for {fl['agree']:,} of {fl['addresses']:,} frozen addresses.", ""]
            if hd["failures"]:
                shown = hd["failures"][:LISTED]
                L += [f"Head balance below the frozen balance ({len(shown)} of "
                      f"{len(hd['failures'])} shown):", "",
                      "| address | proposal | frozen balance | head balance |",
                      "|---|---:|---:|---:|"]
                for x in shown:
                    L.append(f"| `{x['address']}` | {x['tx_id']} | "
                             f"{money(x['frozen_balance_usdt'])} | "
                             f"{money(x['head_balance_usdt'])} |")
                L.append("")
            v, eh = c["later_level_against_exact_balance"], hd["empty_history"]
            L += [f"Of the exact freezes that rest on an empty history, {eh['compared']:,} are "
                  f"in the head comparison and {eh['equal']:,} of them hold nothing at the "
                  "head either.", "",
                  f"Later level against the exact frozen balance ({v['rule']}): of "
                  f"{v['exact_freezes']:,} exact freezes {v['tested']:,} are tested; the later "
                  f"level equals the frozen balance to the base unit in {v['equal']:,} "
                  f"({pct(v['equal_share_of_exact_freezes'])} of exact freezes), is larger in "
                  f"{v['later_level_larger']:,} and smaller in {v['later_level_smaller']}; "
                  f"{v['not_tested']:,} are not tested.", "",
                  f"Bounds: {b['freezes_with_both_bounds']} freezes have both; lower above upper "
                  f"in {b['lower_above_upper']}, lower equal to upper in "
                  f"{b['lower_equals_upper']}.", ""]
            L += second_listing_lines(c)
    L += ["## Results", "",
          "Ethereum: every paired freeze. Tron: the "
          f"{doc['results']['tron']['freezes']:,} of {t['paired_freezes']:,} paired freezes with "
          f"an exact balance ({pct(cov['all']['exact_share'])} of freezes, "
          f"{pct(cov['movers']['exact_share'])} of movers, "
          f"{pct(cov['all']['outflow_share_of_exact'])} of the exact outflow).", "",
          "| | Ethereum | Tron (exact balance) |", "|---|---:|---:|"]
    re_, rt = doc["results"]["eth"], doc["results"]["tron"]

    def line(label, f):
        L.append(f"| {label} | {f(re_)} | {f(rt)} |")
    line("freezes", lambda r: f"{r['freezes']:,}")
    line("movers", lambda r: f"{r['movers']:,}")
    line("funds at stake, USDT", lambda r: money(r["funds_at_stake_usdt"]))
    line("outflow, USDT", lambda r: money(r["outflow_usdt"]))
    line("frozen balance, USDT", lambda r: money(r["frozen_balance_usdt"]))
    line("share that left, overall", lambda r: pct(r["share_left_overall"]))
    line("  interval over freezes",
         lambda r: interval(r["intervals"]["over_freezes"], "share_left_overall"))
    line("  interval over first-freeze blocks",
         lambda r: interval(r["intervals"]["over_first_freeze_blocks"], "share_left_overall"))
    line("funds at stake of movers, USDT", lambda r: money(r["funds_at_stake_of_movers_usdt"]))
    line("share that left, among movers", lambda r: pct(r["share_left_among_movers"]))
    line("  interval over freezes",
         lambda r: interval(r["intervals"]["over_freezes"], "share_left_among_movers"))
    line("  interval over first-freeze blocks",
         lambda r: interval(r["intervals"]["over_first_freeze_blocks"], "share_left_among_movers"))
    line("first-freeze blocks",
         lambda r: f"{r['intervals']['over_first_freeze_blocks']['units']:,}")
    line("movers that moved everything",
         lambda r: f"{r['per_freeze_share_among_movers']['moved_everything']:,}")
    line("movers that moved at least half",
         lambda r: f"{r['per_freeze_share_among_movers']['moved_at_least_half']:,}")
    line("movers that moved under 1%",
         lambda r: f"{r['per_freeze_share_among_movers']['moved_under_one_percent']:,}")
    line("frozen balance zero", lambda r: f"{r['frozen_balance_zero']:,}")
    line("zero balance at the proposal", lambda r: f"{r['zero_balance_at_proposal']:,}")
    line("zero at the proposal and at the freeze",
         lambda r: f"{r['zero_balance_at_proposal_and_at_freeze']:,}")
    line("largest freeze, share of funds at stake",
         lambda r: pct(r["concentration"]["largest_freeze_share_of_funds_at_stake"]))
    line("largest ten freezes, share of funds at stake",
         lambda r: pct(r["concentration"]["largest_ten_share_of_funds_at_stake"]))
    line("largest outflow, share of outflow",
         lambda r: pct(r["concentration"]["largest_outflow_share_of_outflow"]))
    line("largest ten outflows, share of outflow",
         lambda r: pct(r["concentration"]["largest_ten_outflows_share_of_outflow"]))
    ab = rt["all_paired_freezes_bound"]
    L += ["", f"All {ab['freezes']:,} paired Tron freezes, one-sided: funds at stake are at "
          f"least {money(ab['funds_at_stake_at_least_usdt'])} USDT, so the overall share that "
          f"left is at most {pct(ab['share_left_overall_at_most'])} ({ab['note']}).", ""]
    cb = rt["if_balances_counted_back_were_used"]
    L += [f"With the {cb['freezes_added']} paired freezes whose balance can be counted back "
          f"from a later level ({cb['status']}): {cb['freezes']:,} freezes, funds at stake "
          f"{money(cb['funds_at_stake_usdt'])} USDT, outflow {money(cb['outflow_usdt'])} USDT, "
          f"share that left {pct(cb['share_left_overall'])} overall and "
          f"{pct(cb['share_left_among_movers'])} among {cb['movers']} movers; first-freeze "
          "addresses that would gain a size class: "
          + ", ".join(f"`{k}` {n}" for k, n in cb["first_freeze_size_classes_added"].items())
          + ".", "",
          "Per-freeze share that left, among movers:", "",
          "| chain | n | min | p05 | p10 | p25 | median | p75 | p90 | p95 | max | mean |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for chain in ("eth", "tron"):
        d = doc["results"][chain]["per_freeze_share_among_movers"]
        L.append(f"| {CHAIN_NAME[chain]} | {d['n']:,} | " + " | ".join(
            pct(d[k]) for k in ("min", "p05", "p10", "p25", "p50", "p75", "p90", "p95", "max",
                                "mean")) + " |")
    L += ["", "Frozen balance, USDT, all freezes of the row:", "",
          "| chain | n | min | p05 | p10 | p25 | median | p75 | p90 | p95 | max | mean |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for chain in ("eth", "tron"):
        d = doc["results"][chain]["frozen_balance_distribution_usdt"]
        L.append(f"| {CHAIN_NAME[chain]} | {d['n']:,} | " + " | ".join(
            money(d[k]) for k in ("min", "p05", "p10", "p25", "p50", "p75", "p90", "p95", "max",
                                  "mean")) + " |")
    L += ["", "Balance before submission as the denominator:", "",
          "| | Ethereum | Tron (exact balance) |", "|---|---:|---:|"]

    def vline(label, f):
        L.append(f"| {label} | {f(re_)} | {f(rt)} |")
    vline("balance before submission, USDT",
          lambda r: money(r["variant_balance_before_submission"]["balance_before_submission_usdt"]))
    vline("funds at stake minus that balance, USDT", lambda r: money(
        r["variant_balance_before_submission"]
        ["funds_at_stake_minus_balance_before_submission_usdt"]))
    vline("share that left, overall",
          lambda r: pct(r["variant_balance_before_submission"]["share_left_overall"]))
    vline("  interval over freezes",
          lambda r: interval(r["intervals"]["over_freezes"], "variant_overall"))
    vline("  interval over first-freeze blocks",
          lambda r: interval(r["intervals"]["over_first_freeze_blocks"], "variant_overall"))
    vline("share that left, among movers",
          lambda r: pct(r["variant_balance_before_submission"]["share_left_among_movers"]))
    vline("  interval over freezes",
          lambda r: interval(r["intervals"]["over_freezes"], "variant_among_movers"))
    vline("  interval over first-freeze blocks",
          lambda r: interval(r["intervals"]["over_first_freeze_blocks"], "variant_among_movers"))
    vline("movers whose outflow exceeds that balance", lambda r: str(
        r["variant_balance_before_submission"]
        ["movers_whose_outflow_exceeds_the_balance_before_submission"]))
    vline("movers with zero balance before submission", lambda r: str(
        r["variant_balance_before_submission"]["movers_with_zero_balance_before_submission"]))
    L += ["", doc["definitions"]["difference_between_denominators"] + ".", ""]
    for chain in ("eth", "tron"):
        L += [f"By window length, {CHAIN_NAME[chain]}"
              + (" (exact balance)" if chain == "tron" else "") + ":", "",
              "| window | freezes | movers | funds at stake, USDT | outflow, USDT | share that "
              "left | funds at stake of movers, USDT | share among movers | frozen balance zero |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for b in doc["results"][chain]["by_window_bucket"]:
            L.append(f"| {b['bucket']} | {b['freezes']:,} | {b['movers']:,} | "
                     f"{money(b['funds_at_stake_usdt'])} | {money(b['outflow_usdt'])} | "
                     f"{pct(b['share_left_overall'])} | "
                     f"{money(b['funds_at_stake_of_movers_usdt'])} | "
                     f"{pct(b['share_left_among_movers'])} | {b['frozen_balance_zero']:,} |")
        L.append("")
    L += ["## Size classes of first-freeze addresses", "",
          "| class | Ethereum | Tron, exact | Tron, from bounds |", "|---|---:|---:|---:|"]
    se, st_ = doc["size_class_counts"]["eth"], doc["size_class_counts"]["tron"]
    for lab in SIZE_LABELS:
        L.append(f"| `{lab}` | {se['size_class'][lab]:,} | {st_['size_class'][lab]:,} | "
                 f"{st_['size_class_from_bounds'][lab]:,} |")
    L += [f"| no size class | {se['without_size_class']:,} | {st_['without_size_class']:,} | |",
          f"| first-freeze addresses | {se['first_freeze_addresses']:,} | "
          f"{st_['first_freeze_addresses']:,} | |", "",
          "Columns `size_class`, `size_class_from_bounds`, `exactness` and `first_freeze` of "
          "`data/eth_balance_at_freeze.csv` and `data/tron_balance_at_freeze.csv` carry the "
          "classes; the Tron column from bounds is a subset of the rows without a size class.",
          "", "## Reproduction", ""]
    L += [f"- {x}" for x in doc["method"]["reproduction"]]
    L += ["", "## Limits", ""]
    L += [f"- {x}" for x in doc["limits"]]
    return "\n".join(L) + "\n"


def main():
    try:
        doc, tables = build()
    except (Refusal, EO.Incomplete) as e:
        sys.exit(f"refusing to report balances: {e}")
    write_csv(OUT_CSV["eth"], tables["eth"], ETH_FIELDS)
    write_csv(OUT_CSV["tron"], tables["tron"], TRON_FIELDS)
    OUT_JSON.write_text(json.dumps(doc, indent=1) + "\n")
    OUT_MD.write_text(markdown(doc))
    for chain in ("eth", "tron"):
        r = doc["results"][chain]
        print(f"{chain}: {r['freezes']} freezes, funds at stake {money(r['funds_at_stake_usdt'])} "
              f"USDT, share that left {pct(r['share_left_overall'])} overall, "
              f"{pct(r['share_left_among_movers'])} among movers")


if __name__ == "__main__":
    main()

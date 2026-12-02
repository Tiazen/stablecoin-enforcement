import csv
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"scripts/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


FB = load("fetch_balances_at_freeze")
BA = load("balance_at_freeze")
U = BA.MICRO


class FakeCache:
    def __init__(self):
        self.data = {}

    def get(self, url, method, params):
        return self.data.get(FB.cache_key(url, method, params))

    def put(self, url, method, params, value):
        self.data[FB.cache_key(url, method, params)] = {"fetched_utc": "t", "value": value}

    def both(self, method, params, value):
        for url in FB.ENDPOINTS[:2]:
            self.put(url, method, params, value)

    def block(self, number, ts, address=None, balance=0):
        self.both("eth_getBlockByNumber", FB.header_params(number),
                  {"number": hex(number), "hash": "0xh%d" % number, "stateRoot": "0xs",
                   "timestamp": hex(ts)})
        if address:
            self.both("eth_call", FB.balance_params(address, number),
                      "0x" + hex(balance)[2:].rjust(64, "0"))


def eth_freeze(address="0x" + "a" * 40, tx_id="1", submit=100, execute=200, log_index=7,
               exec_ts=2000, first=1):
    return {"address": address, "tx_id": tx_id, "submit_block": submit, "exec_block": execute,
            "exec_log_index": log_index, "submit_ts": 1000, "exec_ts": exec_ts,
            "first_freeze": first}


def measured(out=0, before=0, after=0, window=600):
    return {"out_raw": out, "before_raw": before, "after_raw": after, "mover": int(out > 0),
            "window_s": window}


def event(block, log_index, amount=0):
    return {"block": block, "log_index": log_index, "pos": (block, log_index),
            "amount_raw": amount}


class SizeClassTests(unittest.TestCase):
    def test_classes_are_lower_closed_and_zero_is_exactly_zero(self):
        cases = [(0, "zero"), (1, "<1e3"), (1000 * U - 1, "<1e3"), (1000 * U, "1e3-1e5"),
                 (100000 * U - 1, "1e3-1e5"), (100000 * U, "1e5-1e6"),
                 (1000000 * U - 1, "1e5-1e6"), (1000000 * U, ">=1e6")]
        for raw, label in cases:
            self.assertEqual(BA.size_class(raw), label, raw)

    def test_every_label_is_defined_in_the_artefact_constants(self):
        self.assertEqual([c["label"] for c in BA.SIZE_CLASSES["classes"]], BA.SIZE_LABELS)


class AgreementTests(unittest.TestCase):
    def setUp(self):
        self.cache, self.params = FakeCache(), FB.header_params(5)

    def test_one_endpoint_is_not_enough(self):
        self.cache.put(FB.ENDPOINTS[0], "m", self.params, "0x1")
        with self.assertRaises(BA.Refusal):
            BA.agreed(self.cache, "m", self.params)

    def test_two_identical_answers_are_accepted_and_named(self):
        self.cache.both("m", self.params, "0x1")
        value, by, _ = BA.agreed(self.cache, "m", self.params)
        self.assertEqual((value, by), ("0x1", FB.ENDPOINTS[:2]))

    def test_a_third_answer_that_differs_is_a_disagreement(self):
        self.cache.both("m", self.params, "0x1")
        self.cache.put(FB.ENDPOINTS[2], "m", self.params, "0x2")
        with self.assertRaises(BA.Refusal):
            BA.agreed(self.cache, "m", self.params)


class EthereumRowTests(unittest.TestCase):
    def rows(self, freeze, m, cache, destroyed=(), removed=()):
        a = freeze["address"]
        return BA.eth_rows(cache, [freeze], {(a, freeze["tx_id"]): m},
                           {a: list(destroyed)}, {a: list(removed)})[0]

    def test_balances_are_read_before_the_submission_block_and_at_the_execution_block(self):
        f, cache = eth_freeze(), FakeCache()
        cache.block(99, 900, f["address"], 50 * U)
        cache.block(200, 2000, f["address"], 30 * U)
        r = self.rows(f, measured(out=20 * U), cache)[0]
        self.assertEqual((r["pre_block"], r["balance_before_submission_raw"]), (99, 50 * U))
        self.assertEqual((r["frozen_balance_raw"], BA.stake(r)), (30 * U, 50 * U))
        self.assertEqual((r["pre_block_hash"], r["exec_block_hash"]), ("0xh99", "0xh200"))

    def test_destruction_in_the_execution_block_is_added_back_only_after_the_freeze(self):
        f, cache = eth_freeze(), FakeCache()
        cache.block(99, 900, f["address"], 12 * U)
        cache.block(200, 2000, f["address"], 0)
        r = self.rows(f, measured(), cache,
                      destroyed=[event(200, 3, 5 * U), event(200, 9, 7 * U)])[0]
        self.assertEqual(r["frozen_balance_raw"], 7 * U)
        self.assertEqual(r["destroyed_before_blacklist_log_raw"], 5 * U)
        self.assertEqual(r["destruction"]["relation"], "same_block")

    def test_a_header_with_another_timestamp_is_refused(self):
        f, cache = eth_freeze(exec_ts=2001), FakeCache()
        cache.block(99, 900, f["address"], 0)
        cache.block(200, 2000, f["address"], 0)
        with self.assertRaises(BA.Refusal):
            self.rows(f, measured(), cache)

    def test_a_missing_read_is_refused(self):
        f, cache = eth_freeze(), FakeCache()
        cache.block(200, 2000, f["address"], 0)
        with self.assertRaises(BA.Refusal):
            self.rows(f, measured(), cache)


class DestructionTests(unittest.TestCase):
    def test_a_destruction_belongs_to_the_last_freeze_before_it(self):
        adds, destroys = [(10, 0), (20, 0)], [event(30, 1, 9)]
        self.assertEqual(BA.later_destruction((10, 0), adds, destroys, []), (None, None))
        d, relation = BA.later_destruction((20, 0), adds, destroys, [])
        self.assertEqual((d["amount_raw"], relation), (9, "comparable"))

    def test_a_release_in_between_makes_it_incomparable(self):
        _, relation = BA.later_destruction((10, 0), [(10, 0)], [event(30, 1, 9)], [(15, 4)])
        self.assertEqual(relation, "released_between")

    def test_the_destroyed_amount_may_exceed_the_frozen_balance_but_not_fall_short(self):
        def row(frozen, destroyed):
            return {"address": "A", "tx_id": "1", "exec_block": 1, "frozen_balance_raw": frozen,
                    "destroyed_in_exec_block_raw": 0,
                    "destruction": {"relation": "comparable", "block": 5,
                                    "amount_raw": destroyed}}
        c = BA.destruction_check([row(10, 10), row(10, 15), row(10, 4),
                                  {**row(0, 0), "destruction": None}])
        self.assertEqual((c["compared"], c["equal"], c["destroyed_larger"],
                          c["destroyed_smaller"], c["not_destroyed"]), (3, 1, 1, 1, 1))
        self.assertEqual(len(c["failures"]), 1)
        self.assertEqual(c["excess_usdt_total"], 5 / U)


class WindowIdentityTests(unittest.TestCase):
    def row(self, before, out, frozen, ahead=0):
        return {"address": "A", "tx_id": "1", "balance_before_submission_raw": before,
                "outflow_raw": out, "frozen_balance_raw": frozen,
                "outflow_before_submission_log_raw": ahead,
                "outflow_after_blacklist_log_raw": 0}

    def test_an_outflow_ahead_of_the_submission_log_explains_a_shortfall(self):
        c = BA.window_identity([self.row(100, 60, 30, ahead=10)])
        a = c["frozen_balance_at_least_balance_before_minus_outflow"]
        self.assertEqual((a["fail"], a["failures_explained_by_ledger"]), (1, 1))
        self.assertEqual(c["ledger_identity"]["fail"], 0)

    def test_an_unexplained_shortfall_breaks_the_ledger_identity(self):
        c = BA.window_identity([self.row(100, 60, 30)])
        self.assertEqual(c["ledger_identity"]["fail"], 1)

    def test_an_inflow_during_the_window_is_implied_not_a_failure(self):
        c = BA.window_identity([self.row(100, 60, 90)])
        self.assertEqual(c["frozen_balance_at_least_balance_before_minus_outflow"]["fail"], 0)
        self.assertEqual(c["implied_inflow"]["usdt"], 50 / U)


def result_row(out, frozen, before, address="A", window=600):
    return {"address": address, "outflow_raw": out, "frozen_balance_raw": frozen,
            "balance_before_submission_raw": before, "mover": int(out > 0),
            "window_s": window}


class ShareTests(unittest.TestCase):
    def test_overall_share_is_a_ratio_of_sums_and_movers_are_taken_apart(self):
        rows = [result_row(50, 50, 100), result_row(0, 900, 900), result_row(10, 0, 10)]
        t = BA.totals(rows)
        self.assertEqual((t["funds_at_stake_raw"], t["outflow_raw"]), (1010, 60))
        self.assertEqual(t["share_left_overall"], round(60 / 1010, 6))
        self.assertEqual(t["share_left_among_movers"], round(60 / 110, 6))

    def test_inflow_sent_on_in_the_window_separates_the_two_denominators(self):
        rows = [result_row(80, 20, 50, "A"), result_row(0, 100, 100, "B")]
        r = BA.results(rows, "eth", {"A": 1, "B": 2}, reps=20)
        v = r["variant_balance_before_submission"]
        self.assertEqual(r["share_left_overall"], round(80 / 200, 6))
        self.assertEqual(v["share_left_overall"], round(80 / 150, 6))
        self.assertEqual(v["movers_whose_outflow_exceeds_the_balance_before_submission"], 1)
        self.assertEqual(v["funds_at_stake_minus_balance_before_submission_usdt"], 50 / U)

    def test_moved_everything_and_zero_counts(self):
        rows = [result_row(10, 0, 10, "A"), result_row(0, 0, 0, "B"), result_row(5, 5, 0, "C")]
        r = BA.results(rows, "eth", {"A": 1, "B": 1, "C": 2}, reps=20)
        self.assertEqual(r["per_freeze_share_among_movers"]["moved_everything"], 1)
        self.assertEqual((r["frozen_balance_zero"], r["zero_balance_at_proposal"],
                          r["zero_balance_at_proposal_and_at_freeze"], r["funds_at_stake_zero"]),
                         (2, 2, 1, 1))

    def test_window_buckets_add_up_to_the_total(self):
        rows = [result_row(10, 90, 100, "A", 30), result_row(0, 50, 50, "B", 7200),
                result_row(5, 5, 10, "C", 10 ** 6)]
        r = BA.results(rows, "eth", {"A": 1, "B": 2, "C": 3}, reps=20)
        self.assertEqual(sum(b["funds_at_stake_raw"] for b in r["by_window_bucket"]),
                         r["funds_at_stake_raw"])
        self.assertEqual(sum(b["freezes"] for b in r["by_window_bucket"]), 3)

    def test_quantile_interpolates_between_order_statistics(self):
        self.assertEqual(BA.quantile([0.0, 1.0], 0.25), 0.25)
        self.assertEqual(BA.quantile([1.0, 2.0, 3.0], 0.5), 2.0)
        self.assertIsNone(BA.quantile([], 0.5))


class BootstrapTests(unittest.TestCase):
    def test_same_seed_same_interval_and_identical_units_give_a_point(self):
        units = BA.units_of([result_row(10, 90, 100)] * 30)
        a, b = BA.bootstrap(units, 7, reps=50), BA.bootstrap(units, 7, reps=50)
        self.assertEqual(a, b)
        self.assertEqual((a["share_left_overall"]["lower"], a["share_left_overall"]["upper"]),
                         (0.1, 0.1))

    def test_freezes_of_one_first_freeze_block_are_drawn_together(self):
        rows = [result_row(10, 0, 10, "A"), result_row(0, 90, 90, "B"), result_row(0, 5, 5, "C")]
        first = {"A": 1, "B": 1, "C": 2}
        units = BA.units_of(rows, lambda r: first[r["address"]])
        self.assertEqual(units, [(10, 100, 10, 100, 10), (0, 5, 0, 5, 0)])

    def test_a_replicate_without_movers_is_left_out_of_the_mover_interval(self):
        units = BA.units_of([result_row(10, 0, 10), result_row(0, 90, 90)])
        b = BA.bootstrap(units, 3, reps=200)
        self.assertLess(b["share_left_among_movers"]["replicates_defined"], 200)
        self.assertEqual(b["share_left_overall"]["replicates_defined"], 200)


def history_row(address="T1", tx_id="1", block=200, records="ident:2100:1:3", rows=3,
                oldest=500, before=100, through=70, inflow=0, out=30, low=0):
    return {"address": address, "tx_id": tx_id, "exec_block": str(block), "records": records,
            "rows": str(rows), "oldest_ts": str(oldest), "newest_ts": "1900",
            "ident_oldest_ts": str(oldest), "net_before_submit_raw": str(before),
            "net_through_exec_raw": str(through), "in_range_raw": str(inflow),
            "in_range_n": "0", "out_range_raw": str(out), "out_range_n": "1",
            "min_balance_raw": str(low)}


def tron_freeze(address="T1", tx_id="1", block=200):
    return {"address": address, "tx_id": tx_id, "submit_block": 100, "exec_block": block,
            "submit_ts": 1000, "exec_ts": 2000, "first_freeze": 1}


def tron_event(address="T1", block=200, ts=2000, tx="add", amount=0):
    return {"address": address, "block": block, "ts": ts, "tx_hash": tx, "amount_raw": amount}


class TronClassTests(unittest.TestCase):
    def one(self, h, m=None, destroyed=(), removed=(), added=None, tx_index=None):
        f = tron_freeze()
        events = {"AddedBlackList": added or [tron_event()],
                  "DestroyedBlackFunds": list(destroyed), "RemovedBlackList": list(removed)}
        return BA.tron_rows([f], {(h["address"], h["tx_id"], 200): h},
                            {("T1", "1"): m or measured(out=30)}, events, tx_index or {})[0]

    def test_fetch_records_decide_complete_truncated_or_none(self):
        rec = BA.parse_records
        self.assertEqual(BA.history_class(rec("ident:2100:1:3"), 2000), "complete")
        self.assertEqual(BA.history_class(rec("ident:2100:0:1600"), 2000), "truncated")
        self.assertEqual(BA.history_class(rec("ident:1900:1:3"), 2000), "none")
        self.assertEqual(BA.history_class(rec(""), 2000), "none")

    def test_a_deep_pull_completes_a_cohort_pull_only_from_its_oldest_row_on(self):
        rec = BA.parse_records("ident:2100:0:1600;deep:800:1:40")
        self.assertEqual(BA.history_class(rec, 2000, ident_oldest=800), "complete")
        self.assertEqual(BA.history_class(rec, 2000, ident_oldest=900), "gapped")

    def test_complete_history_gives_an_exact_balance_net_of_earlier_destructions(self):
        r = self.one(history_row(before=100, through=70),
                     destroyed=[tron_event(block=50, ts=400, tx="d", amount=20)],
                     added=[tron_event(block=40, ts=300), tron_event()])
        self.assertEqual(r["exactness"], "exact_history")
        self.assertEqual((r["balance_before_submission_raw"], r["frozen_balance_raw"]), (80, 50))

    def test_a_negative_reconstruction_is_not_exact(self):
        r = self.one(history_row(low=-1))
        self.assertEqual((r["exactness"], r["frozen_balance_raw"]), ("unknown", None))

    def test_history_outflows_must_equal_the_exact_logs(self):
        r = self.one(history_row(out=29))
        self.assertNotEqual(r["exactness"], "exact_history")

    def test_a_truncated_history_is_a_lower_bound(self):
        r = self.one(history_row(records="ident:2100:0:1600", through=70))
        self.assertEqual((r["exactness"], r["lower_bound_raw"], r["upper_bound_raw"]),
                         ("bounded", 70, None))

    def test_a_sum_across_a_gap_is_no_bound(self):
        h = history_row(records="ident:2100:0:1600;deep:300:1:40", oldest=500, through=70)
        r = self.one(h)
        self.assertEqual((r["history_flags"], r["exactness"], r["lower_bound_raw"]),
                         ("gapped", "unknown", None))

    def test_a_history_ending_inside_the_window_bounds_from_below_net_of_later_outflows(self):
        h = history_row(records="ident:1500:1:3", through=70, out=10)
        r = self.one(h, m=measured(out=30))
        self.assertEqual((r["history_flags"], r["exactness"], r["lower_bound_raw"]),
                         ("none", "bounded", 50))
        self.assertEqual(r["lower_bound_source"], "history ending inside the window")

    def test_a_later_destruction_is_an_upper_bound_unless_a_release_intervenes(self):
        late = tron_event(block=300, ts=3000, tx="d", amount=90)
        r = self.one(history_row(records=""), destroyed=[late])
        self.assertEqual((r["exactness"], r["lower_bound_raw"], r["upper_bound_raw"]),
                         ("bounded", None, 90))
        r = self.one(history_row(records=""), destroyed=[late],
                     removed=[tron_event(block=250, ts=2500, tx="r")])
        self.assertEqual((r["exactness"], r["upper_bound_raw"]), ("unknown", None))

    def test_a_destruction_in_the_execution_block_needs_the_transaction_order(self):
        same = tron_event(block=200, ts=2000, tx="d", amount=40)
        with self.assertRaises(BA.Refusal):
            self.one(history_row(through=40), destroyed=[same])
        r = self.one(history_row(through=40), destroyed=[same],
                     tx_index={(200, "add"): 3, (200, "d"): 9})
        self.assertEqual((r["frozen_balance_raw"], r["destroyed_in_exec_block_raw"]), (40, 40))
        r = self.one(history_row(through=40), destroyed=[same],
                     tx_index={(200, "add"): 9, (200, "d"): 3})
        self.assertEqual((r["frozen_balance_raw"], r["destroyed_in_exec_block_raw"]), (0, 0))

    def test_a_class_from_bounds_needs_both_bounds_in_one_class(self):
        self.assertEqual(BA.bounds_class(2000 * U, 90000 * U), "1e3-1e5")
        self.assertEqual(BA.bounds_class(2000 * U, 200000 * U), "")
        self.assertEqual(BA.bounds_class(None, 500 * U), "")
        self.assertEqual(BA.bounds_class(0, 0), "zero")
        self.assertEqual(BA.bounds_class(0, 500 * U), "")


class HistoryTests(unittest.TestCase):
    def test_address_forms_convert_both_ways(self):
        usdt_hex = "0xa614f803b6fd780986a42c78ec9c7f77e6ded13c"
        self.assertEqual(FB.tron_b58(usdt_hex), FB.TRON_USDT)
        self.assertEqual(FB.tron_hex(FB.TRON_USDT), usdt_hex[2:])

    def test_a_transfer_in_two_stores_counts_once_and_repeats_in_one_store_count(self):
        row = ("x", 10, "A", "B", 5)
        keys, when = FB.merge_histories([[row, row, row], [row, row]])
        self.assertEqual((keys[("x", "A", "B", 5)], when[("x", "A", "B", 5)]), (3, 10))

    def test_running_net_is_cut_before_or_at_a_second(self):
        keys = {("x", "S", "A", 100): 1, ("y", "A", "R", 30): 1, ("z", "A", "A", 9): 1}
        when = {("x", "S", "A", 100): 10, ("y", "A", "R", 30): 20, ("z", "A", "A", 9): 20}
        times, running, _ = FB.summarise_history("A", keys, when)
        self.assertEqual((times, running), ([10, 20], [100, 70]))
        self.assertEqual(FB.net_at(times, running, 20, inclusive=False), 100)
        self.assertEqual(FB.net_at(times, running, 20, inclusive=True), 70)
        self.assertEqual(FB.net_at(times, running, 5, inclusive=True), 0)

    def test_a_repeated_block_of_an_interrupted_fetch_is_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.ndjson"
            lines = [{"a": "A", "x": "old", "t": 1, "f": "S", "o": "A", "v": "1"},
                     {"a": "A", "x": "new1", "t": 2, "f": "S", "o": "A", "v": "2"},
                     {"a": "A", "x": "new2", "t": 3, "f": "S", "o": "A", "v": "3"},
                     {"a": "B", "x": "other", "t": 3, "f": "S", "o": "B", "v": "3"}]
            path.write_text("".join(json.dumps(x) + "\n" for x in lines))
            rows, stale = FB.load_store("ident", path, {("ident", "A"): 2}, {"A"})
        self.assertEqual(([r[0] for r in rows["A"]], stale, "B" in rows),
                         (["new1", "new2"], 1, False))


class ReadPlanTests(unittest.TestCase):
    def test_each_read_is_planned_once_and_an_unpaired_freeze_gets_one_block(self):
        a = "0x" + "a" * 40
        freezes = [eth_freeze(a, "1", 100, 200), eth_freeze(a, "2", 100, 200),
                   {**eth_freeze("0x" + "b" * 40, "", None, 300)}]
        reads = FB.eth_reads(freezes)
        calls = [p[1] for m, p in reads if m == "eth_call"]
        self.assertEqual(sorted(calls), sorted([hex(99), hex(200), hex(300)]))
        self.assertEqual(len([1 for m, _ in reads if m == "eth_getBlockByNumber"]), 3)

    def test_only_a_full_word_or_a_full_header_is_an_answer(self):
        self.assertIsNone(FB.normalise("eth_call", "0x"))
        self.assertIsNone(FB.normalise("eth_call", None))
        self.assertEqual(FB.normalise("eth_call", "0x" + "AB" * 32), "0x" + "ab" * 32)
        self.assertIsNone(FB.normalise("eth_getBlockByNumber", {"number": "0x1"}))


def listing_row(tx, sender, to, amount, block=10, ts=100, label="Transfer", ret="SUCCESS",
                revert=0, token=None):
    return {"hash": tx, "block": block, "block_timestamp": ts * 1000, "from": sender, "to": to,
            "amount": str(amount), "event_type": label, "contract_ret": ret, "revert": revert,
            "id": token or FB.TRON_USDT}


class ListingPagingTests(unittest.TestCase):
    """A listing of `total` rows, one per second from second 1, newest first."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        self.saved = (FB.TS_PAGE, FB.TS_MAX_ROWS)
        FB.TS_PAGE, FB.TS_MAX_ROWS = 2, 8
        self.addCleanup(lambda: setattr(FB, "TS_PAGE", self.saved[0]))
        self.addCleanup(lambda: setattr(FB, "TS_MAX_ROWS", self.saved[1]))

    def listing(self, total, offline=False):
        def fetch(q):
            self.calls.append(q["start"])
            if q["start"] >= FB.TS_MAX_ROWS:
                return []                       # the silent empty page
            lo, hi = q["start_timestamp"] // 1000, q["end_timestamp"] // 1000
            rows = [listing_row("h%d" % s, "S", "A", s, ts=s)
                    for s in range(min(hi, total), max(lo, 1) - 1, -1)]
            return rows[q["start"]:q["start"] + q["limit"]]
        return FB.Tronscan(Path(self.tmp.name) / "pages.jsonl.gz", offline, fetch)

    def test_a_window_is_read_to_an_empty_page(self):
        rows, pages = self.listing(5).window("A", FB.TS_BOTH, 0, 100)
        self.assertEqual((len(rows), pages, self.calls), (5, 4, [0, 2, 4, 6]))

    def test_a_short_page_is_not_the_last_page(self):
        served = {0: [listing_row("a", "S", "A", 1)],
                  2: [listing_row("b", "S", "A", 2), listing_row("c", "S", "A", 4)]}
        ts = FB.Tronscan(Path(self.tmp.name) / "short.jsonl.gz", False,
                         lambda q: served.get(q["start"], []))
        rows, pages = ts.window("A", FB.TS_INCOMING, 0, 100)
        self.assertEqual((sorted(int(r["amount"]) for r in rows), pages), ([1, 2, 4], 3))

    def test_a_window_is_split_before_the_offset_that_is_answered_empty(self):
        rows, _ = self.listing(9).window("A", FB.TS_BOTH, 1, 16)
        self.assertEqual(sorted(int(r["amount"]) for r in rows), list(range(1, 10)))
        self.assertNotIn(FB.TS_MAX_ROWS, self.calls)

    def test_pages_are_replayed_offline_and_a_missing_page_is_an_error(self):
        first = self.listing(3).window("A", FB.TS_BOTH, 0, 100)
        self.calls.clear()
        again = self.listing(3, offline=True)
        self.assertEqual(again.window("A", FB.TS_BOTH, 0, 100), first)
        self.assertEqual(self.calls, [])
        with self.assertRaises(FB.NotCached):
            again.window("A", FB.TS_INCOMING, 0, 100)

    def test_blank_labels_are_transfers_and_failed_or_foreign_rows_are_not(self):
        rows = [dict(zip(FB.TS_ROW, (r[k] for k in FB.TS_ROW))) for r in (
            listing_row("a", "S", "A", 1), listing_row("b", "S", "A", 2, label=""),
            listing_row("c", "S", "A", 4, label="Approval"),
            listing_row("d", "S", "A", 8, ret="REVERT"), listing_row("e", "S", "A", 16, revert=1),
            listing_row("f", "S", "A", 32, token="other"))]
        kept, dropped = FB.usdt_transfers(rows)
        self.assertEqual((sum(r["value_raw"] for r in kept), dropped), (3, 4))


class HistoryComparisonTests(unittest.TestCase):
    def listed(self, *rows):
        return [{"tx_hash": x, "from": f, "to": o, "value_raw": v, "ts": t, "block": 1,
                 "event_type": "Transfer"} for x, f, o, v, t in rows]

    def test_identical_histories_match_transfer_by_transfer(self):
        local = {("x", "S", "A", 100): 1, ("y", "A", "R", 30): 2}
        when = {("x", "S", "A", 100): 10, ("y", "A", "R", 30): 20}
        c, diffs = FB.compare_history("A", 50, local, when, self.listed(
            ("x", "S", "A", 100, 10), ("y", "A", "R", 30, 20), ("y", "A", "R", 30, 20)))
        self.assertEqual((c["matched"], c["only_local"], c["only_listing"], diffs), (3, 0, 0, []))
        self.assertEqual((c["local_net_raw"], c["listing_net_raw"]), (40, 40))

    def test_an_inflow_the_local_history_lacks_is_listed_with_its_amount(self):
        local, when = {("x", "S", "A", 100): 1}, {("x", "S", "A", 100): 10}
        c, diffs = FB.compare_history("A", 50, local, when, self.listed(
            ("x", "S", "A", 100, 10), ("z", "S", "A", 7, 12)))
        self.assertEqual((c["only_listing"], c["listing_in_raw"] - c["local_in_raw"]), (1, 7))
        self.assertEqual([(d["only_in"], d["tx_hash"], d["value_raw"]) for d in diffs],
                         [("listing", "z", 7)])

    def test_a_repeat_the_listing_holds_once_is_a_difference(self):
        local, when = {("x", "S", "A", 5): 2}, {("x", "S", "A", 5): 10}
        c, diffs = FB.compare_history("A", 50, local, when, self.listed(("x", "S", "A", 5, 10)))
        self.assertEqual((c["matched"], c["only_local"], len(diffs)), (1, 1, 1))

    def test_local_rows_after_the_freeze_are_left_out(self):
        local = {("x", "S", "A", 100): 1, ("late", "S", "A", 9): 1}
        when = {("x", "S", "A", 100): 10, ("late", "S", "A", 9): 51}
        c, _ = FB.compare_history("A", 50, local, when, self.listed(("x", "S", "A", 100, 10)))
        self.assertEqual((c["only_local"], c["local_in_n"]), (0, 1))


def level(frozen=100, later=150, certain=19, block=20, kind="destruction", ts=900):
    return {"address": "T1", "tx_id": "1", "exec_block": 5, "exec_ts": 500,
            "frozen_balance_raw": frozen, "kind": kind, "level_raw": later,
            "level_block": block, "certain_block": certain, "level_ts": ts}


class InflowIdentityTests(unittest.TestCase):
    def test_frozen_balance_plus_later_inflows_is_the_later_level(self):
        self.assertEqual(BA.inflow_identity(level(), [(10, 20), (15, 30)]), ("holds", 0))

    def test_a_shortfall_is_what_no_listed_inflow_accounts_for(self):
        self.assertEqual(BA.inflow_identity(level(), [(10, 20)]), ("fails", 30))
        self.assertEqual(BA.inflow_identity(level(), [(10, 80)]), ("fails", -30))

    def test_an_inflow_in_the_block_of_the_level_may_fall_on_either_side(self):
        self.assertEqual(BA.inflow_identity(level(), [(10, 20), (20, 30), (20, 4)]),
                         ("holds_with_level_block", 0))
        self.assertEqual(BA.inflow_identity(level(), [(10, 50), (20, 4)]), ("holds", 0))
        self.assertEqual(BA.inflow_identity(level(), [(10, 20), (21, 30)]), ("fails", 30))

    def status(self, **over):
        return [{"address": "T1", "tx_id": "1", "kind": "destruction", "from_ts": "501",
                 "to_ts": "900", "level_block": "20", "requests": "1", "rows": "2",
                 "rows_not_transfers": "0", "rows_after_level": "0", "transfers": "2",
                 "complete": "1", "note": "", **over}]

    def transfers(self, *pairs):
        return [{"address": "T1", "tx_id": "1", "block": str(b), "value_raw": str(v)}
                for b, v in pairs]

    def test_every_target_is_tested_or_named_as_not_testable(self):
        c = BA.later_inflow_check([level()], self.transfers((10, 20), (15, 30)), self.status())
        self.assertEqual((c["tested"], c["holds"], c["fails"], c["not_testable"]), (1, 1, 0, 0))
        c = BA.later_inflow_check([level()], [], self.status(complete="0", transfers="0"))
        self.assertEqual(c["not_testable_reasons"], {"listing window incomplete": 1})
        c = BA.later_inflow_check([level()], [], self.status(to_ts="899", transfers="0"))
        self.assertEqual(c["not_testable_reasons"],
                         {"listing window is not the tested interval": 1})
        c = BA.later_inflow_check([level()], [], [])
        self.assertEqual((c["tested"], c["not_testable_reasons"]), (0, {"no listing window": 1}))

    def test_a_failure_is_listed_with_its_shortfall(self):
        c = BA.later_inflow_check([level()], self.transfers((10, 20)),
                                  self.status(transfers="1"))
        self.assertEqual((c["fails"], c["failures"][0]["shortfall_raw"]), (1, 30))

    def test_rows_that_do_not_belong_to_the_tested_freezes_are_refused(self):
        with self.assertRaises(BA.Refusal):
            BA.later_inflow_check([], self.transfers((10, 20)), [])
        with self.assertRaises(BA.Refusal):
            BA.later_inflow_check([level()], self.transfers((10, 20)), self.status())

    def not_exact(self, lower=None, upper=None):
        return [{"address": "T1", "tx_id": "1", "exec_block": 5, "exactness": "bounded",
                 "lower_bound_raw": lower, "upper_bound_raw": upper, "first_freeze": 1,
                 "mover": 0, "outflow_raw": 0}]

    def test_a_balance_is_counted_back_from_the_later_level(self):
        t = level(frozen=None)
        b = BA.backward_balances([t], self.not_exact(lower=90, upper=150),
                                 self.transfers((10, 20), (15, 30)), self.status())
        self.assertEqual((b["resolved"], b["values"][0]["balance_raw"],
                          b["within_the_published_bounds"]), (1, 100, 1))
        b = BA.backward_balances([t], self.not_exact(lower=140), self.transfers((10, 20)),
                                 self.status(transfers="1"))
        self.assertEqual((b["resolved"], b["within_the_published_bounds"],
                          len(b["outside_the_published_bounds"])), (0, 0, 1))

    def test_no_balance_is_counted_back_across_an_inflow_in_the_level_block(self):
        b = BA.backward_balances([level(frozen=None)], self.not_exact(),
                                 self.transfers((10, 20), (20, 5)), self.status())
        self.assertEqual((b["resolved"], b["not_resolved"]),
                         (0, {"an inflow in the block of the level": 1}))

    def test_a_negative_count_back_is_reported_not_used(self):
        b = BA.backward_balances([level(frozen=None, later=10)], self.not_exact(),
                                 self.transfers((10, 20)), self.status(transfers="1"))
        self.assertEqual((b["resolved"], len(b["negative"])), (0, 1))


class CohortDescriptionTests(unittest.TestCase):
    T0 = 1736000000      # 2025-01-04 14:13:20 UTC

    def row(self, address, exactness="exact_history", frozen=100 * U, lower=None):
        exact = exactness == "exact_history"
        return {"address": address, "tx_id": "1", "exec_block": 10, "exec_ts": self.T0,
                "exactness": exactness, "frozen_balance_raw": frozen if exact else None,
                "destroyed_in_exec_block_raw": 0, "outflow_raw": 30 * U,
                "balance_before_submission_raw": 120 * U if exact else None,
                "lower_bound_raw": lower, "upper_bound_raw": None}

    def described(self, compared=("E",)):
        """A reaches its head level with three inflows, D equals its level, E has none."""
        rows = [self.row("A"), self.row("D"), self.row("E"),
                self.row("B", "bounded", lower=4 * U), self.row("C", "unknown")]
        events = {"AddedBlackList": [{"address": a, "block": 10, "ts": self.T0}
                                     for a in "ABCDE"]}
        end = self.T0 + 300000
        levels = [{"address": a, "tx_id": "1", "kind": "head", "level_raw": v * U,
                   "exec_ts": self.T0, "level_ts": end, "level_block": 99, "certain_block": 90,
                   "frozen_balance_raw": 100 * U} for a, v in (("A", 123), ("D", 100))]
        transfers = [{"address": "A", "tx_id": "1", "ts": str(self.T0 + s), "block": "50",
                      "value_raw": str(v * U)} for s, v in ((3600, 5), (50000, 7), (200000, 11))]
        windows = [{"address": "A", "tx_id": "1", "complete": "1", "from_ts": str(self.T0 + 1),
                    "to_ts": str(end), "level_block": "99"}]
        same = [{"address": a, "tx_id": "1", "complete": "1", "only_local": "0",
                 "only_listing": "0"} for a in compared]
        back = {"values": [{"address": "B", "tx_id": "1", "exec_ts": self.T0, "kind": "head",
                            "balance_raw": 9 * U}]}
        return BA.external_total_candidates(rows, events, levels, transfers, back, windows, same)

    def test_transfers_after_the_freeze_are_cut_at_the_day_end_and_at_24_hours(self):
        jan = self.described()["received_after_the_freeze"]["by_month"]["Jan"]
        self.assertEqual((jan["addresses"], jan["balance_at_the_end_of_the_freezing_block_usdt"],
                          jan["received_by_the_end_of_the_utc_day_usdt"],
                          jan["received_within_24_hours_usdt"],
                          jan["received_up_to_the_later_level_usdt"]), (3, 300.0, 5.0, 12.0, 23.0))

    def test_other_measures_and_the_addresses_without_an_exact_balance(self):
        e = self.described()
        self.assertEqual(e["other_measures_of_the_exact_cohort"], {
            "balance_before_submission_usdt": 360.0, "funds_at_stake_usdt": 390.0,
            "destroyed_amount_where_later_destroyed_else_end_of_block_usdt": 300.0})
        n = e["addresses_without_an_exact_balance"]
        self.assertEqual((n["addresses"], n["counted_back_from_a_later_level"],
                          n["counted_back_usdt"]), (2, 1, 9.0))
        self.assertEqual([(x["address"], x["class"]) for x in n["not_resolved"]],
                         [("C", "unknown")])

    def test_each_exact_address_is_verified_one_way_or_the_block_is_refused(self):
        self.assertEqual(self.described()["exact_cohort_verification"], {
            "addresses": 3, "equal_a_later_level": 1, "reach_it_with_listed_inflows": 1,
            "compared_transfer_by_transfer": 1})
        with self.assertRaises(BA.Refusal):
            self.described(compared=())

    def test_an_offline_replay_without_its_pages_reports_and_writes_nothing(self):
        self.assertTrue(FB.not_cached([FB.NotCached("x"), ([], 1)], "histories",
                                      FB.TS_HISTORY_CACHE))
        self.assertFalse(FB.not_cached([([], 1)], "histories", FB.TS_HISTORY_CACHE))


def exact_row(address, rows, block=10, frozen=5, ts=1600000000, tx_id="1"):
    return {"address": address, "tx_id": tx_id, "exactness": "exact_history",
            "exec_block": block, "exec_ts": ts, "history_rows": rows,
            "frozen_balance_raw": frozen}


class CompletenessSampleTests(unittest.TestCase):
    TESTED = [{"address": "BIG", "tx_id": "1"}]     # later levels: only BIG has one

    def tables(self):
        rows = [exact_row("A%03d" % i, i % 3) for i in range(200)]
        rows.append(exact_row("BIG", 5000, frozen=BA.LARGE_RAW, ts=1750000000))
        rows.append(exact_row("NEW", 50000, ts=1750000000))
        rows.append({**exact_row("LOW", 5), "exactness": "bounded"})
        return {"rows": rows}

    def test_strata_include_their_upper_edge(self):
        self.assertEqual([BA.stratum(n) for n in (0, 1, 10, 11, 100, 101, 1000, 1001)],
                         ["0", "1-10", "1-10", "11-100", "11-100", "101-1000", "101-1000",
                          ">1000"])

    def test_the_sample_is_fixed_by_the_seed_and_capped_per_stratum(self):
        a = BA.completeness_targets(self.tables(), [], self.TESTED)
        self.assertEqual(a, BA.completeness_targets(self.tables(), [], self.TESTED))
        sample = [t for t in a if "sample" in t["reason"]]
        self.assertEqual(sum(1 for t in sample if t["stratum"] == "0"), BA.SAMPLE_PER_STRATUM)
        self.assertEqual(sum(1 for t in sample if t["stratum"] == "1-10"), BA.SAMPLE_PER_STRATUM)
        self.assertNotIn("LOW", {t["address"] for t in a})

    def test_large_untested_and_failing_freezes_are_always_compared(self):
        a = {t["address"]: t["reason"] for t in BA.completeness_targets(
            self.tables(), [("A001", "1")], self.TESTED)}
        self.assertIn(a["BIG"], ("sample+large_2025", "large_2025"))
        self.assertIn("no_later_level_2025", a["NEW"].split("+"))
        self.assertNotIn("no_later_level_2025", a.get("A000", ""))
        self.assertIn("inflow_identity_fails", a["A001"])

    def compared(self, t, **over):
        return {"address": t["address"], "tx_id": t["tx_id"], "complete": "1", "requests": "1",
                "listing_rows_not_transfers": "0", "matched": "4", "only_local": "0",
                "only_listing": "0", "local_net_raw": "7", "listing_net_raw": "7",
                "local_in_n": "2", "local_in_raw": "9", "listing_in_n": "2",
                "listing_in_raw": "9", **over}

    def test_a_comparison_must_cover_exactly_the_selected_freezes(self):
        targets = BA.completeness_targets(self.tables(), [], self.TESTED)
        history = {(t["address"], t["tx_id"], t["exec_block"]): {"net_through_exec_raw": "7"}
                   for t in targets}
        rows = [self.compared(t) for t in targets]
        c = BA.completeness_check(targets, rows, [], history, [])
        self.assertEqual((c["all"]["compared"], c["all"]["identical"], c["all"]["differing"]),
                         (len(targets), len(targets), 0))
        self.assertEqual(c["local_side_equals_history_table"], len(targets))
        with self.assertRaises(BA.Refusal):
            BA.completeness_check(targets, rows[1:], [], history, [])

    def test_a_differing_history_is_listed_and_must_be_in_the_difference_file(self):
        targets = BA.completeness_targets(self.tables(), [], self.TESTED)
        history = {(t["address"], t["tx_id"], t["exec_block"]): {"net_through_exec_raw": "7"}
                   for t in targets}
        rows = [self.compared(t) for t in targets]
        rows[0].update(only_listing="1", listing_net_raw="9")
        diff = [{"address": rows[0]["address"], "tx_id": rows[0]["tx_id"], "only_in": "listing"}]
        c = BA.completeness_check(targets, rows, diff, history, [])
        self.assertEqual((c["all"]["differing"], c["all"]["net_flow_equal"]),
                         (1, len(targets) - 1))
        self.assertEqual(c["differing"][0]["listing_net_minus_local_net_usdt"], 2 / U)
        with self.assertRaises(BA.Refusal):
            BA.completeness_check(targets, rows, [], history, [])


class ArtefactTests(unittest.TestCase):
    """The committed artefact against the committed tables and against its own generator."""

    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(BA.OUT_JSON.read_text())
        cls.tables = {}
        for chain, path in BA.OUT_CSV.items():
            with open(path, newline="") as f:
                cls.tables[chain] = list(csv.DictReader(f))

    def test_definitions_and_classes_are_the_constants_of_the_generator(self):
        self.assertEqual(self.doc["definitions"], BA.DEFINITIONS)
        self.assertEqual(self.doc["size_classes"], BA.SIZE_CLASSES)
        self.assertEqual(self.doc["exactness"], BA.EXACTNESS)

    def test_inputs_are_the_files_on_disk(self):
        for path, digest in self.doc["inputs"].items():
            self.assertEqual(BA.sha256_of(ROOT / path), digest, path)

    def test_totals_are_the_sums_of_the_tables(self):
        for chain in ("eth", "tron"):
            rows = [r for r in self.tables[chain] if r["tx_id"] and r["frozen_balance_raw"]]
            res = self.doc["results"][chain]
            self.assertEqual(len(rows), res["freezes"])
            self.assertEqual(sum(int(r["funds_at_stake_raw"]) for r in rows),
                             res["funds_at_stake_raw"])
            self.assertEqual(sum(int(r["outflow_raw"]) for r in rows), res["outflow_raw"])
            self.assertEqual(res["share_left_overall"],
                             round(res["outflow_raw"] / res["funds_at_stake_raw"], 6))
            for r in rows:
                self.assertEqual(int(r["funds_at_stake_raw"]),
                                 int(r["outflow_raw"]) + int(r["frozen_balance_raw"]))

    def test_outflows_are_those_of_the_exact_outflow_artefact(self):
        exact = json.loads((ROOT / "results/exact_outflows.json").read_text())["chains"]
        for chain in ("eth", "tron"):
            paired = [r for r in self.tables[chain] if r["tx_id"]]
            self.assertEqual(len(paired), exact[chain]["freezes"])
            self.assertEqual(sum(int(r["outflow_raw"]) for r in paired),
                             exact[chain]["gross_outflow_raw"])
            self.assertEqual(sum(int(r["mover"]) for r in paired), exact[chain]["movers"])

    def test_every_first_freeze_address_has_one_row_and_exact_ones_a_size_class(self):
        for chain in ("eth", "tron"):
            first = [r for r in self.tables[chain] if r["first_freeze"] == "1"]
            counts = self.doc["size_class_counts"][chain]
            self.assertEqual(len(first), len({r["address"] for r in self.tables[chain]}))
            self.assertEqual(len(first), counts["first_freeze_addresses"])
            for r in first:
                exact = r["exactness"] in ("exact_archive", "exact_history")
                self.assertEqual(bool(r["size_class"]), exact)
                if exact:
                    self.assertEqual(r["size_class"], BA.size_class(int(r["frozen_balance_raw"])))
            for label in BA.SIZE_LABELS:
                self.assertEqual(sum(1 for r in first if r["size_class"] == label),
                                 counts["size_class"][label])
            self.assertEqual(sum(counts["size_class"].values()) + counts["without_size_class"],
                             len(first))

    def test_tron_classes_cover_every_paired_freeze(self):
        cov = self.doc["coverage"]["tron"]
        self.assertEqual(sum(cov["by_exactness"].values()), cov["paired_freezes"])
        self.assertEqual(cov["by_exactness"]["exact_history"],
                         self.doc["results"]["tron"]["freezes"])
        for r in self.tables["tron"]:
            if r["exactness"] != "exact_history":
                self.assertEqual((r["frozen_balance_raw"], r["size_class"]), ("", ""))

    def test_every_exact_freeze_with_a_higher_later_level_is_in_the_inflow_identity(self):
        c = self.doc["checks"]["tron"]
        i = c["inflows_after_the_freeze"]
        self.assertEqual(i["freezes_with_a_higher_later_level"],
                         c["later_level_against_exact_balance"]["later_level_larger"])
        self.assertEqual(i["tested"] + i["not_testable"], i["freezes_with_a_higher_later_level"])
        self.assertEqual(i["holds"] + i["fails"], i["tested"])
        self.assertEqual(len(i["failures"]), i["fails"])

    def test_inflow_file_holds_what_its_status_reports_inside_each_window(self):
        with open(FB.LATER_STATUS, newline="") as f:
            status = {(s["address"], s["tx_id"]): s for s in csv.DictReader(f)}
        held = {}
        with open(FB.LATER_INFLOWS, newline="") as f:
            for x in csv.DictReader(f):
                s = status[(x["address"], x["tx_id"])]
                self.assertTrue(int(s["from_ts"]) <= int(x["ts"]) <= int(s["to_ts"]))
                self.assertLessEqual(int(x["block"]), int(s["level_block"]))
                held[(x["address"], x["tx_id"])] = held.get((x["address"], x["tx_id"]), 0) + 1
        for key, s in status.items():
            self.assertEqual(int(s["transfers"]), held.get(key, 0), key)

    def test_history_comparison_covers_the_seeded_sample_and_every_large_2025_freeze(self):
        h = self.doc["checks"]["tron"]["history_against_second_listing"]
        for label, _ in BA.STRATA:
            self.assertEqual(h["sample_by_stratum"][label]["freezes"], BA.SAMPLE_PER_STRATUM)
        large = sum(1 for r in self.tables["tron"] if r["exactness"] == "exact_history"
                    and int(r["frozen_balance_raw"]) >= BA.LARGE_RAW
                    and time.gmtime(int(r["exec_ts"])).tm_year == BA.LARGE_YEAR)
        self.assertEqual(h["by_reason"]["large_2025"]["freezes"], large)
        self.assertEqual(h["all"]["compared"], h["all"]["identical"] + h["all"]["differing"])
        self.assertEqual(len(h["differing"]), h["all"]["differing"])

    def test_counted_back_balances_do_not_enter_the_published_tables(self):
        b = self.doc["checks"]["tron"]["balance_counted_back_from_a_later_level"]
        table = {(r["address"], r["tx_id"]): r for r in self.tables["tron"]}
        self.assertEqual(len(b["values"]), b["resolved"])
        for v in b["values"]:
            r = table[(v["address"], v["tx_id"])]
            self.assertEqual((r["frozen_balance_raw"], r["size_class"]), ("", ""))
            self.assertEqual(r["exactness"], v["published_class"])

    def test_cohort_description_is_built_from_the_tables_and_adds_up(self):
        e = self.doc["checks"]["tron"]["external_total_candidates"]
        self.assertTrue(e["status"].startswith("description, not explanation"))
        r = e["received_after_the_freeze"]
        whole = r["exact_cohort"]
        self.assertEqual(sum(m["addresses"] for m in r["by_month"].values()), whole["addresses"])
        for k in whole:
            if k.endswith("_usdt"):
                self.assertAlmostEqual(sum(m[k] for m in r["by_month"].values()), whole[k], 4)
        self.assertLessEqual(whole["received_by_the_end_of_the_utc_day_usdt"],
                             whole["received_up_to_the_later_level_usdt"])
        self.assertLessEqual(whole["received_within_24_hours_usdt"],
                             whole["received_up_to_the_later_level_usdt"])
        self.assertEqual(r["addresses_with_a_later_level"]
                         + r["addresses_without_a_later_level_no_transfers_read"],
                         whole["addresses"])
        n = e["addresses_without_an_exact_balance"]
        self.assertEqual(n["addresses"] + whole["addresses"], e["cohort_addresses"])
        self.assertEqual(len(n["counted_back"]) + len(n["not_resolved"]), n["addresses"])
        self.assertAlmostEqual(sum(v["balance_usdt"] for v in n["counted_back"]),
                               n["counted_back_usdt"], 4)
        v = e["exact_cohort_verification"]
        self.assertEqual(v["addresses"], whole["addresses"])
        self.assertEqual(v["equal_a_later_level"] + v["reach_it_with_listed_inflows"]
                         + v["compared_transfer_by_transfer"], v["addresses"])
        self.assertEqual(v["equal_a_later_level"] + v["reach_it_with_listed_inflows"],
                         r["addresses_with_a_later_level"])

    def test_generator_does_not_read_the_listing_page_caches(self):
        self.assertFalse({FB.TS_LATER_CACHE, FB.TS_HISTORY_CACHE} & set(BA.INPUTS))
        for path in self.doc["inputs"]:
            self.assertNotIn("tronscan_", path)
        self.assertEqual(self.doc["method"]["reproduction"], BA.REPRODUCTION)

    def test_report_is_the_rendering_of_the_artefact(self):
        self.assertEqual(BA.markdown(self.doc), BA.OUT_MD.read_text())

    def test_a_rebuild_reproduces_the_artefact_and_the_tables(self):
        doc, tables = BA.build()
        self.assertEqual(json.dumps(doc, indent=1) + "\n", BA.OUT_JSON.read_text())
        for chain, fields in (("eth", BA.ETH_FIELDS), ("tron", BA.TRON_FIELDS)):
            self.assertEqual([{k: str(v) for k, v in r.items()}
                              for r in BA.csv_rows(tables[chain], fields)], self.tables[chain])


if __name__ == "__main__":
    unittest.main()

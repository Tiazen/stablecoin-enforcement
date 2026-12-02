import importlib.util
import unittest
from pathlib import Path


def load(name):
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parents[1] / f"scripts/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


EO = load("exact_outflows")
FX = load("fetch_exact_outflows")


def freeze(address="A", tx_id="1", submit=(100, 5, 12), execute=(200, 3, 7), logs=0, complete=1,
           submit_ts=1000, exec_ts=1600):
    return {"chain": "eth", "address": address, "tx_id": tx_id,
            "submit_block": submit[0], "submit_tx_index": submit[1], "submit_log_index": submit[2],
            "submit_ts": submit_ts,
            "exec_block": execute[0], "exec_tx_index": execute[1], "exec_log_index": execute[2],
            "exec_ts": exec_ts, "from_block": submit[0], "to_block": execute[0],
            "requests": 1, "attempts": 1, "logs": logs, "complete": complete,
            "xcheck_source": "", "xcheck_logs": "", "xcheck_match": "", "note": "cap"}


def log(pos, value, address="A", tx_id="1", ts=1300, tx_hash=None):
    return {"address": address, "tx_id": tx_id, "block": pos[0], "tx_index": pos[1],
            "log_index": pos[2], "tx_hash": tx_hash or "h%d_%d" % (pos[0], pos[2]), "ts": ts,
            "to": "B", "value_raw": value}


def measured(status, logs):
    by = {}
    for lg in logs:
        by.setdefault((lg["address"], lg["tx_id"]), []).append(lg)
    for s in status:
        s["logs"] = len(by.get((s["address"], s["tx_id"]), []))
    return EO.measure(status, by)


class WindowTests(unittest.TestCase):
    def test_submission_block_is_split_at_the_submission_log(self):
        r, = measured([freeze()], [
            log((100, 4, 11), 1_000_000, ts=1000),   # earlier transaction of the block
            log((100, 5, 11), 2_000_000, ts=1000),   # same transaction, before the Submission log
            log((100, 5, 13), 4_000_000, ts=1000),   # same transaction, after it
            log((100, 6, 20), 8_000_000, ts=1000),   # later transaction of the block
        ])
        self.assertEqual((r["out_raw"], r["transfers"]), (12_000_000, 2))
        self.assertEqual((r["before_raw"], r["before_n"]), (3_000_000, 2))
        # both published rules drop the whole submission block
        self.assertEqual((r["rule_block_raw"], r["rule_ts_raw"]), (0, 0))

    def test_execution_block_is_split_at_the_blacklist_log(self):
        r, = measured([freeze()], [
            log((200, 2, 6), 1_000_000, ts=1600),    # earlier transaction of the block
            log((200, 3, 6), 2_000_000, ts=1600),    # same transaction, before AddedBlackList
            log((200, 3, 8), 4_000_000, ts=1600),    # same transaction, after it
            log((200, 9, 30), 8_000_000, ts=1600),   # later transaction of the block
        ])
        self.assertEqual((r["out_raw"], r["transfers"]), (3_000_000, 2))
        self.assertEqual((r["after_raw"], r["after_n"]), (12_000_000, 2))
        # both published rules take the whole execution block
        self.assertEqual((r["rule_block_raw"], r["rule_ts_raw"]), (15_000_000, 15_000_000))

    def test_submission_and_execution_in_one_block(self):
        r, = measured([freeze(submit=(100, 5, 12), execute=(100, 9, 30), exec_ts=1000)], [
            log((100, 5, 11), 1, ts=1000), log((100, 7, 20), 2, ts=1000),
            log((100, 9, 31), 4, ts=1000)])
        self.assertEqual((r["before_raw"], r["out_raw"], r["after_raw"]), (1, 2, 4))
        self.assertEqual((r["same_block"], r["mover"], r["window_s"]), (1, 1, 0))

    def test_zero_value_transfer_is_counted_but_makes_no_mover(self):
        recs = measured([freeze("A", "1"), freeze("C", "2")],
                        [log((150, 0, 0), 0), log((150, 0, 0), 0, "C", "2"),
                         log((151, 0, 0), 7, "C", "2")])
        self.assertEqual([(r["mover"], r["transfers"], r["zero_value"]) for r in recs],
                         [(0, 0, 1), (1, 1, 1)])
        s = EO.summarise(recs)
        self.assertEqual((s["movers"], s["transfers"], s["zero_value_transfers"],
                          s["freezes_with_only_zero_value_transfers"], s["gross_outflow_raw"]),
                         (1, 1, 2, 1, 7))

    def test_repeated_freeze_of_one_address_keeps_each_window_apart(self):
        first = freeze("A", "1", submit=(100, 0, 0), execute=(200, 0, 0), exec_ts=1600)
        second = freeze("A", "2", submit=(300, 0, 0), execute=(400, 0, 0),
                        submit_ts=5000, exec_ts=5000 + 8 * 86400)
        recs = measured([first, second], [log((150, 1, 1), 10, "A", "1"),
                                          log((350, 1, 1), 0, "A", "2", ts=6000)])
        self.assertEqual([(r["tx_id"], r["out_raw"], r["mover"]) for r in recs],
                         [("1", 10, 1), ("2", 0, 0)])
        s = EO.summarise(recs)
        self.assertEqual((s["freezes"], s["distinct_addresses"], s["movers"]), (2, 1, 1))
        self.assertEqual({b["bucket"]: (b["freezes"], b["movers"]) for b in s["by_window_bucket"]},
                         {"<1min": (0, 0), "1min-1h": (1, 1), "1-24h": (0, 0), "1-7d": (0, 0),
                          ">7d": (1, 0)})

    def test_bucket_edges_are_lower_closed(self):
        self.assertEqual([EO.bucket(w) for w in (0, 59, 60, 3599, 3600, 86400, 604800)],
                         ["<1min", "<1min", "1min-1h", "1min-1h", "1-24h", "1-7d", ">7d"])


class AccountingTests(unittest.TestCase):
    def recs(self):
        return measured([freeze("A", "1"), freeze("C", "2")], [
            log((100, 4, 11), 1_000_000, ts=1000),             # submission block, before the log
            log((100, 6, 20), 2_000_000, ts=1000),             # submission block, in window
            log((150, 0, 0), 0), log((150, 0, 1), 4_000_000),  # interior: zero and positive
            log((200, 2, 6), 8_000_000, ts=1600),              # execution block, in window
            log((200, 9, 30), 16_000_000, ts=1600),            # execution block, after the log
            log((200, 2, 6), 32_000_000, "C", "2", ts=1600)])  # C moves only in its execution block

    def test_every_fetched_log_falls_in_exactly_one_class(self):
        p = EO.partition(self.recs())
        self.assertEqual({k: v["logs"] for k, v in p.items() if isinstance(v, dict)},
                         {"inside_window_positive_value": 4, "inside_window_zero_value": 1,
                          "boundary_block_before_submission_log": 1,
                          "boundary_block_after_blacklist_log": 1, "other": 0})
        self.assertEqual((p["fetched_in_block_range"], p["sum_of_classes"],
                          p["classes_sum_to_fetched"]), (7, 7, True))
        self.assertEqual((p["inside_window_positive_value"]["raw"],
                          p["boundary_block_before_submission_log"]["raw"],
                          p["boundary_block_after_blacklist_log"]["raw"]),
                         (46_000_000, 1_000_000, 16_000_000))

    def test_timestamp_placement_takes_a_boundary_block_whole_or_not_at_all(self):
        b = EO.placements(self.recs())
        self.assertEqual((b["ledger_position"]["movers"], b["ledger_position"]["transfers"],
                          b["ledger_position"]["gross_outflow_raw"]), (2, 4, 46_000_000))
        got = {k: (v["movers"], v["transfers"], v["zero_value_transfers"],
                   v["change_from_ledger_position"]["gross_outflow_raw"],
                   v["change_from_ledger_position"]["freezes_losing_mover_status"])
               for k, v in b["block_timestamp"].items()}
        self.assertEqual(got, {
            "submission_block_out_execution_block_in": (2, 4, 1, 14_000_000, 0),
            "both_boundary_blocks_in": (2, 6, 1, 17_000_000, 0),
            "both_boundary_blocks_out": (1, 1, 1, -42_000_000, 1),
            "submission_block_in_execution_block_out": (1, 3, 1, -39_000_000, 1)})
        self.assertTrue(b["block_timestamp"][EO.EARLIER_PLACEMENT]["rule_of_the_earlier_tables"])

    def test_rounded_rows_need_not_add_to_the_rounded_total(self):
        s = {"gross_outflow_raw": 30_000_000_000,
             "by_window_bucket": [{"bucket": "a", "gross_outflow_raw": 14_000_000_000},
                                  {"bucket": "b", "gross_outflow_raw": 16_000_000_000}]}
        r = EO.display_rounding(s)
        self.assertTrue(r["buckets_add_to_total_in_base_units"])
        self.assertEqual((r["million_usdt_2dp"]["sum_of_rounded_buckets"],
                          r["million_usdt_2dp"]["rounded_total"],
                          r["million_usdt_2dp"]["difference"]), (0.03, 0.03, 0.0))
        s["by_window_bucket"][0]["gross_outflow_raw"] = 4_000_000_000
        s["by_window_bucket"][1]["gross_outflow_raw"] = 4_000_000_000
        s["gross_outflow_raw"] = 8_000_000_000
        r = EO.display_rounding(s)
        self.assertEqual((r["sum_of_buckets_raw"], r["million_usdt_2dp"]["sum_of_rounded_buckets"],
                          r["million_usdt_2dp"]["rounded_total"]), (8_000_000_000, 0.0, 0.01))


class RefusalTests(unittest.TestCase):
    def test_incomplete_status_row_blocks_every_total(self):
        with self.assertRaises(EO.Incomplete) as e:
            measured([freeze("A", "1"), freeze("C", "2", complete=0)], [log((150, 0, 0), 5)])
        self.assertIn("1 of 2", str(e.exception))

    def test_log_count_must_match_the_status_row(self):
        s = freeze()
        with self.assertRaises(EO.Incomplete):
            EO.measure([dict(s, logs=2)], {("A", "1"): [log((150, 0, 0), 5)]})

    def test_logs_without_a_status_row_are_refused(self):
        with self.assertRaises(EO.Incomplete):
            EO.measure([freeze()], {("Z", "9"): [log((150, 0, 0), 5, "Z", "9")]})


class ReconcileTests(unittest.TestCase):
    def test_reasons_follow_from_the_published_rule_on_exact_logs(self):
        status = [freeze("A", "1"), freeze("C", "2"), freeze("D", "3"), freeze("E", "4"),
                  freeze("F", "5")]
        logs = [log((100, 6, 20), 5_000_000, "A", "1", ts=1000),   # submission block, in window
                log((150, 0, 0), 2_000_000, "C", "2"), log((160, 0, 0), 1_000_000, "D", "3"),
                log((170, 0, 0), 4_000_000, "E", "4", tx_hash="e1"),
                log((180, 0, 0), 8_000_000, "F", "5", tx_hash="f1")]
        recs = measured(status, logs)

        def pub(subset, raw, flagged=False, history=()):
            return {"subset": subset, "raw": raw, "txs": 0, "flagged_cap": flagged,
                    "history": list(history)}
        published = {
            ("A", 1000, 1600): pub("covered", 0),
            ("C", 1000, 1600): pub("covered", 0, flagged=True),
            ("D", 1000, 1600): pub("recovered", 1_000_000, history=[(1300, "h160_0", True)]),
            # history stops before the in-window transfer at ts 1300, and nothing flagged it
            ("E", 1000, 1600): pub("recovered", 0, history=[(900, "old", True)]),
            # history runs past the transfer yet lacks it
            ("F", 1000, 1600): pub("covered", 0, history=[(1500, "other", False)])}
        rec = EO.reconcile("eth", recs, published)
        self.assertEqual({c["address"]: c["reason"] for c in rec["changed_freezes"]},
                         {"A": "boundary: same-block ordering",
                          "C": "row cap, flagged as lower bound",
                          "E": "history truncated, not flagged", "F": "source rows"})
        self.assertEqual((rec["published"]["movers"], rec["exact"]["movers"],
                          rec["delta"]["gross_outflow_usdt"], rec["sum_of_listed_deltas_usdt"],
                          rec["freezes_unchanged"]), (1, 5, 19.0, 19.0, 1))
        # A differs only inside the submission block, which the timestamp rule cannot see
        sc = rec["source_comparison"]
        self.assertEqual((sc["freezes_identical"], sc["tx_absent_from_published_source"],
                          sc["tx_absent_from_exact"]), (2, 3, 0))


class FakeCache:
    def __init__(self):
        self.d = {}

    def get(self, k):
        return self.d.get(k)

    def put(self, k, v, attempts):
        self.d[k] = {"k": k, "attempts": attempts, "v": v}
        return self.d[k]


def eth_log(block, index):
    return {"blockNumber": hex(block), "logIndex": hex(index) if index else "0x",
            "transactionHash": "0xT%d" % block, "transactionIndex": "0x"}


class PagingTests(unittest.TestCase):
    def setUp(self):
        self.real, self.page = FX.etherscan, FX.ETH_PAGE
        FX.ETH_PAGE = 3

    def tearDown(self):
        FX.etherscan, FX.ETH_PAGE = self.real, self.page

    def serve(self, chain):
        def fake(params, key, thr):
            self.asked.append(params["fromBlock"])
            hits = [lg for lg in chain if params["fromBlock"] <= int(lg["blockNumber"], 16)
                    <= params["toBlock"]]
            return hits[:FX.ETH_PAGE], 1
        self.asked = []
        FX.etherscan = fake

    def test_page_resumes_from_the_last_block_seen_and_dedupes(self):
        # blocks 11 and 12 each straddle a page boundary; log index 0 arrives as "0x"
        chain = [eth_log(10, 4), eth_log(10, 5), eth_log(11, 0), eth_log(11, 1), eth_log(12, 2)]
        self.serve(chain)
        logs, requests, attempts = FX.eth_logs(FakeCache(), "k", None, "0xusdt", {}, 10, 20)
        self.assertEqual(self.asked, [10, 11, 12])
        self.assertEqual([(FX.hexint(g["blockNumber"]), FX.hexint(g["logIndex"])) for g in logs],
                         [(10, 4), (10, 5), (11, 0), (11, 1), (12, 2)])
        self.assertEqual((requests, attempts), (3, 3))

    def test_full_page_inside_one_block_fails_loudly(self):
        self.serve([eth_log(10, i) for i in range(5)])
        with self.assertRaises(FX.FetchError):
            FX.eth_logs(FakeCache(), "k", None, "0xusdt", {}, 10, 20)


class TronAcceptanceTests(unittest.TestCase):
    CANARY = {"block": 50, "tx_index": 2, "log_index": 9, "tx": "aa", "topic1": "0xs"}

    def answer(self, tx_index=2):
        return [{"transactionHash": "0xaa", "logIndex": "0x9", "blockNumber": hex(50),
                 "transactionIndex": hex(tx_index), "address": "0x" + FX.TRON_USDT,
                 "topics": ["0x" + FX.T_TRANSFER, "0xs", "0xr"]}]

    def test_empty_answer_is_not_evidence_of_no_transfers(self):
        self.assertEqual(FX.accept([], [self.CANARY], set()), "canary missing")
        self.assertIsNone(FX.accept(self.answer(), [self.CANARY], set()))

    def test_missing_boundary_log_rejects_the_answer(self):
        need = {("bb", FX.TRON_USDT, FX.T_ADDED, FX.pad("ab"))}
        self.assertEqual(FX.accept(self.answer(), [self.CANARY], need), "boundary log missing")

    def test_position_disagreement_with_receipts_raises(self):
        with self.assertRaises(FX.FetchError):
            FX.accept(self.answer(tx_index=3), [self.CANARY], set())

    def test_ranges_share_their_edge_blocks(self):
        self.assertEqual(FX.cut(0, 12, span=5), [(0, 5), (5, 10), (10, 12)])
        self.assertEqual(FX.cut(7, 7, span=5), [(7, 7)])
        self.assertEqual(FX.union([(5, 9), (1, 5), (11, 12)]), [(1, 9), (11, 12)])


def their(address, tx_id, transfers, complete="1", ended=None, span=(1000, 1600), note="",
          after_short=0):
    return {"address": address, "tx_id": tx_id, "from_ts": str(span[0]), "to_ts": str(span[1]),
            "requests": "3", "attempts": "3", "rows": str(transfers), "transfers": str(transfers),
            "pages_with_rows": "1", "short_pages_followed_by_rows": str(int(bool(after_short))),
            "rows_after_a_short_page": str(after_short), "rows_after_an_empty_page": "0",
            "empty_pages_at_end": str(EO.TRONSCAN_END_EMPTY if ended is None else ended),
            "complete": complete, "note": note}


def seen(lg, **change):
    """The other provider's row for one of our logs: no position inside the block."""
    r = {k: lg[k] for k in ("address", "tx_id", "block", "tx_hash", "ts", "to", "value_raw")}
    return dict(r, event_type="Transfer", **change)


class ProviderTests(unittest.TestCase):
    def check(self, status, ours, their_status, their_rows):
        group = lambda rows: {k: [r for r in rows if (r["address"], r["tx_id"]) == k]
                              for k in {(r["address"], r["tx_id"]) for r in rows}}
        return EO.provider_check(status, group(ours), their_status, group(their_rows))

    def test_agreement_is_transfer_by_transfer_and_boundary_blocks_are_reported_apart(self):
        a1, a2 = log((150, 0, 0), 5), log((100, 4, 11), 7, ts=1000)   # a2: before the Submission log
        c1 = log((160, 0, 0), 9, "C", "2")
        x = self.check([freeze("A", "1"), freeze("C", "2"), freeze("D", "3")], [a1, a2, c1],
                       [their("A", "1", 2), their("C", "2", 1), their("D", "3", 0)],
                       [seen(a1), seen(a2), seen(c1)])
        self.assertEqual((x["freezes"], x["freezes_checked"], x["coverage"],
                          x["freezes_agreeing_exactly"], x["freezes_differing"]), (3, 3, 1.0, 3, 0))
        self.assertEqual((x["transfers_compared"], x["transfers_in_provider"], x["transfers_matched"],
                          x["freezes_checked_with_transfers"], x["freezes_checked_empty_in_both"]),
                         (3, 3, 3, 2, 1))
        self.assertEqual(x["in_window"], {"logs": 2, "matched_in_provider": 2})
        b = x["boundary_blocks"]
        self.assertEqual((b["freezes_compared_as_the_ledger_window"],
                          b["freezes_with_a_transfer_in_a_boundary_block"]), (2, 1))
        self.assertEqual([(e["address"], e["inside_window_by_ledger_position"],
                           e["in_provider_in_that_block"]) for e in b["transfers"]],
                         [("A", False, True)])

    def test_a_transfer_in_one_source_only_is_listed(self):
        a1, a2 = log((150, 0, 0), 5), log((151, 0, 0), 6)
        extra = seen(a1, tx_hash="missing_from_ours", value_raw=8)
        x = self.check([freeze("A", "1")], [a1, a2], [their("A", "1", 2)], [seen(a1), extra])
        self.assertEqual((x["freezes_agreeing_exactly"], x["freezes_differing"],
                          x["transfers_matched"]), (0, 1, 1))
        self.assertEqual([(r["tx_hash"], r["value_raw"]) for r in x["transfers_only_in_exact"]],
                         [("h151_0", 6)])
        self.assertEqual([(r["tx_hash"], r["value_raw"]) for r in x["transfers_only_in_provider"]],
                         [("missing_from_ours", 8)])

    def test_same_transaction_in_another_block_or_amount_does_not_match(self):
        a1 = log((150, 0, 0), 5)
        for change in ({"block": 151}, {"value_raw": 6}, {"to": "Z"}, {"ts": 1301}):
            x = self.check([freeze("A", "1")], [a1], [their("A", "1", 1)], [seen(a1, **change)])
            self.assertEqual((x["freezes_agreeing_exactly"], x["transfers_matched"]), (0, 0), change)

    def test_only_a_complete_re_read_of_the_same_range_counts_as_checked(self):
        status = [freeze(a, str(i)) for i, a in enumerate("ABCDE")]
        x = self.check(status, [], [their("A", "0", 0), their("B", "1", 0, complete="0", note="HTTP 429"),
                                    their("C", "2", 0, span=(1000, 1500)),
                                    their("D", "3", 0, ended=EO.TRONSCAN_END_EMPTY - 1)], [])
        self.assertEqual((x["freezes_checked"], x["coverage"], x["freezes_agreeing_exactly"]),
                         (1, 0.2, 1))
        self.assertEqual({u["address"]: u["reason"] for u in x["freezes_not_checked"]},
                         {"B": "HTTP 429", "C": "re-read over another time range",
                          "D": "not read to the end", "E": "not re-read"})

    def test_the_paging_rule_and_what_it_found_are_recorded(self):
        a1 = log((150, 0, 0), 5)
        x = self.check([freeze("A", "1"), freeze("C", "2")], [a1],
                       [their("A", "1", 1, after_short=1), their("C", "2", 0)], [seen(a1)])
        p = x["paging"]
        self.assertEqual((p["empty_pages_required_at_the_end"], p["windows_read_to_the_end"],
                          p["windows_with_rows_after_a_short_page"], p["rows_after_a_short_page"],
                          p["windows_with_rows_after_an_empty_page"]),
                         (EO.TRONSCAN_END_EMPTY, 2, 1, 1, 0))
        self.assertIn("short", p["rule"])


class TronscanPagingTests(unittest.TestCase):
    def setUp(self):
        self.saved = FX.TS_PAGE, FX.TS_MAX_ROWS
        FX.TS_PAGE, FX.TS_MAX_ROWS = 3, 300
        self.ts = FX.Tronscan.__new__(FX.Tronscan)

    def tearDown(self):
        FX.TS_PAGE, FX.TS_MAX_ROWS = self.saved

    def serve(self, stamps, hidden=()):
        """Like the real provider: rows are dropped after the slice is cut, so a page can be
        short or empty without being the last, and the row cap answers an empty page."""
        self.asked = []

        def page(address, t0, t1, start):
            self.asked.append((t0, t1, start))
            rows = sorted((t for t in stamps if t0 <= t <= t1), reverse=True)
            rows = [] if start >= FX.TS_MAX_ROWS else rows[start:start + FX.TS_PAGE]
            return {"attempts": 1, "v": [t for t in rows if t not in hidden]}
        return page

    def test_a_short_page_does_not_end_a_window(self):
        # the newest slice of 3 loses one row, as in "47 rows, then 8 more at the next offset"
        rows, requests, _, info = self.ts.window("A", 0, 99, self.serve([10, 20, 30, 40, 50], [40]))
        self.assertEqual(sorted(rows), [10, 20, 30, 50])
        self.assertEqual([start for _, _, start in self.asked], [0, 3, 6, 9])
        self.assertEqual((requests, info["pages_with_rows"], info["short_pages_followed_by_rows"],
                          info["rows_after_a_short_page"], info["empty_pages_at_end"]),
                         (4, 2, 1, 2, 2))

    def test_one_empty_page_does_not_end_a_window_either(self):
        rows, requests, _, info = self.ts.window(
            "A", 0, 99, self.serve([10, 20, 30, 40, 50], [30, 40, 50]))
        self.assertEqual((sorted(rows), requests), ([10, 20], 4))
        self.assertEqual((info["rows_after_an_empty_page"], info["rows_after_a_short_page"],
                          info["empty_pages_at_end"]), (2, 0, 2))

    def test_an_empty_window_takes_two_empty_pages(self):
        rows, requests, _, info = self.ts.window("A", 0, 99, self.serve([]))
        self.assertEqual((rows, requests, info["pages_with_rows"], info["empty_pages_at_end"]),
                         ([], 2, 0, 2))

    def test_a_full_last_page_is_followed_to_the_empty_pages(self):
        rows, requests, _, info = self.ts.window("A", 0, 99, self.serve([10, 20, 30]))
        self.assertEqual((sorted(rows), requests, info["short_pages_followed_by_rows"]),
                         ([10, 20, 30], 3, 0))

    def test_a_window_is_split_before_the_offset_that_is_answered_empty(self):
        FX.TS_PAGE, FX.TS_MAX_ROWS = 2, 6
        stamps = list(range(10, 100, 10))                      # 9 rows, cap 6
        rows, requests, _, info = self.ts.window("A", 0, 99, self.serve(stamps))
        self.assertEqual(sorted(rows), stamps)
        self.assertFalse(any(start >= FX.TS_MAX_ROWS for _, _, start in self.asked))
        self.assertIn((0, 49, 0), self.asked)
        self.assertIn((50, 99, 0), self.asked)
        self.assertEqual(info["empty_pages_at_end"], 2)

    def test_only_successful_transfers_sent_by_the_address_are_kept(self):
        row = {"event_type": "Transfer", "from": "A", "to": "B", "id": FX.TRON_USDT_B58,
               "revert": 0, "contract_ret": "SUCCESS", "block": 7, "hash": "h",
               "block_timestamp": 21000, "amount": "5"}
        rows = [row, dict(row, event_type="Approval"), dict(row, **{"from": "Z"}),
                dict(row, revert=1), dict(row, contract_ret="OUT_OF_ENERGY"), dict(row, id="other"),
                dict(row, event_type="", hash="unlabelled")]
        kept = {"address": "A", "tx_id": 3, "block": 7, "tx_hash": "h", "ts": 21, "to": "B",
                "value_raw": 5, "event_type": "Transfer"}
        self.assertEqual(FX.tronscan_transfers({"address": "A", "tx_id": 3}, rows),
                         [kept, dict(kept, tx_hash="unlabelled", event_type="")])


if __name__ == "__main__":
    unittest.main()

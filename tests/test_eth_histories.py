import csv
import gzip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eth_histories as EH
import fetch_eth_control_history as CH
import fetch_eth_histories as FX

ME = "0x" + "a" * 40
OTHER = "0x" + "b" * 40


def transfer(block, n=0, sent=True, value=1):
    return {"blockNumber": str(block), "transactionIndex": str(n), "timeStamp": str(block * 12),
            "hash": f"0x{block:060x}{n:04x}", "from": ME if sent else OTHER,
            "to": OTHER if sent else ME, "value": str(value),
            "contractAddress": FX.fx.ETH_USDT}


class Provider:
    """Answers like the endpoint: ascending, PAGE rows a page, inclusive block bounds."""

    def __init__(self, ledger):
        self.ledger, self.calls = ledger, 0

    def __call__(self, params, key, thr):
        self.calls += 1
        rows = [t for t in self.ledger
                if params["startblock"] <= int(t["blockNumber"]) <= params["endblock"]]
        start = (params["page"] - 1) * FX.PAGE
        return rows[start:start + FX.PAGE], 1


class Walk(unittest.TestCase):
    def history(self, ledger, max_requests=0):
        provider = Provider(ledger)
        with tempfile.TemporaryDirectory() as tmp, patch.object(FX, "CACHE", Path(tmp)), \
                patch.object(FX, "PAGE", 3), patch.object(FX, "tokentx", provider):
            rows, st = FX.address_history("key", None, ME, max_requests)
        return rows, st, provider.calls

    def test_a_page_cut_inside_a_block_loses_and_repeats_nothing(self):
        ledger = [transfer(1), transfer(2), transfer(3, 0), transfer(3, 1), transfer(3, 2),
                  transfer(4), transfer(5)]
        rows, st, _ = self.history(ledger)
        self.assertEqual([r["tx_hash"] for r in rows], [t["hash"] for t in ledger])
        self.assertEqual((st["complete"], st["rows"], st["first_block"], st["last_block"]),
                         (1, 7, 1, 5))

    def test_equal_rows_of_one_transaction_keep_their_multiplicity(self):
        twin = transfer(2)
        rows, st, _ = self.history([transfer(1), twin, dict(twin), transfer(3), transfer(4)])
        self.assertEqual(st["rows"], 5)
        self.assertEqual(sum(r["tx_hash"] == twin["hash"] for r in rows), 2)

    def test_a_block_that_fills_a_page_is_read_page_by_page(self):
        ledger = [transfer(7, n) for n in range(7)] + [transfer(8)]
        rows, st, _ = self.history(ledger)
        self.assertEqual([r["tx_hash"] for r in rows], [t["hash"] for t in ledger])
        self.assertEqual(st["complete"], 1)

    def test_a_stopped_address_is_a_prefix_ending_on_a_whole_block(self):
        ledger = [transfer(b, n) for b in range(1, 6) for n in range(2)]
        rows, st, calls = self.history(ledger, max_requests=2)
        self.assertEqual(calls, 2)
        self.assertEqual(st["complete"], 0)
        self.assertIn("--max-requests", st["note"])
        held = [r["tx_hash"] for r in rows]
        self.assertEqual(held, [t["hash"] for t in ledger][:len(held)])
        self.assertEqual(sum(r["block"] == rows[-1]["block"] for r in rows), 2)

    def test_a_row_outside_the_request_is_refused(self):
        stranger = dict(transfer(1), **{"from": OTHER, "to": OTHER})
        _, st, _ = self.history([stranger])
        self.assertEqual((st["complete"], st["rows"]), (0, 0))
        self.assertIn("outside the request", st["note"])


class ControlFetch(unittest.TestCase):
    """The list fetcher walks with the same reader, so one full page is not a whole history."""

    def test_a_history_longer_than_a_page_is_read_whole(self):
        ledger = [transfer(b, n, sent=n == 0, value=10 ** 15)
                  for b in range(1, 5) for n in range(2)]
        provider = Provider(ledger)
        with patch.object(FX, "PAGE", 3), patch.object(FX, "tokentx", provider):
            rows, truncated = CH.fetch(ME, "key")
        self.assertGreater(provider.calls, 1)
        self.assertIs(truncated, False)
        self.assertEqual([r[0] for r in rows], [t["hash"] for t in ledger])
        self.assertEqual(rows[0], (ledger[0]["hash"], 12, ME, OTHER, str(10 ** 15)))
        self.assertEqual(rows[1][2:4], (OTHER, ME))

    def test_a_walk_that_fails_part_way_returns_no_rows(self):
        ledger = [transfer(b) for b in range(1, 8)]

        def provider(params, key, thr, answer=Provider(ledger)):
            if params["startblock"]:
                raise FX.fx.FetchError("Etherscan gave no usable answer")
            return answer(params, key, thr)
        with patch.object(FX, "PAGE", 3), patch.object(FX, "tokentx", provider):
            self.assertEqual(CH.fetch(ME, "key"), (None, None))


class Reader(unittest.TestCase):
    def test_the_cap_keeps_the_first_rows_of_each_address_across_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            for part, address in enumerate((ME, OTHER)):
                with gzip.open(Path(tmp) / f"part-{part:02d}.csv.gz", "wt", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=EH.FIELDS)
                    w.writeheader()
                    for block in range(1, 6):
                        w.writerow({"address": address, "block": block, "tx_index": 0,
                                    "ts": block, "tx_hash": f"0x{block}", "from": address,
                                    "to": ME, "value_raw": 10 ** 15})
            capped = dict(EH.histories(cap=2, store=tmp))
            whole = dict(EH.histories(cap=None, store=tmp))
        self.assertEqual({a: [r["block"] for r in rows] for a, rows in capped.items()},
                         {ME: [1, 2], OTHER: [1, 2]})
        self.assertEqual([len(rows) for rows in whole.values()], [5, 5])
        self.assertEqual(whole[ME][0]["value_raw"], 10 ** 15)

    def test_the_first_reading_cuts_at_the_cap_and_then_keeps_repeats_once(self):
        def line(block, tx, value=5):
            return {"address": ME, "block": block, "tx_index": 0, "ts": block,
                    "tx_hash": tx, "from": ME, "to": OTHER, "value_raw": value}
        rows = [line(1, "0xa"), line(1, "0xa"), line(1, "0xa", value=6), line(2, "0xb"),
                line(3, "0xb"), line(4, "0xc")]
        with tempfile.TemporaryDirectory() as tmp:
            with gzip.open(Path(tmp) / "part-00.csv.gz", "wt", newline="") as f:
                w = csv.DictWriter(f, fieldnames=EH.FIELDS)
                w.writeheader()
                w.writerows(rows)
            with patch.object(EH, "ROW_CAP", 5):
                (address, kept), = EH.first_reading(store=tmp)
        # the page is cut first, so a repeat inside it does not let a later row in
        self.assertEqual([(r["block"], r["tx_hash"], r["value_raw"]) for r in kept],
                         [(1, "0xa", 5), (1, "0xa", 6), (2, "0xb", 5)])

    def test_a_missing_store_is_an_error_not_an_empty_history(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(FileNotFoundError):
            list(EH.histories(store=tmp))


if __name__ == "__main__":
    unittest.main()

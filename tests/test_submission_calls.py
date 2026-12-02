"""Decoding, paging and coverage checks for the submission-call fetcher."""
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_submission_calls as fc  # noqa: E402

TARGET = "0x" + "ab" * 20
OTHER_TOKEN = "0x" + "cd" * 20


def submit(destination, payload, declared=None, pad=True):
    """Calldata of submitTransaction(destination, 0, payload); `declared` overrides the length word."""
    length = len(payload) // 2 if declared is None else declared
    tail = payload.ljust(-(-len(payload) // 64) * 64, "0") if pad else payload
    return ("0x" + fc.SUBMIT_SELECTOR + destination[2:].rjust(64, "0") + "0" * 64
            + f"{96:064x}" + f"{length:064x}" + tail)


def call(signature, *words):
    return fc.selector(signature) + "".join(str(w).removeprefix("0x").rjust(64, "0") for w in words)


class DecodeTests(unittest.TestCase):
    def test_selectors_are_the_published_ones(self):
        self.assertEqual(fc.SUBMIT_SELECTOR, "c6427474")
        self.assertEqual({fc.FUNCTIONS[s].partition("(")[0] for s in ("0ecb93c0", "e4997dc5", "f3bdc228")},
                         {"addBlackList", "removeBlackList", "destroyBlackFunds"})

    def test_freeze_on_the_token_is_decoded_with_its_target(self):
        row = fc.decode("eth", fc.MULTISIG["eth"], submit(fc.USDT["eth"], call("addBlackList(address)", TARGET)))
        self.assertEqual((row["entry"], row["function"], row["target"], row["destination_is_usdt"]),
                         ("submitTransaction", "addBlackList", TARGET, 1))
        self.assertEqual((row["inner_selector"], row["data_bytes"], row["supplied_bytes"]),
                         ("0x0ecb93c0", 36, 36))

    def test_calldata_shorter_than_its_declared_length_reads_as_zero_padded(self):
        payload = call("destroyBlackFunds(address)", TARGET)
        row = fc.decode("eth", fc.MULTISIG["eth"], submit(fc.USDT["eth"], payload, declared=68, pad=False))
        self.assertEqual((row["entry"], row["function"], row["target"]),
                         ("submitTransaction", "destroyBlackFunds", TARGET))
        self.assertEqual((row["data_bytes"], row["supplied_bytes"]), (68, 36))

    def test_other_destination_function_and_entry_are_recorded_as_such(self):
        elsewhere = fc.decode("eth", fc.MULTISIG["eth"], submit(OTHER_TOKEN, call("addBlackList(address)", TARGET)))
        self.assertEqual((elsewhere["function"], elsewhere["destination_is_usdt"]), ("addBlackList", 0))
        amount = fc.decode("eth", fc.MULTISIG["eth"], submit(fc.USDT["eth"], call("issue(uint256)", "64")))
        self.assertEqual((amount["function"], amount["target"]), ("issue", ""))
        unknown = fc.decode("eth", fc.MULTISIG["eth"], submit(fc.USDT["eth"], "deadbeef"))
        self.assertEqual((unknown["function"], unknown["inner_selector"]), ("", "0xdeadbeef"))
        empty = fc.decode("eth", fc.MULTISIG["eth"], submit(fc.USDT["eth"], ""))
        self.assertEqual((empty["entry"], empty["inner_selector"], empty["data_bytes"]),
                         ("submitTransaction", "", 0))
        for outer_to, data in ((OTHER_TOKEN, submit(fc.USDT["eth"], call("pause()"))),
                               (fc.MULTISIG["eth"], "0x" + call("confirmTransaction(uint256)", "1"))):
            row = fc.decode("eth", outer_to, data)
            self.assertEqual((row["entry"], row["destination"], row["function"]), ("other", "", ""))

    def test_tron_addresses_in_every_spelling_reach_one_form(self):
        wallet = fc.address(fc.MULTISIG["tron"])
        self.assertEqual(wallet, "0x0fa695d6b065707cb4e0ef73b751c93347682bf2")
        self.assertEqual(fc.address("41" + wallet[2:]), wallet)
        row = fc.decode("tron", "41" + wallet[2:],
                        submit(fc.address(fc.USDT["tron"]), call("removeBlackList(address)", TARGET)))
        self.assertEqual((row["function"], row["destination_is_usdt"], row["target"]),
                         ("removeBlackList", 1, TARGET))
        with self.assertRaises(ValueError):
            fc.address("T" + "1" * 33)


class PagingTests(unittest.TestCase):
    def listed(self, blocks, page):
        """Run the Ethereum list loop against a provider that silently caps every answer at `page`."""
        txs = [{"hash": f"0x{i:064x}", "blockNumber": str(b), "to": fc.MULTISIG["eth"], "input": "0x"}
               for i, b in enumerate(blocks)]
        wanted = [{"tx_id": i, "block": b, "ts": 0, "tx_hash": f"{i:064x}"} for i, b in enumerate(blocks)]

        def capped(_provider, params, _accept):
            rows = [t for t in txs if int(t["blockNumber"]) >= params["startblock"]]
            return {"status": "1", "result": rows[:page]}, 1

        status = []
        with tempfile.TemporaryDirectory() as folder:
            real = fc.CACHE, fc.etherscan
            fc.CACHE, fc.etherscan = Path(folder), capped
            try:
                return fc.eth_calls(None, wanted, status), status
            finally:
                fc.CACHE, fc.etherscan = real

    def test_a_short_provider_page_is_not_the_end_of_the_list(self):
        calls, status = self.listed([1, 2, 3, 4, 5, 6, 7], page=3)
        self.assertEqual(len(calls), 7)
        self.assertTrue(all(source == "wallet_list" for _to, _data, source in calls.values()))
        self.assertEqual([q["from_block"] for q in status], [1, 3, 5, 7])
        self.assertEqual([q["ends_list"] for q in status], [False, False, False, True])

    def test_a_page_filled_by_one_block_stops_the_run(self):
        with self.assertRaises(fc.FetchError):
            self.listed([1, 1, 2, 3, 3, 3, 3, 4], page=3)
        self.assertTrue(fc.one_position_fills_a_page([1, 2, 3], [5, 5, 5], 3))
        self.assertFalse(fc.one_position_fills_a_page([1], [5], 3))
        self.assertFalse(fc.one_position_fills_a_page([1, 2, 3], [5, 5, 6], 3))


class CoverageTests(unittest.TestCase):
    def test_every_submission_event_has_exactly_one_row(self):
        for chain in fc.EVENTS:
            if not fc.OUT[chain].exists():
                self.skipTest("submission calls are not fetched")
            wanted = fc.submissions(chain)
            with open(fc.OUT[chain], newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(sorted(int(r["tx_id"]) for r in rows), sorted(s["tx_id"] for s in wanted))
            self.assertEqual({r["tx_hash"] for r in rows}, {s["tx_hash"] for s in wanted})
            status = json.loads(fc.OUT_STATUS.read_text())[chain]
            self.assertEqual((status["submissions"], status["rows"]), (len(wanted), len(rows)))
            self.assertEqual(status["from_wallet_list"] + status["by_hash"], len(rows))
            self.assertTrue(status["lists_ended_by_a_request_with_nothing_new"])


if __name__ == "__main__":
    unittest.main()

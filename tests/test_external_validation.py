"""Checks for the BitOK/BlockSec reconciliation helpers: keys, address forms, period cut."""

import contextlib
import io
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import external_validation as ev


HASH_A = "ab" * 32
HASH_B = "cd" * 32
HASH_C = "ef" * 32
# The Tron USDT contract in its three spellings.
USDT_B58 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
USDT_HEX = "0xa614f803b6fd780986a42c78ec9c7f77e6ded13c"


def event(name, tx_hash, log_index, address="0x" + "11" * 20, block=10, ts=1000, amount=None):
    return {"event": name, "hash": ev.norm_hash(tx_hash), "log_index": ev.norm_log_index(log_index),
            "address": address, "block": block, "ts": ts, "amount_raw": amount}


def proposal_event(name, tx_id, ts, block, order=0, tx_hash=HASH_A):
    return {"event": name, "tx_id": tx_id, "ts": ts, "block": block, "order": order,
            "hash": tx_hash}


class NormalisationTests(unittest.TestCase):
    def test_hash_ignores_case_and_missing_prefix(self):
        self.assertEqual(ev.norm_hash("0x" + HASH_A.upper()), HASH_A)
        self.assertEqual(ev.norm_hash(HASH_A), HASH_A)
        self.assertEqual(ev.norm_hash(" 0X" + HASH_A + "\n"), HASH_A)

    def test_log_index_zero_in_every_spelling(self):
        # Etherscan writes index 0 as "0x"; reading it as missing loses the first log of a block.
        for spelling in ("0x", "0x0", "", "0", 0):
            self.assertEqual(ev.norm_log_index(spelling), 0, spelling)
        self.assertEqual(ev.norm_log_index("0x1f"), 31)
        self.assertEqual(ev.norm_log_index("31"), 31)
        self.assertIsNone(ev.norm_log_index(None))

    def test_tron_address_forms_agree(self):
        for form in (USDT_B58, USDT_HEX, USDT_HEX.upper().replace("0X", "0x"),
                     "41" + USDT_HEX[2:], USDT_HEX[2:]):
            self.assertEqual(ev.tron_hex(form), USDT_HEX, form)

    def test_tron_address_rejects_bad_checksum_and_length(self):
        with self.assertRaises(ValueError):
            ev.tron_hex(USDT_B58[:-1] + "u")
        with self.assertRaises(ValueError):
            ev.tron_hex("0x1234")


class MatcherTests(unittest.TestCase):
    def test_matches_across_hash_spellings_and_log_index_zero(self):
        ours = [event("AddedBlackList", "0x" + HASH_A, "0x"),
                event("AddedBlackList", "0x" + HASH_B, 7),
                event("RemovedBlackList", "0x" + HASH_C, 3)]
        theirs = [event("AddedBlackList", HASH_A.upper(), "0"),
                  event("AddedBlackList", HASH_B, "7", ts=1001),
                  event("DestroyedBlackFunds", HASH_C, 3, amount=5)]
        m = ev.match_events(ours, theirs)
        self.assertEqual(m["key"], "event, tx_hash, log_index")
        self.assertEqual(m["matched"], [("AddedBlackList", HASH_A, 0), ("AddedBlackList", HASH_B, 7)])
        self.assertEqual([r["event"] for r in m["only_ours"]], ["RemovedBlackList"])
        self.assertEqual([r["event"] for r in m["only_theirs"]], ["DestroyedBlackFunds"])
        self.assertEqual(m["field_mismatches"],
                         [{"key": ["AddedBlackList", HASH_B, 7], "fields": ["ts"]}])

    def test_same_transaction_different_log_index_does_not_match(self):
        m = ev.match_events([event("AddedBlackList", HASH_A, 1)],
                            [event("AddedBlackList", HASH_A, 2)])
        self.assertEqual(m["matched"], [])
        self.assertEqual((len(m["only_ours"]), len(m["only_theirs"])), (1, 1))

    def test_tron_falls_back_to_hash_when_our_side_has_no_log_index(self):
        ours = [event("AddedBlackList", HASH_A, None, address=ev.tron_hex(USDT_HEX))]
        theirs = [event("AddedBlackList", "0x" + HASH_A.upper(), 1, address=ev.tron_hex(USDT_B58))]
        m = ev.match_events(ours, theirs)
        self.assertEqual(m["key"], "event, tx_hash")
        self.assertEqual(m["matched"], [("AddedBlackList", HASH_A)])
        self.assertEqual(m["field_mismatches"], [])

    def test_fallback_key_refuses_duplicates(self):
        ours = [event("AddedBlackList", HASH_A, None), event("AddedBlackList", HASH_A, None)]
        with self.assertRaises(ValueError):
            ev.match_events(ours, [event("AddedBlackList", HASH_A, 1)])


class PeriodAndWindowTests(unittest.TestCase):
    def setUp(self):
        self.rules = ev.bitok_rules()

    def test_pivot_is_first_of_may_2025_utc(self):
        self.assertEqual(ev.iso(self.rules["ts_pivot"]), "2025-05-01T00:00:00Z")

    def test_period_cut_at_the_boundary_second(self):
        pivot = self.rules["ts_pivot"]
        self.assertEqual(ev.period_of(pivot - 1, pivot), "pre")
        self.assertEqual(ev.period_of(pivot, pivot), "post")
        self.assertEqual(ev.period_of(pivot + 1, pivot), "post")

    def test_proposal_needs_a_submission_inside_the_window(self):
        events = [proposal_event("Submission", 1, 50, 5),          # before the window
                  proposal_event("Execution", 1, 150, 15),
                  proposal_event("Submission", 2, 100, 10),        # on the lower bound
                  proposal_event("Confirmation", 2, 100, 10, order=1),
                  proposal_event("ExecutionFailure", 2, 120, 12),
                  proposal_event("Execution", 2, 201, 21),         # after the window
                  proposal_event("Submission", 3, 150, 15),
                  proposal_event("Execution", 3, 200, 20, tx_hash=HASH_B)]  # on the upper bound
        props = ev.build_proposals(events, 100, 200)
        self.assertEqual(sorted(props), [2, 3])
        self.assertIsNone(props[2]["execution_ts"])
        self.assertEqual(props[2]["execution_failures"], 1)
        self.assertEqual((props[3]["execution_ts"], props[3]["execution_hash"]), (200, HASH_B))
        self.assertEqual(ev.build_proposals(events)[2]["execution_ts"], 201)

    def test_statistics_follow_linear_interpolation(self):
        s = ev.window_stats([3600, 7200, 10800, 14400])
        self.assertEqual((s["n_executed"], s["median_h"], s["p90_h"], s["max_h"]), (4, 2.5, 3.7, 4.0))
        self.assertEqual(ev.window_stats([])["n_executed"], 0)


class ReconciliationTests(unittest.TestCase):
    def test_two_unexecuted_counts_differ_by_the_other_actions_only(self):
        unexecuted = {1: {"action": "addBlackList", "period": "pre"},
                      2: {"action": "addBlackList", "period": "post"},
                      3: {"action": "destroyBlackFunds", "period": "post"},
                      4: {"action": "removeBlackList", "period": "pre"}}
        rows = [{"action": a, "period": p, "ours": {"n_unexecuted": sum(
                    u["action"] == a and p in ("all", u["period"]) for u in unexecuted.values())}}
                for a in ev.ACTIONS for p in ev.PERIODS]
        r = ev.unexecuted_reconciliation(unexecuted, rows)
        self.assertEqual((r["all_three_actions"]["n"], r["addBlackList_only"]["n"]), (4, 2))
        self.assertEqual(r["difference"]["n"], 2)
        self.assertEqual(r["difference"]["tx_ids_by_action"],
                         {"removeBlackList": [4], "destroyBlackFunds": [3]})
        self.assertEqual(r["tx_ids_by_action_and_period"]["addBlackList"], {"pre": [1], "post": [2]})
        self.assertEqual(r["checks"], {"actions_and_periods_partition_the_set": True,
                                       "table_rows_agree": True})

    def test_a_table_row_that_disagrees_is_flagged(self):
        unexecuted = {1: {"action": "addBlackList", "period": "pre"}}
        rows = [{"action": a, "period": p, "ours": {"n_unexecuted": 0}}
                for a in ev.ACTIONS for p in ev.PERIODS]
        self.assertFalse(ev.unexecuted_reconciliation(unexecuted, rows)["checks"]["table_rows_agree"])


class CalendarOffsetTests(unittest.TestCase):
    def test_year_boundary_moves_with_the_offset(self):
        late = ev.calendar.timegm((2024, 12, 31, 20, 0, 0))   # 20:00 UTC on 31 December
        early = ev.calendar.timegm((2025, 1, 1, 3, 0, 0))     # 03:00 UTC on 1 January
        self.assertEqual([ev.shifted(late, h).year for h in (0, 8, -5)], [2024, 2025, 2024])
        self.assertEqual([ev.shifted(early, h).year for h in (0, 8, -5)], [2025, 2025, 2024])
        self.assertEqual(ev.shifted(early, -5).strftime("%A %b"), "Tuesday Dec")


class ProvenanceTimingTests(unittest.TestCase):
    def timing(self, retrieved):
        record = {"remotes_configured": 0, "files": {
            "data/a.csv": {"last_commit": "a" * 40, "committed_at": "2026-09-09T20:53:22+03:00",
                           "sha256_at_that_commit": "0" * 64},
            "data/b.csv": {"last_commit": "b" * 40, "committed_at": "2026-09-09T23:34:38+03:00",
                           "sha256_at_that_commit": "1" * 64}}}
        prov = {"commit_committed_at": "2026-07-27T14:36:05Z", "commit_api_url": "https://example",
                "files": {"x.csv": {"retrieved_at_utc": retrieved}},
                # 22:00 at +03:00 is 19:00 UTC, between the two commits
                "bitok_article_read": {"date": "2026-09-09", "memo_first_commit": "c" * 40,
                                       "memo_committed_at": "2026-09-09T22:00:00+03:00"}}
        blocksec = {"retrieved_at_utc": "2026-11-29T21:36:21Z", "published": "January 30, 2026"}
        inputs = {"records": {"eth": {"1": {"retrieved_at_utc": "2026-11-29T21:32:57Z"}}}}
        return ev.provenance_timing(record, prov, blocksec, inputs)

    def test_claim_holds_when_every_commit_precedes_the_first_retrieval(self):
        t = self.timing("2026-11-29T21:32:41Z")
        self.assertTrue(t["claim_holds"])
        # the +03:00 commit time is compared in UTC, not as written
        self.assertEqual(t["our_event_files_latest_commit_utc"], "2026-09-09T20:34:38Z")
        self.assertEqual(t["earliest_external_retrieval_utc"], "2026-11-29T21:32:41Z")
        self.assertEqual(t["days_from_latest_commit_to_earliest_retrieval"], 81.0)
        self.assertEqual(t["sources_public_before_our_commits"],
                         {"bitok_upstream_commit_utc": "2026-07-27T14:36:05Z",
                          "bitok_commit_precedes_every_event_file_commit": True,
                          "blocksec_published": "January 30, 2026",
                          "blocksec_publication_precedes_every_event_file_commit": True})
        self.assertEqual(t["bitok_article_read"],
                         {"date_stated_by_the_authors": "2026-09-09", "memo_first_commit": "c" * 40,
                          "memo_committed_at_utc": "2026-09-09T19:00:00Z",
                          "event_files_last_committed_before_the_memo": ["data/a.csv"],
                          "event_files_last_committed_after_the_memo": ["data/b.csv"]})
        # the caveat must point at a file that ships
        self.assertIn("`data/external/bitok/provenance.json`", " ".join(t["does_not_establish"]))

    def test_claim_fails_when_one_external_file_was_retrieved_before_a_commit(self):
        # 21:00 at +03:00 is 18:00 UTC, between the two commits (17:53 and 20:34 UTC)
        t = self.timing("2026-09-09T21:00:00+03:00")
        self.assertFalse(t["claim_holds"])
        self.assertLess(t["days_from_latest_commit_to_earliest_retrieval"], 0)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class GitRecordTests(unittest.TestCase):
    """The shipped record must load in the authors' repository, in a re-committed copy and bare."""

    FILES = ("data/a.csv", "data/b.csv")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # keep the developer's git configuration and hooks out of the throwaway repositories
        env = patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"})
        env.start()
        self.addCleanup(env.stop)
        self.authors = self.tmp / "authors"
        for f in self.FILES:
            (self.authors / f).parent.mkdir(parents=True, exist_ok=True)
            (self.authors / f).write_text(f"{f}\n")
        self.git(self.authors, "init", "-q")
        self.commit(self.authors, "event files")
        with contextlib.redirect_stdout(io.StringIO()):
            ev.record_git(self.authors, self.authors / "record.json", self.FILES)

    def git(self, root, *args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    def commit(self, root, message):
        self.git(root, "add", "-A")
        self.git(root, "commit", "-q", "-m", message)

    def export(self, name):
        """The tree as published: files and record, no history."""
        root = self.tmp / name
        shutil.copytree(self.authors, root, ignore=shutil.ignore_patterns(".git"))
        return root

    def load(self, root):
        return ev.load_git_record(root, root / "record.json", self.FILES)

    def test_authors_repository_is_rechecked_against_git(self):
        record, how = self.load(self.authors)
        self.assertTrue(how.startswith("authors' history"), how)
        self.assertEqual(set(record["files"]), set(self.FILES))

    def test_tree_without_git_is_verified_by_content_hash(self):
        record, how = self.load(self.export("bare"))
        self.assertTrue(how.startswith("no git checkout here"), how)
        self.assertEqual(record, self.load(self.authors)[0])

    def test_foreign_checkout_loads_before_and_after_its_own_commits(self):
        foreign = self.export("foreign")
        self.git(foreign, "init", "-q")
        _, empty = self.load(foreign)                     # a repository with no commit yet
        self.commit(foreign, "public release")
        (foreign / "README").write_text("later work\n")
        self.commit(foreign, "later commit")
        _, committed = self.load(foreign)
        for how in (empty, committed):
            self.assertTrue(how.startswith("git checkout without the recorded commits"), how)

    def test_changed_bytes_fail_in_every_kind_of_tree(self):
        foreign = self.export("foreign")
        self.git(foreign, "init", "-q")
        for root in (self.authors, self.export("bare"), foreign):
            (root / self.FILES[0]).write_text("edited\n")
            with self.assertRaises(SystemExit) as failure:
                self.load(root)
            self.assertIn("is not the committed file", str(failure.exception))

    def test_newer_commit_in_the_authors_history_is_refused(self):
        original = (self.authors / self.FILES[0]).read_text()
        (self.authors / self.FILES[0]).write_text("edited\n")
        self.commit(self.authors, "edit")
        (self.authors / self.FILES[0]).write_text(original)
        self.commit(self.authors, "revert")               # same bytes, newer last commit
        with self.assertRaises(SystemExit) as failure:
            self.load(self.authors)
        self.assertIn("newer commit", str(failure.exception))

    def test_recording_needs_a_commit(self):
        empty = self.export("empty")
        self.git(empty, "init", "-q")
        with self.assertRaises(SystemExit):
            ev.record_git(empty, empty / "record.json", self.FILES)


class PublishedFigureTests(unittest.TestCase):
    def test_dollar_figures_keep_their_unit_and_decimals(self):
        self.assertEqual(ev.parse_usd("$1.26B"), {"value": 1.26, "unit": "B", "decimals": 2})
        self.assertEqual(ev.parse_usd("| $853.08M |"), {"value": 853.08, "unit": "M", "decimals": 2})
        self.assertEqual(ev.parse_usd("$243,319"), {"value": 243319, "unit": "", "decimals": 0})
        self.assertEqual(ev.parse_usd("$0"), {"value": 0, "unit": "", "decimals": 0})

    def test_our_sums_are_rounded_like_the_figure_they_face(self):
        raw = 402_973_087_357_091                          # base units, 10^-6 USDT
        self.assertEqual(ev.as_published(raw, ev.parse_usd("$402.97M")), 402.97)
        self.assertEqual(ev.as_published(raw, ev.parse_usd("$1.26B")), 0.4)
        self.assertEqual(ev.as_published(613_353_250_000, ev.parse_usd("$613,353")), 613353)
        self.assertIsInstance(ev.as_published(613_353_250_000, ev.parse_usd("$613,353")), int)

    def test_band_bounds_include_the_lower_edge_only(self):
        self.assertEqual(ev.band_bounds("Exactly $0"), (0, 1))
        self.assertEqual(ev.band_bounds("$0.01 - $100"), (10_000, 100_000_000))
        self.assertEqual(ev.band_bounds("$100K - $1M"), (10**11, 10**12))
        self.assertEqual(ev.band_bounds("$10M+"), (10**13, math.inf))
        low, high = ev.band_bounds("$1M - $10M")
        self.assertTrue(low <= 10**12 < high)              # exactly 1,000,000 USDT
        self.assertFalse(low <= 10**13 < high)


class CalldataTests(unittest.TestCase):
    def calldata(self, destination, inner):
        word = lambda h: h.rjust(64, "0")
        payload = inner.ljust(-(-len(inner) // 64) * 64, "0")
        return ("0x" + ev.SUBMIT_SELECTOR + word(destination) + word("0") + word("60")
                + word(format(len(inner) // 2, "x")) + payload)

    def test_blacklist_call_on_usdt_is_labelled_from_its_selector(self):
        usdt = ev.USDT["eth"]
        target = "22" * 20
        decoded = ev.decode_submission(self.calldata(usdt[2:], "0ecb93c0" + target.rjust(64, "0")))
        self.assertEqual(decoded, {"destination": usdt, "selector": "0x0ecb93c0",
                                   "target": "0x" + target})
        self.assertEqual(ev.action_of(decoded, usdt), "addBlackList")

    def test_other_destination_or_selector_is_not_a_blacklist_action(self):
        usdt = ev.USDT["eth"]
        arg = ("22" * 20).rjust(64, "0")
        elsewhere = ev.decode_submission(self.calldata("33" * 20, "0ecb93c0" + arg))
        transfer = ev.decode_submission(self.calldata(usdt[2:], "a9059cbb" + arg + arg))
        self.assertIsNone(ev.action_of(elsewhere, usdt))
        self.assertIsNone(ev.action_of(transfer, usdt))
        self.assertIsNone(ev.decode_submission("0xdeadbeef"))


if __name__ == "__main__":
    unittest.main()

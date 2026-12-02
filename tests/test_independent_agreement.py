"""The comparison rule of scripts/compare_independent.py, and the shipped agreement record.

The last class rebuilds the record from independent/ in the repository root. Where that
directory is absent the rebuild fails with the script's own message; the comparison is
never skipped.
"""
import json
import sys
import tempfile
import unittest
from unittest import mock
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import compare_independent as independent  # noqa: E402


def tree_of(files):
    """A temporary directory holding `files` (relative path -> bytes)."""
    holder = tempfile.TemporaryDirectory()
    for name, data in files.items():
        path = Path(holder.name) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return holder


class Rule(unittest.TestCase):
    def test_counts_and_labels_are_compared_exactly(self):
        self.assertTrue(independent.agree(3109, 3109, independent.EXACT_RULE))
        self.assertTrue(independent.agree(741.0, 741, independent.EXACT_RULE))
        self.assertTrue(independent.agree("2025-05-27", "2025-05-27", independent.EXACT_RULE))
        self.assertFalse(independent.agree(3109, 3102, independent.EXACT_RULE))
        self.assertFalse(independent.agree(51166.5, 51166, independent.EXACT_RULE))
        self.assertFalse(independent.agree(True, 1, independent.EXACT_RULE))

    def test_hours_are_within_half_a_unit_of_the_second_decimal(self):
        self.assertTrue(independent.agree(3.94, 14184.0, independent.HOURS))
        self.assertFalse(independent.agree(3.94, 14203, independent.HOURS))    # 3.9453 h
        self.assertFalse(independent.agree(3.94, 14165, independent.HOURS))    # 3.9347 h

    def test_the_bound_itself_counts_as_equal(self):
        # 4878 s is 1.355 h exactly: half a unit from 1.35 and from 1.36.
        self.assertEqual(Fraction(4878, 3600), Fraction("1.355"))
        self.assertTrue(independent.agree(1.35, 4878.0, independent.HOURS))
        self.assertTrue(independent.agree(1.36, 4878.0, independent.HOURS))
        self.assertFalse(independent.agree(1.34, 4878.0, independent.HOURS))

    def test_percentages_ratios_and_amounts(self):
        self.assertTrue(independent.agree(51.1, 0.5114553081639238, independent.percent(1)))
        self.assertFalse(independent.agree(51.2, 0.5114553081639238, independent.percent(1)))
        self.assertTrue(independent.agree(0.0145, 0.014482131863621706, independent.as_printed(4)))
        self.assertFalse(independent.agree(0.0146, 0.014482131863621706, independent.as_printed(4)))
        self.assertTrue(independent.agree(89.07, 89067851785273, independent.MILLIONS))
        self.assertFalse(independent.agree(89.07, 89075000000001, independent.MILLIONS))

    def test_rule_text_names_the_conversion_and_the_decimal(self):
        self.assertEqual(independent.rule_text(independent.EXACT_RULE), "exact")
        self.assertIn("divided by 3600", independent.rule_text(independent.HOURS))
        self.assertIn("decimal 2", independent.rule_text(independent.HOURS))


class Fields(unittest.TestCase):
    def test_paths_select_list_items_by_field_and_count_lists(self):
        doc = {"rows": [{"owners": 5, "N": 2}, {"owners": 6, "N": 7}], "names": ["a", "b", "c"],
               "cells": [{"deployment": "X", "operation": "transfer", "tier": "R"},
                         {"deployment": "X", "operation": "redeem", "tier": "D"}]}
        self.assertEqual(independent.dig(doc, "rows[owners=6].N"), 7)
        self.assertEqual(independent.dig(doc, "rows.0.N"), 2)
        self.assertEqual(independent.dig(doc, "names.#"), 3)
        self.assertEqual(independent.dig(doc, "cells[deployment=X,operation=redeem].tier"), "D")
        self.assertEqual(independent.dig([{"chain": "Tron", "n": 4}], "[chain=Tron].n"), 4)

    def test_reader_counts_rows_reads_constants_without_running_code_and_hashes_files(self):
        source = b"import os\nLIMIT = 400\nBLOCK = 25_940_894\nos.environ['X'] = 'never run'\n"
        with tree_of({"enforcement/config.py": source,
                      "outputs/tables/t.json": b'{"eth": {"n": 3}}',
                      "events.csv": b"event,id\r\nSubmission,0\r\nConfirmation,0\r\nSubmission,1\r\n"}) as root:
            reader = independent.Reader(root)
            self.assertEqual(reader.value("independent/enforcement/config.py", "BLOCK"), 25940894)
            self.assertEqual(reader.value("independent/outputs/tables/t.json", "eth.n"), 3)
            self.assertEqual(reader.value("independent/events.csv", "rows with event = Submission"), 2)
            self.assertEqual(set(reader.sha256), {"independent/enforcement/config.py",
                                                  "independent/outputs/tables/t.json", "independent/events.csv"})
            with self.assertRaises(SystemExit):
                reader.value("independent/outputs/tables/t.json", "eth.absent")


class Pin(unittest.TestCase):
    FILES = {"a.txt": b"hello\n", "sub/b.txt": b"", "sub/c.py": b"x = 1\n"}
    TREE = "d6b865c1927f54153de1f479c1e6cd98ee685c31"      # `git write-tree` of FILES

    def test_tree_hash_is_the_one_git_gives(self):
        with tree_of(self.FILES) as root:
            self.assertEqual(independent.git_tree(root), self.TREE)

    def test_our_note_and_run_byproducts_are_left_out_and_any_other_change_shows(self):
        extra = {"NOTE.md": b"ours\n", ".venv/bin/python": b"x", "sub/__pycache__/c.pyc": b"x"}
        with tree_of({**self.FILES, **extra}) as root:
            self.assertEqual(independent.git_tree(root), self.TREE)
        with tree_of({**self.FILES, "sub/NOTE.md": b"not ours\n"}) as root:
            self.assertNotEqual(independent.git_tree(root), self.TREE)
        with tree_of({**self.FILES, "a.txt": b"hello\r\n"}) as root:
            self.assertNotEqual(independent.git_tree(root), self.TREE)

    def test_a_directory_that_is_not_the_pinned_tree_is_refused(self):
        with tree_of(self.FILES) as root, self.assertRaises(SystemExit) as refused:
            independent.compare(root)
        self.assertIn(independent.UPSTREAM["tree"], str(refused.exception))

    def test_an_absent_subtree_is_a_failure_not_a_skip(self):
        with self.assertRaises(SystemExit) as refused:
            independent.locate(str(ROOT / "no-such-directory"))
        self.assertIn("not skipped", str(refused.exception))


class ShippedRecord(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.as_json, cls.as_report, cls.record = independent.build(independent.locate())

    def test_shipped_record_and_report_equal_a_rebuild(self):
        self.assertEqual((ROOT / independent.OUT_JSON).read_text(), self.as_json)
        self.assertEqual((ROOT / independent.OUT_MD).read_text(), self.as_report)

    def test_every_quantity_that_must_agree_is_equal(self):
        shipped = json.loads((ROOT / independent.OUT_JSON).read_text())
        self.assertEqual(shipped["summary"]["unequal"], [])
        self.assertTrue(shipped["quantities"])
        self.assertTrue(all(row["equal"] for row in shipped["quantities"]))
        self.assertEqual(shipped["summary"]["must_agree"], len(shipped["quantities"]))

    def test_record_names_the_pinned_upstream_and_hashes_what_it_read(self):
        shipped = json.loads((ROOT / independent.OUT_JSON).read_text())
        self.assertEqual(shipped["upstream"]["commit"], independent.UPSTREAM["commit"])
        self.assertEqual(shipped["upstream"]["tree_recomputed_from_the_files_read"], independent.UPSTREAM["tree"])
        read = {side["file"] for row in shipped["quantities"] for side in (row["independent"], row["release"])}
        self.assertLessEqual(read, set(shipped["inputs_sha256"]))
        self.assertTrue(all(len(digest) == 64 for digest in shipped["inputs_sha256"].values()))

    def test_each_row_outside_the_must_agree_table_has_a_reason(self):
        for group in self.record["not_required_to_agree"]:
            self.assertIn(group["kind"], {"different definition", "predates the revised article",
                                          "independent only", "release only"})
            self.assertTrue(group["reason"].strip())
            self.assertTrue(group["rows"])

    def test_the_extract_is_the_first_rows_of_the_store_and_nothing_else(self):
        listing = self.record["earlier_transfer_list"]
        extract, beside = listing["extract"], listing["extract_against_store"]
        self.assertGreater(extract["rows"], 0)
        self.assertEqual(beside["extract_rows_not_in_store"], 0)
        self.assertEqual(beside["extract_rows_found_in_store"], extract["rows"])
        self.assertEqual(beside["rows_of_addresses_only_in_extract"], 0)
        self.assertEqual(beside["addresses_only_in_store"], 0)
        self.assertEqual(beside["addresses_whose_extract_is_the_first_rows_of_the_store_in_order"],
                         beside["addresses_in_both"])
        self.assertEqual(extract["addresses_with_rows"], beside["addresses_in_both"])
        self.assertLessEqual(extract["most_rows_for_one_address"], listing["store"]["row_cap"])

    def test_the_full_list_entry_is_about_the_list_the_store_was_compared_with(self):
        full = self.record["earlier_transfer_list"]["full_list_against_extract"]
        other = json.loads((ROOT / "results/eth_histories_export_comparison.json").read_text())["export"]
        self.assertEqual((full["file"], full["sha256"]), (other["file"], other["sha256"]))
        self.assertEqual((full["list_rows"], full["list_addresses"]), (other["usdt_rows"], other["addresses"]))
        self.assertEqual(full["list_rows_not_in_extract"], 0)
        self.assertEqual(full["list_addresses_in_extract"], full["list_addresses"])

    def test_without_the_full_list_a_rebuild_carries_its_entry_over_unchanged(self):
        absent = ROOT / "Eth" / "no-such-list.csv"
        with mock.patch.object(independent.compare_eth_export, "EXPORT", absent):
            as_json, as_report, _ = independent.build(independent.locate())
        self.assertEqual((as_json, as_report), (self.as_json, self.as_report))


if __name__ == "__main__":
    unittest.main()

"""Check the first-event estimand and the evidence used by the contribution summary."""

import importlib.util
from pathlib import Path
import sys
import unittest

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location(
    "contribution_summary", ROOT / "scripts/contribution_summary.py"
)
summary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(summary)


class ContributionEvidenceTests(unittest.TestCase):
    def test_first_event_replay_keeps_same_timestamp_exits_and_ignores_later_spells(self):
        events = pd.DataFrame([
            ("a", "rem", 9),  # no freeze yet
            ("a", "add", 10),
            ("a", "des", 10),  # chain order, despite equal timestamps
            ("a", "rem", 11),  # does not replace first destruction
            ("b", "add", 10),
            ("b", "rem", 20),
            ("b", "add", 30),  # a later spell is outside the estimand
            ("b", "des", 40),
            ("c", "add", 40),
        ], columns=["address", "event", "ts"])
        result = summary.independent_first_exits(events, 50)
        self.assertEqual(result["a"], (0.0, 2))
        self.assertEqual(result["b"], (10 / 86400, 1))
        self.assertEqual(result["c"], (10 / 86400, 0))

    def test_summary_rebuild_agrees_with_shipped_evidence(self):
        rebuilt = summary.build()
        self.assertEqual(rebuilt, summary.read_json("results/contribution_summary.json"))
        chains = {row["chain"]: row for row in rebuilt["lifecycle"]["chains"]}
        for chain in chains.values():
            self.assertEqual(chain["addresses"], chain["released_first"]
                             + chain["destroyed_first"] + chain["censored"])
        self.assertEqual(chains["Ethereum"]["day_zero_first_exits"], 17)
        self.assertEqual(chains["Tron"]["day_zero_first_exits"], 2)
        shapes = {row["deployment"]: row for row in rebuilt["workflow"]["transaction_shapes"]}
        self.assertEqual(shapes["RLUSD"]["freeze_events"], 213)
        self.assertEqual(shapes["RLUSD"]["freeze_transactions"], 23)
        self.assertIn("none is sampled", rebuilt["workflow"]["transaction_coverage_rule"])
        usdy = shapes["USDY"]
        self.assertFalse(usdy["freeze_contract_is_token"])
        self.assertEqual(usdy["freeze_contract_record"], "USDY-blocklist")
        self.assertGreater(usdy["freeze_events"], usdy["freeze_logs"])
        self.assertEqual(usdy["freeze_logs"], usdy["freeze_transactions"])
        self.assertEqual(usdy["direct_token_calls"], 0)
        population = rebuilt["workflow"]["freeze_population"]
        self.assertEqual(population["deployments_with_a_freeze"], sorted(shapes))
        self.assertEqual(len(shapes), 10)
        self.assertEqual(len(shapes) + len(population["deployments_without_a_freeze"]),
                         population["surveyed_ethereum_deployments"])
        self.assertEqual(population["freeze_transactions"],
                         sum(shape["freeze_transactions"] for shape in shapes.values()))
        self.assertEqual(population["freeze_transactions"], 4936)
        self.assertEqual(population["freeze_transactions"],
                         len(summary.read_json("data/tx_cache.json")))
        self.assertIn("one freeze per address", population["rule"])
        for shape in shapes.values():
            self.assertEqual(shape["checked_transactions"], shape["freeze_transactions"])
            self.assertEqual(sum(shape["call_destinations"].values()), shape["freeze_transactions"])
            self.assertEqual(shape["direct_token_calls"] + shape["other_destination_calls"],
                             shape["freeze_transactions"])
        self.assertIn("not necessarily permanent", rebuilt["lifecycle"]["estimand"])

    def test_a_freeze_logged_under_an_unforeseen_name_or_place_stops_the_build(self):
        survey = {row["key"]: row for row in summary.read_json("results/cross_issuer_survey.json")}
        aux = {row["key"]: row for row in summary.read_json("results/cross_issuer_aux.json")}
        shapes = summary.build()["workflow"]["transaction_shapes"]
        block = summary.read_json("results/cross_issuer_windows.json")["measured_at_block"]
        summary.freeze_population(survey, aux, shapes, block)
        # A registry with freeze logs but no row, which is how USDY was once left out.
        with self.assertRaises(AssertionError):
            summary.freeze_population(
                survey, aux, [s for s in shapes if s["deployment"] != "USDY"], block)
        renamed = dict(aux, **{"USDY-blocklist": dict(aux["USDY-blocklist"], freeze_events=[
            dict(event, name="AddressesDenied")
            for event in aux["USDY-blocklist"]["freeze_events"]])})
        with self.assertRaises(KeyError):
            summary.freeze_population(survey, renamed, shapes, block)

    def test_an_absent_freeze_row_states_what_the_source_and_the_logs_show(self):
        population = summary.build()["workflow"]["freeze_population"]
        survey = {row["key"]: row for row in summary.read_json("results/cross_issuer_survey.json")}
        kinds = population["deployments_without_a_freeze_kind"]
        self.assertEqual(kinds["FDUSD"], "emitted_event_without_a_log")
        unused = population["freeze_event_without_a_log"]["FDUSD"]
        (emitter,) = unused["emitted_by"]
        declared = next(f for f in survey["FDUSD"]["freeze_functions"] if f["name"] == "freeze")
        self.assertEqual((emitter["function"], emitter["file"]), ("freeze", declared["file"]))
        self.assertGreater(emitter["line"], int(declared["line"]))
        self.assertEqual(unused["logs"], 0)
        self.assertIn(f"{emitter['file']}:{emitter['line']}",
                      population["deployments_without_a_freeze"]["FDUSD"])
        self.assertNotIn("writes no log", str(population))
        for key in ("DAI", "GUSD", "USDe", "WBTC"):
            self.assertEqual(kinds[key], "no_per_address_freeze_found")
            self.assertLessEqual({f["name"] for f in survey[key]["freeze_functions"]},
                                 summary.NOT_PER_ADDRESS)
        # One census block for every row, with the later events counted beside it.
        shapes = summary.build()["workflow"]["transaction_shapes"]
        self.assertEqual({s["event_census_to_block"] for s in shapes},
                         {population["census_block"]})
        self.assertLess(population["census_block"], population["pinned_block"])
        self.assertEqual(population["later_events_to_pinned_block"],
                         {s["deployment"]: s["later_events_to_pinned_block"] for s in shapes})
        for shape in shapes:
            rows = summary.csv_rows(shape["source"])
            self.assertLessEqual(max(int(r["block"]) for r in rows), population["census_block"])


if __name__ == "__main__":
    unittest.main()

import importlib.util
import unittest
from pathlib import Path

import pandas as pd

SPEC = importlib.util.spec_from_file_location(
    "coverage", Path(__file__).resolve().parents[1] / "scripts/analyse_coverage_gap.py")
CG = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CG)


class CoverageSummaryTests(unittest.TestCase):
    def test_combines_gross_without_inventing_recovered_classes(self):
        covered = pd.DataFrame({"win_out": [100., 0.], "bal_class": ["exact", "lower_bound"]})
        recovered = pd.DataFrame({"win_out": [75., 25., 0.]})
        summary = CG.combined_summary(covered, recovered)
        self.assertEqual(summary["combined_observed"], {
            "freezes": 5, "movers": 3, "observed_gross_outflow_usd": 200.,
            "observed_mover_share": .6})
        self.assertEqual(summary["covered_lower_bound_histories"], 1)
        self.assertEqual(summary["incidence_bounds_after_recovery"]["lower"], .6)
        self.assertEqual(summary["incidence_bounds_after_recovery"]["upper"], .8)
        self.assertIn("not classified", summary["rich_classes_scope"])
        self.assertNotIn("taxonomy", summary)

    def test_missingness_bounds_use_supplied_counts(self):
        self.assertEqual(CG.bounds(2, 10, 5), {
            "lower": 2 / 15, "upper": 7 / 15, "width": 5 / 15, "n_total": 15})

    def test_capped_positive_flow_already_has_known_mover_status(self):
        covered = pd.DataFrame({"win_out": [100., 0.],
                                "bal_class": ["lower_bound", "lower_bound"]})
        recovered = pd.DataFrame({"win_out": [0.]})
        summary = CG.combined_summary(covered, recovered)
        self.assertEqual(summary["capped_rows_with_unknown_mover_status"], 1)
        self.assertEqual(summary["incidence_bounds_after_recovery"]["lower"], 1 / 3)
        self.assertEqual(summary["incidence_bounds_after_recovery"]["upper"], 2 / 3)

    def test_repeated_freezes_do_not_inflate_address_counts(self):
        recovered = pd.DataFrame({"address": ["a", "a", "b", "b", "c"],
                                  "n_history_transfers": [4, 4, 0, 0, 0]})
        self.assertEqual(CG.recovered_history_counts(recovered), {
            "addresses_with_any_usdt_history": 1,
            "addresses_with_no_usdt_history_ever": 2,
            "freeze_observations_with_usdt_history": 2,
            "freeze_observations_without_usdt_history": 3,
        })


if __name__ == "__main__":
    unittest.main()

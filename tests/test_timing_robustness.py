"""Independent checks for coarsened likelihood, deadline calibration and uncertainty."""
import importlib.util
import copy
import datetime
import tempfile
import json
import math
import re
from pathlib import Path
import sys
import unittest
from unittest import mock

import numpy as np
from scipy import stats
from scipy.integrate import quad

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("timing_robustness", SCRIPTS / "timing_robustness.py")
tr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tr)


def row(t, reached=True, end=60, submitted=0, eligible=("a", "b", "c")):
    return {"q": t, "reached": reached, "followup_s": end, "s": submitted,
            "k": len(eligible), "elig": list(eligible)}


# Ten seconds before a calendar-bucket change, so short delays cross two multipliers.
EDGE = 3 * 3600 - 10
RATES = {"a": .1, "b": .02, "c": .2}
SIX = [("b0", {"mu": 2, "sigma": 1.3}), ("q1", {"mu": .05}), ("q2", {"mu": RATES}),
       ("q3", {"mu": RATES, "c": [1 + .1 * b for b in range(16)]}),
       ("q4", {"mu": RATES, "a": .35}), ("q5", {"nu": [.05, .2]})]


def clock(par, rows):
    return tr.am.CalClock(par["c"], min(p["s"] for p in rows), max(p["s"] for p in rows) + 600)


def archived():
    path = SCRIPTS.parent / "results" / "timing_robustness.json"
    return json.loads(path.read_text()) if path.exists() else None


class ObservationTests(unittest.TestCase):
    def test_zero_is_first_interval_and_partial_final_bin_is_censored(self):
        rows = [row(0), row(11, end=11), row(10, False, end=10)]
        lo, hi, event = tr.observations(rows, 3)
        np.testing.assert_array_equal(lo, [0, 9, 9])
        np.testing.assert_array_equal(hi, [3, 12, 12])
        np.testing.assert_array_equal(event, [True, False, False])

    def test_event_bins_and_terminal_survival_partition_probability(self):
        for eligible in (("a", "b", "c"), ("a", "b")):
            rows = [row(t, end=30, submitted=EDGE, eligible=eligible) for t in range(0, 30, 3)]
            rows += [row(30, False, end=30, submitted=EDGE, eligible=eligible)]
            for model, par in SIX:
                self.assertAlmostEqual(float(np.exp(tr.log_scores(model, par, rows, 3)).sum()), 1,
                                       places=12, msg=model)

    def test_interval_mass_matches_integrated_density_for_every_structural_model(self):
        for eligible in (("a", "b", "c"), ("a", "b")):
            for model, par in SIX[1:]:
                for t in (0, 9, 21):
                    p = row(t, submitted=EDGE, eligible=eligible)
                    got = math.exp(tr.log_scores(model, par, [p], 3)[0])
                    ticks = clock(par, [p]) if model == "q3" else None
                    wanted = quad(lambda x: tr.am.pred_sf(model, par, p, x, ticks)[1], t, t + 3,
                                  points=[10] if t == 9 else None, epsabs=1e-13)[0]
                    self.assertAlmostEqual(got, wanted, places=10, msg=(model, t))

    def test_calendar_exposure_matches_the_hourly_walk(self):
        rng = np.random.default_rng(0)
        for start, length in zip(rng.integers(0, 3 * tr.WEEK, 40), rng.integers(0, 40 * tr.DAY, 40)):
            phase = np.array([start % tr.WEEK], dtype=float)
            got = tr.cumulative_exposure(phase + length) - tr.cumulative_exposure(phase)
            np.testing.assert_allclose(got[0], tr.am.cal_exposure(int(start), int(start + length)),
                                       rtol=0, atol=1e-6)

    def test_relay_with_equal_stage_rates_is_the_erlang_limit(self):
        got = tr.log_scores("q5", {"nu": [.1, .1]}, [row(30, False, end=30)], 3)[0]
        self.assertAlmostEqual(got, math.log(math.exp(-3) * 4), places=12)

    def test_gamma_interval_mass_matches_integrated_density(self):
        par = {"mu": {"a": .1, "b": .02, "c": .2}, "a": .35}
        for t in (0, 3, 21):
            got = math.exp(tr.log_scores("q4", par, [row(t)], 3)[0])
            wanted = quad(lambda x: tr.am.gamma_order_sf(x, list(par["mu"].values()), 2, par["a"])[1],
                          t, t + 3, epsabs=1e-12)[0]
            self.assertAlmostEqual(got, wanted, places=12)

    def test_zero_observation_time_is_uninformative(self):
        par = {"mu": 2, "sigma": 1.3}
        self.assertEqual(tr.log_scores("b0", par, [row(0, end=0)], 3)[0], 0)

    def test_density_scores_match_existing_common_target(self):
        for eligible in (("a", "b", "c"), ("a", "b")):
            rows = [row(0, submitted=EDGE, eligible=eligible), row(60, False, eligible=eligible),
                    row(5, submitted=EDGE + 2 * tr.DAY, eligible=eligible)]
            for model, par in SIX:
                ticks = clock(par, rows) if model == "q3" else None
                self.assertAlmostEqual(float(tr.log_scores(model, par, rows).sum()),
                                       tr.am.score_target(rows, model, par, ticks)["loglik"],
                                       places=11, msg=model)


def spec_bucket(u):
    moment = datetime.datetime.fromtimestamp(u, datetime.timezone.utc)
    return moment.hour // 3 + 8 * (moment.weekday() >= 5)


def spec_survival(model, par, p, t):
    """S(t) written from the model specification, sharing no code with the scripts."""
    j, eligible = p["k"] - 1, p["elig"]
    if model == "b0":
        return 1.0 if t <= 0 else float(stats.norm.sf((math.log(t) - par["mu"]) / par["sigma"]))
    if model == "q5":
        first, second = par["nu"][0], par["nu"][min(1, len(par["nu"]) - 1)]
        if j == 1:
            return math.exp(-first * t)
        if first == second:
            return (1 + first * t) * math.exp(-first * t)
        return (second * math.exp(-first * t) - first * math.exp(-second * t)) / (second - first)
    rates = ([par["mu"]] * len(eligible) if model == "q1"
             else [max(par["mu"].get(s, 1e-12), 1e-12) for s in eligible])
    total = sum(rates)
    terms = [(total, 1.0)] if j == 1 else [(total, 1.0 - len(rates))] + [(total - r, 1.0) for r in rates]
    if model == "q4":
        return sum(a * (par["a"] / (par["a"] + b * t)) ** par["a"] for b, a in terms)
    x = t
    if model == "q3":
        x, u, end = 0.0, p["s"], p["s"] + t
        while u < end:
            step = min(end - u, 3600 - u % 3600)
            x, u = x + par["c"][spec_bucket(u)] * step, u + step
    return sum(a * math.exp(-b * x) for b, a in terms)


class SpecificationTests(unittest.TestCase):
    ROWS = [row(t, reached, end, EDGE, eligible)
            for eligible in (("a", "b", "c"), ("a", "b"), ("a", "b", "z"))
            for t, reached, end in ((0, True, 300), (7, True, 300), (65, True, 400), (299, True, 300),
                                    (298, True, 299), (60, False, 60), (0, False, 2))]
    FITS = SIX + [("q5", {"nu": [.05]}), ("q5", {"nu": [.07, .07]})]

    def test_interval_target_follows_the_written_specification(self):
        width = 3
        for model, par in self.FITS:
            expected = []
            for p in self.ROWS:
                end = width * math.floor(p["followup_s"] / width)
                if p["reached"] and p["q"] < end:
                    low = width * math.floor(p["q"] / width)
                    expected.append(math.log(spec_survival(model, par, p, low)
                                             - spec_survival(model, par, p, low + width)))
                else:
                    expected.append(math.log(spec_survival(model, par, p, end)))
            np.testing.assert_allclose(tr.log_scores(model, par, self.ROWS, width), expected,
                                       rtol=1e-9, atol=1e-12, err_msg=model)

    def test_density_target_scores_censoring_at_no_less_than_one_second(self):
        censored = [p for p in self.ROWS if not p["reached"]]
        for model, par in self.FITS:
            expected = [math.log(spec_survival(model, par, p, max(p["q"], 1.0))) for p in censored]
            np.testing.assert_allclose(tr.log_scores(model, par, censored), expected,
                                       rtol=1e-9, atol=1e-12, err_msg=model)

    def test_calendar_buckets_and_reference_follow_the_written_rule(self):
        for u in (0, EDGE, EDGE + 10, 2 * tr.DAY, 3 * tr.DAY - 1, 9 * tr.DAY + 5 * 3600):
            self.assertEqual(tr.am.cal_bucket(u), spec_bucket(u))
        train = ([row(5, end=300, submitted=EDGE) for _ in range(6)]
                 + [row(40, end=300, submitted=EDGE) for _ in range(9)] + [row(300, False, end=300)])
        seed = {"mu": dict(RATES), "c": [1.0] * tr.am.N_CAL}
        fitted, _ = tr.target_refit("q3", seed, train, 3)
        busiest = spec_bucket(EDGE + 39)
        self.assertEqual(fitted["c"][busiest], 1.0)

    def test_every_model_has_every_item(self):
        record = tr.model_specification()
        self.assertEqual(tuple(record["common"]), tr.SPEC_COMMON)
        self.assertEqual(tuple(record["models"]), tr.SPEC_MODELS)
        for name, entry in record["models"].items():
            self.assertEqual(set(entry), set(tr.SPEC_FIELDS), name)
            self.assertTrue(all(isinstance(text, str) and text for text in entry.values()), name)
        self.assertEqual(tr.ten(tr.RATE_BOX[0]), "10^{-12}")
        with self.assertRaises(ValueError):
            tr.ten(3e-4)


class DeadlineCalibrationTests(unittest.TestCase):
    def summary(self, rows, horizon=6, width=3):
        return tr.deadline_calibration(rows, {str(horizon): {"b0": [.5] * len(rows)}},
                                       width)[str(horizon)]

    def test_aligned_deadline_counts_preceding_bin_but_not_raw_boundary_event(self):
        rows = [row(0), row(3), row(6), row(6, False, end=6)]
        got = self.summary(rows)
        self.assertEqual(got["events_by_deadline"], 2)
        self.assertEqual(got["risk_at_deadline"], 3)
        self.assertEqual(got["censored_before_deadline"], 0)
        self.assertEqual(got["observed_completion_km"], .5)
        self.assertEqual(got["models"]["b0"]["predicted_minus_observed"], 0)

    def test_km_retains_early_censor_and_processes_event_before_boundary_censor(self):
        got = self.summary([row(3, False, end=3), row(3), row(9)])
        self.assertEqual(got["censored_before_deadline"], 1)
        self.assertEqual(got["observed_completion_km"], .5)  # not the raw 1/3 fraction
        tied = self.summary([row(0), row(3), row(6, False, end=6)])
        self.assertAlmostEqual(tied["observed_completion_km"], 2 / 3)

    def test_incomplete_final_event_bin_is_censored_and_support_is_not_extrapolated(self):
        rows = [row(10, end=11), row(6)]
        supported = self.summary(rows, 9)
        self.assertEqual(supported["events_by_deadline"], 1)
        self.assertEqual(supported["observed_completion_km"], .5)
        unsupported = self.summary(rows, 12)
        self.assertFalse(unsupported["horizon_supported"])
        self.assertIsNone(unsupported["observed_completion_km"])
        self.assertIsNone(unsupported["models"]["b0"]["predicted_minus_observed"])
        self.assertEqual(self.summary([row(0), row(3)], 12)["observed_completion_km"], 1)

    def test_pooled_km_is_recomputed_not_mean_of_fold_estimates(self):
        first = [row(0), row(3, False, end=3), row(9)]
        second = [row(3), row(3), row(9)]
        folded_mean = (self.summary(first)["observed_completion_km"] +
                       self.summary(second)["observed_completion_km"]) / 2
        pooled = self.summary(first + second)["observed_completion_km"]
        self.assertAlmostEqual(folded_mean, .5)
        self.assertAlmostEqual(pooled, 7 / 12)
        self.assertNotAlmostEqual(pooled, folded_mean)

    def test_deadline_probabilities_match_cdf_and_reject_unaligned_horizons(self):
        fits = {"b0": {"mu": 2, "sigma": 1.3},
                "q4": {"mu": {"a": .1, "b": .02, "c": .2}, "a": .35}}
        got = tr.deadline_predictions([row(0)], fits, 3, (6,))["6"]
        self.assertAlmostEqual(got["b0"][0], tr.stats.norm.cdf((math.log(6) - 2) / 1.3))
        wanted = quad(lambda x: tr.am.gamma_order_sf(x, [.1, .02, .2], 2, .35)[1],
                      0, 6, epsabs=1e-12)[0]
        self.assertAlmostEqual(got["q4"][0], wanted, places=12)
        with self.assertRaises(ValueError):
            tr.deadline_predictions([row(0)], fits, 3, (7,))

    def test_saved_fit_refresh_is_deterministic_and_preserves_original_outputs(self):
        path = SCRIPTS.parent / "results" / "timing_robustness.json"
        if not path.exists():
            self.skipTest("archived robustness result is absent")
        original = json.loads(path.read_text())
        first = tr.refresh_deadline_calibration(copy.deepcopy(original))
        second = tr.refresh_deadline_calibration(copy.deepcopy(original))
        self.assertEqual(first, second)
        for chain in original["chains"]:
            before, after = original["chains"][chain], first["chains"][chain]
            self.assertEqual(before["primary"], after["primary"])
            for fold_before, fold_after in zip(before["rolling"]["folds"], after["rolling"]["folds"]):
                for key, value in fold_before.items():
                    if key != "deadline_calibration":
                        self.assertEqual(value, fold_after[key])
            for key, value in before["rolling"]["pooled"].items():
                if key != "deadline_calibration":
                    self.assertEqual(value, after["rolling"]["pooled"][key])

    def test_saved_fit_refresh_rejects_changed_inputs_and_scores(self):
        path = SCRIPTS.parent / "results" / "timing_robustness.json"
        if not path.exists():
            self.skipTest("archived robustness result is absent")
        original = json.loads(path.read_text())
        changed_input = copy.deepcopy(original)
        source = next(iter(changed_input["input_sha256"]))
        changed_input["input_sha256"][source] = "invalid"
        with self.assertRaisesRegex(ValueError, "input changed"):
            tr.refresh_deadline_calibration(changed_input)
        changed_score = copy.deepcopy(original)
        changed_score["chains"]["eth"]["rolling"]["folds"][0]["interval_target_refit"]["28"]["b0_mean"] += 1
        with self.assertRaisesRegex(ValueError, "forecast score changed"):
            tr.refresh_deadline_calibration(changed_score)


class UncertaintyTests(unittest.TestCase):
    def test_zero_exposure_divergence_witness_matches_asymptotic_slope(self):
        records = [{"id": "zero", "signer": "a", "x": 0., "ev": 1.},
                   {"id": "positive", "signer": "a", "x": 5., "ev": 1.}]
        got = tr.zero_exposure_diagnostic(records)
        self.assertTrue(got["zero_exposure_unboundedness_witness_found"])
        a, b = got["rate_scale_loglik_witness"][-2:]
        expected = got["asymptotic_log_scale_coefficient"] * math.log(b["rate_multiplier"] / a["rate_multiplier"])
        self.assertAlmostEqual(b["loglik"] - a["loglik"], expected, places=8)

    def test_target_fit_uses_a_normalized_forecast_and_improves_training_score(self):
        train = [row(t, end=300) for t in (0, 2, 3, 7, 11, 14, 20, 25, 33, 40, 65, 80)]
        train += [row(300, False, end=300)]
        initial = {"mu": {"a": .1, "b": .02, "c": .2}, "a": .35}
        fitted, diagnostics = tr.target_refit("q4", initial, train, 3)
        self.assertTrue(diagnostics["converged"])
        self.assertAlmostEqual(diagnostics["training_log_score"],
                               float(tr.log_scores("q4", fitted, train, 3).mean()), places=10)
        self.assertGreaterEqual(tr.log_scores("q4", fitted, train, 3).sum(),
                                tr.log_scores("q4", initial, train, 3).sum() - 1e-6)
        partition = [row(t, end=300) for t in range(0, 300, 3)] + [row(300, False, end=300)]
        self.assertAlmostEqual(float(np.exp(tr.log_scores("q4", fitted, partition, 3)).sum()), 1, places=10)

    def test_every_structural_target_fit_is_normalized_and_no_worse_than_its_seed(self):
        delays = (0, 2, 3, 7, 11, 14, 20, 25, 33, 40, 65, 80)
        for eligible in (("a", "b", "c"), ("a", "b")):
            train = [row(t, end=300, submitted=EDGE + i * 5000, eligible=eligible)
                     for i, t in enumerate(delays * 3)]
            train += [row(300, False, end=300, submitted=EDGE, eligible=eligible)]
            partition = [row(t, end=300, submitted=EDGE, eligible=eligible) for t in range(0, 300, 3)]
            partition += [row(300, False, end=300, submitted=EDGE, eligible=eligible)]
            for model, seed in SIX[1:]:
                for width in (None, 3):
                    fitted, diagnostics = tr.target_refit(model, seed, train, width)
                    score = tr.log_scores(model, fitted, train, width)
                    self.assertAlmostEqual(diagnostics["training_log_score"], float(score.mean()),
                                           places=10, msg=model)
                    self.assertGreaterEqual(score.sum(), tr.log_scores(model, seed, train, width).sum() - 1e-6,
                                            msg=model)
                    self.assertEqual(len(diagnostics["parameter_names"]),
                                     len(diagnostics["log_distance_to_nearest_bound"]))
                self.assertAlmostEqual(float(np.exp(tr.log_scores(model, fitted, partition, 3)).sum()), 1,
                                       places=10, msg=model)

    def test_boundary_flags_follow_the_stated_tolerances(self):
        output = archived()
        if output is None:
            self.skipTest("archived robustness result is absent")
        bounded = [row for row in tr.all_fits(output) if row[-1]["bounded"]]
        for *_, d in bounded:
            distance = d["log_distance_to_nearest_bound"]
            self.assertEqual(d["boundary_parameter_indices"],
                             [i for i, v in enumerate(distance) if v < tr.BOUNDARY_LOG_TOL])
            self.assertEqual(d["boundary_parameter_indices_legacy_tolerance"],
                             [i for i, v in enumerate(distance) if v < tr.LEGACY_BOUNDARY_LOG_TOL])
        # The near-boundary Ethereum rate the stricter tolerance missed.
        first = output["chains"]["eth"]["rolling"]["folds"][0]["fit_diagnostics"]["q4"]["interval"]
        self.assertTrue(set(first["boundary_parameter_indices"])
                        - set(first["boundary_parameter_indices_legacy_tolerance"]))
        self.assertLess(output["boundary_rule"]["max_abs_training_score_change_when_flagged_clamped"], 1e-6)
        self.assertFalse(any(row[3] == "b0" for row in bounded))

    def test_constant_paired_advantage_has_degenerate_interval(self):
        rows = [row(1, submitted=i * tr.DAY) for i in range(60)]
        got = tr.paired_summary(rows, np.ones(60), np.zeros(60), reps=100)
        self.assertEqual(got["percentile_interval_95"], [1, 1])
        self.assertEqual(got["b0_minus_q4"], 1)

    def test_dependence_blocks_retain_whole_day_batches(self):
        rows = [row(1, submitted=0)] * 9 + [row(1, submitted=7 * tr.DAY)]
        got = tr.paired_summary(rows, [1] * 9 + [-1], [0] * 10, reps=1000)
        self.assertEqual(got["active_calendar_blocks"], 2)
        self.assertAlmostEqual(got["b0_minus_q4"], .8)
        self.assertEqual(got["percentile_interval_95"], [-1, 1])
        self.assertEqual(got, tr.paired_summary(rows, [1] * 9 + [-1], [0] * 10, reps=1000))

    def test_percentile_interval_support_needs_enough_blocks(self):
        coverage = [tr.percentile_reference_coverage(b) for b in range(2, 60)]
        self.assertEqual(coverage, sorted(coverage))
        self.assertGreaterEqual(tr.percentile_reference_coverage(tr.MIN_BLOCKS), tr.MIN_REFERENCE_COVERAGE)
        self.assertLess(tr.percentile_reference_coverage(tr.MIN_BLOCKS - 1), tr.MIN_REFERENCE_COVERAGE)
        for blocks, supported in ((4, False), (tr.MIN_BLOCKS - 1, False), (tr.MIN_BLOCKS, True)):
            rows = [row(1, submitted=i * 28 * tr.DAY) for i in range(blocks)]
            got = tr.block_summary(rows, np.arange(blocks) - 1.0, 28, reps=200)
            self.assertEqual(got["active_calendar_blocks"], blocks)
            self.assertIs(got["percentile_interval_supported"], supported)

    def test_jackknife_interval_is_the_t_interval_for_single_proposal_blocks(self):
        values = np.array([.4, -.1, .3, .9, -.6, .2, .5, .1, -.2, .7, .0, .3])
        rows = [row(1, submitted=i * 7 * tr.DAY) for i in range(len(values))]
        got = tr.block_summary(rows, values, reps=200)
        half = tr.stats.t.ppf(.975, len(values) - 1) * values.std(ddof=1) / math.sqrt(len(values))
        np.testing.assert_allclose(got["jackknife_t_interval_95"],
                                   [values.mean() - half, values.mean() + half], atol=1e-12)
        self.assertIs(got["jackknife_t_contains_zero"], bool(values.mean() - half <= 0))
        self.assertIsNone(tr.block_summary(rows[:1], values[:1], reps=10)["jackknife_t_interval_95"])

    def test_ranking_orders_by_mean_score_and_differences_are_b0_minus_model(self):
        rows = [row(1, submitted=i * tr.DAY) for i in range(30)]
        values = {"b0": np.full(30, -2.0), "q4": np.full(30, -1.5), "q1": np.full(30, -3.0),
                  "q5": np.full(30, -3.0) + tr.TIE_NATS / 10}
        got = tr.ranking(rows, values)
        self.assertEqual(got["order"], ["q4", "b0", "q1", "q5"])
        self.assertEqual(got["tied_with_next"], [False, False, True])
        self.assertEqual(tr.order_text(got), "q4>b0>q1=q5")
        self.assertAlmostEqual(got["models"]["q4"]["b0_minus_model"]["7"]["mean_difference"], -.5)
        self.assertIsNone(got["models"]["b0"]["b0_minus_model"])
        self.assertAlmostEqual(got["leader_minus_runner_up"]["28"]["mean_difference"], .5)

    def test_km_retains_censored_second_stage(self):
        self.assertEqual(tr.km_median([(1, True), (2, False), (10, True), (20, True)]), 10)
        self.assertIsNone(tr.km_median([(1, False), (2, False)]))

    def test_serial_association_keeps_period_order_and_removes_a_shared_trend(self):
        rows = [{"start_utc": tr.utc_day(i * tr.PERIOD_DAYS * tr.DAY), "x": x, "y": x}
                for i, x in enumerate([1., 2., 4., 7., 11., 16.])]
        got = tr.association(rows[::-1], lambda r: r["x"], lambda r: r["y"])
        self.assertTrue(got["consecutive_periods"])
        self.assertAlmostEqual(got["rho"], 1)
        # Only the identity among the six circular shifts reproduces a perfect rank agreement.
        self.assertEqual((got["circular_shift_p_value"], got["circular_shift_arrangements"]), (1 / 6, 6))
        self.assertAlmostEqual(got["first_difference_rho"], 1)
        self.assertEqual(got["first_difference_n"], 5)
        gapped = tr.association(rows[:2] + rows[3:], lambda r: r["x"], lambda r: r["y"])
        self.assertFalse(gapped["consecutive_periods"])
        self.assertIsNone(gapped["circular_shift_p_value"])
        self.assertIsNotNone(gapped["p_value_t_approximation"])

    def test_restricted_scoring_selects_proposals_without_refitting(self):
        test = [row(3, submitted=i * tr.DAY) | {"id": i} for i in range(20)]
        evaluation = {"test": test,
                      "values": {"target_refit_interval": {"b0": np.arange(20.), "q4": np.zeros(20)}},
                      "predictions": {"6": {"b0": [.5] * 20, "q4": [.25] * 20}}}
        even = tr.restricted(evaluation, lambda p: p["id"] % 2 == 0)
        got = tr.pair_scores([even], 3)
        self.assertEqual((got["n"], got["completed_n"], got["periods"]), (10, 10, 1))
        self.assertEqual(got["interval_target_refit"]["7"]["b0_minus_q4"], 9)
        self.assertEqual(got["deadline_calibration"]["6"]["models"]["q4"]["mean_predicted_completion"], .25)
        self.assertIsNone(tr.pair_scores([tr.restricted(evaluation, lambda p: False)], 3))

    def test_call_group_needs_the_token_destination(self):
        def call(function, usdt):
            return {"function": function, "destination_is_usdt": usdt}

        self.assertEqual([tr.call_group(call(f, "1")) for f in
                          ("addBlackList", "destroyBlackFunds", "removeBlackList", "issue", "")],
                         [*tr.GROUPS[:3], "other", "other"])
        self.assertEqual(tr.GROUPS[:3], ("freeze", "destruction", "removal"))
        self.assertEqual(tr.call_group(call("addBlackList", "0")), "other")

    def test_stratified_baseline_fits_large_groups_and_keeps_the_pooled_fit_for_small_ones(self):
        width, start = 3, 300 * tr.DAY

        def cohort(delays, group, first):
            return [row(t, end=3 * tr.DAY, submitted=first + i * 3600) | {"group": group}
                    for i, t in enumerate(delays)]

        fast, slow = [3 * (i % 20) for i in range(40)], [3600 + 300 * i for i in range(40)]
        train = (cohort(fast, "freeze", 200 * tr.DAY) + cohort(slow, "removal", 210 * tr.DAY)
                 + cohort(slow[:tr.MIN_TRAINING - 1], "other", 220 * tr.DAY))
        test = (cohort(fast[:10], "freeze", start) + cohort(slow[:10], "removal", start + tr.DAY)
                + cohort(fast[:5], "other", start + 2 * tr.DAY))
        seed = tr.am.fit_b0(train, start)
        pooled = {"target_refit_density": tr.target_refit("b0", seed, train)[0],
                  "target_refit_interval": tr.target_refit("b0", seed, train, width)[0]}
        scores = {"target_refit_density": {"b0": tr.log_scores("b0", pooled["target_refit_density"], test)},
                  "target_refit_interval": {
                      "b0": tr.log_scores("b0", pooled["target_refit_interval"], test, width)}}
        before = copy.deepcopy(scores)
        predictions = tr.deadline_predictions(test, {"b0": pooled["target_refit_interval"]}, width)
        typed, record = tr.b0_type(lambda p: p["group"], train, test, start, width, scores, predictions)
        self.assertEqual({g: r["own_fit"] for g, r in record.items()},
                         {"freeze": True, "destruction": False, "removal": True, "other": False})
        self.assertEqual((record["other"]["training_n"], record["other"]["parameters"]),
                         (tr.MIN_TRAINING - 1, None))
        self.assertEqual([r["heldout_n"] for r in record.values()], [10, 0, 10, 5])
        index = {g: [i for i, name in enumerate(typed["groups"]) if name == g] for g in tr.GROUPS}
        for design, stored in before.items():
            np.testing.assert_array_equal(scores[design]["b0"], stored["b0"])
            np.testing.assert_array_equal(typed["values"][design][index["other"]], stored["b0"][index["other"]])
        own = tr.log_scores("b0", record["freeze"]["parameters"]["interval"],
                            [test[i] for i in index["freeze"]], width)
        np.testing.assert_array_equal(typed["values"]["target_refit_interval"][index["freeze"]], own)
        self.assertGreater(own.mean(), before["target_refit_interval"]["b0"][index["freeze"]].mean())
        hour = str(tr.DEADLINES_S[0])
        self.assertEqual([typed["predictions"][hour][i] for i in index["other"]],
                         [predictions[hour]["b0"][i] for i in index["other"]])
        self.assertGreater(typed["predictions"][hour][index["freeze"][0]],
                           predictions[hour]["b0"][index["freeze"][0]])

    def test_typed_cells_use_the_stratified_scores_only_for_the_stratified_model(self):
        test = [row(3, submitted=i * tr.DAY) | {"id": i} for i in range(20)]
        designs = ("target_refit_interval", "target_refit_density")
        evaluation = {"test": test,
                      "values": {d: {"b0": np.arange(20.), "q4": np.zeros(20)} for d in designs},
                      "predictions": {"6": {"b0": [.5] * 20, "q4": [.25] * 20}},
                      "typed": {"groups": ["freeze"] * 12 + ["other"] * 8,
                                "values": {d: np.arange(20.) + 1 for d in designs},
                                "predictions": {"6": [.75] * 20}}}
        cell = tr.typed_scores([tr.typed_part(evaluation, lambda g: g == "freeze")], 3)
        self.assertEqual((cell["n"], cell["completed_n"], cell["periods"]), (12, 12, 1))
        self.assertEqual([cell["interval"][key]["7"]["mean_difference"] for key in
                          ("b0_minus_q4", "b0_minus_b0_type", "b0_type_minus_q4")], [5.5, -1, 6.5])
        self.assertEqual({name: m["mean_predicted_completion"]
                          for name, m in cell["deadline_calibration"]["6"]["models"].items()},
                         {"b0": .5, "b0_type": .75, "q4": .25})
        self.assertIsNone(tr.typed_scores([tr.typed_part(evaluation, lambda g: g == "removal")], 3))

    def test_another_width_keeps_the_nominal_fits_beside_refits_made_at_that_width(self):
        width, other, start = 3, 60, 300 * tr.DAY

        def cohort(delays, group, first):
            return [row(t, end=3 * tr.DAY, submitted=first + i * 3600) | {"group": group}
                    for i, t in enumerate(delays)]

        def group(p):
            return p["group"]

        fast, slow = [3 * (i % 20) for i in range(40)], [3600 + 300 * i for i in range(40)]
        train = cohort(fast, "freeze", 200 * tr.DAY) + cohort(slow, "removal", 210 * tr.DAY)
        test = cohort(fast[:10], "freeze", start) + cohort(slow[:10], "removal", start + tr.DAY)
        seeds = {"b0": tr.am.fit_b0(train, start), "q4": {"mu": RATES, "a": .35}}
        nominal = {m: tr.target_refit(m, seeds[m], train, width)[0] for m in seeds}
        at_block = tr.log_scores("b0", nominal["b0"], test, width)
        _, strata = tr.b0_type(group, train, test, start, width,
                               {d: {"b0": at_block} for d in ("target_refit_density", "target_refit_interval")}, {})
        rescored = {m: tr.log_scores(m, nominal[m], test, other) for m in seeds}
        before = copy.deepcopy(rescored)
        values, record = tr.other_width(group, train, test, start, other, seeds, rescored, strata)
        for m in seeds:
            np.testing.assert_array_equal(rescored[m], before[m])
            np.testing.assert_array_equal(values["rescored"][m], before[m])
            fitted = tr.target_refit(m, seeds[m], train, other)[0]
            np.testing.assert_array_equal(values["refit"][m], tr.log_scores(m, fitted, test, other))
        np.testing.assert_array_equal(
            values["rescored"]["b0_type"][:10],
            tr.log_scores("b0", strata["freeze"]["parameters"]["interval"], test[:10], other))
        own = record["group_fits"]["freeze"]
        self.assertEqual(set(own["parameters"]), {"interval"})
        np.testing.assert_array_equal(values["refit"]["b0_type"][:10],
                                      tr.log_scores("b0", own["parameters"]["interval"], test[:10], other))
        self.assertFalse(np.array_equal(values["refit"]["b0"], values["rescored"]["b0"]))
        self.assertEqual((record["fit_failures"], set(record["fit_diagnostics"])), ({}, {"b0", "q4"}))
        self.assertEqual({g: r["own_fit"] for g, r in record["group_fits"].items()},
                         {g: r["own_fit"] for g, r in strata.items()})

        fit = tr.target_refit

        def failing(name, *rest):
            if name == "q4":
                raise RuntimeError("no start converged")
            return fit(name, *rest)

        with mock.patch.object(tr, "target_refit", failing):
            values, record = tr.other_width(group, train, test, start, other, seeds, rescored, strata)
        self.assertIsNone(values["refit"])
        np.testing.assert_array_equal(values["rescored"]["q4"], before["q4"])
        self.assertEqual((record["fit_failures"], record["group_fits"]),
                         ({"q4": "no start converged"}, None))

    def test_moving_block_range_fixes_its_run_length_and_keeps_adjacent_blocks_together(self):
        def weekly(n):
            return [row(1, submitted=i * 7 * tr.DAY) for i in range(n)]

        self.assertEqual([tr.moving_block_range(weekly(n), np.ones(n), reps=10)["run_length_blocks"]
                          for n in (8, 9, 27, 28, 64)], [2, 3, 3, 4, 4])
        constant = tr.moving_block_range(weekly(27), np.ones(27), reps=100)
        self.assertEqual((constant["range_95"], constant["range_contains_zero"], constant["active_calendar_blocks"]),
                         ([1, 1], False, 27))
        regime = np.repeat([1., -1.], 32)
        got = tr.moving_block_range(weekly(64), regime)
        self.assertEqual(got, tr.moving_block_range(weekly(64), regime))
        low, high = tr.block_summary(weekly(64), regime, 7)["percentile_interval_95"]
        self.assertGreater(got["range_95"][1] - got["range_95"][0], high - low)

    def test_zero_status_is_spelled_out_for_each_block_length(self):
        cell = {"7": {"percentile_interval_contains_zero": False},
                "28": {"percentile_interval_contains_zero": True}}
        self.assertEqual(tr.both_lengths(cell), "the 7-day-block interval excludes zero and "
                                                "the 28-day-block interval includes zero")


class DesignRecordTests(unittest.TestCase):
    def test_overlap_status_is_derived_from_dates(self):
        cutoff, year, period = 1000 * tr.DAY, tr.TRAINING_DAYS * tr.DAY, tr.PERIOD_DAYS * tr.DAY
        cases = [(cutoff, "inside_initial_heldout", tr.PERIOD_DAYS, 0),
                 (cutoff - 10 * tr.DAY, "partly_in_initial_heldout", tr.PERIOD_DAYS - 10, 10),
                 (cutoff - period, "inside_initial_training_year", 0, tr.PERIOD_DAYS),
                 (cutoff - year - 40 * tr.DAY, "partly_in_initial_training_year", 0, tr.PERIOD_DAYS - 40),
                 (cutoff - year - period, "before_initial_training_year", 0, 0)]
        for start, status, heldout, training in cases:
            test = [{"s": start}, {"s": start + period - 1}]
            got = tr.design_overlap(start, test, cutoff)
            self.assertEqual((got["status"], got["days_in_initial_heldout"],
                              got["days_in_initial_training_year"]), (status, heldout, training))
            self.assertEqual(got["heldout_n_in_initial_heldout"], sum(p["s"] >= cutoff for p in test))
        self.assertEqual(tr.design_overlap(cutoff + 30 * tr.DAY, [], cutoff)
                         ["rolling_training_days_in_initial_heldout"], 30)

    def test_rollback_periods_follow_the_stated_rule(self):
        output = archived()
        if output is None:
            self.skipTest("archived robustness result is absent")
        for results in output["chains"].values():
            split = tr.day_ts(results["design_selection"]["initial_split_utc"])
            first = tr.day_ts(results["rolling"]["folds"][0]["start_utc"])
            rollback = results["rollback"]
            starts = sorted([tr.day_ts(f["start_utc"]) for f in rollback["folds"]]
                            + [tr.day_ts(f["start_utc"]) for f in rollback["failed_fits"]], reverse=True)
            self.assertEqual(starts, [first - (j + 1) * tr.PERIOD_DAYS * tr.DAY for j in range(len(starts))])
            self.assertEqual(tr.day_ts(rollback["stopped"]["rejected_start_utc"]),
                             starts[-1] - tr.PERIOD_DAYS * tr.DAY)
            for fold in rollback["folds"]:
                self.assertGreaterEqual(fold["training_n"], tr.MIN_TRAINING)
                before = tr.day_ts(fold["end_utc_exclusive"]) <= split - tr.TRAINING_DAYS * tr.DAY
                self.assertEqual(fold["design_overlap"]["status"] == "before_initial_training_year", before)
            for fold in results["rolling"]["folds"]:
                inside = tr.day_ts(fold["start_utc"]) >= split
                self.assertEqual(fold["design_overlap"]["status"] == "inside_initial_heldout", inside)


class ArtefactTests(unittest.TestCase):
    def setUp(self):
        self.output = archived()
        if self.output is None:
            self.skipTest("archived robustness result is absent")
        self.rows = self.output["per_period_table"]["rows"]

    def test_table_csv_and_report_are_views_of_the_json(self):
        results = SCRIPTS.parent / "results"
        self.assertEqual(tr.table_rows(self.output), self.rows)
        with tempfile.TemporaryDirectory() as folder:
            tr.write_table(self.rows, Path(folder) / "periods.csv")
            self.assertEqual((Path(folder) / "periods.csv").read_text(),
                             (results / "timing_robustness_periods.csv").read_text())
        self.assertEqual(tr.render_report(self.output), (results / "timing_robustness.md").read_text())

    def test_one_row_per_wallet_period_plus_pooled(self):
        keys = [(r["design"], r["chain"], r["period"]) for r in self.rows]
        self.assertEqual(len(keys), len(set(keys)))
        for chain, results in self.output["chains"].items():
            primary = [r for r in self.rows if (r["design"], r["chain"]) == ("primary", chain)]
            self.assertEqual([r["period"] for r in primary],
                             [str(i + 1) for i in range(tr.PRIMARY_PERIODS)] + ["pooled"])
            pooled = results["rolling"]["pooled"]["interval_target_refit"]
            self.assertEqual(primary[-1]["b0_minus_q4"], pooled["28"]["b0_minus_q4"])
            self.assertEqual([primary[-1]["ci28_low"], primary[-1]["ci28_high"]],
                             pooled["28"]["percentile_interval_95"])
            self.assertEqual(primary[-1]["heldout_n"], sum(r["heldout_n"] for r in primary[:-1]))
            rollback = [r for r in self.rows if (r["design"], r["chain"]) == ("rollback", chain)]
            self.assertEqual(sum(r["period"].isdigit() for r in rollback), len(results["rollback"]["folds"]))

    def test_interval_flags_and_lead_block_length_follow_the_block_counts(self):
        for r in self.rows:
            for days in tr.BLOCK_DAYS:
                self.assertEqual(r[f"ci{days}_supported"], r[f"blocks_{days}d"] >= tr.MIN_BLOCKS)
                self.assertEqual(r[f"ci{days}_contains_zero"], r[f"ci{days}_low"] <= 0 <= r[f"ci{days}_high"])
        periods = [r for r in self.rows if r["design"] == "primary" and r["period"] != "pooled"]
        supported = [days for days in tr.BLOCK_DAYS if all(r[f"ci{days}_supported"] for r in periods)]
        self.assertEqual(self.output["interval_support"]["lead_block_days"], max(supported))
        self.assertFalse(any(r["ci28_supported"] for r in periods))

    def test_six_model_rankings_are_sorted_and_agree_with_the_headline_pair(self):
        for results in self.output["chains"].values():
            blocks = results["rolling"]["folds"] + results["rollback"]["folds"] + [results["rolling"]["pooled"]]
            for block in blocks:
                for design in tr.RANKINGS:
                    rank = block["six_model"][design]
                    means = [rank["models"][m]["mean_log_score"] for m in rank["order"]]
                    self.assertTrue(all(a >= b - tr.TIE_NATS for a, b in zip(means, means[1:])))
                    self.assertLessEqual(set(rank["order"]), set(tr.MODELS))
                pair = block["interval_target_refit"]["7"]
                six = block["six_model"]["target_refit_interval"]["models"]["q4"]["b0_minus_model"]["7"]
                self.assertEqual(six["mean_difference"], pair["b0_minus_q4"])
                self.assertEqual(six["percentile_interval_95"], pair["percentile_interval_95"])

    def test_evidence_counts_match_the_table(self):
        for chain, results in self.output["chains"].items():
            periods = [r for r in self.rows if (r["design"], r["chain"]) == ("primary", chain)
                       and r["period"] != "pooled"]
            evidence = results["evidence"]["primary"]
            self.assertEqual(evidence["q4_ahead_point"],
                             [int(r["period"]) for r in periods if r["b0_minus_q4"] < 0])
            self.assertEqual(evidence["q4_ahead_7d_percentile_excludes_zero"],
                             [int(r["period"]) for r in periods if r["ci7_high"] < 0])
            self.assertEqual(evidence["b0_ahead_7d_percentile_excludes_zero"],
                             [int(r["period"]) for r in periods if r["ci7_low"] > 0])

    def test_population_counts_partition_the_heldout_proposals(self):
        for results in self.output["chains"].values():
            folds = results["rolling"]["folds"]
            pooled = results["population"]["primary_pooled"]
            for p in [f["population"] for f in folds] + [pooled]:
                self.assertEqual(sum(c["n"] for c in p["by_call_type"].values()), p["heldout_n"])
                self.assertEqual(p["freeze_n"], p["by_call_type"].get(tr.FREEZE, {"n": 0})["n"])
                self.assertEqual(p["freeze_n"] + p["other_n"], p["heldout_n"])
                e = p["freeze_endpoint"]
                self.assertEqual(e["same_transaction_n"] + e["separate_transaction_n"]
                                 + e["no_reconstructed_quorum_n"], e["executed_freeze_n"])
                self.assertEqual(e["executed_freeze_n"], p["freeze_n"])
            self.assertEqual(pooled["heldout_n"], sum(f["heldout_n"] for f in folds))
            self.assertEqual(pooled["freeze_n"], sum(f["population"]["freeze_n"] for f in folds))
            self.assertEqual(results["population"]["eligibility"]["horizon_days"],
                             self.output["forecast_horizon_days"])

    def test_freeze_only_scores_recombine_to_the_all_proposal_result(self):
        for results in self.output["chains"].values():
            sensitivity = results["freeze_only"]
            blocks = list(zip(sensitivity["periods"], results["rolling"]["folds"]))
            blocks.append((sensitivity["pooled"], results["rolling"]["pooled"]))
            for subset, whole in blocks:
                parts = [s for s in (subset["freeze"], subset["other"]) if s is not None]
                pair = whole["interval_target_refit"]["7"]
                self.assertEqual(sum(s["n"] for s in parts), pair["n"])
                combined = sum(s["n"] * s["interval_target_refit"]["7"]["b0_minus_q4"] for s in parts)
                self.assertAlmostEqual(combined / pair["n"], pair["b0_minus_q4"], places=10)
            self.assertEqual(sensitivity["pooled"]["freeze"]["n"],
                             results["population"]["primary_pooled"]["freeze_n"])

    def test_design_overlap_counts_cover_every_heldout_proposal(self):
        for results in self.output["chains"].values():
            design = results["design_selection"]
            for fold in results["rolling"]["folds"] + results["rollback"]["folds"]:
                o = fold["design_overlap"]
                self.assertEqual(o["heldout_n_in_initial_heldout"] + o["heldout_n_in_initial_training_year"]
                                 + o["heldout_n_in_neither"], fold["heldout_n"])
            self.assertEqual(design["primary_heldout_n_in_initial_heldout"]
                             + design["primary_heldout_n_in_initial_training_year"]
                             + design["primary_heldout_n_in_neither"], design["primary_heldout_n"])
            self.assertEqual(sum(design["rollback_heldout_n"].values()),
                             sum(f["heldout_n"] for f in results["rollback"]["folds"]))

    def test_rollback_rule_states_its_parameters_and_its_scoring_history(self):
        rule = self.output["rollback_rule"]
        self.assertEqual(re.findall(r"at least (\d+) training proposals", rule),
                         [str(self.output["rollback_min_training_proposals"])])
        self.assertNotIn("before any roll-back period was scored", rule)
        self.assertEqual((self.output["rollback_min_training_proposals"], self.output["rollback_period_days"],
                          self.output["rollback_training_days"]),
                         (tr.MIN_TRAINING, tr.PERIOD_DAYS, tr.TRAINING_DAYS))
        for results in self.output["chains"].values():
            rollback, first = results["rollback"], results["rollback"]["first_run_handling"]
            starts = {f["start_utc"] for f in rollback["folds"]}
            dropped = {d["start_utc"] for d in first["dropped_periods"]}
            self.assertLessEqual(dropped, starts)
            self.assertEqual(first["pooled_all"]["periods"], len(starts) - len(dropped))
            for fold in rollback["folds"]:
                self.assertEqual(bool(fold["six_model"]["first_run_optimizer_failures"]),
                                 fold["start_utc"] in dropped)

    def test_fitting_record_matches_the_fits(self):
        fitting = self.output["fitting"]
        self.assertFalse(fitting["models"]["b0"]["box_constrained"])
        self.assertTrue(all(fitting["models"][m]["box_constrained"] for m in tr.MODELS[1:]))
        for entry in fitting["box"]:
            self.assertEqual(entry["box_constrained"], entry["model"] != "b0")
            if entry["box_constrained"]:
                self.assertLess(entry["lower"], entry["upper"])
        for *_, model, _fit, d in tr.all_fits(self.output):
            self.assertEqual(d["optimizer"],
                             "Nelder-Mead" if len(d["parameter_names"]) <= 2 else "L-BFGS-B")
            self.assertEqual(d["bounded"], model != "b0")

    def test_fit_and_resolution_rows_agree_with_the_pooled_scores(self):
        for chain, results in self.output["chains"].items():
            pooled = results["rolling"]["pooled"]
            rows = pooled["fit_and_resolution"]
            block = tr.am.BLOCK_S[chain]
            self.assertEqual([r["fit"] for r in rows[:2]], ["native_objective", "target_density"])
            self.assertEqual([r["bin_width_s"] for r in rows[2:]], sorted({block, *tr.RESOLUTIONS_S}))
            self.assertEqual([r["fitted_to_this_score"] for r in rows],
                             [False, True] + [r["bin_width_s"] == block for r in rows[2:]])
            (at_block,) = [r for r in rows[2:] if r["bin_width_s"] == block]
            self.assertEqual(at_block["b0_minus_q4"], pooled["interval_target_refit"])
            self.assertEqual(rows[1]["b0_minus_q4"], pooled["density"])
            self.assertEqual(at_block["order"], tr.order_text(pooled["six_model"]["target_refit_interval"]))

    def test_period_rows_carry_both_intervals_and_the_reference_coverage(self):
        for r in self.rows:
            for days in tr.BLOCK_DAYS:
                self.assertEqual(r[f"coverage_{days}d"],
                                 tr.percentile_reference_coverage(r[f"blocks_{days}d"]))
                self.assertEqual(r[f"t{days}_contains_zero"], r[f"t{days}_low"] <= 0 <= r[f"t{days}_high"])

    def test_report_names_fields_not_manuscript_items(self):
        report = (SCRIPTS.parent / "results" / "timing_robustness.md").read_text()
        self.assertIsNone(re.search(r"\b(Table|Fig\.|Figure) ?\d", report))
        self.assertIn("all roll-back periods", report)

    def test_resolution_rows_say_what_was_fitted_and_refits_sit_beside_the_rescored_fits(self):
        self.assertEqual(self.output["resolution_sensitivity_status"], tr.REVISION_SENSITIVITY)
        keys = [f"{a}_minus_{b}" for a, b in tr.COMPARISONS]
        days = [str(d) for d in tr.BLOCK_DAYS]
        for chain, results in self.output["chains"].items():
            block = tr.am.BLOCK_S[chain]
            table = results["rolling"]["pooled"]["fit_and_resolution"]
            self.assertEqual([(r["fitting_bin_width_s"], r["scoring_bin_width_s"], r["refit"]) for r in table[:2]],
                             [(None, None, False), (None, None, True)])
            for r in table[2:]:
                self.assertEqual(
                    (r["fitting_target"], r["fitting_bin_width_s"], r["scoring_bin_width_s"], r["refit"]),
                    ("interval target", block, r["bin_width_s"], r["bin_width_s"] == block))
            sensitivity = results["resolution_sensitivity"]
            self.assertEqual((sensitivity["status"], sensitivity["nominal_bin_width_s"]),
                             (tr.REVISION_SENSITIVITY, block))
            typed = results["call_type"]["all_proposals"]
            designs = {"primary_pooled": "rolling", "rollback_all": "rollback"}
            for name, cell in sensitivity["sets"].items():
                rows = cell["rows"]
                self.assertEqual(
                    [(r["fitting_bin_width_s"], r["scoring_bin_width_s"], r["refit"]) for r in rows],
                    [(block, block, True)] + [pair for w in tr.RESOLUTIONS_S
                                              for pair in ((block, w, False), (w, w, True))])
                self.assertEqual({(r["n"], r["periods"]) for r in rows}, {(typed[name]["n"], typed[name]["periods"])})
                for key in keys:
                    self.assertEqual(rows[0][key], typed[name]["interval"][key])
                for i, w in enumerate(map(str, tr.RESOLUTIONS_S)):
                    kept, refit = rows[1 + 2 * i], rows[2 + 2 * i]
                    for key in keys:
                        agree = cell["agreement"][w][key]
                        self.assertEqual(agree["same_sign"], (kept[key]["7"]["mean_difference"] < 0)
                                         == (refit[key]["7"]["mean_difference"] < 0))
                        self.assertEqual(agree["same_zero_status"], all(
                            kept[key][d]["percentile_interval_contains_zero"]
                            == refit[key][d]["percentile_interval_contains_zero"] for d in days))
                    summary = cell["refit_summary"][w]
                    self.assertEqual(summary["periods"], typed[name]["periods"])
                    self.assertEqual(summary["fits"] + sum(summary["fit_failures"].values()), 2 * summary["periods"])
                    if name in designs:
                        folds = [f["resolution_refits"][w] for f in results[designs[name]]["folds"]]
                        self.assertEqual(summary["starts_not_converged"], sum(
                            not s["converged"] for f in folds for d in f["fit_diagnostics"].values()
                            for s in d["starts"]))
                        self.assertEqual(summary["fits_with_boundary_parameters"]["q4"], sum(
                            bool(f["fit_diagnostics"]["q4"]["boundary_parameter_indices"]) for f in folds))
            primary = sensitivity["sets"]["primary_pooled"]["rows"]
            for r in table[2:]:
                (same,) = [x for x in primary if x["scoring_bin_width_s"] == r["bin_width_s"]
                           and x["fitting_bin_width_s"] == block]
                for d in days:
                    self.assertAlmostEqual(same["b0_minus_q4"][d]["mean_difference"],
                                           r["b0_minus_q4"][d]["b0_minus_q4"], places=12)
                    np.testing.assert_allclose(same["b0_minus_q4"][d]["percentile_interval_95"],
                                               r["b0_minus_q4"][d]["percentile_interval_95"], atol=1e-12)

    def test_rollback_ranges_are_labelled_and_the_moving_block_range_follows_its_rule(self):
        self.assertEqual(self.output["rollback_interval_label"], tr.ROLLBACK_INTERVAL_LABEL)
        sets = (("pooled_all", "rollback_all"),
                ("pooled_before_initial_training_year", "rollback_before_initial_training_year"))
        for results in self.output["chains"].values():
            rollback, typed = results["rollback"], results["call_type"]["all_proposals"]
            self.assertEqual(rollback["interval_label"], tr.ROLLBACK_INTERVAL_LABEL)
            moving = rollback["moving_block_ranges"]
            self.assertEqual((moving["rule"], moving["assumptions"]),
                             (tr.MOVING_BLOCK_RULE, tr.MOVING_BLOCK_ASSUMPTIONS))
            for name, other in sets:
                self.assertEqual(set(moving[name]), {f"{a}_minus_{b}" for a, b in tr.COMPARISONS})
                for key, cell in moving[name].items():
                    blocks = cell["active_calendar_blocks"]
                    self.assertEqual(cell["run_length_blocks"],
                                     next(run for run in range(1, blocks + 1) if run ** 3 >= blocks))
                    self.assertAlmostEqual(cell["mean_difference"],
                                           typed[other]["interval"][key]["7"]["mean_difference"], places=12)
                    low, high = cell["range_95"]
                    self.assertLess(low, high)
                    self.assertEqual(cell["range_contains_zero"], low <= 0 <= high)

    def test_report_states_rollback_scores_as_observed_and_both_block_lengths(self):
        report = (SCRIPTS.parent / "results" / "timing_robustness.md").read_text()
        self.assertNotIn("no observable type", report)
        self.assertEqual(len(re.findall(r"^## .*historical", report, re.M)), 2)
        self.assertIn(tr.ROLLBACK_INTERVAL_LABEL, report)
        for results in self.output["chains"].values():
            line, supported, unsupported = tr.wallet_statements(results)
            cell = results["call_type"]["all_proposals"]["primary_pooled"]["interval"]["b0_type_minus_q4"]
            self.assertIn(tr.both_lengths(cell), line)
            about = [s for s in [*line.split(";"), *supported, *unsupported] if "roll-back" in s]
            self.assertGreaterEqual(len(about), 4)
            for sentence in about:
                self.assertIsNone(re.search(r"favour|exclud|leads|is ahead", sentence), sentence)
                self.assertIn(sentence, report)
            self.assertEqual(sum("observed pooled" in s for s in about), len(about))

    def test_call_type_rules_are_the_recorded_ones_and_every_proposal_is_typed(self):
        self.assertEqual(self.output["call_type_design"], json.loads(json.dumps(tr.CALL_TYPE_DESIGN)))
        self.assertEqual(set(self.output["call_type_design"]["groups"]), set(tr.GROUPS))
        for chain, results in self.output["chains"].items():
            check = results["call_type"]["validation"]
            self.assertEqual(check, json.loads(json.dumps(tr.call_type_validation(chain))))
            self.assertEqual(check["proposals_without_a_row"], 0)
            self.assertEqual(sum(check["proposals_by_group"].values()), check["proposals"])
            self.assertEqual(check["executed_proposals_compared"] + check["not_executed"], check["proposals"])
            self.assertEqual(check["type_agreements"] + len(check["type_disagreements"]),
                             check["executed_proposals_compared"])
            self.assertEqual(check["target_agreements"] + len(check["target_disagreements"]),
                             check["paired_freezes"])

    def test_call_type_cells_partition_the_heldout_proposals_and_keep_the_published_pair(self):
        pairs = ("b0_minus_q4", "b0_minus_b0_type", "b0_type_minus_q4")

        def cells(block):
            return [p["scores"] for p in block["primary_periods"]] + [
                block[name] for name in ("primary_pooled", "rollback_all",
                                         "rollback_before_initial_training_year")]

        for results in self.output["chains"].values():
            block = results["call_type"]
            by_group = [cells(block["by_group"][group]) for group in tr.GROUPS]
            for position, whole in enumerate(cells(block["all_proposals"])):
                parts = [group[position] for group in by_group if group[position] is not None]
                self.assertEqual(sum(p["n"] for p in parts), whole["n"])
                self.assertEqual(sum(p["completed_n"] for p in parts), whole["completed_n"])
                for target in ("interval", "density"):
                    mean = {key: whole[target][key]["7"]["mean_difference"] for key in pairs}
                    self.assertAlmostEqual(mean["b0_minus_b0_type"] + mean["b0_type_minus_q4"],
                                           mean["b0_minus_q4"], places=10)
                    for key in pairs:
                        self.assertAlmostEqual(
                            sum(p["n"] * p[target][key]["7"]["mean_difference"] for p in parts) / whole["n"],
                            mean[key], places=10)
            published = {"primary_pooled": results["rolling"]["pooled"],
                         "rollback_all": results["rollback"]["pooled_all"],
                         "rollback_before_initial_training_year":
                             results["rollback"]["pooled_before_initial_training_year"]}
            for name, pooled in published.items():
                cell = block["all_proposals"][name]
                for days in map(str, tr.BLOCK_DAYS):
                    ours, theirs = cell["interval"]["b0_minus_q4"][days], pooled["interval_target_refit"][days]
                    self.assertEqual(ours["mean_difference"], theirs["b0_minus_q4"])
                    self.assertEqual(ours["percentile_interval_95"], theirs["percentile_interval_95"])
                for horizon, c in pooled["deadline_calibration"].items():
                    ours = cell["deadline_calibration"][horizon]
                    self.assertEqual(ours["observed_completion_km"], c["observed_completion_km"])
                    for name_ in ("b0", "q4"):
                        self.assertEqual(ours["models"][name_], c["models"][name_])

    def test_stratified_baseline_falls_back_exactly_where_the_rule_says(self):
        for results in self.output["chains"].values():
            block = results["call_type"]
            for fold in results["rolling"]["folds"] + results["rollback"]["folds"]:
                fits = fold["call_type"]["group_fits"]
                self.assertEqual(set(fits), set(tr.GROUPS))
                self.assertEqual(sum(r["training_n"] for r in fits.values()), fold["training_n"])
                self.assertEqual(sum(r["heldout_n"] for r in fits.values()), fold["heldout_n"])
                for r in fits.values():
                    enough = r["training_n"] >= tr.MIN_TRAINING
                    self.assertEqual(r["own_fit"], enough and r["fit_failure"] is None)
                    self.assertEqual(r["parameters"] is not None, r["own_fit"])
            for position, fold in enumerate(results["rolling"]["folds"]):
                for group, r in fold["call_type"]["group_fits"].items():
                    cell = block["by_group"][group]["primary_periods"][position]["scores"]
                    self.assertEqual(r["heldout_n"], 0 if cell is None else cell["n"])
                    if cell is not None and not r["own_fit"]:
                        self.assertEqual(cell["interval"]["b0_minus_b0_type"]["7"]["mean_difference"], 0)
            for key, target in (("interval", "target_refit_interval"), ("density", "target_refit_density")):
                order = block["seven_model_order_primary_pooled"][key]
                six = results["rolling"]["pooled"]["six_model"][target]
                self.assertEqual([name for name in order["order"] if name != "b0_type"], six["order"])
                self.assertEqual(order["order"].index("b0_type") + 1, order["b0_type_rank"])
                self.assertEqual(order["mean_log_score"]["b0_type"],
                                 block["all_proposals"]["primary_pooled"][key]["mean_log_score"]["b0_type"])
                scores = order["mean_log_score"]
                self.assertEqual(order["tied_with_next"],
                                 [round(scores[a] / tr.TIE_NATS) == round(scores[b] / tr.TIE_NATS)
                                  for a, b in zip(order["order"], order["order"][1:])])
                ties = [{(a, b) for a, b, tied in zip(r["order"], r["order"][1:], r["tied_with_next"])
                         if tied and "b0_type" not in (a, b)} for r in (order, six)]
                self.assertEqual(*ties)
            printed = tr.order_text(block["seven_model_order_primary_pooled"]["interval"])
            self.assertIn(f"| {printed.upper().replace('_', '-')} |",
                          (SCRIPTS.parent / "results" / "timing_robustness.md").read_text())

    def test_model_specification_is_the_generated_one(self):
        self.assertEqual(self.output["model_specification"],
                         json.loads(json.dumps(tr.model_specification())))
        report = (SCRIPTS.parent / "results" / "timing_robustness.md").read_text()
        for text in self.output["model_specification"]["models"]["q4"].values():
            self.assertIn(text, report)

    def test_adjacent_block_correlations_have_stable_paths(self):
        for results in self.output["chains"].values():
            for block in (results["rolling"]["pooled"], results["rollback"]["pooled_all"],
                          results["rollback"]["pooled_before_initial_training_year"]):
                for days in tr.BLOCK_DAYS:
                    cell = block["adjacent_block_dependence"][str(days)]
                    self.assertEqual(set(cell), {"block_days", "adjacent_pairs", "correlation"})
                    self.assertEqual(cell["block_days"], days)
                    self.assertGreaterEqual(cell["adjacent_pairs"], 3)
                    self.assertTrue(-1 <= cell["correlation"] <= 1)

    def test_freeze_execution_medians_are_the_sample_medians_of_the_windows(self):
        published = SCRIPTS.parent / "results" / "outputs.json"
        by_year = json.loads(published.read_text())["by_year"] if published.exists() else None
        for chain, results in self.output["chains"].items():
            self.assertEqual(results["stationarity"]["median_rule"], tr.MEDIAN_RULE)
            P, kinds = tr.load_chain(chain)[0], tr.call_types(chain)
            windows = {}
            for t, p in P.items():
                if kinds[t] == tr.FREEZE:
                    windows.setdefault(tr.time.gmtime(p["sub"]).tm_year, []).append(p["exec"] - p["sub"])
            for year in results["stationarity"]["by_calendar_year"]:
                if not year["freeze"]["n"]:
                    continue
                self.assertEqual(year["freeze"]["n"], len(windows[year["year"]]))
                self.assertEqual(year["freeze"]["execution_median_s"], float(np.median(windows[year["year"]])))
                if by_year is not None:
                    self.assertEqual(round(year["freeze"]["execution_median_s"] / 3600, 2),
                                     by_year[f"{chain}_median_h"][str(year["year"])])

    def test_token_events_reconcile_with_executed_proposals_and_named_causes(self):
        for chain, results in self.output["chains"].items():
            block = results["token_event_reconciliation"]
            self.assertEqual(block, json.loads(json.dumps(tr.token_event_reconciliation(chain))))
            self.assertEqual(set(block["actions"]), set(tr.CALL_GROUPS))
            agreed = results["call_type"]["validation"]["executed_by_execution_type"]
            for action, cell in block["actions"].items():
                self.assertEqual(cell["executed_proposals_typed_at_submission"], agreed[action])
                self.assertEqual(cell["events"], cell["events_in_a_wallet_execution_transaction"]
                                 + cell["events_outside_a_wallet_execution"])
                self.assertEqual(sum(c["events"] for c in cell["outside_by_cause"]),
                                 cell["events_outside_a_wallet_execution"])
                # One event per execution and no stray pairing: the surplus is exactly the outside events.
                self.assertEqual((cell["events_in_an_execution_of_another_call_type"],
                                  cell["executed_proposals_without_an_event"], cell["duplicate_event_rows"],
                                  cell["most_events_in_one_wallet_execution_transaction"]), (0, 0, 0, 1))
                self.assertEqual(cell["events_minus_executed_proposals"],
                                 cell["events_outside_a_wallet_execution"])
                for cause in cell["outside_by_cause"]:
                    self.assertEqual(cause["entry_function"], action)
                    self.assertTrue(cause["called_contract_is_the_token"])
                    self.assertFalse(cause["sender_ever_a_wallet_owner"])
                    self.assertEqual(cause["call_argument_is_the_event_address"], cause["events"])
                    self.assertLessEqual(cause["last_utc"], block["wallet_first_execution_on_the_token_utc"])
            outside = sum(c["events_outside_a_wallet_execution"] for c in block["actions"].values())
            moves = block["ownership_transfers_in_that_window"]
            self.assertEqual(bool(moves), bool(outside))
            for move in moves:
                self.assertTrue(move["new_owner_is_the_wallet"] and move["called_contract_is_the_token"])
                self.assertTrue(block["last_token_event_outside_the_wallet_utc"] < move["utc"]
                                < block["wallet_first_execution_on_the_token_utc"])


class QuantileTests(unittest.TestCase):
    @staticmethod
    def sample(*pairs):
        return [{"k": 2, "q": float(t), "reached": bool(done)} for t, done in pairs]

    def test_even_sample_quantile_is_the_midpoint_whichever_way_the_product_rounds(self):
        below = above = 0
        for n in range(2, 402, 2):
            rows = self.sample(*((t, True) for t in range(1, n + 1)))
            self.assertEqual(tr.am.observed_quantile(rows, .5), n / 2 + .5, n)
            survival, risk = 1.0, n
            for _ in range(n // 2):
                survival, risk = survival * (1 - 1 / risk), risk - 1
            below, above = below + (survival <= .5), above + (survival > .5)
        # Both roundings of the running product occur in this range; the quantile ignored them.
        self.assertTrue(below and above)
        ten = self.sample(*((t, True) for t in range(1, 11)))
        self.assertEqual(tr.am.observed_quantile(ten, .9), 9.5)
        self.assertEqual(tr.am.observed_quantile(ten[:7], .5), 4.0)
        self.assertEqual(tr.am.observed_quantile(self.sample((1, 1), (2, 1), (2, 1), (3, 1)), .5), 2.0)
        self.assertEqual(tr.am.QUANTILE_TOL, 1e-9)

    def test_censoring_between_the_two_middle_events_leaves_the_midpoint_of_the_events(self):
        rows = self.sample((1, 1), (2, 1), (3, 1), (3.2, 0), (4, 1), (5, 1))
        self.assertEqual(tr.am.observed_quantile(rows, .5), 3.5)
        self.assertEqual(tr.am.observed_quantile(rows[::-1], .5), 3.5)
        # On the level with no later event: the lower end. Never reaching the level: no quantile.
        self.assertEqual(tr.am.observed_quantile(self.sample((1, 1), (2, 0)), .5), 1.0)
        self.assertIsNone(tr.am.observed_quantile(self.sample((1, 1), (2, 0), (3, 0)), .5))
        ignored = self.sample((1, 1), (2, 1)) + [{"k": 1, "q": 0.0, "reached": True}]
        self.assertEqual(tr.am.observed_quantile(ignored, .5), 1.5)

    def test_gap_median_shares_the_tie_rule(self):
        for n in range(2, 402, 2):
            self.assertEqual(tr.km_median([(t, True) for t in range(1, n + 1)]), n / 2 + .5, n)
        self.assertEqual(tr.km_median([(1, True), (2, True), (3, True), (3.2, False), (4, True), (5, True)]), 3.5)
        self.assertEqual(tr.km_median([(1, True), (2, False)]), 1.0)
        self.assertEqual(tr.km_median([(1, True), (2, True), (3, True)]), 2.0)


if __name__ == "__main__":
    unittest.main()

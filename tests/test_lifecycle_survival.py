"""Deterministic checks for lifecycle first-outcome incidence, its intervals and exports."""

import contextlib
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import lifecycle_survival as lifecycle

DAY = 86400


def simulated(n, seed, censor_scale=3.0):
    """Two exponential competing outcomes with independent exponential censoring; no ties."""
    rng = np.random.default_rng(seed)
    release, destruction = rng.exponential(4.0, n), rng.exponential(2.0, n)
    censor = rng.exponential(censor_scale, n)
    time = np.minimum(np.minimum(release, destruction), censor)
    code = np.where(time == censor, 0, np.where(time == release, 1, 2))
    return time, code


class CumulativeIncidenceTests(unittest.TestCase):
    def test_complete_same_cause_events_reach_one_with_zero_variance(self):
        times, incidence = lifecycle.aalen_johansen([1., 2.], [1, 1], 1)
        np.testing.assert_array_equal(times, [1., 2.])
        np.testing.assert_array_equal(incidence, [0.5, 1.])
        end = lifecycle.cif_estimates([1., 2.], [1, 1], [1])["release"]["end"]
        self.assertEqual((end["estimate"], end["se"]), (1.0, 0.0))
        # the log(-log) interval does not exist at 0 or 1 and is not invented
        self.assertEqual((end["lower"], end["upper"]), (None, None))

    def test_complete_competing_events_match_empirical_first_outcomes(self):
        times = [1., 2., 3., 4.]
        codes = [1, 2, 1, 2]
        _, release = lifecycle.aalen_johansen(times, codes, 1)
        _, destruction = lifecycle.aalen_johansen(times, codes, 2)
        np.testing.assert_allclose(release, [0.25, 0.25, 0.5, 0.5])
        np.testing.assert_allclose(destruction, [0., 0.25, 0.25, 0.5])
        np.testing.assert_allclose(release + destruction, [0.25, 0.5, 0.75, 1.])

    def test_tied_events_and_censor_share_the_pre_event_risk_set(self):
        times = [1., 1., 1., 2., 3.]
        codes = [1, 2, 0, 1, 0]
        event_times, release = lifecycle.aalen_johansen(times, codes, 1)
        _, destruction = lifecycle.aalen_johansen(times, codes, 2)
        np.testing.assert_array_equal(event_times, [1., 2.])
        np.testing.assert_allclose(release, [0.2, 0.5])
        np.testing.assert_allclose(destruction, [0.2, 0.2])
        # Input order within ties cannot change the grouped risk-set calculation.
        _, reversed_release = lifecycle.aalen_johansen(times[::-1], codes[::-1], 1)
        np.testing.assert_array_equal(release, reversed_release)

    def test_earlier_censor_is_removed_before_the_next_event(self):
        times, incidence = lifecycle.aalen_johansen([0.5, 1., 2.], [0, 1, 2], 1)
        np.testing.assert_array_equal(times, [1., 2.])
        np.testing.assert_array_equal(incidence, [0.5, 0.5])

    def test_no_observed_events_produce_no_incidence_steps(self):
        times, incidence = lifecycle.aalen_johansen([1., 2.], [0, 0], 1)
        self.assertEqual(len(times), 0)
        self.assertEqual(len(incidence), 0)

    def test_incidence_is_monotone_and_sums_with_survival_to_one(self):
        rng = np.random.default_rng(7)
        times = rng.integers(0, 40, 500).astype(float)      # many ties, exits at zero
        codes = rng.integers(0, 3, 500)
        _, at_risk, d1, d2 = lifecycle.risk_table(times, codes)
        lagged, release, destruction = lifecycle.incidence_curves(at_risk, d1, d2)
        self.assertTrue((np.diff(release) >= 0).all())
        self.assertTrue((np.diff(destruction) >= 0).all())
        survival = lagged * (1 - (d1 + d2) / at_risk)
        np.testing.assert_allclose(release + destruction + survival, 1.0, atol=1e-12)


class VarianceTests(unittest.TestCase):
    def test_hand_computed_variance_with_a_censored_address(self):
        # n=5: release at 1 and 4, destruction at 2 and 5, censored at 3.
        #   F_rel(4) = 1/5 + (3/5)(1/2) = 0.5, overall survival before 1, 2, 4 is 1, 0.8, 0.6
        #   overall-hazard term  0.3^2/(5*4) + 0.3^2/(4*3)        = 0.0045 + 0.0075
        #   cause term           1*(1*4)/5^3 + 0.6^2*(1*1)/2^3    = 0.032  + 0.045
        #   cross term           -2 * 0.3*1*1/5^2                 = -0.024
        times, codes = [1., 2., 3., 4., 5.], [1, 2, 0, 1, 2]
        _, at_risk, d1, d2 = lifecycle.risk_table(times, codes)
        self.assertAlmostEqual(lifecycle.cif_variance(at_risk, d1, d2, 1, 3), 0.065, places=12)
        row = lifecycle.cif_estimates(times, codes, [4])["release"]["4"]
        self.assertAlmostEqual(row["estimate"], 0.5, places=12)
        self.assertAlmostEqual(row["se"], math.sqrt(0.065), places=12)
        half = lifecycle.Z * math.sqrt(0.065) / (0.5 * math.log(2))
        self.assertAlmostEqual(row["lower"], 0.5 ** math.exp(half), places=12)
        self.assertAlmostEqual(row["upper"], 0.5 ** math.exp(-half), places=12)
        self.assertEqual(row["at_risk_before"], 2)

    def test_variance_without_censoring_is_the_binomial_variance(self):
        rng = np.random.default_rng(11)
        times = rng.permutation(60).astype(float)
        codes = rng.integers(1, 3, 60)
        for label, target in lifecycle.OUTCOMES:
            for horizon in (9, 30, 59):
                row = lifecycle.cif_estimates(times, codes, [horizon])[label][str(horizon)]
                p = float(((codes == target) & (times <= horizon)).mean())
                self.assertAlmostEqual(row["estimate"], p, places=12)
                self.assertAlmostEqual(row["se"] ** 2, p * (1 - p) / 60, places=12)

    def test_interval_brackets_the_estimate_inside_the_unit_interval(self):
        times, codes = simulated(300, seed=3, censor_scale=1.0)
        estimates = lifecycle.cif_estimates(times, codes, [0.05, 0.5, 2, 8])
        for label, _ in lifecycle.OUTCOMES:
            for row in estimates[label].values():
                if row["lower"] is None:
                    self.assertEqual(row["estimate"], 0.0)
                    continue
                self.assertTrue(0 < row["lower"] < row["estimate"] < row["upper"] < 1)

    def test_lifelines_gives_the_same_estimate_variance_and_bounds(self):
        times, codes = simulated(250, seed=5)
        horizons = [0.25, 1, 3]
        ours = lifecycle.cif_estimates(times, codes, horizons)
        theirs = lifecycle.lifelines_cif(times, codes, horizons)
        for label, _ in lifecycle.OUTCOMES:
            for name, row in ours[label].items():
                for field in ("estimate", "se", "lower", "upper"):
                    self.assertAlmostEqual(row[field], theirs[label][name][field], places=10)

    def test_lifelines_loses_exits_at_duration_zero_unless_offset(self):
        times = [0., 0., 1., 2., 3., 4.]
        codes = [2, 2, 1, 0, 2, 0]
        ours = lifecycle.cif_estimates(times, codes, [1])["destruction"]["1"]
        theirs = lifecycle.lifelines_cif(times, codes, [1])["destruction"]["1"]
        self.assertAlmostEqual(ours["estimate"], 2 / 6, places=12)
        self.assertAlmostEqual(theirs["estimate"], 2 / 6, places=12)
        self.assertAlmostEqual(theirs["unshifted_estimate"], 0.0, places=12)

    def test_bootstrap_agrees_with_the_analytic_interval(self):
        times, codes = simulated(600, seed=9)
        horizons = [0.5, 1.5, 4]
        analytic = lifecycle.cif_estimates(times, codes, horizons)
        boot = lifecycle.bootstrap_cif(times, codes, horizons, seed=1, reps=1000)
        for label, _ in lifecycle.OUTCOMES:
            for horizon in map(str, horizons):
                a, b = analytic[label][horizon], boot[label][horizon]
                self.assertAlmostEqual(b["se"] / a["se"], 1.0, delta=0.12)
                self.assertAlmostEqual(b["mean"], a["estimate"], delta=0.01)
                self.assertAlmostEqual(b["lower"], a["lower"], delta=0.012)
                self.assertAlmostEqual(b["upper"], a["upper"], delta=0.012)

    def test_bootstrap_is_reproducible_from_its_seed(self):
        times, codes = simulated(80, seed=2)
        first = lifecycle.bootstrap_cif(times, codes, [1], seed=4, reps=150)
        self.assertEqual(first, lifecycle.bootstrap_cif(times, codes, [1], seed=4, reps=150))
        self.assertNotEqual(first, lifecycle.bootstrap_cif(times, codes, [1], seed=5, reps=150))

    def test_block_bootstrap_widens_the_interval_when_blocks_share_an_outcome(self):
        times, codes = simulated(150, seed=6)
        times, codes = np.repeat(times, 4), np.repeat(codes, 4)   # each block: 4 identical addresses
        blocks = np.repeat(np.arange(150), 4)
        analytic = lifecycle.cif_estimates(times, codes, [1.5])["destruction"]["1.5"]
        boot = lifecycle.bootstrap_cif(times, codes, [1.5], seed=3, reps=1000, clusters=blocks)
        # four perfectly dependent addresses carry the information of one: SE doubles
        self.assertAlmostEqual(boot["destruction"]["1.5"]["se"] / analytic["se"], 2.0, delta=0.25)

    def test_exact_binomial_interval_exists_where_the_log_log_interval_does_not(self):
        none = lifecycle.exact_binomial(0, 331)
        self.assertTrue(none["zero_events"])
        self.assertEqual(none["lower"], 0.0)
        self.assertAlmostEqual(none["upper"], 1 - 0.025 ** (1 / 331), places=12)
        every = lifecycle.exact_binomial(40, 40)
        self.assertEqual(every["upper"], 1.0)
        self.assertAlmostEqual(every["lower"], 0.025 ** (1 / 40), places=12)
        half = lifecycle.exact_binomial(1, 2)                 # symmetric by construction
        self.assertFalse(half["zero_events"])
        self.assertAlmostEqual(half["lower"], 1 - half["upper"], places=12)
        self.assertAlmostEqual(half["lower"], 1 - 0.975 ** 0.5, places=12)

    def test_a_cell_without_events_prints_its_exact_upper_limit(self):
        cell = {"estimate": 0.0, "se": 0.0, "lower": None, "upper": None,
                "exact_binomial": lifecycle.exact_binomial(0, 331)}
        self.assertEqual(lifecycle.interval(cell), "0.0 (0.0-1.1 exact)")
        self.assertEqual(lifecycle.interval({"estimate": 0.0, "lower": None, "upper": None}),
                         "0.0 (-)")


def frame(rows, snapshot):
    """(address, entry day, exit day or None, code) -> cohort frame as build_cohort returns."""
    out = pd.DataFrame(rows, columns=["address", "entry_day", "exit_day", "code"])
    out["entry_ts"] = (out.entry_day * DAY).astype("int64")
    exit_day = out.exit_day.astype(float).fillna(snapshot / DAY)
    out["time"] = exit_day - out.entry_day
    out["cohort_year"] = pd.to_datetime(out.entry_ts, unit="s").dt.year
    return out[["address", "time", "code", "entry_ts", "cohort_year"]]


class CohortTests(unittest.TestCase):
    def test_support_separates_observed_assumed_and_unsupported_horizons(self):
        snapshot = 1000 * DAY
        entries = np.arange(100)                      # 100 addresses, one per day, none exit
        coh = frame([(str(i), int(d), None, 0) for i, d in enumerate(900 + entries)], snapshot)
        self.assertEqual(lifecycle.support(coh, snapshot, 1), ("full", 1.0))
        status, entered = lifecycle.support(coh, snapshot, 51)
        self.assertEqual((status, entered), ("partial", 0.5))
        self.assertEqual(lifecycle.support(coh, snapshot, 52)[0], None)
        # enough early entrants, but too few of them still at risk
        exits = frame([(str(i), int(d), int(d) + 1, 2) for i, d in enumerate(900 + entries)],
                      snapshot)
        self.assertEqual(lifecycle.support(exits, snapshot, 30)[0], None)

    def test_small_cohorts_get_counts_only_and_full_support_is_a_proportion(self):
        snapshot = 2000 * DAY
        rows = [(f"a{i}", 10 + i % 5, 10 + i % 5 + (i % 7) * 20, 1 + i % 2)
                for i in range(120)]                                     # year 1970
        rows += [(f"b{i}", 400, None, 0) for i in range(3)]               # year 1971
        table = lifecycle.cohort_table(frame(rows, snapshot), snapshot, seed=1)
        self.assertEqual([r["n"] for r in table], [120, 3])
        self.assertFalse(table[1]["estimated"])
        self.assertEqual(table[1]["horizons"], {})
        cell = table[0]["horizons"]["30"]
        self.assertEqual(cell["support"], "full")
        observed = sum(1 for i in range(120) if i % 2 == 1 and (i % 7) * 20 <= 30) / 120
        self.assertAlmostEqual(cell["destruction"]["estimate"], observed, places=12)
        by_block = cell["destruction"]["block_bootstrap"]
        self.assertEqual(by_block["clusters"], 5)                # entry days 10..14
        self.assertAlmostEqual(by_block["se_ratio"], by_block["se"] / cell["destruction"]["se"])
        self.assertLessEqual(by_block["lower"], by_block["upper"])

    def two_cohorts(self, snapshot_day):
        """Sixty one-address blocks per year; half destroyed in 1970, a quarter in 1971."""
        rows = [(f"a{i}", i, i + 5 if i % 2 == 0 else None, 2 if i % 2 == 0 else 0)
                for i in range(60)]
        rows += [(f"b{i}", 365 + i, 370 + i if i % 4 == 0 else None, 2 if i % 4 == 0 else 0)
                 for i in range(60)]
        snapshot = snapshot_day * DAY
        return lifecycle.heterogeneity(
            lifecycle.cohort_table(frame(rows, snapshot), snapshot, seed=2))

    def test_block_level_equality_needs_enough_blocks_carrying_the_outcome(self):
        tests = {(t["outcome"], t["horizon"]): t for t in self.two_cohorts(3000)}
        destruction = tests["destruction", 365]
        self.assertFalse(destruction["includes_partial_support"])
        level = destruction["block_level"]
        self.assertEqual((level["cohorts"], level["clusters"], level["clusters_with_outcome"]),
                         ([1970, 1971], [60, 60], [30, 15]))
        self.assertTrue(level["computed"])
        self.assertEqual(level["df"], 1)
        self.assertLess(level["p_value"], 0.05)
        release = tests["release", 365]["block_level"]        # nobody is released
        self.assertFalse(release["computed"])
        self.assertIn("carrying the outcome", release["reason"])
        self.assertIsNone(release["wald_chi2"])

    def test_partly_supported_cohorts_are_named_and_left_out_of_the_block_level_test(self):
        tests = {(t["outcome"], t["horizon"]): t for t in self.two_cohorts(760)}
        year = tests["destruction", 365]
        self.assertEqual(year["cohorts"], [1970, 1971])
        self.assertTrue(year["includes_partial_support"])
        self.assertEqual(year["partial_support_cohorts"], [1971])
        self.assertEqual(year["block_level"]["cohorts"], [1970])
        self.assertFalse(year["block_level"]["computed"])
        self.assertIn("fewer than two", year["block_level"]["reason"])

    def chains(self, shares):
        """Stratum A always destroyed at day 10, stratum B never; chains differ only in mix."""
        snapshot = 1000 * DAY
        out = []
        for share in shares:
            rows = [(f"x{i}", 0, 10 if i < share else None, 2 if i < share else 0)
                    for i in range(100)]
            coh = frame(rows, snapshot)
            coh["stratum"] = np.where(np.arange(100) < share, "A", "B")
            out.append(coh)
        return out, snapshot

    def test_gap_from_mix_alone_is_attributed_wholly_to_composition(self):
        (eth, tron), snapshot = self.chains((80, 20))
        got = lifecycle.standardisation(eth, tron, "stratum", ["A", "B"], seed=1, reps=50)
        block = got["outcomes"]["destruction"]
        self.assertAlmostEqual(block["gap"]["estimate"], 0.6, places=12)
        self.assertAlmostEqual(block["ethereum_at_tron_mix"]["estimate"], 0.2, places=12)
        self.assertAlmostEqual(block["tron_at_ethereum_mix"]["estimate"], 0.8, places=12)
        for key in ("composition_share_ethereum_reweighted", "composition_share_tron_reweighted"):
            self.assertAlmostEqual(block[key]["estimate"], 1.0, places=12)
        # every address shares one first-freeze block here, so block resampling cannot vary
        self.assertEqual(got["block_bootstrap"]["clusters"], {"Ethereum": 1, "Tron": 1})
        self.assertAlmostEqual(block["gap"]["block_bootstrap_lower"], 0.6, places=12)
        self.assertAlmostEqual(block["gap"]["block_bootstrap_upper"], 0.6, places=12)
        split = lifecycle.kitagawa(eth, tron, "stratum", ["A", "B"],
                                   {"Ethereum": snapshot, "Tron": snapshot}, seed=3)
        destruction = split["outcomes"]["destruction"]
        self.assertAlmostEqual(destruction["composition"], 0.6, places=12)
        self.assertAlmostEqual(destruction["within_stratum"], 0.0, places=12)
        rows = destruction["by_stratum"]
        self.assertEqual([(r["ethereum_n"], r["tron_n"]) for r in rows], [(80, 20), (20, 80)])
        self.assertAlmostEqual(sum(r["composition_contribution"] for r in rows), 0.6, places=12)
        self.assertAlmostEqual(sum(r["within_stratum_contribution"] for r in rows), 0.0, places=12)
        for unit in ("address", "block"):
            share = destruction["bootstrap"][unit]["composition_share"]
            # rates are 1 and 0 in every resample, so the whole gap is always composition
            self.assertAlmostEqual(share["lower"], 1.0, places=12)
            self.assertAlmostEqual(share["upper"], 1.0, places=12)

    def test_equal_mix_leaves_nothing_for_composition(self):
        (eth, tron), _ = self.chains((50, 50))
        tron = tron.assign(code=0, time=1000.0)          # same mix, no destruction on Tron
        got = lifecycle.standardisation(eth, tron, "stratum", ["A", "B"], seed=1, reps=50)
        block = got["outcomes"]["destruction"]
        self.assertAlmostEqual(block["ethereum_at_tron_mix"]["estimate"],
                               block["ethereum"]["estimate"], places=12)
        self.assertAlmostEqual(block["composition_share_ethereum_reweighted"]["estimate"], 0.0,
                               places=12)
        self.assertAlmostEqual(got["effective_sample_size"]["ethereum_at_tron_mix"], 100.0)


class FakeCache:
    def __init__(self, pages):
        self.pages = pages

    def get(self, name, request):
        return {"result": self.pages[request["params"]["fromBlock"]]}


def log(block, index, tx):
    return {"transactionHash": tx, "logIndex": index, "blockNumber": hex(block),
            "timeStamp": hex(1000 + block), "data": "0x" + "0" * 24 + "ab" * 20}


class SnapshotCompletenessTests(unittest.TestCase):
    def test_capped_page_resumes_from_the_last_block_seen_and_deduplicates(self):
        pages = {0: [log(5, "0x", "0xa"), log(6, "0x1", "0xb"), log(7, "0x", "0xc")],
                 7: [log(7, "0x", "0xc"), log(7, "0x3", "0xd"), log(9, "0x2", "0xe")],
                 9: [log(9, "0x2", "0xe")]}
        with patch.object(lifecycle, "ETH_PAGE", 3):
            rows, requests = lifecycle.eth_logs(FakeCache(pages), "AddedBlackList", 20)
        self.assertEqual(sorted(rows), [("0xa", 0), ("0xb", 1), ("0xc", 0), ("0xd", 3), ("0xe", 2)])
        self.assertEqual([(r["from"], r["returned"], r["new"], r["capped"]) for r in requests],
                         [(0, 3, 3, True), (7, 3, 2, True), (9, 1, 0, False)])

    def test_a_cap_that_cannot_be_resumed_stops_the_run(self):
        one_block = [log(7, "0x", "0xa"), log(7, "0x1", "0xb"), log(7, "0x2", "0xc")]
        no_overlap = {0: one_block[:2] + [log(8, "0x", "0xd")], 8: [log(9, "0x", "0xe")]}
        with patch.object(lifecycle, "ETH_PAGE", 3):
            with self.assertRaises(SystemExit):
                lifecycle.eth_logs(FakeCache({0: one_block, 7: one_block}), "AddedBlackList", 20)
            with self.assertRaises(SystemExit):
                lifecycle.eth_logs(FakeCache(no_overlap), "AddedBlackList", 20)

    def test_comparison_counts_missing_extra_and_late_file_rows(self):
        chain = [("a", 1, 10, "", "t1"), ("b", 2, 20, "", "t2")]
        held = [("a", 1, 10, "", "t1"), ("c", 2, 20, "", "t3"), ("d", 9, 90, "", "t4")]
        got = lifecycle._compare(chain, held, 5, [])
        self.assertEqual((got["on_chain"], got["in_file"], got["missing_from_file"],
                          got["not_on_chain"], got["in_file_after_snapshot"]), (2, 2, 1, 1, 1))

    def test_stated_blocks_reproduce_from_cached_chain_responses(self):
        evidence = lifecycle.snapshot_evidence()
        for chain, snap in evidence.items():
            self.assertEqual(snap["block"], lifecycle.SNAPSHOT_BLOCK[chain])
            self.assertLess(snap["timestamp"], lifecycle.SNAPSHOT_BOUNDARY)
            self.assertGreaterEqual(snap["next_block_timestamp"], lifecycle.SNAPSHOT_BOUNDARY)
            self.assertEqual(set(snap["events"]), set(lifecycle.EVENTS))
            for event in snap["events"].values():
                self.assertEqual(event["on_chain"], event["in_file"])
                self.assertEqual((event["missing_from_file"], event["not_on_chain"],
                                  event["in_file_after_snapshot"]), (0, 0, 0))
                # every capped request is followed by another; only the last is complete
                self.assertEqual([r["capped"] for r in event["requests"]],
                                 [True] * (len(event["requests"]) - 1) + [False])


class LifecycleExportTests(unittest.TestCase):
    def test_first_outcome_is_retained_and_exports_carry_intervals(self):
        events = pd.DataFrame([
            ("a", "add", 0),
            ("a", "des", 86400),
            ("a", "rem", 172800),  # later release does not replace destruction
            ("b", "add", 0),
            ("b", "rem", 2 * 86400),
            ("c", "add", 86400),
        ], columns=["address", "event", "ts"])
        events["seq"] = np.arange(len(events))
        snapshot = 400 * DAY
        evidence = {chain: {"block": 7, "block_hash": "0x07", "timestamp": snapshot,
                            "utc": "1971-02-05T00:00:00+00:00", "rule": "test block",
                            "source": "test", "events": {}}
                    for chain in ("Ethereum", "Tron")}
        balances = pd.DataFrame({"address": ["a", "b", "c"], "entry_ts": [0, 0, 86400],
                                 "balance_at_freeze": [5.0, 5000.0, 5.0]})
        sizes = pd.DataFrame({"address": ["a", "b", "c"], "entry_ts": [0, 0, 86400],
                              "size_class": ["<1e3", "1e3-1e5", "zero"],
                              "frozen_balance_raw": [5e6, 5e9, 0.0]})
        with tempfile.TemporaryDirectory() as directory:
            temporary_root = Path(directory)
            (temporary_root / "results").mkdir()
            (temporary_root / "data").mkdir()
            for path in (*lifecycle.BALANCE_FILE.values(), *lifecycle.SIZE_FILE.values()):
                (temporary_root / path).write_text("stub\n")
            (temporary_root / lifecycle.SIZE_ARTEFACT).write_text(json.dumps(
                {"size_classes": {"classes": [{"label": label, "rule": "test"} for label in SIZES]}}))
            with patch.object(lifecycle, "ROOT", temporary_root), \
                    patch.object(lifecycle, "load_eth", return_value=events), \
                    patch.object(lifecycle, "load_tron", return_value=events), \
                    patch.object(lifecycle, "snapshot_evidence", return_value=evidence), \
                    patch.object(lifecycle, "load_balances", return_value=balances), \
                    patch.object(lifecycle, "load_sizes", side_effect=lambda chain: sizes.assign(
                        exactness=lifecycle.SIZE_EXACT[chain])), \
                    contextlib.redirect_stdout(io.StringIO()):
                lifecycle.main([])
            exported = json.loads((temporary_root / "results/lifecycle_survival.json").read_text())
            cohorts = json.loads((temporary_root / "results/lifecycle_by_cohort.json").read_text())
            report = (temporary_root / "results/lifecycle_survival.md").read_text()
            cohort = pd.read_csv(temporary_root / "results/lifecycle_cohort_tron.csv")
        self.assertEqual(list(cohort.columns), ["address", "time", "code", "entry_ts", "cohort_year"])
        self.assertEqual(cohort.time.tolist(), [1.0, 2.0, 399.0])
        for row in exported:
            self.assertEqual((row["n_addresses"], row["n_released"], row["n_destroyed"],
                              row["n_censored"]), (3, 1, 1, 1))
            self.assertEqual((row["snapshot"], row["snapshot_block"]), (snapshot, 7))
            for outcome in ("release", "destruction"):
                self.assertAlmostEqual(row[outcome]["cif_final"], 1 / 3)
                end = row[outcome]["cif_ci"]["end"]
                self.assertAlmostEqual(end["se"] ** 2, (1 / 3) * (2 / 3) / 3)
                self.assertTrue(0 < end["lower"] < 1 / 3 < end["upper"] < 1)
                self.assertAlmostEqual(row[outcome]["cif_ci_lifelines"]["end"]["se"], end["se"])
                self.assertIn("se", row[outcome]["cif_ci_bootstrap"]["end"])
        self.assertEqual(set(cohorts["chains"]), {"Ethereum", "Tron"})
        self.assertEqual(cohorts["chains"]["Tron"]["cohorts"][0]["n"], 3)
        self.assertIn("standardised_by_cohort", cohorts["decomposition"])
        by_size = cohorts["decomposition"]["by_size"]
        self.assertEqual(by_size["coverage"]["Tron"]["n_exact_class"], 3)
        self.assertEqual(by_size["legacy_class_comparison"]["Ethereum"]["changed_class"], 1)
        self.assertFalse(by_size["decompositions"]["by_cohort_and_size"]["supported"])
        self.assertEqual(cohorts["decomposition"]["standardised_by_balance"]["superseded_by"],
                         "decomposition.by_size.decompositions.by_size")
        self.assertIn("Marubini-Valsecchi", report)
        self.assertIn("not permanently absorbing contract states", report)
        self.assertIn("Administrative censoring alone does not establish", report)

    def test_shipped_estimates_rebuild_from_first_party_events(self):
        shipped = json.loads((ROOT / "results/lifecycle_survival.json").read_text())
        ledgers = {"Ethereum": lifecycle.load_eth(), "Tron": lifecycle.load_tron()}
        for row in shipped:
            snap = row["snapshot_verification"]
            self.assertEqual(row["snapshot_block"], lifecycle.SNAPSHOT_BLOCK[row["chain"]])
            self.assertEqual(row["snapshot"], snap["timestamp"])
            rebuilt, cohort = lifecycle.analyse(row["chain"], ledgers[row["chain"]], row["snapshot"])
            for key, value in rebuilt.items():
                if isinstance(value, dict):
                    self.assertEqual({k: row[key][k] for k in value}, value, key)
                else:
                    self.assertEqual(row[key], value, key)
            self.assertEqual(row["n_addresses"], row["n_released"]
                             + row["n_destroyed"] + row["n_censored"])
            exported = pd.read_csv(ROOT / f"results/lifecycle_cohort_{row['chain'].lower()}.csv")
            pd.testing.assert_frame_equal(exported, cohort, check_dtype=False, rtol=1e-12)

    def test_shipped_intervals_agree_across_the_three_methods(self):
        shipped = json.loads((ROOT / "results/lifecycle_survival.json").read_text())
        names = [str(h) for h in lifecycle.CI_HORIZONS] + ["end"]
        for row in shipped:
            self.assertEqual(row["method_agreement"]["exit_times_shared_by_both_outcomes"], 0)
            for outcome in ("release", "destruction"):
                block = row[outcome]
                for name in names:
                    a = block["cif_ci"][name]
                    theirs, boot = block["cif_ci_lifelines"][name], block["cif_ci_bootstrap"][name]
                    self.assertTrue(0 < a["lower"] < a["estimate"] < a["upper"] < 1)
                    for field in ("estimate", "se", "lower", "upper"):
                        self.assertAlmostEqual(a[field], theirs[field], places=9)
                    self.assertAlmostEqual(boot["se"] / a["se"], 1.0, delta=0.06)
                    self.assertAlmostEqual(boot["lower"], a["lower"], delta=0.004)
                    self.assertAlmostEqual(boot["upper"], a["upper"], delta=0.004)

    def test_shipped_cohorts_partition_each_chain(self):
        shipped = {r["chain"]: r for r in json.loads(
            (ROOT / "results/lifecycle_survival.json").read_text())}
        cohorts = json.loads((ROOT / "results/lifecycle_by_cohort.json").read_text())
        for chain, block in cohorts["chains"].items():
            for field in ("n", "n_released", "n_destroyed", "n_censored"):
                total = shipped[chain]["n_addresses" if field == "n" else field]
                self.assertEqual(sum(c[field] for c in block["cohorts"]), total)
            exported = pd.read_csv(ROOT / f"results/lifecycle_cohort_{chain.lower()}.csv")
            for c in block["cohorts"]:
                self.assertEqual(c["estimated"], c["n"] >= lifecycle.MIN_COHORT_N)
                sub = exported[exported.cohort_year == c["cohort_year"]]
                for horizon, cell in c["horizons"].items():
                    if cell["support"] != "full":
                        self.assertGreaterEqual(cell["share_entered_before"],
                                                lifecycle.SUPPORT_SHARE)
                        continue
                    # nothing is censored before a fully supported horizon
                    observed = float(((sub.code == 2) & (sub.time <= int(horizon))).mean())
                    self.assertAlmostEqual(cell["destruction"]["estimate"], observed, places=12)

    def test_shipped_block_level_fields_are_consistent(self):
        shipped = {r["chain"]: r for r in json.loads(
            (ROOT / "results/lifecycle_survival.json").read_text())}
        cohorts = json.loads((ROOT / "results/lifecycle_by_cohort.json").read_text())

        def check(cell, by_block, most):
            self.assertLessEqual(by_block["clusters_with_outcome"], by_block["clusters"])
            self.assertLessEqual(by_block["clusters"], most)
            self.assertLessEqual(by_block["lower"], by_block["upper"])
            if cell["se"] > 0:
                self.assertAlmostEqual(by_block["se_ratio"], by_block["se"] / cell["se"])

        for chain, block in cohorts["chains"].items():
            row = shipped[chain]
            for outcome in ("release", "destruction"):
                for name, cell in row[outcome]["cif_ci_block_bootstrap"].items():
                    self.assertEqual(cell["clusters"], row["method_agreement"]["first_freeze_blocks"])
                    self.assertAlmostEqual(cell["se_ratio"],
                                           cell["se"] / row[outcome]["cif_ci"][name]["se"])
                full_year = block["censoring_check"]["one_year"][outcome][
                    "observed_among_entered_one_year_before"]
                check(full_year, full_year["block_bootstrap"],
                      block["censoring_check"]["entered_at_least_one_year_before"]["n"])
                for c in block["cohorts"]:
                    for cell in c["horizons"].values():
                        check(cell[outcome], cell[outcome]["block_bootstrap"], c["n"])
            support = {(c["cohort_year"], int(h)): cell["support"]
                       for c in block["cohorts"] for h, cell in c["horizons"].items()}
            for test in block["heterogeneity"]:
                partial = [y for y in test["cohorts"] if support[y, test["horizon"]] == "partial"]
                self.assertEqual(test["partial_support_cohorts"], partial)
                self.assertEqual(test["includes_partial_support"], bool(partial))
                level = test["block_level"]
                self.assertEqual(level["cohorts"], [y for y in test["cohorts"] if y not in partial])
                self.assertEqual(level["computed"], level["reason"] is None)
                self.assertEqual(level["computed"], level["p_value"] is not None)
                if level["computed"]:
                    self.assertGreaterEqual(min(level["clusters"]), lifecycle.MIN_BLOCKS)
                    self.assertGreaterEqual(min(level["clusters_with_outcome"]),
                                            lifecycle.MIN_OUTCOME_BLOCKS)
        for key in ("observed_one_year_by_cohort", "observed_one_year_by_balance"):
            split = cohorts["decomposition"][key]
            for outcome in split["outcomes"].values():
                rows = outcome["by_stratum"]
                self.assertEqual(sum(r["ethereum_n"] for r in rows), split["n"]["Ethereum"])
                self.assertEqual(sum(r["tron_n"] for r in rows), split["n"]["Tron"])
                self.assertAlmostEqual(sum(r["composition_contribution"] for r in rows),
                                       outcome["composition"], places=12)
                self.assertAlmostEqual(sum(r["within_stratum_contribution"] for r in rows),
                                       outcome["within_stratum"], places=12)
                for unit in ("address", "block"):
                    share = outcome["bootstrap"][unit]["composition_share"]
                    self.assertEqual(outcome["bootstrap"][unit]["replicates_with_an_empty_stratum"], 0)
                    self.assertTrue(share["lower"] < outcome["composition_share"] < share["upper"])

    def test_shipped_size_classes_follow_the_delivered_rules(self):
        cohorts = json.loads((ROOT / "results/lifecycle_by_cohort.json").read_text())
        decomposition = cohorts["decomposition"]
        by_size = decomposition["by_size"]
        delivered = json.loads((ROOT / lifecycle.SIZE_ARTEFACT).read_text())["size_classes"]
        self.assertEqual(by_size["rules"]["size_classes"], delivered)
        labels = [c["label"] for c in delivered["classes"]]
        for chain in ("Ethereum", "Tron"):
            coverage = by_size["coverage"][chain]
            self.assertEqual(sum(e["n"] for e in coverage["by_exactness"].values()), coverage["n"])
            self.assertEqual(coverage["by_exactness"][lifecycle.SIZE_EXACT[chain]]["n"],
                             coverage["n_exact_class"])
            for table, fields in (("observed_one_year", ("n", "n_released", "n_destroyed", "n_neither")),
                                  ("aalen_johansen_one_year", ("n", "n_released", "n_destroyed", "n_censored"))):
                rows = {r["size_class"]: r for r in by_size[table][chain]}
                self.assertEqual(list(rows), labels + [lifecycle.ALL_SIZES, lifecycle.NO_SIZE])
                for field in fields:
                    self.assertEqual(sum(rows[label][field] for label in labels),
                                     rows[lifecycle.ALL_SIZES][field])
            incidence = {r["size_class"]: r for r in by_size["aalen_johansen_one_year"][chain]}
            self.assertEqual(incidence[lifecycle.ALL_SIZES]["n"], coverage["n_exact_class"])
            self.assertEqual(incidence[lifecycle.ALL_SIZES]["n"] + incidence[lifecycle.NO_SIZE]["n"],
                             coverage["n"])
            for row in incidence.values():
                reported = row["support"] is not None and row["n"] >= lifecycle.MIN_COHORT_N
                self.assertEqual(row["destruction"] is not None, reported)
            observed = {r["size_class"]: r for r in by_size["observed_one_year"][chain]}
            full_year = cohorts["chains"][chain]["censoring_check"]["entered_at_least_one_year_before"]
            self.assertEqual(observed[lifecycle.ALL_SIZES]["n"] + observed[lifecycle.NO_SIZE]["n"],
                             full_year["n"])
            for row in observed.values():
                if row["destruction"] is not None:
                    self.assertAlmostEqual(row["destruction"]["estimate"],
                                           row["n_destroyed"] / row["n"], places=12)
            split = by_size["decompositions"]["by_size"]
            self.assertEqual(split["n"][chain], observed[lifecycle.ALL_SIZES]["n"])
        joint = by_size["decompositions"]["by_cohort_and_size"]
        fits = all(min(cell["ethereum_n"], cell["tron_n"]) >= by_size["rules"]["joint_min_cell"]
                   for group in joint["groups"] for cell in group["cells"])
        self.assertEqual(joint["supported"], fits)
        self.assertEqual(joint["supported"], "outcomes" in joint)
        self.assertEqual(set(decomposition["legacy_balance"]["paths"]),
                         {f"decomposition.{key}" for key in decomposition
                          if "balance" in key and key != "legacy_balance"})

    def test_shipped_estimands_carry_one_interval_wherever_they_appear(self):
        shipped = {r["chain"]: r for r in json.loads(
            (ROOT / "results/lifecycle_survival.json").read_text())}
        cohorts = json.loads((ROOT / "results/lifecycle_by_cohort.json").read_text())
        decomposition = cohorts["decomposition"]
        by_size = decomposition["by_size"]
        self.assertIn("not a forecast", cohorts["rules"]["interval_interpretation"])
        for outcome in ("release", "destruction"):
            for chain, key in (("Ethereum", "ethereum"), ("Tron", "tron")):
                pooled = shipped[chain][outcome]
                marginal = decomposition["standardised_by_cohort"]["outcomes"][outcome][key]
                self.assertEqual(
                    [marginal[k] for k in lifecycle.BOUNDS],
                    [pooled["cif_ci_bootstrap"]["365"]["lower"], pooled["cif_ci_bootstrap"]["365"]["upper"],
                     pooled["cif_ci_block_bootstrap"]["365"]["lower"],
                     pooled["cif_ci_block_bootstrap"]["365"]["upper"]])
            # every Ethereum address has an exact class, so 'all sizes' is the whole chain
            rows = {r["size_class"]: r for r in by_size["aalen_johansen_one_year"]["Ethereum"]}
            self.assertEqual(rows[lifecycle.ALL_SIZES][outcome]["block_bootstrap"],
                             shipped["Ethereum"][outcome]["cif_ci_block_bootstrap"]["365"])
            rows = {r["size_class"]: r for r in by_size["observed_one_year"]["Ethereum"]}
            self.assertEqual(rows[lifecycle.ALL_SIZES][outcome],
                             cohorts["chains"]["Ethereum"]["censoring_check"]["one_year"][outcome][
                                 "observed_among_entered_one_year_before"])
        legacy = decomposition["standardised_by_cohort_and_balance"]["outcomes"]["destruction"]
        for key in ("ethereum", "tron", "gap"):
            first = decomposition["standardised_by_balance"]["outcomes"]["destruction"][key]
            self.assertEqual([legacy[key][k] for k in lifecycle.BOUNDS],
                             [first[k] for k in lifecycle.BOUNDS])

    def test_shipped_observed_proportions_carry_an_exact_interval(self):
        cohorts = json.loads((ROOT / "results/lifecycle_by_cohort.json").read_text())
        cells = []
        for chain, block in cohorts["chains"].items():
            cells += [v["observed_among_entered_one_year_before"]
                      for v in block["censoring_check"]["one_year"].values()]
            for c in block["cohorts"]:
                for cell in c["horizons"].values():
                    for outcome in ("release", "destruction"):
                        # only a fully supported cell is an observed proportion
                        self.assertEqual("exact_binomial" in cell[outcome], cell["support"] == "full")
                        if cell["support"] == "full":
                            cells.append(cell[outcome])
            cells += [row[outcome] for row in cohorts["decomposition"]["by_size"]["observed_one_year"][chain]
                      for outcome in ("release", "destruction") if row[outcome] is not None]
        zero = 0
        for cell in cells:
            exact = cell["exact_binomial"]
            self.assertAlmostEqual(cell["estimate"], exact["events"] / exact["n"], places=12)
            self.assertEqual(exact["zero_events"], exact["events"] == 0)
            self.assertTrue(exact["lower"] <= cell["estimate"] <= exact["upper"])
            if exact["zero_events"]:
                zero += 1
                self.assertIsNone(cell["lower"])            # no log(-log) interval at zero
                self.assertGreater(exact["upper"], 0.0)
        self.assertGreater(zero, 0)


SIZES = ["zero", "<1e3", "1e3-1e5", "1e5-1e6", ">=1e6"]


class SizeClassTests(unittest.TestCase):
    def cohort(self):
        return frame([("a", 0, 10, 2), ("b", 0, None, 0), ("c", 1, None, 0)], 1000 * DAY)

    def sizes(self, **changes):
        sizes = pd.DataFrame({"address": ["a", "b", "c"], "entry_ts": [0, 0, DAY],
                              "exactness": ["exact_history", "exact_history", "bounded"],
                              "size_class": ["zero", "1e3-1e5", None],
                              "frozen_balance_raw": [0.0, 1e9, None]})
        return sizes.assign(**changes)

    def test_class_boundaries_are_the_delivered_ones(self):
        balances = [0, 0.000001, 999.999999, 1000, 99999.999999, 1e5, 999999.999999, 1e6, 5e8]
        self.assertEqual([SIZES[i] for i in lifecycle.size_index(balances)],
                         ["zero", "<1e3", "<1e3", "1e3-1e5", "1e3-1e5", "1e5-1e6", "1e5-1e6",
                          ">=1e6", ">=1e6"])

    def test_only_an_exact_class_places_an_address_in_a_size_class(self):
        got = lifecycle.add_sizes(self.cohort(), self.sizes(), "Tron", SIZES)
        self.assertEqual(got.size_class.tolist(), ["zero", "1e3-1e5", lifecycle.NO_SIZE])
        coverage = lifecycle.size_coverage(got)
        self.assertEqual((coverage["n"], coverage["n_exact_class"]), (3, 2))
        self.assertEqual(coverage["by_exactness"]["bounded"]["n_censored"], 1)
        self.assertEqual(coverage["by_first_outcome"]["destroyed"], {"n": 1, "n_exact_class": 1})

    def test_a_balance_file_that_does_not_fit_the_cohort_stops_the_run(self):
        with self.assertRaises(SystemExit):                  # an address is missing
            lifecycle.add_sizes(self.cohort(), self.sizes().iloc[:2], "Tron", SIZES)
        with self.assertRaises(SystemExit):                  # class and balance disagree
            lifecycle.add_sizes(self.cohort(), self.sizes(size_class=["<1e3", "1e3-1e5", None]),
                                "Tron", SIZES)

    def joint(self, counts):
        """counts: {chain: {size class: n}} in one freeze-year group."""
        seen = {chain: pd.DataFrame({"cohort_group": "2024",
                                     "size_class": [s for s, n in sizes.items() for _ in range(n)]})
                for chain, sizes in counts.items()}
        (group,) = lifecycle.joint_cells(seen, ["2023", "2024"], SIZES)
        return group

    def test_joint_cells_take_the_first_rung_that_fills_every_cell(self):
        full = dict.fromkeys(SIZES, 25)
        self.assertEqual(self.joint({"Ethereum": full, "Tron": full})["ladder_rung"], 0)
        thin_top = {**full, ">=1e6": 5}
        group = self.joint({"Ethereum": full, "Tron": thin_top})
        self.assertEqual(group["ladder_rung"], 1)
        self.assertEqual(group["cells"][-1], {"label": "1e5-1e6+>=1e6",
                                              "size_classes": ["1e5-1e6", ">=1e6"],
                                              "ethereum_n": 50, "tron_n": 30})
        few = dict.fromkeys(SIZES, 3)
        group = self.joint({"Ethereum": full, "Tron": few})
        self.assertIsNone(group["ladder_rung"])
        self.assertEqual(group["cells"][0]["tron_n"], 15)     # all sizes merged, still short

    def test_legacy_class_changes_are_counted_against_the_delivered_class(self):
        coh = lifecycle.add_sizes(self.cohort(), self.sizes(), "Tron", SIZES)
        coh["balance_at_freeze"] = [0.0, 50.0, 7.0]           # b moves class; c has no exact class
        got = lifecycle.legacy_size_changes(coh, SIZES)
        self.assertEqual((got["compared"], got["same_class"], got["changed_class"]), (2, 1, 1))
        self.assertEqual(got["transitions"], [{"legacy": "<1e3", "delivered": "1e3-1e5", "n": 1}])


if __name__ == "__main__":
    unittest.main()

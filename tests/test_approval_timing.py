"""Regressions for governance-aware exposure and the common timing forecast target."""
import importlib.util
import math
from pathlib import Path
import unittest

import numpy as np
from scipy.integrate import quad
from scipy.special import gamma

SPEC = importlib.util.spec_from_file_location(
    "approval_model", Path(__file__).resolve().parents[1] / "scripts" / "approval_model.py")
am = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(am)


def proposal(confirmations, revocations=(), execution=None, submitted=0):
    return {"sub": submitted, "sub_k": 1, "sub_hash": "sub", "conf":
            [(ts, sg, f"tx{key}", key, key) for ts, sg, key in confirmations],
            "rev_ev": [(ts, sg, key) for ts, sg, key in revocations],
            "exec": execution, "exec_k": execution, "exec_hash": f"tx{execution}",
            "fail": 0, "rev": len(revocations)}


class DynamicRiskTests(unittest.TestCase):
    def test_owner_exit_and_delayed_entry(self):
        tl = [(-1, frozenset("abc"), 3, 0), (10, frozenset("ac"), 3, 10),
              (20, frozenset("acd"), 3, 20)]
        p = proposal([(0, "a", 2), (30, "c", 30), (40, "d", 40)], execution=40)
        recs, props = am.risk_records({"p": p}, tl, 50)
        by = {r["signer"]: r for r in recs}
        self.assertEqual((by["b"]["s"], by["b"]["x"], by["b"]["ev"]), (0, 10, 0))
        self.assertEqual((by["d"]["s"], by["d"]["x"], by["d"]["ev"]), (20, 20, 1))
        self.assertEqual((by["c"]["x"], by["c"]["ev"]), (30, 1))
        self.assertTrue(props[0]["reached"])
        self.assertEqual(props[0]["q"], 40)

    def test_revocation_starts_new_risk_spell(self):
        tl = [(-1, frozenset("abc"), 3, 0)]
        p = proposal([(0, "a", 2), (5, "b", 5), (12, "b", 12), (20, "c", 20)],
                     revocations=[(8, "b", 8)])
        recs, _ = am.risk_records({"p": p}, tl, 30)
        self.assertEqual([(r["s"], r["x"], r["ev"]) for r in recs if r["signer"] == "b"],
                         [(0, 5, 1), (8, 4, 1)])

    def test_readded_owner_restores_stored_confirmation(self):
        tl = [(-1, frozenset("abc"), 3, 0), (10, frozenset("ac"), 3, 10),
              (20, frozenset("abc"), 3, 20)]
        p = proposal([(0, "a", 2), (5, "b", 5), (15, "c", 15)])
        self.assertEqual(am.quorum_time(p, tl), (20, 20))
        recs, props = am.risk_records({"p": p}, tl, 30)
        self.assertEqual(sum(r["x"] for r in recs if r["signer"] == "b"), 5)
        self.assertEqual(props[0]["q"], 20)

    def test_forecast_censors_change_without_dropping_proposal(self):
        tl = [(-1, frozenset("abc"), 3, 0), (10, frozenset("ac"), 3, 10)]
        p = proposal([(0, "a", 2), (15, "c", 15)])
        recs, props = am.risk_records({"p": p}, tl, 50, stop_at_change=True)
        self.assertEqual(len(props), 1)
        self.assertFalse(props[0]["reached"])
        self.assertEqual((props[0]["q"], props[0]["censor_reason"]), (10, "workflow_change"))
        self.assertTrue(all(r["ev"] == 0 and r["x"] == 10 for r in recs))

    def test_training_cutoff_prevents_future_completion_leakage(self):
        tl = [(-1, frozenset("ab"), 2, 0)]
        p = proposal([(0, "a", 2), (15, "b", 15)], revocations=[(20, "b", 20)])
        recs, props = am.risk_records({"p": p}, tl, 50, cutoff=10)
        self.assertEqual((props[0]["q"], props[0]["reached"], props[0]["revocations"]),
                         (10, False, 0))
        self.assertEqual((recs[0]["x"], recs[0]["ev"]), (10, 0))
        at_cut = proposal([(10, "a", 2), (15, "b", 15)], submitted=10)
        self.assertEqual(am.risk_records({"p": at_cut}, tl, 50, cutoff=10), ([], []))

    def test_forecast_horizon_censors_future_outcome(self):
        tl = [(-1, frozenset("ab"), 2, 0)]
        p = proposal([(0, "a", 2), (40, "b", 40)])
        recs, props = am.risk_records({"p": p}, tl, 100, horizon_s=30)
        self.assertEqual((props[0]["q"], props[0]["reached"]), (30, False))
        self.assertEqual(props[0]["censor_reason"], "forecast_horizon")
        self.assertEqual(recs[0]["ev"], 0)


class DistributionTests(unittest.TestCase):
    def test_lognormal_has_no_artificial_mass_below_one_second(self):
        p = {"k": 2, "elig": ["b"], "s": 0}
        par = {"mu": 0, "sigma": 1}
        self.assertEqual(am.pred_sf("b0", par, p, 0), (1.0, 0.0))
        S, _ = am.pred_sf("b0", par, p, .5)
        self.assertAlmostEqual(S, am.sps.norm.sf(math.log(.5)))
        self.assertGreater(S, am.pred_sf("b0", par, p, 1)[0])

    def test_exact_gamma_mixture_against_independent_integration(self):
        shape, rates, t = 0.259, [1e-4, 2e-4, 3e-5], 10000
        # z=u**(1/a) removes the integrable singularity at the Gamma density's origin.
        weight = lambda u: shape ** shape / gamma(shape) / shape * math.exp(
            -shape * u ** (1 / shape))
        S = quad(lambda u: am.os_surv(t, [r * u ** (1 / shape) for r in rates], 2)
                 * weight(u), 0, np.inf, epsabs=1e-10)[0]
        f = quad(lambda u: am.os_dens(t, [r * u ** (1 / shape) for r in rates], 2)
                 * weight(u), 0, np.inf, epsabs=1e-12)[0]
        exact = am.gamma_order_sf(t, rates, 2, shape)
        self.assertAlmostEqual(exact[0], S, places=9)
        self.assertAlmostEqual(exact[1], f, places=11)

    def test_gamma_tail_and_deterministic_quantile(self):
        shape, rate, t = 0.259, 1e-4, 35_146_836
        S, _ = am.gamma_order_sf(t, [rate], 1, shape)
        self.assertAlmostEqual(S, (shape / (shape + rate * t)) ** shape, places=12)
        self.assertGreater(S, 0.05)
        p = {"k": 2, "elig": ["b"], "s": 0}
        got = am.sim_quantiles([p], "q1", {"mu": rate})
        self.assertAlmostEqual(got["median_s"], math.log(2) / rate, places=7)
        self.assertAlmostEqual(got["p90_s"], math.log(10) / rate, places=7)

    def test_effective_median_is_not_effective_mean(self):
        predicted = am.os_unit_median(2, 2) / am.os_unit_median(1, 1)
        self.assertAlmostEqual(predicted, math.log(1 - 1 / math.sqrt(2)) / math.log(.5))
        self.assertGreater(predicted, 1.7)

    def test_calendar_clock_extends_periodically_beyond_training_period(self):
        multipliers = np.linspace(.2, 2, am.N_CAL)
        clock = am.CalClock(multipliers, 1_700_000_000, 1_700_001_000)
        start, end = 1_700_000_100, 1_720_000_700
        exact = float(np.dot(multipliers, am.cal_exposure(start, end)))
        self.assertAlmostEqual(clock.warped(end) - clock.warped(start), exact, places=6)
        self.assertAlmostEqual(clock.invert(clock.warped(end)), end, places=6)

    def test_calibration_retains_early_censored_and_early_resolved(self):
        ps = [{"k": 2, "elig": ["b"], "s": 0, "q": t, "reached": e}
              for t, e in [(1, True), (2, False), (4, True), (10, False)]]
        c = am.calibration(ps, "q1", {"mu": .1}, [5])[0]
        self.assertEqual(c["n"], 4)
        self.assertEqual(c["censored_by_horizon"], 1)
        self.assertAlmostEqual(c["observed"], 1 - .75 * .5)
        self.assertAlmostEqual(c["predicted"], 1 - math.exp(-.5))


if __name__ == "__main__":
    unittest.main()

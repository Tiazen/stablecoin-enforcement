"""Time-to-quorum forecasts: initial comparison, rolling evaluation and calibration."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

import numpy as np

from ..build.cohort import DAY, cohorts, day_floor, window
from ..config import (BOOTSTRAP_BLOCK_DAYS, BOOTSTRAP_REPS, BOOTSTRAP_SEED,
                      DEADLINES_S, FORECAST_HORIZON_S, NOMINAL_BIN,
                      ROLLING_PERIOD_DAYS, ROLLING_PERIODS, TABLES,
                      TRAIN_WINDOW_DAYS)
from ..io import write_json
from ..models.quorum import fit_initial, make_models
from ..stats.survival import kaplan_meier, km_survival_at


def _date(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def observed_completion(obs, deadline: float) -> float:
    """KM estimate of P(Tq < deadline) on continuous times."""
    return 1 - km_survival_at([o.t for o in obs], [o.event for o in obs], deadline, inclusive=False)


def initial(chain: str) -> dict:
    c = cohorts(chain)
    tr, te = c["train"], c["test"]
    M = fit_initial(tr)
    rows = {}
    for name, m in M.items():
        rows[name] = {"log_score": float(m.density_scores(te).mean()),
                      "pred_1h_pct": float(100 * m.prob_by(te, 3600).mean())}
    reasons = {r: sum(1 for o in te if o.reason == r) for r in ("workflow", "horizon", "snapshot")}
    diff = M["B0"].density_scores(te) - M["Q4"].density_scores(te)
    zero = np.array([o.event and o.t == 0 for o in te])

    q4d = copy.deepcopy(M["Q4"]).fit_target(tr, "density")
    h = NOMINAL_BIN[chain]
    b0i = make_models(tr)["B0"].fit(tr, "interval", h)
    q4i = copy.deepcopy(M["Q4"]).fit_target(tr, "interval", h)
    return {
        "split_date": c["split_date"], "training": len(tr), "held_out": len(te),
        "held_out_censoring": reasons,
        "models": rows,
        "observed_1h_pct": 100 * observed_completion(te, 3600),
        "zero_time_completions": int(zero.sum()),
        "zero_time_share_of_B0_advantage": float(diff[zero].sum() / diff.sum()),
        "b0_minus_q4": {
            "initial_density": float(diff.mean()),
            "direct_density": float((M["B0"].density_scores(te) - q4d.density_scores(te)).mean()),
            "direct_nominal_interval": float((b0i.interval_scores(te, h) - q4i.interval_scores(te, h)).mean()),
        },
        "fits": {k: (m.describe() if hasattr(m, "describe") else {"mu": m.mu, "sigma": m.sigma})
                 for k, m in M.items()} | {"Q4_direct_density": q4d.describe(),
                                           "Q4_direct_interval": q4i.describe(),
                                           "B0_direct_interval": {"mu": b0i.mu, "sigma": b0i.sigma}},
    }


def periods(cutoff_ts: int) -> list[int]:
    """Start times of four nonoverlapping 90-day cohorts that end, with 30 days of follow-up, at the observation cutoff (UTC day boundaries)."""
    end = day_floor(cutoff_ts - FORECAST_HORIZON_S)
    return [end - (ROLLING_PERIODS - i) * ROLLING_PERIOD_DAYS * DAY for i in range(ROLLING_PERIODS)]


def block_bootstrap(diff: np.ndarray, period: np.ndarray, block: np.ndarray, reps: int,
                    seed: int) -> np.ndarray:
    """Resample calendar blocks with replacement within each period; return mean bootstrap values of the pooled per-proposal differences."""
    rng = np.random.default_rng(seed)
    keys = sorted(set(zip(period.tolist(), block.tolist())))
    sums = {k: diff[(period == k[0]) & (block == k[1])].sum() for k in keys}
    cnts = {k: int(((period == k[0]) & (block == k[1])).sum()) for k in keys}
    by_p: dict = {}
    for k in keys:
        by_p.setdefault(k[0], []).append(k)
    out = np.empty(reps)
    for r in range(reps):
        s = n = 0.0
        for p, ks in by_p.items():
            pick = rng.integers(0, len(ks), len(ks))
            for i in pick:
                s += sums[ks[i]]
                n += cnts[ks[i]]
        out[r] = s / n
    return out


def rolling(chain: str) -> dict:
    c = cohorts(chain)
    cutoff = c["cutoff_ts"]
    h = NOMINAL_BIN[chain]
    rows, all_diff, all_p, all_b7, all_b28 = [], [], [], [], []
    forecasts = []
    for pi, start in enumerate(periods(cutoff)):
        end = start + ROLLING_PERIOD_DAYS * DAY
        tr, te = window(chain, start - TRAIN_WINDOW_DAYS * DAY, start, start, end, cutoff)
        M = fit_initial(tr)
        b0 = make_models(tr)["B0"].fit(tr, "interval", h)
        q4 = copy.deepcopy(M["Q4"]).fit_target(tr, "interval", h)
        sb, sq = b0.interval_scores(te, h), q4.interval_scores(te, h)
        d = sb - sq
        s_ts = np.array([o.s_ts for o in te])
        b7 = (s_ts - start) // (7 * DAY)
        b28 = (s_ts - start) // (28 * DAY)
        ci = {}
        for bd, blk in ((7, b7), (28, b28)):
            bs = block_bootstrap(d, np.zeros(len(d), int), blk, BOOTSTRAP_REPS, BOOTSTRAP_SEED + pi)
            ci[f"block{bd}"] = [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))]
        rows.append({"period": pi + 1, "start": _date(start), "train": len(tr), "test": len(te),
                     "B0_score": float(sb.mean()), "Q4_score": float(sq.mean()),
                     "diff": float(d.mean()), "ci95": ci,
                     "Q4_boundary": q4.boundary, "Q4_fit": q4.describe(),
                     "B0_fit": {"mu": b0.mu, "sigma": b0.sigma}})
        all_diff.append(d)
        all_p.append(np.full(len(d), pi))
        all_b7.append(b7)
        all_b28.append(b28)
        forecasts.append({"obs": te, "b0": b0, "q4": q4, "period": pi})
    d = np.concatenate(all_diff)
    p = np.concatenate(all_p)
    pooled_ci = {}
    for bd, blk in ((7, np.concatenate(all_b7)), (28, np.concatenate(all_b28))):
        bs = block_bootstrap(d, p, blk, BOOTSTRAP_REPS, BOOTSTRAP_SEED)
        pooled_ci[f"block{bd}"] = [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))]
    return {"periods": rows, "pooled": {"N": int(len(d)), "diff": float(d.mean()), "ci95": pooled_ci,
                                        "boundary_fits": sum(1 for r in rows if r["Q4_boundary"])},
            "_forecasts": forecasts}


def calibration(chain: str, forecasts: list[dict]) -> list[dict]:
    """Observed completion uses Kaplan-Meier on bin-upper event endpoints and rounded-down censoring endpoints, events preceding tied censors."""
    h = NOMINAL_BIN[chain]
    obs = [o for f in forecasts for o in f["obs"]]
    t = np.array([o.t for o in obs])
    ev = np.array([o.event for o in obs])
    admin = np.array([o.admin_t for o in obs])
    l = np.floor(t / h) * h
    u = l + h
    complete = ev & (u <= admin)
    end = np.where(complete, u, np.floor(np.where(ev, admin, t) / h) * h)
    out = []
    for dl in DEADLINES_S:
        S = km_survival_at(end, complete, dl, inclusive=True)
        pb = np.concatenate([f["b0"].prob_by(f["obs"], dl) for f in forecasts])
        pq = np.concatenate([f["q4"].prob_by(f["obs"], dl) for f in forecasts])
        per = []
        for f in forecasts:
            o2 = f["obs"]
            t2 = np.array([o.t for o in o2]); e2 = np.array([o.event for o in o2]); a2 = np.array([o.admin_t for o in o2])
            l2 = np.floor(t2 / h) * h; c2 = e2 & (l2 + h <= a2)
            end2 = np.where(c2, l2 + h, np.floor(np.where(e2, a2, t2) / h) * h)
            per.append({"period": f["period"] + 1,
                        "observed_pct": 100 * (1 - km_survival_at(end2, c2, dl, inclusive=True)),
                        "B0_pct": 100 * float(f["b0"].prob_by(o2, dl).mean()),
                        "Q4_pct": 100 * float(f["q4"].prob_by(o2, dl).mean())})
        out.append({"deadline_s": dl, "N": len(obs),
                    "observed_km_pct": 100 * (1 - S),
                    "B0_pct": 100 * float(pb.mean()), "Q4_pct": 100 * float(pq.mean()),
                    "earlier_censors": int(np.sum(~complete & (end < dl))),
                    "at_risk": int(np.sum(end >= dl)),
                    "by_period": per})
    return out


def run() -> dict:
    res = {}
    for chain in ("eth", "tron"):
        ini = initial(chain)
        rol = rolling(chain)
        fc = rol.pop("_forecasts")
        res[chain] = {"initial": ini, "rolling": rol, "calibration": calibration(chain, fc)}
    write_json(TABLES / "forecast.json", res)
    return res


if __name__ == "__main__":
    import json
    out = run()
    for ch in ("eth", "tron"):
        r = out[ch]
        print(ch, json.dumps({k: v for k, v in r["initial"].items() if k != "fits"}, indent=1))
        print(ch, "pooled", r["rolling"]["pooled"])
        for p in r["rolling"]["periods"]:
            print("  ", p["start"], p["test"], round(p["diff"], 4), p["ci95"]["block28"], p["Q4_boundary"])
        for c in r["calibration"]:
            print("  cal", {k: v for k, v in c.items() if k != "by_period"})

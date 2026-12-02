"""Kaplan-Meier and Aalen-Johansen estimators."""
from __future__ import annotations

import numpy as np


def kaplan_meier(time, event) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (distinct event times, survival just after each, at-risk counts)."""
    t = np.asarray(time, float)
    d = np.asarray(event, bool)
    order = np.lexsort((~d, t))
    t, d = t[order], d[order]
    uniq = np.unique(t[d])
    n = len(t)
    s = 1.0
    surv, risk = [], []
    for u in uniq:
        at_risk = n - np.searchsorted(t, u, side="left")
        deaths = np.sum((t == u) & d)
        s *= 1 - deaths / at_risk
        surv.append(s)
        risk.append(at_risk)
    return uniq, np.array(surv), np.array(risk)


def km_survival_at(time, event, x: float, *, inclusive: bool = True) -> float:
    """S(x) = P(T > x); with inclusive=False, P(T >= x)."""
    u, s, _ = kaplan_meier(time, event)
    idx = np.searchsorted(u, x, side="right" if inclusive else "left") - 1
    return 1.0 if idx < 0 else float(s[idx])


def km_median(time, event) -> float | None:
    """Smallest event time with S(t) <= 0.5 (standard KM median)."""
    u, s, _ = kaplan_meier(time, event)
    hit = np.nonzero(s <= 0.5)[0]
    return float(u[hit[0]]) if len(hit) else None


def sample_median(x) -> float:
    return float(np.median(np.asarray(x, float)))


def aalen_johansen(time, cause, causes=(1, 2)):
    """Cumulative incidence for competing causes; cause 0 = censored."""
    t = np.asarray(time, float)
    c = np.asarray(cause, int)
    uniq = np.unique(t[c > 0])
    s_prev = 1.0
    cif = {k: [] for k in causes}
    acc = {k: 0.0 for k in causes}
    surv = []
    for u in uniq:
        at_risk = np.sum(t >= u)
        dk = {k: np.sum((t == u) & (c == k)) for k in causes}
        dall = sum(dk.values())
        for k in causes:
            acc[k] += s_prev * dk[k] / at_risk
            cif[k].append(acc[k])
        s_prev *= 1 - dall / at_risk
        surv.append(s_prev)
    return {"times": uniq, "cif": {k: np.array(v) for k, v in cif.items()},
            "survival": np.array(surv)}


def step_at(times: np.ndarray, values: np.ndarray, x: float, default: float = 0.0) -> float:
    idx = np.searchsorted(times, x, side="right") - 1
    return default if idx < 0 else float(values[idx])

"""Conditional first-outflow model under fixed authority."""
from __future__ import annotations

import numpy as np

from ..config import TABLES
from ..io import write_json


def q(L, W, lam0, kappa, tau):
    return 1 - np.exp(-lam0 * L - lam0 * kappa * np.minimum(W, tau))


def delay_budget(W1, W2, kappa, tau):
    return kappa * (min(W1, tau) - min(W2, tau))


def check_delay_budget(n: int = 20000, seed: int = 1) -> int:
    """Count random draws where q2 <= q1 and L2 - L1 <= delay budget disagree."""
    rng = np.random.default_rng(seed)
    bad = 0
    for _ in range(n):
        lam0, kappa, tau = rng.uniform(1e-4, 1e-2), rng.uniform(0, 3), rng.uniform(0, 100)
        L1, L2 = rng.uniform(0, 100, 2)
        W1, W2 = rng.uniform(0, 1, 2) * np.array([L1, L2])
        lhs = q(L2, W2, lam0, kappa, tau) <= q(L1, W1, lam0, kappa, tau)
        rhs = L2 - L1 <= delay_budget(W1, W2, kappa, tau)
        bad += lhs != rhs
    return bad


def run() -> dict:
    out = {"illustration": {"kappa": 1.0, "tau_min": 5.0,
                            "delay_budget_min": delay_budget(10.0, 0.0, 1.0, 5.0),
                            "kappa0_budget_min": delay_budget(10.0, 0.0, 0.0, 5.0)},
           "delay_budget_counterexamples": int(check_delay_budget())}
    write_json(TABLES / "conditional.json", out)
    return out


if __name__ == "__main__":
    print(run())

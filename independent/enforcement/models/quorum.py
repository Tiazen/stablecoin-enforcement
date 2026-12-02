"""Time-to-quorum models: lognormal baseline and k-of-m signer models."""
from __future__ import annotations

from functools import lru_cache
from itertools import combinations
from math import comb

import numpy as np
from scipy import optimize, special, stats

from ..config import RATE_BOUNDS, SCORE_FLOOR_S, SHAPE_BOUNDS

TINY = 1e-300
LOG_RATE = (np.log(RATE_BOUNDS[0]), np.log(RATE_BOUNDS[1]))
LOG_SHAPE = (np.log(SHAPE_BOUNDS[0]), np.log(SHAPE_BOUNDS[1]))


@lru_cache(maxsize=None)
def expansion(m: int, k: int) -> tuple[np.ndarray, np.ndarray]:
    """(subset indicator matrix [terms x m], coefficients [terms])."""
    r = m - k + 1
    rows, coef = [], []
    for s in range(max(r, 1), m + 1):
        c = sum(comb(s, i) * (-1) ** (s - i) for i in range(r, s + 1))
        if c == 0:
            continue
        for C in combinations(range(m), s):
            v = np.zeros(m)
            v[list(C)] = 1
            rows.append(v)
            coef.append(c)
    return np.array(rows), np.array(coef, float)


def _groups(obs):
    """Group observation indices by (signers, k) configuration."""
    g: dict = {}
    for i, o in enumerate(obs):
        g.setdefault((o.signers, o.k), []).append(i)
    return g


N_CAL = 48
WEEK_H = 168


def _hour_bin_table() -> np.ndarray:
    tb = np.zeros(WEEK_H, int)
    for h in range(WEEK_H):
        dow = (3 + h // 24) % 7
        tb[h] = (h % 24) + (24 if dow >= 5 else 0)
    return tb


HOUR_BIN = _hour_bin_table()
_WEEK_COUNT = np.stack([np.cumsum(np.r_[0, (HOUR_BIN == b)]) for b in range(N_CAL)])


def _hours_in_bins(h0: np.ndarray, h1: np.ndarray) -> np.ndarray:
    """Number of whole hours with index in [h0, h1) falling in each bin -> [n, 48]."""
    def upto(h):
        w, r = np.divmod(h, WEEK_H)
        return w[:, None] * _WEEK_COUNT[:, -1][None, :] + _WEEK_COUNT[:, r].T
    return upto(h1) - upto(h0)


def calendar_exposure(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Seconds of [a, b) (unix seconds) falling in each calendar bin -> [n, 48]."""
    a = np.asarray(a, np.int64)
    b = np.maximum(np.asarray(b, np.int64), a)
    ha, hb = a // 3600, b // 3600
    out = np.zeros((len(a), N_CAL))
    same = ha == hb
    idx = np.arange(len(a))
    out[idx[same], HOUR_BIN[ha[same] % WEEK_H]] += (b - a)[same]
    d = ~same
    if d.any():
        ia = idx[d]
        out[ia, HOUR_BIN[ha[d] % WEEK_H]] += (ha[d] + 1) * 3600 - a[d]
        out[ia, HOUR_BIN[hb[d] % WEEK_H]] += b[d] - hb[d] * 3600
        out[ia] += 3600 * _hours_in_bins(ha[d] + 1, hb[d])
    return out


def calendar_bin(ts: np.ndarray) -> np.ndarray:
    return HOUR_BIN[(np.asarray(ts, np.int64) // 3600) % WEEK_H]


class Model:
    name = "?"

    def surv_dens(self, obs, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Survival and density for each obs at its own time t[i]."""
        raise NotImplementedError

    def survival(self, obs, t):
        return self.surv_dens(obs, np.asarray(t, float))[0]

    def density_scores(self, obs) -> np.ndarray:
        t = np.maximum(np.array([o.t for o in obs]), SCORE_FLOOR_S)
        d = np.array([o.event for o in obs])
        S, f = self.surv_dens(obs, t)
        return np.where(d, np.log(np.maximum(f, TINY)), np.log(np.maximum(S, TINY)))

    def interval_scores(self, obs, h: float) -> np.ndarray:
        l, u, d = interval_encode(obs, h)
        Sl = np.where(l > 0, self.survival(obs, np.maximum(l, 1e-9)), 1.0)
        Su = self.survival(obs, np.where(d, u, l))
        return np.where(d, np.log(np.maximum(Sl - Su, TINY)), np.log(np.maximum(Sl, TINY)))

    def prob_by(self, obs, deadline: float) -> np.ndarray:
        return 1 - self.survival(obs, np.full(len(obs), float(deadline)))


def interval_encode(obs, h: float):
    """Finite-resolution encoding."""
    t = np.array([o.t for o in obs], float)
    d = np.array([o.event for o in obs], bool)
    admin = np.array([getattr(o, "admin_t", np.inf) for o in obs], float)
    l = np.floor(t / h) * h
    u = l + h
    incomplete = d & (u > admin)
    cens_at = np.floor(np.where(d, admin, t) / h) * h
    d2 = d & ~incomplete
    l2 = np.where(d2, l, cens_at)
    return l2, u, d2


class Lognormal(Model):
    name = "B0"

    def __init__(self, mu=8.0, sigma=2.0):
        self.mu, self.sigma = mu, sigma

    def surv_dens(self, obs, t):
        t = np.maximum(np.asarray(t, float), 1e-12)
        z = (np.log(t) - self.mu) / self.sigma
        return stats.norm.sf(z), stats.norm.pdf(z) / (self.sigma * t)

    def _set(self, x):
        self.mu, self.sigma = x[0], np.exp(x[1])

    def fit(self, obs, objective="density", h=None):
        t0 = np.maximum([o.t for o in obs], SCORE_FLOOR_S)
        d0 = np.array([o.event for o in obs])
        x0 = np.array([np.mean(np.log(t0[d0])) if d0.any() else 8.0,
                       np.log(max(np.std(np.log(t0[d0])), 0.1)) if d0.any() else 0.7])

        def nll(x):
            self._set(x)
            sc = self.density_scores(obs) if objective == "density" else self.interval_scores(obs, h)
            return -np.sum(sc)
        res = optimize.minimize(nll, x0, method="Nelder-Mead",
                                options={"xatol": 1e-8, "fatol": 1e-9, "maxiter": 20000})
        self._set(res.x)
        self.fit_info = {"nll": float(res.fun), "converged": bool(res.success)}
        return self


class KofM(Model):
    """Signer-rate model with optional shared Gamma frailty / calendar change."""

    def __init__(self, name, signers, homogeneous=False, frailty=False, calendar=False):
        self.name = name
        self.signers = list(signers)
        self.idx = {s: i for i, s in enumerate(self.signers)}
        self.homogeneous, self.frailty, self.calendar = homogeneous, frailty, calendar
        self.log_rates = np.full(len(self.signers), np.log(1e-4))
        self.log_a = 0.0
        self.g = np.ones(N_CAL)
        self.fallback_rate = 1e-4
        self.boundary = []

    @property
    def rates(self):
        return np.exp(self.log_rates)

    def rate_vec(self, signers):
        return np.array([self.rates[self.idx[s]] if s in self.idx else self.fallback_rate
                         for s in signers])

    def _eff_time(self, obs, ids, t):
        if not self.calendar:
            return t, np.ones_like(t)
        s = np.array([obs[i].s_ts for i in ids])
        cum = calendar_exposure(s, s + np.ceil(t).astype(np.int64)) @ self.g
        return cum, self.g[calendar_bin(s + t)]

    def surv_dens(self, obs, t):
        t = np.asarray(t, float)
        S = np.ones(len(obs))
        f = np.zeros(len(obs))
        for (signers, k), ids in _groups(obs).items():
            ids = np.array(ids)
            if k == 0:
                S[ids], f[ids] = 0.0, 0.0
                continue
            M, c = expansion(len(signers), k)
            rho = M @ self.rate_vec(signers)
            tt, gmul = self._eff_time(obs, ids, t[ids])
            x = np.outer(tt, rho)
            if self.frailty:
                a = np.exp(self.log_a)
                base = a / (a + x)
                S[ids] = (np.power(base, a) * c).sum(1)
                f[ids] = (np.power(base, a + 1) * (c * rho)).sum(1) * gmul
            else:
                e = np.exp(-x)
                S[ids] = (e * c).sum(1)
                f[ids] = (e * (c * rho)).sum(1) * gmul
        return np.clip(S, 0.0, 1.0), np.maximum(f, 0.0)

    def _histories(self, obs):
        P = len(obs)
        J = len(self.signers)
        E = np.zeros((P, J))
        D = np.zeros((P, J))
        for i, o in enumerate(obs):
            for s in o.signers:
                j = self.idx[s]
                E[i, j] = o.sig_time[s]
                D[i, j] = 1.0 if o.sig_event[s] else 0.0
        return E, D

    def fit_signer_histories(self, obs, starts=3):
        E, D = self._histories(obs)
        Dj, Ej = D.sum(0), E.sum(0)
        pooled = Dj.sum() / max(Ej.sum(), 1e-12)
        self.fallback_rate = pooled
        if self.homogeneous:
            self.log_rates[:] = np.log(np.clip(pooled, *RATE_BOUNDS))
        elif self.calendar:
            self._fit_calendar(obs)
        else:
            self.log_rates = np.log(np.clip(np.where(Ej > 0, Dj / np.maximum(Ej, 1e-300), pooled),
                                            *RATE_BOUNDS))
        if self.frailty:
            self._fit_frailty_histories(E, D, starts)
        self._mark_boundary()
        return self

    def _fit_calendar(self, obs):
        """Poisson fit of lam_j * g_b by alternating closed-form updates."""
        J = len(self.signers)
        rows, Eb, Db = [], [], []
        for o in obs:
            for s in o.signers:
                rows.append((self.idx[s], o.s_ts, o.s_ts + int(np.ceil(o.sig_time[s])),
                             o.sig_event[s]))
        j = np.array([r[0] for r in rows])
        a = np.array([r[1] for r in rows], np.int64)
        b = np.array([r[2] for r in rows], np.int64)
        ev = np.array([r[3] for r in rows], bool)
        X = calendar_exposure(a, b)
        Dmat = np.zeros((J, N_CAL))
        np.add.at(Dmat, (j[ev], calendar_bin(b[ev])), 1.0)
        Emat = np.zeros((J, N_CAL))
        np.add.at(Emat, j, X)
        lam = np.maximum(Dmat.sum(1) / np.maximum(Emat.sum(1), 1e-300), RATE_BOUNDS[0])
        g = np.ones(N_CAL)
        week_share = np.bincount(HOUR_BIN, minlength=N_CAL) / WEEK_H
        for _ in range(200):
            lam = np.clip(Dmat.sum(1) / np.maximum(Emat @ g, 1e-300), *RATE_BOUNDS)
            g = Dmat.sum(0) / np.maximum(lam @ Emat, 1e-300)
            g = np.maximum(g, 1e-6)
            g /= (g * week_share).sum()
        self.log_rates, self.g = np.log(lam), g

    def _fit_frailty_histories(self, E, D, starts):
        """Joint signer-history frailty likelihood."""
        d_i = D.sum(1)
        Dj = D.sum(0)

        def nll(x):
            lr, la = x[:-1], x[-1]
            a = np.exp(la)
            Lam = E @ np.exp(lr)
            ll = (Dj @ lr + np.sum(special.gammaln(a + d_i) - special.gammaln(a)
                                   + a * la - (a + d_i) * np.log(a + Lam)))
            return -ll
        self._optimize(nll, starts)

    def fit_target(self, obs, objective="density", h=None, starts=3):
        """Refit all parameters to the quorum outcome itself."""
        if not np.isfinite(self.log_rates).all():
            self.log_rates[:] = np.log(1e-4)

        def nll(x):
            self._set_x(x)
            sc = self.density_scores(obs) if objective == "density" else self.interval_scores(obs, h)
            return -np.sum(sc)
        self._optimize(nll, starts, target_starts=True)
        self._mark_boundary()
        return self

    def _x(self):
        lr = self.log_rates[:1] if self.homogeneous else self.log_rates
        return np.r_[lr, self.log_a] if self.frailty else lr.copy()

    def _set_x(self, x):
        if self.frailty:
            lr, self.log_a = x[:-1], x[-1]
        else:
            lr = x
        self.log_rates = np.full(len(self.signers), lr[0]) if self.homogeneous else np.array(lr, float)

    def _optimize(self, nll, starts, target_starts=False):
        """L-BFGS-B in log space from deterministic starts; the start with the best *training* objective wins (no test information is used)."""
        base = self._x()
        nr = len(base) - (1 if self.frailty else 0)
        bounds = [LOG_RATE] * nr + ([LOG_SHAPE] if self.frailty else [])
        lo = np.array([b[0] for b in bounds])
        hi = np.array([b[1] for b in bounds])
        if target_starts:
            pooled = np.log(np.clip(self.fallback_rate, *RATE_BOUNDS))
            lr = base[:nr].copy()
            lr[(lr <= LOG_RATE[0] + 1e-6) | (lr >= LOG_RATE[1] - 1e-6)] = pooled
            flat = np.full(nr, pooled)
            tail = (lambda a: [np.log(a)]) if self.frailty else (lambda a: [])
            inits = [np.r_[flat, tail(1.0)], np.r_[lr, tail(1.0)], np.r_[flat, tail(0.3)]]
        elif self.frailty:
            inits = [np.r_[base[:nr], 0.0], np.r_[base[:nr], np.log(0.3)], np.r_[base[:nr] - 1.0, np.log(3.0)]]
        else:
            inits = [base]
        inits = inits[:max(starts, 1)]

        def bounded(x):
            return nll(np.clip(x, lo, hi))
        best = None
        for x0 in inits:
            x0 = np.clip(x0, lo, hi)
            res = optimize.minimize(nll, x0, method="L-BFGS-B", bounds=bounds,
                                    options={"maxiter": 5000, "maxfun": 50000, "ftol": 1e-12})
            if target_starts:
                pol = optimize.minimize(bounded, res.x, method="Nelder-Mead",
                                        options={"maxiter": 20000, "xatol": 1e-7, "fatol": 1e-8})
                if pol.fun < res.fun:
                    res = optimize.OptimizeResult(x=np.clip(pol.x, lo, hi), fun=pol.fun,
                                                  success=pol.success, message=pol.message)
            if best is None or res.fun < best.fun:
                best = res
        self._set_x(best.x)
        self.fit_info = {"nll": float(best.fun), "converged": bool(best.success),
                         "message": str(best.message), "starts": len(inits)}

    def _mark_boundary(self):
        lr = self.log_rates
        self.boundary = [s for s, v in zip(self.signers, lr)
                         if v <= LOG_RATE[0] + 1e-6 or v >= LOG_RATE[1] - 1e-6]
        if self.frailty and (self.log_a <= LOG_SHAPE[0] + 1e-6 or self.log_a >= LOG_SHAPE[1] - 1e-6):
            self.boundary.append("shape")

    def describe(self) -> dict:
        d = {"model": self.name, "rates": dict(zip(self.signers, map(float, self.rates))),
             "fallback_rate": float(self.fallback_rate), "boundary": self.boundary,
             **getattr(self, "fit_info", {})}
        if self.frailty:
            d["shape_a"] = float(np.exp(self.log_a))
        if self.calendar:
            d["calendar_multipliers"] = list(map(float, self.g))
        return d


class Sequential(Model):
    name = "Q5"

    def __init__(self):
        self.mu = {}

    def fit_stage_histories(self, obs):
        d, e = {}, {}
        for o in obs:
            for stage, dur, ev in o.stages:
                e[stage] = e.get(stage, 0.0) + dur
                d[stage] = d.get(stage, 0.0) + (1.0 if ev else 0.0)
        self.mu = {s: float(np.clip(d[s] / max(e[s], 1e-300), *RATE_BOUNDS)) for s in e}
        return self

    def _rates(self, k):
        last = self.mu[max(self.mu)] if self.mu else 1e-4
        return np.array([self.mu.get(i, last) for i in range(1, k + 1)])

    def surv_dens(self, obs, t):
        t = np.asarray(t, float)
        S = np.ones(len(obs))
        f = np.zeros(len(obs))
        by_k: dict = {}
        for i, o in enumerate(obs):
            by_k.setdefault(o.k, []).append(i)
        for k, ids in by_k.items():
            ids = np.array(ids)
            if k == 0:
                S[ids] = 0.0
                continue
            mu = self._rates(k)
            S[ids], f[ids] = hypoexp(mu, t[ids])
        return S, f

    def describe(self):
        return {"model": "Q5", "stage_rates": self.mu}


def hypoexp(mu: np.ndarray, t: np.ndarray):
    """Survival/density of a sum of independent exponentials (phase type)."""
    from scipy.linalg import expm
    k = len(mu)
    if k == 1:
        e = np.exp(-mu[0] * t)
        return e, mu[0] * e
    if len(np.unique(np.round(mu / mu.min(), 9))) == k:
        S = np.zeros_like(t)
        f = np.zeros_like(t)
        for i in range(k):
            w = np.prod([mu[j] / (mu[j] - mu[i]) for j in range(k) if j != i])
            e = np.exp(-mu[i] * t)
            S += w * e
            f += w * mu[i] * e
        return np.clip(S, 0, 1), np.maximum(f, 0)
    T = np.diag(-mu) + np.diag(mu[:-1], 1)
    S = np.empty_like(t)
    f = np.empty_like(t)
    for n, x in enumerate(t):
        P = expm(T * x)[0]
        S[n] = P.sum()
        f[n] = P[-1] * mu[-1]
    return S, f


def make_models(train) -> dict[str, Model]:
    signers = sorted({s for o in train for s in o.signers})
    return {
        "B0": Lognormal(),
        "Q1": KofM("Q1", signers, homogeneous=True),
        "Q2": KofM("Q2", signers),
        "Q3": KofM("Q3", signers, calendar=True),
        "Q4": KofM("Q4", signers, frailty=True),
        "Q5": Sequential(),
    }


def fit_initial(train) -> dict[str, Model]:
    """Initial comparison: B0 to censored quorum times, Q1-Q4 to signer histories, Q5 to stage histories."""
    m = make_models(train)
    m["B0"].fit(train, "density")
    for q in ("Q1", "Q2", "Q3", "Q4"):
        m[q].fit_signer_histories(train)
    m["Q5"].fit_stage_histories(train)
    return m

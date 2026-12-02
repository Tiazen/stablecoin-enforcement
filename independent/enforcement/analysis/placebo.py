"""Temporal-placebo diagnostic on matched panels."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np
from scipy import optimize

from ..build.lifecycle import lifecycle
from ..config import (MATCH_SEED, PLACEBO_BIN_EDGES_S, PLACEBO_WEEKS, PLACEBO_WEIGHTS, RAW,
                      TABLES)
from ..io import read_json, write_json
from .census import pairing

WEEK = 7 * 86400
DAY = 86400
MIN_WINDOW = 60
CAP_S = 24 * 3600
MAX_CONTROLS = 5
CALIPER_SD = 0.2


@dataclass
class Hist:
    ts: np.ndarray
    out: np.ndarray
    val: np.ndarray
    cum: np.ndarray
    cnt: np.ndarray
    outv: np.ndarray
    complete: bool
    first: int
    peers: frozenset


def _build(addr: str, rows: list, complete: bool) -> Hist | None:
    if not rows:
        return None
    ts = np.array([r[0] for r in rows], np.int64)
    frm = np.array([r[2] == addr for r in rows])
    to = np.array([r[3] == addr for r in rows])
    v = np.array([int(r[4]) for r in rows], float) / 1e6
    signed = np.where(to & ~frm, v, 0.0) - np.where(frm & ~to, v, 0.0)
    return Hist(ts=ts, out=frm, val=signed, cum=np.cumsum(signed), cnt=np.arange(1, len(ts) + 1),
                outv=np.cumsum(np.where(frm, v, 0.0)), complete=complete, first=int(ts[0]),
                peers=frozenset(r[3] if r[2] == addr else r[2] for r in rows))


def load_histories(chain: str, donors: bool = True):
    """Return ({address: Hist-like raw dict}, frozen addresses)."""
    frozen = sorted({e["address"] for e in lifecycle(chain) if e["kind"] == "freeze"})
    if chain == "eth":
        raw = read_json(RAW / "eth" / "histories.json.gz")
    else:
        ext = read_json(RAW / "tron" / "export_histories.json.gz")["addresses"]
        raw = {a: {"complete": True, "rows": v["rows"]} for a, v in ext.items()}
    hist = dict(raw)
    if donors:
        p = RAW / chain / "donor_histories.json.gz"
        if p.exists():
            hist.update(read_json(p))
    return hist, frozen


def covariates(h: Hist, s: np.ndarray) -> np.ndarray:
    """[balance, n7, out7, n30, age_days] just before each origin s."""
    i = np.searchsorted(h.ts, s, side="left")
    i7 = np.searchsorted(h.ts, s - 7 * DAY, side="left")
    i30 = np.searchsorted(h.ts, s - 30 * DAY, side="left")

    def at(arr, k):
        return np.where(k > 0, arr[np.maximum(k - 1, 0)], 0.0)
    bal = at(h.cum, i)
    n7 = at(h.cnt, i) - at(h.cnt, i7)
    out7 = at(h.outv, i) - at(h.outv, i7)
    n30 = at(h.cnt, i) - at(h.cnt, i30)
    age = np.maximum(s - h.first, 0) / DAY
    return np.stack([bal, n7, out7, n30, age], axis=-1)


def transform(x: np.ndarray) -> np.ndarray:
    return np.log1p(np.maximum(x, 0.0))


def first_out(h: Hist, origin: int, wdiag: int) -> float | None:
    i = np.searchsorted(h.ts, origin, side="left")
    j = np.searchsorted(h.ts, origin + wdiag, side="left")
    k = np.nonzero(h.out[i:j])[0]
    return float(h.ts[i + k[0]] - origin) if len(k) else None


def rank(a: str) -> str:
    return hashlib.sha256((MATCH_SEED + a).encode()).hexdigest()


def logistic(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    Xb = np.c_[np.ones(len(X)), X]

    def nll(b):
        z = Xb @ b
        return np.sum(np.logaddexp(0, z) - y * z) + 1e-4 * b @ b
    return optimize.minimize(nll, np.zeros(Xb.shape[1]), method="L-BFGS-B").x


def treated_rows(chain: str, H: dict) -> list[dict]:
    seen, rows = set(), []
    pr = sorted(pairing(chain)["paired"], key=lambda x: x["s_ts"])
    for x in pr:
        a = x["address"]
        if a in seen:
            continue
        seen.add(a)
        if x["w"] < MIN_WINDOW:
            continue
        rows.append({"chain": chain, "address": a, "s": int(x["s_ts"]),
                     "wdiag": int(min(x["w"], CAP_S))})
    return rows


def eligible_history(h: Hist | None, s: int) -> bool:
    if h is None or h.first >= s:
        return False
    bal = covariates(h, np.array([s]))[0, 0]
    return bal >= -1e-6


def match_panel(chain: str, panel: str, H: dict, frozen_s: dict) -> list[dict]:
    T = [t for t in treated_rows(chain, H) if eligible_history(H.get(t["address"]), t["s"])]
    if panel == "not_yet_frozen":
        pool = [a for a in frozen_s if a in H]
    else:
        pool = [a for a in H if a not in frozen_s]
    if not T or not pool:
        return []
    s_all = np.array([t["s"] for t in T])
    Xt = transform(np.stack([covariates(H[t["address"]], np.array([t["s"]]))[0] for t in T]))
    first = np.array([H[a].first for a in pool])
    fs = np.array([frozen_s[a] for a in pool]) if panel == "not_yet_frozen" else None
    order = np.array([rank(a) for a in pool])

    def block(idx):
        """Donor covariates and eligibility at treated origins idx: [donors, len(idx), k]."""
        s = s_all[idx]
        raw = np.stack([covariates(H[a], s) for a in pool])
        ok = (first[:, None] < s[None, :]) & (raw[..., 0] >= -1e-6)
        if fs is not None:
            ok &= fs[:, None] >= s[None, :] + 30 * DAY
        return transform(raw), ok

    rng = np.random.default_rng(int(rank(chain + panel)[:8], 16))
    samp = np.sort(rng.choice(len(T), size=min(len(T), 300), replace=False))
    Xs, oks = block(samp)
    di, ti = np.nonzero(oks)
    take = rng.choice(len(di), size=min(len(di), 20 * len(T)), replace=False) if len(di) else np.array([], int)
    Xc = Xs[di[take], ti[take]] if len(take) else np.empty((0, Xt.shape[1]))
    beta = logistic(np.r_[Xt, Xc], np.r_[np.ones(len(Xt)), np.zeros(len(Xc))])
    lt = np.c_[np.ones(len(Xt)), Xt] @ beta
    lc = np.c_[np.ones(len(Xc)), Xc] @ beta
    cal = CALIPER_SD * np.std(np.r_[lt, lc])
    P = np.linalg.inv(np.cov(Xt.T) + 1e-6 * np.eye(Xt.shape[1]))

    sets = []
    CH = 400
    for c0 in range(0, len(T), CH):
        idx = np.arange(c0, min(c0 + CH, len(T)))
        Xd, ok = block(idx)
        ld = Xd @ beta[1:] + beta[0]
        for jj, j in enumerate(idx):
            t = T[j]
            m = ok[:, jj] & (np.abs(ld[:, jj] - lt[j]) <= cal)
            if panel == "counterparty":
                peers = H[t["address"]].peers
                m &= np.fromiter((a not in peers for a in pool), bool, len(pool))
            sel = np.nonzero(m)[0]
            if not len(sel):
                continue
            d = Xd[sel, jj] - Xt[j]
            dist = np.einsum("nk,kl,nl->n", d, P, d)
            pick = sel[np.lexsort((order[sel], dist))[:MAX_CONTROLS]]
            sets.append({**t, "controls": [pool[k] for k in pick]})
    return sets


def logrank_bins(rows: list[tuple]) -> np.ndarray:
    """Rows: (time or None, censor_time, weight, treated)."""
    Z = np.zeros(len(PLACEBO_WEIGHTS))
    edges = PLACEBO_BIN_EDGES_S
    t = np.array([r[0] if r[0] is not None else np.inf for r in rows], float)
    c = np.array([r[1] for r in rows], float)
    w = np.array([r[2] for r in rows], float)
    tr = np.array([r[3] for r in rows], bool)
    exit_t = np.minimum(t, c)
    ev = np.isfinite(t) & (t < c)
    for b in range(len(Z)):
        U = V = 0.0
        times = np.unique(t[ev & (t >= edges[b]) & (t < edges[b + 1])])
        for u in times:
            risk = exit_t >= u
            Y, YT = w[risk].sum(), w[risk & tr].sum()
            dmask = ev & (t == u)
            d, dT = w[dmask].sum(), w[dmask & tr].sum()
            if Y <= 0:
                continue
            p = YT / Y
            U += dT - d * p
            V += d * p * (1 - p)
        Z[b] = U / np.sqrt(V) if V > 0 else 0.0
    return Z


def trend(Z: np.ndarray) -> float:
    return float(np.dot(PLACEBO_WEIGHTS, Z))


def evaluate(sets: list[dict], H_by_chain: dict) -> dict:
    max_disp = PLACEBO_WEEKS * WEEK
    retained = []
    for st in sets:
        H = H_by_chain[st["chain"]]
        members = [st["address"]] + st["controls"]
        if any(H[a].first >= st["s"] - max_disp for a in members):
            continue
        if not all(H[a].complete for a in members):
            continue
        retained.append(st)
    Ts = []
    shift0 = None
    for j in range(PLACEBO_WEEKS + 1):
        rows = []
        for st in retained:
            H = H_by_chain[st["chain"]]
            o = st["s"] - j * WEEK
            k = len(st["controls"])
            rows.append((first_out(H[st["address"]], o, st["wdiag"]), st["wdiag"], 1.0, True))
            for a in st["controls"]:
                rows.append((first_out(H[a], o, st["wdiag"]), st["wdiag"], 1.0 / k, False))
        Z = logrank_bins(rows) if rows else np.zeros(4)
        Ts.append(trend(Z))
        if j == 0:
            shift0 = rows
    T0, ref = Ts[0], np.array(Ts[1:])
    counts = {}
    distinct = set()
    i = 0
    for st in retained:
        members = [st["address"]] + st["controls"]
        for n, a in enumerate(members):
            r = shift0[i]
            i += 1
            if r[0] is not None:
                key = (st["chain"], "treated" if n == 0 else "control")
                counts[key] = counts.get(key, 0) + 1
                distinct.add((a, st["s"] + r[0]))
    r_tail = float((1 + np.sum(np.abs(ref) >= abs(T0))) / (len(ref) + 1))
    return {
        "retained_sets": len(retained),
        "retained_rows": sum(1 + len(st["controls"]) for st in retained),
        "event_rows": sum(1 for r in (shift0 or []) if r[0] is not None),
        "distinct_events": len(distinct),
        "event_counts": {f"{c}/{arm}": v for (c, arm), v in sorted(counts.items())},
        "T0": T0, "placebo_mean": float(ref.mean()) if len(ref) else None,
        "r": r_tail,
        "unusual": bool(r_tail <= UNUSUAL_R),
        "reference_T": list(map(float, ref)),
    }


UNUSUAL_R = 0.10


def run() -> dict:
    H_by_chain, frozen_s = {}, {}
    for chain in ("eth", "tron"):
        raw, frozen = load_histories(chain)
        H = {}
        for a, h in raw.items():
            hh = _build(a, h["rows"], h["complete"])
            if hh is not None:
                H[a] = hh
        H_by_chain[chain] = H
        fs = {}
        for x in sorted(pairing(chain)["paired"], key=lambda x: x["s_ts"]):
            fs.setdefault(x["address"], x["s_ts"])
        frozen_s[chain] = fs
    out = {}
    for panel in ("counterparty", "not_yet_frozen"):
        sets = []
        for chain in ("eth", "tron"):
            sets += match_panel(chain, panel, H_by_chain[chain], frozen_s[chain])
        res = evaluate(sets, H_by_chain)
        out[panel] = {"original_sets": len(sets), **res}
    out["design"] = {"caliper_sd": CALIPER_SD, "max_controls": MAX_CONTROLS, "seed": MATCH_SEED,
                     "weeks": PLACEBO_WEEKS, "bins_s": PLACEBO_BIN_EDGES_S, "weights": PLACEBO_WEIGHTS,
                     "unusual_if_r_at_most": UNUSUAL_R}
    write_json(TABLES / "placebo.json", out)
    return out


if __name__ == "__main__":
    import json
    r = run()
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "reference_T"} if isinstance(v, dict) else v
                      for k, v in r.items()}, indent=2))

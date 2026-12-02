"""Forecast cohort with administrative censoring."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np

from ..config import FORECAST_HORIZON_S
from .replay import replay

DAY = 86400


@dataclass
class Obs:
    pid: int
    s_ts: int
    t: float
    event: bool
    reason: str
    k: int
    signers: tuple
    n_owners: int
    required: int
    sig_time: dict = field(default_factory=dict)
    sig_event: dict = field(default_factory=dict)
    stages: list = field(default_factory=list)
    function: str = ""
    admin_t: float = float("inf")


def _confirmed_at_s(p) -> set:
    return {c["who"] for c in p.confirmations if c["order"] <= p.s_order or c["tx"] == p.s_tx}


def observe(p, end_ts: int, end_reason: str) -> Obs | None:
    """Observation of proposal p with administrative end `end_ts`."""
    if p.required_at_s < 2:
        return None
    owners = set(p.owners_at_s)
    at_s = _confirmed_at_s(p) & owners
    k = p.required_at_s - len(at_s)
    signers = tuple(sorted(owners - at_s))
    if k <= 0:
        k = 0
    wf = [x for x in ((p.gov_change_ts, p.gov_change_order),
                      (p.first_revocation_ts, p.first_revocation_order)) if x[0] is not None]
    wf_ts, wf_order = min(wf, key=lambda x: x[1]) if wf else (None, None)

    cands = [(p.s_ts + FORECAST_HORIZON_S, "horizon"), (end_ts, end_reason)]
    if wf_ts is not None:
        cands.append((wf_ts, "workflow"))
    stop_ts, stop_reason = min(cands, key=lambda x: (x[0], x[1] != "workflow"))

    quorum_ok = (p.a_ts is not None and p.a_ts <= stop_ts
                 and (wf_order is None or p.a_order < wf_order))
    if k == 0:
        quorum_ok, t = True, 0.0
    if quorum_ok:
        t, ev, reason = float(p.a_ts - p.s_ts), True, "quorum"
        end_hist = p.a_ts
    else:
        t, ev, reason = float(stop_ts - p.s_ts), False, stop_reason
        end_hist = stop_ts
    o = Obs(pid=p.pid, s_ts=p.s_ts, t=max(t, 0.0), event=ev, reason=reason, k=k,
            signers=signers, n_owners=len(owners), required=p.required_at_s,
            function=p.function, admin_t=float(stop_ts - p.s_ts))

    approvals = sorted((c for c in p.confirmations if c["who"] in signers
                        and c["order"] > p.s_order and c["ts"] <= end_hist
                        and (wf_order is None or c["order"] < wf_order)
                        and (p.a_order is None or c["order"] <= p.a_order)),
                       key=lambda c: c["order"])
    first = {}
    for c in approvals:
        first.setdefault(c["who"], c["ts"])
    for j in signers:
        if j in first:
            o.sig_time[j], o.sig_event[j] = float(first[j] - p.s_ts), True
        else:
            o.sig_time[j], o.sig_event[j] = float(end_hist - p.s_ts), False

    times = sorted(first.values())
    prev = p.s_ts
    for i in range(1, k + 1):
        if i <= len(times):
            o.stages.append((i, float(times[i - 1] - prev), True))
            prev = times[i - 1]
        else:
            o.stages.append((i, float(end_hist - prev), False))
            break
    return o


def day_floor(ts: int) -> int:
    return ts - ts % DAY


def split_date(proposals) -> int:
    """75th percentile of the wallet's submission times (all proposals, including threshold-one history), snapped down to a UTC day boundary."""
    s = np.array([p.s_ts for p in proposals], float)
    return day_floor(int(np.percentile(s, 75)))


def cohorts(chain: str, split_ts: int | None = None, train_days: int | None = 365):
    """Training (outcomes censored at split) and held-out observations."""
    r = replay(chain)
    P = r["proposals"]
    split_ts = split_ts if split_ts is not None else split_date(P)
    lo = split_ts - train_days * DAY if train_days else -1
    train = [o for p in P if lo <= p.s_ts < split_ts
             and (o := observe(p, split_ts, "split")) is not None]
    test = [o for p in P if p.s_ts >= split_ts
            and (o := observe(p, r["cutoff_ts"], "snapshot")) is not None]
    return {"chain": chain, "split_ts": split_ts, "train": train, "test": test,
            "cutoff_ts": r["cutoff_ts"],
            "split_date": datetime.fromtimestamp(split_ts, timezone.utc).date().isoformat()}


def window(chain: str, train_start: int, train_end: int, test_start: int, test_end: int,
           admin_end: int):
    """Rolling-period cohorts: train on [train_start, train_end) censored at train_end; test on submissions in [test_start, test_end) followed to admin_end (horizon still applies)."""
    P = replay(chain)["proposals"]
    train = [o for p in P if train_start <= p.s_ts < train_end
             and (o := observe(p, train_end, "split")) is not None]
    test = [o for p in P if test_start <= p.s_ts < test_end
            and (o := observe(p, admin_end, "snapshot")) is not None]
    return train, test

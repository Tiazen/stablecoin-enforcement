"""First release or destruction after the first freeze (Aalen-Johansen)."""
from __future__ import annotations

from ..build.lifecycle import lifecycle
from ..config import LIFECYCLE_CUTOFF_TS, TABLES
from ..io import write_json
from ..stats.survival import aalen_johansen, step_at

YEAR = 365 * 86400
CAUSE = {"release": 1, "destroy": 2}


def cohort_join(chain: str) -> dict[str, tuple]:
    ev = lifecycle(chain)
    first_freeze = {}
    for e in ev:
        if e["kind"] == "freeze":
            first_freeze.setdefault(e["address"], e)
    out = {}
    for a, f in first_freeze.items():
        exits = [e for e in ev if e["address"] == a and e["kind"] != "freeze" and e["order"] > f["order"]]
        if exits:
            x = min(exits, key=lambda e: e["order"])
            out[a] = (f["ts"], x["ts"] - f["ts"], CAUSE[x["kind"]])
        else:
            out[a] = (f["ts"], LIFECYCLE_CUTOFF_TS - f["ts"], 0)
    return out


def cohort_sequential(chain: str) -> dict[str, tuple]:
    state: dict[str, tuple] = {}
    done: set[str] = set()
    for e in lifecycle(chain):
        a = e["address"]
        if e["kind"] == "freeze":
            if a not in state:
                state[a] = (e["ts"], None, 0)
        elif a in state and a not in done:
            state[a] = (state[a][0], e["ts"] - state[a][0], CAUSE[e["kind"]])
            done.add(a)
    return {a: (f, t if t is not None else LIFECYCLE_CUTOFF_TS - f, c) for a, (f, t, c) in state.items()}


def _index(ev: list[dict]):
    by = {}
    for e in ev:
        by.setdefault(e["address"], []).append(e)
    return by


def run() -> dict:
    res = {"cutoff_ts": LIFECYCLE_CUTOFF_TS}
    for chain in ("eth", "tron"):
        ev = lifecycle(chain)
        by = _index(ev)
        join = {}
        for a, lst in by.items():
            fr = [e for e in lst if e["kind"] == "freeze"]
            if not fr:
                continue
            f = fr[0]
            ex = [e for e in lst if e["kind"] != "freeze" and e["order"] > f["order"]]
            join[a] = ((f["ts"], ex[0]["ts"] - f["ts"], CAUSE[ex[0]["kind"]]) if ex
                       else (f["ts"], LIFECYCLE_CUTOFF_TS - f["ts"], 0))
        seq = cohort_sequential(chain)
        mismatch = sorted(a for a in set(join) | set(seq) if join.get(a) != seq.get(a))

        t = [v[1] for v in join.values()]
        c = [v[2] for v in join.values()]
        aj = aalen_johansen(t, c)
        n = len(join)
        res[chain] = {
            "first_freeze_addresses": n,
            "freeze_events": sum(1 for e in ev if e["kind"] == "freeze"),
            "first_release": c.count(1),
            "first_destruction": c.count(2),
            "censored_at_cutoff": c.count(0),
            "censored_pct": round(100 * c.count(0) / n, 1),
            "one_year_release_pct": round(100 * step_at(aj["times"], aj["cif"][1], YEAR), 1),
            "one_year_destruction_pct": round(100 * step_at(aj["times"], aj["cif"][2], YEAR), 1),
            "at_risk_before_one_year": int(sum(1 for x in t if x >= YEAR)),
            "same_block_exits": sum(1 for v in join.values() if v[2] and v[1] == 0),
            "sequential_replay_mismatches": len(mismatch),
        }
    write_json(TABLES / "lifecycle.json", res)
    return res


if __name__ == "__main__":
    import json
    print(json.dumps(run(), indent=2))

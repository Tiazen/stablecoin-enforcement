"""Owner-wallet counts, proposal/freeze pairing and the approval-gap benchmark."""
from __future__ import annotations

import statistics
from collections import defaultdict

from ..build.events import stream
from ..build.lifecycle import lifecycle
from ..build.replay import replay
from ..config import ETH_CUTOFF_BLOCK, TABLES
from ..io import write_json
from ..stats.survival import km_median


def pairing(chain: str) -> dict:
    """Pair freeze events with proposals through the executing tx hash."""
    r = replay(chain)
    by_exec = {}
    for p in r["proposals"]:
        if p.e_tx:
            by_exec.setdefault(p.e_tx, []).append(p)
    freezes = [e for e in lifecycle(chain) if e["kind"] == "freeze"]
    paired = []
    for f in freezes:
        ps = by_exec.get(f["tx"])
        if ps:
            p = ps[0]
            paired.append({"address": f["address"], "pid": p.pid, "s_ts": p.s_ts,
                           "e_ts": p.e_ts, "w": p.e_ts - p.s_ts})
    return {"events": len(freezes), "paired": paired}


def benchmark(chain: str = "eth") -> dict:
    """Completed freezes with unchanged owner set and threshold before quorum, no revocation, and the submitter's approval at S."""
    r = replay(chain)
    pr = pairing(chain)
    paired_pids = {x["pid"] for x in pr["paired"]}
    strata = defaultdict(list)
    for p in r["proposals"]:
        if p.pid not in paired_pids or p.required_at_s != 3:
            continue
        if p.gov_change_ts is not None and p.gov_change_order <= p.a_order:
            continue
        if p.revocations or not p.submitter_confirmed_at_s:
            continue
        c = sorted(p.confirmations, key=lambda c: c["order"])
        strata[p.n_owners].append((c[1]["ts"] - p.s_ts, c[2]["ts"] - c[1]["ts"]))
    rows = []
    for n, v in sorted(strata.items()):
        g1 = statistics.median(a for a, _ in v)
        g2 = statistics.median(b for _, b in v)
        rows.append({"owners": n, "N": len(v), "G1_median_s": g1, "G2_median_s": g2,
                     "ratio": round(g2 / g1, 4), "null_ratio": round((n - 1) / (n - 2), 3)})
    return {"rows": rows}


def second_stage_diagnostic(chain: str = "eth") -> dict:
    """All proposals under the three-signature threshold that enter the second stage (second approval) before any workflow change."""
    r = replay(chain)
    out = {}
    groups = defaultdict(list)
    for p in r["proposals"]:
        if p.required_at_s != 3:
            continue
        c = sorted(p.confirmations, key=lambda c: c["order"])
        ends = [x for x in (p.gov_change_order, p.first_revocation_order) if x is not None]
        stop = min(ends) if ends else None
        if len(c) < 2 or (stop is not None and c[1]["order"] > stop):
            continue
        t2 = c[1]["ts"]
        never = p.a_ts is None
        if p.a_ts is not None and (stop is None or p.a_order <= stop):
            groups[p.n_owners].append((p.a_ts - t2, True, never))
        elif stop is not None:
            st = p.gov_change_ts if p.gov_change_order == stop else p.first_revocation_ts
            groups[p.n_owners].append((st - t2, False, never))
        else:
            groups[p.n_owners].append((r["cutoff_ts"] - t2, False, never))
    for n, v in sorted(groups.items()):
        done = [t for t, e, _ in v if e]
        out[str(n)] = {
            "entrants": len(v),
            "censored_before_quorum": sum(1 for _, e, _ in v if not e),
            "never_quorum_by_snapshot": sum(1 for *_, nv in v if nv),
            "completed_only_median_s": statistics.median(done),
            "km_median_s": km_median([t for t, _, _ in v], [e for _, e, _ in v]),
        }
    return out


def wallet_counts(chain: str) -> dict:
    ev = stream(chain)["events"]
    if chain == "eth":
        ev = [e for e in ev if e["block"] <= ETH_CUTOFF_BLOCK]
    k = defaultdict(int)
    for e in ev:
        k[e["kind"]] += 1
    return {"executions": k["Execution"], "submissions": k["Submission"],
            "confirmations": k["Confirmation"],
            "submission_confirmation_records": k["Submission"] + k["Confirmation"],
            "revocations": k["Revocation"], "execution_failures": k["ExecutionFailure"]}


def run() -> dict:
    res = {}
    for chain in ("eth", "tron"):
        r = replay(chain)
        pr = pairing(chain)
        w = [x["w"] for x in pr["paired"]]
        res[chain] = {
            "proposals": len(r["proposals"]),
            "freeze_events": pr["events"],
            "paired_freezes": len(w),
            "unpaired_freezes": pr["events"] - len(w),
            "median_paired_window_h": round(statistics.median(w) / 3600, 2),
            "wallet": wallet_counts(chain),
            "final_threshold": f'{r["final_required"]}/{len(r["final_owners"])}',
        }
    res["benchmark"] = benchmark("eth")
    res["second_stage_diagnostic"] = second_stage_diagnostic("eth")
    write_json(TABLES / "census.json", res)
    return res


if __name__ == "__main__":
    import json
    print(json.dumps(run(), indent=2, default=str))

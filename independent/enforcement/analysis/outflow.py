"""In-window outflow of frozen Ethereum addresses."""
from __future__ import annotations

import json

from ..config import RAW, TABLES
from ..io import read_json, write_json
from .census import pairing

EXPORT_EXTRACT = RAW / "eth" / "export_extract.json.gz"
CAP = 1000


def _hx(v):
    v = str(v or "0x")
    if not v.startswith("0x"):
        return int(v)
    v = v.removeprefix("0x")
    return int(v, 16) if v else 0


def run() -> dict:
    from ..build.replay import replay
    P = {p.pid: p for p in replay("eth")["proposals"]}
    pr = pairing("eth")["paired"]
    W = read_json(RAW / "eth" / "window_outflows.json.gz")
    ext = read_json(EXPORT_EXTRACT)["addresses"]
    exp = {a: v["rows"] for a, v in ext.items()}

    def complete(x, conv):
        w = W[f'{x["address"]}:{x["pid"]}']
        if conv == "block":
            sel = [lg for lg in w["logs"] if w["s_block"] < _hx(lg["blockNumber"]) <= w["e_block"]]
        else:
            sel = [lg for lg in w["logs"] if w["s_ts"] < _hx(lg["timeStamp"]) <= w["e_ts"]]
        vals = [int(lg["data"], 16) for lg in sel if int(lg["data"], 16) > 0]
        return bool(vals), sum(vals)

    orig, rec = [], []
    capped = 0
    for x in pr:
        p = P[x["pid"]]
        a = x["address"]
        h = exp.get(a)
        if h:
            vals = [int(t[4]) for t in h if t[2] == a and p.s_block < t[0] <= p.e_block and int(t[4]) > 0]
            orig.append((bool(vals), sum(vals)))
            if ext[a]["n_rows"] >= CAP and max(t[0] for t in h) < p.e_block and not vals:
                capped += 1
        else:
            rec.append((x["address"],) + complete(x, "time"))

    def summ(rows, k=0):
        return {"freezes": len(rows), "movers": sum(1 for r in rows if r[k]),
                "million_usdt": round(sum(r[k + 1] for r in rows) / 1e12, 2)}

    n = len(pr)
    o, r = summ(orig), summ(rec, 1)
    comb_m = o["movers"] + r["movers"]
    comb_usd = (sum(v for _, v in orig) + sum(v for *_, v in rec)) / 1e12
    allb = [complete(x, "block") for x in pr]
    out = {
        "export_split": {
            "original_covered": o,
            "recovered": {**r, "distinct_addresses": len({a for a, *_ in rec})},
            "combined": {"freezes": n, "movers": comb_m, "million_usdt": round(comb_usd, 2)},
            "capped_histories": capped,
            "count_upper_endpoint_pct": round(100 * (comb_m + capped) / n, 3),
        },
        "complete_logs": {"ledger_window": {**summ(allb), "mover_pct": None}},
    }
    out["export_split"]["combined"]["mover_pct"] = round(100 * comb_m / n, 3)
    out["complete_logs"]["ledger_window"]["mover_pct"] = round(100 * out["complete_logs"]["ledger_window"]["movers"] / n, 3)
    write_json(TABLES / "outflow.json", out)
    return out


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))

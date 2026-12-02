"""Compare computed outputs with the expected values in targets.json."""
from __future__ import annotations

import json
import re
import sys

from .config import ROOT, TABLES

PROJ = {
    "batching.json": ["events", "transactions", "checked_txs", "direct_token_calls", "max_events_per_tx"],
    "forecast.json": ["N", "observed_km_pct", "B0_pct", "Q4_pct", "earlier_censors", "at_risk"],
    "outflow.json": ["freezes", "movers", "million_usdt"],
}


def resolve(obj, path: str):
    for tok in path.split("."):
        m = re.fullmatch(r"(\w+)\[(\*|\d+)\](?:\.(.*))?", tok)
        if tok.endswith("<0"):
            key = tok[:-2]
            return [x[key] < 0 for x in obj]
        if tok == "Q4>obs":
            return [x["Q4_pct"] > x["observed_pct"] for x in obj]
        if m:
            obj = obj[m.group(1)]
            obj = obj if m.group(2) == "*" else obj[int(m.group(2))]
        elif isinstance(obj, list):
            obj = [x[tok] for x in obj]
        else:
            obj = obj[tok]
    return obj


def compare(exp, got, dec) -> str:
    if isinstance(exp, bool) and isinstance(got, list):
        return "MATCH" if got and all(g == exp for g in got) else "DIFFERS"
    if isinstance(exp, (bool, str)) or exp is None:
        return "MATCH" if exp == got else "DIFFERS"
    if isinstance(exp, list):
        sts = [compare(e, g, dec) for e, g in zip(exp, got)]
        if len(exp) != len(got):
            return "DIFFERS"
        for s in ("DIFFERS", "CLOSE"):
            if s in sts:
                return s
        return "MATCH"
    if isinstance(got, (list, dict)):
        return "DIFFERS"
    if round(float(got), dec) == round(float(exp), dec) or abs(float(got) - float(exp)) < 0.5 * 10 ** -dec + 1e-12:
        return "MATCH"
    unit = 10 ** -dec
    if abs(got - exp) <= max(3 * unit, 0.02 * abs(exp)):
        return "CLOSE"
    return "DIFFERS"


def fmt(v, dec):
    if isinstance(v, list):
        return "[" + ", ".join(fmt(x, dec) for x in v) + "]"
    if isinstance(v, float):
        return f"{v:.{max(dec, 0) + (1 if dec < 4 else 0)}f}"
    return str(v)


def main() -> int:
    targets = json.loads((ROOT / "targets.json").read_text(encoding="utf-8"))["targets"]
    cache = {}
    rows = []
    for t in targets:
        f = TABLES / t["file"]
        if t["file"] not in cache:
            cache[t["file"]] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        data = cache[t["file"]]
        try:
            got = resolve(data, t["path"]) if data is not None else None
        except (KeyError, IndexError, TypeError):
            got = None
        if got is None:
            st = "MISSING"
        else:
            if isinstance(got, dict) and isinstance(t["value"], list):
                got = [got[k] for k in PROJ[t["file"]]]
            st = compare(t["value"], got, t["decimals"])
            if st != "MATCH" and t.get("stochastic"):
                st = "STOCHASTIC"
            if st != "MATCH" and t.get("design_dependent"):
                st = "DESIGN"
            if st == "DIFFERS" and t.get("known_gap"):
                st = "KNOWN-GAP"
        rows.append((t, got, st))

    counts = {}
    for *_, s in rows:
        counts[s] = counts.get(s, 0) + 1
    for k, v in sorted(counts.items()):
        print(f"{k:10s} {v}")
    for t, got, st in rows:
        if st not in ("MATCH",):
            print(f"  {st:10s} {t['id']:14s} expected={fmt(t['value'], t['decimals'])} got={fmt(got, t['decimals'])}")
    return 0 if counts.get("DIFFERS", 0) == 0 and counts.get("MISSING", 0) == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

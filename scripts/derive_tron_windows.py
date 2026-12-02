#!/usr/bin/env python3
"""First-party derivation of USDT enforcement windows on Tron.

Same method as the Ethereum derivation: pull Submission and Execution events from
Tether's Tron owner MultiSigWallet, pair them by transactionId, and take
window = Execution.timestamp - Submission.timestamp. Independent of any
pre-computed timestamp column in third-party exports.

Usage:  TRONGRID_API_KEY=... python3 scripts/derive_tron_windows.py
Output: data/tron_multisig_events.csv, results/tron_windows_derived.csv
"""
import csv, json, os, sys, time, urllib.parse, urllib.request

TRON_MULTISIG = "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"
BASE = "https://api.trongrid.io/v1/contracts/{addr}/events"

def page(addr, key, fingerprint=None, min_ts=None):
    p = {"limit": 200, "order_by": "block_timestamp,asc"}
    if fingerprint:
        p["fingerprint"] = fingerprint
    if min_ts:
        p["min_block_timestamp"] = min_ts
    url = BASE.format(addr=addr) + "?" + urllib.parse.urlencode(p)
    req = urllib.request.Request(url, headers={"TRON-PRO-API-KEY": key})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return {}

def main():
    key = os.environ.get("TRONGRID_API_KEY")
    if not key:
        sys.exit("Set TRONGRID_API_KEY")
    os.makedirs("data", exist_ok=True); os.makedirs("results", exist_ok=True)

    rows, fingerprint, seen = [], None, set()
    while True:
        d = page(TRON_MULTISIG, key, fingerprint)
        data = d.get("data") or []
        for e in data:
            k = (e.get("transaction_id"), e.get("event_name"), e.get("event_index"))
            if k in seen:
                continue
            seen.add(k)
            res = e.get("result") or {}
            rows.append({"event": e.get("event_name"),
                         "tx_id_param": res.get("transactionId"),
                         "ts": (e.get("block_timestamp") or 0) // 1000,
                         "block": e.get("block_number"),
                         "tx_hash": e.get("transaction_id")})
        fingerprint = (d.get("meta") or {}).get("fingerprint")
        if not fingerprint or not data:
            break
        if len(rows) % 2000 < 200:
            print(f"  {len(rows)} events...", flush=True)
        time.sleep(0.12)

    with open("data/tron_multisig_events.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["event", "tx_id_param", "ts", "block", "tx_hash"])
        w.writeheader(); w.writerows(rows)
    from collections import Counter
    print(f"total events {len(rows)}: {dict(Counter(r['event'] for r in rows))}", flush=True)

    subs, exes = {}, {}
    for r in rows:
        tid = r["tx_id_param"]
        if tid is None:
            continue
        if r["event"] == "Submission":
            if tid not in subs or r["ts"] < subs[tid]["ts"]:
                subs[tid] = r
        elif r["event"] == "Execution":
            if tid not in exes or r["ts"] < exes[tid]["ts"]:
                exes[tid] = r

    out = []
    for tid, e in exes.items():
        s = subs.get(tid)
        if not s:
            continue
        out.append({"tx_id": tid, "submit_ts": s["ts"], "exec_ts": e["ts"],
                    "window_s": e["ts"] - s["ts"],
                    "same_block": int(s["block"] == e["block"]),
                    "submit_hash": s["tx_hash"], "exec_hash": e["tx_hash"]})
    out.sort(key=lambda r: r["submit_ts"])
    with open("results/tron_windows_derived.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader(); w.writerows(out)

    ws = sorted(r["window_s"] for r in out)
    def pct(p):
        return ws[min(len(ws) - 1, int(p * len(ws)))]
    print(f"\npaired executions {len(out)} (submissions {len(subs)}, executions {len(exes)})")
    print(f"window: median {pct(.5)} s ({pct(.5)/3600:.2f} h) | p25 {pct(.25)} | p75 {pct(.75)} "
          f"| p90 {pct(.9)/3600:.1f} h | p99 {pct(.99)/86400:.1f} d | max {max(ws)/86400:.1f} d")
    print(f"same-block {sum(r['same_block'] for r in out)/len(out):.1%} | "
          f"under 1 min {sum(1 for w in ws if w<60)/len(ws):.1%} | "
          f"over 1 h {sum(1 for w in ws if w>3600)/len(ws):.1%} | "
          f"over 24 h {sum(1 for w in ws if w>86400)/len(ws):.1%}")
    print("NOTE: multisig proposals include non-blacklist calls; join to AddedBlackList "
          "targets before quoting per-address figures.", flush=True)

if __name__ == "__main__":
    main()

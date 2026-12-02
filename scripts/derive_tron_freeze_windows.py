#!/usr/bin/env python3
"""Join Tron AddedBlackList events to multisig Submission/Execution pairs.

Produces the freeze-level Tron window table: one row per blacklisted address with the
first-party submission and execution timestamps. This is the series every per-freeze Tron
statistic must use; results/tron_windows_derived.csv is the MULTISIG-level series (all
proposal types) and must not be substituted for it.

Method: a blacklist takes effect inside the multisig execution transaction, so the
AddedBlackList log shares that transaction hash. Hash -> Execution.transactionId ->
earliest Submission for that id. Tron event addresses are hex; transfers are base58, so
addresses are converted here once (the join silently yields zero drain if this is skipped).

Inputs : data/tron_blacklist_events.csv, data/tron_multisig_events.csv
Output : data/tron_freeze_windows_input.csv (address, submit_ts, exec_ts, window_s)
Run    : python3 scripts/derive_tron_freeze_windows.py
"""
import csv, hashlib, os, sys

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

def hex_to_base58(h):
    """Tron address: 0x-hex or 41-prefixed hex -> base58check."""
    if not isinstance(h, str) or not h:
        return None
    h = h.lower()
    h = "41" + h[2:] if h.startswith("0x") else h if h.startswith("41") else "41" + h
    try:
        raw = bytes.fromhex(h)
    except ValueError:
        return None
    payload = raw + hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4]
    num = int.from_bytes(payload, "big")
    out = ""
    while num:
        num, rem = divmod(num, 58)
        out = B58[rem] + out
    return "1" * (len(payload) - len(payload.lstrip(b"\x00"))) + out

def read_csv(path):
    if not os.path.exists(path):
        sys.exit(f"missing input: {path} (run the fetch scripts first)")
    with open(path) as f:
        return list(csv.DictReader(f))

def main():
    bl = read_csv("data/tron_blacklist_events.csv")
    ms = read_csv("data/tron_multisig_events.csv")

    submissions, executions = {}, {}
    for r in ms:
        tid = r.get("tx_id_param")
        if not tid:
            continue
        ts = int(float(r["ts"]))
        if r["event"] == "Submission":
            if tid not in submissions or ts < submissions[tid]:
                submissions[tid] = ts
        elif r["event"] == "Execution":
            # earliest execution per proposal, keyed also by its transaction hash
            if tid not in executions or ts < executions[tid][0]:
                executions[tid] = (ts, r["tx_hash"])
    exec_by_hash = {h: (tid, ts) for tid, (ts, h) in executions.items()}

    rows, unmatched = [], 0
    for r in bl:
        if r["event"] != "AddedBlackList":
            continue
        hit = exec_by_hash.get(r["tx_hash"])
        if not hit:
            unmatched += 1
            continue
        tid, exec_ts = hit
        submit_ts = submissions.get(tid)
        if submit_ts is None:
            unmatched += 1
            continue
        addr = hex_to_base58(r["address"])
        if not addr:
            unmatched += 1
            continue
        rows.append({"address": addr, "submit_ts": submit_ts, "exec_ts": exec_ts,
                     "window_s": exec_ts - submit_ts})

    rows.sort(key=lambda r: r["submit_ts"])
    os.makedirs("data", exist_ok=True)
    with open("data/tron_freeze_windows_input.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["address", "submit_ts", "exec_ts", "window_s"])
        w.writeheader(); w.writerows(rows)

    total = sum(1 for r in bl if r["event"] == "AddedBlackList")
    ws = sorted(r["window_s"] for r in rows)
    med = ws[len(ws) // 2]
    print(f"paired {len(rows)} of {total} AddedBlackList events "
          f"({len(rows)/total:.1%}); unmatched {unmatched}")
    print(f"median window {med} s = {med/3600:.2f} h -> data/tron_freeze_windows_input.csv")

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Fetch AddedBlackList / RemovedBlackList / DestroyedBlackFunds events from USDT on Tron.

Lets us attach each Tron freeze to a target address and, via the execution transaction
hash, to the multisig Submission that proposed it — giving per-address enforcement
windows derived entirely first-party.

Usage:  TRONGRID_API_KEY=... python3 scripts/fetch_tron_blacklist_events.py
Output: data/tron_blacklist_events.csv
"""
import csv, json, os, sys, time, urllib.parse, urllib.request

USDT_TRON = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
WANTED = {"AddedBlackList", "RemovedBlackList", "DestroyedBlackFunds"}
BASE = "https://api.trongrid.io/v1/contracts/{addr}/events"

def page(key, event_name, fingerprint=None):
    p = {"limit": 200, "order_by": "block_timestamp,asc", "event_name": event_name}
    if fingerprint:
        p["fingerprint"] = fingerprint
    url = BASE.format(addr=USDT_TRON) + "?" + urllib.parse.urlencode(p)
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
    os.makedirs("data", exist_ok=True)
    rows, seen = [], set()
    for ev in sorted(WANTED):
        fingerprint, n = None, 0
        while True:
            d = page(key, ev, fingerprint)
            data = d.get("data") or []
            for e in data:
                k = (e.get("transaction_id"), e.get("event_index"))
                if k in seen:
                    continue
                seen.add(k)
                res = e.get("result") or {}
                addr = res.get("_user") or res.get("_blackListedUser") or res.get("0")
                amount = res.get("_balance") or res.get("1")
                rows.append({"event": ev, "address": addr, "amount_raw": amount,
                             "ts": (e.get("block_timestamp") or 0) // 1000,
                             "block": e.get("block_number"),
                             "tx_hash": e.get("transaction_id")})
                n += 1
            fingerprint = (d.get("meta") or {}).get("fingerprint")
            if not fingerprint or not data:
                break
            time.sleep(0.12)
        print(f"{ev}: {n} events", flush=True)

    with open("data/tron_blacklist_events.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["event", "address", "amount_raw", "ts", "block", "tx_hash"])
        w.writeheader(); w.writerows(rows)
    print(f"total {len(rows)} -> data/tron_blacklist_events.csv", flush=True)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Fetch Tron USDT transfers scoped to FIRST-PARTY freeze windows.

Reads data/tron_freeze_windows_input.csv (address, submit_ts, exec_ts, window_s), produced
from the multisig Submission/Execution pairing, and pulls each address's TRC20 transfers
over [submit_ts - 24h, exec_ts + 1h]. Superseding the earlier pull, which was scoped to
third-party timestamps and therefore missed the true window for long-pending freezes.

Usage: TRONGRID_API_KEY=... python3 scripts/fetch_tron_drain.py [--workers 12] [--qps 8]
Output: data/tron_drain_transfers.csv (resumable)
"""
import argparse, csv, json, os, sys, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

USDT_TRON = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
BASE = "https://api.trongrid.io/v1/accounts/{addr}/transactions/trc20"
IN = "data/tron_freeze_windows_input.csv"
OUT = "data/tron_drain_transfers.csv"
lock = threading.Lock()

class Bucket:
    def __init__(self, qps):
        self.interval = 1.0 / qps; self.next_at = time.monotonic(); self.lk = threading.Lock()
    def take(self):
        with self.lk:
            now = time.monotonic()
            wait = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if wait: time.sleep(wait)

bucket = Bucket(8.0)

def fetch(addr, t0_ms, t1_ms, key):
    rows, fp, pages = [], None, 0
    while True:
        p = {"contract_address": USDT_TRON, "limit": 200, "order_by": "block_timestamp,asc",
             "min_timestamp": t0_ms, "max_timestamp": t1_ms}
        if fp: p["fingerprint"] = fp
        req = urllib.request.Request(BASE.format(addr=addr) + "?" + urllib.parse.urlencode(p),
                                     headers={"TRON-PRO-API-KEY": key})
        for attempt in range(6):
            bucket.take()
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    d = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(0.5 * (attempt + 1)); continue
                if attempt == 5: return None
                time.sleep(1.0 * (attempt + 1))
            except Exception:
                if attempt == 5: return None
                time.sleep(1.0 * (attempt + 1))
        else:
            return None
        for t in d.get("data", []):
            rows.append({"address": addr, "tx_id": t.get("transaction_id"),
                         "ts": t.get("block_timestamp", 0) // 1000,
                         "from": t.get("from"), "to": t.get("to"),
                         "value": t.get("value"), "type": t.get("type")})
        pages += 1
        fp = (d.get("meta") or {}).get("fingerprint")
        if not fp or pages > 40:
            return rows

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--qps", type=float, default=8.0)
    args = ap.parse_args()
    global bucket; bucket = Bucket(args.qps)
    key = os.environ.get("TRONGRID_API_KEY")
    if not key: sys.exit("Set TRONGRID_API_KEY")

    with open(IN) as f:
        targets = [(r["address"], int(float(r["submit_ts"])), int(float(r["exec_ts"]))) for r in csv.DictReader(f)]
    done, existing = set(), []
    if os.path.exists(OUT):
        with open(OUT) as f:
            existing = list(csv.DictReader(f))
        done = {r["address"] for r in existing}
    todo = [t for t in targets if t[0] not in done]
    print(f"{len(targets)} freezes; {len(done)} fetched; {len(todo)} to go", flush=True)

    fields = ["address", "tx_id", "ts", "from", "to", "value", "type"]
    out_f = open(OUT, "a", newline="")
    w = csv.DictWriter(out_f, fieldnames=fields)
    if not existing: w.writeheader()

    t0, ok, fail = time.time(), 0, 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(lambda t: (t[0], fetch(t[0], (t[1] - 86400) * 1000, (t[2] + 3600) * 1000, key)), t)
                for t in todo]
        for i, fut in enumerate(as_completed(futs), 1):
            addr, rows = fut.result()
            if rows is None:
                fail += 1
            else:
                ok += 1
                with lock:
                    w.writerows(rows or [{"address": addr, "tx_id": "", "ts": "", "from": "",
                                          "to": "", "value": "", "type": ""}])
                    out_f.flush()
            if i % 250 == 0:
                rate = i / (time.time() - t0)
                print(f"  {i}/{len(todo)} ok={ok} fail={fail} {rate:.1f}/s ETA {(len(todo)-i)/rate/60:.1f} min", flush=True)
    out_f.close()
    print(f"DONE ok={ok} fail={fail} in {(time.time()-t0)/60:.1f} min -> {OUT}", flush=True)

if __name__ == "__main__":
    main()

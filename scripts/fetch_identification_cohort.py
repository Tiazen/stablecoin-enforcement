#!/usr/bin/env python3
"""Fetch USDT transfer histories for the freeze-reaction identification cohort.

Input : a cohort spec CSV with columns (address, cutoff_ts, role) where cutoff_ts is the
        last second of the analysis span for that unit (pseudo_exec + 1h).
Output: an NDJSON transfer store plus a per-address status file recording whether the
        address's history was exhausted (so balance reconstruction is exact) or truncated
        at the page cap (balance right-censored, outcomes still complete).

Pages are pulled in DESCENDING block_timestamp order, so the analysis span
(pre-window, window, later reference window) is always covered even when the page cap binds; only
the oldest tail — which only affects the reconstructed balance level — is ever lost.

Usage:
  TRONGRID_API_KEY=... python3 scripts/fetch_identification_cohort.py \
      --spec data/ident_cohort_spec_tron.csv --out data/ident_history_tron.ndjson \
      --status data/ident_history_tron_status.csv [--qps 8] [--workers 12] [--max-pages 8]
"""
import argparse, json, os, sys, threading, time, urllib.error, urllib.parse, urllib.request
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed

USDT_TRON = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
BASE = "https://api.trongrid.io/v1/accounts/{addr}/transactions/trc20"


class Bucket:
    """Shared token bucket: TronGrid tolerates ~8 req/s aggregate."""

    def __init__(self, qps):
        self.interval = 1.0 / qps
        self.next_at = time.monotonic()
        self.lk = threading.Lock()

    def take(self):
        with self.lk:
            now = time.monotonic()
            wait = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if wait:
            time.sleep(wait)


bucket = Bucket(8.0)
wlock = threading.Lock()


def fetch(addr, cutoff_ms, key, max_pages):
    """Return (rows, exhausted, pages) or (None, None, pages) on hard failure."""
    rows, fp, pages = [], None, 0
    while True:
        p = {"contract_address": USDT_TRON, "limit": 200,
             "order_by": "block_timestamp,desc", "max_timestamp": cutoff_ms}
        if fp:
            p["fingerprint"] = fp
        url = BASE.format(addr=addr) + "?" + urllib.parse.urlencode(p)
        req = urllib.request.Request(url, headers={"TRON-PRO-API-KEY": key})
        d = None
        for attempt in range(6):
            bucket.take()
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    d = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                if attempt == 5:
                    return None, None, pages
                time.sleep(1.0 * (attempt + 1))
            except Exception:
                if attempt == 5:
                    return None, None, pages
                time.sleep(1.0 * (attempt + 1))
        if d is None:
            return None, None, pages
        for t in d.get("data", []):
            if t.get("type") != "Transfer":
                continue                      # TronGrid interleaves Approval rows
            ti = t.get("token_info") or {}
            if ti.get("address") != USDT_TRON:
                continue
            rows.append((t.get("transaction_id"), t.get("block_timestamp", 0) // 1000,
                         t.get("from"), t.get("to"), t.get("value")))
        pages += 1
        fp = (d.get("meta") or {}).get("fingerprint")
        if not fp:
            return rows, True, pages
        if pages >= max_pages:
            return rows, False, pages


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--status", required=True)
    ap.add_argument("--qps", type=float, default=8.0)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--max-pages", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0, help="pilot: only first N pending")
    args = ap.parse_args()

    global bucket
    bucket = Bucket(args.qps)
    key = os.environ.get("TRONGRID_API_KEY")
    if not key:
        sys.exit("Set TRONGRID_API_KEY")

    with open(args.spec) as f:
        spec = {}
        for r in csv.DictReader(f):
            a = r["address"]
            c = int(float(r["cutoff_ts"]))
            spec[a] = max(c, spec.get(a, 0))   # one fetch per address, deepest cutoff

    done = set()
    if os.path.exists(args.status):
        with open(args.status) as f:
            done = {r["address"] for r in csv.DictReader(f)}
    todo = [(a, c) for a, c in spec.items() if a not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(spec)} addresses in spec; {len(done)} fetched; {len(todo)} to go", flush=True)
    if not todo:
        return

    out_f = open(args.out, "a")
    st_new = not os.path.exists(args.status)
    st_f = open(args.status, "a", newline="")
    st = csv.writer(st_f)
    if st_new:
        st.writerow(["address", "cutoff_ts", "n_transfers", "exhausted", "pages", "ok"])

    t0, ok, fail, trunc = time.time(), 0, 0, 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch, a, c * 1000, key, args.max_pages): (a, c) for a, c in todo}
        for i, fu in enumerate(as_completed(futs), 1):
            a, c = futs[fu]
            try:
                rows, exhausted, pages = fu.result()
            except Exception:
                rows, exhausted, pages = None, None, 0
            with wlock:
                if rows is None:
                    fail += 1
                    st.writerow([a, c, 0, "", pages, 0])
                else:
                    ok += 1
                    if not exhausted:
                        trunc += 1
                    for (tx, ts, fr, to, v) in rows:
                        out_f.write(json.dumps({"a": a, "x": tx, "t": ts,
                                                "f": fr, "o": to, "v": v}) + "\n")
                    st.writerow([a, c, len(rows), int(bool(exhausted)), pages, 1])
                if i % 500 == 0:
                    out_f.flush(); st_f.flush()
                    rate = i / max(1e-9, time.time() - t0)
                    print(f"  {i}/{len(todo)} ok={ok} fail={fail} trunc={trunc} "
                          f"{rate:.1f} addr/s ETA {(len(todo)-i)/rate/60:.1f} min", flush=True)
    out_f.close(); st_f.close()
    print(f"DONE ok={ok} fail={fail} truncated={trunc} in {(time.time()-t0)/60:.1f} min", flush=True)


if __name__ == "__main__":
    main()

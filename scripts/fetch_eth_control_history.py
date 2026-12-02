#!/usr/bin/env python3
"""Fetch full USDT (Ethereum) transfer histories of a list of addresses, to the chain head.

Etherscan `account/tokentx`, walked by start block with the reader of
scripts/fetch_eth_histories.py: the endpoint returns at most 1,000 rows a request, so a
longer history takes several. An address is written only when its walk ended on a short
page (`exhausted` = 1); a walk that failed leaves `ok` = 0 and no rows.

Stores fetched before this walk existed were read with one request per address and tested
for 10,000 rows. A history of exactly 1,000 rows there is one full page and may be cut
although its status row says exhausted; data/eth_coverage_gap_history.ndjson is such a store.

Usage:
  python3 scripts/fetch_eth_control_history.py \
      --spec data/ident_cohort_spec_eth.csv --out data/ident_history_eth.ndjson \
      --status data/ident_history_eth_status.csv [--qps 5] [--workers 5]
Key  : ETHERSCAN_API_KEY (environment, else .env.local)
"""
import argparse, csv, json, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_eth_histories as hist
import fetch_exact_outflows as fx

HEAD = 99999999            # end block of every request: the history runs to the chain head
throttle = fx.Throttle(5.0)
wlock = threading.Lock()


def fetch(addr, key):
    """Return (rows, truncated) or (None, None)."""
    rows, st = hist.walk(
        lambda lo, hi, page: hist.tokentx(hist.request(addr, lo, hi, page), key, throttle),
        addr, HEAD)
    if not st["complete"]:
        return None, None
    return [(r["tx_hash"], r["ts"], r["from"], r["to"], str(r["value_raw"])) for r in rows], False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--status", required=True)
    ap.add_argument("--qps", type=float, default=5.0)
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    global throttle
    throttle = fx.Throttle(args.qps)
    key = fx.load_key("ETHERSCAN_API_KEY")
    if not key:
        sys.exit("Set ETHERSCAN_API_KEY")

    with open(args.spec) as f:
        addrs = [r["address"].lower() for r in csv.DictReader(f)]
    done = set()
    if os.path.exists(args.status):
        with open(args.status) as f:
            done = {r["address"] for r in csv.DictReader(f)}
    todo = [a for a in dict.fromkeys(addrs) if a not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(addrs)} addresses; {len(done)} fetched; {len(todo)} to go", flush=True)
    if not todo:
        return

    out_f = open(args.out, "a")
    st_new = not os.path.exists(args.status)
    st_f = open(args.status, "a", newline="")
    st = csv.writer(st_f)
    if st_new:
        st.writerow(["address", "n_transfers", "exhausted", "ok"])

    t0, ok, fail, trunc = time.time(), 0, 0, 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch, a, key): a for a in todo}
        for i, fu in enumerate(as_completed(futs), 1):
            a = futs[fu]
            try:
                rows, truncated = fu.result()
            except Exception:
                rows, truncated = None, None
            with wlock:
                if rows is None:
                    fail += 1
                    st.writerow([a, 0, "", 0])
                else:
                    ok += 1
                    trunc += int(bool(truncated))
                    for (tx, ts, fr, to, v) in rows:
                        out_f.write(json.dumps({"a": a, "x": tx, "t": ts,
                                                "f": fr, "o": to, "v": v}) + "\n")
                    st.writerow([a, len(rows), int(not truncated), 1])
                if i % 250 == 0:
                    out_f.flush(); st_f.flush()
                    rate = i / max(1e-9, time.time() - t0)
                    print(f"  {i}/{len(todo)} ok={ok} fail={fail} trunc={trunc} "
                          f"{rate:.1f} addr/s ETA {(len(todo)-i)/rate/60:.1f} min", flush=True)
    out_f.close(); st_f.close()
    print(f"DONE ok={ok} fail={fail} truncated={trunc} in {(time.time()-t0)/60:.1f} min", flush=True)


if __name__ == "__main__":
    main()

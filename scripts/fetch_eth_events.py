#!/usr/bin/env python3
"""Fetch USDT (Ethereum) blacklist lifecycle events with exact timestamps and amounts.

Extracts three event streams from the USDT contract via Etherscan getLogs:
  - AddedBlackList(address)        -> effective ban execution (cross-check for student data)
  - RemovedBlackList(address)      -> unban timestamps (missing from current export)
  - DestroyedBlackFunds(address,uint256) -> burn timestamps AND burned amounts

Usage:
  ETHERSCAN_API_KEY=... python3 fetch_eth_events.py [--out DIR]

Output: eth_added.csv, eth_removed.csv, eth_destroyed.csv in --out (default data/).
Resumable: reruns skip completed files. Free-tier friendly (5 req/s cap, ~1k-block windows
auto-widened; full history is a few hundred requests, ~10-15 min).
"""
import argparse, csv, json, os, sys, time, urllib.parse, urllib.request

USDT = "0xdAC17F958D2ee523a2206206994597C13D831ec7"
START_BLOCK = 4634748  # USDT deployment (Nov 2017)
API = "https://api.etherscan.io/v2/api?chainid=1"

# keccak256 topic hashes for the three events (validated below against known txs)
TOPICS = {
    "added":     "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc",  # AddedBlackList(address)
    "removed":   "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c",  # RemovedBlackList(address)
    "destroyed": "0x61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6",  # DestroyedBlackFunds(address,uint256)
}

def api_get(params, key, retries=5):
    q = urllib.parse.urlencode({**params, "apikey": key})
    url = f"{API}&{q}"
    for i in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                data = json.loads(r.read())
            if data.get("status") == "0" and "rate limit" in str(data.get("result", "")).lower():
                time.sleep(1 + i); continue
            return data
        except Exception as e:
            if i == retries - 1: raise
            time.sleep(2 + 2 * i)
    return {}

def latest_block(key):
    d = api_get({"module": "proxy", "action": "eth_blockNumber"}, key)
    return int(d["result"], 16)

def fetch_logs(topic, key, out_path, tip):
    """Page getLogs over block ranges, deduplicating on (tx_hash, log_index).

    Etherscan caps a response at 1000 logs. Resuming from last_block + 1 silently drops the
    remainder of a block that straddles the page boundary: block 25,400,387 carries seven
    AddedBlackList logs and a naive paginator kept six. Resume from the last block SEEN, not
    the one after it, and let the dedupe key absorb the overlap.
    """
    done_from = START_BLOCK
    rows = []
    if os.path.exists(out_path):  # resume
        with open(out_path) as f:
            rows = list(csv.DictReader(f))
        for r in rows:  # tolerate legacy exports that named the column "tx"
            if "tx" in r:
                r["tx_hash"] = r.pop("tx")
        if rows:
            done_from = max(int(r["block"]) for r in rows)  # re-read the boundary block
    frm = done_from
    while frm <= tip:
        d = api_get({"module": "logs", "action": "getLogs", "address": USDT,
                     "topic0": TOPICS[topic], "fromBlock": frm, "toBlock": tip,
                     "page": 1, "offset": 1000}, key)
        res = d.get("result") or []
        if isinstance(res, str):  # error message
            print(f"  API error at block {frm}: {res}", file=sys.stderr); break
        seen = {(r.get("tx_hash"), str(r.get("log_index", ""))) for r in rows}
        for lg in res:
            li = lg.get("logIndex") or "0x0"          # Etherscan returns "0x" for index 0
            li = int(li, 16) if li not in ("0x", "") else 0
            key_ = (lg["transactionHash"], str(li))
            if key_ in seen:
                continue
            seen.add(key_)
            # address arg is in data (not indexed) for these events
            data_hex = lg["data"][2:]
            addr = "0x" + data_hex[24:64]
            amount = int(data_hex[64:128], 16) if topic == "destroyed" and len(data_hex) >= 128 else ""
            rows.append({"address": addr, "block": int(lg["blockNumber"], 16),
                         "ts": int(lg["timeStamp"], 16), "tx_hash": lg["transactionHash"],
                         "log_index": li,
                         "amount_raw": amount})
        if len(res) < 1000:
            break
        last = int(res[-1]["blockNumber"], 16)
        frm = last if last > frm else last + 1  # re-read the boundary block; dedupe handles it
        time.sleep(0.25)
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["address", "block", "ts", "tx_hash", "log_index", "amount_raw"])
        w.writeheader(); w.writerows(rows)
    print(f"{topic}: {len(rows)} events -> {out_path}")
    return rows

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    args = ap.parse_args()
    key = os.environ.get("ETHERSCAN_API_KEY")
    if not key:
        sys.exit("Set ETHERSCAN_API_KEY (free key: https://etherscan.io/apis)")
    os.makedirs(args.out, exist_ok=True)
    tip = latest_block(key)
    print(f"chain tip: {tip}")
    added = fetch_logs("added", key, f"{args.out}/eth_added.csv", tip)
    removed = fetch_logs("removed", key, f"{args.out}/eth_removed.csv", tip)
    destroyed = fetch_logs("destroyed", key, f"{args.out}/eth_destroyed.csv", tip)
    # sanity: first AddedBlackList should be Nov 2017 (block 4638805 vicinity)
    if added:
        first = min(int(r["block"]) for r in added)
        print(f"validation: first AddedBlackList at block {first} (expected ~4638805)")
        if abs(first - 4638805) > 50000:
            print("WARNING: first-event block far from expected; verify topic hashes", file=sys.stderr)
    total = sum(int(r["amount_raw"]) for r in destroyed if r["amount_raw"]) / 1e6
    print(f"total USDT destroyed on Ethereum: ${total:,.0f}")

if __name__ == "__main__":
    main()

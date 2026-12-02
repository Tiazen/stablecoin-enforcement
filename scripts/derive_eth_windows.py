#!/usr/bin/env python3
"""First-party derivation of USDT enforcement windows on Ethereum.

Method (no reliance on any pre-computed timestamp column):
  1. Read every Submission(transactionId) and Execution(transactionId) event from the
     owner MultiSigWallet's event census.
  2. Each blacklist takes effect inside the multisig's execution transaction, so the
     AddedBlackList log and the Execution log share a transaction hash.
  3. window = Execution.timestamp - Submission.timestamp for the same transactionId.

This is the definition used by public trackers, so results are comparable to them.

The pairing reads `data/eth_multisig_events.csv`, the census that carries `log_index` and
every proposal event type. It used to read two Submission/Execution sidecars written by the
`--fetch` path below, and those were 16 and 8 rows short because that path resumed from
`last_block + 1` -- the page-boundary loss corrected in `scripts/fetch_eth_events.py` and
never propagated here. The shortfall was published as a property of the chain: "3,102 of
3,109 paired, 99.8% complete, 7 unmatched". Against the census every one of the 3,109
AddedBlackList events pairs, with no execution unmatched and no submission missing. The
incompleteness was ours.

Usage:  python3 scripts/derive_eth_windows.py            offline pairing from the census
        ETHERSCAN_API_KEY=... python3 scripts/derive_eth_windows.py --fetch
                                                         refresh the sidecars from chain
Output: results/eth_windows_derived.csv
        (--fetch also writes data/eth_multisig_{submissions,executions}.csv)
"""
import csv, json, os, sys, time, urllib.parse, urllib.request

MULTISIG = "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828"
TOPIC_SUBMISSION = "0xc0ba8fe4b176c1714197d43b9cc6bcf797a4a7461c5fe8d0ef6e184ae7601e51"
TOPIC_EXECUTION = "0x33e13ecb54c3076d8e8bb8c2881800a4d972b792045ffae98fdf46df365fed75"
START = 4600000
API = "https://api.etherscan.io/v2/api?chainid=1"

def api(params, key, retries=6):
    url = f"{API}&" + urllib.parse.urlencode({**params, "apikey": key})
    for i in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=40) as r:
                d = json.loads(r.read())
            if isinstance(d.get("result"), str) and "rate" in d["result"].lower():
                time.sleep(1 + i); continue
            return d
        except Exception:
            time.sleep(2 + 2 * i)
    return {}

def fetch(topic, key, tip, out_path):
    """Page getLogs, resuming from the last block SEEN and deduplicating on
    (tx_hash, log_index).

    Etherscan caps a response at 1000 logs. Resuming from `last_block + 1` drops the
    remainder of a block that straddles the page boundary, which is how the sidecars this
    writes came to be 16 Submission and 8 Execution rows short of the census. Resume from
    the boundary block itself and let the dedupe key absorb the overlap.
    """
    rows, frm, seen = [], START, set()
    while frm <= tip:
        d = api({"module": "logs", "action": "getLogs", "address": MULTISIG,
                 "topic0": topic, "fromBlock": frm, "toBlock": tip,
                 "page": 1, "offset": 1000}, key)
        res = d.get("result")
        if not isinstance(res, list):
            print(f"  stop at {frm}: {d.get('message')} {res}", flush=True); break
        for lg in res:
            li = lg.get("logIndex") or "0x0"      # Etherscan returns "0x" for index 0
            li = int(li, 16) if li not in ("0x", "") else 0
            k = (lg["transactionHash"].lower(), li)
            if k in seen:
                continue
            seen.add(k)
            rows.append({"tx_id": int(lg["topics"][1], 16),
                         "block": int(lg["blockNumber"], 16),
                         "ts": int(lg["timeStamp"], 16),
                         "tx_hash": lg["transactionHash"],
                         "log_index": li})
        if len(res) < 1000:
            break
        last = int(res[-1]["blockNumber"], 16)
        frm = last if last > frm else last + 1
        time.sleep(0.25)
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["tx_id", "block", "ts", "tx_hash", "log_index"])
        w.writeheader(); w.writerows(rows)
    print(f"{out_path}: {len(rows)} events", flush=True)
    return rows

CENSUS = "data/eth_multisig_events.csv"

def load_census():
    """Submission and Execution events from the census, ordered by (block, log_index).

    The census is the independent first-party collection written by
    `scripts/approval_model.py --stage fetch`; it persists `log_index` and carries every
    proposal event type, so it is both complete and orderable. Ordering is on
    (block, log_index) and never on `ts`: a submission and its own first confirmation share
    a timestamp by construction, because `submitTransaction` confirms in the same
    transaction.
    """
    with open(CENSUS) as f:
        rows = [r for r in csv.DictReader(f)
                if r["event"] in ("Submission", "Execution")]
    for r in rows:
        # OwnerAddition, RequirementChange and friends carry no transactionId; they are
        # filtered above rather than coerced.
        r["tx_id"] = int(r["tx_id"]); r["block"] = int(r["block"]); r["ts"] = int(r["ts"])
        r["log_index"] = int(r["log_index"])
    rows.sort(key=lambda r: (r["block"], r["log_index"]))
    return ([r for r in rows if r["event"] == "Submission"],
            [r for r in rows if r["event"] == "Execution"])

def main():
    do_fetch = "--fetch" in sys.argv
    os.makedirs("data", exist_ok=True); os.makedirs("results", exist_ok=True)
    if do_fetch:
        key = os.environ.get("ETHERSCAN_API_KEY")
        if not key:
            sys.exit("Set ETHERSCAN_API_KEY for --fetch")
        tip = int(api({"module": "proxy", "action": "eth_blockNumber"}, key).get("result", "0x0"), 16)
        if not tip:
            sys.exit("cannot resolve chain tip")
        print(f"tip {tip}", flush=True)
        fetch(TOPIC_SUBMISSION, key, tip, "data/eth_multisig_submissions.csv")
        fetch(TOPIC_EXECUTION, key, tip, "data/eth_multisig_executions.csv")
    if not os.path.exists(CENSUS):
        sys.exit(f"missing {CENSUS} (run scripts/approval_model.py --stage fetch)")
    subs, exes = load_census()

    sub_by_id = {}
    for s in subs:  # first submission per proposal id, in chain order
        sub_by_id.setdefault(s["tx_id"], s)
    exe_by_hash = {e["tx_hash"].lower(): e for e in exes}

    if not os.path.exists("data/eth_added.csv"):
        sys.exit("run scripts/fetch_eth_events.py first (need data/eth_added.csv)")
    with open("data/eth_added.csv") as f:
        added = list(csv.DictReader(f))

    out, unmatched_exec, unmatched_sub = [], 0, 0
    for a in added:
        h = (a.get("tx_hash") or "").lower()
        e = exe_by_hash.get(h)
        if not e:
            unmatched_exec += 1; continue
        s = sub_by_id.get(e["tx_id"])
        if not s:
            unmatched_sub += 1; continue
        out.append({"address": a["address"], "tx_id": e["tx_id"],
                    "submit_ts": s["ts"], "submit_block": s["block"],
                    "exec_ts": e["ts"], "exec_block": e["block"],
                    "window_s": e["ts"] - s["ts"],
                    "same_block": int(e["block"] == s["block"]),
                    "same_tx": int(e["tx_hash"].lower() == s["tx_hash"].lower())})
    with open("results/eth_windows_derived.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader(); w.writerows(out)

    ws = sorted(r["window_s"] for r in out)
    def pct(p):
        return ws[min(len(ws) - 1, int(p * len(ws)))]
    print(f"\nmatched {len(out)} of {len(added)} AddedBlackList events "
          f"(no execution log {unmatched_exec}, no submission {unmatched_sub})")
    print(f"window: median {pct(.5)} s ({pct(.5)/3600:.2f} h) | p25 {pct(.25)} | p75 {pct(.75)} "
          f"| p90 {pct(.9)/3600:.1f} h | p99 {pct(.99)/86400:.1f} d | max {max(ws)/86400:.1f} d")
    same_block = sum(r["same_block"] for r in out) / len(out)
    same_tx = sum(r["same_tx"] for r in out) / len(out)
    print(f"same-block share {same_block:.1%} | submission and execution in one tx {same_tx:.1%}")
    print(f"under 1 min {sum(1 for w in ws if w < 60)/len(ws):.1%} | "
          f"over 1 h {sum(1 for w in ws if w > 3600)/len(ws):.1%} | "
          f"over 24 h {sum(1 for w in ws if w > 86400)/len(ws):.1%}")

if __name__ == "__main__":
    main()

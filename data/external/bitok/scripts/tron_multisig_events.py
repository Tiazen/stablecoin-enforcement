"""Pull all Tron USDT multisig events for May 2024 -> May 2026 via TronGrid /v1/contracts/{addr}/events.

The endpoint returns events in event-time order with cursor pagination via 'fingerprint'.
Events emitted by Gnosis-classic-style multisig: Submission, Confirmation, Execution, Revocation.
"""
import csv, time, sys
from pathlib import Path
import requests
sys.path.insert(0, str(Path(__file__).parent))
from _chains import TG_BASE, TG_HEADERS, MS_TRON_B58, TS_START, TS_END

ROOT = Path(__file__).resolve().parent.parent

EVENT_NAMES = ["Submission", "Confirmation", "Execution", "ExecutionFailure", "Revocation"]

rows = []
for ev in EVENT_NAMES:
    print(f"\n== {ev} ==")
    fp = None
    page = 0
    while True:
        params = {
            "limit":         200,
            "min_block_timestamp": TS_START * 1000,
            "max_block_timestamp": TS_END   * 1000,
            "order_by":      "block_timestamp,asc",
            "event_name":    ev,
        }
        if fp:
            params["fingerprint"] = fp
        r = requests.get(f"{TG_BASE}/v1/contracts/{MS_TRON_B58}/events",
                         params=params, headers=TG_HEADERS, timeout=60)
        j = r.json()
        data = j.get("data") or []
        for d in data:
            res = d.get("result", {})
            rows.append({
                "event":         ev,
                "transactionId": int(res.get("transactionId", 0)),
                "signer":        res.get("sender", ""),
                "blockNumber":   d.get("block_number"),
                "timestamp":     d.get("block_timestamp")//1000,
                "txHash":        d.get("transaction_id"),
                "logIndex":      d.get("event_index", 0),
            })
        page += 1
        meta = j.get("meta", {})
        fp = meta.get("fingerprint")
        if page % 10 == 0 or not fp:
            print(f"  page {page}, total so far for {ev}: {sum(1 for r in rows if r['event']==ev)}")
        if not fp or len(data) == 0:
            break
        time.sleep(0.05)

rows.sort(key=lambda r: (r["blockNumber"], r["logIndex"]))
out = ROOT / "data/tron_multisig_events.csv"
with out.open("w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader(); w.writerows(rows)
print(f"\nsaved -> {out}  ({len(rows)} rows)")

import json
unique_ids = sorted({r["transactionId"] for r in rows})
(ROOT / "data/tron_multisig_tx_ids.json").write_text(json.dumps(unique_ids))
print(f"unique tx ids: {len(unique_ids)}")

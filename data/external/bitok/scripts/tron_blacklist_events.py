"""Pull AddedBlackList / RemovedBlackList / DestroyedBlackFunds events on USDT-Tron via TronGrid.

Note: TronGrid returns Tron addresses inside event `result` as 0x-prefixed 20-byte hex.
We convert them to base58check (T-prefixed, 34 chars) to match indexer + the rest of our data.
"""
import csv, time, sys, hashlib
from pathlib import Path
import requests
import base58
sys.path.insert(0, str(Path(__file__).parent))
from _chains import TG_BASE, TG_HEADERS, USDT_TRON_B58, TS_START, TS_END

ROOT = Path(__file__).resolve().parent.parent

EVENTS = ["AddedBlackList", "RemovedBlackList", "DestroyedBlackFunds"]
ADDR_FIELD = {
    "AddedBlackList":     ("_user",),
    "RemovedBlackList":   ("_user",),
    "DestroyedBlackFunds":("_blackListedUser",),
}

def hex_to_b58(h):
    if not h: return ""
    h = h.lower().replace("0x","")
    if len(h) == 40: h = "41" + h
    raw = bytes.fromhex(h)
    chk = hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4]
    return base58.b58encode(raw+chk).decode()

rows = []
for ev in EVENTS:
    print(f"\n== {ev} ==")
    fp = None
    page = 0
    fields = ADDR_FIELD[ev]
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
        r = requests.get(f"{TG_BASE}/v1/contracts/{USDT_TRON_B58}/events",
                         params=params, headers=TG_HEADERS, timeout=60)
        j = r.json()
        data = j.get("data") or []
        for d in data:
            res = d.get("result", {})
            addr_hex = None
            for f in fields:
                if res.get(f):
                    addr_hex = res[f]; break
            row = {
                "event":         ev,
                "address":       hex_to_b58(addr_hex) if addr_hex else "",
                "address_hex":   (addr_hex or "").lower(),
                "amount_usdt":   "",
                "blockNumber":   d.get("block_number"),
                "timestamp":     d.get("block_timestamp")//1000,
                "txHash":        d.get("transaction_id"),
                "logIndex":      d.get("event_index", 0),
            }
            if ev == "DestroyedBlackFunds":
                amount = int(res.get("_balance") or res.get("balance") or 0)
                row["amount_usdt"] = amount/10**6
            rows.append(row)
        page += 1
        meta = j.get("meta", {})
        fp = meta.get("fingerprint")
        if page % 10 == 0 or not fp:
            print(f"  page {page}, total so far for {ev}: {sum(1 for r in rows if r['event']==ev)}")
        if not fp or len(data) == 0:
            break
        time.sleep(0.05)

rows.sort(key=lambda r: (r["blockNumber"], r["logIndex"]))
out = ROOT / "data/tron_blacklist_events.csv"
with out.open("w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader(); w.writerows(rows)
print(f"\nsaved -> {out}  ({len(rows)} rows)")

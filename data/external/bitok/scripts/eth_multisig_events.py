"""Pull all ETH USDT multisig (0xC6CDe...) events for May 2024 -> May 2026.

Outputs:
  data/eth_multisig_events.csv   (one row per event, with timestamp, tx hash, signer, txId)
"""
import csv, time, json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent))
from _chains import (jrpc, jrpc_batch, get_logs_safe, NN_ETH, NN_HEADERS, MS_ETH, TOPIC,
                     TS_START, TS_END, eth_block_for_ts)
from web3 import Web3

ROOT = Path(__file__).resolve().parent.parent

print("> resolving block range")
b0 = eth_block_for_ts(TS_START)
b1 = eth_block_for_ts(TS_END)
print(f"  blocks {b0}..{b1}  span={b1-b0}")

CHUNK = 200_000  # NowNodes 60s soft cap; multisig filter is fast but be safe
TARGET_TOPICS = [TOPIC[k] for k in ("Submission","Confirmation","Execution","ExecutionFailure","Revocation")]
TOPIC_TO_NAME = {v: k for k, v in TOPIC.items()}

all_logs = []
b = b0
while b <= b1:
    end_b = min(b + CHUNK - 1, b1)
    t = time.time()
    logs = get_logs_safe(NN_ETH, NN_HEADERS, {
        "fromBlock": hex(b),
        "toBlock":   hex(end_b),
        "address":   MS_ETH,
        "topics":    [TARGET_TOPICS],
    }, chunk=CHUNK, timeout=60)
    print(f"  {b}..{end_b}: {len(logs)} logs ({time.time()-t:.1f}s)")
    all_logs.extend(logs)
    b = end_b + 1
print(f"total events: {len(all_logs)}")

# Block timestamps
unique_blocks = sorted({l["blockNumber"] for l in all_logs}, key=lambda h: int(h, 16))
print(f"fetching timestamps for {len(unique_blocks)} unique blocks (batched)")
calls = [("eth_getBlockByNumber", [bh, False]) for bh in unique_blocks]
results = jrpc_batch(NN_ETH, calls, NN_HEADERS, batch=200)
ts_cache = {bh: int(r["timestamp"], 16) for bh, r in zip(unique_blocks, results)}

rows = []
for l in all_logs:
    topic = l["topics"][0]
    name = TOPIC_TO_NAME[topic]
    if name in ("Submission", "Execution", "ExecutionFailure"):
        tx_id  = int(l["topics"][1], 16)
        signer = ""
    else:
        signer = Web3.to_checksum_address("0x" + l["topics"][1][-40:])
        tx_id  = int(l["topics"][2], 16)
    rows.append({
        "event":         name,
        "transactionId": tx_id,
        "signer":        signer,
        "blockNumber":   int(l["blockNumber"], 16),
        "timestamp":     ts_cache[l["blockNumber"]],
        "txHash":        l["transactionHash"],
        "logIndex":      int(l["logIndex"], 16),
    })

rows.sort(key=lambda r: (r["blockNumber"], r["logIndex"]))
out = ROOT / "data/eth_multisig_events.csv"
with out.open("w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader(); w.writerows(rows)
print(f"saved -> {out}  ({len(rows)} rows)")

unique_ids = sorted({r["transactionId"] for r in rows})
(ROOT / "data/eth_multisig_tx_ids.json").write_text(json.dumps(unique_ids))
print(f"unique tx ids: {len(unique_ids)}")

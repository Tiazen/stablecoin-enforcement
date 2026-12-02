"""Pull AddedBlackList / RemovedBlackList / DestroyedBlackFunds from USDT-ETH for May 2024 -> May 2026."""
import csv, time, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from _chains import (jrpc, jrpc_batch, get_logs_safe, NN_ETH, NN_HEADERS, QN_ETH, USDT_ETH, TOPIC,
                     TS_START, TS_END, eth_block_for_ts)
from web3 import Web3

ROOT = Path(__file__).resolve().parent.parent

print("> resolving block range")
b0 = eth_block_for_ts(TS_START)
b1 = eth_block_for_ts(TS_END)
print(f"  blocks {b0}..{b1}")

CHUNK = 9_999  # QuickNode limit is 10000
TARGET = [TOPIC[k] for k in ("AddedBlackList", "RemovedBlackList", "DestroyedBlackFunds")]
NAME = {TOPIC[k]: k for k in ("AddedBlackList", "RemovedBlackList", "DestroyedBlackFunds")}

all_logs = []
b = b0
chunks_total = (b1-b0+CHUNK)//CHUNK
ck = 0
while b <= b1:
    end_b = min(b + CHUNK - 1, b1)
    t = time.time()
    logs = jrpc(QN_ETH, "eth_getLogs", [{
        "fromBlock": hex(b),
        "toBlock":   hex(end_b),
        "address":   USDT_ETH,
        "topics":    [TARGET],
    }], timeout=30)
    all_logs.extend(logs)
    ck += 1
    if ck % 25 == 0:
        print(f"  chunk {ck}/{chunks_total}, total logs so far: {len(all_logs)}")
    b = end_b + 1
print(f"total logs: {len(all_logs)}")

# Block timestamps
unique_blocks = sorted({l["blockNumber"] for l in all_logs}, key=lambda h: int(h, 16))
print(f"timestamps for {len(unique_blocks)} blocks (batched)")
calls = [("eth_getBlockByNumber", [bh, False]) for bh in unique_blocks]
results = jrpc_batch(NN_ETH, calls, NN_HEADERS, batch=200)
ts = {bh: int(r["timestamp"], 16) for bh, r in zip(unique_blocks, results)}

rows = []
for l in all_logs:
    name = NAME[l["topics"][0]]
    # AddedBlackList(address) and RemovedBlackList(address): address is in data (32-byte word)
    # DestroyedBlackFunds(address, uint256): address + amount in data
    data = l["data"][2:] if l["data"].startswith("0x") else l["data"]
    addr = Web3.to_checksum_address("0x" + data[24:64])
    amount = int(data[64:128], 16) if name == "DestroyedBlackFunds" else None
    rows.append({
        "event":       name,
        "address":     addr,
        "amount_usdt": (amount/10**6) if amount is not None else "",
        "blockNumber": int(l["blockNumber"], 16),
        "timestamp":   ts[l["blockNumber"]],
        "txHash":      l["transactionHash"],
        "logIndex":    int(l["logIndex"], 16),
    })

rows.sort(key=lambda r: (r["blockNumber"], r["logIndex"]))
out = ROOT / "data/eth_blacklist_events.csv"
with out.open("w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader(); w.writerows(rows)
print(f"saved -> {out}  ({len(rows)} rows)")

"""Within-block transaction order for Tron blocks with several relevant transactions."""
from __future__ import annotations

from collections import defaultdict

from loguru import logger
from tqdm import tqdm

from ..config import RAW, TRON_CUTOFF_TS
from ..io import get_json, read_json, write_json
from .tron import DELAY, GRID, LIFECYCLE_EVENTS

OUT = RAW / "tron" / "block_tx_order.json.gz"


def main() -> None:
    d = RAW / "tron"
    rows = list(read_json(d / "wallet_events.json.gz"))
    for name in LIFECYCLE_EVENTS:
        rows += read_json(d / f"usdt_{name}.json.gz")
    blocks = defaultdict(set)
    for r in rows:
        if int(r["block_timestamp"]) // 1000 <= TRON_CUTOFF_TS:
            blocks[int(r["block_number"])].add(r["transaction_id"])
    need = sorted(b for b, txs in blocks.items() if len(txs) > 1)
    pos = read_json(OUT) if OUT.exists() else {}
    done_blocks = set(pos.pop("__blocks__", []))
    logger.info(f"{len(need)} blocks need ordering, {len(done_blocks)} cached")
    for i, b in enumerate(tqdm([b for b in need if b not in done_blocks])):
        blk = get_json(f"{GRID}/wallet/getblockbynum", method="POST", body={"num": b}, delay=DELAY)
        for n, tx in enumerate(blk.get("transactions", [])):
            if tx["txID"] in blocks[b]:
                pos[tx["txID"]] = n
        done_blocks.add(b)
        if i % 200 == 0:
            write_json(OUT, {**pos, "__blocks__": sorted(done_blocks)})
    write_json(OUT, {**pos, "__blocks__": sorted(done_blocks)})


if __name__ == "__main__":
    main()

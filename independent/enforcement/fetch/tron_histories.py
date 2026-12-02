"""Compact extract of the per-address Tron transfer export."""
from __future__ import annotations

import ijson
from loguru import logger

from ..config import RAW, ROOT, TRON_USDT_B58
from ..io import sha256_file, write_json
from .tron import b58_to_hex

SRC = ROOT / "results" / "tron" / "banned_addresses_transfers.json"
OUT = RAW / "tron" / "export_histories.json.gz"


def main() -> None:
    out = {}
    n = 0
    with open(SRC, "rb") as fh:
        for addr, rows in ijson.kvitems(fh, "", use_float=True):
            keep = []
            for t in rows:
                if t.get("contract_address") != TRON_USDT_B58 or t.get("event_type") != "Transfer":
                    continue
                if (t.get("finalResult") or t.get("contractRet")) != "SUCCESS" or t.get("revert"):
                    continue
                keep.append([int(t["block_ts"]) // 1000, int(t["block"]), b58_to_hex(t["from_address"]),
                             b58_to_hex(t["to_address"]), str(t["quant"]), t["transaction_id"]])
            keep.sort()
            out[addr.lower()] = {"n_rows": len(rows), "rows": keep}
            n += len(keep)
            if len(out) % 500 == 0:
                logger.info(f"{len(out)} addresses, {n} rows")
    write_json(OUT, {"source": SRC.name, "source_sha256": sha256_file(SRC), "addresses": out})
    logger.info(f"done: {len(out)} addresses, {n} rows -> {OUT}")


if __name__ == "__main__":
    main()

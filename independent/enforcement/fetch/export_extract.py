"""Compact extract of the per-address Ethereum transfer export."""
from __future__ import annotations

import json

from loguru import logger

from ..config import RAW, ROOT
from ..io import sha256_file, write_json

SRC = ROOT / "results" / "eth" / "transfers_of_banned_addresses.json"
OUT = RAW / "eth" / "export_extract.json.gz"


def main() -> None:
    data = json.loads(SRC.read_text(encoding="utf-8"))
    ext = {a.lower(): {"n_rows": len(rows),
                       "rows": [[int(t["blockNumber"]), int(t["timeStamp"]), t["from"].lower(),
                                 t["to"].lower(), t["value"]] for t in rows]}
           for a, rows in data.items()}
    write_json(OUT, {"source": SRC.name, "source_sha256": sha256_file(SRC), "addresses": ext})
    logger.info(f"{len(ext)} addresses -> {OUT} ({OUT.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()

"""Blacklist lifecycle events in ledger order."""
from __future__ import annotations

from functools import lru_cache

from ..config import ETH_CUTOFF_BLOCK, RAW, TRON_CUTOFF_TS
from ..io import read_json

KIND = {"AddedBlackList": "freeze", "RemovedBlackList": "release", "DestroyedBlackFunds": "destroy"}


def _hx(v) -> int:
    v = (v or "0x").removeprefix("0x")
    return int(v, 16) if v else 0


def _tron_hex(a: str) -> str:
    a = a.lower().removeprefix("0x")
    return "0x" + (a[2:] if len(a) == 42 and a.startswith("41") else a)


@lru_cache(maxsize=2)
def lifecycle(chain: str) -> list[dict]:
    out = []
    d = RAW / chain
    if chain == "eth":
        for name, kind in KIND.items():
            for lg in read_json(d / f"usdt_{name}.json.gz"):
                blk = _hx(lg["blockNumber"])
                if blk > ETH_CUTOFF_BLOCK:
                    continue
                data = lg["data"].removeprefix("0x")
                rec = {"chain": chain, "address": "0x" + data[24:64].lower(), "kind": kind,
                       "ts": _hx(lg["timeStamp"]), "block": blk,
                       "order": blk * 1_000_000 + _hx(lg["logIndex"]),
                       "tx": lg["transactionHash"].lower(), "amount": None}
                if kind == "destroy":
                    rec["amount"] = int(data[64:128], 16)
                out.append(rec)
    else:
        op = d / "block_tx_order.json.gz"
        pos = read_json(op) if op.exists() else {}
        for name, kind in KIND.items():
            for r in read_json(d / f"usdt_{name}.json.gz"):
                ts = int(r["block_timestamp"]) // 1000
                if ts > TRON_CUTOFF_TS:
                    continue
                res = r["result"]
                addr = res.get("_user") or res.get("_blackListedUser") or res.get("0")
                blk = int(r["block_number"])
                rec = {"chain": chain, "address": _tron_hex(addr), "kind": kind, "ts": ts,
                       "block": blk,
                       "order": blk * 100_000 + pos.get(r["transaction_id"], 0) * 100 + int(r["event_index"]),
                       "tx": r["transaction_id"], "amount": None}
                if kind == "destroy":
                    rec["amount"] = int(res.get("_balance") or res.get("1"))
                out.append(rec)
    out.sort(key=lambda e: e["order"])
    return out

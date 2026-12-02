"""Etherscan V2 client bounded by an explicit end block."""
from __future__ import annotations

import os
import time

from ..config import ETH_CHAINID, load_env
from ..io import get_json

API = "https://api.etherscan.io/v2/api"


def hx(v) -> int:
    """Etherscan hex quantity; it renders zero as '0x'."""
    v = (v or "0x").removeprefix("0x")
    return int(v, 16) if v else 0

PAGE = 1000
DELAY = 0.22


def _key() -> str:
    load_env()
    key = os.environ.get("ETHSCAN_API_KEY")
    if not key:
        raise SystemExit("ETHSCAN_API_KEY missing (set it in .env)")
    return key


def call(params: dict, chainid: int = ETH_CHAINID) -> dict:
    p = {"chainid": chainid, "apikey": _key(), **params}
    for attempt in range(8):
        data = get_json(API, params=p)
        res = data.get("result")
        if "jsonrpc" in data and "error" not in data and not isinstance(res, str):
            time.sleep(DELAY)
            return data
        if data.get("status") == "1" or res == [] or (isinstance(res, str) and "No " in res and "found" in res):
            time.sleep(DELAY)
            return data
        if isinstance(res, str) and ("rate limit" in res.lower() or "Max calls" in res or "timeout" in res.lower()):
            time.sleep(1 + attempt)
            continue
        if data.get("message") == "No transactions found" or data.get("message") == "No records found":
            time.sleep(DELAY)
            return {"status": "1", "result": []}
        raise RuntimeError(f"Etherscan error {params}: {data}")
    raise RuntimeError(f"Etherscan rate-limited too long: {params}")


def get_logs(address: str, to_block: int, *, topic0: str | None = None,
             from_block: int = 0, chainid: int = ETH_CHAINID) -> list[dict]:
    """All logs of one address in [from_block, to_block], deduplicated."""
    out: dict[tuple, dict] = {}
    cur = from_block
    while cur <= to_block:
        params = {"module": "logs", "action": "getLogs", "address": address,
                  "fromBlock": cur, "toBlock": to_block, "page": 1, "offset": PAGE}
        if topic0:
            params["topic0"] = topic0
        res = call(params, chainid)["result"] or []
        for lg in res:
            out[(lg["transactionHash"], hx(lg["logIndex"]))] = lg
        if len(res) < PAGE:
            break
        last = hx(res[-1]["blockNumber"])
        if last == cur:
            raise RuntimeError(f"more than {PAGE} logs in block {cur}; narrow by topic")
        cur = last
    logs = list(out.values())
    logs.sort(key=lambda lg: (hx(lg["blockNumber"]), hx(lg["logIndex"])))
    return logs


def account_list(action: str, address: str, to_block: int, *, from_block: int = 0,
                 extra: dict | None = None, chainid: int = ETH_CHAINID) -> list[dict]:
    """Txlist / txlistinternal / tokentx for one address, paged by block."""
    out: dict[tuple, dict] = {}
    cur = from_block
    while cur <= to_block:
        params = {"module": "account", "action": action, "address": address,
                  "startblock": cur, "endblock": to_block, "page": 1,
                  "offset": PAGE, "sort": "asc", **(extra or {})}
        res = call(params, chainid)["result"] or []
        for row in res:
            key = (row.get("hash"), row.get("logIndex") or row.get("traceId") or row.get("transactionIndex"),
                   row.get("from"), row.get("to"), row.get("value"))
            out[key] = row
        if len(res) < PAGE:
            break
        last = int(res[-1]["blockNumber"])
        if last == cur:
            raise RuntimeError(f"{PAGE} rows in single block {cur} for {address}")
        cur = last
    rows = list(out.values())
    rows.sort(key=lambda r: (int(r["blockNumber"]), int(r.get("transactionIndex") or 0), int(r.get("logIndex") or 0)))
    return rows


def block_timestamp(block: int) -> int:
    data = call({"module": "proxy", "action": "eth_getBlockByNumber", "tag": hex(block), "boolean": "false"})
    return int(data["result"]["timestamp"], 16)

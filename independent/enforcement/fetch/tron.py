"""Tron owner-wallet events, wallet transactions and USDT lifecycle events."""
from __future__ import annotations

import hashlib

import base58
from loguru import logger

from ..config import RAW, TRON_CUTOFF_TS, TRON_USDT_B58, TRON_WALLET_B58
from ..io import get_json, write_json

GRID = "https://api.trongrid.io"
SCAN = "https://apilist.tronscanapi.com/api"
OUT = RAW / "tron"
DELAY = 0.35
LIFECYCLE_EVENTS = ("AddedBlackList", "RemovedBlackList", "DestroyedBlackFunds")


def hex_to_b58(h: str) -> str:
    h = h.lower().removeprefix("0x")
    if len(h) == 40:
        h = "41" + h
    raw = bytes.fromhex(h)
    chk = hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4]
    return base58.b58encode(raw + chk).decode()


def b58_to_hex(a: str) -> str:
    """Base58 -> 0x-prefixed 20-byte hex (lowercase, no 41 prefix)."""
    return "0x" + base58.b58decode(a)[1:-4].hex()


def _sweep(url: str, params: dict, ts_key: str, id_key, end_ms: int) -> list[dict]:
    """Page a TronGrid list endpoint ascending by time, restarting each window at the last timestamp seen (fingerprints stop after deep pages)."""
    out: dict = {}
    start = 0
    while True:
        p = {**params, "limit": 200, "order_by": f"{ts_key},asc",
             "min_" + ts_key: start, "max_" + ts_key: end_ms}
        fp = None
        pages = 0
        last_ts = start
        while True:
            if fp:
                p["fingerprint"] = fp
            data = get_json(url, params=p, delay=DELAY)
            rows = data.get("data") or []
            for r in rows:
                out[id_key(r)] = r
                last_ts = max(last_ts, int(r[ts_key]))
            fp = (data.get("meta") or {}).get("fingerprint")
            pages += 1
            if not fp or not rows or pages >= 40:
                break
        if not fp or not rows:
            break
        if last_ts == start:
            raise RuntimeError(f"stuck at {start} on {url}")
        start = last_ts
    rows = list(out.values())
    rows.sort(key=lambda r: (int(r[ts_key]), r.get("event_index", 0)))
    return rows


def contract_events(addr: str, end_ms: int, event_name: str | None = None) -> list[dict]:
    params = {"only_confirmed": "true"}
    if event_name:
        params["event_name"] = event_name
    return _sweep(f"{GRID}/v1/contracts/{addr}/events", params, "block_timestamp",
                  lambda r: (r["transaction_id"], r["event_index"]), end_ms)


def account_txs(addr: str, end_ms: int) -> list[dict]:
    params = {"only_confirmed": "true", "only_to": "true"}
    return _sweep(f"{GRID}/v1/accounts/{addr}/transactions", params, "block_timestamp",
                  lambda r: r["txID"], end_ms)


def creation_tx(addr: str) -> dict:
    info = get_json(f"{SCAN}/contract", params={"contract": addr}, delay=DELAY)
    d = (info.get("data") or [{}])[0]
    txid = (d.get("creator") or {}).get("txHash")
    if not txid:
        raise RuntimeError(f"no creation tx for {addr}: {info}")
    tx = get_json(f"{GRID}/wallet/gettransactionbyid", method="POST", body={"value": txid}, delay=DELAY)
    info = get_json(f"{GRID}/wallet/gettransactioninfobyid", method="POST", body={"value": txid}, delay=DELAY)
    return {"txID": txid, "tx": tx, "info": info}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    end_ms = TRON_CUTOFF_TS * 1000

    logger.info("wallet creation")
    write_json(OUT / "wallet_creation.json", creation_tx(TRON_WALLET_B58))

    logger.info("wallet events")
    ev = contract_events(TRON_WALLET_B58, end_ms)
    write_json(OUT / "wallet_events.json.gz", ev)
    logger.info(f"  {len(ev)}")

    logger.info("wallet transactions")
    txs = account_txs(TRON_WALLET_B58, end_ms)
    write_json(OUT / "wallet_txs.json.gz", txs)
    logger.info(f"  {len(txs)}")

    for name in LIFECYCLE_EVENTS:
        logger.info(f"USDT {name}")
        lg = contract_events(TRON_USDT_B58, end_ms, name)
        write_json(OUT / f"usdt_{name}.json.gz", lg)
        logger.info(f"  {len(lg)}")

    write_json(OUT / "fetch_meta.json", {"cutoff_ts": TRON_CUTOFF_TS})


if __name__ == "__main__":
    main()

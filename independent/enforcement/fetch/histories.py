"""USDT transfer histories of frozen addresses and sampled donors."""
from __future__ import annotations

import hashlib
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from loguru import logger
from tqdm import tqdm
from web3 import Web3

from ..config import ETH_CUTOFF_BLOCK, ETH_USDT, MATCH_SEED, RAW, TRON_CUTOFF_TS, TRON_USDT_B58
from ..io import get_json, read_json, write_json
from . import etherscan as es
from .tron import DELAY, GRID, b58_to_hex, hex_to_b58

TRANSFER = "0x" + Web3.keccak(text="Transfer(address,address,uint256)").hex().removeprefix("0x")
MAX_ROWS = 5000
DONORS_PER_CHAIN = 1500
ETH_OUT = RAW / "eth" / "histories.json.gz"
DONOR_OUT = {"eth": RAW / "eth" / "donor_histories.json.gz", "tron": RAW / "tron" / "donor_histories.json.gz"}


def eth_history(addr: str) -> dict:
    """Sender- and receiver-filtered Transfer logs, paged by block (Etherscan returns at most 1,000 logs per call and has no cursor)."""
    pad = "0x" + "0" * 24 + addr[2:]
    rows, complete = [], True
    for pos in ("topic1", "topic2"):
        cur, n = 0, 0
        while True:
            res = es.call({"module": "logs", "action": "getLogs", "address": ETH_USDT,
                           "fromBlock": cur, "toBlock": ETH_CUTOFF_BLOCK, "topic0": TRANSFER,
                           pos: pad, "topic0_" + pos[-1] + "_opr": "and", "page": 1,
                           "offset": 1000})["result"] or []
            for lg in res:
                rows.append([es.hx(lg["timeStamp"]), es.hx(lg["blockNumber"]),
                             "0x" + lg["topics"][1][-40:], "0x" + lg["topics"][2][-40:],
                             str(int(lg["data"], 16)), lg["transactionHash"], es.hx(lg["logIndex"])])
            n += len(res)
            if len(res) < 1000:
                break
            last = es.hx(res[-1]["blockNumber"])
            if n >= MAX_ROWS or last == cur:
                complete = False
                break
            cur = last
    uniq = {(r[5], r[6]): r for r in rows}
    return {"complete": complete, "rows": sorted(uniq.values())}


def tron_history(addr_hex: str) -> dict:
    b58 = hex_to_b58(addr_hex)
    url = f"{GRID}/v1/accounts/{b58}/transactions/trc20"
    rows, fp, complete = [], None, True
    while True:
        p = {"limit": 200, "contract_address": TRON_USDT_B58, "only_confirmed": "true",
             "order_by": "block_timestamp,asc", "max_timestamp": TRON_CUTOFF_TS * 1000}
        if fp:
            p["fingerprint"] = fp
        d = get_json(url, params=p, delay=DELAY)
        for t in d.get("data") or []:
            if t.get("type") != "Transfer":
                continue
            rows.append([int(t["block_timestamp"]) // 1000, 0, b58_to_hex(t["from"]), b58_to_hex(t["to"]),
                         str(t["value"]), t["transaction_id"]])
        fp = (d.get("meta") or {}).get("fingerprint")
        if not fp or not d.get("data"):
            break
        if len(rows) >= MAX_ROWS:
            complete = False
            break
    return {"complete": complete, "rows": sorted(rows)}


def frozen_eth() -> None:
    from ..build.lifecycle import lifecycle
    addrs = sorted({e["address"] for e in lifecycle("eth") if e["kind"] == "freeze"})
    cache = read_json(ETH_OUT) if ETH_OUT.exists() else {}
    _parallel([a for a in addrs if a not in cache], eth_history, cache, ETH_OUT, workers=3)


def _parallel(todo, fn, cache, out, workers, rounds=3):
    """Fetch each address once; failed addresses are retried in later rounds."""
    for rnd in range(rounds):
        failed = []
        with ThreadPoolExecutor(workers) as ex:
            futs = {ex.submit(fn, a): a for a in todo}
            for i, f in enumerate(tqdm(as_completed(futs), total=len(futs))):
                try:
                    cache[futs[f]] = f.result()
                except RuntimeError as e:
                    failed.append(futs[f])
                    logger.warning(f"{futs[f]}: {e}")
                if i % 200 == 0:
                    write_json(out, cache)
        write_json(out, cache)
        if not failed:
            return
        logger.warning(f"round {rnd + 1}: {len(failed)} failed, retrying after a pause")
        time.sleep(120)
        todo = failed
    raise RuntimeError(f"{len(todo)} addresses still failing; rerun to resume")


def donor_rank(a: str) -> str:
    return hashlib.sha256((MATCH_SEED + a).encode()).hexdigest()


def donors(chain: str) -> None:
    from ..analysis.placebo import load_histories
    hist, frozen = load_histories(chain, donors=False)
    pool = set()
    for a, h in hist.items():
        for r in h["rows"]:
            pool.add(r[2] if r[3] == a else r[3])
    pool -= set(frozen)
    pool.discard("0x" + "0" * 40)
    pick = sorted(pool, key=donor_rank)[:DONORS_PER_CHAIN]
    out = DONOR_OUT[chain]
    cache = read_json(out) if out.exists() else {}
    fn = eth_history if chain == "eth" else tron_history
    logger.info(f"{chain}: pool {len(pool)}, sampling {len(pick)}")
    _parallel([a for a in pick if a not in cache], fn, cache, out, workers=3 if chain == "eth" else 1)


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "eth"
    if what == "eth":
        frozen_eth()
    else:
        for ch in ("eth", "tron"):
            donors(ch)

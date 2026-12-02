"""Outgoing USDT transfers of frozen Ethereum addresses inside each proposal window."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from loguru import logger
from tqdm import tqdm
from web3 import Web3

from ..analysis.census import pairing
from ..build.replay import replay
from ..config import ETH_USDT, RAW
from ..io import read_json, write_json
from . import etherscan as es

OUT = RAW / "eth" / "window_outflows.json.gz"
TRANSFER = "0x" + Web3.keccak(text="Transfer(address,address,uint256)").hex().removeprefix("0x")
WORKERS = 3


def fetch_one(x, p):
    topic1 = "0x" + "0" * 24 + x["address"][2:]
    logs = es.call({"module": "logs", "action": "getLogs", "address": ETH_USDT,
                    "fromBlock": p.s_block, "toBlock": p.e_block, "topic0": TRANSFER,
                    "topic1": topic1, "topic0_1_opr": "and", "page": 1, "offset": 1000})["result"] or []
    if len(logs) >= 1000:
        raise RuntimeError(f"window {x['address']}:{p.pid} hit 1000 logs; split the range")
    return f'{x["address"]}:{p.pid}', {"address": x["address"], "pid": p.pid, "s_block": p.s_block,
                                        "s_ts": p.s_ts, "e_block": p.e_block, "e_ts": p.e_ts, "logs": logs}


def main() -> None:
    props = {p.pid: p for p in replay("eth")["proposals"]}
    pr = pairing("eth")["paired"]
    cache = read_json(OUT) if OUT.exists() else {}
    todo = [x for x in pr if f'{x["address"]}:{x["pid"]}' not in cache]
    logger.info(f"{len(pr)} windows, {len(cache)} cached, {len(todo)} to fetch")
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = [ex.submit(fetch_one, x, props[x["pid"]]) for x in todo]
        for i, f in enumerate(tqdm(as_completed(futs), total=len(futs))):
            k, v = f.result()
            cache[k] = v
            if i % 500 == 0:
                write_json(OUT, cache)
    write_json(OUT, cache)


if __name__ == "__main__":
    main()

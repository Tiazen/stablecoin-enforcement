"""Ethereum owner-wallet logs and transactions, and USDT lifecycle events."""
from __future__ import annotations

from loguru import logger
from web3 import Web3

from ..config import ETH_CUTOFF_BLOCK, ETH_USDT, ETH_WALLET, RAW
from ..io import write_json
from . import etherscan as es

OUT = RAW / "eth"

USDT_EVENTS = {
    "AddedBlackList": "AddedBlackList(address)",
    "RemovedBlackList": "RemovedBlackList(address)",
    "DestroyedBlackFunds": "DestroyedBlackFunds(address,uint256)",
}


def topic(sig: str) -> str:
    return "0x" + Web3.keccak(text=sig).hex().removeprefix("0x")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cut = ETH_CUTOFF_BLOCK

    logger.info("owner-wallet logs")
    logs = es.get_logs(ETH_WALLET, cut)
    write_json(OUT / "wallet_logs.json.gz", logs)
    logger.info(f"  {len(logs)} logs")

    logger.info("owner-wallet transactions")
    txs = es.account_list("txlist", ETH_WALLET, cut)
    write_json(OUT / "wallet_txs.json.gz", txs)
    logger.info(f"  {len(txs)} txs")

    for name, sig in USDT_EVENTS.items():
        logger.info(f"USDT {name}")
        lg = es.get_logs(ETH_USDT, cut, topic0=topic(sig))
        write_json(OUT / f"usdt_{name}.json.gz", lg)
        logger.info(f"  {len(lg)} logs")

    write_json(OUT / "fetch_meta.json", {"cutoff_block": cut,
                                         "cutoff_block_timestamp": es.block_timestamp(cut)})


if __name__ == "__main__":
    main()

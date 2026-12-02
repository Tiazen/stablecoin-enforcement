"""Freeze/pause logs of other Ethereum stablecoin issuers."""
from __future__ import annotations

from loguru import logger
from web3 import Web3

from ..config import ETH_CUTOFF_BLOCK, ETH_USDT, RAW, ISSUER_CUTOFF_BLOCK
from ..io import read_json, write_json
from . import etherscan as es

OUT = RAW / "issuers"
CHECK_LIMIT = 400

FREEZE_EVENTS = {
    "USDT": (ETH_USDT, ["AddedBlackList(address)"]),
    "USDC": ("0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", ["Blacklisted(address)"]),
    "EURC": ("0x1abaea1f7c830bd89acc67ec4af516284b1bc33c", ["Blacklisted(address)"]),
    "PYUSD": ("0x6c3ea9036406852006290770bedfcaba0e23a0e8", ["FreezeAddress(address)"]),
    "USDP": ("0x8e870d67f660d95d5be530380d0ec0bd388289e1", ["FreezeAddress(address)"]),
    "BUSD": ("0x4fabb145d64652a948d72533023f6e7a623c7c53", ["AddressFrozen(address)"]),
    "TUSD": ("0x0000000000085d4780b73119b644ae5ecd22b376", ["Blacklisted(address,bool)"]),
    "RLUSD": ("0x8292bb45bf1ee4d140127049757c2e0ff06317ed", ["AccountPaused(address)"]),
    "PAXG": ("0x45804880de22913dafe09f4980848ece6ecbaf78", ["FreezeAddress(address)"]),
    "FDUSD": ("0xc5f0f7b66764f6ec8c8dff7ba683102295e16409", ["Freeze(address,address)"]),
}


LEGACY_EVENTS = {d: ["AddressFrozen(address)"] for d in ("PYUSD", "USDP", "PAXG")}


def topic(sig: str) -> str:
    return "0x" + Web3.keccak(text=sig).hex().removeprefix("0x")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (addr, sigs) in FREEZE_EVENTS.items():
        path = OUT / f"{name}_freeze_logs.json.gz"
        logs = []
        for s in sigs + LEGACY_EVENTS.get(name, []):
            got = es.get_logs(addr, ETH_CUTOFF_BLOCK, topic0=topic(s))
            for lg in got:
                lg["_event"] = s
            logs += got
        write_json(path, logs)
        table = [lg for lg in logs if lg["_event"] in sigs
                 and es.hx(lg["blockNumber"]) <= ISSUER_CUTOFF_BLOCK]
        hashes = sorted({lg["transactionHash"].lower() for lg in table})
        checked = hashes if len(hashes) <= CHECK_LIMIT else hashes[-CHECK_LIMIT:]
        tpath = OUT / f"{name}_checked_txs.json.gz"
        cache = {t["hash"]: t for t in read_json(tpath)} if tpath.exists() else {}
        for h in checked:
            if h not in cache:
                cache[h] = es.call({"module": "proxy", "action": "eth_getTransactionByHash", "txhash": h})["result"]
        write_json(tpath, [cache[h] for h in checked])
        logger.info(f"{name}: {len(logs)} events, {len(hashes)} txs, {len(checked)} checked")


if __name__ == "__main__":
    main()

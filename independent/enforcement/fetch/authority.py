"""Role reads, gate logs and verified-source excerpts at a pinned block."""
from __future__ import annotations

import hashlib
import json
import os
import re

from loguru import logger
from web3 import Web3

from ..config import AUTHORITY, ETH_CUTOFF_BLOCK, ETH_USDT, ETH_WALLET, load_env
from ..io import write_json
from . import etherscan as es

ZERO = "0x" + "0" * 40

ROLE_PATHS = {
    "USDT-ETH": {"token": ETH_USDT, "path": [("owner()",)]},
    "USDC": {"token": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "path": [("blacklister()",)]},
    "EURC": {"token": "0x1abaea1f7c830bd89acc67ec4af516284b1bc33c", "path": [("blacklister()",)]},
    "PYUSD": {"token": "0x6c3ea9036406852006290770bedfcaba0e23a0e8", "role": "ASSET_PROTECTION_ROLE()"},
    "USDP": {"token": "0x8e870d67f660d95d5be530380d0ec0bd388289e1", "role": "ASSET_PROTECTION_ROLE()"},
    "BUSD": {"token": "0x4fabb145d64652a948d72533023f6e7a623c7c53", "path": [("assetProtectionRole()",)]},
    "PAXG": {"token": "0x45804880de22913dafe09f4980848ece6ecbaf78",
             "role_id": "0xe3e4f9d7569515307c0cdec302af069a93c9e33f325269bac70e6e22465a9796"},
    "TUSD": {"token": "0x0000000000085d4780b73119b644ae5ecd22b376", "path": [("owner()",), ("owner()",)]},
    "FDUSD": {"token": "0xc5f0f7b66764f6ec8c8dff7ba683102295e16409", "path": [("owner()",)]},
    "RLUSD": {"token": "0x8292bb45bf1ee4d140127049757c2e0ff06317ed", "role": "PAUSER_ROLE()"},
    "USDY": {"token": "0x96f6ef951840721adbf46ac996b59e0235cb985c", "path": [("blocklist()",), ("owner()",)]},
    "WBTC": {"token": "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599", "path": [("owner()",), ("owner()",)]},
    "GUSD": {"token": "0x056fd409e1d7a124bd7017459dfea2f387b6d5cd", "path": [("erc20Impl()",)]},
    "USDe": {"token": "0x4c9edd5852cd905f086c759e8383e09bff1e68b3", "path": [("owner()",)]},
    "DAI": {"token": "0x6b175474e89094c44da98b954eedeac495271d0f", "path": []},
}

GATE_EXEC = {
    "safe": ["ExecutionSuccess(bytes32,uint256)", "ExecutionFailure(bytes32,uint256)",
             "ExecutionSuccess(bytes32)", "ExecutionFailure(bytes32)"],
    "gnosis": ["Execution(uint256)", "ExecutionFailure(uint256)"],
    "multisign": ["DestinationCalled(address,bytes,uint256)"],
}
PRE_EXECUTION = [
    "Submission(uint256)",
    "Confirmation(address,uint256)",
    "Revocation(address,uint256)",
    "ApproveHash(bytes32,address)",
    "SignMsg(bytes32)",
    "CallScheduled(bytes32,uint256,address,uint256,bytes,bytes32,uint256)",
    "QueueTransaction(bytes32,address,uint256,string,bytes,uint256)",
]


def _topic(sig):
    return "0x" + Web3.keccak(text=sig).hex().removeprefix("0x")


class Reader:
    def __init__(self, block: int):
        load_env()
        self.w3 = Web3(Web3.HTTPProvider(f"https://eth-mainnet.g.alchemy.com/v2/{os.environ['ALCHEMY_KEY']}"))
        self.block = block

    def raw(self, addr, sig, args=b""):
        return self.w3.eth.call({"to": Web3.to_checksum_address(addr),
                                 "data": Web3.keccak(text=sig)[:4] + args}, block_identifier=self.block)

    def addr(self, a, sig):
        return "0x" + self.raw(a, sig)[-20:].hex()

    def uint(self, a, sig):
        return int.from_bytes(self.raw(a, sig)[:32], "big")

    def addr_list(self, a, sig):
        r = self.raw(a, sig)
        n = int.from_bytes(r[32:64], "big")
        return ["0x" + r[64 + 32 * i + 12: 64 + 32 * (i + 1)].hex() for i in range(n)]

    def code_size(self, a):
        return len(self.w3.eth.get_code(Web3.to_checksum_address(a), self.block))

    def gate(self, a) -> dict:
        """Classify an authority address and read its threshold/signers."""
        if self.code_size(a) == 0:
            return {"address": a, "kind": "eoa", "threshold": 1, "signers": [a]}
        for kind, thr, own in (("safe", "getThreshold()", "getOwners()"),
                               ("gnosis", "required()", "getOwners()"),
                               ("multisign", "quorum()", "signers()")):
            try:
                t = self.uint(a, thr)
                s = self.addr_list(a, own)
                if 0 < t <= max(len(s), 1) * 255:
                    g = {"address": a, "kind": kind, "threshold": t, "signers": s}
                    if kind == "multisign":
                        g["weights"] = {x: int.from_bytes(self.raw(a, "signerWeight(address)", bytes(12) + bytes.fromhex(x[2:]))[:32], "big") for x in s}
                    return g
            except Exception:
                continue
        return {"address": a, "kind": "contract", "threshold": None, "signers": None}


def role_holders(token: str, role_id: str) -> list[str]:
    granted = _topic("RoleGranted(bytes32,address,address)")
    revoked = _topic("RoleRevoked(bytes32,address,address)")
    ev = [(lg, 1) for lg in es.get_logs(token, ETH_CUTOFF_BLOCK, topic0=granted)]
    ev += [(lg, -1) for lg in es.get_logs(token, ETH_CUTOFF_BLOCK, topic0=revoked)]
    ev.sort(key=lambda x: (es.hx(x[0]["blockNumber"]), es.hx(x[0]["logIndex"])))
    held: list[str] = []
    for lg, s in ev:
        if lg["topics"][1].lower() != role_id.lower():
            continue
        a = "0x" + lg["topics"][2][-40:].lower()
        if s > 0 and a not in held:
            held.append(a)
        elif s < 0 and a in held:
            held.remove(a)
    return held


def resolve(rd: Reader, name: str, spec: dict) -> dict:
    out = {"deployment": name, "token": spec["token"], "block": rd.block, "steps": []}
    if "role" in spec or "role_id" in spec:
        rid = spec.get("role_id") or "0x" + rd.raw(spec["token"], spec["role"])[:32].hex()
        holders = role_holders(spec["token"], rid)
        out["steps"].append({"role_id": rid, "holders": holders})
        out["gates"] = [rd.gate(h) for h in holders]
        return out
    cur = spec["token"]
    for (sig,) in spec["path"]:
        try:
            nxt = rd.addr(cur, sig)
        except Exception as e:
            out["steps"].append({"call": sig, "on": cur, "error": type(e).__name__})
            break
        out["steps"].append({"call": sig, "on": cur, "result": nxt})
        cur = nxt
    out["gates"] = [rd.gate(cur)] if out["steps"] and "result" in out["steps"][-1] and cur != ZERO else []
    return out


def gate_logs(gate: dict) -> dict:
    a = gate["address"]
    res = {"address": a, "kind": gate["kind"], "executions": {}, "pre_execution": {}}
    for s in GATE_EXEC.get(gate["kind"], []):
        res["executions"][s] = len(es.get_logs(a, ETH_CUTOFF_BLOCK, topic0=_topic(s)))
    for s in PRE_EXECUTION:
        res["pre_execution"][s] = len(es.get_logs(a, ETH_CUTOFF_BLOCK, topic0=_topic(s)))
    return res


EXCERPTS = {
    ETH_USDT: ["function addBlackList", "function removeBlackList", "function destroyBlackFunds",
               "function transfer(", "function transferFrom(", "modifier onlyOwner"],
    ETH_WALLET: ["function confirmTransaction", "function executeTransaction",
                 "function isConfirmed", "function submitTransaction", "function revokeConfirmation"],
}


def _function_body(src: str, head: str) -> str | None:
    i = src.find(head)
    if i < 0:
        return None
    j = src.find("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += src[k] == "{"
        depth -= src[k] == "}"
        if depth == 0:
            return src[i:k + 1]
    return None


def excerpts() -> dict:
    out = {}
    for addr, heads in EXCERPTS.items():
        r = es.call({"module": "contract", "action": "getsourcecode", "address": addr})["result"][0]
        src = r["SourceCode"]
        if src.startswith("{{"):
            src = "\n".join(f["content"] for f in json.loads(src[1:-1])["sources"].values())
        full_hash = hashlib.sha256(src.encode()).hexdigest()
        items = []
        for h in heads:
            for m in re.finditer(re.escape(h), src):
                body = _function_body(src[m.start():], h)
                if body:
                    items.append({"head": h, "sha256": hashlib.sha256(body.encode()).hexdigest(),
                                  "text": body})
        out[addr] = {"contract": r["ContractName"], "compiler": r["CompilerVersion"],
                     "source_sha256": full_hash, "excerpts": items}
    return out


def main() -> None:
    AUTHORITY.mkdir(parents=True, exist_ok=True)
    rd = Reader(ETH_CUTOFF_BLOCK)
    reads = {}
    for name, spec in ROLE_PATHS.items():
        logger.info(f"role read {name}")
        reads[name] = resolve(rd, name, spec)
    write_json(AUTHORITY / "role_reads.json", reads)

    logs = {}
    seen = set()
    for name, r in reads.items():
        for g in r.get("gates", []):
            if g["kind"] in GATE_EXEC and g["address"] not in seen:
                seen.add(g["address"])
                logger.info(f"gate logs {name} {g['address']}")
                logs[g["address"]] = {"deployments": [n for n, rr in reads.items()
                                                      if any(x["address"] == g["address"] for x in rr.get("gates", []))],
                                      **gate_logs(g)}
    write_json(AUTHORITY / "gate_logs.json", logs)
    write_json(AUTHORITY / "source_excerpts.json", excerpts())


if __name__ == "__main__":
    main()

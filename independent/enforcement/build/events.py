"""Ordered owner-wallet event stream per chain."""
from __future__ import annotations

from functools import lru_cache

from web3 import Web3

from ..config import (ETH_CUTOFF_BLOCK, ETH_WALLET, RAW, TRON_CUTOFF_TS,
                      TRON_WALLET_B58)
from ..io import read_json

WALLET_EVENTS = {
    "Confirmation(address,uint256)": "Confirmation",
    "Revocation(address,uint256)": "Revocation",
    "Submission(uint256)": "Submission",
    "Execution(uint256)": "Execution",
    "ExecutionFailure(uint256)": "ExecutionFailure",
    "OwnerAddition(address)": "OwnerAddition",
    "OwnerRemoval(address)": "OwnerRemoval",
    "RequirementChange(uint256)": "RequirementChange",
    "Deposit(address,uint256)": "Deposit",
}


def keccak_hex(sig: str) -> str:
    return Web3.keccak(text=sig).hex().removeprefix("0x")


TOPIC_KIND = {"0x" + keccak_hex(s): k for s, k in WALLET_EVENTS.items()}

SELECTORS = {
    keccak_hex(s)[:8]: s.split("(")[0] for s in [
        "addBlackList(address)", "removeBlackList(address)",
        "destroyBlackFunds(address)", "issue(uint256)", "redeem(uint256)",
        "pause()", "unpause()", "deprecate(address)", "setParams(uint256,uint256)",
        "transferOwnership(address)", "addOwner(address)", "removeOwner(address)",
        "replaceOwner(address,address)", "changeRequirement(uint256)",
        "transfer(address,uint256)", "approve(address,uint256)",
        "transferFrom(address,address,uint256)", "mint(address,uint256)",
        "burn(uint256)", "multiTransfer(address[],uint256[])",
    ]
}
TARGETED = {"addBlackList", "removeBlackList", "destroyBlackFunds"}
SUBMIT_SELECTOR = keccak_hex("submitTransaction(address,uint256,bytes)")[:8]


def _hx(v) -> int:
    v = (v or "0x").removeprefix("0x")
    return int(v, 16) if v else 0


def decode_submit(input_hex: str) -> dict | None:
    """SubmitTransaction(address destination, uint value, bytes data)."""
    h = input_hex.lower().removeprefix("0x")
    if not h.startswith(SUBMIT_SELECTOR):
        return None
    a = h[8:]
    dest = "0x" + a[24:64]
    value = int(a[64:128], 16)
    off = int(a[128:192], 16) * 2
    ln = int(a[off:off + 64], 16) * 2
    data = a[off + 64: off + 64 + ln]
    return {"destination": dest, "value": value, "data": data}


def classify(data: str) -> dict:
    sel = data[:8]
    fn = SELECTORS.get(sel, "other" if data else "empty")
    out = {"selector": sel, "function": fn}
    if fn in TARGETED or fn in ("addOwner", "removeOwner", "deprecate", "transferOwnership"):
        out["target"] = "0x" + data[8 + 24: 8 + 64]
    if fn == "changeRequirement":
        out["new_required"] = int(data[8:72], 16)
    return out


def decode_constructor(code_hex: str) -> tuple[list[str], int]:
    """Gnosis MultiSigWallet(address[] owners, uint required): ABI args are appended to the creation bytecode; find the tail that parses cleanly."""
    h = code_hex.lower().removeprefix("0x")
    for n in range(1, 50):
        need = 64 * (3 + n)
        tail = h[-need:]
        words = [tail[i:i + 64] for i in range(0, need, 64)]
        if int(words[0], 16) == 0x40 and int(words[2], 16) == n:
            req = int(words[1], 16)
            owners = ["0x" + w[24:] for w in words[3:]]
            if 1 <= req <= n and all(w[:24] == "0" * 24 for w in words[3:]):
                return owners, req
    raise ValueError("constructor args not found")


@lru_cache(maxsize=1)
def eth_stream() -> dict:
    d = RAW / "eth"
    logs = read_json(d / "wallet_logs.json.gz")
    txs = read_json(d / "wallet_txs.json.gz")
    creation = next(t for t in txs if (t.get("contractAddress") or "").lower() == ETH_WALLET)
    owners, req = decode_constructor(creation["input"])

    tx_by_hash = {t["hash"].lower(): t for t in txs}
    events = []
    for lg in logs:
        blk = _hx(lg["blockNumber"])
        if blk > ETH_CUTOFF_BLOCK:
            continue
        kind = TOPIC_KIND.get(lg["topics"][0].lower())
        if kind is None or kind == "Deposit":
            continue
        t = lg["topics"]
        e = {"chain": "eth", "block": blk, "ts": _hx(lg["timeStamp"]),
             "tx": lg["transactionHash"].lower(),
             "order": blk * 1_000_000 + _hx(lg["logIndex"]),
             "kind": kind, "pid": None, "who": None, "required": None}
        if kind in ("Confirmation", "Revocation"):
            e["who"] = "0x" + t[1][-40:].lower()
            e["pid"] = int(t[2], 16)
        elif kind in ("Submission", "Execution", "ExecutionFailure"):
            e["pid"] = int(t[1], 16)
        elif kind in ("OwnerAddition", "OwnerRemoval"):
            e["who"] = "0x" + (t[1] if len(t) > 1 else lg["data"])[-40:].lower()
        elif kind == "RequirementChange":
            e["required"] = int(lg["data"], 16)
        events.append(e)
    events.sort(key=lambda e: e["order"])

    payloads = {}
    sub_tx = {e["tx"]: e["pid"] for e in events if e["kind"] == "Submission"}
    for h, pid in sub_tx.items():
        tx = tx_by_hash.get(h)
        dec = decode_submit(tx["input"]) if tx else None
        payloads[pid] = {"submitter": tx["from"].lower() if tx else None,
                         **(dec or {"destination": None, "value": None, "data": ""}),
                         "payload_source": "submitTransaction" if dec else "unknown"}
    return {"chain": "eth", "events": events, "payloads": payloads,
            "initial_owners": owners, "initial_required": req,
            "creation_ts": int(creation["timeStamp"]),
            "cutoff_ts": read_json(d / "fetch_meta.json")["cutoff_block_timestamp"]}


def _tron_hex(a: str) -> str:
    a = a.lower().removeprefix("0x")
    return "0x" + (a[2:] if len(a) == 42 and a.startswith("41") else a)


@lru_cache(maxsize=1)
def tron_stream() -> dict:
    d = RAW / "tron"
    evs = read_json(d / "wallet_events.json.gz")
    txs = read_json(d / "wallet_txs.json.gz")
    creation = read_json(d / "wallet_creation.json")
    nc = creation["tx"]["raw_data"]["contract"][0]["parameter"]["value"]["new_contract"]
    owners, req = decode_constructor(nc["bytecode"])
    owners = [_tron_hex(o) for o in owners]

    order_path = d / "block_tx_order.json.gz"
    tx_pos = read_json(order_path) if order_path.exists() else {}

    events = []
    for r in evs:
        ts = int(r["block_timestamp"]) // 1000
        if ts > TRON_CUTOFF_TS:
            continue
        kind = r["event_name"]
        if kind not in WALLET_EVENTS.values() or kind == "Deposit":
            continue
        res = r["result"]
        blk = int(r["block_number"])
        pos = tx_pos.get(r["transaction_id"], 0)
        e = {"chain": "tron", "block": blk, "ts": ts, "tx": r["transaction_id"],
             "order": blk * 100_000 + pos * 100 + int(r["event_index"]),
             "kind": kind, "pid": None, "who": None, "required": None}
        if kind in ("Confirmation", "Revocation"):
            e["who"] = _tron_hex(res["sender"])
            e["pid"] = int(res["transactionId"])
        elif kind in ("Submission", "Execution", "ExecutionFailure"):
            e["pid"] = int(res["transactionId"])
        elif kind in ("OwnerAddition", "OwnerRemoval"):
            e["who"] = _tron_hex(res["owner"])
        elif kind == "RequirementChange":
            e["required"] = int(res["required"])
        events.append(e)
    events.sort(key=lambda e: e["order"])

    by_hash = {t["txID"]: t for t in txs}
    payloads = {}
    for e in events:
        if e["kind"] != "Submission":
            continue
        t = by_hash.get(e["tx"])
        dec = None
        submitter = None
        if t:
            v = t["raw_data"]["contract"][0]["parameter"]["value"]
            submitter = _tron_hex(v.get("owner_address", ""))
            dec = decode_submit(v.get("data", ""))
        if dec:
            dec["destination"] = _tron_hex(dec["destination"])
        payloads[e["pid"]] = {"submitter": submitter,
                              **(dec or {"destination": None, "value": None, "data": ""}),
                              "payload_source": "submitTransaction" if dec else "unknown"}
    return {"chain": "tron", "events": events, "payloads": payloads,
            "initial_owners": owners, "initial_required": req,
            "creation_ts": int(creation["tx"]["raw_data"]["timestamp"]) // 1000,
            "cutoff_ts": TRON_CUTOFF_TS, "wallet": TRON_WALLET_B58}


def stream(chain: str) -> dict:
    return eth_stream() if chain == "eth" else tron_stream()

#!/usr/bin/env python3
"""Call type of every multisig proposal as known at submission.

For each Submission event in data/{eth,tron}_multisig_events.csv this reads the submitting
transaction's input and decodes the wallet call `submitTransaction(destination, value, data)`:
destination, inner 4-byte selector, function name where the selector is a known one, and the
address argument where the function takes one first. Nothing here uses what happened to the
proposal afterwards.

How    The wallet's transaction list is read in bulk (Etherscan account/txlist by block,
       TronGrid v1 contract transactions by block timestamp), each time resuming from the last
       block or timestamp SEEN and de-duplicating on the transaction hash, never past the last
       Submission in the event files. No page size is assumed: a list ends only when a request
       from the last position seen returns nothing new, and a page lying wholly at one position
       stops the run instead of being read as complete. Every
       Submission the lists did not return is then read by hash, so coverage does not rest on
       paging; a Submission whose top-level call is not `submitTransaction` on the wallet is
       recorded with entry `other` and no inner call.

Also   Token events (AddedBlackList, RemovedBlackList, DestroyedBlackFunds) whose transaction is
       not a wallet Execution are read by hash: sender, contract called, selector and argument.
       For each such sender, its own transactions from its last such event to the wallet's first
       executed call on the token are listed too; a hand-over of the token would lie there.

Cache  Accepted answers are appended to a cache outside the repository
       ($SUBMISSION_CALLS_CACHE, default ~/.cache/assets_lock/submission_calls); with a full
       cache `--offline` rebuilds the outputs with no key and no network. API keys never enter
       the cache, the outputs or an error message.

Usage : python3 scripts/fetch_submission_calls.py [--chain eth|tron|both] [--offline]
Keys  : ETHERSCAN_API_KEY (api.etherscan.io only), TRONGRID_API_KEY (api.trongrid.io only);
        environment first, else .env.local
Output: data/eth_submission_calls.csv, data/tron_submission_calls.csv,
        data/token_events_outside_wallet.csv, data/token_owner_calls_before_wallet.csv,
        data/submission_calls_fetch_status.json
"""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from Crypto.Hash import keccak

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get("SUBMISSION_CALLS_CACHE")
             or Path.home() / ".cache" / "assets_lock" / "submission_calls")
ETHERSCAN = "https://api.etherscan.io/v2/api"
TRONGRID = "https://api.trongrid.io"
MULTISIG = {"eth": "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828",
            "tron": "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"}
USDT = {"eth": "0xdac17f958d2ee523a2206206994597c13d831ec7",
        "tron": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"}
EVENTS = {"eth": ("data/eth_multisig_events.csv", "tx_id"),
          "tron": ("data/tron_multisig_events.csv", "tx_id_param")}
OUT = {chain: ROOT / f"data/{chain}_submission_calls.csv" for chain in EVENTS}
OUT_STATUS = ROOT / "data/submission_calls_fetch_status.json"
CROSS_CHECK = ROOT / "data/external/onchain/submission_inputs.json"
MIN_INTERVAL_S = 0.6  # keys are shared with sibling fetchers: stay under 2 requests/s
RETRIES = 8
ETH_PAGE = 10000   # Etherscan's cap on one txlist answer
TRON_PAGE = 200    # TronGrid's cap on one v1 page
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
SUBMIT = "submitTransaction(address,uint256,bytes)"
# Token and wallet functions named by signature; any other selector is recorded unnamed.
SIGNATURES = (
    "addBlackList(address)", "removeBlackList(address)", "destroyBlackFunds(address)",
    "issue(uint256)", "redeem(uint256)", "transferOwnership(address)", "pause()", "unpause()",
    "setParams(uint256,uint256)", "deprecate(address)", "transfer(address,uint256)",
    "approve(address,uint256)", "transferFrom(address,address,uint256)",
    "addOwner(address)", "removeOwner(address)", "replaceOwner(address,address)",
    "changeRequirement(uint256)")
FIELDS = ["tx_id", "block", "ts", "tx_hash", "source", "entry", "outer_to", "outer_selector",
          "destination", "destination_is_usdt", "value", "inner_selector", "function", "target",
          "data_bytes", "supplied_bytes"]
TOKEN_EVENTS = {"eth": {"data/eth_added.csv": "AddedBlackList", "data/eth_removed.csv": "RemovedBlackList",
                        "data/eth_destroyed.csv": "DestroyedBlackFunds"},
                "tron": {"data/tron_blacklist_events.csv": None}}
OUT_ORIGINS = ROOT / "data/token_events_outside_wallet.csv"
OUT_HANDOVER = ROOT / "data/token_owner_calls_before_wallet.csv"
CALL_FIELDS = ["sender", "called", "called_is_usdt", "selector", "function", "argument"]
SIDE_TABLES = {OUT_ORIGINS: ["chain", "event", "address", "block", "ts", "tx_hash", *CALL_FIELDS],
               OUT_HANDOVER: ["chain", "block", "ts", "tx_hash", *CALL_FIELDS, "result"]}


class FetchError(RuntimeError):
    pass


def selector(signature):
    return keccak.new(digest_bits=256, data=signature.encode()).hexdigest()[:8]


SUBMIT_SELECTOR = selector(SUBMIT)
FUNCTIONS = {selector(s): s for s in SIGNATURES}


def load_key(name):
    """os.environ first, else that one name from .env.local. The value is never logged."""
    if os.environ.get(name):
        return os.environ[name]
    env = ROOT / ".env.local"
    for line in env.read_text().splitlines() if env.exists() else ():
        key, _, value = line.partition("=")
        if key.replace("export", "").strip() == name:
            return value.strip().strip("\"'") or None
    return None


class Cache:
    """Append-only NDJSON of accepted answers: {"k": request, "attempts": n, "v": answer}."""

    def __init__(self, name):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.path, self.rows = CACHE / f"{name}.ndjson", {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                try:
                    row = json.loads(line)
                except ValueError:  # a write cut short by an interrupted run
                    continue
                self.rows[row["k"]] = row

    def get(self, key):
        return self.rows.get(key)

    def put(self, key, value, attempts):
        row = {"k": key, "attempts": attempts, "v": value}
        self.rows[key] = row
        with open(self.path, "a") as handle:
            handle.write(json.dumps(row, separators=(",", ":")) + "\n")
        return row


class Provider:
    """One host, one key, a shared pace. Errors name the host and never the URL or the key."""

    last_request = [0.0]

    def __init__(self, host, key_name, offline):
        self.host, self.key_name = host, key_name
        self.key = None if offline else load_key(key_name)

    def send(self, request, accept):
        """Parsed JSON once `accept` approves it, with the number of attempts it took."""
        if not self.key:
            raise FetchError(f"answer not cached and {self.key_name} is not available")
        why = ""
        for attempt in range(RETRIES):
            wait = MIN_INTERVAL_S - (time.monotonic() - self.last_request[0])
            if wait > 0:
                time.sleep(wait)
            self.last_request[0] = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=90) as response:
                    answer = json.loads(response.read())
                if accept(answer):
                    return answer, attempt + 1
                why = "answer rejected"  # rate limits arrive as a 200 body on both hosts
            except urllib.error.HTTPError as error:
                why = f"HTTP {error.code}"
            except (urllib.error.URLError, TimeoutError, ValueError) as error:
                why = type(error).__name__
            time.sleep(min(60.0, 2.0 ** attempt))
        raise FetchError(f"{self.host} gave no usable answer ({why})")


def etherscan(provider, params, accept):
    query = urllib.parse.urlencode({"chainid": 1, **params, "apikey": provider.key or ""})
    return provider.send(urllib.request.Request(f"{ETHERSCAN}?{query}"), accept)


def trongrid(provider, path, body=None):
    request = urllib.request.Request(
        TRONGRID + path, data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "TRON-PRO-API-KEY": provider.key or ""})
    return provider.send(request, lambda a: isinstance(a, dict) and (
        "txID" in a if body is not None else a.get("success") is True))


def cached(cache, key, fetch):
    hit = cache.get(key)
    if hit is None:
        value, attempts = fetch()
        hit = cache.put(key, value, attempts)
    return hit


def b58check(text):
    number = 0
    for ch in text:
        number = number * 58 + B58.index(ch)
    raw = number.to_bytes(25, "big")
    if hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4] != raw[21:]:
        raise ValueError(f"bad base58check checksum: {text}")
    return raw[:21]


def address(text):
    """Any Ethereum or Tron spelling -> 0x + 40 lower-case hex digits."""
    a = str(text).strip()
    if a.startswith("T") and len(a) == 34:
        return "0x" + b58check(a)[1:].hex()
    a = a.lower().removeprefix("0x")
    if len(a) == 42 and a.startswith("41"):
        a = a[2:]
    if len(a) != 40 or any(c not in "0123456789abcdef" for c in a):
        raise ValueError(f"not an address: {text}")
    return "0x" + a


def decode(chain, outer_to, calldata):
    """Fields of one row from the top-level call of a submitting transaction."""
    data = str(calldata or "").lower().removeprefix("0x")
    row = {"entry": "other", "outer_to": address(outer_to) if outer_to else "",
           "outer_selector": "0x" + data[:8] if len(data) >= 8 else "",
           "destination": "", "destination_is_usdt": "", "value": "", "inner_selector": "",
           "function": "", "target": "", "data_bytes": "", "supplied_bytes": ""}
    body = data[8:]
    if row["outer_to"] != address(MULTISIG[chain]) or data[:8] != SUBMIT_SELECTOR or len(body) < 192:
        return row
    offset = int(body[128:192], 16) * 2
    if len(body) < offset + 64:
        return row
    length = int(body[offset:offset + 64], 16)
    supplied = body[offset + 64:offset + 64 + 2 * length]
    # Some submissions declare more bytes than they send; the EVM reads the missing ones as zero.
    payload = supplied.ljust(2 * min(length, 4096), "0")
    signature = FUNCTIONS.get(payload[:8], "")
    takes_address = signature.partition("(")[2].startswith("address")
    row.update(entry="submitTransaction", destination="0x" + body[24:64],
               destination_is_usdt=int("0x" + body[24:64] == address(USDT[chain])),
               value=int(body[64:128], 16), data_bytes=length, supplied_bytes=len(supplied) // 2,
               inner_selector="0x" + payload[:8] if length >= 4 else "",
               function=signature.partition("(")[0],
               target="0x" + payload[32:72] if takes_address and length >= 36 else "")
    return row


def submissions(chain):
    path, column = EVENTS[chain]
    with open(ROOT / path, newline="") as handle:
        rows = [r for r in csv.DictReader(handle) if r["event"] == "Submission"]
    return [{"tx_id": int(r[column]), "block": int(float(r["block"])), "ts": int(float(r["ts"])),
             "tx_hash": r["tx_hash"].lower().removeprefix("0x")} for r in rows]


def one_position_fills_a_page(rows, positions, largest):
    """A page as large as any seen that lies at one block or timestamp may be cut inside it."""
    return bool(rows) and len(set(positions)) == 1 and len(rows) >= largest > 1


def eth_calls(provider, wanted, status):
    """(outer_to, input, source) per wanted hash: block-paged wallet list, then by hash.

    The provider's page size is not assumed: Etherscan answered 1,000 rows to a request for
    10,000. The list ends only when a request from the last block seen returns nothing new.
    """
    lists, single = Cache("eth_txlist"), Cache("eth_by_hash")
    found, largest = {}, 0
    start, stop = min(s["block"] for s in wanted), max(s["block"] for s in wanted)
    while True:
        params = {"module": "account", "action": "txlist", "address": MULTISIG["eth"],
                  "startblock": start, "endblock": stop, "page": 1, "offset": ETH_PAGE, "sort": "asc"}
        hit = cached(lists, json.dumps(params, sort_keys=True), lambda: etherscan(
            provider, params, lambda a: isinstance(a.get("result"), list) and (
                a.get("status") == "1" or a.get("message") == "No records found")))
        rows = hit["v"]["result"]
        blocks = [int(r["blockNumber"]) for r in rows]
        new = [r for r in rows if r["hash"].lower().removeprefix("0x") not in found]
        for r in rows:
            found[r["hash"].lower().removeprefix("0x")] = (r["to"], r["input"], "wallet_list")
        status.append({"chain": "eth", "kind": "wallet_list", "from_block": start, "to_block": stop,
                       "rows": len(rows), "new_rows": len(new), "ends_list": not new,
                       "attempts": hit["attempts"]})
        if one_position_fills_a_page(rows, blocks, largest):
            raise FetchError("Ethereum wallet list: one block fills a page; split needed")
        if not new:
            break
        largest = max(largest, len(rows))
        start = max(blocks)  # resume from the last block SEEN: the page may have cut it
    out = {}
    for s in wanted:
        if s["tx_hash"] in found:
            out[s["tx_hash"]] = found[s["tx_hash"]]
            continue
        params = {"module": "proxy", "action": "eth_getTransactionByHash", "txhash": "0x" + s["tx_hash"]}
        hit = cached(single, s["tx_hash"], lambda: etherscan(provider, params, lambda a: isinstance(
            a.get("result"), dict) and a["result"].get("hash", "").lower() == "0x" + s["tx_hash"]))
        status.append({"chain": "eth", "kind": "by_hash", "tx_id": s["tx_id"], "rows": 1,
                       "attempts": hit["attempts"]})
        out[s["tx_hash"]] = (hit["v"]["result"]["to"], hit["v"]["result"]["input"], "by_hash")
    return out


def tron_call(tx):
    value = tx["raw_data"]["contract"][0]["parameter"]["value"]
    return value.get("contract_address", ""), value.get("data", "")


def tron_calls(provider, wanted, status):
    """As eth_calls, paged by block timestamp."""
    lists, single = Cache("tron_contract_transactions"), Cache("tron_by_hash")
    found, largest = {}, 0
    start, stop = min(s["ts"] for s in wanted) * 1000, max(s["ts"] for s in wanted) * 1000
    while True:
        query = {"limit": TRON_PAGE, "order_by": "block_timestamp,asc", "only_confirmed": "true",
                 "min_timestamp": start, "max_timestamp": stop}
        path = f"/v1/contracts/{MULTISIG['tron']}/transactions?" + urllib.parse.urlencode(query)
        hit = cached(lists, json.dumps(query, sort_keys=True), lambda: trongrid(provider, path))
        rows = hit["v"].get("data", [])
        stamps = [int(r["block_timestamp"]) for r in rows]
        new = [r for r in rows if r["txID"] not in found]
        for r in rows:
            found[r["txID"]] = (*tron_call(r), "wallet_list")
        status.append({"chain": "tron", "kind": "wallet_list", "min_timestamp": start,
                       "max_timestamp": stop, "rows": len(rows), "new_rows": len(new),
                       "ends_list": not new, "attempts": hit["attempts"]})
        if one_position_fills_a_page(rows, stamps, largest):
            raise FetchError("Tron wallet list: one timestamp fills a page; split needed")
        if not new:
            break
        largest = max(largest, len(rows))
        start = max(stamps)  # resume from the last timestamp SEEN
    out = {}
    for s in wanted:
        if s["tx_hash"] in found:
            out[s["tx_hash"]] = found[s["tx_hash"]]
            continue
        hit = cached(single, s["tx_hash"], lambda: trongrid(
            provider, "/wallet/gettransactionbyid", {"value": s["tx_hash"]}))
        if hit["v"]["txID"] != s["tx_hash"]:
            raise FetchError(f"tron proposal {s['tx_id']}: answer is for another transaction")
        status.append({"chain": "tron", "kind": "by_hash", "tx_id": s["tx_id"], "rows": 1,
                       "attempts": hit["attempts"]})
        out[s["tx_hash"]] = (*tron_call(hit["v"]), "by_hash")
    return out


def cross_check(chain, rows):
    """Another script's decoder on the calldata it cached for some unexecuted proposals, if present."""
    if not CROSS_CHECK.exists():
        return None
    import external_validation as other  # its own fetch and decode; nothing here depends on it
    records = json.loads(CROSS_CHECK.read_text())["records"].get(chain, {})
    mine = {str(r["tx_id"]): r for r in rows}
    disagree = []
    for tx_id, record in sorted(records.items(), key=lambda item: int(item[0])):
        theirs = other.decode_submission(other.submission_call(chain, record["response"])[1]) or {}
        row = mine.get(tx_id, {})
        same = (row.get("destination") == theirs.get("destination")
                and row.get("inner_selector") == theirs.get("selector")
                and (not row.get("target") or row["target"] == theirs.get("target")))
        if not same:
            disagree.append(int(tx_id))
    return {"file": str(CROSS_CHECK.relative_to(ROOT)),
            "decoder": "scripts/external_validation.py decode_submission",
            "proposals_compared": len(records), "agree": len(records) - len(disagree),
            "disagreeing_tx_ids": disagree}


def bare(tx_hash):
    return tx_hash.lower().removeprefix("0x")


def outside_wallet(chain, provider, status):
    """Token events in transactions that are not wallet executions, with who called what."""
    with open(ROOT / EVENTS[chain][0], newline="") as handle:
        executions = {bare(r["tx_hash"]) for r in csv.DictReader(handle) if r["event"] == "Execution"}
    events = []
    for path, name in TOKEN_EVENTS[chain].items():
        with open(ROOT / path, newline="") as handle:
            events += [{**r, "event": name or r["event"]} for r in csv.DictReader(handle)]
    single, rows = Cache(f"{chain}_by_hash"), []
    for e in sorted((e for e in events if bare(e["tx_hash"]) not in executions),
                    key=lambda e: (int(float(e["block"])), bare(e["tx_hash"]), e["event"])):
        tx_hash = bare(e["tx_hash"])
        if chain == "eth":
            params = {"module": "proxy", "action": "eth_getTransactionByHash", "txhash": "0x" + tx_hash}
            hit = cached(single, tx_hash, lambda: etherscan(provider, params, lambda a: isinstance(
                a.get("result"), dict) and bare(a["result"].get("hash", "")) == tx_hash))
            sender, called, data = (hit["v"]["result"][k] for k in ("from", "to", "input"))
        else:
            hit = cached(single, tx_hash, lambda: trongrid(
                provider, "/wallet/gettransactionbyid", {"value": tx_hash}))
            if hit["v"]["txID"] != tx_hash:
                raise FetchError(f"tron event transaction {tx_hash}: answer is for another transaction")
            value = hit["v"]["raw_data"]["contract"][0]["parameter"]["value"]
            sender, (called, data) = value["owner_address"], tron_call(hit["v"])
        status.append({"chain": chain, "kind": "event_by_hash", "tx_hash": tx_hash, "rows": 1,
                       "attempts": hit["attempts"]})
        rows.append({"chain": chain, "event": e["event"], "address": address(e["address"]),
                     "block": int(float(e["block"])), "ts": int(float(e["ts"])), "tx_hash": tx_hash,
                     **top_call(chain, sender, called, data)})
    return rows, {"token_events": len(events), "in_a_wallet_execution": len(events) - len(rows),
                  "outside_the_wallet": len(rows)}


def top_call(chain, sender, called, data):
    """Who called which contract with which function, from a transaction's top-level call."""
    data = str(data or "").lower().removeprefix("0x")
    signature = FUNCTIONS.get(data[:8], "")
    return {"sender": address(sender), "called": address(called) if called else "",
            "called_is_usdt": int(bool(called) and address(called) == address(USDT[chain])),
            "selector": "0x" + data[:8] if len(data) >= 8 else "",
            "function": signature.partition("(")[0],
            "argument": "0x" + data[32:72] if signature.partition("(")[2].startswith("address")
                        and len(data) >= 72 else ""}


def owner_calls(chain, provider, origins, proposals, status):
    """Every transaction of an outside sender from its last token event to the wallet's first token call.

    That window is where a hand-over of the token to the wallet would lie.
    """
    if not origins:
        return []
    if chain != "tron":
        raise FetchError("the hand-over lookup is written for Tron only")
    last = max(r["ts"] for r in origins)
    token_ids = {r["tx_id"] for r in proposals if r["destination_is_usdt"] == 1}
    path, column = EVENTS[chain]
    with open(ROOT / path, newline="") as handle:
        stop = min(int(float(r["ts"])) for r in csv.DictReader(handle) if r["event"] == "Execution"
                   and int(r[column]) in token_ids and int(float(r["ts"])) > last)
    lists, out = Cache("tron_account_transactions"), []
    for sender in sorted({r["sender"] for r in origins}):
        found, largest, start = {}, 0, last * 1000
        while True:
            query = {"limit": TRON_PAGE, "order_by": "block_timestamp,asc", "only_confirmed": "true",
                     "only_from": "true", "min_timestamp": start, "max_timestamp": stop * 1000}
            url = f"/v1/accounts/41{sender[2:]}/transactions?" + urllib.parse.urlencode(query)
            hit = cached(lists, sender + json.dumps(query, sort_keys=True), lambda: trongrid(provider, url))
            rows = hit["v"].get("data", [])
            stamps = [int(r["block_timestamp"]) for r in rows]
            new = [r for r in rows if r["txID"] not in found]
            found.update((r["txID"], r) for r in rows)
            status.append({"chain": chain, "kind": "account_list", "sender": sender, "min_timestamp": start,
                           "max_timestamp": stop * 1000, "rows": len(rows), "new_rows": len(new),
                           "ends_list": not new, "attempts": hit["attempts"]})
            if one_position_fills_a_page(rows, stamps, largest):
                raise FetchError("Tron account list: one timestamp fills a page; split needed")
            if not new:
                break
            largest, start = max(largest, len(rows)), max(stamps)  # resume from the last timestamp SEEN
        for r in sorted(found.values(), key=lambda r: (int(r["block_timestamp"]), r["txID"])):
            value = r["raw_data"]["contract"][0]["parameter"]["value"]
            out.append({"chain": chain, "block": int(r["blockNumber"]), "ts": int(r["block_timestamp"]) // 1000,
                        "tx_hash": r["txID"], **top_call(chain, value["owner_address"], *tron_call(r)),
                        "result": r["ret"][0].get("contractRet", "")})
    return out


def run(chain, offline):
    wanted = submissions(chain)
    provider = Provider(*(("api.etherscan.io", "ETHERSCAN_API_KEY") if chain == "eth"
                          else ("api.trongrid.io", "TRONGRID_API_KEY")), offline)
    requests = []
    origins, origin_counts = outside_wallet(chain, provider, requests)
    calls = (eth_calls if chain == "eth" else tron_calls)(provider, wanted, requests)
    rows = []
    for s in sorted(wanted, key=lambda s: s["tx_id"]):
        outer_to, data, source = calls[s["tx_hash"]]
        rows.append({**s, "source": source, **decode(chain, outer_to, data)})
    if len(rows) != len(wanted) or len({r["tx_id"] for r in rows}) != len(wanted):
        raise FetchError(f"{chain}: not every Submission has exactly one row")
    handover = owner_calls(chain, provider, origins, rows, requests)
    with open(OUT[chain], "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    functions = {}
    for r in rows:
        name = r["function"] or r["inner_selector"] or (
            "no_inner_call" if r["entry"] == "submitTransaction" else "entry_other")
        functions[name] = functions.get(name, 0) + 1
    return {OUT_ORIGINS: origins, OUT_HANDOVER: handover}, {
            "submissions": len(wanted), "rows": len(rows), "token_event_origins": origin_counts,
            "owner_calls_before_the_wallets_first_token_call": len(handover),
            "from_wallet_list": sum(r["source"] == "wallet_list" for r in rows),
            "by_hash": sum(r["source"] == "by_hash" for r in rows),
            "entry_submitTransaction": sum(r["entry"] == "submitTransaction" for r in rows),
            "entry_other": sum(r["entry"] == "other" for r in rows),
            "destination_is_usdt": sum(r["destination_is_usdt"] == 1 for r in rows),
            "by_function": dict(sorted(functions.items(), key=lambda item: (-item[1], item[0]))),
            "list_requests": sum(q["kind"] == "wallet_list" for q in requests),
            "lists_ended_by_a_request_with_nothing_new":
                any(q.get("ends_list") for q in requests),
            "cross_check": cross_check(chain, rows), "requests": requests}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--chain", choices=("eth", "tron", "both"), default="both")
    parser.add_argument("--offline", action="store_true", help="rebuild from the cache; no key, no network")
    args = parser.parse_args()
    status = json.loads(OUT_STATUS.read_text()) if OUT_STATUS.exists() else {}
    tables = {}
    for path in SIDE_TABLES:
        with open(path, newline="") if path.exists() else open(os.devnull) as handle:
            tables[path] = list(csv.DictReader(handle))
    for chain in EVENTS if args.chain == "both" else (args.chain,):
        try:
            rows, status[chain] = run(chain, args.offline)
        except FetchError as error:
            sys.exit(f"{chain}: {error}")
        for path in tables:
            tables[path] = [r for r in tables[path] if r["chain"] != chain] + rows[path]
        summary = {k: v for k, v in status[chain].items() if k not in ("requests", "by_function")}
        print(chain, json.dumps(summary), file=sys.stderr)
    status["selectors"] = {"submit": "0x" + SUBMIT_SELECTOR,
                           "named": {"0x" + s: name for s, name in sorted(FUNCTIONS.items())}}
    OUT_STATUS.write_text(json.dumps(status, indent=1, sort_keys=True) + "\n")
    for path, fields in SIDE_TABLES.items():
        with open(path, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(sorted(tables[path], key=lambda r: (r["chain"], int(r["block"]), r["tx_hash"])))


if __name__ == "__main__":
    main()

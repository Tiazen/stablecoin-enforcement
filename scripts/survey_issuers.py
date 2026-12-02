#!/usr/bin/env python3
"""Cross-issuer survey of blacklist / freeze governance on deployed token contracts.

For every issuer in ISSUERS the script performs only verifiable on-chain reads:

  1. `contract/getsourcecode` on the token address; if it is a proxy, the EIP-1967
     implementation slot is read directly (`eth_getStorageAt`) and the implementation
     source is fetched too. Both the proxy admin slot and the beacon slot are read.
  2. The verified Solidity source is scanned for function definitions whose name
     matches a freeze / confiscation vocabulary, and the declaration text (including
     access modifiers) is captured verbatim for quoting.
  3. Every zero-argument `view` function in the ABI that returns an `address` is
     called through `eth_call`; this enumerates the role holders without guessing.
  4. Each distinct role holder is classified: EOA (`eth_getCode` == 0x) vs contract;
     contracts are probed for the MultiSigWallet interface (`required()`,
     `getOwners()`), the Gnosis Safe interface (`getThreshold()`, `getOwners()`,
     `VERSION()`), the OpenZeppelin TimelockController interface (`getMinDelay()`) and
     the weighted-quorum interface (`quorum()`, `signers()`, `signerWeight(address)`).
  5. Freeze-related events are located in the ABI, their topic0 computed, and the
     log history fetched up to a recorded cutoff block, so window existence can be
     measured rather than assumed. The cutoff may precede the pinned block: published
     censuses stay frozen, and later events up to the pinned block are only counted.

Outputs
  results/cross_issuer_survey.json   full machine-readable record
  results/logs/<key>_<event>.csv     raw freeze event logs (for window measurement)

State reads are pinned. Every `eth_call`, `eth_getStorageAt` and `eth_getCode` is made at one
Ethereum block (default: `measured_at_block` of results/cross_issuer_windows.json, the gate-log
cutoff) on two keyless archive endpoints that must return the same value, and the same block
is the `toBlock` of every log query. TronGrid constant calls take no block argument, so the
Tron reading is bracketed by the head block before and after it and tied to the event-data
snapshot by the full history of the events that can change the freeze authority.

  results/authority_pinned_reads.json  every read: contract, selector or slot, block,
                                        block time, endpoints, result
  data/authority/pinned/*.jsonl.gz     raw provider responses; with them a rerun is offline.
                                        Delete tron.jsonl.gz to take a new Tron reading.

Usage
  python3 scripts/survey_issuers.py [--key USDC ...] [--block N] [--offline]
  ETHERSCAN_API_KEY / TRONGRID_API_KEY come from the environment, else from .env.local.
"""
import argparse
import collections
import concurrent.futures
import contextlib
import csv
import datetime as dt
import gzip
import io
import json
import hashlib
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

from Crypto.Hash import keccak

API = "https://api.etherscan.io/v2/api"
RATE_SLEEP = 0.5  # keyed providers are shared between jobs: at most 2 requests/s
RPC_SLEEP = 0.05
# Keyless archive endpoints in order of preference; none of them is sent an API key.
ARCHIVE_RPC = [
    "https://eth-mainnet.public.blastapi.io",
    "https://rpc.mevblocker.io",
    "https://mainnet.gateway.tenderly.co",
    "https://eth-pokt.nodies.app",
]
OUT_JSON = "results/cross_issuer_survey.json"
OUT_AUX = "results/cross_issuer_aux.json"
OUT_WINDOWS = "results/cross_issuer_windows.json"
LOG_DIR = "results/logs"
OUT_TRON = "results/cross_issuer_tron.json"
OUT_PINNED = "results/authority_pinned_reads.json"
CACHE_DIR = "data/authority/pinned"
# The September 2026 artefacts as captured with tag `latest`, kept for comparison.
UNPINNED_DIR = "data/authority/unpinned_capture"

# EIP-1967 slots.
SLOT_IMPL = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
SLOT_ADMIN = "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
SLOT_BEACON = "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
# Legacy ZeppelinOS slots, keccak256("org.zeppelinos.proxy.{implementation,admin}"),
# used by Circle's FiatTokenProxy and its forks (PYUSD, EURC).
SLOT_ZOS_IMPL = "0x7050c9e0f4ca769c69bd3a8ef740bc37934f8e2c036e5a723fd8ee048ed3f8c3"
SLOT_ZOS_ADMIN = "0x10d6a54a4754c8869d6886b5f5d7fbfa5b4522237ea5c60d11bc4e7a1ff9390b"

ISSUERS = [
    # key, display name, chain id, token address, one-line note
    ("USDT", "Tether USD (Ethereum)", 1, "0xdAC17F958D2ee523a2206206994597C13D831ec7", "fiat-referenced"),
    ("USDC", "USD Coin", 1, "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "fiat-referenced"),
    ("EURC", "Euro Coin", 1, "0x1aBaEA1f7C830bD89Acc67eC4af516284b1bC33c", "fiat-referenced (EUR)"),
    ("PYUSD", "PayPal USD", 1, "0x6c3ea9036406852006290770BEdFcAbA0e23A0e8", "fiat-referenced"),
    ("USDP", "Pax Dollar", 1, "0x8E870D67F660D95d5be530380D0eC0bd388289E1", "fiat-referenced"),
    ("BUSD", "Binance USD (historical)", 1, "0x4Fabb145d64652a948d72533023f6E7A623C7C53", "fiat-referenced, wind-down"),
    ("GUSD", "Gemini Dollar", 1, "0x056Fd409E1d7A124BD7017459dFEa2F387b6d5Cd", "fiat-referenced"),
    ("TUSD", "TrueUSD", 1, "0x0000000000085d4780B73119b644AE5ecd22b376", "fiat-referenced"),
    ("FDUSD", "First Digital USD", 1, "0xc5f0f7b66764F6ec8C8Dff7BA683102295E16409", "fiat-referenced"),
    ("RLUSD", "Ripple USD", 1, "0x8292Bb45bf1Ee4d140127049757C2E0fF06317eD", "fiat-referenced"),
    ("USDe", "Ethena USDe", 1, "0x4c9EDD5852cd905f086C759E8383e09bff1E68B3", "synthetic dollar"),
    ("DAI", "Dai", 1, "0x6B175474E89094C44Da98b954EedeAC495271d0F", "crypto-collateralised"),
    ("PAXG", "Pax Gold", 1, "0x45804880De22913dAFE09f4980848ECE6EcbAf78", "NON-stablecoin: gold"),
    ("WBTC", "Wrapped Bitcoin", 1, "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599", "NON-stablecoin: wrapped BTC"),
    ("USDY", "Ondo US Dollar Yield", 1, "0x96F6eF951840721AdBF46Ac996b59E0235CB985C", "NON-stablecoin: yield note"),
]

FREEZE_FN = re.compile(
    r"black\s*list|blacklist|blocklist|blockaccount|blockedlist|addtoblocked|"
    r"freeze|frozen|unfreeze|seiz|wipe|destroy|confisc|reclaim|clawback|"
    r"lawenforcement|setfrozen|deleteaccount|ban(?![a-z])|pause",
    re.I,
)
# Events are censused on a wider vocabulary than functions: a registry or list that a token
# consults logs under names of its own (BlockedAddressesAdded, SanctionedAddressListUpdate).
FREEZE_LOG = re.compile(FREEZE_FN.pattern + r"|blockedaddress|sanction", re.I)
CONFISCATE_FN = re.compile(
    r"destroy|wipe|seiz|confisc|reclaim|clawback|burnfrom|burnblocked|deleteaccount", re.I
)
# The authorisation-workflow surface of a gate contract: whether approvals are accumulated in
# storage (submit/confirm/request) or supplied as calldata to a single call (execute).
GOVERNANCE_FN = re.compile(
    r"^(execute|executeTransaction|submitTransaction|confirmTransaction|revokeConfirmation|"
    r"approveHash|execTransaction|schedule|scheduleBatch|"
    r"request[A-Z]\w*|confirm[A-Z]\w*|enableSweep|replaySweep)$"
)
# The settlement / redemption surface. A claim instrument can deprive a holder without any
# transfer restriction, by refusing redemption of the underlying; that capability lives in the
# minting-and-redemption contract, not the token. Captured so the capability matrix can
# distinguish transfer control from redemption control on evidence rather than assertion.
SETTLEMENT_FN = re.compile(
    r"^(mint|burn|burnFrom|setMinter|redeem|disableMintRedeem|enableMintRedeem|"
    r"addWhitelistedBenefactor|removeWhitelistedBenefactor|"
    r"addSupportedAsset|removeSupportedAsset|setMaxMintPerBlock|setMaxRedeemPerBlock|"
    r"setDelegatedSigner|removeDelegatedSigner|transferOwnership|renounceOwnership)$"
)

# Zero-argument probes used to fingerprint a role holder contract.
PROBES = [
    ("required()", "uint256"),          # ConsenSys MultiSigWallet threshold
    ("getOwners()", "address[]"),       # MultiSigWallet / Gnosis Safe owner set
    ("getThreshold()", "uint256"),      # Gnosis Safe threshold
    ("VERSION()", "string"),            # Gnosis Safe version
    ("threshold()", "uint256"),         # SimpleMultiSig (off-chain signature aggregation)
    ("getMinDelay()", "uint256"),       # OZ TimelockController
    ("delay()", "uint256"),             # Compound Timelock
    ("owner()", "address"),
    ("custodian()", "address"),         # Gemini CustodianUpgradeable
    ("implChangeReqTime()", "uint256"), # Gemini ERC20Proxy pending upgrade timestamp
    ("quorum()", "uint256"),            # Ripple MultiSign: required sum of signer weights
    ("signers()", "address[]"),         # Ripple MultiSign signer set
]

# Contracts reached only by following a role pointer out of a token. Surveyed with the
# same source scan so their access modifiers can be quoted too.
AUXILIARY = [
    ("GUSD-impl", "Gemini ERC20Impl (GUSD logic)", 1, "0x6704Ba24B8640BCcEe6BF2fd276a6a1b8EDf4Ade"),
    ("GUSD-custodian", "Gemini GUSD custodian", 1, "0xb983ed57aeaa180bc7a0078ddadf1ea217f2e421"),
    ("USDY-blocklist", "Ondo Blocklist registry", 1, "0xd8c8174691D936e2c80114eC449037B13421B0a8"),
    ("TUSD-owner", "TrueUSD TokenController proxy", 1, "0x0000000000075EFBeE23fe2de1bd0b7690883cc9"),
    ("WBTC-controller", "WBTC Controller", 1, "0xca06411bd7a7296d7dBdd0050DFc846E95fEBEB7"),
    ("PAXOS-simplemultisig", "Paxos SimpleMultiSig (deprecated owner/AP role)", 1,
     "0x0644Bd0248d5F89e4F6E845a91D15c23591e5D33"),
    ("PAXG-timelock", "Paxos TimelockController (PAXG owner + proxy admin)", 1,
     "0x6d8B8f7EbD9860e80694665f05033Df06ddC3acC"),
    ("RLUSD-multisign", "Ripple MultiSign (RLUSD PAUSER_ROLE + CLAWBACKER_ROLE)", 1,
     "0x83f7f1c6a1547afe2841943f428cf6ff28541fa9"),
    ("RLUSD-upgrader", "Ripple MultiSign (RLUSD UPGRADER_ROLE)", 1,
     "0x863c8754c298d3efec3863f2a46f1c71a355ce6c"),
    ("GUSD-proxy", "Gemini ERC20Proxy (request/confirm upgrade path)", 1,
     "0x056Fd409E1d7A124BD7017459dFEa2F387b6d5Cd"),
    ("FDUSD-safe", "First Digital owner Safe", 1, "0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66"),
    ("TUSD-safe", "TrueUSD TokenController owner Safe", 1,
     "0x93fde11c8107127a80ce95100df611790e4413c9"),
    ("USDY-safe", "Ondo Blocklist owner Safe", 1, "0x99ca4f54f6bb1c36c662e7c404f517d150fd1173"),
    ("WBTC-owner-multisig", "WBTC Controller owner MultiSigWalletWithDailyLimit", 1,
     "0x972eed35781f09987a5c40f761f6a24623c570de"),
    ("USDe-timelock", "Ethena TimelockController (USDe owner)", 1,
     "0xe8DC0FAB349Ea169283C48CcFD09d797E6dB7C94"),
    ("USDe-minting", "EthenaMinting (USDe mint/redeem gate; holds the refusal capability)", 1,
     "0xe3490297a08d6fc8DA46EDb7B6142E4F461b62D3"),
    ("USDT-multisig", "Tether owner MultiSigWallet (Ethereum)", 1,
     "0xC6CDE7C39eB2f0F0095F41570af89eFC2C1Ea828"),
]


SIGNATURES = {}  # selector -> signature as given to sel(); names the rows of the read ledger


def keccak_hex(raw: bytes) -> str:
    h = keccak.new(digest_bits=256)
    h.update(raw)
    return "0x" + h.hexdigest()


def sel(sig: str) -> str:
    s = keccak_hex(sig.encode())[:10]
    SIGNATURES[s] = sig
    return s


def topic0(sig: str) -> str:
    return keccak_hex(sig.encode())


def utc(ts):
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def api_key(name):
    """The environment first, else exactly this name from .env.local. Never logged or cached."""
    if os.environ.get(name):
        return os.environ[name]
    if os.path.exists(".env.local"):
        for line in open(".env.local"):
            m = re.match(r"\s*(?:export\s+)?" + name + r"\s*=\s*[\"']?([^\"'\s#]+)", line)
            if m:
                return m.group(1)
    return None


class DiskCache:
    """Raw provider responses keyed by request, as gzip JSON lines under CACHE_DIR.
    Appended as they arrive, so an interrupted run keeps what it fetched."""

    def __init__(self, name):
        self.path, self.data, self.dirty = f"{CACHE_DIR}/{name}.jsonl.gz", {}, False
        self.lock = threading.Lock()
        if os.path.exists(self.path):
            with gzip.open(self.path, "rt") as f:
                for line in f:
                    row = json.loads(line)
                    self.data[row["key"]] = row["value"]

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        with self.lock:
            self.data[key], self.dirty = value, True
            os.makedirs(CACHE_DIR, exist_ok=True)
            with gzip.open(self.path, "at") as f:
                f.write(json.dumps({"key": key, "value": value}) + "\n")

    def compact(self):
        """One sorted stream: appended members compress badly and depend on fetch order."""
        if not self.dirty:
            return
        with open(self.path, "wb") as raw, \
                gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as f:
            for key in sorted(self.data):
                f.write((json.dumps({"key": key, "value": self.data[key]}) + "\n").encode())
        self.dirty = False


UNSERVED = object()  # an endpoint gave no usable answer; distinct from a call that reverted
# geth words these "invalid opcode: INVALID", reth "EVM error: InvalidFEOpcode".
EVM_FAILURE = re.compile(r"revert|invalid opcode|invalid jump|bad jump|bad instruction|"
                         r"out of gas|stack (under|over)flow|vm execution error|evm error",
                         re.I)


class Client:
    """Etherscan for verified source and logs; keyless archive RPC for state at one block."""

    def __init__(self, key, block, offline=False):
        self.key, self.block, self.offline = key, block, offline
        self.calls = 0
        self.scope, self.scopes = None, set()
        self.reads, self.log_queries = [], []
        self.failures = collections.Counter()
        self.pool = concurrent.futures.ThreadPoolExecutor(2)
        self.scan_cache, self.rpc_cache = DiskCache("etherscan"), DiskCache("eth_rpc")
        hdr, a, b = self._read("eth_getBlockByNumber", [hex(block), False])
        final = next((v for v in (self._ask(u, "eth_getBlockByNumber", ["finalized", False])
                                  for u in ARCHIVE_RPC) if v is not UNSERVED), None)
        if final is None or int(final["number"], 16) < block:
            sys.exit(f"block {block} is not finalized; pin an older block")
        ts = int(hdr["timestamp"], 16)
        self.head = {"number": block, "hash": hdr["hash"], "state_root": hdr["stateRoot"],
                     "timestamp": ts, "utc": utc(ts), "header_served_by": [a, b],
                     "finalized_block_at_first_read": int(final["number"], 16)}

    # ---- keyless archive RPC

    def _post(self, url, payload):
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "Mozilla/5.0 (survey_issuers.py)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.load(r)
        self.calls += 1
        time.sleep(RPC_SLEEP)
        return d

    def _ask(self, url, method, params):
        """One endpoint's answer, cache first. None is a call that failed inside the EVM."""
        ck = json.dumps([url, method, params])
        hit = self.rpc_cache.get(ck)
        if hit is not None:
            return hit["value"]
        if self.offline or self.failures[url] >= 3:
            return UNSERVED
        for i in range(4):
            try:
                d = self._post(url, {"jsonrpc": "2.0", "id": 1, "method": method,
                                     "params": params})
                res, extra = d.get("result"), {}
                if isinstance(res, dict):
                    res = {k: res[k] for k in ("number", "hash", "stateRoot", "timestamp")}
                elif isinstance(res, str):
                    res = res.lower()
                    if method == "eth_getStorageAt":
                        res = "0x" + res[2:].rjust(64, "0")
                else:
                    extra = {"evm_error": str((d.get("error") or {}).get("message"))}
                    if not EVM_FAILURE.search(extra["evm_error"]):
                        raise ValueError(extra["evm_error"])
            except Exception:
                time.sleep(2 ** i)
                continue
            self.failures[url] = 0
            self.rpc_cache.put(ck, {"fetched_utc": utc(time.time()), "value": res, **extra})
            return res
        self.failures[url] += 1
        return UNSERVED

    def _read(self, method, params):
        """A value served identically by two archive endpoints, and which two served it."""
        got, waiting = [], list(ARCHIVE_RPC)
        while waiting and len(got) < 2:
            urls = [waiting.pop(0) for _ in range(min(2 - len(got), len(waiting)))]
            answers = self.pool.map(lambda u: self._ask(u, method, params), urls)
            got += [(u, v) for u, v in zip(urls, answers) if v is not UNSERVED]
        if len(got) < 2:
            raise RuntimeError(f"fewer than two archive endpoints served {method} {params}")
        (a, va), (b, vb) = got
        if va != vb:
            raise RuntimeError(f"archive endpoints disagree on {method} {params}: "
                               f"{a} -> {va!r}; {b} -> {vb!r}")
        return va, a, b

    def params(self, row, block=None):
        """JSON-RPC parameters of a ledger row; also how its cached answers are found."""
        tag = hex(block or self.block)
        if row["method"] == "eth_call":
            data = row["selector"] + row.get("arguments", "0x")[2:]
            return [{"to": row["contract"], "data": data}, tag]
        if row["method"] == "eth_getStorageAt":
            return [row["contract"], row["slot"], tag]
        return [row["contract"], tag]

    def _state(self, chainid, method, contract, what):
        """A state read at the pinned block, entered in the ledger under the current scope."""
        if chainid != 1:
            raise ValueError("the archive endpoints serve Ethereum mainnet only")
        row = {"scope": self.scope, "contract": contract.lower(), "method": method, **what}
        val, a, b = self._read(method, self.params(row))
        self.reads.append({**row, "block": self.block, "block_timestamp": self.head["timestamp"],
                           "endpoint": a, "confirmed_by": b, "result": shown(method, val)})
        return val

    def call(self, chainid, to, data):
        what = {"selector": data[:10], "function": SIGNATURES.get(data[:10])}
        if len(data) > 10:
            what["arguments"] = "0x" + data[10:]
        return self._state(chainid, "eth_call", to, what)

    def storage(self, chainid, addr, slot):
        return self._state(chainid, "eth_getStorageAt", addr, {"slot": slot})

    def code(self, chainid, addr):
        return self._state(chainid, "eth_getCode", addr, {})

    def transactions(self, hashes, batch=50):
        """{hash: {"from", "to"}}; each batch must be served identically by two endpoints."""
        if hashes and self.offline:
            sys.exit(f"--offline: {len(hashes)} transactions are missing from {TX_CACHE}")
        out = {}
        for i in range(0, len(hashes), batch):
            chunk, got = hashes[i:i + batch], []
            for url in ARCHIVE_RPC:
                answer = self._transactions(url, chunk)
                if answer is not None:
                    got.append(answer)
                    if len(got) == 2:
                        break
            if len(got) < 2 or got[0] != got[1]:
                raise RuntimeError(f"transactions from {chunk[0]}: not served identically "
                                   "by two endpoints")
            out.update(got[0])
        return out

    def _transactions(self, url, chunk):
        if self.failures[url] >= 3:
            return None
        payload = [{"jsonrpc": "2.0", "id": n, "method": "eth_getTransactionByHash",
                    "params": [h]} for n, h in enumerate(chunk)]
        for i in range(3):
            try:
                found = {x["id"]: x["result"] for x in self._post(url, payload)}
                self.failures[url] = 0
                return {h: {"from": found[n]["from"].lower(),
                            "to": (found[n]["to"] or "").lower()} for n, h in enumerate(chunk)}
            except Exception:
                time.sleep(2 ** i)
        self.failures[url] += 1
        return None

    # ---- which artefact record a read belongs to

    @contextlib.contextmanager
    def scoped(self, scope):
        prev, self.scope = self.scope, scope
        self.scopes.add(scope)
        try:
            yield
        finally:
            self.scope = prev

    def stamp(self):
        """Carried by every record, so each of its reads has a block and a time."""
        return {"chain": "ethereum", "block": self.block, "block_hash": self.head["hash"],
                "block_timestamp": self.head["timestamp"], "block_utc": self.head["utc"],
                "scope": self.scope, "ledger": OUT_PINNED}

    # ---- Etherscan: verified source and event logs

    def get(self, chainid, params, retries=8, accept_error=False):
        """Etherscan response, cache first; the cache key is the query without the API key.
        An unusable answer raises unless `accept_error`, which records it instead."""
        q = {"chainid": chainid, **params}
        ck = urllib.parse.urlencode(sorted(q.items()))
        hit = self.scan_cache.get(ck)
        if hit is not None:
            return hit["response"]
        if self.offline:
            sys.exit(f"--offline: no cached Etherscan response for {ck}")
        if not self.key:
            sys.exit("Set ETHERSCAN_API_KEY in the environment or .env.local")
        url, d = API + "?" + urllib.parse.urlencode({**q, "apikey": self.key}), {}
        for i in range(retries):
            try:
                with urllib.request.urlopen(url, timeout=60) as r:
                    d = json.load(r)
            except Exception as exc:
                d = {"transport_error": type(exc).__name__}  # the exception text may hold the URL
            self.calls += 1
            time.sleep(RATE_SLEEP)
            if d.get("status") == "1" or d.get("message") == "No records found" or \
                    ("jsonrpc" in d and isinstance(d.get("result"), str)):
                break
            time.sleep(min(60, 2 ** i))  # rate limits and time-outs arrive as status 0
        else:
            if not accept_error:
                raise RuntimeError(f"Etherscan gave no usable answer for {ck}: "
                                   + str(d)[:200].replace(self.key, "<key>"))
        self.scan_cache.put(ck, {"fetched_utc": utc(time.time()), "response": d})
        return d

    def source(self, chainid, addr):
        d = self.get(chainid, {"module": "contract", "action": "getsourcecode",
                               "address": addr.lower()})
        res = d.get("result")
        return res[0] if isinstance(res, list) and res else {}

    def logs(self, chainid, addr, t0, tip, start=0):
        """Every log of one topic up to block `tip`.

        The page boundary is re-read from the last block seen (not block+1) and rows are
        de-duplicated on (tx_hash, log_index), so events sharing the boundary block are
        never dropped. A provider error, or a full page that adds no row, raises: a
        returned fetch is complete, and each request is kept with its row count.
        """
        rows, seen, frm, requests = [], set(), start, []
        while True:
            d = self.get(chainid, {"module": "logs", "action": "getLogs", "address": addr,
                                   "topic0": t0, "fromBlock": frm, "toBlock": tip, "offset": 1000,
                                   "page": 1})
            res = d.get("result")
            if not isinstance(res, list):
                raise RuntimeError(f"getLogs {addr} {t0}: {str(res)[:200]}")
            new = 0
            for e in res:
                k = (e["transactionHash"], e.get("logIndex"))
                if k in seen:
                    continue
                seen.add(k)
                new += 1
                rows.append({
                    "block": int(e["blockNumber"], 16),
                    "ts": int(e["timeStamp"], 16),
                    "tx_hash": e["transactionHash"],
                    "log_index": int(e.get("logIndex") or "0x0", 16) if (e.get("logIndex") or "0x") != "0x" else 0,
                    "topics": "|".join(e["topics"]),
                    "data": e["data"],
                })
            requests.append({"from_block": frm, "rows": len(res), "new_rows": new})
            if len(res) < 1000:
                break
            if new == 0:
                raise RuntimeError(f"getLogs {addr} {t0}: the 1000-row page from block {frm} "
                                   "adds no row, so the cap cannot be stepped past")
            frm = rows[-1]["block"]
        self.log_queries.append({"scope": self.scope, "contract": addr.lower(), "topic0": t0,
                                 "from_block": start, "to_block": tip, "rows": len(rows),
                                 "complete": True, "requests": requests})
        return rows, True

    def close(self):
        self.pool.shutdown()
        self.scan_cache.compact()
        self.rpc_cache.compact()


def third_endpoint_sample(cl, reads, size=40):
    """An evenly spaced sample of ledger reads repeated on a third archive endpoint."""
    pool = {json.dumps([r["method"], cl.params(r)]): r for r in reads}
    picked = [pool[k] for k in sorted(pool)][::max(1, len(pool) // size)][:size]
    asked, differing = collections.Counter(), []
    for r in picked:
        for url in ARCHIVE_RPC:
            val = UNSERVED if url in (r["endpoint"], r["confirmed_by"]) \
                else cl._ask(url, r["method"], cl.params(r))
            if val is not UNSERVED:
                break
        else:
            raise RuntimeError(f"no third endpoint served {r['method']} on {r['contract']}")
        asked[url] += 1
        if shown(r["method"], val) != r["result"]:
            differing.append({"contract": r["contract"], "method": r["method"],
                              "third_endpoint": url, "answer": shown(r["method"], val),
                              "ledger": r["result"]})
    return {"asked": len(picked), "agree": len(picked) - len(differing),
            "by_endpoint": dict(asked), "differing": differing}


def etherscan_tag_probe(cl):
    """Whether the Etherscan proxy can stand in for an archive endpoint. It is asked, with the
    pinned block as tag, for a counter that has moved since: the gate wallet's proposal count."""
    row = {"contract": GATES[0][1].lower(), "method": "eth_call",
           "selector": sel("transactionCount()")}
    pinned = int(cl._read("eth_call", cl.params(row))[0], 16)

    def ask(action, tag, **more):
        return cl.get(1, {"module": "proxy", "action": action, "tag": tag, **more},
                      retries=3, accept_error=True)

    tagged, latest = (int(ask("eth_call", tag, **cl.params(row)[0])["result"], 16)
                      for tag in (hex(cl.block), "latest"))
    answers = {action: ask(action, hex(cl.block), address=row["contract"], **more)
               for action, more in (("eth_getStorageAt", {"position": "0x0"}),
                                    ("eth_getCode", {}))}
    refusals = {action: "served" if isinstance(d.get("result"), str)
                else str((d.get("error") or {}).get("message")) for action, d in answers.items()}
    return {"read": "transactionCount() of " + GATES[0][0],
            "archive_endpoints_at_pinned_block": pinned,
            "etherscan_eth_call_with_pinned_tag": tagged,
            "etherscan_eth_call_with_latest_tag": latest,
            "etherscan_honours_block_tag": tagged == pinned,
            "etherscan_storage_and_code_with_pinned_tag": refusals}


PINNED_ONLY = ("state_read", "logs_to_block", "implementation_source")
COMPARED = {
    "cross_issuer_survey.json": ("implementation_used", "proxy_admin", "eip1967_implementation",
                                 "eip1967_admin", "eip1967_beacon", "zeppelinos_implementation",
                                 "zeppelinos_admin", "role_views", "accesscontrol_roles",
                                 "holders"),
    "cross_issuer_windows.json": ("pre_execution_events", "execution_events",
                                  "total_pre_execution_records", "total_executions",
                                  "advance_notice_on_chain",
                                  "multisig_submission_to_execution_s",
                                  "timelock_schedule_to_execute_s",
                                  "gemini_impl_request_to_confirm_s",
                                  "gemini_custodian_request_to_confirm_s"),
    "cross_issuer_tron.json": ("owner", "required", "signers", "signer_count",
                               "max_owner_count", "transaction_count"),
}
COMPARED["cross_issuer_aux.json"] = COMPARED["cross_issuer_survey.json"]


def leaves(node, path=""):
    """{path: value} over nested dicts; a list is one value. Stamps added by pinning are skipped."""
    if not isinstance(node, dict):
        return {path: node}
    out = {}
    for k, v in node.items():
        if k not in PINNED_ONLY:
            out.update(leaves(v, f"{path}.{k}" if path else k))
    return out


def compare_captures():
    """Authority values of the unpinned September capture against the pinned artefacts.
    A value the capture never held is a new read, listed apart from a changed one."""
    out = {"unpinned_capture": UNPINNED_DIR, "values_compared": {}, "differences": [],
           "read_only_when_pinned": []}
    for name, fields in sorted(COMPARED.items()):
        paths = f"{UNPINNED_DIR}/{name}", f"results/{name}"
        if not all(os.path.exists(p) for p in paths):
            continue
        old, new = (json.load(open(p)) for p in paths)
        if "gates" in new:
            old, new = ({g["address"]: g for g in doc["gates"]} for doc in (old, new))
        elif isinstance(new, list):
            old, new = ({r["key"]: r for r in doc} for doc in (old, new))
        else:
            old, new = {"USDT-TRON": old}, {"USDT-TRON": new}
        out["values_compared"][name] = 0
        for key in sorted(set(old) | set(new)):
            a, b = (leaves({f: doc.get(key, {}).get(f) for f in fields}) for doc in (old, new))
            for path in sorted(set(a) | set(b)):
                row = {"file": name, "record": key, "path": path, "pinned": b.get(path)}
                if path not in a:
                    out["read_only_when_pinned"].append(row)
                    continue
                out["values_compared"][name] += 1
                if a[path] != b.get(path):
                    out["differences"].append({**row, "unpinned": a[path]})
    return out


def shown(method, val):
    """A ledger result: bytecode is recorded by size and hash, everything else verbatim."""
    if method != "eth_getCode":
        return val
    return {"code_bytes": (len(val) - 2) // 2,
            "code_keccak256": keccak_hex(bytes.fromhex(val[2:]))}


def repeat_at(cl, block, reads):
    """Repeat every ledger read at another block, also on two endpoints: whether the pinned
    authority state already held at an earlier cutoff of the event data."""
    hdr = cl._read("eth_getBlockByNumber", [hex(block), False])[0]
    differing = []
    for r in reads:
        val = shown(r["method"], cl._read(r["method"], cl.params(r, block))[0])
        if val != r["result"]:
            differing.append({"scope": r["scope"], "contract": r["contract"],
                              "read": r.get("function") or r.get("slot") or r["method"],
                              "at_this_block": val, "at_pinned_block": r["result"]})
    ts = int(hdr["timestamp"], 16)
    return {"block": {"number": block, "hash": hdr["hash"], "timestamp": ts, "utc": utc(ts)},
            "reads_repeated": len(reads), "identical": len(reads) - len(differing),
            "differing": differing}


def write_pinned(cl=None, tron=None, also_at=None):
    """Merge this run into OUT_PINNED; a scope's reads replace its earlier reads."""
    doc = json.load(open(OUT_PINNED)) if os.path.exists(OUT_PINNED) else {}
    doc["generated_by"] = "scripts/survey_issuers.py"
    if tron is not None:
        doc["tron"] = tron
    if cl is not None:
        old = doc.get("ethereum") or {}
        if (old.get("block") or {}).get("number") != cl.block:
            old = {}
        live = {"windows"}  # scopes the current artefacts still refer to
        for path, kind in ((OUT_JSON, "survey"), (OUT_AUX, "aux")):
            for rec in json.load(open(path)) if os.path.exists(path) else []:
                live.add(f"{kind}:{rec['key']}")
                live.update("holder:" + a.lower() for a in rec["holders"])
        merged = {}
        for name, fresh in (("reads", cl.reads), ("log_queries", cl.log_queries)):
            rows = [r for r in old.get(name, []) if r["scope"] not in cl.scopes] + fresh
            keyed = {json.dumps([r["scope"], r["contract"], r.get("method"), r.get("topic0"),
                                 r.get("selector"), r.get("slot"), r.get("arguments"),
                                 r.get("from_block"), r.get("to_block")]): r
                     for r in rows if r["scope"] in live}
            merged[name] = [keyed[k] for k in sorted(keyed)]
        reads = merged["reads"]
        def served(r, who):
            return cl.rpc_cache.get(json.dumps([r[who], r["method"], cl.params(r)]))["value"]

        # Recounted from the raw cache, not assumed from the fact that the run finished.
        same = sum(served(r, "endpoint") == served(r, "confirmed_by") for r in reads)
        doc["ethereum"] = {
            "pinned": True,
            "block": cl.head,
            "pin_rule": "every state read and every log cutoff uses this block; a value is "
            "recorded only if two archive endpoints return it identically",
            "not_state_reads": "contract_name, verified and impl_of_holder are Etherscan "
            "verification metadata and carry no block; source text is fetched per address",
            "agreement": {
                "reads": len(reads), "served_identically_by_two_endpoints": same,
                "disagreements": len(reads) - same,
                "by_method": dict(collections.Counter(r["method"] for r in reads)),
                "by_endpoint_pair": dict(collections.Counter(
                    r["endpoint"] + " + " + r["confirmed_by"] for r in reads)),
            },
            "third_endpoint_sample": third_endpoint_sample(cl, reads),
            "etherscan_tag_probe": etherscan_tag_probe(cl),
            "repeated_at": [repeat_at(cl, block, reads) for block in sorted(set(
                also_at or [x["block"]["number"] for x in old.get("repeated_at", [])]))],
            "log_queries": merged["log_queries"],
            "reads": reads,
        }
    doc["comparison_with_unpinned_capture"] = compare_captures()
    json.dump(doc, open(OUT_PINNED, "w"), indent=1)
    print(f"wrote {OUT_PINNED}", flush=True)


def word_to_addr(hexword):
    if not hexword or len(hexword) < 42:
        return None
    a = "0x" + hexword[-40:]
    return None if int(a, 16) == 0 else a


def flatten_source(raw):
    """Etherscan returns either flat Solidity, a {..} JSON blob, or a {{..}} standard-json."""
    if not raw:
        return {}
    s = raw.strip()
    if s.startswith("{{") and s.endswith("}}"):
        s = s[1:-1]
    if s.startswith("{"):
        try:
            obj = json.loads(s)
        except Exception:
            return {"<flat>": raw}
        srcs = obj.get("sources", obj)
        out = {}
        for path, v in srcs.items():
            if isinstance(v, dict) and "content" in v:
                out[path] = v["content"]
            elif isinstance(v, str):
                out[path] = v
        return out or {"<flat>": raw}
    return {"<flat>": raw}


def brace_body(text, open_idx, limit=2500):
    """Return the brace-balanced body starting at `open_idx` (which must be a '{')."""
    depth, i = 0, open_idx
    while i < len(text) and i < open_idx + limit:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx:i + 1]
        i += 1
    return text[open_idx:open_idx + limit]


FN_DECL = re.compile(r"function\s+([A-Za-z_]\w*)\s*\(", re.M)


def extract_functions(files):
    """Return every function declaration head (name .. up to '{' or ';') with its file."""
    out = []
    for path, text in files.items():
        for m in FN_DECL.finditer(text):
            name = m.group(1)
            # walk forward to the terminating '{' or ';' at paren depth 0
            i, depth, end = m.end() - 1, 0, None
            while i < len(text) and i < m.end() + 1200:
                c = text[i]
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                elif depth == 0 and c in "{;":
                    end = i
                    break
                i += 1
            if end is None:
                continue
            head = " ".join(text[m.start():end].split())
            line = text.count("\n", 0, m.start()) + 1
            rec = {"name": name, "decl": head, "file": path, "line": line}
            if text[end] == "{" and (CONFISCATE_FN.search(name) or SETTLEMENT_FN.match(name)):
                rec["body"] = brace_body(text, end)
            out.append(rec)
    return out


def emitting_functions(files, event):
    """Where the verified source logs `event`, with or without `emit`: function, file and
    line of each emission inside a function body."""
    logs, found = re.compile(r"(?<![\w.])" + re.escape(event) + r"\s*\("), {}
    for path, text in sorted(files.items()):
        for m in FN_DECL.finditer(text):
            body, end = text.find("{", m.end()), text.find(";", m.end())
            hit = body != -1 and (end == -1 or body < end) and logs.search(
                brace_body(text, body, 6000))
            if hit:
                line = text.count("\n", 0, body + hit.start()) + 1
                found.setdefault((m.group(1), path, line), None)
    return [{"function": name, "file": path, "line": line} for name, path, line in sorted(found)]


def modifiers_of(decl):
    """Everything after the parameter list is the visibility/mutability/modifier tail."""
    depth, i = 0, decl.index("(")
    for j in range(i, len(decl)):
        if decl[j] == "(":
            depth += 1
        elif decl[j] == ")":
            depth -= 1
            if depth == 0:
                return decl[j + 1:].strip()
    return ""


def probe_holder(cl, chainid, addr, cache):
    if addr not in cache:
        with cl.scoped("holder:" + addr.lower()):
            cache[addr] = {**classify_holder(cl, chainid, addr), "state_read": cl.stamp()}
    return cache[addr]


def classify_holder(cl, chainid, addr):
    info = {"address": addr}
    code = cl.code(chainid, addr)
    info["is_contract"] = bool(code and code != "0x")
    info["code_size"] = max(0, (len(code) - 2) // 2)
    if not info["is_contract"]:
        info["kind"] = "EOA"
        return info
    src = cl.source(chainid, addr)
    info["contract_name"] = src.get("ContractName") or ""
    info["verified"] = bool(src.get("SourceCode"))
    info["impl_of_holder"] = src.get("Implementation") or ""
    probes = {}
    for sig, typ in PROBES:
        r = cl.call(chainid, addr, sel(sig))
        if r is None or r == "0x":
            continue
        body = r[2:]
        if typ == "uint256":
            try:
                probes[sig] = int(body[:64], 16)
            except Exception:
                pass
        elif typ == "address":
            probes[sig] = word_to_addr(body[:64])
        elif typ == "address[]":
            try:
                n = int(body[64:128], 16)
                probes[sig] = [word_to_addr(body[128 + 64 * i:192 + 64 * i]) for i in range(n)]
            except Exception:
                pass
        elif typ == "string":
            try:
                n = int(body[64:128], 16)
                probes[sig] = bytes.fromhex(body[128:128 + 2 * n]).decode(errors="replace")
            except Exception:
                pass
    info["probes"] = probes
    owners = probes.get("getOwners()") or []
    if "required()" in probes and owners:
        info["kind"] = "MultiSigWallet (on-chain proposals)"
        info["threshold"] = probes["required()"]
        info["signers"] = len(owners)
    elif "getThreshold()" in probes and owners:
        info["kind"] = "Gnosis Safe (off-chain signatures)"
        info["threshold"] = probes["getThreshold()"]
        info["signers"] = len(owners)
    elif "threshold()" in probes:
        # SimpleMultiSig keeps its owner set in a public `ownersArr` array; enumerate it.
        sigs = []
        for i in range(64):
            r = cl.call(chainid, addr, sel("ownersArr(uint256)") + f"{i:064x}")
            a = word_to_addr(r[2:]) if r and len(r) >= 66 else None
            if not a:
                break
            sigs.append(a)
        info["kind"] = "SimpleMultiSig (off-chain signatures)"
        info["threshold"] = probes["threshold()"]
        info["signers"] = len(sigs) or None
        info["owner_set"] = sigs
    elif "quorum()" in probes and probes.get("signers()"):
        # The quorum is a sum of weights, so the weights decide how few keys can reach it.
        weights = [int(cl.call(chainid, addr, sel("signerWeight(address)") + a[2:].rjust(64, "0")),
                       16) for a in probes["signers()"]]
        heaviest = sorted(weights, reverse=True)
        info["kind"] = "Ripple MultiSign (weighted off-chain signatures)"
        info["threshold"] = probes["quorum()"]
        info["signers"] = len(weights)
        info["signer_weights"] = weights
        info["min_signers_for_quorum"] = next(
            (n for n in range(1, len(weights) + 1) if sum(heaviest[:n]) >= probes["quorum()"]),
            None)
    elif "getMinDelay()" in probes:
        info["kind"] = "OZ TimelockController"
        info["min_delay_s"] = probes["getMinDelay()"]
    elif "delay()" in probes:
        info["kind"] = "Compound-style Timelock"
        info["min_delay_s"] = probes["delay()"]
    elif "implChangeReqTime()" in probes:
        info["kind"] = "Gemini ERC20Proxy (request/confirm upgrade)"
    else:
        info["kind"] = "contract (non-multisig)"
    return info


def survey_one(cl, key, name, chainid, token, note, holder_cache):
    rec = {"key": key, "name": name, "chainid": chainid, "token": token, "note": note,
           "state_read": cl.stamp()}
    src = cl.source(chainid, token)
    rec["token_contract_name"] = src.get("ContractName")
    rec["etherscan_proxy_flag"] = src.get("Proxy")
    rec["etherscan_implementation"] = src.get("Implementation") or ""

    impl_slot = cl.storage(chainid, token, SLOT_IMPL)
    admin_slot = cl.storage(chainid, token, SLOT_ADMIN)
    beacon_slot = cl.storage(chainid, token, SLOT_BEACON)
    zos_impl = cl.storage(chainid, token, SLOT_ZOS_IMPL)
    zos_admin = cl.storage(chainid, token, SLOT_ZOS_ADMIN)
    rec["eip1967_implementation"] = word_to_addr(impl_slot or "")
    rec["eip1967_admin"] = word_to_addr(admin_slot or "")
    rec["eip1967_beacon"] = word_to_addr(beacon_slot or "")
    # Raw slot words are kept alongside the decoded addresses: a decoded None must be
    # distinguishable from a failed read, because "no upgrade path" is a load-bearing claim
    # for any instrument whose control analysis rests on the absence of a depriving function.
    rec["proxy_slot_reads"] = {
        "eip1967.proxy.implementation": impl_slot,
        "eip1967.proxy.admin": admin_slot,
        "eip1967.proxy.beacon": beacon_slot,
        "org.zeppelinos.proxy.implementation": zos_impl,
        "org.zeppelinos.proxy.admin": zos_admin,
    }
    rec["all_proxy_slots_read_empty"] = all(
        isinstance(v, str) and int(v, 16) == 0
        for v in rec["proxy_slot_reads"].values())
    rec["zeppelinos_implementation"] = word_to_addr(zos_impl or "")
    rec["zeppelinos_admin"] = word_to_addr(zos_admin or "")
    rec["proxy_admin"] = rec["eip1967_admin"] or rec["zeppelinos_admin"]

    impl = (rec["eip1967_implementation"] or rec["zeppelinos_implementation"]
            or rec["etherscan_implementation"] or "").lower()
    if rec["eip1967_implementation"] or rec["zeppelinos_implementation"]:
        rec["implementation_source"] = "proxy implementation slot at the pinned block"
    elif impl:
        # Etherscan's Implementation field carries no block: confirm it against pinned state.
        seen = {"implementation() at the pinned block":
                (cl.call(chainid, token, sel("implementation()")) or "")[:66],
                "storage slot 0 (Safe masterCopy) at the pinned block":
                cl.storage(chainid, token, "0x0")}
        rec["implementation_source"] = next(
            (how for how, word in seen.items() if word_to_addr(word) == impl),
            "Etherscan metadata only: NOT confirmed by a read at the pinned block")
    rec["implementation_used"] = impl or token.lower()
    if impl and impl != token.lower():
        isrc = cl.source(chainid, impl)
        rec["impl_contract_name"] = isrc.get("ContractName")
    else:
        isrc = src
        rec["impl_contract_name"] = src.get("ContractName")

    files = flatten_source(isrc.get("SourceCode", ""))
    rec["source_files"] = sorted(files)
    fns = extract_functions(files)
    rec["n_functions"] = len(fns)
    hits = []
    for f in fns:
        if FREEZE_FN.search(f["name"]):
            hits.append({**f, "modifiers": modifiers_of(f["decl"]),
                         "confiscation": bool(CONFISCATE_FN.search(f["name"]))})
    # de-duplicate identical declarations (interface + implementation)
    seen, uniq = set(), []
    for h in hits:
        k = (h["name"], h["modifiers"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(h)
    rec["freeze_functions"] = uniq
    gov, seen_g = [], set()
    for f in fns:
        if not GOVERNANCE_FN.match(f["name"]):
            continue
        k = (f["name"], f["decl"])
        if k in seen_g:
            continue
        seen_g.add(k)
        gov.append({**f, "modifiers": modifiers_of(f["decl"])})
    rec["governance_functions"] = gov
    settle, seen_s = [], set()
    for f in fns:
        if not SETTLEMENT_FN.match(f["name"]):
            continue
        k = (f["name"], f["decl"])
        if k in seen_s:
            continue
        seen_s.add(k)
        settle.append({**f, "modifiers": modifiers_of(f["decl"])})
    rec["settlement_functions"] = settle
    # State declarations decide the class: a proposal/confirmation map means approvals are
    # accumulated in public storage; their absence means the signatures arrive as calldata.
    state = []
    for path, text in files.items():
        for m in re.finditer(r"^\s*(mapping\s*\([^;]{0,200}|u?int\d*\s+public\s+\w+"
                             r"|address\[\]\s+public\s+\w+);", text, re.M):
            state.append(" ".join(m.group(0).split()))
    rec["state_declarations"] = state[:60]

    # ---- role holders: every zero-arg view returning an address, from the live ABI
    abi = []
    try:
        abi = json.loads(isrc.get("ABI") or "[]")
    except Exception:
        pass
    if not abi:
        try:
            abi = json.loads(src.get("ABI") or "[]")
        except Exception:
            abi = []
    roles = {}
    for e in abi:
        if e.get("type") != "function" or e.get("inputs"):
            continue
        outs = e.get("outputs") or []
        if len(outs) != 1 or outs[0].get("type") != "address":
            continue
        if e.get("stateMutability") not in ("view", "pure", None) and e.get("constant") is not True:
            continue
        sig = e["name"] + "()"
        r = cl.call(chainid, token, sel(sig))
        a = word_to_addr(r[2:]) if r and len(r) >= 66 else None
        if a:
            roles[sig] = a

    # ---- OpenZeppelin AccessControl. Two independent reads, both first-party:
    #  (a) every bytes32 constant the ABI exposes, giving the role's NAME;
    #  (b) the full RoleGranted / RoleRevoked history, giving the live membership of every
    #      role hash actually used -- including roles declared in a library, which have no
    #      getter (PAXG's Roles.ASSET_PROTECTION_ROLE).
    # Enumerable deployments are cross-checked against getRoleMember.
    fn_names = {e["name"] for e in abi if e.get("type") == "function"}
    ac_roles, tip_now = {}, cl.block
    role_consts = {}
    for e in abi:
        if e.get("type") != "function" or e.get("inputs"):
            continue
        outs = e.get("outputs") or []
        if len(outs) != 1 or outs[0].get("type") != "bytes32":
            continue
        r = cl.call(chainid, token, sel(e["name"] + "()"))
        if r and len(r) >= 66:
            role_consts[r[2:66]] = e["name"]
    # Library-declared roles carry no getter; name them by keccak of the conventional string.
    for guess in ("ASSET_PROTECTION_ROLE", "PAUSE_ROLE", "PAUSER_ROLE", "FREEZER_ROLE",
                  "MINTER_ROLE", "BURNER_ROLE", "CLAWBACKER_ROLE", "UPGRADER_ROLE",
                  "BLACKLISTER_ROLE", "SUPPLY_CONTROLLER_ROLE", "LIST_CONFIGURER_ROLE",
                  "GATEKEEPER_ROLE", "REDEEMER_ROLE", "COLLATERAL_MANAGER_ROLE"):
        role_consts.setdefault(topic0(guess)[2:], guess + " (by keccak of name)")
    role_consts.setdefault("0" * 64, "DEFAULT_ADMIN_ROLE")

    enumerable = {"getRoleMemberCount", "getRoleMember"} <= fn_names
    granted, revoked, logs_ok = {}, {}, True
    if "RoleGranted" in {e["name"] for e in abi if e.get("type") == "event"}:
        for t, bucket in ((topic0("RoleGranted(bytes32,address,address)"), granted),
                          (topic0("RoleRevoked(bytes32,address,address)"), revoked)):
            rows, ok = cl.logs(chainid, token, t, tip_now)
            logs_ok = logs_ok and ok
            for lg in rows:
                tp = lg["topics"].split("|")
                if len(tp) < 3:
                    continue
                bucket.setdefault(tp[1][2:], {})[word_to_addr(tp[2])] = lg["ts"]
    for rhex in sorted(granted):
        role_consts.setdefault(rhex, "<unnamed role " + rhex[:8] + ">")
    for rhex, name in role_consts.items():
        g, rv = granted.get(rhex, {}), revoked.get(rhex, {})
        members = sorted(a for a, ts in g.items() if a and ts >= rv.get(a, -1))
        src_of = "RoleGranted/RoleRevoked logs"
        if enumerable:
            c = cl.call(chainid, token, sel("getRoleMemberCount(bytes32)") + rhex)
            try:
                n = int(c[2:66], 16)
            except Exception:
                n = 0
            enum_members = []
            for i in range(min(n, 20)):
                m = cl.call(chainid, token,
                            sel("getRoleMember(bytes32,uint256)") + rhex + f"{i:064x}")
                a = word_to_addr(m[2:]) if m and len(m) >= 66 else None
                if a:
                    enum_members.append(a)
            members, src_of = enum_members, "getRoleMember"
        if not members and name.endswith("(by keccak of name)"):
            continue  # guessed hash that this contract does not use
        ac_roles[name] = {"hash": "0x" + rhex, "count": len(members), "members": members,
                          "source": src_of, "logs_complete": logs_ok, "logs_to_block": tip_now}
        for i, a in enumerate(members):
            roles[f"{name.split(' ')[0]}[{i}]"] = a
    rec["accesscontrol_roles"] = ac_roles
    rec["role_views"] = roles
    probe_set = set(roles.values())
    if rec.get("proxy_admin"):
        probe_set.add(rec["proxy_admin"])
        rec["role_views"]["<proxy admin slot>"] = rec["proxy_admin"]
    rec["holders"] = {a: probe_holder(cl, chainid, a, holder_cache) for a in sorted(probe_set)}

    # ---- freeze-related events, with topic0 so logs can be pulled
    evs = []
    for e in abi:
        if e.get("type") != "event":
            continue
        if not FREEZE_LOG.search(e["name"]):
            continue
        sig = e["name"] + "(" + ",".join(i["type"] for i in e.get("inputs", [])) + ")"
        evs.append({"name": e["name"], "signature": sig, "topic0": topic0(sig),
                    # no emitter in the source means the logs cannot show use of the primitive
                    "emitted_by": emitting_functions(files, e["name"])})
    rec["freeze_events"] = evs
    return rec


def fetch_event_logs(cl, rec, tip):
    """Freeze-event censuses up to block `tip`, which may precede the pinned block: the
    published censuses are a frozen snapshot, so later events are counted, not added."""
    os.makedirs(LOG_DIR, exist_ok=True)
    counts = {}
    rec["event_census_to_block"] = tip
    for ev in rec["freeze_events"]:
        rows, ok = cl.logs(rec["chainid"], rec["token"], ev["topic0"], tip)
        counts[ev["name"]] = len(rows)
        ev["logs_complete"] = ok
        ev["logs_to_block"] = tip
        ev["later_events_to_pinned_block"] = len(cl.logs(
            rec["chainid"], rec["token"], ev["topic0"], cl.block, start=tip + 1)[0]
        ) if tip < cl.block else 0
        if rows:
            path = f"{LOG_DIR}/{rec['key']}_{ev['name']}.csv"
            text = io.StringIO(newline="")
            w = csv.DictWriter(text, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
            # A census that did not move keeps its file, so the frozen logs keep their identity.
            if not os.path.exists(path) or open(path, newline="").read() != text.getvalue():
                with open(path, "w", newline="") as f:
                    f.write(text.getvalue())
                print(f"    CHANGED {path}: {len(rows)} rows", flush=True)
            ev["log_file"] = path
        ev["count"] = len(rows)
    rec["event_counts"] = counts
    return rec


# The event that marks "this address is now frozen" for each issuer, and the granting
# function it corresponds to. Only issuers that have ever used the primitive appear.
FREEZE_EVENT = {
    "USDT": "AddedBlackList",
    "USDC": "Blacklisted",
    "EURC": "Blacklisted",
    "PYUSD": "FreezeAddress",
    "USDP": "FreezeAddress",
    "BUSD": "AddressFrozen",
    "TUSD": "Blacklisted",
    "RLUSD": "AccountPaused",
    "PAXG": "FreezeAddress",
    "USDY": "BlockedAddressesAdded",
}
# Where the freeze is logged by a registry the token consults: token key -> registry key.
FREEZE_EMITTER = {"USDY": "USDY-blocklist"}
TX_CACHE = "data/tx_cache.json"

# Every contract that stands between a human signer and the freeze primitive, reached by
# following the role pointers in results/cross_issuer_survey.json and
# results/cross_issuer_aux.json. `gates` answers one question: does this
# approval workflow write anything on chain BEFORE the restriction takes effect?
GATES = [
    # label, address, issuer(s) it authorises, primitive it gates
    ("Tether MultiSigWallet (Ethereum)", "0xC6CDE7C39eB2f0F0095F41570af89eFC2C1Ea828",
     "USDT", "addBlackList / destroyBlackFunds (onlyOwner)"),
    ("WBTC Controller owner MultiSigWalletWithDailyLimit", "0x972eed35781f09987a5c40f761f6a24623c570de",
     "WBTC", "Controller.pause -> WBTC.pause (onlyOwner)"),
    ("FDUSD owner Safe", "0xfa771871d3d5c85e156d3d379e2ff7699c4d6a66",
     "FDUSD", "freeze / unfreeze (onlyOwner)"),
    ("TrueUSD TokenController owner Safe", "0x93fde11c8107127a80ce95100df611790e4413c9",
     "TUSD", "TokenControllerV3.addBlacklist -> TrueUSD.setBlacklisted"),
    ("Ondo Blocklist owner Safe", "0x99ca4f54f6bb1c36c662e7c404f517d150fd1173",
     "USDY", "Blocklist.addToBlocklist (onlyOwner)"),
    ("Paxos SimpleMultiSig (deprecated owner / AP role)", "0x0644Bd0248d5F89e4F6E845a91D15c23591e5D33",
     "USDP/PYUSD (historical)", "owner / assetProtectionRole before the AccessControl migration"),
    ("PAXG TimelockController (DEFAULT_ADMIN_ROLE + proxy admin)", "0x6d8B8f7EbD9860e80694665f05033Df06ddC3acC",
     "PAXG", "upgrade and role administration, NOT freeze"),
    ("Ethena TimelockController (USDe owner)", "0xe8DC0FAB349Ea169283C48CcFD09d797E6dB7C94",
     "USDe", "setMinter; USDe has no freeze primitive"),
    ("Ripple MultiSign (RLUSD PAUSER_ROLE + CLAWBACKER_ROLE)", "0x83f7f1c6a1547afe2841943f428cf6ff28541fa9",
     "RLUSD", "pauseAccounts / clawback"),
    ("Gemini ERC20Proxy request/confirm upgrade path", "0x056Fd409E1d7A124BD7017459dFEa2F387b6d5Cd",
     "GUSD", "implementation swap -- GUSD's only route to a freeze"),
]

# Pre-execution vs execution events for the three workflow families. Probed on every gate
# regardless of its declared type, so an absence is a measured absence.
GATE_EVENTS = {
    "pre": [
        ("Submission(uint256)", "MultiSigWallet proposal stored on chain"),
        ("Confirmation(address,uint256)", "MultiSigWallet signature recorded on chain"),
        ("ApproveHash(bytes32,address)", "Safe signature recorded on chain (opt-in)"),
        ("CallScheduled(bytes32,uint256,address,uint256,bytes,bytes32,uint256)", "Timelock queue"),
        ("QueueTransaction(bytes32,address,uint256,string,bytes,uint256)", "Compound timelock queue"),
        ("ImplChangeRequested(bytes32,address,address)", "Gemini pending implementation swap"),
        ("CustodianChangeRequested(bytes32,address,address)", "Gemini pending custodian swap"),
    ],
    "exec": [
        ("Execution(uint256)", "MultiSigWallet execution"),
        ("ExecutionSuccess(bytes32,uint256)", "Safe execution"),
        ("CallExecuted(bytes32,uint256,address,uint256,bytes)", "Timelock execution"),
        ("Execute(address,uint256,bytes,uint256)", "SimpleMultiSig execution"),
        ("DestinationCalled(address,bytes,uint256)", "Ripple MultiSign execution"),
        ("ImplChangeConfirmed(bytes32,address)", "Gemini implementation swap applied"),
        ("CustodianChangeConfirmed(bytes32,address)", "Gemini custodian swap applied"),
    ],
}


def measure_gates(cl, tip):
    """Count, for each gate contract, how many pre-execution records it has ever written to
    chain and how many executions it has performed. A gate with executions but zero
    pre-execution records aggregates its approvals off chain and gives no advance notice."""
    out = []
    for label, addr, issuer, gated in GATES:
        rec = {"gate": label, "address": addr, "issuer": issuer, "gates": gated,
               "pre_execution_events": {}, "execution_events": {}}
        for bucket, items in GATE_EVENTS.items():
            for sig, why in items:
                rows, ok = cl.logs(1, addr, topic0(sig), tip)
                key = "pre_execution_events" if bucket == "pre" else "execution_events"
                rec[key][sig] = {"count": len(rows), "complete": ok, "meaning": why}
                if sig.startswith("CallScheduled") and rows:
                    rec["_sched"] = rows
                if sig.startswith("CallExecuted") and rows:
                    rec["_exec"] = rows
                if sig.startswith("Submission") and rows:
                    rec["_sub"] = rows
                if sig.startswith("Execution(") and rows:
                    rec["_run"] = rows
                if sig.startswith("ImplChangeRequested") and rows:
                    rec["_ireq"] = rows
                if sig.startswith("ImplChangeConfirmed") and rows:
                    rec["_iok"] = rows
                if sig.startswith("CustodianChangeRequested") and rows:
                    rec["_creq"] = rows
                if sig.startswith("CustodianChangeConfirmed") and rows:
                    rec["_cok"] = rows

        def pair(pre, post, key_of, label):
            """Earliest pre-record per operation id -> its execution; returns delay stats."""
            first = {}
            for r in pre:
                oid = key_of(r)
                first[oid] = min(first.get(oid, 1 << 62), r["ts"])
            deltas = sorted(r["ts"] - first[key_of(r)] for r in post if key_of(r) in first)
            if not deltas:
                return
            rec[label] = {"n": len(deltas), "min": deltas[0], "median": pct(deltas, .5),
                          "p90": pct(deltas, .9), "max": deltas[-1],
                          "same_block_share": sum(1 for d in deltas if d == 0) / len(deltas)}

        by_topic1 = lambda r: r["topics"].split("|")[1]
        by_data_lockid = lambda r: r["data"][2:66]
        pair(rec.pop("_sched", []), rec.pop("_exec", []), by_topic1,
             "timelock_schedule_to_execute_s")
        pair(rec.pop("_sub", []), rec.pop("_run", []), by_topic1,
             "multisig_submission_to_execution_s")
        pair(rec.pop("_ireq", []), rec.pop("_iok", []), by_data_lockid,
             "gemini_impl_request_to_confirm_s")
        pair(rec.pop("_creq", []), rec.pop("_cok", []), by_data_lockid,
             "gemini_custodian_request_to_confirm_s")
        rec["total_pre_execution_records"] = sum(v["count"] for v in rec["pre_execution_events"].values())
        rec["total_executions"] = sum(v["count"] for v in rec["execution_events"].values())
        rec["advance_notice_on_chain"] = rec["total_pre_execution_records"] > 0
        out.append(rec)
    return out


def pct(sorted_vals, p):
    """Linearly interpolated percentile (numpy default), so an even-n median is the mean of
    the two central order statistics -- the convention the rest of the project uses."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = p * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return float(sorted_vals[lo]) + (pos - lo) * (float(sorted_vals[hi]) - float(sorted_vals[lo]))


def measure_windows(cl, survey, aux):
    """For every issuer that has actually frozen an address, establish from chain data
    whether the freeze was authorised inside its own transaction (no window) or whether
    a public pending record preceded it (window), and time the latter. The destination of
    every freeze transaction is read; none is sampled."""
    cache = json.load(open(TX_CACHE)) if os.path.exists(TX_CACHE) else {}
    byk = {r["key"]: r for r in (*survey, *aux)}
    out = []
    for key, ev_name in FREEZE_EVENT.items():
        rec, emitter = byk.get(key), byk.get(FREEZE_EMITTER.get(key, key))
        if not rec or not emitter:
            continue
        path = f"{LOG_DIR}/{emitter['key']}_{ev_name}.csv"
        if not os.path.exists(path):
            continue
        rows = list(csv.DictReader(open(path)))
        txs = sorted({r["tx_hash"] for r in rows})
        missing = [h for h in txs if h not in cache]
        if missing:
            cache.update(cl.transactions(missing))
            json.dump(cache, open(TX_CACHE, "w"), sort_keys=True)

        # "Direct" is a call to the contract that holds the primitive: the token or its registry.
        token = emitter["token"].lower()
        holders = {a.lower() for a in (*rec["holders"], *emitter["holders"])}
        direct = sum(1 for h in txs if cache[h]["to"] == token)
        via_holder = sum(1 for h in txs if cache[h]["to"] in holders and cache[h]["to"] != token)
        # An array event freezes as many addresses as its array holds.
        batched = next(e["signature"] for e in emitter["freeze_events"]
                       if e["name"] == ev_name).endswith("(address[])")
        per_tx, when = {}, {}
        for r in rows:
            per_tx[r["tx_hash"]] = per_tx.get(r["tx_hash"], 0) + (
                int(r["data"][66:130], 16) if batched else 1)
            when[r["tx_hash"]] = int(r["ts"])
        to_counts, from_counts, periods, pairs = {}, {}, {}, {}
        for h in txs:
            to, sender = cache[h]["to"], cache[h]["from"]
            to_counts[to] = to_counts.get(to, 0) + 1
            from_counts[sender] = from_counts.get(sender, 0) + 1
            pairs[sender, to] = pairs.get((sender, to), 0) + 1
            span = periods.setdefault(to, {"first_ts": when[h], "last_ts": when[h]})
            span["first_ts"] = min(span["first_ts"], when[h])
            span["last_ts"] = max(span["last_ts"], when[h])
        out.append({
            "key": key, "event": ev_name, "emitter": emitter["key"], "logs": len(rows),
            "events": sum(per_tx.values()), "transactions": len(txs),
            "checked_transactions": sum(1 for h in txs if h in cache),
            "freeze_tx_to_token_directly": direct,
            "freeze_tx_to_role_contract": via_holder,
            "freeze_tx_to_other_target": len(txs) - direct - via_holder,
            "targets_per_transaction_max": max(per_tx.values()) if per_tx else 0,
            "targets_per_transaction_mean": round(sum(per_tx.values()) / max(1, len(txs)), 2),
            "first_ts": min(int(r["ts"]) for r in rows),
            "last_ts": max(int(r["ts"]) for r in rows),
            "distinct_senders": len(from_counts),
            "call_targets": dict(sorted(to_counts.items(), key=lambda kv: -kv[1])),
            "call_target_periods": periods,
            "senders": dict(sorted(from_counts.items(), key=lambda kv: -kv[1])),
            "sender_by_destination": [
                {"sender": sender, "destination": to, "transactions": n}
                for (sender, to), n in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0]))],
        })
    return out


OWNER_MOVED = "OwnershipTransferred(address,address)"


def registry_owner_history(cl, aux, shapes):
    """Owners of each registry that logs a token's freezes, period by period, with the freeze
    transactions sent in each. An owner's kind and threshold are reads at the pinned block,
    not at the time of its period."""
    byk, cache, holders, out = {r["key"]: r for r in aux}, json.load(open(TX_CACHE)), {}, []
    for key, emitter in FREEZE_EMITTER.items():
        rec, shape = byk[emitter], next(s for s in shapes if s["key"] == key)
        tip = rec["event_census_to_block"]
        with cl.scoped("owner-history:" + emitter):
            moves, ok = cl.logs(1, rec["token"], topic0(OWNER_MOVED), tip)
            later = len(cl.logs(1, rec["token"], topic0(OWNER_MOVED), cl.block,
                                start=tip + 1)[0]) if tip < cl.block else 0
        batched = next(e["signature"] for e in rec["freeze_events"]
                       if e["name"] == shape["event"]).endswith("(address[])")
        freezes = {}
        for r in csv.DictReader(open(f"{LOG_DIR}/{emitter}_{shape['event']}.csv")):
            block, n = freezes.get(r["tx_hash"], (int(r["block"]), 0))
            freezes[r["tx_hash"]] = (block, n + (int(r["data"][66:130], 16) if batched else 1))
        if {m["block"] for m in moves} & {block for block, _ in freezes.values()}:
            raise RuntimeError(f"{emitter}: a freeze shares a block with an ownership transfer")
        periods = []
        for i, move in enumerate(moves):
            owner = word_to_addr(move["topics"].split("|")[2][2:])
            end = moves[i + 1]["block"] if i + 1 < len(moves) else None
            mine = {h: v for h, v in freezes.items()
                    if move["block"] < v[0] and (end is None or v[0] < end)}
            held = probe_holder(cl, 1, owner, holders)
            unread = ("not applicable: externally owned account" if not held["is_contract"]
                      else "not read: no multisignature interface answered at the read block")
            to = collections.Counter(cache[h]["to"] for h in mine)
            periods.append({
                "owner": owner, "from_block": move["block"], "from_utc": utc(move["ts"]),
                "until_block": end, "transaction": move["tx_hash"],
                "is_contract": held["is_contract"], "kind": held.get("kind", unread),
                "contract_name": held.get("contract_name"),
                "threshold": held.get("threshold", unread),
                "signers": held.get("signers", unread),
                "configuration_read_at_block": cl.block,
                "freeze_transactions": len(mine),
                "freeze_addresses": sum(n for _, n in mine.values()),
                "freeze_transactions_sent_to_owner": to[owner],
                "destinations": dict(sorted(to.items()))})
        now = periods[-1]
        if sum(p["freeze_transactions"] for p in periods) != len(freezes) or (
                not later and now["owner"] != rec["role_views"]["owner()"].lower()):
            raise RuntimeError(f"{emitter}: the owner history does not account for every "
                               "freeze or does not end at the owner read at the pinned block")
        earlier = len(freezes) - now["freeze_transactions"]
        out.append({
            "key": key, "registry": emitter, "address": rec["token"].lower(),
            "event": OWNER_MOVED, "logs": len(moves), "logs_complete": ok,
            "logs_to_block": tip, "later_events_to_pinned_block": later,
            "owner_at_read_block": now["owner"], "periods": periods,
            "freeze_transactions": len(freezes),
            "freeze_transactions_sent_to_gate_at_read_block":
                now["freeze_transactions_sent_to_owner"],
            "freeze_transactions_under_earlier_owners": earlier,
            "statement": f"gate at the read block {now['threshold']}-of-{now['signers']}; "
            f"{now['freeze_transactions_sent_to_owner']} of {len(freezes)} freeze transactions "
            f"were sent to it; {earlier} were sent under earlier owners",
        })
    return out


def summarise_paired_windows(path, label):
    """Percentiles for an already-derived Submission -> Execution table."""
    rows = list(csv.DictReader(open(path)))
    ws = sorted(float(r["window_s"]) for r in rows)
    n = len(ws)
    same_block = None
    if rows and "same_block" in rows[0]:
        same_block = sum(int(r["same_block"]) for r in rows) / n
    return {"label": label, "n": n, "median_s": pct(ws, .5), "p25_s": pct(ws, .25),
            "p75_s": pct(ws, .75), "p90_s": pct(ws, .9), "max_s": ws[-1],
            "share_under_60s": sum(1 for w in ws if w < 60) / n,
            "share_over_24h": sum(1 for w in ws if w > 86400) / n,
            "same_block_share": same_block}


# ---------------------------------------------------------------- Tron (USDT-TRC20)
TRON_API = "https://api.trongrid.io"
TRON_USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
TRON_ANY = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"  # burn address, used as a read-only caller
TRON_SNAPSHOT = "data/tron_blacklist_events.csv"
TRON_WALLET_EVENTS = "data/tron_multisig_events.csv"
TRON_CONFIRMATIONS = "data/tron_multisig_confirmations.csv"
TRONSCAN = "https://apilist.tronscanapi.com"
# Every event through which the freeze authority changes hands, quorum or enforcing contract.
TRON_GOVERNANCE = {"wallet": ("OwnerAddition", "OwnerRemoval", "RequirementChange"),
                   "token": ("OwnershipTransferred", "Deprecate")}
TRON_SIGNATURES = {"OwnerAddition": "OwnerAddition(address)",
                   "OwnerRemoval": "OwnerRemoval(address)",
                   "RequirementChange": "RequirementChange(uint256)",
                   "OwnershipTransferred": "OwnershipTransferred(address,address)",
                   "Deprecate": "Deprecate(address)", "Submission": "Submission(uint256)",
                   "Execution": "Execution(uint256)"}
# Candidate interfaces for a contract read at a past block. Only api.trongrid.io gets the key.
TRON_RPC_HOSTS = (
    TRON_API + "/jsonrpc", "https://tron-evm-rpc.publicnode.com",
    "https://tron-rpc.publicnode.com/jsonrpc", "https://tron.drpc.org",
    "https://trx.mytokenpocket.vip/jsonrpc", "https://tron-mainnet.token.im/jsonrpc",
    "https://api.zan.top/public/tron-mainnet/jsonrpc", "https://tron.api.pocket.network",
    "https://rpc.ankr.com/tron_jsonrpc", "https://tron-mainnet.gateway.tatum.io/jsonrpc",
    "https://api.tronstack.io/jsonrpc", "https://tron.blockpi.network/v1/rpc/public/jsonrpc",
    "https://1rpc.io/tron")
TRON_HTTP_HOSTS = (TRON_API, "https://tron-rpc.publicnode.com", "https://trx.mytokenpocket.vip",
                   "https://tron-mainnet.token.im")
TRON_LOG_HOSTS = (TRON_API + "/jsonrpc", "https://trx.mytokenpocket.vip/jsonrpc",
                  "https://tron-mainnet.token.im/jsonrpc")


def tron_b58(hexword):
    import base58
    raw = bytes.fromhex("41" + hexword[-40:])
    chk = hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4]
    return base58.b58encode(raw + chk).decode()


class Tron:
    """Tron providers, cache first. A request carries a label so that a rerun replays one
    reading. A path goes to TronGrid with the key; a full URL goes elsewhere without it."""

    def __init__(self, offline):
        self.offline, self.cache, self.live = offline, DiskCache("tron"), False

    def request(self, label, path, body=None, soft=False, need=None):
        """`soft` records an HTTP error or an unreachable host as the answer instead of
        raising; an answer without the `need` field is a failure and is never cached."""
        ck = json.dumps([label, path, body])
        hit = self.cache.get(ck)
        self.live = hit is None
        if hit is not None:
            return hit["response"]
        if self.offline:
            sys.exit(f"--offline: no cached Tron response for {label} {path}")
        keyed = not path.startswith("http") or path.startswith(TRON_API + "/")
        headers = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
        if keyed:
            headers["TRON-PRO-API-KEY"] = api_key("TRONGRID_API_KEY") or sys.exit(
                "Set TRONGRID_API_KEY in the environment or .env.local")
        req = urllib.request.Request(
            path if path.startswith("http") else TRON_API + path,
            data=None if body is None else json.dumps(body).encode(), headers=headers)
        d = None
        for i in range(2 if soft else 6):
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    d = json.loads(r.read())
                if need is None or need in d:
                    break
                d = {"unreachable": f"no {need} in the answer"}
            except urllib.error.HTTPError as exc:
                d = {"http_status": exc.code}
                if soft and exc.code not in (429, 502, 503):
                    break
            except Exception as exc:
                d = {"unreachable": type(exc).__name__}
            time.sleep(2 ** i)
        if not soft and (d is None or "http_status" in d or "unreachable" in d):
            raise RuntimeError(f"no answer for {label} {path}: {d}")
        time.sleep(RATE_SLEEP)
        self.cache.put(ck, {"fetched_utc": utc(time.time()), "response": d})
        return d

    def block(self, number):
        d = self.request("block", "/wallet/getblockbynum", {"num": number})
        ts = d["block_header"]["raw_data"]["timestamp"] // 1000
        return {"number": d["block_header"]["raw_data"]["number"], "hash": d["blockID"],
                "timestamp": ts, "utc": utc(ts)}

    def head(self, label):
        d = self.request(label, "/wallet/getnowblock", {})
        ts = d["block_header"]["raw_data"]["timestamp"] // 1000
        return {"number": d["block_header"]["raw_data"]["number"], "hash": d["blockID"],
                "timestamp": ts, "utc": utc(ts)}

    def constant(self, contract, signature):
        d = self.request("read", "/wallet/triggerconstantcontract",
                         {"owner_address": TRON_ANY, "contract_address": contract,
                          "function_selector": signature, "parameter": "", "visible": True})
        if not (d.get("result") or {}).get("result") or not d.get("constant_result"):
            raise RuntimeError(f"TronGrid constant call {signature} on {contract} failed")
        return d["constant_result"][0]

    def events(self, contract, name, span=None):
        """Confirmed history of one event, every page followed; `span` bounds it in seconds."""
        rows, mark = [], ""
        if span:
            mark = f"&min_block_timestamp={span[0] * 1000}&max_block_timestamp={span[1] * 1000}"
        while True:
            d = self.request("events", f"/v1/contracts/{contract}/events?event_name={name}"
                             "&only_confirmed=true&order_by=block_timestamp,asc&limit=200" + mark)
            if not d.get("success"):
                raise RuntimeError(f"TronGrid events {name} on {contract}: {str(d)[:200]}")
            rows += d["data"]
            fingerprint = (d.get("meta") or {}).get("fingerprint")
            if not fingerprint:
                return rows
            mark = mark.split("&fingerprint=")[0] + "&fingerprint=" + fingerprint


def tron_history_probes(tg, wallet, blocks, submissions):
    """Ask every candidate interface for the wallet's proposal counter at past blocks.

    The counter at a block is the number of Submission events up to it, and it has grown
    since, so an interface that ignores the block argument and answers from head state is
    told apart from one that honours it. Only the correct past value counts."""
    import base58
    to = "0x" + base58.b58decode(wallet)[1:21].hex()
    call = {"to": to, "data": sel("transactionCount()")}
    trigger = {"owner_address": TRON_ANY, "contract_address": wallet,
               "function_selector": "transactionCount()", "parameter": "", "visible": True}

    def answer(d):
        if "http_status" in d or "unreachable" in d:
            return None, f"HTTP {d['http_status']}" if "http_status" in d else "unreachable"
        raw = d.get("result") if isinstance(d.get("result"), str) \
            else (d.get("constant_result") or [None])[0]
        if raw not in (None, "", "0x"):
            return int(raw, 16), None
        err = d.get("error")
        return None, "refused: " + str(err.get("message") if isinstance(err, dict)
                                       else err or d)[:140]

    def row(host, interface, shape, block, d, head):
        expected = sum(1 for b in submissions if b <= block["number"])
        value, message = answer(d)
        outcome = message or ("historical value" if value == expected != head
                              else "head value: block argument ignored" if value == head
                              else "neither the past nor the head value")
        return {"host": urllib.parse.urlparse(host).netloc, "interface": interface,
                "request": shape, "block": block["number"], "expected_at_block": expected,
                "head_answer": head, "answer": value if value is not None else message,
                "outcome": outcome}

    out = []
    for url in TRON_RPC_HOSTS:
        def rpc(method, params):
            return tg.request("probe", url, {"jsonrpc": "2.0", "id": 1, "method": method,
                                             "params": params}, soft=True)
        head = answer(rpc("eth_call", [call, "latest"]))[0]
        for block in blocks:
            number, digest = hex(block["number"]), "0x" + block["hash"]
            for shape, method, params in (
                    ("eth_call, block number", "eth_call", [call, number]),
                    ("eth_call, {blockNumber}", "eth_call", [call, {"blockNumber": number}]),
                    ("eth_call, {blockHash}", "eth_call", [call, {"blockHash": digest}]),
                    ("eth_call, block hash", "eth_call", [call, digest]),
                    # slot 5 of MultiSigWallet is transactionCount
                    ("eth_getStorageAt slot 5, block number", "eth_getStorageAt",
                     [to, "0x5", number])):
                out.append(row(url, "JSON-RPC", shape, block, rpc(method, params), head))
    for host in TRON_HTTP_HOSTS:
        def http(path, extra):
            return tg.request("probe", (host if host != TRON_API else "") + path,
                              {**trigger, **extra}, soft=True)
        head = answer(http("/wallet/triggerconstantcontract", {}))[0]
        for block in blocks:
            for path in ("/wallet/triggerconstantcontract",
                         "/walletsolidity/triggerconstantcontract"):
                for shape, extra in (
                        ("block_number field", {"block_number": block["number"]}),
                        ("block_identifier field", {"block_identifier": {
                            "number": block["number"], "hash": block["hash"]}})):
                    out.append(row(host, "HTTP API", f"{path[1:]}, {shape}", block,
                                   http(path, extra), head))
    return out


def multisig_constructor(bytecode):
    """(owners, required) from the ABI-encoded tail of MultiSigWallet creation code:
    offset 0x40, required, owner count, then exactly that many addresses to the end."""
    for n in range(1, 51):
        words = [bytecode[len(bytecode) - 64 * (n + 3 - i):][:64] for i in range(n + 3)]
        if len(bytecode) >= 64 * (n + 3) and int(words[0], 16) == 0x40 \
                and int(words[2], 16) == n and all(w[:22] == "0" * 22 for w in words[3:]):
            return [tron_b58(w) for w in words[3:]], int(words[1], 16)
    raise RuntimeError("no MultiSigWallet constructor arguments at the end of the creation code")


WALLET_GOVERNANCE_CALLS = ("addOwner(address)", "removeOwner(address)",
                           "replaceOwner(address,address)", "changeRequirement(uint256)")
TOKEN_GOVERNANCE_CALLS = ("transferOwnership(address)", "deprecate(address)")


def tron_self_call_gate(tg, wallet, signer):
    """Simulate each governance function of the wallet called by the wallet and by a signer."""
    import base58

    def word(address):
        return base58.b58decode(address)[1:21].hex().rjust(64, "0")
    topics = {topic0(TRON_SIGNATURES[name])[2:]: name for name in TRON_GOVERNANCE["wallet"]}
    out = []
    for sig, parameter in zip(WALLET_GOVERNANCE_CALLS, (
            word(TRON_USDT), word(signer), word(signer) + word(TRON_USDT), "1".rjust(64, "0"))):
        row = {"function": sig}
        for who, caller in (("as_wallet", wallet), ("as_signer", signer)):
            d = tg.request("gate", "/wallet/triggerconstantcontract", {
                "owner_address": caller, "contract_address": wallet, "function_selector": sig,
                "parameter": parameter, "visible": True}, need="transaction")
            row[who] = {"reverted": d["transaction"]["ret"][0].get("ret") == "FAILED",
                        "events": [topics[log["topics"][0]] for log in d.get("logs", [])]}
        out.append(row)
    return out


def tron_wallet_calls(tg, wallet, span, days=90):
    """Every transaction sent to the wallet in `span`, from Tronscan's transaction index."""
    calls, windows, low = {}, [], span[0]
    while low < span[1]:
        high, start, rows = min(low + days * 86400, span[1]), 0, 0
        while True:
            if start >= 10000:
                raise RuntimeError(f"Tronscan row cap reached between {utc(low)} and {utc(high)}")
            page = tg.request(
                "ledger", f"{TRONSCAN}/api/contracts/transaction?sort=-timestamp&limit=50"
                f"&start={start}&contract={wallet}&start_timestamp={low * 1000}"
                f"&end_timestamp={high * 1000}", need="data")["data"]
            if not page:
                break
            calls.update((r["txHash"], r) for r in page)
            start, rows = start + 50, rows + len(page)
        windows.append({"from": utc(low), "to": utc(high), "requests": start // 50 + 1,
                        "rows": rows, "ended_on_empty_page": True})
        low = high  # the boundary second is asked twice; rows are keyed by hash
    return calls, windows


def tron_wallet_ledger(calls, windows, wallet, known, replayed):
    """Completeness of the governance events from the transactions sent to the wallet.

    A wallet governance event needs a call from the wallet to itself, and the wallet calls
    out only when it executes a submission; so the submissions whose destination is the
    wallet bound the governance events without relying on any event index."""
    import base58
    raw = {"wallet": base58.b58decode(wallet)[1:21].hex(),
           "token": base58.b58decode(TRON_USDT)[1:21].hex()}

    ok = {h: r for h, r in calls.items() if r["contractRet"] == "SUCCESS" and not r["revert"]}
    submitted = {r["tx_hash"]: int(r["tx_id_param"]) for r in known if r["event"] == "Submission"}
    executed = {int(r["tx_id_param"]): r["tx_hash"] for r in known if r["event"] == "Execution"}
    names = {sel(sig)[2:]: sig for sig in WALLET_GOVERNANCE_CALLS + TOKEN_GOVERNANCE_CALLS}
    in_ledger = {h for h, r in ok.items()
                 if r["methodId"] == sel("submitTransaction(address,uint256,bytes)")[2:]}
    to_wallet, token_changes = [], 0
    for h in sorted(in_ledger):
        data = ok[h]["call_data"][8:]
        inner = data[2 * int(data[128:192], 16) + 64:]
        if data[24:64] == raw["wallet"]:
            number = submitted.get(h)
            to_wallet.append({"transaction": h, "transaction_id": number,
                              "call": names.get(inner[:8], "0x" + inner[:8]),
                              # only these four functions write the owner set or the quorum
                              "governance": names.get(inner[:8]) in WALLET_GOVERNANCE_CALLS,
                              "arguments": ["0x" + inner[8 + 64 * i:72 + 64 * i][24:]
                                            for i in range((len(inner) - 8) // 64)],
                              "executed_in": executed.get(number)})
        token_changes += data[24:64] == raw["token"] and inner[:8] in names
    direct = sorted(h for h, r in ok.items() if r["methodId"] in names)
    event_txs = {r["tx_hash"] for r in known}
    out = {
        "source": f"{TRONSCAN}/api/contracts/transaction",
        "windows": windows,
        "transactions": len(calls),
        "successful_by_method": dict(sorted(collections.Counter(
            r["methodName"] or r["methodId"] for r in ok.values()).items())),
        "event_transactions_in_data": len(event_txs),
        "event_transactions_found": len(event_txs & set(ok)),
        "submissions_in_data": len(submitted),
        "submissions_found": len(set(submitted) & in_ledger),
        "submissions_only_in_ledger": len(in_ledger - set(submitted)),
        "submissions_to_the_wallet_itself": to_wallet,
        "submissions_changing_token_owner_or_deprecating": token_changes,
        "successful_direct_governance_calls": len(direct),
    }
    out["holds"] = (
        event_txs <= set(ok) and set(submitted) == in_ledger and not direct and not token_changes
        and {c["executed_in"] for c in to_wallet if c["governance"] and c["executed_in"]}
        == {e["transaction"] for e in replayed if e["contract"] == wallet})
    return out


def tron_observed_behaviour(calls, pinned, since_block, owners, required, last=1000):
    """What the wallet's own ledger shows in use up to the block: who submitted and
    confirmed, how many confirmations stood at each execution, and that the token took the
    wallet's addBlackList calls. Event data and the cached transaction list only."""
    import base58
    top, token = pinned["number"], base58.b58decode(TRON_USDT)[1:21].hex()
    events = [r for r in csv.DictReader(open(TRON_WALLET_EVENTS)) if int(r["block"]) <= top]
    acts = collections.defaultdict(list)
    for r in csv.DictReader(open(TRON_CONFIRMATIONS)):
        if int(r["block"]) <= top and r["event"] in ("Confirmation", "Revocation"):
            acts[int(r["tx_id"])].append(r)
    listed = {(r["address"], r["tx_hash"]) for r in csv.DictReader(open(TRON_SNAPSHOT))
              if r["event"] == "AddedBlackList"}
    submitted = {int(r["tx_id_param"]): r for r in events if r["event"] == "Submission"}
    executed = {int(r["tx_id_param"]): r for r in events if r["event"] == "Execution"}
    failed = {int(r["tx_id_param"]) for r in events if r["event"] == "ExecutionFailure"}

    def over(ids, rule):
        actors = {}
        standing, senders, late, above, blacklist, taken = collections.Counter(), 0, 0, [], [], 0
        for i in ids:
            for c in acts[i]:
                who = actors.setdefault(tron_b58(c["signer"]), collections.Counter())
                # submitTransaction confirms for its sender in the same transaction
                who["submissions"] += (c["event"] == "Confirmation"
                                       and c["tx_hash"] == submitted[i]["tx_hash"])
                who[c["event"].lower() + "s"] += 1
                senders += calls[c["tx_hash"]]["ownAddress"] == tron_b58(c["signer"])
            if i not in executed:
                continue
            now = set()
            for c in sorted(acts[i], key=lambda c: (int(c["block"]), int(c["event_index"]))):
                if int(c["block"]) > int(executed[i]["block"]):
                    late += 1
                elif c["event"] == "Confirmation":
                    now.add(c["signer"])
                else:
                    now.discard(c["signer"])
            standing[len(now)] += 1
            if len(now) > required:
                above.append({"proposal": i, "standing": len(now),
                              "after_failed_execution": i in failed})
            data = calls[submitted[i]["tx_hash"]]["call_data"][8:]
            inner = data[2 * int(data[128:192], 16) + 64:]
            if data[24:64] == token and inner[:8] == sel("addBlackList(address)")[2:]:
                blacklist.append((int(executed[i]["block"]), i, "0x" + inner[32:72]))
                taken += (blacklist[-1][2], executed[i]["tx_hash"]) in listed
        done = [i for i in ids if i in executed]
        newest = max(blacklist, default=None)
        return {
            "rule": rule,
            "proposals": len(ids), "executed": len(done),
            "proposal_ids": [min(ids), max(ids)],
            "submission_blocks": [min(int(submitted[i]["block"]) for i in ids),
                                  max(int(submitted[i]["block"]) for i in ids)],
            "execution_blocks": [min(int(executed[i]["block"]) for i in done),
                                 max(int(executed[i]["block"]) for i in done)],
            "actors": {a: dict(sorted(n.items())) for a, n in sorted(actors.items())},
            "actors_outside_derived_owner_set": sorted(set(actors) - set(owners)),
            "actors_equal_derived_owner_set": set(actors) == set(owners),
            "signer_actions": sum(len(acts[i]) for i in ids),
            "signer_is_transaction_sender": senders,
            "confirmations_standing_at_execution": {
                str(k): v for k, v in sorted(standing.items())},
            "executed_at_threshold": standing[required],
            "executed_below_threshold": sum(v for k, v in standing.items() if k < required),
            "executed_above_threshold": above,
            "signer_actions_after_execution_block": late,
            "executed_after_a_failed_execution": sum(1 for i in done if i in failed),
            "executed_after_a_revocation": sum(
                1 for i in done if any(c["event"] == "Revocation" for c in acts[i])),
            "add_blacklist": {
                "executed": len(blacklist), "token_event_in_execution_transaction": taken,
                "last": newest and {
                    "proposal": newest[1], "address": newest[2], "block": newest[0],
                    "transaction": executed[newest[1]]["tx_hash"],
                    "utc": utc(executed[newest[1]]["ts"])}},
        }

    by_execution = sorted(executed, key=lambda i: (int(executed[i]["block"]), i))
    ranges = {
        "last_executed": over(by_execution[-last:], f"the last {last} proposals executed at or "
                              f"before block {top}, in order of execution block"),
        "since_last_governance_event": over(
            [i for i in submitted if int(submitted[i]["block"]) > since_block],
            f"every proposal submitted after block {since_block}, the last governance event, "
            f"and at or before block {top}"),
    }
    return {
        "claim": "the derived owners and threshold are the ones the wallet's ledger shows in "
        "use up to the block",
        "sources": [TRON_WALLET_EVENTS, TRON_CONFIRMATIONS, TRON_SNAPSHOT,
                    f"{TRONSCAN}/api/contracts/transaction (call data and sender)"],
        "rule": "an actor is the signer of a Confirmation or Revocation event; the submitter "
        "is the signer of the Confirmation logged in the submission transaction; "
        "confirmations standing at an execution are the proposal's confirmations less its "
        "revocations in blocks up to the execution block; an addBlackList proposal is a "
        "submission whose destination is the token and whose call is addBlackList(address), "
        "and the token took it if its AddedBlackList event for that address is in the "
        "wallet's execution transaction",
        "derived_owner_set": list(owners), "derived_threshold": required,
        "ranges": ranges,
        "holds": all(
            r["proposals"] and not r["actors_outside_derived_owner_set"]
            and r["executed_at_threshold"] == r["executed"] and not r["executed_above_threshold"]
            and r["signer_is_transaction_sender"] == r["signer_actions"]
            and not r["signer_actions_after_execution_block"]
            and 0 < r["add_blacklist"]["executed"]
            == r["add_blacklist"]["token_event_in_execution_transaction"]
            for r in ranges.values()),
    }


def tron_blacklist_gate(tg, wallet, signer, former_owner):
    """Simulate addBlackList on the token from its owner wallet and from three accounts that
    are not the owner. Constant calls at head state: nothing is signed or broadcast."""
    import base58
    sig, logged = "addBlackList(address)", topic0("AddedBlackList(address)")[2:]
    parameter = base58.b58decode(former_owner)[1:21].hex().rjust(64, "0")
    before, calls = tg.head("blacklist-gate-before"), []
    for role, caller in (("owner wallet", wallet), ("signer of the owner wallet", signer),
                         ("former owner (deployer)", former_owner),
                         ("unrelated address", TRON_ANY)):
        d = tg.request("blacklist-gate", "/wallet/triggerconstantcontract", {
            "owner_address": caller, "contract_address": TRON_USDT, "function_selector": sig,
            "parameter": parameter, "visible": True}, need="transaction")
        calls.append({"role": role, "caller": caller,
                      "reverted": d["transaction"]["ret"][0].get("ret") == "FAILED",
                      "events": ["AddedBlackList" for log in d.get("logs", [])
                                 if log["topics"][0] == logged]})
    after = tg.head("blacklist-gate-after")
    return {
        "claim": "addBlackList on the token runs only when the caller is the token's owner",
        "contract": TRON_USDT, "function": sig, "selector": sel(sig), "parameter": parameter,
        "endpoint": TRON_API + "/wallet/triggerconstantcontract", "broadcast": False,
        "state": "head", "block_before": before, "block_after": after, "calls": calls,
        "holds": [c["reverted"] for c in calls] == [False, True, True, True]
        and calls[0]["events"] == ["AddedBlackList"] and not any(c["events"] for c in calls[1:]),
    }


def tron_reconstruction(tg, rec, late_events, index_head):
    """The Tron configuration at a stated block as a derived fact: constructor arguments of
    the creation transactions, then every governance event replayed up to that block."""
    import base58
    wallet = rec["owner"]
    known = {"wallet": list(csv.DictReader(open(TRON_WALLET_EVENTS))),
             "token": list(csv.DictReader(open(TRON_SNAPSHOT)))}
    last = max(known["wallet"], key=lambda r: int(r["block"]))
    pinned = tg.block(int(last["block"]))
    if pinned["timestamp"] != int(last["ts"]):
        raise RuntimeError("the last wallet event of the data is not in the pinned block")
    contracts = {"wallet": wallet, "token": TRON_USDT}
    raw = {where: base58.b58decode(a)[1:21].hex() for where, a in contracts.items()}

    made, code, at_head = {}, {}, {}
    for where, contract in contracts.items():
        txid = tg.request("creator", f"{TRONSCAN}/api/contract?contract={contract}"
                          )["data"][0]["creator"]["txHash"]
        tx = tg.request("creation", "/wallet/gettransactionbyid", {"value": txid, "visible": True})
        info = tg.request("creation", "/wallet/gettransactioninfobyid",
                          {"value": txid, "visible": True})
        value = tx["raw_data"]["contract"][0]["parameter"]["value"]
        # The hash comes from an explorer index; the full node must name this contract for it.
        if info.get("contract_address") != contract or info["receipt"]["result"] != "SUCCESS":
            raise RuntimeError(f"{txid} did not create {contract}")
        made[where] = {"transaction": txid, "block": info["blockNumber"],
                       "utc": utc(info["blockTimeStamp"] // 1000),
                       "deployer": value["owner_address"]}
        code[where] = value["new_contract"]["bytecode"]
        now = tg.request("code", "/wallet/getcontractinfo", {"value": contract, "visible": True},
                         need="runtimecode")
        # A simulation runs the code at head: it must be the code this transaction deployed.
        at_head[where] = {"runtime_bytes": len(now["runtimecode"]) // 2,
                          "code_hash": now["contract_state"].get("code_hash")
                          or now["smart_contract"].get("code_hash"),
                          "is_in_creation_code": now["runtimecode"] in code[where]}

    def one(contract, name, order, span):
        return tg.request("canary", f"/v1/contracts/{contract}/events?event_name={name}"
                          f"&only_confirmed=true&order_by=block_timestamp,{order}&limit=1"
                          f"&min_block_timestamp={span[0] * 1000}"
                          f"&max_block_timestamp={span[1] * 1000}")["data"]

    replayed, canaries, ends = [], [], {}
    for where, contract in contracts.items():
        start = tg.block(made[where]["block"])["timestamp"]
        span = (start, pinned["timestamp"])
        for name in TRON_GOVERNANCE[where]:
            replayed += [{"contract": contract, "event": name, "block": e["block_number"],
                          "utc": utc(e["block_timestamp"] // 1000),
                          "transaction": e["transaction_id"], "log_index": e["event_index"],
                          "values": {k: v for k, v in e["result"].items() if not k.isdigit()}}
                         for e in tg.events(contract, name, span)]
        # Known events of our data at both ends of the request range, from the same index.
        for end, order, name in (("low", "asc", "Submission" if where == "wallet"
                                  else "AddedBlackList"),
                                 ("high", "desc", "Execution" if where == "wallet"
                                  else "AddedBlackList")):
            rows = [r for r in known[where] if r["event"] == name]
            edge = (min if end == "low" else max)(int(r["block"]) for r in rows)
            got = one(contract, name, order, span)
            canaries.append({
                "contract": contract, "end": end, "event": name, "block": edge,
                "request_range_blocks": [made[where]["block"], pinned["number"]],
                "returned": bool(got) and got[0]["block_number"] == edge and
                got[0]["transaction_id"] in {r["tx_hash"] for r in rows
                                             if int(r["block"]) == edge}})
            ends[where, end] = (name, edge)
    replayed.sort(key=lambda e: (e["block"], e["log_index"]))

    # Second data path: the full node's receipt of each transaction, not the event index.
    governance = {name: topic0(TRON_SIGNATURES[name])[2:]
                  for names in TRON_GOVERNANCE.values() for name in names}
    receipts_match = True
    for txid in sorted({e["transaction"] for e in replayed}):
        info = tg.request("receipt", "/wallet/gettransactioninfobyid", {"value": txid})
        mine = [e for e in replayed if e["transaction"] == txid]
        logs = [log for log in info.get("log", []) if log["topics"][0] in governance.values()]
        receipts_match &= info.get("blockNumber") == mine[0]["block"] and sorted(
            (log["address"], log["topics"][0]) for log in logs) == sorted(
            (raw["wallet" if e["contract"] == wallet else "token"], governance[e["event"]])
            for e in mine) and all(
            any(v[2:] in "".join(log["topics"][1:]) + log.get("data", "") for log in logs)
            for e in mine for v in e["values"].values())
    earlier = {(r["event"], int(r["block"]), r["tx_hash"]) for r in known["wallet"]
               if r["event"] in TRON_GOVERNANCE["wallet"]}
    # Node-level log filters as a further source: the same canary rule decides.
    node_logs = []
    for url in TRON_LOG_HOSTS:
        seen = {}
        for end in ("low", "high"):
            name, edge = ends["wallet", end]
            d = tg.request("node-logs", url, {
                "jsonrpc": "2.0", "id": 1, "method": "eth_getLogs",
                "params": [{"address": "0x" + raw["wallet"], "fromBlock": hex(edge),
                            "toBlock": hex(edge),
                            "topics": [topic0(TRON_SIGNATURES[name])]}]}, soft=True)
            seen[end] = bool(d.get("result")) if isinstance(d.get("result"), list) else False
        node_logs.append({"host": urllib.parse.urlparse(url).netloc, "request": "eth_getLogs",
                          "low_canary_returned": seen["low"], "high_canary_returned": seen["high"],
                          "accepted": all(seen.values())})

    # Replay. replaceOwner logs a removal then an addition and writes in place; removeOwner
    # moves the last owner into the gap; addOwner appends.
    owners, required = multisig_constructor(code["wallet"])
    initial = {"owners": list(owners), "required": required}
    token_owner, deprecated = made["token"]["deployer"], False
    for i, e in enumerate(replayed):
        value = next(iter(e["values"].values()))
        swap = i + 1 < len(replayed) and replayed[i + 1]["event"] == "OwnerAddition" \
            and replayed[i + 1]["transaction"] == e["transaction"]
        if e["event"] == "OwnerRemoval" and swap:
            owners[owners.index(tron_b58(value))] = None
        elif e["event"] == "OwnerRemoval":
            owners[owners.index(tron_b58(value))] = owners[-1]
            owners.pop()
        elif e["event"] == "OwnerAddition" and None in owners:
            owners[owners.index(None)] = tron_b58(value)
        elif e["event"] == "OwnerAddition":
            owners.append(tron_b58(value))
        elif e["event"] == "RequirementChange":
            required = int(value)
        elif e["event"] == "OwnershipTransferred":
            if tron_b58(e["values"]["previousOwner"]) != token_owner:
                raise RuntimeError("an ownership transfer does not start from the replayed owner")
            token_owner = tron_b58(e["values"]["newOwner"])
        elif e["event"] == "Deprecate":
            deprecated = True

    flag_before = tg.head("flag-before")
    flag = int(tg.constant(TRON_USDT, "deprecated()"), 16) != 0
    flag_after = tg.head("flag-after")
    gate = tron_self_call_gate(tg, wallet, rec["signers"][0])
    # Each place the code logs a governance event is a PUSH32 of its topic.
    sites = {"in_creation_code": {name: code["wallet"].count("7f" + governance[name])
                                  for name in TRON_GOVERNANCE["wallet"]},
             "in_the_gated_functions": {name: sum(g["as_wallet"]["events"].count(name)
                                                   for g in gate)
                                        for name in TRON_GOVERNANCE["wallet"]}}
    sites["equal"] = sites["in_creation_code"] == sites["in_the_gated_functions"]
    calls, windows = tron_wallet_calls(
        tg, wallet, (tg.block(made["wallet"]["block"])["timestamp"], pinned["timestamp"]))
    return {
        "claim": "owner set, quorum, token owner and deprecation flag at this block, derived "
        "from the creation transactions and the governance events up to it",
        "block": pinned,
        "block_rule": f"block of the last wallet event in {TRON_WALLET_EVENTS}",
        "wallet": {"address": wallet, "creation": made["wallet"], "constructor": initial,
                   "code_at_head": at_head["wallet"], "owners": owners, "required": required},
        "token": {"address": TRON_USDT, "creation": made["token"],
                  "constructor_owner": made["token"]["deployer"], "owner": token_owner,
                  "code_at_head": at_head["token"], "deprecated": deprecated,
                  "deprecated_head_read": {"value": flag, "block_before": flag_before["number"],
                                           "block_after": flag_after["number"],
                                           "utc": flag_after["utc"]}},
        "events_replayed": replayed,
        "unchanged_from_block": replayed[-1]["block"] if replayed else None,
        "unchanged_through_block": index_head if not late_events else None,
        "event_completeness": {
            "rule": "the index that is asked for governance events must return a known event "
            "of our data at each end of the same request range",
            "canaries": canaries,
            "full_node_receipts_match": receipts_match,
            "earlier_capture_match": earlier == {
                (e["event"], e["block"], e["transaction"]) for e in replayed
                if e["contract"] == wallet},
            "node_log_filters": node_logs,
            "self_call_gate": gate,
            "event_emission_sites": sites,
            "wallet_call_ledger": tron_wallet_ledger(calls, windows, wallet, known["wallet"],
                                                     replayed),
        },
        "equals_head_read": {"signers": owners == rec["signers"],
                             "required": required == rec["required"],
                             "owner": token_owner == rec["owner"], "deprecated": deprecated == flag},
        "observed_behaviour": tron_observed_behaviour(
            calls, pinned, replayed[-1]["block"], owners, required),
    }


# ---- Tron: the verified source, our own compilation of it, and where it writes authority state
TRON_SOLC_RELEASE = ("https://github.com/tronprotocol/solidity/releases/download/"
                     "0.4.25_Odyssey_v3.2.3/")
TRON_SOLC_ZIP = "tron-solidity-linux_0.4.25_Odyssey_v3.2.3.zip"
TRON_SOURCE_DIR = "data/authority/tron_source"
# State that decides who may freeze, with the gate and the events a write must carry.
TRON_AUTHORITY_STATE = {
    "wallet": {"contract": "MultiSigWallet", "file": "MultiSigWallet.sol", "gate": "onlyWallet",
               "state": {"isOwner": ("OwnerAddition", "OwnerRemoval"),
                         "owners": ("OwnerAddition", "OwnerRemoval"),
                         "required": ("RequirementChange",)},
               "counter": "transactionCount"},
    "token": {"contract": "TetherToken", "file": "TetherToken.sol", "gate": "onlyOwner",
              "state": {"owner": ("OwnershipTransferred",), "deprecated": ("Deprecate",),
                        "upgradedAddress": ("Deprecate",),
                        "isBlackListed": ("AddedBlackList", "RemovedBlackList")}}}
CODE_OPCODES = {"SSTORE": 0x55, "CALL": 0xf1, "CALLCODE": 0xf2, "DELEGATECALL": 0xf4,
                "CREATE": 0xf0, "CREATE2": 0xf5, "SELFDESTRUCT": 0xff}
CODE_REPLACING = ("CALLCODE", "DELEGATECALL", "CREATE", "CREATE2", "SELFDESTRUCT")
# `new T(` creates a contract; `new T[](` only allocates memory.
SOURCE_REPLACING = {"delegatecall": r"\bdelegatecall\b", "callcode": r"\bcallcode\b",
                    "selfdestruct": r"\b(?:selfdestruct|suicide)\b", "assembly": r"\bassembly\b",
                    "contract creation": r"\bnew\s+\w+\s*\("}
METADATA_MARK = "a165627a7a72305820"  # CBOR head of the solc 0.4 metadata hash


def _block_end(text, start):
    depth = 0
    for i in range(start, len(text)):
        depth += (text[i] == "{") - (text[i] == "}")
        if depth == 0:
            return i
    raise RuntimeError("unbalanced braces in the source")


def solidity_contracts(files):
    """Contracts of pre-0.5 Solidity sources, comments blanked so that offsets stay lines."""
    out = {}
    for name, text in files.items():
        clean = re.sub(r"//[^\n]*|/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)),
                       text, flags=re.S)
        for m in re.finditer(r"\b(?:contract|library|interface)\s+(\w+)(?:\s+is\s+([^{]+))?\s*\{",
                             clean):
            end, functions = _block_end(clean, m.end() - 1), []
            body = clean[m.end():end]
            for f in re.finditer(r"\b(function|modifier)\b\s*(\w*)\s*\(", body):
                opens = re.search(r"[{;]", body[f.end():])
                at = f.end() + opens.start()
                if body[at] == ";" or body.count("{", 0, f.start()) != body.count("}", 0, f.start()):
                    continue
                functions.append({
                    "kind": f.group(1), "name": f.group(2),
                    "header": " ".join(body[f.start():at].split()),
                    "line": clean.count("\n", 0, m.end() + f.start()) + 1,
                    "body": body[at + 1:_block_end(body, at)],
                    "body_line": clean.count("\n", 0, m.end() + at + 1) + 1})
            out[m.group(1)] = {"file": name, "functions": functions,
                               "bases": [b.strip() for b in (m.group(2) or "").split(",") if b.strip()],
                               "events": re.findall(r"\bevent\s+(\w+)\s*\(", body)}
    return out


def _statements(body):
    """(offset, text) of each statement at the top level of a function body."""
    out, depth, paren, start = [], 0, 0, 0
    for i, ch in enumerate(body):
        paren += (ch in "([") - (ch in ")]")
        depth += (ch == "{") - (ch == "}")
        if not depth and not paren and ch in ";}":
            out.append((start, body[start:i + 1]))
            start = i + 1
    return out


def authority_writes(files, spec):
    """Every statement of the deployed contract that writes the state in `spec`, with the
    function, its guards and the events that function always logs."""
    contracts = solidity_contracts(files)
    linear, queue = [], [spec["contract"]]
    while queue:
        name = queue.pop(0)
        if name not in linear:
            linear.append(name)
            queue += contracts[name]["bases"]
    functions = [dict(f, contract=name, file=contracts[name]["file"])
                 for name in linear for f in contracts[name]["functions"]]
    modifiers = {f["name"]: " ".join(re.findall(r"require\s*\((.*?)\)\s*;", f["body"], re.S))
                 for f in functions if f["kind"] == "modifier"}
    events = [e for name in linear for e in contracts[name]["events"]]
    index = r"(?:\[(?:[^\[\]]|\[[^\[\]]*\])*\])*"
    tracked = [*spec["state"], *([spec["counter"]] if "counter" in spec else [])]
    writes, pointers = [], []
    for f in functions:
        if f["kind"] != "function":
            continue
        always = [e for e in events for _, text in _statements(f["body"])
                  if re.match(rf"\s*(?:emit\s+)?{e}\s*\(", text)]
        calls = sorted({g["name"] for g in functions if g["name"] and g is not f and re.search(
            rf"(?<![\w.]){g['name']}\s*\(", f["body"]) and g["kind"] == "function"})
        for m in re.finditer(r"\bstorage\s+\w+\s*=[^;]*;", f["body"]):
            pointers.append({"function": f["name"], "file": f["file"],
                             "line": f["body_line"] + f["body"].count("\n", 0, m.start()),
                             "statement": " ".join(m.group(0).split())})
        for name in tracked:
            if re.search(rf"\b{name}\b", f["header"].split("(", 1)[1].split(")")[0]):
                continue  # a parameter of that name shadows the state variable
            for m in re.finditer(rf"(?<![\w.]){name}\b{index}\s*(?:(?:\.length\s*)?(?:=(?!=)|\+=|-=|"
                                 rf"\+\+|--)|\.push\s*\()|\bdelete\s+{name}\b", f["body"]):
                end = f["body"].index(";", m.start())
                constructor = f["name"] == f["contract"]
                writes.append({
                    "state": name, "function": f["name"], "contract": f["contract"],
                    "file": f["file"], "line": f["body_line"] + f["body"].count("\n", 0, m.start()),
                    "statement": " ".join(f["body"][m.start():end + 1].split()),
                    "function_line": f["line"], "declaration": f["header"],
                    "constructor": constructor,
                    "guards": [{"modifier": g, "requires": modifiers[g]} for g in modifiers
                               if re.search(rf"\b{g}\b", f["header"].split(")", 1)[1])],
                    "always_emits": always, "calls": calls})
    text = "\n".join(re.sub(r"//[^\n]*|/\*.*?\*/", "", files[contracts[name]["file"]], flags=re.S)
                     for name in linear)
    return {"contracts": linear, "writes": sorted(writes, key=lambda w: (w["file"], w["line"])),
            "storage_pointers": pointers,
            "source_keywords": {word: len(re.findall(pattern, text))
                                for word, pattern in SOURCE_REPLACING.items()}}


def opcode_census(code):
    """Opcodes of runtime code by a linear sweep that skips PUSH data, metadata tail left out."""
    raw, seen, i = bytes.fromhex(code[:code.rfind(METADATA_MARK)]), collections.Counter(), 0
    while i < len(raw):
        seen[raw[i]] += 1
        i += 1 + (raw[i] - 0x5f if 0x60 <= raw[i] <= 0x7f else 0)
    return {name: seen[op] for name, op in CODE_OPCODES.items()}


def tron_compile(tg, sources):
    """Runtime code of each contract from the compiler release its verification names, run in
    a container without network. Cached like a provider response: a replay does not compile."""
    import subprocess
    import tempfile
    import zipfile
    hashes = {where: {n: hashlib.sha256(t.encode()).hexdigest() for n, t in files.items()}
              for where, files in sources.items()}
    ck = json.dumps(["compile", TRON_SOLC_RELEASE + TRON_SOLC_ZIP, hashes], sort_keys=True)
    hit = tg.cache.get(ck)
    if hit is not None:
        return hit["response"]
    if tg.offline:
        sys.exit("--offline: no cached compilation of the Tron sources")

    def get(name):
        req = urllib.request.Request(TRON_SOLC_RELEASE + name, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    archive, listed = get(TRON_SOLC_ZIP), get("md5.txt").decode()
    md5 = hashlib.md5(archive).hexdigest()
    if md5 not in listed:
        raise RuntimeError("the compiler archive is not the one its release lists")
    out = {"compiler": {"release": TRON_SOLC_RELEASE + TRON_SOLC_ZIP, "md5": md5,
                        "md5_listed_by_release": True,
                        "sha256": hashlib.sha256(archive).hexdigest()}, "runtime": {}}
    with tempfile.TemporaryDirectory() as tmp:
        zipfile.ZipFile(io.BytesIO(archive)).extract("solc-static-linux", tmp)
        os.chmod(f"{tmp}/solc-static-linux", 0o755)
        run = ["docker", "run", "--rm", "--network", "none", "--platform", "linux/amd64",
               "-v", f"{tmp}:/w:ro", "alpine:3.19", "/w/solc-static-linux"]
        out["compiler"]["version"] = subprocess.run(
            run + ["--version"], capture_output=True, text=True, check=True
        ).stdout.strip().splitlines()[-1]
        out["compiler"]["command"] = " ".join(run[:7] + run[9:]) + " --bin-runtime <main file>"
        for where, files in sources.items():
            spec = TRON_AUTHORITY_STATE[where]
            os.makedirs(f"{tmp}/{where}")
            for name, text in files.items():
                with open(f"{tmp}/{where}/{name}", "w", newline="") as f:
                    f.write(text)
            listing = subprocess.run(run + ["--bin-runtime", f"/w/{where}/{spec['file']}"],
                                     capture_output=True, text=True, check=True).stdout
            out["runtime"][where] = re.search(
                rf"=======[^\n]*:{spec['contract']} =======\n[^\n]*\n([0-9a-f]+)", listing).group(1)
    tg.cache.put(ck, {"fetched_utc": utc(time.time()), "response": out})
    return out


# The co-author's implementation, shipped under this directory at its pinned upstream commit.
INDEPENDENT_DIR, INDEPENDENT_ENV = "independent", "INDEPENDENT_SRC"
INDEPENDENT_PIN = "results/independent_agreement.json"
INDEPENDENT_SOURCES = "contracts_source/tron"


def tron_second_copy(tg, sources, directory=None):
    """Compare the verified source with the copy in the co-author's implementation, line
    endings aside. Cached, so that a replay does not need that directory."""
    ck = json.dumps(["source-second-copy", {
        where: {n: hashlib.sha256(t.encode()).hexdigest() for n, t in files.items()}
        for where, files in sources.items()}], sort_keys=True)
    hit = tg.cache.get(ck)
    if hit is not None:
        return hit["response"]
    if tg.offline:
        sys.exit("--offline: no cached comparison of the Tron sources with the second copy")
    root = directory or os.environ.get(INDEPENDENT_ENV) or INDEPENDENT_DIR
    if not os.path.isdir(f"{root}/{INDEPENDENT_SOURCES}"):
        sys.exit(f"no {INDEPENDENT_SOURCES} under {root}: name the implementation's directory "
                 f"with --independent or {INDEPENDENT_ENV}; the comparison is not skipped")
    pin = json.load(open(INDEPENDENT_PIN))["upstream"]
    out = {"repository": pin["repository"], "commit": pin["commit"],
           "directory": INDEPENDENT_SOURCES, "rule": "equal after CRLF is read as LF",
           "files": {}}
    for where, files in sources.items():
        for name, text in sorted(files.items()):
            path = f"{root}/{INDEPENDENT_SOURCES}/{name}"
            out["files"][f"{where}/{name}"] = os.path.exists(path) and open(
                path, newline="").read().replace("\r\n", "\n") == text.replace("\r\n", "\n")
    tg.cache.put(ck, {"fetched_utc": utc(time.time()), "response": out})
    return out


def tron_source_closure(tg, rebuilt, independent=None):
    """Whether the deployed code can change the owner set, the quorum, the token owner or the
    forwarding flag other than through functions that log the governance events."""
    import base64
    sources, verified, out = {}, {}, {}
    for where in TRON_AUTHORITY_STATE:
        contract = rebuilt[where]["address"]
        d = tg.request("verified-source", f"{TRONSCAN}/api/solidity/contract/info",
                       {"contractAddress": contract}, need="data")["data"]
        sources[where] = {f["name"]: base64.b64decode(f["code"]).decode()
                          for f in d["contract_code"]}
        verified[where] = {"endpoint": f"{TRONSCAN}/api/solidity/contract/info",
                           "contract_name": d["contract_name"], "compiler": d["compiler"],
                           "optimizer": bool(d["optimizer"]), "status": d["status"]}
    compiled = tron_compile(tg, sources)
    second = tron_second_copy(tg, sources, independent)
    for where, spec in TRON_AUTHORITY_STATE.items():
        contract, files = rebuilt[where]["address"], sources[where]
        os.makedirs(f"{TRON_SOURCE_DIR}/{where}", exist_ok=True)
        for name, text in files.items():
            path = f"{TRON_SOURCE_DIR}/{where}/{name}"
            if not os.path.exists(path) or open(path, newline="").read() != text:
                with open(path, "w", newline="") as f:
                    f.write(text)
        chain = tg.request("code", "/wallet/getcontractinfo", {"value": contract, "visible": True},
                           need="runtimecode")["runtimecode"]
        creation = tg.request("creation", "/wallet/gettransactionbyid", {
            "value": rebuilt[where]["creation"]["transaction"], "visible": True})[
            "raw_data"]["contract"][0]["parameter"]["value"]["new_contract"]["bytecode"]
        mine = compiled["runtime"][where]
        cut, own = chain.rfind(METADATA_MARK), mine.rfind(METADATA_MARK)
        tail = chain[cut + len(mine) - own:]
        found = authority_writes(files, spec)
        census = opcode_census(chain)
        outside = [w for w in found["writes"] if not w["constructor"] and w["state"] in spec["state"]]
        for w in found["writes"]:
            w["required_events"] = list(spec["state"].get(w["state"], ()))
            w["gated"] = any(g["modifier"] == spec["gate"] for g in w["guards"])
            w["logged"] = bool(set(w["required_events"]) & set(w["always_emits"]))
        row = {
            "contract": contract, "source": verified[where],
            "second_copy": {key: second[key] for key in ("repository", "commit", "directory",
                                                         "rule")}
            | {"path": f"{INDEPENDENT_DIR}/{INDEPENDENT_SOURCES}",
               "pinned_by": f"upstream in {INDEPENDENT_PIN}",
               "files_equal": {n.split("/")[1]: same for n, same in second["files"].items()
                               if n.startswith(where + "/")}},
            "files": {name: {"path": f"{TRON_SOURCE_DIR}/{where}/{name}",
                             "sha256": hashlib.sha256(text.encode()).hexdigest()}
                      for name, text in sorted(files.items())},
            "contracts_in_the_deployed_inheritance": found["contracts"],
            "compilation": {
                "compiler": compiled["compiler"],
                "runtime_bytes": {"deployed": len(chain) // 2, "compiled": len(mine) // 2},
                "identical_up_to_metadata_hash": chain[:cut] == mine[:own],
                "metadata_hash": {"deployed": chain[cut + 18:cut + 82],
                                  "compiled": mine[own + 18:own + 82]},
                # Deployed code may run past the compiled length; the excess must end the
                # creation code, where the constructor arguments are.
                "bytes_after_compiled_length": len(tail) // 2,
                "those_bytes_end_the_creation_code": creation.endswith(tail)},
            "code_at_head_is_in_creation_code": rebuilt[where]["code_at_head"]["is_in_creation_code"],
            "opcodes": census,
            "source_keywords": found["source_keywords"],
            "storage_pointers": found["storage_pointers"],
            "writes": found["writes"],
            "writes_without_an_event": [
                {"state": w["state"], "function": w["function"], "file": w["file"],
                 "line": w["line"], "statement": w["statement"],
                 "covered_by": "the creation transaction: " + (
                     "its constructor arguments" if where == "wallet" else
                     "its sender, and a constant initial value")}
                for w in found["writes"] if not w["logged"] and w["state"] in spec["state"]],
        }
        row["checks"] = {
            "compiled_source_is_the_deployed_code":
                row["compilation"]["identical_up_to_metadata_hash"]
                and row["compilation"]["those_bytes_end_the_creation_code"],
            "code_at_head_is_the_creation_code": row["code_at_head_is_in_creation_code"],
            "no_code_replacing_opcode": not any(census[op] for op in CODE_REPLACING),
            "no_code_replacing_keyword": not any(found["source_keywords"].values()),
            "no_storage_pointer_into_this_state": not any(
                re.search(rf"\b{name}\b", p["statement"].split("=", 1)[1])
                for p in found["storage_pointers"] for name in spec["state"]),
            "every_write_outside_the_constructor_is_gated_and_logged":
                bool(outside) and all(w["gated"] and w["logged"] for w in outside),
            "every_unlogged_write_is_in_the_constructor": all(
                w["constructor"] for w in found["writes"]
                if w["state"] in spec["state"] and not w["logged"]),
        }
        if "counter" in spec:
            steps = [w for w in found["writes"] if w["state"] == spec["counter"]]
            (step,) = steps
            row["counter"] = {
                "state": spec["counter"], "writes": steps,
                "only_increments_by_one": step["statement"] == f"{spec['counter']} += 1;",
                "logged_with": step["always_emits"],
                "written_in": step["function"],
                "that_function_is_called_only_by": sorted({
                    f["name"] for f in solidity_contracts(files)[spec["contract"]]["functions"]
                    if re.search(rf"(?<![\w.]){step['function']}\s*\(", f["body"])})}
        row["holds"] = all(row["checks"].values())
        out[where] = row
    return {
        "claim": "in the deployed code the wallet's owner set and quorum and the token's owner "
        "and forwarding flag are written only by the constructor and by gated functions that "
        "log the governance events, so the configuration at a block is the creation "
        "transaction's values updated by those events up to it",
        "rule": "a write is an assignment, increment, decrement, push, length change or delete "
        "of the named state in a contract of the deployed inheritance; a function always "
        "emits an event when the event call is a top-level statement of its body; the gate is "
        "the modifier in the function's declaration",
        **out,
        "holds": all(row["holds"] for row in out.values()),
        "remaining_dependency": "that the event index returns every governance event "
        "(reconstruction.event_completeness), and that the compiler release is the one that "
        "built the deployed code, which the byte-identical runtime code supports; the "
        "metadata hash covers source paths and settings and is not executed",
    }


def _capture_origin(tg, path):
    """Where git first recorded the capture, and how the script of that commit read it.
    Cached, so that a tree without history replays it."""
    import subprocess
    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    ck = json.dumps(["capture-origin", os.path.basename(path), digest])
    hit = tg.cache.get(ck)
    if hit is not None:
        return hit["response"]
    if tg.offline:
        sys.exit("--offline: no cached origin of the unpinned Tron capture")

    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, check=True).stdout
    tracked = OUT_TRON
    commit, date = git("log", "--diff-filter=A", "--format=%H %aI", "--", tracked
                       ).decode().split()[-2:]
    script = git("show", f"{commit}:scripts/survey_issuers.py").decode()
    reader = script[script.index("def tron_call"):script.index("def main")]
    out = {"commit": commit, "path_in_commit": tracked, "author_date": date,
           "date_source": "the committing machine's clock",
           "content_equals_capture": hashlib.sha256(
               git("show", f"{commit}:{tracked}")).hexdigest() == digest,
           "read_by": {"endpoints": sorted(set(re.findall(r"https://[\w./-]+", reader))),
                       "contract_calls": list(dict.fromkeys(
                           re.findall(r'tron_call\(key, \w+, "([^"]+)"\)', reader))),
                       "reads_from_an_event_index": "/events" in reader}}
    tg.cache.put(ck, {"fetched_utc": utc(time.time()), "response": out})
    return out


def tron_earlier_read(tg, rec, rebuilt, governance, index_head, counter):
    """Date the unpinned September capture by the ledger: a read that returned
    transactionCount = n was taken after submission n-1 and before submission n."""
    path = f"{UNPINNED_DIR}/cross_issuer_tron.json"
    earlier, wallet = json.load(open(path)), rec["owner"]
    n, start = earlier["transaction_count"], rebuilt["block"]
    known = max(int(r["tx_id_param"]) for r in csv.DictReader(open(TRON_WALLET_EVENTS))
                if r["event"] == "Submission")
    query = (f"/v1/contracts/{wallet}/events?event_name=Submission&only_confirmed=true"
             f"&order_by=block_timestamp,asc&limit=200&min_block_timestamp={start['timestamp'] * 1000}")
    rows, mark = [], ""
    while not any(int(e["result"]["transactionId"]) >= n for e in rows):
        d = tg.request("earlier-read", query + mark)
        mark = "&fingerprint=" + ((d.get("meta") or {}).get("fingerprint") or "")
        if not d.get("success") or not d["data"]:
            raise RuntimeError(f"no Submission {n} of {wallet} in the event index")
        rows += d["data"]
        if mark.endswith("=") and int(rows[-1]["result"]["transactionId"]) < n:
            raise RuntimeError(f"the event index ends before Submission {n} of {wallet}")
    run = [e for e in rows if known < int(e["result"]["transactionId"]) <= n]
    topic = topic0(TRON_SIGNATURES["Submission"])[2:]
    bounds = []
    for e in run[-2:]:
        number = int(e["result"]["transactionId"])
        info = tg.request("earlier-read", "/wallet/gettransactioninfobyid",
                          {"value": e["transaction_id"]})
        seen = tg.request("earlier-read", f"{TRONSCAN}/api/transaction-info"
                          f"?hash={e['transaction_id']}", soft=True)
        bounds.append({
            "submission": number, "transaction": e["transaction_id"],
            **tg.block(e["block_number"]),
            "full_node_receipt_has_the_submission": info.get("blockNumber") == e["block_number"]
            and any(log["topics"][0] == topic and int(log["topics"][1], 16) == number
                    for log in info.get("log", [])),
            "second_index": {
                "endpoint": f"{TRONSCAN}/api/transaction-info",
                "same_block": seen.get("block") == e["block_number"],
                "call": (seen.get("trigger_info") or {}).get("method"),
                "to_the_wallet": seen.get("toAddress") == wallet,
                "result": seen.get("contractRet")}})
    low, high = bounds
    between = [e for e in governance if start["number"] < e["block"] <= high["number"]]
    origin = _capture_origin(tg, path)
    same = {
        "derived_configuration": {
            "owner": earlier["owner"] == rebuilt["token"]["owner"],
            "required": earlier["required"] == rebuilt["wallet"]["required"],
            "signers": earlier["signers"] == rebuilt["wallet"]["owners"]},
        "later_head_read": {f: earlier[f] == rec[f] for f in ("owner", "required", "signers")}}
    checks = {
        "submissions_are_consecutive_from_the_event_data": [
            int(e["result"]["transactionId"]) for e in run] == list(range(known + 1, n + 1)),
        "bounds_are_in_block_order": low["number"] < high["number"]
        and [e["block_number"] for e in run] == sorted(e["block_number"] for e in run),
        "bounds_confirmed_by_the_full_node": all(
            b["full_node_receipt_has_the_submission"] for b in bounds),
        "bounds_confirmed_by_the_second_index": all(
            b["second_index"]["same_block"] and b["second_index"]["to_the_wallet"]
            and b["second_index"]["result"] == "SUCCESS" for b in bounds),
        "interval_is_after_the_reconstruction_block": low["number"] > start["number"],
        "no_governance_event_up_to_the_upper_bound": not between
        and index_head >= high["number"],
        "values_equal_the_derived_configuration": all(same["derived_configuration"].values()),
        "values_equal_the_later_head_read": all(same["later_head_read"].values()),
        "counter_only_increments": counter["only_increments_by_one"]
        and counter["logged_with"] == ["Submission"],
        "later_head_count_is_higher": rec["transaction_count"] > n,
        "file_is_the_committed_capture": origin["content_equals_capture"],
        "read_by_contract_call_only": not origin["read_by"]["reads_from_an_event_index"],
    }
    return {
        "claim": "the unpinned capture is a state read taken at head inside a block interval "
        "that the ledger dates, shortly after the reconstruction block, and it returned the "
        "derived configuration",
        "capture": {"file": path, "sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(),
                    "transaction_count": n, "owner": earlier["owner"],
                    "required": earlier["required"], "signers": earlier["signers"],
                    "origin": origin},
        "rule": "transactionCount is n from the block of Submission n-1 until the block before "
        "Submission n; an event carries the counter's value before the increment",
        "events": {"endpoint": TRON_API + query.split("?")[0], "event": "Submission",
                   "retrieved_utc": tg.cache.get(json.dumps(["earlier-read", query, None]))[
                       "fetched_utc"],
                   "from_block": start["number"], "last_submission_in_event_data": known,
                   "submissions": [{"submission": int(e["result"]["transactionId"]),
                                    "block": e["block_number"],
                                    "utc": utc(e["block_timestamp"] // 1000),
                                    "transaction": e["transaction_id"]} for e in run]},
        "lower_bound": low, "upper_bound": high,
        "read_interval": {"first_block": low["number"], "last_block": high["number"] - 1,
                          "from_utc": low["utc"], "before_utc": high["utc"],
                          "blocks": high["number"] - low["number"]},
        "after_reconstruction_block": {
            "reconstruction_block": start["number"],
            "blocks": {"at_least": low["number"] - start["number"],
                       "at_most": high["number"] - 1 - start["number"]},
            "hours": {"at_least": round((low["timestamp"] - start["timestamp"]) / 3600, 2),
                      "at_most": round((high["timestamp"] - start["timestamp"]) / 3600, 2)}},
        "equals": same,
        "governance_events_between_reconstruction_and_upper_bound": len(between),
        "governance_event_search_reached_block": index_head,
        "own_clock": {"commit_author_date": origin["author_date"],
                      "inside_the_ledger_interval": low["timestamp"] <= dt.datetime.fromisoformat(
                          origin["author_date"]).timestamp() < high["timestamp"],
                      "note": "the commit date comes from our own clock and is not evidence "
                      "of the read time; the interval above does not use it"},
        "checks": checks, "holds": all(checks.values()),
        "shows": "a read of the owner, the threshold and the signer set by contract call, "
        "taken at head in the stated block interval, equal to the derived configuration",
        "does_not_show": "a read at the reconstruction block; the dating rests on the counter "
        "only incrementing (source_closure.wallet.counter) and on the file being what was "
        "read then",
    }


def survey_tron(offline=False, independent=None):
    """USDT-TRC20's owner wallet, read from TronGrid with the evidence that dates the reading.

    The constant-call endpoint answers at head state only. The reading is therefore bracketed
    by the head block before and after it, and tied to the event-data snapshot by the whole
    history of the events that can change the owner, the signer set or the quorum."""
    import base58
    tg = Tron(offline)
    last = max(csv.DictReader(open(TRON_SNAPSHOT)), key=lambda r: int(r["block"]))
    snapshot = {"block": int(last["block"]), "timestamp": int(last["ts"]),
                "utc": utc(last["ts"]), "source": f"last event in {TRON_SNAPSHOT}"}
    probe = tg.request("historical-probe", "/jsonrpc", {
        "jsonrpc": "2.0", "id": 1, "method": "eth_call",
        "params": [{"to": "0x" + base58.b58decode(TRON_USDT)[1:21].hex(),
                    "data": sel("owner()")}, hex(snapshot["block"])]})

    before = tg.head("before")
    raw = {(TRON_USDT, "owner()"): tg.constant(TRON_USDT, "owner()")}
    owner = tron_b58(raw[TRON_USDT, "owner()"])
    for sig in ("required()", "getOwners()", "transactionCount()", "MAX_OWNER_COUNT()"):
        raw[owner, sig] = tg.constant(owner, sig)
    after = tg.head("after")

    g = raw[owner, "getOwners()"]
    n = int(g[64:128], 16)
    rec = {"token": TRON_USDT, "owner": owner,
           "required": int(raw[owner, "required()"], 16),
           "signers": [tron_b58(g[128 + 64 * i:192 + 64 * i]) for i in range(n)],
           "signer_count": n,
           "transaction_count": int(raw[owner, "transactionCount()"], 16),
           "max_owner_count": int(raw[owner, "MAX_OWNER_COUNT()"], 16),
           # The proposal ledger is public state: anyone can read its counter.
           "proposal_state_is_public": bool(raw[owner, "transactionCount()"])}

    # The event index must have passed the bracket before its silence means anything.
    for attempt in range(60):
        newest = tg.request(f"index-head-{attempt}", f"/v1/contracts/{TRON_USDT}/events"
                            "?only_confirmed=true&limit=1")["data"][0]["block_number"]
        if newest >= after["number"]:
            break
        if tg.live:
            time.sleep(6)
    else:
        raise RuntimeError("the TronGrid event index did not reach the read bracket")
    contracts, events = {"wallet": owner, "token": TRON_USDT}, []
    for where, names in TRON_GOVERNANCE.items():
        for name in names:
            events += [{"contract": contracts[where], "event": name, "block": e["block_number"],
                        "timestamp": e["block_timestamp"] // 1000,
                        "utc": utc(e["block_timestamp"] // 1000),
                        "transaction": e["transaction_id"],
                        "values": {k: v for k, v in e["result"].items() if not k.isdigit()}}
                       for e in tg.events(contracts[where], name)]
    events.sort(key=lambda e: (e["block"], e["event"]))
    late = [e for e in events if e["block"] > snapshot["block"]]
    capture = f"{UNPINNED_DIR}/cross_issuer_tron.json"
    same = None
    if os.path.exists(capture):
        earlier = json.load(open(capture))
        same = {f: earlier[f] == rec[f] for f in ("owner", "required", "signers")}
    proof = {
        "claim": "the token owner, the wallet's signer set and its quorum at the reading "
        "are those of the event-data snapshot",
        "snapshot": snapshot,
        "events_searched": {where: list(names) for where, names in TRON_GOVERNANCE.items()},
        "event_index_reached_block": newest,
        "governance_events_in_history": len(events),
        "governance_events_after_snapshot": len(late),
        "last_governance_event": events[-1] if events else None,
        "equals_unpinned_capture": same,
        "holds": not late and newest >= after["number"] and (same is None or all(same.values())),
    }

    bracket = {"block_before": before["number"], "block_after": after["number"],
               "block_timestamp_before": before["timestamp"],
               "block_timestamp_after": after["timestamp"],
               "endpoint": TRON_API + "/wallet/triggerconstantcontract"}
    rec["state_read"] = {"chain": "tron", "pinned": False, "block_before": before,
                         "block_after": after, "snapshot_block": snapshot["block"],
                         "unchanged_since_snapshot": proof["holds"], "ledger": OUT_PINNED}
    json.dump(rec, open(OUT_TRON, "w"), indent=1)
    last_wallet = max(csv.DictReader(open(TRON_WALLET_EVENTS)), key=lambda r: int(r["block"]))
    submissions = [int(r["block"]) for r in csv.DictReader(open(TRON_WALLET_EVENTS))
                   if r["event"] == "Submission"]
    probes = tron_history_probes(
        tg, owner, [tg.block(submissions[len(submissions) // 100]),
                    tg.block(int(last_wallet["block"]))], submissions)
    rebuilt = tron_reconstruction(tg, rec, late, newest)
    closure = tron_source_closure(tg, rebuilt, independent)
    dated = tron_earlier_read(tg, rec, rebuilt, events, newest, closure["wallet"]["counter"])
    # What an attempt showed, by class; an HTTP error or a refusal shows nothing about the chain.
    classes = collections.Counter(
        "returned the past value" if p["outcome"] == "historical value"
        else "returned the head value, block argument ignored"
        if p["outcome"].startswith("head value")
        else "refused by the node" if p["outcome"].startswith("refused")
        else "HTTP error" if p["outcome"].startswith("HTTP")
        else "host unreachable" if p["outcome"] == "unreachable"
        else "returned neither the past nor the head value" for p in probes)
    write_pinned(tron={
        "pinned": False,
        "why_not_pinned": "no historical read was obtained through the documented interface "
        "and the tested endpoints (historical_read_probes, historical_read_probe_summary); "
        "this does not show that no service could serve one",
        "historical_read_probe_summary": {
            "probes": len(probes), "hosts": len({p["host"] for p in probes}),
            "outcomes": dict(sorted(classes.items()))},
        "historical_read_probe": {"endpoint": TRON_API + "/jsonrpc",
                                  "request": "eth_call owner() on the token",
                                  "block": snapshot["block"],
                                  "response": probe.get("error") or probe},
        "historical_read_obtained": any(p["outcome"] == "historical value" for p in probes),
        "historical_read_probes": probes,
        "block_before": before, "block_after": after,
        "reads": [{"contract": contract, "function": sig, "selector": sel(sig), **bracket,
                   "result": value} for (contract, sig), value in raw.items()],
        "governance_events": events,
        "unchanged_since_snapshot": proof,
        "reconstruction": rebuilt,
        "source_closure": closure,
        "earlier_state_read": dated,
        "blacklist_gate": tron_blacklist_gate(tg, owner, rec["signers"][0],
                                              rebuilt["token"]["constructor_owner"]),
    })
    tg.cache.compact()
    print(json.dumps(rec, indent=1), flush=True)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", action="append", help="restrict to these issuer keys")
    ap.add_argument("--no-logs", action="store_true", help="skip event log download")
    ap.add_argument("--aux", action="store_true",
                    help="survey the AUXILIARY delegate contracts instead of the tokens")
    ap.add_argument("--windows", action="store_true",
                    help="measure freeze transaction shape and paired-proposal windows")
    ap.add_argument("--tron", action="store_true",
                    help="verify the USDT-TRC20 owner multisig live from TronGrid")
    ap.add_argument("--windows-refresh", action="store_true",
                    help="recompute ONLY the paired_windows block of "
                         "results/cross_issuer_windows.json from the derived window tables; "
                         "offline, no network")
    ap.add_argument("--block", type=int,
                    help="Ethereum block of every state read and log cutoff (default: "
                         "measured_at_block of results/cross_issuer_windows.json)")
    ap.add_argument("--events-to-block", type=int,
                    help="cutoff of the freeze-event censuses under results/logs (default: "
                         "the cutoff recorded in the existing artefact, else --block)")
    ap.add_argument("--also-at", type=int, nargs="+",
                    help="earlier blocks at which every pinned read is repeated and compared "
                         "(default: the blocks already recorded in the read ledger)")
    ap.add_argument("--offline", action="store_true",
                    help="answer from data/authority/pinned/ only; an uncached request fails")
    ap.add_argument("--independent", metavar="DIR",
                    help="directory of the co-author's implementation, whose copy of the Tron "
                         f"sources is compared (default: ${INDEPENDENT_ENV}, else "
                         f"{INDEPENDENT_DIR}/)")
    args = ap.parse_args()

    if args.tron:
        os.makedirs("results", exist_ok=True)
        survey_tron(args.offline, args.independent)
        return

    # The paired_windows block is a pure function of two derived tables, while the rest of
    # this file is measured live from chain. Correcting results/eth_windows_derived.csv from
    # 3,102 to 3,109 rows left this block asserting the superseded series (n = 3,102, median
    # 14,106 s) while still passing its own provenance check, because that check validates
    # the artefact against its own pin and not against its inputs. Refreshing the pure block
    # offline is what keeps the two artefacts from disagreeing.
    if args.windows_refresh:
        res = json.load(open(OUT_WINDOWS))
        before = {r["label"]: (r["n"], r["median_s"]) for r in res.get("paired_windows", [])}
        res["paired_windows"] = [
            summarise_paired_windows(p, lab)
            for p, lab in (("results/eth_windows_derived.csv",
                            "USDT Ethereum Submission->Execution"),
                           ("data/tron_freeze_windows_input.csv",
                            "USDT Tron Submission->Execution"))
            if os.path.exists(p)]
        json.dump(res, open(OUT_WINDOWS, "w"), indent=1)
        for r in res["paired_windows"]:
            was = before.get(r["label"])
            moved = "" if was == (r["n"], r["median_s"]) else f"  (was n={was[0]}, median={was[1]:.0f}s)" if was else "  (new)"
            print(f"{r['label']}: n={r['n']} median={r['median_s']:.0f}s{moved}", flush=True)
        print(f"refreshed paired_windows in {OUT_WINDOWS}", flush=True)
        return

    if args.block is None:
        if not os.path.exists(OUT_WINDOWS):
            sys.exit(f"no {OUT_WINDOWS} to take the pinned block from; pass --block")
        args.block = json.load(open(OUT_WINDOWS))["measured_at_block"]
    cl = Client(api_key("ETHERSCAN_API_KEY"), args.block, args.offline)
    print(f"state reads and log cutoffs pinned to block {cl.block} ({cl.head['utc']})",
          flush=True)
    os.makedirs("results", exist_ok=True)

    if args.windows:
        survey = json.load(open(OUT_JSON))
        aux = json.load(open(OUT_AUX)) if os.path.exists(OUT_AUX) else []
        tip = cl.block
        with cl.scoped("windows"):
            res = {"measured_at_block": tip,
                   "gates": measure_gates(cl, tip),
                   "freeze_transaction_shape": measure_windows(cl, survey, aux),
                   "paired_windows": []}
            res["freeze_registry_owners"] = registry_owner_history(
                cl, aux, res["freeze_transaction_shape"])
        for p, lab in (("results/eth_windows_derived.csv", "USDT Ethereum Submission->Execution"),
                       ("data/tron_freeze_windows_input.csv", "USDT Tron Submission->Execution")):
            if os.path.exists(p):
                res["paired_windows"].append(summarise_paired_windows(p, lab))
        json.dump(res, open(OUT_WINDOWS, "w"), indent=1)
        for g in res["gates"]:
            print(f"{g['gate'][:46]:46s} pre={g['total_pre_execution_records']:6d} "
                  f"exec={g['total_executions']:6d} notice={g['advance_notice_on_chain']}", flush=True)
        for r in res["freeze_transaction_shape"]:
            print(f"{r['key']:6s} {r['event']:16s} events={r['events']:5d} txs={r['transactions']:5d} "
                  f"direct_to_token={r['freeze_tx_to_token_directly']:5d} "
                  f"via_role_contract={r['freeze_tx_to_role_contract']:5d} "
                  f"other={r['freeze_tx_to_other_target']:4d} "
                  f"targets/tx max={r['targets_per_transaction_max']}", flush=True)
        for r in res["paired_windows"]:
            print(f"{r['label']}: n={r['n']} median={r['median_s']:.0f}s p90={r['p90_s']:.0f}s "
                  f"same_block={r['same_block_share']}", flush=True)
        print(f"wrote {OUT_WINDOWS}; {cl.calls} api calls", flush=True)
        write_pinned(cl, also_at=args.also_at)
        cl.close()
        return

    registry = [(k, n, c, a, "auxiliary") for k, n, c, a in AUXILIARY] if args.aux else ISSUERS
    out_path = OUT_AUX if args.aux else OUT_JSON

    prior = {}
    if os.path.exists(out_path):
        try:
            prior = {r["key"]: r for r in json.load(open(out_path))}
        except Exception:
            prior = {}

    todo = [i for i in registry if not args.key or i[0] in args.key]
    if args.events_to_block and args.events_to_block > cl.block:
        sys.exit("--events-to-block must not exceed the pinned block")
    holder_cache = {}
    for key, name, chainid, token, note in todo:
        print(f"--- {key} {token}", flush=True)
        with cl.scoped(("aux:" if args.aux else "survey:") + key):
            rec = survey_one(cl, key, name, chainid, token, note, holder_cache)
            if not args.no_logs:
                fetch_event_logs(cl, rec, args.events_to_block
                                 or prior.get(key, {}).get("event_census_to_block") or cl.block)
        prior[key] = rec
        print(f"    impl={rec['implementation_used']} ({rec.get('impl_contract_name')}) "
              f"freeze_fns={[f['name'] for f in rec['freeze_functions']]} "
              f"events={rec.get('event_counts')}", flush=True)
        json.dump([prior[k] for k, *_ in registry if k in prior], open(out_path, "w"), indent=1)
    print(f"wrote {out_path}; {cl.calls} api calls", flush=True)
    write_pinned(cl, also_at=args.also_at)
    cl.close()


if __name__ == "__main__":
    main()

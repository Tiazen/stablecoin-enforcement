#!/usr/bin/env python3
"""Fetch every USDT Transfer a frozen address sent between its freeze proposal and its
execution, with ledger positions, on Ethereum and Tron.

One freeze = one AddedBlackList log paired with the multisig Submission of its proposal.
The fetch covers the closed block range [submission block, execution block] and keeps every
sender-filtered Transfer log in it with (block, transaction index, log index). Whether a log
is inside the window is decided later, offline, by scripts/exact_outflows.py.

Ethereum  Etherscan v2 logs/getLogs on the USDT contract, topic0 = Transfer, topic1 = sender,
          one paged request series per freeze. Pages resume from the last block SEEN and are
          deduplicated on (tx_hash, log_index). A full page that cannot advance raises.
Tron      TronGrid JSON-RPC eth_getLogs. That endpoint answers [] at random for historical
          blocks (measured: the same single-block query alternates between the true logs and
          an empty list), so an empty or short answer proves nothing by itself. Every request
          therefore carries canaries and is accepted only if all of them come back:
            - one Transfer known from the node's own receipts
              (wallet/gettransactioninfobyblocknum) at the first and at the last block that
              holds any USDT Transfer in the requested range, with matching positions;
            - the Submission and AddedBlackList logs of every freeze that starts or ends in
              the range, which also yields the window boundary positions.
          Limits measured on the endpoint: toBlock - fromBlock <= 5000, at most 1000 topics,
          and an explicit error above 10000 results (never a silent cut). Ranges are the union
          of the freeze windows cut into <= 5000-block pieces with shared edge blocks.
Second    `--validate-tron` re-reads a deterministic sample of freezes from TronGrid's event
source    indexer (v1/accounts/{addr}/transactions/trc20, only_from, fingerprint paging with no
          page cap) and compares transaction by transaction.
Other     `--verify-tronscan` re-reads EVERY paired Tron freeze from another provider, Tronscan
provider  (apilist.tronscanapi.com/api/transfer/trc20, keyless, outgoing USDT transfers of the
          address between the two boundary block timestamps, both inclusive). Measured: at
          most 50 rows a page, newest first; a page can be short WITHOUT being the last (seen:
          47 rows, then 8 more at the next offset), so a short page ends nothing and a window is
          read at successive offsets until two pages in a row are empty; `start` = 10000
          answers an empty page instead of an error, so a window is split in time before it
          could reach that offset. It gives block and transaction hash but no position inside
          a block; the comparison is made offline by exact_outflows.py.

Accepted responses are appended to a cache outside the repository ($EXACT_OUTFLOWS_CACHE,
default ~/.cache/assets_lock/exact_outflows); with a full cache the script runs offline and
needs no key. Ethereum answers are cached whole. A Tron answer is cached without the canary
senders' other transfers (a canary is often an exchange wallet with thousands of them), and a
receipts block as its USDT and multisig logs only. API keys never enter the cache or outputs.

Usage : python3 scripts/fetch_exact_outflows.py --chain eth|tron|both [--validate-tron]
        add --offline to rebuild the three files from the cache alone (no key, no network)
Keys  : ETHERSCAN_API_KEY, TRONGRID_API_KEY (environment, else .env.local)
Output: data/exact_outflows_eth.csv, data/exact_outflows_tron.csv,
        data/exact_outflows_fetch_status.csv; with --verify-tronscan only
        data/exact_outflows_tronscan.csv and data/exact_outflows_tronscan_status.csv
"""
import argparse, csv, hashlib, json, os, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get("EXACT_OUTFLOWS_CACHE")
             or Path.home() / ".cache" / "assets_lock" / "exact_outflows")

ETHERSCAN = "https://api.etherscan.io/v2/api"
TRONGRID = "https://api.trongrid.io"
ETH_USDT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
ETH_MULTISIG = "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828"
TRON_USDT = "a614f803b6fd780986a42c78ec9c7f77e6ded13c"
TRON_USDT_B58 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
TRON_MULTISIG = "0fa695d6b065707cb4e0ef73b751c93347682bf2"
T_TRANSFER = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
T_SUBMISSION = "c0ba8fe4b176c1714197d43b9cc6bcf797a4a7461c5fe8d0ef6e184ae7601e51"
T_ADDED = "42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc"

REQ_PER_S = 2.0            # the keys are shared with other jobs
RETRIES = 9
ETH_PAGE = 1000
TRON_SPAN = 5000           # measured: toBlock - fromBlock may not exceed this
TRON_TOPICS = 900          # measured limit is 1000 topics per filter
TRON_ATTEMPTS = 60         # an old range is answered correctly roughly one time in three
CANARY_WALK = 200          # blocks to search inward for one holding a USDT Transfer
TRON_WORKERS = 4           # requests wait on the node; the throttle still caps the rate
V1_PAGE = 200
TRONSCAN = "https://apilist.tronscanapi.com/api/transfer/trc20"
TS_PAGE = 50               # measured: a larger limit still returns 50 rows
TS_MAX_ROWS = 10000        # measured: start >= 10000 answers an empty page, silently
TS_END_EMPTY = 2           # empty pages in a row that end a window; a short page never does

OUT_ETH = ROOT / "data/exact_outflows_eth.csv"
OUT_TRON = ROOT / "data/exact_outflows_tron.csv"
OUT_STATUS = ROOT / "data/exact_outflows_fetch_status.csv"
LOG_FIELDS = ["address", "tx_id", "block", "tx_index", "log_index", "tx_hash", "ts", "to",
              "value_raw"]
STATUS_FIELDS = ["chain", "address", "tx_id",
                 "submit_block", "submit_tx_index", "submit_log_index", "submit_ts",
                 "exec_block", "exec_tx_index", "exec_log_index", "exec_ts",
                 "from_block", "to_block", "requests", "attempts", "logs", "complete",
                 "xcheck_source", "xcheck_logs", "xcheck_match", "note"]


class FetchError(Exception):
    pass


class Offline(FetchError):
    pass


# ---------------------------------------------------------------- plumbing

OFFLINE = False


def load_key(name):
    """os.environ first, else that one name from .env.local. The value is never logged."""
    if OFFLINE:
        return None
    v = os.environ.get(name)
    if v:
        return v
    env = ROOT / ".env.local"
    if env.exists():
        for line in env.read_text().splitlines():
            k, _, val = line.partition("=")
            if k.replace("export", "").strip() == name:
                return val.strip().strip("\"'") or None
    return None


class Throttle:
    """Spaces request starts 1/per_s apart across threads."""

    def __init__(self, per_s=REQ_PER_S):
        self.gap, self.next, self.lock = 1.0 / per_s, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next)
            self.next = at + self.gap
        if at > now:
            time.sleep(at - now)


class Cache:
    """Append-only NDJSON of accepted responses: {"k": request, "attempts": n, "v": result}."""

    def __init__(self, name):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.path, self.d = CACHE / f"{name}.ndjson", {}
        if self.path.exists():
            with open(self.path) as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:      # a write cut short by an interrupted run
                        continue
                    self.d[r["k"]] = r
        self.f, self.lock = open(self.path, "a"), threading.Lock()

    def get(self, k):
        return self.d.get(k)

    def put(self, k, v, attempts):
        r = {"k": k, "attempts": attempts, "v": v}
        with self.lock:
            self.d[k] = r
            self.f.write(json.dumps(r, separators=(",", ":")) + "\n")
            self.f.flush()
        return r


def read_csv(rel):
    with open(ROOT / rel, newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def hexint(s):
    """Etherscan writes index 0 as "0x"."""
    return int(s, 16) if s not in ("0x", "", None) else 0


def pad(h):
    return "0x" + h.lower().removeprefix("0x").rjust(64, "0")


B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def tron_b58(hex20):
    raw = bytes.fromhex("41" + hex20.lower().removeprefix("0x")[-40:])
    num = int.from_bytes(raw + hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4], "big")
    out = ""
    while num:
        num, rem = divmod(num, 58)
        out = B58[rem] + out
    return out


def backoff(i):
    time.sleep(min(60.0, 2.0 ** i))


# ---------------------------------------------------------------- Ethereum

def eth_freezes():
    """Paired freezes with the stored positions of both boundary logs."""
    ms = read_csv("data/eth_multisig_events.csv")
    sub = {int(r["tx_id"]): r for r in ms if r["event"] == "Submission"}
    exe = {r["tx_hash"].lower(): r for r in ms if r["event"] == "Execution"}
    out = []
    for a in read_csv("data/eth_added.csv"):
        e = exe.get(a["tx_hash"].lower())
        s = sub.get(int(e["tx_id"])) if e else None
        if not s:
            continue
        out.append({"address": a["address"].lower(), "tx_id": int(e["tx_id"]),
                    "submit_block": int(s["block"]), "submit_log_index": int(s["log_index"]),
                    "submit_ts": int(s["ts"]), "submit_hash": s["tx_hash"].lower(),
                    "exec_block": int(a["block"]), "exec_log_index": int(a["log_index"]),
                    "exec_ts": int(a["ts"]), "exec_hash": a["tx_hash"].lower()})
    derived = [(r["address"].lower(), int(r["tx_id"]), int(r["submit_block"]), int(r["exec_block"]))
               for r in read_csv("results/eth_windows_derived.csv")]
    mine = [(f["address"], f["tx_id"], f["submit_block"], f["exec_block"]) for f in out]
    if mine != derived:
        raise SystemExit("Ethereum pairing disagrees with results/eth_windows_derived.csv")
    return out


def etherscan(params, key, thr):
    """One accepted answer: (list of logs, attempts). Errors never carry the URL or key."""
    if not key:
        raise Offline("response not cached and ETHERSCAN_API_KEY is not set")
    url = ETHERSCAN + "?" + urllib.parse.urlencode({"chainid": 1, **params, "apikey": key})
    why = ""
    for i in range(RETRIES):
        thr.wait()
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                d = json.load(r)
        except Exception as e:
            why = type(e).__name__
            backoff(i)
            continue
        res = d.get("result")
        if isinstance(res, list) and (d.get("status") == "1"
                                      or d.get("message") == "No records found"):
            return res, i + 1
        why = str(d.get("message")) + " " + (res if isinstance(res, str) else "")[:120]
        backoff(i)
    raise FetchError(f"Etherscan gave no usable answer ({why.strip()})")


def eth_logs(cache, key, thr, address, topics, lo, hi):
    """Every matching log in [lo, hi] -> (logs, requests, attempts)."""
    out, seen, frm, nreq, natt = [], set(), lo, 0, 0
    while True:
        params = {"module": "logs", "action": "getLogs", "address": address, **topics,
                  "fromBlock": frm, "toBlock": hi, "page": 1, "offset": ETH_PAGE}
        k = json.dumps(params, sort_keys=True)
        hit = cache.get(k) or cache.put(k, *etherscan(params, key, thr))
        nreq += 1
        natt += hit["attempts"]
        for lg in hit["v"]:
            pos = (lg["transactionHash"].lower(), hexint(lg["logIndex"]))
            if pos not in seen:
                seen.add(pos)
                out.append(lg)
        if len(hit["v"]) < ETH_PAGE:
            return out, nreq, natt
        last = max(hexint(lg["blockNumber"]) for lg in hit["v"])
        if last == frm:
            # resuming from this block would return the same page for ever
            raise FetchError(f"block {frm} alone fills a {ETH_PAGE}-log page; cannot split")
        frm = last


def eth_boundary_tx_index(cache, key, thr, freezes):
    """Transaction index of each boundary log, which the stored event files do not carry.

    Refetching the Submission and AddedBlackList logs over the stored block span also checks
    the stored (block, log index) of every boundary against the chain.
    """
    lo = min(f["submit_block"] for f in freezes)
    hi = max(f["exec_block"] for f in freezes)     # never past the snapshot's last freeze
    found = {}
    for addr, t0 in ((ETH_MULTISIG, T_SUBMISSION), (ETH_USDT, T_ADDED)):
        logs, _, _ = eth_logs(cache, key, thr, addr, {"topic0": "0x" + t0}, lo, hi)
        for lg in logs:
            found[(lg["transactionHash"].lower(), hexint(lg["logIndex"]))] = (
                hexint(lg["blockNumber"]), hexint(lg["transactionIndex"]))
    for f in freezes:
        for side in ("submit", "exec"):
            got = found.get((f[side + "_hash"], f[side + "_log_index"]))
            if not got or got[0] != f[side + "_block"]:
                raise FetchError(f"stored {side} position of freeze {f['tx_id']} is not on chain")
            f[side + "_tx_index"] = got[1]


def run_eth(xcheck):
    key, thr, cache = load_key("ETHERSCAN_API_KEY"), Throttle(), Cache("eth_getlogs")
    freezes = eth_freezes()
    eth_boundary_tx_index(cache, key, thr, freezes)
    rows, status = [], []
    for n, f in enumerate(freezes, 1):
        st = status_row("eth", f)
        try:
            logs, st["requests"], st["attempts"] = eth_logs(
                cache, key, thr, ETH_USDT,
                {"topic0": "0x" + T_TRANSFER, "topic0_1_opr": "and", "topic1": pad(f["address"])},
                f["submit_block"], f["exec_block"])
            mine = []
            for lg in logs:
                blk = hexint(lg["blockNumber"])
                if (lg["address"].lower() != ETH_USDT or lg["topics"][0] != "0x" + T_TRANSFER
                        or lg["topics"][1] != pad(f["address"])
                        or not f["submit_block"] <= blk <= f["exec_block"]):
                    raise FetchError("answer contains a log outside the filter")
                mine.append({"address": f["address"], "tx_id": f["tx_id"], "block": blk,
                             "tx_index": hexint(lg["transactionIndex"]),
                             "log_index": hexint(lg["logIndex"]),
                             "tx_hash": lg["transactionHash"].lower(),
                             "ts": hexint(lg["timeStamp"]),
                             "to": "0x" + lg["topics"][2][-40:],
                             "value_raw": hexint(lg["data"])})
            mine.sort(key=lambda r: (r["block"], r["tx_index"], r["log_index"]))
            rows += mine
            st["logs"], st["complete"] = len(mine), 1
        except Offline as e:
            sys.exit(f"eth: {e}")
        except FetchError as e:
            st["note"] = str(e)
            print(f"eth freeze {f['tx_id']} FAILED: {e}", file=sys.stderr, flush=True)
        status.append(st)
        if n % 200 == 0:
            print(f"eth {n}/{len(freezes)} freezes, {len(rows)} logs", file=sys.stderr, flush=True)
    write_csv(OUT_ETH, LOG_FIELDS, rows)
    write_status("eth", status, xcheck)


# ---------------------------------------------------------------- Tron

def tron_freezes():
    ms = read_csv("data/tron_multisig_events.csv")
    sub = {r["tx_id_param"]: r for r in ms if r["event"] == "Submission"}
    exe = {r["tx_hash"]: r for r in ms if r["event"] == "Execution"}
    out = []
    for r in read_csv("data/tron_blacklist_events.csv"):
        if r["event"] != "AddedBlackList":
            continue
        e = exe.get(r["tx_hash"])
        s = sub.get(e["tx_id_param"]) if e else None
        if not s:
            continue
        h = r["address"].lower().removeprefix("0x")
        out.append({"address": tron_b58(h), "hex": h, "tx_id": int(e["tx_id_param"]),
                    "submit_block": int(s["block"]), "submit_ts": int(s["ts"]),
                    "submit_hash": s["tx_hash"],
                    "exec_block": int(r["block"]), "exec_ts": int(r["ts"]),
                    "exec_hash": r["tx_hash"]})
    key = lambda t: (t[0], int(t[1]), int(t[2]))
    derived = sorted(key((r["address"], r["submit_ts"], r["exec_ts"]))
                     for r in read_csv("data/tron_freeze_windows_input.csv"))
    if sorted((f["address"], f["submit_ts"], f["exec_ts"]) for f in out) != derived:
        raise SystemExit("Tron pairing disagrees with data/tron_freeze_windows_input.csv")
    out.sort(key=lambda f: (f["submit_block"], f["exec_block"], f["tx_id"]))
    return out


class Tron:
    def __init__(self):
        self.key, self.thr = load_key("TRONGRID_API_KEY"), Throttle()
        self.blocks, self.logs, self.v1 = Cache("tron_blocks"), Cache("tron_getlogs"), Cache("tron_trc20")

    def call(self, path, body=None):
        """Parsed JSON, or raise. GET when body is None."""
        if not self.key:
            raise Offline("response not cached and TRONGRID_API_KEY is not set")
        req = urllib.request.Request(
            TRONGRID + path, data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "TRON-PRO-API-KEY": self.key})
        why = ""
        for i in range(RETRIES):
            self.thr.wait()
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                why = f"HTTP {e.code}"
            except Exception as e:
                why = type(e).__name__
            backoff(i)
        raise FetchError(f"TronGrid {path.split('?')[0]} gave no answer ({why})")

    def block(self, num):
        """USDT and multisig logs of one block with positions, from the node's receipts."""
        hit = self.blocks.get(str(num))
        if hit:
            return hit["v"]
        for i in range(RETRIES):
            infos = self.call("/wallet/gettransactioninfobyblocknum", {"num": num})
            if isinstance(infos, list) and infos and all(t.get("blockNumber") == num for t in infos):
                break
            if infos == []:
                # an empty answer is accepted only if the block itself lists no transaction
                blk = self.call("/wallet/getblockbynum", {"num": num})
                if (blk.get("block_header", {}).get("raw_data", {}).get("number") == num
                        and not blk.get("transactions")):
                    break
            backoff(i)
        else:
            raise FetchError(f"no receipts for Tron block {num}")
        logs, li = [], 0
        for ti, t in enumerate(infos):
            for lg in t.get("log", []):
                if lg["address"] in (TRON_USDT, TRON_MULTISIG):
                    logs.append([ti, li, t["id"], lg["address"], lg.get("topics", []),
                                 lg.get("data", "")])
                li += 1
        ts = infos[0]["blockTimeStamp"] // 1000 if infos else 0
        return self.blocks.put(str(num), {"txs": len(infos), "ts": ts, "logs": logs}, i + 1)["v"]

    def receipt_logs(self, lo, hi):
        """The same blocks' USDT and multisig logs in eth_getLogs shape, from receipts."""
        out = []
        for b in range(lo, hi + 1):
            d = self.block(b)
            for ti, li, txid, addr, topics, data in d["logs"]:
                out.append({"address": "0x" + addr, "topics": ["0x" + t for t in topics],
                            "data": "0x" + data, "blockNumber": hex(b),
                            "blockTimestamp": hex(d["ts"]), "transactionIndex": hex(ti),
                            "logIndex": hex(li), "transactionHash": "0x" + txid})
        return out

    def canaries(self, start, stop):
        """Transfers at the first block from `start` towards `stop` that holds any.

        Returns (block, candidates) or (None, []) when every block in between was read from
        receipts and holds no USDT Transfer, which makes that stretch provably empty.
        """
        step = 1 if stop >= start else -1
        for b in range(start, stop + step, step):
            if abs(b - start) > CANARY_WALK:
                raise FetchError(f"no USDT Transfer within {CANARY_WALK} blocks of {start}")
            seen, cands = set(), []
            for ti, li, txid, addr, topics, _ in self.block(b)["logs"]:
                if addr == TRON_USDT and len(topics) == 3 and topics[0] == T_TRANSFER \
                        and topics[1] not in seen:
                    seen.add(topics[1])
                    cands.append({"block": b, "tx_index": ti, "log_index": li, "tx": txid,
                                  "topic1": "0x" + topics[1]})
            if cands:
                return b, cands
        return None, []

    def get_logs(self, lo, hi, topic1):
        """One eth_getLogs answer, unvalidated: a list, "too_many", or an error message."""
        flt = {"address": ["0x" + TRON_USDT, "0x" + TRON_MULTISIG],
               "topics": [["0x" + T_TRANSFER, "0x" + T_ADDED, "0x" + T_SUBMISSION], topic1],
               "fromBlock": hex(lo), "toBlock": hex(hi)}
        d = self.call("/jsonrpc", {"jsonrpc": "2.0", "id": 1, "method": "eth_getLogs",
                                   "params": [flt]})
        if isinstance(d.get("result"), list):
            return d["result"]
        msg = str((d.get("error") or {}).get("message"))
        return "too_many" if "more than 10000" in msg else "error: " + msg[:120]


def cut(lo, hi, span=TRON_SPAN):
    """[lo, hi] as pieces of at most `span` blocks that share their edge blocks."""
    out, a = [], lo
    while hi - a > span:
        out.append((a, a + span))
        a += span
    out.append((a, hi))
    return out


def union(spans):
    out = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [tuple(x) for x in out]


def expected_boundaries(freezes, lo, hi):
    """(tx hash, contract, topic0, topic1) of every boundary log that must appear in [lo, hi]."""
    exp = set()
    for f in freezes:
        if lo <= f["submit_block"] <= hi:
            exp.add((f["submit_hash"], TRON_MULTISIG, T_SUBMISSION, pad("%x" % f["tx_id"])))
        if lo <= f["exec_block"] <= hi:
            exp.add((f["exec_hash"], TRON_USDT, T_ADDED, pad(f["hex"])))
    return exp


def accept(result, canaries, expected):
    """None if the answer is acceptable, else the reason it is not."""
    have = {(lg["transactionHash"][2:], hexint(lg["logIndex"])): lg for lg in result}
    for c in canaries:
        lg = have.get((c["tx"], c["log_index"]))
        if not lg:
            return "canary missing"
        if (hexint(lg["blockNumber"]), hexint(lg["transactionIndex"])) != (c["block"], c["tx_index"]):
            # receipts and eth_getLogs disagree on a position: do not paper over it
            raise FetchError(f"position mismatch for canary {c['tx']}")
    got = {(lg["transactionHash"][2:], lg["address"][2:], lg["topics"][0][2:], lg["topics"][1])
           for lg in result if len(lg["topics"]) > 1}
    return None if expected <= got else "boundary log missing"


def tron_range(tr, lo, hi, freezes, stats, rotate=0):
    """Accepted answers covering [lo, hi] for `freezes` -> list of (lo, hi, freezes, entry).

    An answer is cached only once accepted. "More than 10000 results" is met by changing the
    canary senders first (a canary may be an exchange hot wallet), then by halving the sender
    list, then by halving the block range.
    """
    lo_blk, lo_c = tr.canaries(lo, hi)
    if lo_blk is None:
        # every block was read from receipts and none holds a USDT Transfer
        return [(lo, hi, freezes, {"attempts": hi - lo + 1, "v": tr.receipt_logs(lo, hi)})]
    _, hi_c = tr.canaries(hi, lo)
    senders = sorted({pad(f["hex"]) for f in freezes})
    txids = sorted({pad("%x" % f["tx_id"]) for f in freezes if lo <= f["submit_block"] <= hi})
    if len(senders) + len(txids) + 5 > TRON_TOPICS:
        half = len(freezes) // 2
        return (tron_range(tr, lo, hi, freezes[:half], stats)
                + tron_range(tr, lo, hi, freezes[half:], stats))
    can = [lo_c[rotate % len(lo_c)], hi_c[rotate % len(hi_c)]]
    topic1 = sorted(set(senders + txids + [c["topic1"] for c in can]))
    k = json.dumps({"from": lo, "to": hi, "topic1": topic1}, separators=(",", ":"))
    hit = tr.logs.get(k)
    if not hit:
        expected = expected_boundaries(freezes, lo, hi)
        for attempt in range(1, TRON_ATTEMPTS + 1):
            res = tr.get_logs(lo, hi, topic1)
            stats["requests"] += 1
            if res == "too_many":
                hit = tr.logs.put(k, "too_many", attempt)
                break
            why = res if isinstance(res, str) else accept(res, can, expected)
            if why is None:
                # the canary senders' other transfers are not ours to keep
                want = set(senders + txids) | {(c["tx"], c["log_index"]) for c in can}
                hit = tr.logs.put(k, [lg for lg in res if lg["topics"][1] in want or
                                      (lg["transactionHash"][2:], hexint(lg["logIndex"])) in want],
                                  attempt)
                break
            stats["rejected"] += 1
        else:
            raise FetchError(f"eth_getLogs [{lo}, {hi}] rejected {TRON_ATTEMPTS} times ({why})")
    if hit["v"] != "too_many":
        return [(lo, hi, freezes, hit)]
    if rotate < 3 and rotate + 1 < max(len(lo_c), len(hi_c)):
        return tron_range(tr, lo, hi, freezes, stats, rotate + 1)
    if len(freezes) > 1:
        half = len(freezes) // 2
        return (tron_range(tr, lo, hi, freezes[:half], stats)
                + tron_range(tr, lo, hi, freezes[half:], stats))
    if hi == lo:
        raise FetchError(f"Tron block {lo} alone exceeds the result limit")
    mid = (lo + hi) // 2
    return tron_range(tr, lo, mid, freezes, stats) + tron_range(tr, mid, hi, freezes, stats)


def assemble(active, parts):
    """Credit each accepted answer to the freezes whose range it covers."""
    for f in active:
        f["pending"] -= 1
    for plo, phi, fs, hit in parts:
        by_sender = {}
        for lg in hit["v"]:
            by_sender.setdefault((lg["topics"][0][2:], lg["topics"][1]), []).append(lg)
        for f in fs:
            if f["submit_block"] > phi or f["exec_block"] < plo:
                continue
            f["requests"] += 1
            f["attempts"] += hit["attempts"]
            for lg in by_sender.get((T_TRANSFER, pad(f["hex"])), []):
                blk = hexint(lg["blockNumber"])
                if lg["address"][2:] == TRON_USDT and f["submit_block"] <= blk <= f["exec_block"]:
                    f["logs"][(blk, hexint(lg["logIndex"]))] = lg
            for side, t0, t1 in (("submit", T_SUBMISSION, pad("%x" % f["tx_id"])),
                                 ("exec", T_ADDED, pad(f["hex"]))):
                for lg in by_sender.get((t0, t1), []):
                    if lg["transactionHash"][2:] == f[side + "_hash"]:
                        f[side + "_tx_index"] = hexint(lg["transactionIndex"])
                        f[side + "_log_index"] = hexint(lg["logIndex"])


def run_tron(xcheck, validate):
    tr = Tron()
    freezes = tron_freezes()
    pieces = [p for a, b in union((f["submit_block"], f["exec_block"]) for f in freezes)
              for p in cut(a, b)]
    for f in freezes:
        f.update(requests=0, attempts=0, failed="", logs={}, pending=0)
    todo = []
    for lo, hi in pieces:
        active = [f for f in freezes if f["submit_block"] <= hi and f["exec_block"] >= lo]
        for f in active:
            f["pending"] += 1
        todo.append((lo, hi, active))
    stats = {"requests": 0, "rejected": 0}    # progress only; threads may miscount slightly

    def fetch(job):
        try:
            return tron_range(tr, job[0], job[1], job[2], stats)
        except FetchError as e:
            return e

    with ThreadPoolExecutor(TRON_WORKERS) as pool:
        answers = pool.map(fetch, todo)
        for n, ((lo, hi, active), parts) in enumerate(zip(todo, answers), 1):
            if isinstance(parts, Offline):
                print(f"tron: {parts}", file=sys.stderr)
                pool.shutdown(cancel_futures=True)
                break
            if isinstance(parts, FetchError):
                for f in active:
                    f["failed"] = str(parts)
                print(f"tron [{lo}, {hi}] FAILED: {parts}", file=sys.stderr, flush=True)
                continue
            assemble(active, parts)
            if n % 50 == 0:
                print(f"tron {n}/{len(todo)} ranges, {stats['requests']} requests, "
                      f"{stats['rejected']} rejected", file=sys.stderr, flush=True)

    rows, status = [], []
    for f in freezes:
        st = status_row("tron", f)
        st["requests"], st["attempts"], st["logs"] = f["requests"], f["attempts"], len(f["logs"])
        positioned = all(k in f for k in ("submit_log_index", "exec_log_index"))
        if f["failed"] or f["pending"] or not positioned:
            st["note"] = f["failed"] or "range or boundary position not fetched"
        else:
            st["complete"] = 1
        status.append(st)
        for (blk, li), lg in sorted(f["logs"].items()):
            rows.append({"address": f["address"], "tx_id": f["tx_id"], "block": blk,
                         "tx_index": hexint(lg["transactionIndex"]), "log_index": li,
                         "tx_hash": lg["transactionHash"][2:],
                         "ts": hexint(lg["blockTimestamp"]),
                         "to": tron_b58(lg["topics"][2][-40:]),
                         "value_raw": hexint(lg["data"])})
    if validate:
        validate_tron(tr, freezes, status, xcheck)
    write_csv(OUT_TRON, LOG_FIELDS, rows)
    write_status("tron", status, xcheck)


# Flagged in the inventory: the earlier pull stopped at its page cap for these two.
ALWAYS_VALIDATE = ("TNVaKWQzau7xL9bcnvLmF9KSEQkWEs4Ug8", "TCNTdakbmgSZasagGy7iBtB3awRs9uJya6")


def validation_sample(freezes):
    """Deterministic: the 20 freezes with most fetched logs, 40 more spread over those with
    any, every 100th freeze in ledger order (mostly empty windows), and ALWAYS_VALIDATE."""
    busy = sorted((f for f in freezes if f["logs"]), key=lambda f: (-len(f["logs"]), f["tx_id"]))
    rest = busy[20:]
    pick = (busy[:20] + rest[::max(1, len(rest) // 40)][:40] + freezes[::100]
            + [f for f in freezes if f["address"] in ALWAYS_VALIDATE])
    return list({f["tx_id"]: f for f in pick}.values())


def v1_transfers(tr, f):
    """Sender's USDT transfers between the two boundary block timestamps, from the indexer."""
    q = {"only_from": "true", "contract_address": TRON_USDT_B58, "limit": V1_PAGE,
         "order_by": "block_timestamp,asc", "min_timestamp": f["submit_ts"] * 1000,
         "max_timestamp": f["exec_ts"] * 1000}
    out, fp = [], None
    while True:
        path = f"/v1/accounts/{f['address']}/transactions/trc20?" + urllib.parse.urlencode(
            {**q, **({"fingerprint": fp} if fp else {})})
        hit = tr.v1.get(path)
        if not hit:
            d = tr.call(path)
            if not d.get("success") or not isinstance(d.get("data"), list):
                raise FetchError("indexer answer without data")
            hit = tr.v1.put(path, {"data": d["data"],
                                   "fingerprint": (d.get("meta") or {}).get("fingerprint")}, 1)
        out += hit["v"]["data"]
        fp = hit["v"]["fingerprint"]
        if not fp:
            return out


def validate_tron(tr, freezes, status, xcheck):
    by_id = {s["tx_id"]: s for s in status}
    for n, f in enumerate(validation_sample(freezes), 1):
        st = by_id[f["tx_id"]]
        if not st["complete"]:
            continue
        try:
            theirs = sorted((t["transaction_id"], t["block_timestamp"] // 1000, t["to"], int(t["value"]))
                            for t in v1_transfers(tr, f)
                            if t.get("type") == "Transfer" and t.get("from") == f["address"])
        except FetchError as e:
            print(f"tron validation {f['address']}: {e}", file=sys.stderr)
            if isinstance(e, Offline):
                return
            continue
        mine = sorted((lg["transactionHash"][2:], hexint(lg["blockTimestamp"]),
                       tron_b58(lg["topics"][2][-40:]), hexint(lg["data"]))
                      for lg in f["logs"].values())
        xcheck[("tron", f["address"], str(f["tx_id"]))] = {
            "xcheck_source": "trongrid_v1_trc20", "xcheck_logs": len(theirs),
            "xcheck_match": int(mine == theirs)}
        if n % 20 == 0:
            print(f"tron validation {n}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- Tronscan, all freezes

OUT_TS = ROOT / "data/exact_outflows_tronscan.csv"
OUT_TS_STATUS = ROOT / "data/exact_outflows_tronscan_status.csv"
TS_FIELDS = ["address", "tx_id", "block", "tx_hash", "ts", "to", "value_raw", "event_type"]
TS_STATUS_FIELDS = ["address", "tx_id", "from_ts", "to_ts", "requests", "attempts", "rows",
                    "transfers", "pages_with_rows", "short_pages_followed_by_rows",
                    "rows_after_a_short_page", "rows_after_an_empty_page", "empty_pages_at_end",
                    "complete", "note"]
TS_PAGING = TS_STATUS_FIELDS[8:13]


class Tronscan:
    """Keyless. No TronGrid key is ever sent to this host."""

    def __init__(self):
        # a second cache: the first read ended windows on a short page and is kept as it was
        self.thr, self.cache = Throttle(), Cache("tronscan_trc20_to_empty_pages")

    def page(self, address, t0, t1, start):
        """One page of the address's outgoing USDT rows in [t0, t1] seconds, as cached."""
        q = urllib.parse.urlencode({
            "address": address, "trc20Id": TRON_USDT_B58, "direction": 1, "limit": TS_PAGE,
            "start": start, "start_timestamp": t0 * 1000, "end_timestamp": t1 * 1000})
        hit = self.cache.get(q)
        if hit:
            return hit
        if OFFLINE:
            raise Offline("Tronscan response not cached")
        req = urllib.request.Request(TRONSCAN + "?" + q, headers={"User-Agent": "Mozilla/5.0"})
        why = ""
        for i in range(RETRIES):
            self.thr.wait()
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    d = json.loads(r.read())
            except urllib.error.HTTPError as e:
                why = f"HTTP {e.code}"
                backoff(i)
                continue
            except Exception as e:
                why = type(e).__name__
                backoff(i)
                continue
            # an answer for another token or without a row list is not an empty window
            if (d.get("code") == 200 and isinstance(d.get("data"), list)
                    and (d.get("tokenInfo") or {}).get("tokenId") == TRON_USDT_B58):
                return self.cache.put(q, d["data"], i + 1)
            why = f"code {d.get('code')}"
            backoff(i)
        raise FetchError(f"Tronscan gave no usable answer ({why})")

    def window(self, address, t0, t1, page=None):
        """Every row in [t0, t1] -> (rows, requests, attempts, paging facts).

        Only TS_END_EMPTY empty pages in a row end a window. A page below the page size does
        not: the endpoint was seen to answer 47 rows and then 8 more at the next offset.
        """
        page = page or self.page
        rows, start, nreq, natt = [], 0, 0, 0
        info, pending, short, empty = dict.fromkeys(TS_PAGING, 0), 0, False, 0
        while True:
            hit = page(address, t0, t1, start)
            nreq += 1
            natt += hit["attempts"]
            n = len(hit["v"])
            rows += hit["v"]
            if n:
                info["pages_with_rows"] += 1
                info["short_pages_followed_by_rows"] += pending
                info["rows_after_a_short_page"] += n if short else 0
                info["rows_after_an_empty_page"] += n if info["empty_pages_at_end"] else 0
                pending, short, empty = int(n < TS_PAGE), short or n < TS_PAGE, 0
            else:
                empty += 1
                info["empty_pages_at_end"] = max(info["empty_pages_at_end"], empty)
                if empty == TS_END_EMPTY:
                    info["empty_pages_at_end"] = empty
                    return rows, nreq, natt, info
            start += TS_PAGE
            if start + TS_PAGE > TS_MAX_ROWS:
                break
        # the next page would sit at the offset that is answered empty: read two halves instead
        if t1 == t0:
            raise FetchError(f"{address}: one second holds {TS_MAX_ROWS} rows; cannot split")
        mid = (t0 + t1) // 2
        a, b = self.window(address, t0, mid, page), self.window(address, mid + 1, t1, page)
        both = {k: a[3][k] + b[3][k] for k in TS_PAGING}
        both["empty_pages_at_end"] = min(a[3]["empty_pages_at_end"], b[3]["empty_pages_at_end"])
        return a[0] + b[0], nreq + a[1] + b[1], natt + a[2] + b[2], both


def tronscan_transfers(f, rows):
    """Successful USDT transfer rows sent by the freeze's address, in the output schema.

    The listing labels a row "Transfer" or leaves the label empty; the unlabelled rows are
    transfers too (same transaction, block, recipient and amount as a Transfer log). A row with
    any other label is dropped, and the label is kept for the comparison to report.
    """
    out = []
    for r in rows:
        if (r.get("event_type") in ("Transfer", "") and r.get("from") == f["address"]
                and r.get("id") == TRON_USDT_B58 and not r.get("revert")
                and r.get("contract_ret") == "SUCCESS"):
            out.append({"address": f["address"], "tx_id": f["tx_id"], "block": r["block"],
                        "tx_hash": r["hash"], "ts": r["block_timestamp"] // 1000,
                        "to": r["to"], "value_raw": int(r["amount"]),
                        "event_type": r["event_type"]})
    return sorted(out, key=lambda r: (r["block"], r["tx_hash"], r["to"], r["value_raw"]))


def run_tronscan():
    ts, freezes = Tronscan(), tron_freezes()

    def fetch(f):
        try:
            return ts.window(f["address"], f["submit_ts"], f["exec_ts"])
        except FetchError as e:
            return e

    rows, status = [], []
    with ThreadPoolExecutor(TRON_WORKERS) as pool:
        for n, (f, got) in enumerate(zip(freezes, pool.map(fetch, freezes)), 1):
            st = {"address": f["address"], "tx_id": f["tx_id"], "from_ts": f["submit_ts"],
                  "to_ts": f["exec_ts"], "requests": 0, "attempts": 0, "rows": 0,
                  "transfers": 0, **dict.fromkeys(TS_PAGING, 0), "complete": 0, "note": ""}
            if isinstance(got, FetchError):
                st["note"] = str(got)
            else:
                mine = tronscan_transfers(f, got[0])
                rows += mine
                st.update(requests=got[1], attempts=got[2], rows=len(got[0]),
                          transfers=len(mine), complete=1, **got[3])
            status.append(st)
            if n % 500 == 0:
                print(f"tronscan {n}/{len(freezes)} freezes, {len(rows)} transfers, "
                      f"{sum(1 for s in status if not s['complete'])} incomplete",
                      file=sys.stderr, flush=True)
    write_csv(OUT_TS, TS_FIELDS, rows)
    write_csv(OUT_TS_STATUS, TS_STATUS_FIELDS, status)
    print(f"tronscan: {len(status)} freezes, {len(rows)} transfers, "
          f"{sum(1 for s in status if not s['complete'])} incomplete", file=sys.stderr)


# ---------------------------------------------------------------- status file

def status_row(chain, f):
    st = {k: f.get(k, "") for k in STATUS_FIELDS}
    st.update(chain=chain, from_block=f["submit_block"], to_block=f["exec_block"],
              requests=0, attempts=0, logs=0, complete=0, note="",
              xcheck_source="", xcheck_logs="", xcheck_match="")
    return st


def write_status(chain, rows, xcheck):
    """Replace this chain's rows, keep the other chain's and any earlier cross-check verdict."""
    old = read_csv(OUT_STATUS.relative_to(ROOT)) if OUT_STATUS.exists() else []
    for r in old:
        if r["chain"] == chain and r["xcheck_source"]:
            xcheck.setdefault((chain, r["address"], r["tx_id"]),
                              {k: r[k] for k in ("xcheck_source", "xcheck_logs", "xcheck_match")})
    for r in rows:
        r.update(xcheck.get((chain, r["address"], str(r["tx_id"])), {}))
        for side in ("submit", "exec"):
            for k in ("_tx_index", "_log_index"):
                r.setdefault(side + k, "")
    keep = [r for r in old if r["chain"] != chain]
    merged = sorted(keep + rows, key=lambda r: r["chain"])   # stable: eth block, then tron
    write_csv(OUT_STATUS, STATUS_FIELDS, merged)
    bad = sum(1 for r in rows if not int(r["complete"]))
    print(f"{chain}: {len(rows)} freezes, {sum(int(r['logs']) for r in rows)} logs, "
          f"{bad} incomplete -> {OUT_STATUS.relative_to(ROOT)}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--chain", choices=["eth", "tron", "both"], default="both")
    ap.add_argument("--validate-tron", action="store_true",
                    help="also compare a sample of Tron freezes with the event indexer")
    ap.add_argument("--offline", action="store_true",
                    help="use the cache only; a missing response leaves its freezes incomplete")
    ap.add_argument("--verify-tronscan", action="store_true",
                    help="only re-read every Tron freeze from Tronscan (keyless)")
    a = ap.parse_args()
    global OFFLINE
    OFFLINE = a.offline
    if a.verify_tronscan:
        return run_tronscan()
    if a.chain in ("eth", "both"):
        run_eth({})
    if a.chain in ("tron", "both"):
        run_tron({}, a.validate_tron)


if __name__ == "__main__":
    main()

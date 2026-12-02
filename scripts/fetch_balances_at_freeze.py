#!/usr/bin/env python3
"""USDT balance of every frozen address at the proposal and at the freeze: the raw evidence.

Ethereum  `balanceOf(address)` of the USDT contract, read from archive state at two blocks per
          paired freeze: the block before the block of the proposal's Submission log, and the
          block of the AddedBlackList log (state at the end of that block). A first-freeze
          address without a paired proposal gets the second read only. Each read and the
          header of each block are asked of two keyless archive endpoints; a third is asked
          only where one of the two gave no answer. Raw answers are cached per endpoint in
          data/balance_at_freeze/eth_rpc.jsonl.gz, so a rerun with --offline needs no network.
          Agreement between endpoints is checked by scripts/balance_at_freeze.py, not here.
Tron      No historical read was obtained through the documented interface and the tested
          endpoints (results/authority_pinned_reads.json); this script attempts none. It
          uses the local address histories of scripts/fetch_identification_cohort.py
          (TronGrid, paged descending from a cutoff): it sums them at each freeze's two
          boundaries and writes the compact table data/balance_at_freeze/tron_history.csv,
          which stands in for the history stores where they are not shipped. Balances are
          classified by scripts/balance_at_freeze.py from the fetch records copied into that
          table. Head state was read: --tron-head reads balanceOf and getBlackListStatus of
          every frozen address at the chain head from two endpoints, each batch bracketed
          by the head block before and after it (data/balance_at_freeze/tron_head.jsonl.gz),
          then re-reads the blacklist events later than the event file, keyless, so that a
          release or destruction since is known (tron_events_after_snapshot.csv).
          A head balance is not a balance at the freeze; it only tests the reconstruction.
Second    --tronscan reads Tronscan's keyless per-address listing of USDT transfers
listing   (apilist.tronscanapi.com/api/transfer/trc20), another host, API and row schema
          than the TronGrid indexer the histories came from, under the paging rules measured
          in scripts/fetch_exact_outflows.py: 50 rows a page, newest first, an empty page
          without an error at offset 10000, rows with a blank label that are transfers. It
          writes (a) every incoming transfer between a freeze and the later on-chain level
          its exact balance is tested against, for the freezes whose later level is higher
          (data/tron_later_inflows.csv), and (b) a transfer-by-transfer comparison of the
          local history with the listing up to the freeze, for a seeded sample of addresses
          (data/tron_history_completeness.csv, data/tron_history_differences.csv). Pages
          are cached under data/balance_at_freeze/, so --offline replays both; (b) also
          needs the local history stores.

Run     : python3 scripts/fetch_balances_at_freeze.py --eth [--offline]
          python3 scripts/fetch_balances_at_freeze.py --tron-histories
          python3 scripts/fetch_balances_at_freeze.py --tron-head
          python3 scripts/fetch_balances_at_freeze.py --tronscan [--offline]
"""
import argparse, bisect, concurrent.futures, csv, gzip, hashlib, json, sys, threading, time
import urllib.parse, urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUS = ROOT / "data/exact_outflows_fetch_status.csv"
ETH_ADDED = ROOT / "data/eth_added.csv"
TRON_EVENTS = ROOT / "data/tron_blacklist_events.csv"
CACHE_DIR = ROOT / "data/balance_at_freeze"
ETH_CACHE = CACHE_DIR / "eth_rpc.jsonl.gz"
TRON_HISTORY = CACHE_DIR / "tron_history.csv"
TRON_DESTROY = CACHE_DIR / "tron_history_at_destroy.csv"
TRON_META = CACHE_DIR / "tron_history_meta.json"
TRON_HEAD = CACHE_DIR / "tron_head.jsonl.gz"
TRON_LATER = CACHE_DIR / "tron_events_after_snapshot.csv"
TRON_LATER_META = CACHE_DIR / "tron_events_after_snapshot.json"

ETH_USDT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
BALANCE_OF = "0x70a08231"          # balanceOf(address)
# The first two are asked for everything; the third only where one of them gave no answer.
ENDPOINTS = ["https://eth-mainnet.public.blastapi.io", "https://rpc.mevblocker.io",
             "https://mainnet.gateway.tenderly.co"]
BATCH = 40
RPC_SLEEP = 0.2
HEADER_FIELDS = ("number", "hash", "stateRoot", "timestamp")

TRON_USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
BLACKLIST_STATUS = "0x59bf1abe"    # getBlackListStatus(address)
TRON_HEAD_ENDPOINTS = ["https://tron-evm-rpc.publicnode.com",
                       "https://trx.mytokenpocket.vip/jsonrpc"]
TRON_EVENT_API = "https://api.trongrid.io/v1/contracts/{}/events"
BLACKLIST_EVENTS = ("AddedBlackList", "DestroyedBlackFunds", "RemovedBlackList")
# only confirmed events are served: the re-read vouches for blocks this far behind the head
CONFIRMATION_MARGIN = 60

TRONSCAN = "https://apilist.tronscanapi.com/api/transfer/trc20"
TS_PAGE = 50               # a larger limit still returns 50 rows
TS_MAX_ROWS = 10000        # start >= 10000 answers an empty page, silently
TS_PER_S = 2.0
TS_WORKERS = 4             # requests wait on the host; the throttle still caps the rate
TS_RETRIES = 9
TS_INCOMING, TS_BOTH = 2, 0    # the listing's `direction`; 1 is outgoing
TS_EPOCH = 1546300800      # 2019-01-01, before USDT existed on Tron
TS_ROW = ("hash", "block", "block_timestamp", "from", "to", "amount", "event_type",
          "contract_ret", "revert", "id")
TS_LATER_CACHE = CACHE_DIR / "tronscan_later_inflows.jsonl.gz"
TS_HISTORY_CACHE = CACHE_DIR / "tronscan_histories.jsonl.gz"
LATER_INFLOWS = ROOT / "data/tron_later_inflows.csv"
LATER_STATUS = ROOT / "data/tron_later_inflows_status.csv"
COMPLETENESS = ROOT / "data/tron_history_completeness.csv"
DIFFERENCES = ROOT / "data/tron_history_differences.csv"
LATER_FIELDS = ["address", "tx_id", "block", "ts", "tx_hash", "from", "value_raw", "event_type"]
LATER_STATUS_FIELDS = ["address", "tx_id", "kind", "from_ts", "to_ts", "level_block", "requests",
                       "rows", "rows_not_transfers", "rows_after_level", "transfers", "complete",
                       "note"]
COMPLETENESS_FIELDS = [
    "address", "tx_id", "exec_ts", "reason", "stratum", "requests", "listing_rows",
    "listing_rows_not_transfers", "local_in_n", "local_in_raw", "local_out_n", "local_out_raw",
    "listing_in_n", "listing_in_raw", "listing_out_n", "listing_out_raw", "matched",
    "only_local", "only_listing", "matched_in_another_second", "local_net_raw",
    "listing_net_raw", "complete", "note"]
DIFFERENCE_FIELDS = ["address", "tx_id", "only_in", "tx_hash", "ts", "from", "to", "value_raw"]

# (label, transfer store, fetch status) of scripts/fetch_identification_cohort.py
TRON_STORES = (("ident", ROOT / "data/ident_history_tron.ndjson",
                ROOT / "data/ident_history_tron_status.csv"),
               ("deep", ROOT / "data/drain_balance_tron.ndjson",
                ROOT / "data/drain_balance_tron_status.csv"))
TRON_HISTORY_FIELDS = [
    "address", "tx_id", "submit_ts", "exec_ts", "exec_block", "records", "rows", "oldest_ts",
    "newest_ts", "ident_oldest_ts", "net_before_submit_raw", "net_through_exec_raw",
    "in_range_raw", "in_range_n", "out_range_raw", "out_range_n", "min_balance_raw"]
TRON_DESTROY_FIELDS = ["address", "destroy_ts", "destroy_block", "net_before_raw",
                       "net_through_raw"]


def utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- freezes

def eth_freezes(status_path=STATUS, added_path=ETH_ADDED):
    """Paired Ethereum freezes, then first-freeze AddedBlackList events no proposal pairs with.

    `first_freeze` marks the freeze that is the address's first AddedBlackList event."""
    added = sorted(read_csv(added_path), key=lambda a: (int(a["block"]), int(a["log_index"])))
    first = {}
    for a in added:
        first.setdefault(a["address"], (int(a["block"]), int(a["log_index"])))
    out, paired = [], set()
    for s in read_csv(status_path):
        if s["chain"] != "eth":
            continue
        pos = (int(s["exec_block"]), int(s["exec_log_index"]))
        paired.add((s["address"], pos))
        out.append({"address": s["address"], "tx_id": s["tx_id"],
                    "submit_block": int(s["submit_block"]), "exec_block": pos[0],
                    "exec_log_index": pos[1], "submit_ts": int(s["submit_ts"]),
                    "exec_ts": int(s["exec_ts"]),
                    "first_freeze": int(first.get(s["address"]) == pos)})
    for a in added:
        pos = (int(a["block"]), int(a["log_index"]))
        if first[a["address"]] == pos and (a["address"], pos) not in paired:
            out.append({"address": a["address"], "tx_id": "", "submit_block": None,
                        "exec_block": pos[0], "exec_log_index": pos[1], "submit_ts": None,
                        "exec_ts": int(a["ts"]), "first_freeze": 1})
    return out


def balance_params(address, block):
    return [{"to": ETH_USDT, "data": BALANCE_OF + address[2:].lower().rjust(64, "0")}, hex(block)]


def header_params(block):
    return [hex(block), False]


def eth_reads(freezes):
    """Every (method, params) the Ethereum balances rest on, each once."""
    reads, seen = [], set()

    def add(method, params):
        k = json.dumps([method, params])
        if k not in seen:
            seen.add(k)
            reads.append((method, params))
    for f in freezes:
        blocks = [f["exec_block"]] + ([f["submit_block"] - 1] if f["submit_block"] else [])
        for b in blocks:
            add("eth_call", balance_params(f["address"], b))
            add("eth_getBlockByNumber", header_params(b))
    return reads


# ---------------------------------------------------------------- Ethereum cache

def cache_key(url, method, params):
    return json.dumps([url, method, params])


class Cache:
    """Raw answers keyed by (endpoint, method, params), as gzip JSON lines.
    Appended as they arrive, so an interrupted run keeps what it fetched."""

    def __init__(self, path=ETH_CACHE):
        self.path, self.data, self.dirty = Path(path), {}, False
        self.lock = threading.Lock()
        if self.path.exists():
            try:
                with gzip.open(self.path, "rt") as f:
                    for line in f:
                        row = json.loads(line)
                        self.data[row["key"]] = row["value"]
            except (EOFError, ValueError):
                pass                          # a write cut short by an interrupted run

    def get(self, url, method, params):
        return self.data.get(cache_key(url, method, params))

    def put(self, url, method, params, value):
        key = cache_key(url, method, params)
        with self.lock:
            self.data[key], self.dirty = value, True
            self.path.parent.mkdir(parents=True, exist_ok=True)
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


def normalise(method, result):
    """The cached form of an answer, or None when the endpoint did not give one."""
    if method == "eth_call":
        ok = isinstance(result, str) and result.startswith("0x") and len(result) == 66
        return result.lower() if ok else None
    if isinstance(result, dict) and all(result.get(k) for k in HEADER_FIELDS):
        return {k: result[k].lower() for k in HEADER_FIELDS}
    return None


def post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "Mozilla/5.0 (balance at freeze)"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.load(r)


def ask(url, chunk):
    """Answers to one batch, aligned with it; None where the endpoint gave none."""
    payload = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p}
               for i, (m, p) in enumerate(chunk)]
    try:
        got = post(url, payload if len(payload) > 1 else payload[0])
    except Exception:
        return [None] * len(chunk)
    got = got if isinstance(got, list) else [got]
    by_id = {d.get("id"): d.get("result") for d in got if isinstance(d, dict)}
    return [normalise(m, by_id.get(i)) for i, (m, _) in enumerate(chunk)]


def drain(url, reads, cache, batch=BATCH, rounds=6):
    """Ask `url` for every read it has not answered yet; the count still unanswered."""
    todo = [r for r in reads if cache.get(url, *r) is None]
    for attempt in range(rounds):
        if not todo:
            break
        size = batch if attempt < 3 else 1      # an endpoint that drops batches may take singles
        left = []
        for i in range(0, len(todo), size):
            chunk = todo[i:i + size]
            for r, value in zip(chunk, ask(url, chunk)):
                if value is None:
                    left.append(r)
                else:
                    cache.put(url, r[0], r[1], {"fetched_utc": utc(time.time()), "value": value})
            time.sleep(RPC_SLEEP)
        if left:
            time.sleep(2 ** attempt)
        todo = left
    return len(todo)


def served_by(cache, method, params):
    return [u for u in ENDPOINTS if cache.get(u, method, params) is not None]


def fetch_eth(offline=False):
    freezes = eth_freezes()
    reads = eth_reads(freezes)
    cache = Cache()
    if not offline:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda u: drain(u, reads, cache), ENDPOINTS[:2]))
        short = [r for r in reads if len(served_by(cache, *r)) < 2]
        if short:
            drain(ENDPOINTS[2], short, cache, batch=10)
        cache.compact()
    short = [r for r in reads if len(served_by(cache, *r)) < 2]
    print(f"eth: {len(freezes)} freezes, {len(reads)} reads, "
          f"{len(reads) - len(short)} answered by two endpoints, {len(short)} not")
    return 1 if short else 0


# ---------------------------------------------------------------- Tron histories

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def tron_b58(hex_address):
    """Base58check form of an event file's 0x-prefixed 20-byte address."""
    raw = bytes.fromhex("41" + hex_address[2:].rjust(40, "0")[-40:])
    raw += hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4]
    n, out = int.from_bytes(raw, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def tron_hex(address):
    """The 20-byte hex form of a base58check address, without prefix."""
    n = 0
    for ch in address:
        n = n * 58 + B58.index(ch)
    return n.to_bytes(25, "big")[1:21].hex()


def tron_events(path=TRON_EVENTS):
    """Blacklist events by kind, addresses in base58, in file order within (block, ts)."""
    ev = defaultdict(list)
    for r in read_csv(path):
        ev[r["event"]].append({"address": tron_b58(r["address"]), "block": int(r["block"]),
                               "ts": int(r["ts"]), "tx_hash": r["tx_hash"],
                               "amount_raw": int(r["amount_raw"] or 0)})
    for rows in ev.values():
        rows.sort(key=lambda r: (r["block"], r["ts"]))
    return ev


def tron_freezes(status_path=STATUS, events_path=TRON_EVENTS):
    """Paired Tron freezes, then first-freeze AddedBlackList events no proposal pairs with."""
    added = tron_events(events_path)["AddedBlackList"]
    first = {}
    for a in added:
        first.setdefault(a["address"], a["block"])
    out, paired = [], set()
    for s in read_csv(status_path):
        if s["chain"] != "tron":
            continue
        block = int(s["exec_block"])
        paired.add((s["address"], block))
        out.append({"address": s["address"], "tx_id": s["tx_id"],
                    "submit_block": int(s["submit_block"]), "exec_block": block,
                    "submit_ts": int(s["submit_ts"]), "exec_ts": int(s["exec_ts"]),
                    "first_freeze": int(first.get(s["address"]) == block)})
    for a in added:
        if first[a["address"]] == a["block"] and (a["address"], a["block"]) not in paired:
            paired.add((a["address"], a["block"]))
            out.append({"address": a["address"], "tx_id": "", "submit_block": None,
                        "exec_block": a["block"], "submit_ts": None, "exec_ts": a["ts"],
                        "first_freeze": 1})
    return out


def flag(x):
    """The status files carry both "1" and "1.0" for the same flag."""
    return bool(float(x)) if x not in ("", None) else False


def tron_fetch_records(stores=TRON_STORES):
    """Successful fetch records per address, and the row count each store should hold."""
    recs, expect = defaultdict(list), {}
    for label, store, status in stores:
        for r in read_csv(status):
            if not flag(r["ok"]):
                continue
            n = int(float(r["n_transfers"] or 0))
            recs[r["address"]].append({"store": label, "cutoff": int(float(r["cutoff_ts"])),
                                       "exhausted": int(flag(r["exhausted"])), "rows": n})
            expect[(label, r["address"])] = n
    return recs, expect


def merge_histories(per_store):
    """Signed transfers of one address from its copies in the stores.

    The stores overlap in time, so a transfer can sit in both; a transaction can also carry
    several identical Transfer logs, and the rows have no log index. Each (transaction,
    sender, recipient, value) therefore counts as often as the store that holds it most
    often, the rule of scripts/classify_drain.py. Self-transfers net to zero and are dropped."""
    best, when = Counter(), {}
    for rows in per_store:
        cur = Counter()
        for x, t, f, o, v in rows:
            k = (x, f, o, v)
            cur[k] += 1
            when[k] = t
        for k, n in cur.items():
            best[k] = max(best[k], n)
    return best, when


def load_store(label, path, expect, wanted):
    """Rows per wanted address. An interrupted fetch leaves a block that the completed one
    repeats, so where the store holds more rows than the status reports, the last n count."""
    rows = defaultdict(list)
    with open(path) as f:
        for line in f:
            d = json.loads(line)
            if d["a"] in wanted:
                rows[d["a"]].append((d["x"] or "", int(d["t"]), d["f"] or "", d["o"] or "",
                                     int(d["v"])))
    stale = 0
    for a, mine in rows.items():
        n = expect.get((label, a))
        if n is not None and len(mine) > n:
            stale += len(mine) - n
            rows[a] = mine[len(mine) - n:]
    return rows, stale


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def summarise_history(address, keys, when):
    """Sorted per-second net flows of one address and their running sums."""
    per_second = defaultdict(lambda: [0, 0, 0, 0])      # in raw, in n, out raw, out n
    for (x, f, o, v), n in keys.items():
        if f == o:
            continue
        cell = per_second[when[(x, f, o, v)]]
        if o == address:
            cell[0] += v * n
            cell[1] += n
        elif f == address:
            cell[2] += v * n
            cell[3] += n
    times = sorted(per_second)
    running, total = [], 0
    for t in times:
        total += per_second[t][0] - per_second[t][2]
        running.append(total)
    return times, running, per_second


def net_at(times, running, ts, inclusive):
    """Net flow of all seconds before `ts`, or up to and including it."""
    i = (bisect.bisect_right if inclusive else bisect.bisect_left)(times, ts)
    return running[i - 1] if i else 0


def tron_histories():
    missing = [str(p.relative_to(ROOT)) for _, store, status in TRON_STORES
               for p in (store, status) if not p.exists()]
    if missing:
        print("tron: history stores absent, compact table left as it is: " + ", ".join(missing))
        return 1
    freezes = tron_freezes()
    events = tron_events()
    wanted = {f["address"] for f in freezes}
    recs, expect = tron_fetch_records()
    stores, meta = {}, {"stores": []}
    for label, store, status in TRON_STORES:
        stores[label], stale = load_store(label, store, expect, wanted)
        meta["stores"].append({
            "label": label, "transfers": str(store.relative_to(ROOT)),
            "status": str(status.relative_to(ROOT)), "bytes": store.stat().st_size,
            "sha256": sha256_of(store), "status_sha256": sha256_of(status),
            "rows_of_frozen_addresses": sum(len(v) for v in stores[label].values()),
            "frozen_addresses_with_rows": len(stores[label]),
            "stale_rows_dropped": stale})
    burns = defaultdict(list)
    for d in events["DestroyedBlackFunds"]:
        burns[d["address"]].append(d)

    hist, kept = {}, 0
    for a in wanted:
        keys, when = merge_histories([stores[label].get(a, ()) for label, _, _ in TRON_STORES])
        kept += sum(keys.values())
        ident = [t for _, t, _, _, _ in stores["ident"].get(a, ())]
        hist[a] = (*summarise_history(a, keys, when), sum(keys.values()),
                   min(ident) if ident else "")
    meta["merged_rows_of_frozen_addresses"] = kept
    # a deep pull resumes at the oldest second the cohort pull held: is that second re-read?
    resumed = [a for a in wanted if {"ident", "deep"} <= {r["store"] for r in recs.get(a, ())}]
    meta["addresses_in_both_stores"] = len(resumed)
    meta["deep_pull_holds_a_row_at_its_cutoff_second"] = sum(
        1 for a in resumed
        if any(t == r["cutoff"] for r in recs[a] if r["store"] == "deep"
               for _, t, _, _, _ in stores["deep"].get(a, ())))

    rows = []
    for f in sorted(freezes, key=lambda f: (f["exec_block"], f["address"], f["tx_id"])):
        a = f["address"]
        times, running, per_second, n_rows, ident_oldest = hist[a]
        sub, exe = f["submit_ts"], f["exec_ts"]
        in_range = [per_second[t] for t in times if sub is not None and sub <= t <= exe]
        # lowest end-of-second balance up to the freeze, earlier destructions taken off
        earlier = sorted(d["ts"] for d in burns.get(a, ()) if d["ts"] < exe)
        taken = {d["ts"]: 0 for d in burns.get(a, ())}
        for d in burns.get(a, ()):
            taken[d["ts"]] += d["amount_raw"]
        low = 0
        for t in sorted(set(earlier) | {x for x in times if x <= exe}):
            destroyed = sum(taken[b] for b in earlier if b <= t)
            low = min(low, net_at(times, running, t, True) - destroyed)
        rows.append({
            "address": a, "tx_id": f["tx_id"], "submit_ts": "" if sub is None else sub,
            "exec_ts": exe, "exec_block": f["exec_block"],
            "records": ";".join(f"{r['store']}:{r['cutoff']}:{r['exhausted']}:{r['rows']}"
                                for r in recs.get(a, ())),
            "rows": n_rows, "oldest_ts": times[0] if times else "",
            "newest_ts": times[-1] if times else "", "ident_oldest_ts": ident_oldest,
            "net_before_submit_raw": "" if sub is None else net_at(times, running, sub, False),
            "net_through_exec_raw": net_at(times, running, exe, True),
            "in_range_raw": sum(c[0] for c in in_range), "in_range_n": sum(c[1] for c in in_range),
            "out_range_raw": sum(c[2] for c in in_range),
            "out_range_n": sum(c[3] for c in in_range), "min_balance_raw": low})
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with open(TRON_HISTORY, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=TRON_HISTORY_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    destroy_rows = []
    for a in sorted(wanted & set(burns)):
        times, running = hist[a][0], hist[a][1]
        for d in burns[a]:
            destroy_rows.append({"address": a, "destroy_ts": d["ts"], "destroy_block": d["block"],
                                 "net_before_raw": net_at(times, running, d["ts"], False),
                                 "net_through_raw": net_at(times, running, d["ts"], True)})
    with open(TRON_DESTROY, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=TRON_DESTROY_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(destroy_rows)
    meta.update({"freezes": len(rows), "addresses": len(wanted),
                 "addresses_without_a_fetch_record": sum(1 for a in wanted if a not in recs),
                 "destructions": len(destroy_rows)})
    TRON_META.write_text(json.dumps(meta, indent=1) + "\n")
    print(f"tron: {len(rows)} freezes of {len(wanted)} addresses, {kept} merged history rows, "
          f"{len(destroy_rows)} destructions")
    return 0


# ---------------------------------------------------------------- Tron head state

def head_batch(url, addresses):
    """Head balance and blacklist flag of each address, with the head block on either side."""
    usdt = "0x" + tron_hex(TRON_USDT)
    payload = [{"jsonrpc": "2.0", "id": 0, "method": "eth_blockNumber", "params": []}]
    for a in addresses:
        word = tron_hex(a).rjust(64, "0")
        for selector in (BALANCE_OF, BLACKLIST_STATUS):
            payload.append({"jsonrpc": "2.0", "id": len(payload), "method": "eth_call",
                            "params": [{"to": usdt, "data": selector + word}, "latest"]})
    payload.append({"jsonrpc": "2.0", "id": len(payload), "method": "eth_blockNumber",
                    "params": []})
    got = {d.get("id"): d.get("result") for d in post(url, payload) if isinstance(d, dict)}
    out = {}
    for i, a in enumerate(addresses):
        balance, flagged = got.get(1 + 2 * i), got.get(2 + 2 * i)
        if normalise("eth_call", balance) and normalise("eth_call", flagged):
            out[a] = {"balance": balance.lower(), "blacklisted": flagged.lower(),
                      "block_before": int(got[0], 16),
                      "block_after": int(got[len(payload) - 1], 16)}
    return out


def fetch_tron_head(batch=BATCH, rounds=6):
    addresses = sorted({f["address"] for f in tron_freezes()})
    cache = Cache(TRON_HEAD)

    def one(url):
        todo = [a for a in addresses if cache.get(url, "head", a) is None]
        for attempt in range(rounds):
            if not todo:
                break
            left = []
            for i in range(0, len(todo), batch):
                chunk = todo[i:i + batch]
                try:
                    got = head_batch(url, chunk)
                except Exception:
                    got = {}
                for a in chunk:
                    if a in got:
                        cache.put(url, "head", a, {"fetched_utc": utc(time.time()), **got[a]})
                    else:
                        left.append(a)
                time.sleep(RPC_SLEEP)
            if left:
                time.sleep(2 ** attempt)
            todo = left
        return len(todo)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        short = list(pool.map(one, TRON_HEAD_ENDPOINTS))
    cache.compact()
    print(f"tron head: {len(addresses)} addresses, unanswered per endpoint {short}")
    if any(short):
        return 1
    read_to = max(hit["block_after"] for hit in cache.data.values())
    return fetch_tron_later_events(read_to)


def tron_head_block():
    got = post(TRON_HEAD_ENDPOINTS[0], {"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber",
                                        "params": []})
    return int(got["result"], 16)


def event_pages(name, after_ts):
    """Every confirmed event of one kind later than `after_ts`, all pages followed."""
    rows, fingerprint = [], None
    while True:
        query = {"event_name": name, "only_confirmed": "true", "limit": 200,
                 "order_by": "block_timestamp,asc", "min_block_timestamp": (after_ts + 1) * 1000}
        if fingerprint:
            query["fingerprint"] = fingerprint
        url = TRON_EVENT_API.format(TRON_USDT) + "?" + urllib.parse.urlencode(query)
        for attempt in range(8):
            try:
                with urllib.request.urlopen(urllib.request.Request(
                        url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as r:
                    d = json.load(r)
                if d.get("success"):
                    break
            except Exception:
                pass
            time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"no complete answer for {name} events after {after_ts}")
        for e in d["data"]:
            res = e["result"]
            rows.append({"event": name, "address": res.get("_user") or res["_blackListedUser"],
                         "amount_raw": res.get("_balance", ""), "ts": e["block_timestamp"] // 1000,
                         "block": e["block_number"], "tx_hash": e["transaction_id"]})
        fingerprint = (d.get("meta") or {}).get("fingerprint")
        if not fingerprint:
            return rows
        time.sleep(1)


def fetch_tron_later_events(read_to):
    """Blacklist events after the last one of the event file, up to the head reads.

    A head balance tests a reconstruction only if the address was neither released nor
    destroyed in between, and the event file ends before the head."""
    last = max((r for r in read_csv(TRON_EVENTS)), key=lambda r: int(r["ts"]))
    while tron_head_block() < read_to + CONFIRMATION_MARGIN:
        time.sleep(30)
    head = tron_head_block()
    rows = [r for name in BLACKLIST_EVENTS for r in event_pages(name, int(last["ts"]))]
    rows.sort(key=lambda r: (r["block"], r["event"], r["address"]))
    with open(TRON_LATER, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["event", "address", "amount_raw", "ts", "block",
                                           "tx_hash"], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    TRON_LATER_META.write_text(json.dumps({
        "after_ts": int(last["ts"]), "after_block": int(last["block"]),
        "head_block_at_start": head, "complete_through_block": head - CONFIRMATION_MARGIN,
        "head_reads_to_block": read_to, "fetched_utc": utc(time.time()),
        "events": dict(sorted(Counter(r["event"] for r in rows).items()))}, indent=1) + "\n")
    print(f"tron events after block {last['block']}: {len(rows)}, head {head}")
    return 0


# ---------------------------------------------------------------- Tronscan, second listing

class NotCached(Exception):
    """--offline, and the page was never fetched."""


class NoAnswer(Exception):
    """The listing gave no usable page after every retry."""


class Tronscan:
    """Keyless listing of one address's USDT transfer rows, pages cached as they arrive."""

    def __init__(self, cache_path, offline=False, fetch=None):
        self.cache, self.offline = Cache(cache_path), offline
        self.fetch = fetch or self._fetch
        self.gap, self.next, self.lock = 1.0 / TS_PER_S, 0.0, threading.Lock()

    def _wait(self):
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next)
            self.next = at + self.gap
        if at > now:
            time.sleep(at - now)

    def _fetch(self, query):
        req = urllib.request.Request(TRONSCAN + "?" + urllib.parse.urlencode(query),
                                     headers={"User-Agent": "Mozilla/5.0"})
        why = ""
        for i in range(TS_RETRIES):
            self._wait()
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    d = json.loads(r.read())
            except Exception as e:
                why = type(e).__name__
                time.sleep(min(60.0, 2.0 ** i))
                continue
            # an answer for another token or without a row list is not an empty window
            if (d.get("code") == 200 and isinstance(d.get("data"), list)
                    and (d.get("tokenInfo") or {}).get("tokenId") == TRON_USDT):
                return d["data"]
            why = f"code {d.get('code')}"
            time.sleep(min(60.0, 2.0 ** i))
        raise NoAnswer(f"Tronscan gave no usable answer ({why})")

    def page(self, address, direction, t0, t1, start):
        query = {"address": address, "trc20Id": TRON_USDT, "direction": direction,
                 "limit": TS_PAGE, "start": start, "start_timestamp": t0 * 1000,
                 "end_timestamp": t1 * 1000}
        hit = self.cache.get(TRONSCAN, "page", query)
        if hit is not None:
            return hit["value"]
        if self.offline:
            raise NotCached(f"{address}: Tronscan page not cached")
        rows = [[r.get(k) for k in TS_ROW] for r in self.fetch(query)]
        self.cache.put(TRONSCAN, "page", query, {"fetched_utc": utc(time.time()), "value": rows})
        return rows

    def window(self, address, direction, t0, t1):
        """Every row with a block timestamp in [t0, t1] seconds, and the pages it took."""
        rows, start, pages = [], 0, 0
        while True:
            got = self.page(address, direction, t0, t1, start)
            pages += 1
            rows += got
            # a page can be short and still not the last (47 rows, then 8 more at the next
            # offset, measured): only an empty page ends a window
            if not got:
                return [dict(zip(TS_ROW, r)) for r in rows], pages
            start += TS_PAGE
            if start >= TS_MAX_ROWS:
                break
        # the next page would sit at the offset that is answered empty: read two halves instead
        if t1 == t0:
            raise NoAnswer(f"{address}: one second holds {TS_MAX_ROWS} rows; cannot split")
        mid = (t0 + t1) // 2
        a, b = self.window(address, direction, t0, mid), self.window(address, direction, mid + 1, t1)
        return a[0] + b[0], pages + a[1] + b[1]


def usdt_transfers(rows):
    """Successful USDT transfers among listing rows, and how many rows are not.

    The listing labels a row "Transfer" or leaves the label blank; the blank ones are
    transfers too. A reverted or failed transaction moved nothing."""
    out = []
    for r in rows:
        if (r["event_type"] in ("Transfer", "") and r["id"] == TRON_USDT and not r["revert"]
                and r["contract_ret"] == "SUCCESS"):
            out.append({"tx_hash": r["hash"], "block": int(r["block"]),
                        "ts": int(r["block_timestamp"]) // 1000, "from": r["from"],
                        "to": r["to"], "value_raw": int(r["amount"]),
                        "event_type": r["event_type"]})
    out.sort(key=lambda r: (r["block"], r["tx_hash"], r["from"], r["to"], r["value_raw"]))
    return out, len(rows) - len(out)


def write_rows(path, fields, rows):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def in_threads(fn, items, label):
    """fn over items on the worker pool, in order; an exception is returned in place."""
    def safe(x):
        try:
            return fn(x)
        except (NotCached, NoAnswer) as e:
            return e
    out = []
    with concurrent.futures.ThreadPoolExecutor(TS_WORKERS) as pool:
        for n, got in enumerate(pool.map(safe, items), 1):
            out.append(got)
            if n % 250 == 0:
                print(f"{label}: {n}/{len(items)}", file=sys.stderr, flush=True)
    return out


def not_cached(results, label, cache_path):
    """Whether an offline replay lacks pages; it then leaves the committed CSVs alone."""
    missing = sum(1 for r in results if isinstance(r, NotCached))
    if missing:
        print(f"tronscan {label}: {missing} windows are not in "
              f"{cache_path.relative_to(ROOT)}; CSVs left as they are")
    return bool(missing)


def tronscan_later_inflows(offline=False):
    """Incoming transfers between a freeze and its later level, from the listing: for exact
    freezes whose later level is higher, and for freezes without an exact balance."""
    import balance_at_freeze as BA
    tables = BA.tron_tables()
    targets = BA.inflow_targets(tables) + BA.backward_targets(tables)
    ts = Tronscan(TS_LATER_CACHE, offline)
    got = in_threads(lambda t: ts.window(t["address"], TS_INCOMING, t["exec_ts"] + 1,
                                         t["level_ts"]), targets, "later inflows")
    if not offline:
        ts.cache.compact()
    if not_cached(got, "later inflows", TS_LATER_CACHE):
        return 1
    rows, status = [], []
    for t, res in zip(targets, got):
        st = {"address": t["address"], "tx_id": t["tx_id"], "kind": t["kind"],
              "from_ts": t["exec_ts"] + 1, "to_ts": t["level_ts"],
              "level_block": t["level_block"], "requests": 0, "rows": 0,
              "rows_not_transfers": 0, "rows_after_level": 0, "transfers": 0, "complete": 0,
              "note": ""}
        if isinstance(res, Exception):
            st["note"] = str(res)
        else:
            listed, dropped = usdt_transfers(res[0])
            mine = [x for x in listed if x["to"] == t["address"] and x["from"] != t["address"]
                    and x["block"] <= t["level_block"]]
            rows += [{"address": t["address"], "tx_id": t["tx_id"], **x} for x in mine]
            st.update(requests=res[1], rows=len(res[0]), rows_not_transfers=dropped,
                      rows_after_level=sum(1 for x in listed if x["block"] > t["level_block"]),
                      transfers=len(mine), complete=1)
        status.append(st)
    write_rows(LATER_INFLOWS, LATER_FIELDS, [{k: r[k] for k in LATER_FIELDS} for r in rows])
    write_rows(LATER_STATUS, LATER_STATUS_FIELDS, status)
    short = sum(1 for s in status if not s["complete"])
    print(f"tronscan later inflows: {len(status)} freezes, {len(rows)} transfers, "
          f"{short} incomplete")
    return 1 if short else 0


def compare_history(address, exec_ts, local, when, listed):
    """Local history rows against listing rows of one address up to `exec_ts`, as multisets of
    (transaction, sender, recipient, value). A transfer to oneself changes no balance and a
    two-sided listing may hold it once or twice, so it is compared as present or absent."""
    mine = Counter({k: n for k, n in local.items() if when[k] <= exec_ts})
    theirs, seconds = Counter(), {}
    for x in listed:
        k = (x["tx_hash"], x["from"], x["to"], x["value_raw"])
        theirs[k] += 1
        seconds[k] = x["ts"]
    for k in set(mine) | set(theirs):
        if k[1] == k[2]:
            mine[k], theirs[k] = min(mine[k], 1), min(theirs[k], 1)
    both = mine & theirs

    def side(c, i):
        """Count and sum of transfers received (i = 2) or sent (i = 1), self-transfers left out."""
        keys = [k for k in c if k[i] == address and k[1] != k[2]]
        return sum(c[k] for k in keys), sum(c[k] * k[3] for k in keys)
    lin, lout, tin, tout = side(mine, 2), side(mine, 1), side(theirs, 2), side(theirs, 1)
    diffs = [{"only_in": name, "tx_hash": k[0], "ts": (when if name == "local" else seconds)[k],
              "from": k[1], "to": k[2], "value_raw": k[3]}
             for name, c in (("local", mine - theirs), ("listing", theirs - mine))
             for k in sorted(c.elements())]
    return {"local_in_n": lin[0], "local_in_raw": lin[1], "local_out_n": lout[0],
            "local_out_raw": lout[1], "listing_in_n": tin[0], "listing_in_raw": tin[1],
            "listing_out_n": tout[0], "listing_out_raw": tout[1],
            "matched": sum(both.values()), "only_local": sum((mine - theirs).values()),
            "only_listing": sum((theirs - mine).values()),
            "matched_in_another_second": sum(n for k, n in both.items() if when[k] != seconds[k]),
            "local_net_raw": lin[1] - lout[1], "listing_net_raw": tin[1] - tout[1]}, diffs


def tronscan_histories(offline=False):
    """The local history of each sampled address against the listing, up to its freeze."""
    import balance_at_freeze as BA
    missing = [str(p.relative_to(ROOT)) for _, store, status in TRON_STORES
               for p in (store, status) if not p.exists()]
    if missing:
        print("tronscan histories: history stores absent, comparison left as it is: "
              + ", ".join(missing))
        return 1
    targets = BA.completeness_targets()
    wanted = {t["address"] for t in targets}
    _, expect = tron_fetch_records()
    stores = [load_store(label, store, expect, wanted)[0] for label, store, _ in TRON_STORES]
    ts = Tronscan(TS_HISTORY_CACHE, offline)
    got = in_threads(lambda t: ts.window(t["address"], TS_BOTH, TS_EPOCH, t["exec_ts"]),
                     targets, "histories")
    if not offline:
        ts.cache.compact()
    if not_cached(got, "histories", TS_HISTORY_CACHE):
        return 1
    rows, diffs = [], []
    for t, res in zip(targets, got):
        a = t["address"]
        row = {"address": a, "tx_id": t["tx_id"], "exec_ts": t["exec_ts"],
               "reason": t["reason"], "stratum": t["stratum"], "complete": 0, "note": ""}
        if isinstance(res, Exception):
            row["note"] = str(res)
        else:
            listed, dropped = usdt_transfers(res[0])
            local, when = merge_histories([s.get(a, ()) for s in stores])
            cmp, mine = compare_history(a, t["exec_ts"], local, when, listed)
            row.update(cmp, requests=res[1], listing_rows=len(res[0]),
                       listing_rows_not_transfers=dropped, complete=1)
            diffs += [{"address": a, "tx_id": t["tx_id"], **d} for d in mine]
        rows.append({k: row.get(k, "") for k in COMPLETENESS_FIELDS})
    write_rows(COMPLETENESS, COMPLETENESS_FIELDS, rows)
    write_rows(DIFFERENCES, DIFFERENCE_FIELDS, diffs)
    short = sum(1 for r in rows if not r["complete"])
    print(f"tronscan histories: {len(rows)} addresses, {len(diffs)} differing transfers, "
          f"{short} incomplete")
    return 1 if short else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--eth", action="store_true", help="archive reads of the Ethereum balances")
    ap.add_argument("--offline", action="store_true",
                    help="with --eth or --tronscan: no network, the cache only")
    ap.add_argument("--tron-histories", action="store_true",
                    help="rebuild the compact Tron table from the local history stores")
    ap.add_argument("--tron-head", action="store_true",
                    help="head-state balance and blacklist flag of every frozen Tron address")
    ap.add_argument("--tronscan", action="store_true",
                    help="later inflows and history completeness from the Tronscan listing")
    args = ap.parse_args()
    if not (args.eth or args.tron_histories or args.tron_head or args.tronscan):
        ap.error("nothing to do: give --eth, --tron-histories, --tron-head and/or --tronscan")
    code = 0
    if args.eth:
        code |= fetch_eth(args.offline)
    if args.tron_histories:
        code |= tron_histories()
    if args.tron_head:
        code |= fetch_tron_head()
    if args.tronscan:
        # the comparison sample includes the freezes the inflow identity fails for
        code |= tronscan_later_inflows(args.offline)
        code |= tronscan_histories(args.offline)
    sys.exit(code)


if __name__ == "__main__":
    main()

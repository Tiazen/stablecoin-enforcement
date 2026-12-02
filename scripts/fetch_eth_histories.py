#!/usr/bin/env python3
"""Fetch the USDT transfer history of every covered Ethereum blacklist address, as sender or
recipient, from the token's first block to the store's end block.

Method   Etherscan v2 account/tokentx on the USDT contract, ascending, the endpoint
         scripts/fetch_eth_control_history.py reads. Measured on this endpoint: a page
         holds at most 1000 rows whatever `offset` asks for; the provider also limits
         page * offset to 10000. So a history is walked by start block: of a full page the
         rows of its last block are dropped and the next request starts at that block,
         which returns the block whole. No row is read twice and none is deduplicated, so
         equal rows of one transaction keep their multiplicity. A block that alone fills a
         page is read page by page. An answer holding a row outside the request is refused.
Complete An address is complete when a page comes back short. With --max-requests an
         address that needs more stops there, is kept as an ascending prefix ending on a
         whole block, marked incomplete, and resumed from the cache by a later run.
Cache    Accepted answers are appended, one gzip NDJSON file per address, to a directory
         outside the repository ($ETH_HISTORIES_CACHE, default
         ~/.cache/assets_lock/eth_histories). With a full cache --offline rebuilds the
         store without a key or the network. The key never enters the cache or outputs.

Usage : python3 scripts/fetch_eth_histories.py [--offline] [--max-requests N] [--workers N]
Key   : ETHERSCAN_API_KEY (environment, else .env.local)
Input : data/eth_histories_spec.csv
Output: data/eth_histories/part-NN.csv.gz, data/eth_histories_status.csv
        (format: scripts/eth_histories.py)
"""
import argparse, csv, gzip, io, json, os, sys, threading, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_exact_outflows as fx
from eth_histories import END_BLOCK, FIELDS, SPEC, STATUS, STORE

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get("ETH_HISTORIES_CACHE")
             or Path.home() / ".cache" / "assets_lock" / "eth_histories")
PAGE = 1000
MAX_PAGES = 10             # the provider refuses page * offset above 10000
REQ_PER_S = 3.0
PART_ROWS = 400_000        # keeps a part well under 50 MB
STATUS_FIELDS = ["address", "requests", "attempts", "rows", "complete", "first_block",
                 "last_block", "note"]


def tokentx(params, key, thr):
    """One accepted answer: (list of rows, attempts). Errors never carry the URL or key."""
    if not key:
        raise fx.Offline("response not cached and ETHERSCAN_API_KEY is not set")
    url = fx.ETHERSCAN + "?" + urllib.parse.urlencode(
        {"chainid": 1, "module": "account", "action": "tokentx", **params, "apikey": key})
    why = ""
    for i in range(fx.RETRIES):
        thr.wait()
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                d = json.load(r)
        except Exception as e:
            why = type(e).__name__
            fx.backoff(i)
            continue
        res = d.get("result")
        if isinstance(res, list) and (d.get("status") == "1"
                                      or d.get("message") == "No transactions found"):
            return res, i + 1
        why = str(d.get("message")) + " " + (res if isinstance(res, str) else "")[:120]
        fx.backoff(i)
    raise fx.FetchError(f"Etherscan gave no usable answer ({why.strip()})")


class AddressCache:
    """Accepted answers of one address: {"k": [from, to, page], "attempts": n, "v": rows}."""

    def __init__(self, address):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.address, self.path, self.d = address, CACHE / f"{address}.ndjson.gz", {}
        if self.path.exists():
            try:
                with gzip.open(self.path, "rt") as f:
                    for line in f:
                        r = json.loads(line)
                        self.d[tuple(r["k"])] = r
            except (EOFError, ValueError, OSError):   # a write cut short by an interrupted run
                self.rewrite()

    def rewrite(self):
        with gzip.open(self.path, "wt") as f:
            for r in self.d.values():
                f.write(json.dumps(r, separators=(",", ":")) + "\n")

    def page(self, key, thr, lo, hi, page):
        k = (lo, hi, page)
        if k not in self.d:
            rows, attempts = tokentx(request(self.address, lo, hi, page), key, thr)
            self.d[k] = {"k": list(k), "attempts": attempts, "v": rows}
            with gzip.open(self.path, "at") as f:
                f.write(json.dumps(self.d[k], separators=(",", ":")) + "\n")
        return self.d[k]["v"], self.d[k]["attempts"]


def request(address, lo, hi, page):
    return {"contractaddress": fx.ETH_USDT, "address": address, "startblock": lo,
            "endblock": hi, "page": page, "offset": PAGE, "sort": "asc"}


def row(address, lo, hi, t):
    r = {"address": address, "block": int(t["blockNumber"]),
         "tx_index": int(t["transactionIndex"]), "ts": int(t["timeStamp"]),
         "tx_hash": t["hash"].lower(), "from": t["from"].lower(), "to": t["to"].lower(),
         "value_raw": int(t["value"])}
    if (t["contractAddress"].lower() != fx.ETH_USDT or address not in (r["from"], r["to"])
            or not lo <= r["block"] <= hi):
        raise fx.FetchError("answer contains a row outside the request")
    return r


def walk(read, address, end_block, max_requests=0):
    """(rows in the provider's ascending order, status row) for one address to `end_block`.

    `read(lo, hi, page)` answers one request: (provider rows, attempts)."""
    st = {"address": address, "requests": 0, "attempts": 0, "rows": 0, "complete": 0,
          "first_block": "", "last_block": "", "note": ""}
    rows, frm = [], 0

    def take(lo, hi, page):
        answer, attempts = read(lo, hi, page)
        st["requests"] += 1
        st["attempts"] += attempts
        got = [row(address, lo, hi, t) for t in answer]
        if any(a["block"] > b["block"] for a, b in zip(got, got[1:])):
            raise fx.FetchError("answer is not in ascending block order")
        return got

    try:
        while True:
            if max_requests and st["requests"] >= max_requests:
                st["note"] = f"stopped at --max-requests {max_requests}"
                break
            got = take(frm, end_block, 1)
            if len(got) < PAGE:
                rows += got
                st["complete"] = 1
                break
            last = got[-1]["block"]
            if last > frm:
                # the last block of a full page may be cut: read it again, whole
                rows += [r for r in got if r["block"] < last]
                frm = last
                continue
            # one block fills the page: resuming from it would return the same page for ever
            block = got
            for page in range(2, MAX_PAGES + 2):
                if page > MAX_PAGES:
                    raise fx.FetchError(f"block {frm} holds more than {PAGE * MAX_PAGES} rows")
                more = take(frm, frm, page)
                block += more
                if len(more) < PAGE:
                    break
            rows += block
            frm += 1
    except fx.Offline:
        st["note"] = "response not cached"
    except fx.FetchError as e:
        st["note"] = str(e)
    st["rows"] = len(rows)
    if rows:
        st["first_block"], st["last_block"] = rows[0]["block"], rows[-1]["block"]
    return rows, st


def address_history(key, thr, address, max_requests):
    cache = AddressCache(address)
    return walk(lambda lo, hi, page: cache.page(key, thr, lo, hi, page), address, END_BLOCK,
                max_requests)


class Parts:
    """Byte-reproducible gzip parts; an address is never split across two."""

    def __init__(self):
        STORE.mkdir(parents=True, exist_ok=True)
        for old in STORE.glob("part-*.csv.gz"):
            old.unlink()
        self.n, self.rows, self.raw, self.gz, self.w = 0, 0, None, None, None

    def write(self, rows):
        if self.w is None or self.rows + len(rows) > PART_ROWS and self.rows:
            self.close()
            self.raw = open(STORE / f"part-{self.n:02d}.csv.gz", "wb")
            self.gz = gzip.GzipFile(filename="", mode="wb", fileobj=self.raw, mtime=0)
            text = io.TextIOWrapper(self.gz, newline="")
            self.w = csv.DictWriter(text, fieldnames=FIELDS, lineterminator="\n")
            self.w.writeheader()
            self.text, self.n, self.rows = text, self.n + 1, 0
        self.w.writerows(rows)
        self.rows += len(rows)

    def close(self):
        if self.w is not None:
            self.text.flush()
            self.gz.close()
            self.raw.close()
            self.w = None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--offline", action="store_true",
                    help="use the cache only; a missing response leaves its address incomplete")
    ap.add_argument("--max-requests", type=int, default=0,
                    help="stop a series after this many requests (0: no limit)")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    fx.OFFLINE = a.offline
    key, thr = fx.load_key("ETHERSCAN_API_KEY"), fx.Throttle(REQ_PER_S)
    with open(SPEC, newline="") as f:
        addresses = sorted({r["address"].lower() for r in csv.DictReader(f)})

    lock, done = threading.Lock(), [0]

    def fetch(address):
        rows, st = address_history(key, thr, address, a.max_requests)
        with lock:
            done[0] += 1
            if done[0] % 100 == 0 or not st["complete"]:
                print(f"{done[0]}/{len(addresses)} {address} rows={st['rows']} "
                      f"complete={st['complete']} {st['note']}", file=sys.stderr, flush=True)
        return rows, st

    out, status = Parts(), []
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        # map keeps the sorted address order, so the parts do not depend on thread timing
        for rows, st in ex.map(fetch, addresses):
            out.write(rows)
            status.append(st)
    out.close()
    fx.write_csv(STATUS, STATUS_FIELDS, status)
    bad = [s for s in status if not s["complete"]]
    print(f"{len(status)} addresses, {sum(s['rows'] for s in status)} rows, "
          f"{sum(s['requests'] for s in status)} requests, {len(bad)} incomplete -> "
          f"{STORE.relative_to(ROOT)}/, {STATUS.relative_to(ROOT)}", file=sys.stderr)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()

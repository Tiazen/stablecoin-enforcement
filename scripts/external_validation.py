#!/usr/bin/env python3
"""Reconcile our USDT reconstruction with BitOK and BlockSec on their own terms.

BitOK publishes event tables, a per-proposal window table and the scripts that built them;
BlockSec publishes calendar-2025 counts in an article. This script restricts our committed
data to each source's date range and definitions and compares quantity by quantity.

Usage:  python3 scripts/external_validation.py               offline, from committed files
        python3 scripts/external_validation.py --fetch       download whatever is not cached
        python3 scripts/external_validation.py --record-git  authors' repository only: re-read
                                         the event files' commits
        python3 scripts/external_validation.py --memo PATH   authors' repository only: re-read
                                         from that tracked note when BitOK's article was read
Inputs: data/eth_{added,removed,destroyed}.csv, data/tron_blacklist_events.csv,
        data/{eth,tron}_multisig_events.csv, results/eth_windows_derived.csv,
        data/tron_freeze_windows_input.csv, results/outputs.json,
        data/{eth,tron}_balance_at_freeze.csv, results/balance_at_freeze.json, data/external/**
Output: results/external_validation.json, results/external_validation.md
"""
import argparse
import calendar
import csv
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "data/external"
BITOK_DIR = EXT / "bitok"
BLOCKSEC_FILE = EXT / "blocksec/figures.json"
INPUTS_FILE = EXT / "onchain/submission_inputs.json"
GIT_RECORD = EXT / "our_event_files_git.json"
OUT_JSON = ROOT / "results/external_validation.json"
OUT_MD = ROOT / "results/external_validation.md"

BITOK_REPO = "https://github.com/BitOKorg/tether-blacklist-research"
BITOK_COMMIT = "feb98a4c08ff3b85434d978266c0df811d1b2223"
BITOK_RAW = f"https://raw.githubusercontent.com/BitOKorg/tether-blacklist-research/{BITOK_COMMIT}/"
BITOK_FILES = {
    "data/eth_blacklist_events.csv": "USDT blacklist events, Ethereum",
    "data/tron_blacklist_events.csv": "USDT blacklist events, Tron",
    "data/summary/window_stats_by_action.csv": "published window statistics",
    "data/eth_blockings.csv": "per-proposal table behind the statistics, Ethereum",
    "data/tron_blockings.csv": "per-proposal table behind the statistics, Tron",
    "scripts/_chains.py": "study window timestamps",
    "scripts/build_blocking_table.py": "inclusion rules and period cut",
    "scripts/build_summary_tables.py": "definition of n and of the statistics",
    "scripts/eth_multisig_events.py": "event collection range, Ethereum multisig",
    "scripts/tron_multisig_events.py": "event collection range, Tron multisig",
    "scripts/eth_blacklist_events.py": "event collection range, Ethereum USDT",
    "scripts/tron_blacklist_events.py": "event collection range, Tron USDT",
    "LICENSE": "code licence",
    "LICENSE-DATA": "data licence",
}
BLOCKSEC_URL = ("https://blocksec.com/blog/"
                "1-26-billion-frozen-usdt-blacklisting-on-ethereum-and-tron-in-2025")
BLOCKSEC_YEAR = 2025
BLOCKSEC_EXTRACTION = 3  # bump when fetch_blocksec keeps more of the page
BLOCKSEC_OFFSETS_H = (0, 8, -5)  # the page's stated UTC, then Hong Kong and US Eastern

USDT = {"eth": "0xdac17f958d2ee523a2206206994597c13d831ec7",
        "tron": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"}
MULTISIG = {"eth": "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828",
            "tron": "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"}
SUBMIT_SELECTOR = "c6427474"  # submitTransaction(address,uint256,bytes)
SELECTOR_ACTION = {"0x0ecb93c0": "addBlackList", "0xe4997dc5": "removeBlackList",
                   "0xf3bdc228": "destroyBlackFunds"}
ACTION_EVENT = {"addBlackList": "AddedBlackList", "removeBlackList": "RemovedBlackList",
                "destroyBlackFunds": "DestroyedBlackFunds"}
EVENT_ACTION = {v: k for k, v in ACTION_EVENT.items()}
ACTIONS = tuple(ACTION_EVENT)
PERIODS = ("pre", "post", "all")
PROPOSAL_EVENTS = ("Submission", "Confirmation", "Execution", "ExecutionFailure", "Revocation")
STAT_COLUMNS = ("median_h", "mean_h", "p90_h", "p99_h", "max_h")
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
MIN_INTERVAL_S = 0.6  # keys are shared with sibling fetchers: stay under 2 requests/s
EVENT_FILES = ("data/eth_added.csv", "data/eth_removed.csv", "data/eth_destroyed.csv",
               "data/tron_blacklist_events.csv", "data/eth_multisig_events.csv",
               "data/tron_multisig_events.csv")
DERIVED_FILES = ("results/eth_windows_derived.csv", "data/tron_freeze_windows_input.csv",
                 "results/outputs.json")
BALANCE_FILES = {"eth": "data/eth_balance_at_freeze.csv", "tron": "data/tron_balance_at_freeze.csv"}
BALANCE_ARTEFACT = "results/balance_at_freeze.json"


# ---------------------------------------------------------------- normalisation

def norm_hash(value):
    """Transaction hash as 64 lower-case hex digits, with or without a 0x prefix."""
    h = str(value).strip().lower()
    return h[2:] if h.startswith("0x") else h

def norm_log_index(value):
    """Log index as int; Etherscan writes index 0 as the bare string "0x"."""
    if value is None:
        return None
    s = str(value).strip().lower()
    if s in ("", "0x"):
        return 0
    return int(s, 16) if s.startswith("0x") else int(s)

def b58check_decode(text):
    num = 0
    for ch in text:
        num = num * 58 + B58.index(ch)
    raw = num.to_bytes(25, "big")
    if hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4] != raw[21:]:
        raise ValueError(f"bad base58check checksum: {text}")
    return raw[:21]

def tron_hex(address):
    """Tron address in any of its three spellings -> 0x + 40 lower-case hex digits."""
    a = str(address).strip()
    if a.startswith("T") and len(a) == 34:
        return "0x" + b58check_decode(a)[1:].hex()
    a = a.lower()
    a = a[2:] if a.startswith("0x") else a
    if len(a) == 42 and a.startswith("41"):
        a = a[2:]
    if len(a) != 40 or any(c not in "0123456789abcdef" for c in a):
        raise ValueError(f"not a Tron address: {address}")
    return "0x" + a

def norm_address(chain, address):
    return tron_hex(address) if chain == "tron" else str(address).strip().lower()

def period_of(submission_ts, pivot_ts):
    """BitOK's cut: a proposal submitted at the pivot second already counts as post."""
    return "post" if submission_ts >= pivot_ts else "pre"

def utc(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc)

def iso(ts):
    return utc(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- statistics

def quantile(values, q):
    """Linear interpolation between order statistics (the pandas default BitOK uses)."""
    v = sorted(values)
    pos = (len(v) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)

def window_stats(windows_s):
    """BitOK's summary columns, in hours rounded to two decimals, over executed windows."""
    h = [w / 3600 for w in windows_s]
    if not h:
        return {"n_executed": 0, **{c: None for c in STAT_COLUMNS}}
    return {"n_executed": len(h),
            "median_h": round(statistics.median(h), 2),
            "mean_h": round(math.fsum(h) / len(h), 2),
            "p90_h": round(quantile(h, 0.9), 2),
            "p99_h": round(quantile(h, 0.99), 2),
            "max_h": round(max(h), 2)}

def pct_change(before, after):
    return None if not before else round(100 * (after - before) / before, 1)


# ---------------------------------------------------------------- event matching

def match_events(ours, theirs):
    """Match two event lists on (event, tx hash, log index).

    When one side carries no log index the key drops to (event, tx hash), which is only
    sound if that key is unique on both sides, so a duplicate raises instead of matching.
    """
    use_index = all(r["log_index"] is not None for r in ours + theirs)

    def keyed(rows, side):
        out = {}
        for r in rows:
            k = (r["event"], r["hash"]) + ((r["log_index"],) if use_index else ())
            if k in out:
                raise ValueError(f"duplicate match key on {side} side: {k}")
            out[k] = r
        return out

    a, b = keyed(ours, "our"), keyed(theirs, "their")
    mismatched = []
    for k in sorted(set(a) & set(b)):
        fields = [f for f in ("address", "block", "ts", "amount_raw") if a[k][f] != b[k][f]]
        if fields:
            mismatched.append({"key": list(k), "fields": fields})
    return {"key": "event, tx_hash, log_index" if use_index else "event, tx_hash",
            "matched": sorted(set(a) & set(b)),
            "only_ours": [a[k] for k in sorted(set(a) - set(b))],
            "only_theirs": [b[k] for k in sorted(set(b) - set(a))],
            "field_mismatches": mismatched}


# ---------------------------------------------------------------- proposals

def build_proposals(events, ts_start=None, ts_end=None):
    """One record per multisig proposal, under BitOK's rules when a window is given.

    Only events inside [ts_start, ts_end] are seen. A proposal needs a Submission in that
    range; its execution is the first Execution event in the range, and ExecutionFailure is
    not an execution.
    """
    groups = defaultdict(list)
    for e in events:
        if e["event"] not in PROPOSAL_EVENTS:
            continue
        if ts_start is not None and not ts_start <= e["ts"] <= ts_end:
            continue
        groups[e["tx_id"]].append(e)
    out = {}
    for tx_id, g in groups.items():
        g.sort(key=lambda e: (e["block"], e["order"]))
        subs = [e for e in g if e["event"] == "Submission"]
        if not subs:
            continue
        exes = [e for e in g if e["event"] == "Execution"]
        n = Counter(e["event"] for e in g)
        out[tx_id] = {"tx_id": tx_id, "submission_ts": subs[0]["ts"],
                      "submission_hash": subs[0]["hash"],
                      "execution_ts": exes[0]["ts"] if exes else None,
                      "execution_hash": exes[0]["hash"] if exes else None,
                      "confirmations": n["Confirmation"], "revocations": n["Revocation"],
                      "execution_failures": n["ExecutionFailure"]}
    return out

def decode_submission(calldata):
    """submitTransaction(destination, value, data) -> destination, inner selector, target."""
    d = norm_hash(calldata)
    if d[:8] != SUBMIT_SELECTOR:
        return None
    body = d[8:]
    offset = int(body[128:192], 16) * 2
    length = int(body[offset:offset + 64], 16)
    payload = body[offset + 64:offset + 64 + length * 2]
    return {"destination": "0x" + body[24:64],
            "selector": "0x" + payload[:8] if len(payload) >= 8 else "",
            "target": "0x" + payload[32:72] if len(payload) >= 72 else ""}

def action_of(decoded, usdt_hex):
    """BitOK's inclusion rule: destination is the USDT contract and the selector is one of three."""
    if not decoded or decoded["destination"] != usdt_hex:
        return None
    return SELECTOR_ACTION.get(decoded["selector"])


# ---------------------------------------------------------------- file access

def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def rel(path):
    return str(Path(path).relative_to(ROOT))

def load_our_blacklist(chain):
    rows = []
    if chain == "eth":
        for event, name in (("AddedBlackList", "eth_added"), ("RemovedBlackList", "eth_removed"),
                            ("DestroyedBlackFunds", "eth_destroyed")):
            for r in read_csv(ROOT / f"data/{name}.csv"):
                rows.append({"event": event, "hash": norm_hash(r["tx_hash"]),
                             "log_index": norm_log_index(r["log_index"]),
                             "address": norm_address(chain, r["address"]),
                             "block": int(r["block"]), "ts": int(r["ts"]),
                             "amount_raw": int(r["amount_raw"]) if r["amount_raw"] else None})
    else:
        # our Tron table was written without the event index, hence log_index None
        for r in read_csv(ROOT / "data/tron_blacklist_events.csv"):
            rows.append({"event": r["event"], "hash": norm_hash(r["tx_hash"]), "log_index": None,
                         "address": norm_address(chain, r["address"]),
                         "block": int(r["block"]), "ts": int(r["ts"]),
                         "amount_raw": int(r["amount_raw"]) if r["amount_raw"] else None})
    return rows

def load_their_blacklist(chain):
    rows, form_mismatch = [], 0
    for r in read_csv(BITOK_DIR / f"data/{chain}_blacklist_events.csv"):
        address = norm_address(chain, r["address"])
        if chain == "tron" and address != norm_address(chain, r["address_hex"]):
            form_mismatch += 1
        amount = r["amount_usdt"]
        rows.append({"event": r["event"], "hash": norm_hash(r["txHash"]),
                     "log_index": norm_log_index(r["logIndex"]), "address": address,
                     "block": int(r["blockNumber"]), "ts": int(r["timestamp"]),
                     "amount_raw": int(Decimal(amount) * 10**6) if amount else None})
    return rows, form_mismatch

def load_our_multisig(chain):
    id_col = "tx_id" if chain == "eth" else "tx_id_param"
    rows = []
    for pos, r in enumerate(read_csv(ROOT / f"data/{chain}_multisig_events.csv")):
        if r["event"] not in PROPOSAL_EVENTS or r[id_col] == "":
            continue
        # the Tron census has no event index; file order is chain order within a block
        order = int(r["log_index"]) if chain == "eth" else pos
        rows.append({"event": r["event"], "tx_id": int(r[id_col]), "block": int(r["block"]),
                     "ts": int(r["ts"]), "hash": norm_hash(r["tx_hash"]), "order": order})
    return rows

def load_their_blockings(chain):
    out = {}
    for r in read_csv(BITOK_DIR / f"data/{chain}_blockings.csv"):
        out[int(r["txId"])] = {
            "action": r["action"], "target": norm_address(chain, r["target"]) if r["target"] else "",
            "submission_ts": int(r["submission_ts"]),
            "execution_ts": int(float(r["execution_ts"])) if r["execution_ts"] else None,
            "period": r["period"]}
    return out

def bitok_rules():
    """Window bounds, pivot and selectors, parsed from BitOK's own scripts at the pinned commit."""
    chains = (BITOK_DIR / "scripts/_chains.py").read_text()
    table = (BITOK_DIR / "scripts/build_blocking_table.py").read_text()
    summary = (BITOK_DIR / "scripts/build_summary_tables.py").read_text()

    def const(text, name, pattern=r"(\d+)"):
        m = re.search(rf"^{name}\s*=\s*{pattern}", text, re.M)
        if not m:
            sys.exit(f"BitOK constant {name} not found; the pinned scripts changed")
        return m.group(1)

    pivot = int(const(table, "ARTICLE_PIVOT_TS"))
    if pivot != int(const(chains, "TS_PIVOT")):
        sys.exit("BitOK pivot differs between _chains.py and build_blocking_table.py")
    theirs = {const(table, name, r'"(0x[0-9a-fA-F]{8})"').lower(): action
              for name, action in (("SEL_ADD", "addBlackList"), ("SEL_REM", "removeBlackList"),
                                   ("SEL_DESTROY", "destroyBlackFunds"))}
    if theirs != SELECTOR_ACTION:
        sys.exit("BitOK selectors differ from ours")
    for needle in (USDT["eth"], USDT["tron"].lower()):
        if needle not in table.lower():
            sys.exit(f"BitOK destination filter does not name {needle}")
    for needle in ('"n": len(seg)', 'seg["window_h"].dropna()', 'bl["exec_window_sec"]/3600'):
        if needle not in summary:
            sys.exit(f"BitOK summary rule changed: {needle}")
    return {"ts_start": int(const(chains, "TS_START")), "ts_pivot": pivot,
            "ts_end": int(const(chains, "TS_END"))}


# ---------------------------------------------------------------- network (only with --fetch)

_last_request = [0.0]

def http(url, body=None, headers=None, tries=7):
    """GET or POST with a global throttle and exponential back-off. Never echoes the URL."""
    for attempt in range(tries):
        wait = MIN_INTERVAL_S - (time.monotonic() - _last_request[0])
        if wait > 0:
            time.sleep(wait)
        _last_request[0] = time.monotonic()
        req = urllib.request.Request(url, data=body, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429, 500, 502, 503, 504):
                sys.exit(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}")
        except (urllib.error.URLError, TimeoutError):
            pass
        time.sleep(2 ** attempt)
    sys.exit(f"no answer from {urllib.parse.urlsplit(url).netloc} after {tries} attempts")

def api_key(name):
    """From the environment, else from .env.local; the value is never logged or cached."""
    if os.environ.get(name):
        return os.environ[name]
    env = ROOT / ".env.local"
    for line in env.read_text().splitlines() if env.exists() else ():
        key, _, value = line.partition("=")
        if key.replace("export", "").strip() == name:
            return value.strip().strip("'\"")
    sys.exit(f"{name} is not set")

def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def fetch_bitok():
    prov_path = BITOK_DIR / "provenance.json"
    prov = json.loads(prov_path.read_text()) if prov_path.exists() else {"files": {}}
    for path, role in BITOK_FILES.items():
        dest = BITOK_DIR / path
        if dest.exists() and path in prov["files"]:
            continue
        body, _ = http(BITOK_RAW + path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        prov["files"][path] = {"url": BITOK_RAW + path, "role": role, "bytes": len(body),
                               "sha256": hashlib.sha256(body).hexdigest(),
                               "retrieved_at_utc": now_utc()}
        print(f"  fetched {path}", flush=True)
    if "commit_committed_at" not in prov:
        api = f"https://api.github.com/repos/BitOKorg/tether-blacklist-research/commits/{BITOK_COMMIT}"
        body, _ = http(api, headers={"Accept": "application/vnd.github+json",
                                     "User-Agent": "external-validation"})
        commit = json.loads(body)["commit"]
        prov.update({"commit_api_url": api, "commit_authored_at": commit["author"]["date"],
                     "commit_committed_at": commit["committer"]["date"]})
        print("  fetched upstream commit date", flush=True)
    prov.update({"repository": BITOK_REPO, "commit": BITOK_COMMIT,
                 "licence": {"data": "CC BY 4.0, see LICENSE-DATA", "code": "MIT, see LICENSE",
                             "attribution": "BitOK (bitok.org)", "changes": "none, files are verbatim"}})
    write_bitok_provenance(prov)

def write_bitok_provenance(prov):
    (BITOK_DIR / "provenance.json").write_text(json.dumps(prov, indent=2) + "\n")
    lines = ["# BitOK files: provenance", "",
             f"Repository {BITOK_REPO}, commit `{BITOK_COMMIT}` (committed upstream "
             f"{prov['commit_committed_at']}). Files are verbatim copies under",
             "their upstream paths. Data: CC BY 4.0 (`LICENSE-DATA`), credit BitOK (bitok.org).",
             "Code: MIT (`LICENSE`). Written by `scripts/external_validation.py --fetch`;",
             "`provenance.json` is the machine-readable copy.", ""]
    read = prov.get("bitok_article_read")
    if read:
        lines += [f"The authors' internal memo states BitOK's article was read {read['date']}; the "
                  f"memo was committed {read['memo_committed_at']} (`{read['memo_first_commit'][:12]}`). "
                  "Recorded by `--record-git`; the memo itself is not published.", ""]
    lines += ["| File | Used for | Bytes | SHA-256 | Retrieved (UTC) |", "|---|---|---|---|---|"]
    for path, f in prov["files"].items():
        lines.append(f"| [{path}]({f['url']}) | {f['role']} | {f['bytes']} | `{f['sha256']}` "
                     f"| {f['retrieved_at_utc']} |")
    (BITOK_DIR / "PROVENANCE.md").write_text("\n".join(lines) + "\n")

def parse_number(cell):
    text = re.sub(r"[*$,M%]| days", "", cell).strip()
    return float(text) if "." in text else int(text)

def parse_usd(cell):
    """A dollar figure as published: number, unit suffix and decimals, so ours can be rounded alike."""
    m = re.search(r"\$([\d,]+(?:\.(\d+))?)([KMB]?)", cell)
    number = m.group(1).replace(",", "")
    return {"value": float(number) if m.group(2) else int(number), "unit": m.group(3),
            "decimals": len(m.group(2) or "")}

def extract_blocksec(body):
    """Figures, tables and the page line each was read from; not the article."""
    lines = body.decode("utf-8").splitlines()

    def line_with(pattern):
        hits = [l for l in lines if re.search(pattern, l)]
        if not hits:
            sys.exit(f"BlockSec page no longer contains /{pattern}/")
        return hits[0]

    def cell(pattern, column):
        line = line_with(pattern)
        return {"value": parse_number(line.strip("|").split("|")[column]), "line": line}

    def table(header, columns):
        """columns: name -> column index, or (index, parser) when the cell is not a plain number."""
        start = lines.index(line_with(header)) + 2
        rows = {}
        for line in lines[start:]:
            if not line.startswith("|"):
                break
            cells = [c.strip() for c in line.strip("|").split("|")]
            rows[cells[0].strip("*")] = {"line": line, **{
                name: col[1](cells[col[0]]) if isinstance(col, tuple) else parse_number(cells[col])
                for name, col in columns.items()}}
        return rows

    def usd_cell(pattern, column):
        line = line_with(pattern)
        return {**parse_usd(line.strip("|").split("|")[column]), "line": line}

    def top_five():
        start = lines.index(line_with(r"^\| Rank \| Amount \| Chain \|")) + 2
        rows = []
        for line in lines[start:]:
            if not line.startswith("|"):
                break
            cells = [c.strip() for c in line.strip("|").split("|")]
            rows.append({"rank": int(cells[0]), "amount": parse_usd(cells[1]), "chain": cells[2],
                         "date": cells[3],
                         "address": re.search(r"/scan/-?\d+/(\w+)\)", cells[4]).group(1),
                         "tx": re.search(r"/tx/\w+/(0x[0-9a-f]{64})\)", cells[5]).group(1),
                         "line": line})
        return rows

    def sentence(pattern):
        return re.search(pattern, line_with(pattern)).group(0)

    def prose(pattern):
        line = line_with(pattern)
        return {"value": parse_number(re.search(pattern, line).group(1)), "line": line}

    timezone_sentence = r"All timestamps and dates in this article are in [^.]*\."
    methodology = line_with(timezone_sentence)
    tron_top = (r"The largest single Tron freeze was (\$[\d.]+M) \(([A-Za-z]+ \d+)\) at address "
                r"\[`(T\w{33})`\]")
    tron_top_match = re.search(tron_top, line_with(tron_top))
    return {
        "title": line_with(r"^title: ").split(":", 1)[1].strip().strip('"'),
        "published": line_with(r"^(January|February|March|April|May|June|July|August|"
                               r"September|October|November|December) \d{1,2}, \d{4}$"),
        "figures": {
            "unique_addresses_total": cell(r"^\| Unique addresses blacklisted \|", 1),
            "addresses_removed": cell(r"^\| Addresses removed \|", 1),
            "destroyed_usd_m": cell(r"^\| Funds permanently destroyed \|", 1),
            "unique_addresses_tron": cell(r"^\| TRC20 \(Tron\) \|", 1),
            "unique_addresses_eth": cell(r"^\| ERC20 \(Ethereum\) \|", 1),
            "same_year_removed": prose(r"only (\d+) \(3\.6%\) were later removed"),
            "removal_events_pre_2025_addresses": prose(r"The other (\d+) removal events in 2025"),
            "removal_median_days": prose(r"\*\*Median time to removal\*\*: ([\d.]+) days"),
            "removal_mean_days": prose(r"\*\*Average time to removal\*\*: ([\d.]+) days"),
            "removal_max_days": prose(r"\*\*Longest wait\*\*: (\d+) days"),
        },
        "definition_lines": {
            "scope": line_with(r"^We analyzed all `AddedBlackList`, `RemovedBlackList`"),
            "deduplication": line_with(r"^Note: Our analysis counts unique addresses"),
            "timezone": re.search(timezone_sentence, methodology).group(0),
            "methodology": methodology,
        },
        "tables": {
            "monthly_addresses": table(r"^\| Month \| Addresses Blacklisted \|", {"addresses": 1}),
            "monthly_destroyed": table(r"^\| Month \| Events \| Amount Destroyed \|",
                                       {"events": 1, "usd_m": 2}),
            "weekday_addresses": table(r"^\| Day \| Addresses \|", {"addresses": 1}),
        },
        "frozen": {
            "total": usd_cell(r"^\| Total frozen balance \|", 1),
            "tron": usd_cell(r"^\| TRC20 \(Tron\) \|", 2),
            "eth": usd_cell(r"^\| ERC20 \(Ethereum\) \|", 2),
            "avg_balance_tron": usd_cell(r"^\| TRC20 \(Tron\) \|", 3),
            "avg_balance_eth": usd_cell(r"^\| ERC20 \(Ethereum\) \|", 3),
            "largest_tron": {"amount": parse_usd(tron_top_match.group(1)),
                             "date": tron_top_match.group(2), "address": tron_top_match.group(3),
                             "line": tron_top_match.group(0)},
            "monthly": table(r"^\| Month \| Addresses Blacklisted \| Amount Frozen \|",
                             {"frozen": (2, parse_usd)}),
            "bands": table(r"^\| Balance Range \|", {"addresses": 1, "frozen": (2, parse_usd)}),
            "top_five": top_five(),
            "wording": {
                "headline": sentence(r"\*\*[\d,]+ unique USDT addresses were blacklisted\*\*, "
                                     r"locking up \*\*\$[\d.]+ billion\*\* in frozen funds\."),
                "at_the_time_of_freezing": sentence(
                    r"\*\*[\d.]+% of blacklisted addresses had exactly zero balance\*\* at the "
                    r"time of freezing\."),
                "band_table_header": line_with(r"^\| Balance Range \|"),
                "top_five_header": line_with(r"^\| Rank \| Amount \| Chain \|")},
        },
        # where the page puts what we do not recompute, so the omission can be located
        "not_compared_lines": {"dashboard": line_with(r"USDT Freeze Dashboard")},
    }

def fetch_blocksec():
    old = json.loads(BLOCKSEC_FILE.read_text()) if BLOCKSEC_FILE.exists() else {}
    if old.get("extraction") == BLOCKSEC_EXTRACTION:
        return
    body, content_type = http(BLOCKSEC_URL, headers={"Accept": "text/markdown",
                                                     "User-Agent": "Mozilla/5.0"})
    meta = {"url": BLOCKSEC_URL, "retrieved_at_utc": now_utc(), "content_type": content_type,
            "sha256_body": hashlib.sha256(body).hexdigest(), "extraction": BLOCKSEC_EXTRACTION}
    if old.get("sha256_body") == meta["sha256_body"]:
        # same bytes as first retrieved, so the first retrieval time still describes them
        meta["retrieved_at_utc"] = old["retrieved_at_utc"]
    BLOCKSEC_FILE.parent.mkdir(parents=True, exist_ok=True)
    BLOCKSEC_FILE.write_text(json.dumps({**meta, **extract_blocksec(body)}, indent=2,
                                        ensure_ascii=False) + "\n")
    print(f"  fetched BlockSec figures -> {rel(BLOCKSEC_FILE)}", flush=True)

def git(*args, root=ROOT, text=True):
    """stdout of a git command in the tree; None when git refuses (no history, no such object)."""
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=text)
    return done.stdout if done.returncode == 0 else None

def record_git(root=ROOT, record_path=GIT_RECORD, files=EVENT_FILES):
    """Freeze, from git, the last commit that changed each event file.

    The offline run reads this record, never git's dates, so it gives the same answer in a
    tree exported without history or re-committed elsewhere.
    """
    out = {}
    for path in files:
        logged = (git("log", "-1", "--format=%H %cI %aI", "--", path, root=root) or "").split()
        if len(logged) != 3:
            sys.exit(f"{path} has no commit here; --record-git is for the authors' repository")
        commit, committed, authored = logged
        out[path] = {"last_commit": commit, "committed_at": committed, "authored_at": authored,
                     "sha256_at_that_commit": hashlib.sha256(
                         git("show", f"{commit}:{path}", root=root, text=False)).hexdigest()}
    record_path.write_text(json.dumps({
        "note": "Written by scripts/external_validation.py --record-git from `git log -1` per file.",
        "remotes_configured": len(git("remote", root=root).split()), "files": out}, indent=2) + "\n")
    print(f"  recorded git state -> {record_path.name}", flush=True)

def load_git_record(root=ROOT, record_path=GIT_RECORD, files=EVENT_FILES):
    """The shipped git record, plus a line saying how far it could be checked in this tree.

    The files' bytes are always checked against the hashes the record holds. Git is consulted
    only for recorded commits that exist in this repository: a copy committed afresh elsewhere
    has its own history, which says nothing about the authors' commits.
    """
    if not record_path.exists():
        sys.exit(f"missing {record_path.name}; run with --record-git in the authors' repository")
    record = json.loads(record_path.read_text())
    if set(record["files"]) != set(files):
        sys.exit(f"{record_path.name} does not cover the event files; run with --record-git")
    for path, f in record["files"].items():
        if sha256_file(root / path) != f["sha256_at_that_commit"]:
            sys.exit(f"{path} is not the committed file the git record describes")
    by_hash = "event files verified by content hash against the shipped git record"
    if not ((root / ".git").exists() and shutil.which("git")):
        return record, f"no git checkout here: {by_hash}"
    known = [p for p, f in record["files"].items()
             if git("cat-file", "-e", f["last_commit"] + "^{commit}", root=root) is not None]
    for path in known:
        head = (git("log", "-1", "--format=%H", "--", path, root=root) or "").strip()
        if head != record["files"][path]["last_commit"]:
            sys.exit(f"{path} has a newer commit than the git record; run with --record-git")
    if not known:
        return record, f"git checkout without the recorded commits (not the authors' history): {by_hash}"
    if len(known) < len(files):
        return record, (f"{len(known)} of {len(files)} recorded commits exist here and were "
                        f"re-checked against git; {by_hash}")
    return record, f"authors' history: every event file re-checked against git; {by_hash}"

def record_article_read(memo_path):
    """When the authors read BitOK's article: the note's own line and the commit that holds it.

    The note is private and named on the command line only; the published tree carries the
    recorded fact in provenance.json and needs neither the note nor this step.
    """
    logged = (git("log", "--reverse", "--format=%H %cI", "--", memo_path) or "").split("\n")[0].split()
    if len(logged) != 2:
        sys.exit(f"{memo_path} has no commit in this repository")
    commit, committed = logged
    memo = git("show", f"{commit}:{memo_path}", text=False)
    stated = re.search(r"^.*\(read (\d{4}-\d{2}-\d{2})\).*$", memo.decode("utf-8"), re.M)
    if not stated:
        sys.exit(f"{memo_path} at {commit[:12]} does not state when the article was read")
    prov = json.loads((BITOK_DIR / "provenance.json").read_text())
    prov["bitok_article_read"] = {
        "date": stated.group(1), "line": stated.group(0),
        "stated_in": "an internal memo of the authors, not part of the published tree; the "
                     "commit and hash below identify it in their repository",
        "memo_first_commit": commit, "memo_committed_at": committed,
        "memo_sha256_at_that_commit": hashlib.sha256(memo).hexdigest()}
    write_bitok_provenance(prov)
    print("  recorded when the BitOK article was read -> provenance.json", flush=True)

def unexecuted_in_window(chain, rules):
    props = build_proposals(load_our_multisig(chain), rules["ts_start"], rules["ts_end"])
    return {t: p for t, p in props.items() if p["execution_ts"] is None}

def fetch_submission_inputs(rules):
    """Calldata of the Submission transaction for every in-window proposal with no Execution.

    A missing or malformed answer aborts the run; nothing is cached for it, so the offline
    pass cannot mistake a failed request for an absent proposal.
    """
    cache = json.loads(INPUTS_FILE.read_text()) if INPUTS_FILE.exists() else {}
    for chain in USDT:
        cache.setdefault("records", {}).setdefault(chain, {})
    for chain in USDT:
        need = unexecuted_in_window(chain, rules)
        todo = [t for t in sorted(need) if str(t) not in cache["records"][chain]]
        key = api_key("ETHERSCAN_API_KEY" if chain == "eth" else "TRONGRID_API_KEY") if todo else None
        for tx_id in todo:
            tx_hash = need[tx_id]["submission_hash"]
            if chain == "eth":
                params = {"chainid": 1, "module": "proxy", "action": "eth_getTransactionByHash",
                          "txhash": "0x" + tx_hash}
                endpoint = "https://api.etherscan.io/v2/api"
                for attempt in range(6):
                    raw, _ = http(endpoint + "?" + urllib.parse.urlencode({**params, "apikey": key}))
                    answer = json.loads(raw)
                    if isinstance(answer.get("result"), dict):
                        break
                    time.sleep(2 ** attempt)  # Etherscan reports rate limits in a 200 body
                else:
                    sys.exit(f"eth proposal {tx_id}: no transaction returned")
                request = {"endpoint": endpoint, "params": params}
                got = norm_hash(answer["result"]["hash"])
            else:
                endpoint = "https://api.trongrid.io/wallet/gettransactionbyid"
                request = {"endpoint": endpoint, "body": {"value": tx_hash}}
                for attempt in range(6):
                    raw, _ = http(endpoint, body=json.dumps(request["body"]).encode(),
                                  headers={"TRON-PRO-API-KEY": key,
                                           "Content-Type": "application/json"})
                    answer = json.loads(raw)
                    if answer.get("txID"):
                        break
                    time.sleep(2 ** attempt)
                else:
                    sys.exit(f"tron proposal {tx_id}: no transaction returned")
                got = norm_hash(answer["txID"])
            if got != tx_hash:
                sys.exit(f"{chain} proposal {tx_id}: answer is for another transaction")
            cache["records"][chain][str(tx_id)] = {"submission_tx_hash": tx_hash, "request": request,
                                                   "retrieved_at_utc": now_utc(), "response": answer}
            INPUTS_FILE.parent.mkdir(parents=True, exist_ok=True)
            INPUTS_FILE.write_text(json.dumps(cache, indent=1) + "\n")
        print(f"  {chain}: {len(need)} unexecuted in-window proposals, {len(todo)} fetched now",
              flush=True)
    cache["note"] = ("Raw answers for the Submission transaction of each multisig proposal that "
                     "was submitted inside BitOK's study window and has no Execution event in it. "
                     "Written by scripts/external_validation.py --fetch; API keys are not stored.")
    cache["completeness"] = {c: {"requested": len(unexecuted_in_window(c, rules)),
                                 "received": len(cache["records"][c])} for c in USDT}
    INPUTS_FILE.write_text(json.dumps(cache, indent=1) + "\n")


# ---------------------------------------------------------------- BitOK comparison

def submission_call(chain, response):
    """(contract called, calldata) from a cached transaction answer."""
    if chain == "eth":
        tx = response["result"]
        return tx["to"].lower(), tx["input"]
    value = response["raw_data"]["contract"][0]["parameter"]["value"]
    return tron_hex(value["contract_address"]), value["data"]

def compare_events(chain, rules):
    ours_all = load_our_blacklist(chain)
    theirs, form_mismatch = load_their_blacklist(chain)
    ours = [r for r in ours_all if rules["ts_start"] <= r["ts"] <= rules["ts_end"]]
    m = match_events(ours, theirs)
    by_event = {}
    for event in EVENT_ACTION:
        by_event[event] = {
            "ours_in_window": sum(r["event"] == event for r in ours),
            "theirs": sum(r["event"] == event for r in theirs),
            "matched": sum(k[0] == event for k in m["matched"]),
            "only_ours": sum(r["event"] == event for r in m["only_ours"]),
            "only_theirs": sum(r["event"] == event for r in m["only_theirs"]),
            "ours_before_window": sum(r["event"] == event and r["ts"] < rules["ts_start"]
                                      for r in ours_all),
            "ours_after_window": sum(r["event"] == event and r["ts"] > rules["ts_end"]
                                     for r in ours_all)}
    ts = sorted(r["ts"] for r in ours_all)
    return {"match_key": m["key"], "by_event": by_event,
            "field_mismatches": m["field_mismatches"],
            "fields_compared": ["address", "block", "ts", "amount_raw"],
            "unmatched": [{"side": side, "explanation": "inside the BitOK window and absent "
                           "from the other side; not explained", **r}
                          for side in ("only_ours", "only_theirs") for r in m[side]],
            "their_base58_vs_hex_address_mismatches": form_mismatch if chain == "tron" else None,
            # no event of ours sits near a bound, so inclusive versus exclusive ends cannot matter
            "nearest_our_event_to_window_end_s": min(abs(t - rules["ts_end"]) for t in ts),
            "nearest_our_event_to_window_start_s": min(abs(t - rules["ts_start"]) for t in ts)}

def compare_windows(chain, rules, inputs):
    events = load_our_multisig(chain)
    props = build_proposals(events, rules["ts_start"], rules["ts_end"])
    whole = build_proposals(events)
    snapshot_end = max(e["ts"] for e in events)
    theirs = load_their_blockings(chain)
    usdt_hex = norm_address(chain, USDT[chain])
    multisig_hex = norm_address(chain, MULTISIG[chain])

    actions_by_hash = defaultdict(set)
    for r in load_our_blacklist(chain):
        actions_by_hash[r["hash"]].add(EVENT_ACTION[r["event"]])
    multi = sum(len(v) > 1 for v in actions_by_hash.values())
    if multi:
        sys.exit(f"{chain}: {multi} transactions carry more than one blacklist action")

    executed, unexecuted, other = {}, {}, Counter()
    unexecuted_detail = []
    for tx_id, p in sorted(props.items()):
        p["period"] = period_of(p["submission_ts"], rules["ts_pivot"])
        if p["execution_ts"] is not None:
            acts = actions_by_hash.get(p["execution_hash"])
            if acts:
                executed[tx_id] = {**p, "action": next(iter(acts))}
            else:
                other["executed, execution transaction carries no USDT blacklist event"] += 1
            continue
        rec = inputs["records"][chain].get(str(tx_id))
        if rec is None or rec["submission_tx_hash"] != p["submission_hash"]:
            sys.exit(f"{chain} proposal {tx_id}: Submission input not cached; run with --fetch")
        called, calldata = submission_call(chain, rec["response"])
        decoded = decode_submission(calldata) if called == multisig_hex else None
        if decoded is None:
            sys.exit(f"{chain} proposal {tx_id}: Submission is not a direct submitTransaction call")
        action = action_of(decoded, usdt_hex)
        later = whole[tx_id]["execution_ts"]
        row = {"tx_id": tx_id, "submitted_utc": iso(p["submission_ts"]), "period": p["period"],
               "submission_tx_hash": p["submission_hash"], "destination": decoded["destination"],
               "selector": decoded["selector"], "target": decoded["target"], "action": action,
               "confirmations_in_window": p["confirmations"], "revocations": p["revocations"],
               "execution_failures": p["execution_failures"],
               "executed_after_window_utc": iso(later) if later else None,
               "in_bitok_table": tx_id in theirs,
               "bitok_action": theirs[tx_id]["action"] if tx_id in theirs else None,
               "bitok_target_agrees": (theirs[tx_id]["target"] == decoded["target"]
                                       if tx_id in theirs else None)}
        unexecuted_detail.append(row)
        if action:
            unexecuted[tx_id] = {**p, "action": action}
        else:
            other["unexecuted, calldata is not one of the three USDT blacklist calls"] += 1

    # traced set differences, executed and unexecuted kept apart
    theirs_exec = {t for t, r in theirs.items() if r["execution_ts"] is not None}
    theirs_unexec = set(theirs) - theirs_exec
    field_diffs = []
    for tx_id in sorted((set(executed) | set(unexecuted)) & set(theirs)):
        o, t = executed.get(tx_id) or unexecuted[tx_id], theirs[tx_id]
        diff = [f for f in ("action", "submission_ts", "execution_ts", "period") if o[f] != t[f]]
        if diff:
            field_diffs.append({"tx_id": tx_id, "fields": diff})

    pre_window = []
    for tx_id, p in sorted(whole.items()):
        acts = actions_by_hash.get(p["execution_hash"]) if p["execution_hash"] else None
        if (acts and p["submission_ts"] < rules["ts_start"]
                and rules["ts_start"] <= p["execution_ts"] <= rules["ts_end"]):
            pre_window.append({"tx_id": tx_id, "action": next(iter(acts)),
                               "submitted_utc": iso(p["submission_ts"]),
                               "executed_utc": iso(p["execution_ts"]),
                               "window_h": round((p["execution_ts"] - p["submission_ts"]) / 3600, 2)})

    published = {(r["action"], r["period"]): r
                 for r in read_csv(BITOK_DIR / "data/summary/window_stats_by_action.csv")
                 if r["chain"].lower() == chain}
    rows, reproduced = [], 0
    for action in ACTIONS:
        for period in PERIODS:
            pick = lambda d: [p for p in d.values() if p["action"] == action
                              and period in ("all", p["period"])]
            ours = window_stats([p["execution_ts"] - p["submission_ts"] for p in pick(executed)])
            n_unexec = len(pick(unexecuted))
            t_rows = pick(theirs)
            t_stats = window_stats([p["execution_ts"] - p["submission_ts"] for p in t_rows
                                    if p["execution_ts"] is not None])
            pub = published[(action, period)]
            pub_stats = {c: float(pub[c]) for c in STAT_COLUMNS}
            reproduced += (len(t_rows) == int(pub["n"])
                           and all(t_stats[c] == pub_stats[c] for c in STAT_COLUMNS))
            rows.append({
                "chain": chain, "action": action, "period": period,
                "ours": {**ours, "n_unexecuted": n_unexec, "n": ours["n_executed"] + n_unexec},
                "theirs": {"n": int(pub["n"]), "n_executed": t_stats["n_executed"],
                           "n_unexecuted": len(t_rows) - t_stats["n_executed"], **pub_stats},
                "difference": {"n": ours["n_executed"] + n_unexec - int(pub["n"]),
                               "n_executed": ours["n_executed"] - t_stats["n_executed"],
                               "n_unexecuted": n_unexec - (len(t_rows) - t_stats["n_executed"]),
                               **{c: None if ours[c] is None else round(ours[c] - pub_stats[c], 2)
                                  for c in STAT_COLUMNS}}})

    return {
        "rows": rows,
        "bitok_summary_rows_reproduced_from_their_table": reproduced,
        "executed": {"ours": len(executed), "theirs": len(theirs_exec),
                     "only_ours_tx_ids": sorted(set(executed) - theirs_exec),
                     "only_theirs_tx_ids": sorted(theirs_exec - set(executed))},
        "unexecuted": {"ours": len(unexecuted), "theirs": len(theirs_unexec),
                       "only_ours_tx_ids": sorted(set(unexecuted) - theirs_unexec),
                       "only_theirs_tx_ids": sorted(theirs_unexec - set(unexecuted)),
                       "executed_later_in_our_snapshot": sum(
                           r["executed_after_window_utc"] is not None
                           for r in unexecuted_detail if r["action"]),
                       "our_snapshot_last_multisig_event_utc": iso(snapshot_end),
                       "bitok_target_disagreements": sum(r["bitok_target_agrees"] is False
                                                         for r in unexecuted_detail),
                       "proposals": unexecuted_detail,
                       "reconciliation": unexecuted_reconciliation(unexecuted, rows)},
        "field_differences_on_shared_proposals": field_diffs,
        "in_window_proposals_outside_both_tables": dict(other),
        "blacklist_executions_in_window_submitted_before_it": pre_window,
        "_executed": executed, "_theirs": theirs, "_whole": whole, "_actions": actions_by_hash,
    }

def unexecuted_reconciliation(unexecuted, rows):
    """The two counts of unexecuted proposals a reader meets, side by side and by proposal id.

    One is every unexecuted proposal carrying any of the three blacklist calls; the other is
    the addBlackList row of the statistics table. Same window, same period split.
    """
    ids = {a: {p: sorted(t for t, r in unexecuted.items()
                         if r["action"] == a and r["period"] == p) for p in ("pre", "post")}
           for a in ACTIONS}
    n = {a: sum(len(v) for v in ids[a].values()) for a in ACTIONS}
    in_rows = {(r["action"], r["period"]): r["ours"]["n_unexecuted"] for r in rows}
    others = [a for a in ACTIONS if a != "addBlackList"]
    return {
        "all_three_actions": {
            "n": len(unexecuted),
            "definition": "proposals submitted inside BitOK's window with no Execution event in "
                          "it, whose calldata is addBlackList, removeBlackList or "
                          "destroyBlackFunds on the USDT contract"},
        "addBlackList_only": {
            "n": n["addBlackList"],
            "definition": "the same, restricted to addBlackList: n_unexecuted of the "
                          "addBlackList / all row"},
        "difference": {
            "n": len(unexecuted) - n["addBlackList"],
            "explanation": "action set only: the larger count adds removeBlackList and "
                           "destroyBlackFunds proposals; window bounds and period split are "
                           "shared, and every proposal falls in pre or post",
            "tx_ids_by_action": {a: ids[a]["pre"] + ids[a]["post"] for a in others}},
        "tx_ids_by_action_and_period": ids,
        "checks": {
            "actions_and_periods_partition_the_set": sum(n.values()) == len(unexecuted),
            "table_rows_agree": all(in_rows[(a, p)] == len(ids[a][p])
                                    for a in ACTIONS for p in ("pre", "post"))
                                and all(in_rows[(a, "all")] == n[a] for a in ACTIONS)},
    }

def pipeline_agreement(chain, rules, executed):
    """Do the window tables the paper is built from carry the same in-window freezes?"""
    mine = Counter((p["submission_ts"], p["execution_ts"]) for p in executed.values()
                   if p["action"] == "addBlackList")
    path = ROOT / ("results/eth_windows_derived.csv" if chain == "eth"
                   else "data/tron_freeze_windows_input.csv")
    table = Counter((int(r["submit_ts"]), int(r["exec_ts"])) for r in read_csv(path)
                    if int(r["submit_ts"]) >= rules["ts_start"] and int(r["exec_ts"]) <= rules["ts_end"])
    return {"table": rel(path), "rows_in_bitok_window": sum(table.values()),
            "this_script": sum(mine.values()),
            "rows_not_shared": sum(((mine - table) + (table - mine)).values())}

def decline(win, rules):
    """Ethereum and Tron median freeze window by BitOK period and by submission year."""
    out = {}
    published = json.loads((ROOT / "results/outputs.json").read_text())["by_year"]
    for chain, w in win.items():
        ours = [p for p in w["_executed"].values() if p["action"] == "addBlackList"]
        theirs = [p for p in w["_theirs"].values()
                  if p["action"] == "addBlackList" and p["execution_ts"] is not None]
        full = [p for p in w["_whole"].values() if p["execution_hash"]
                and "addBlackList" in w["_actions"].get(p["execution_hash"], ())]

        def med(rows, keep):
            v = [(p["execution_ts"] - p["submission_ts"]) / 3600 for p in rows if keep(p)]
            return {"n": len(v), "median_h": round(statistics.median(v), 2) if v else None}

        periods = {}
        for period in ("pre", "post"):
            keep = lambda p, period=period: period_of(p["submission_ts"], rules["ts_pivot"]) == period
            periods[period] = {"ours": med(ours, keep), "bitok": med(theirs, keep)}
        years = {}
        for year in sorted({utc(p["submission_ts"]).year for p in ours}):
            keep = lambda p, year=year: utc(p["submission_ts"]).year == year
            years[str(year)] = {
                "ours_in_bitok_window": med(ours, keep), "bitok_in_bitok_window": med(theirs, keep),
                "ours_full_calendar_year": med(full, keep),
                "published_outputs_json": {"n": published[f"{chain}_n"].get(str(year)),
                                           "median_h": published[f"{chain}_median_h"].get(str(year))}}
        change = lambda a, b, side: pct_change(a[side]["median_h"], b[side]["median_h"])
        ys = sorted(years)
        out[chain] = {
            "by_period": periods,
            "period_change_pct": {s: change(periods["pre"], periods["post"], s)
                                  for s in ("ours", "bitok")},
            "by_submission_year": years,
            "year_change_pct": {f"{a}->{b}": {s: change(years[a], years[b], s)
                                              for s in ("ours_in_bitok_window", "bitok_in_bitok_window",
                                                        "ours_full_calendar_year")}
                                for a, b in zip(ys, ys[1:])}}
    return out


# ---------------------------------------------------------------- BlockSec comparison

def shifted(ts, offset_h=0):
    """Wall-clock time at a fixed UTC offset, for testing where a source cuts its calendar."""
    return utc(int(ts) + offset_h * 3600)

def blocksec_ours(offset_h=0):
    """Our calendar-year quantities under BlockSec's definitions, the year cut at an offset."""
    local = lambda ts: shifted(ts, offset_h)
    in_year = lambda r: local(r["ts"]).year == BLOCKSEC_YEAR
    per_chain, month_addr, weekday = {}, Counter(), Counter()
    month_dest_n, month_dest_raw = Counter(), Counter()
    removal_days, same_year, removal_events = [], 0, 0
    older_address_events, cohort_leftover_events, removed_addresses = 0, 0, 0
    repeats, frozen_before_the_year = [], []
    for chain in USDT:
        rows = sorted(load_our_blacklist(chain), key=lambda r: (r["block"], r["log_index"] or 0))
        adds = [r for r in rows if r["event"] == "AddedBlackList"]
        first_ever, first_in_year, n_in_year = {}, {}, Counter()
        for r in adds:
            first_ever.setdefault(r["address"], r["ts"])
            if in_year(r):
                first_in_year.setdefault(r["address"], r["ts"])
                n_in_year[r["address"]] += 1
        for address, ts in first_in_year.items():
            month_addr[calendar.month_abbr[local(ts).month]] += 1
            weekday[local(ts).strftime("%A")] += 1
            if local(first_ever[address]).year != BLOCKSEC_YEAR:
                frozen_before_the_year.append({"chain": chain, "address": address,
                                               "first_frozen_utc": iso(first_ever[address]),
                                               "frozen_again_utc": iso(ts)})
        removals = [r for r in rows if r["event"] == "RemovedBlackList" and in_year(r)]
        first_removal = {}
        for r in removals:
            if r["address"] not in first_in_year:
                older_address_events += 1
            elif r["ts"] >= first_in_year[r["address"]] and r["address"] not in first_removal:
                first_removal[r["address"]] = r["ts"]
            else:
                cohort_leftover_events += 1
        removal_days += [(first_removal[a] - first_in_year[a]) / 86400 for a in first_removal]
        same_year += len(first_removal)
        removal_events += len(removals)
        removed_addresses += len({r["address"] for r in removals})
        destroyed = [r for r in rows if r["event"] == "DestroyedBlackFunds" and in_year(r)]
        for r in destroyed:
            month_dest_n[calendar.month_abbr[local(r["ts"]).month]] += 1
            month_dest_raw[calendar.month_abbr[local(r["ts"]).month]] += r["amount_raw"]
        for address, n in n_in_year.items():
            if n > 1:
                times = sorted(r["ts"] for r in adds if r["address"] == address and in_year(r))
                between = any(r["address"] == address and times[0] < r["ts"] < times[-1]
                              for r in removals)
                repeats.append({"chain": chain, "address": address, "added_utc": [iso(t) for t in times],
                                "removed_in_between": between})
        per_chain[chain] = {
            "added_events": sum(n_in_year.values()), "unique_addresses": len(first_in_year),
            "first_ever_frozen_in_year": sum(local(t).year == BLOCKSEC_YEAR for t in first_ever.values()),
            "removal_events": len(removals), "destroyed_events": len(destroyed),
            "destroyed_usd_m": round(sum(r["amount_raw"] for r in destroyed) / 1e12, 2)}
    return {"per_chain": per_chain, "month_addr": month_addr, "weekday": weekday,
            "month_dest_n": month_dest_n, "month_dest_raw": month_dest_raw,
            "removal_days": removal_days, "same_year": same_year, "removal_events": removal_events,
            "older_address_events": older_address_events,
            "cohort_leftover_events": cohort_leftover_events,
            "removed_addresses": removed_addresses, "repeats": repeats,
            "frozen_before_the_year": frozen_before_the_year}

def timezone_test(src):
    """Recount every compared BlockSec cell with the calendar cut at other UTC offsets."""
    fig, tables = src["figures"], src["tables"]
    out = []
    for offset in BLOCKSEC_OFFSETS_H:
        o = blocksec_ours(offset)
        total = lambda k: sum(c[k] for c in o["per_chain"].values())
        grids = {
            "Unique addresses blacklisted per month": (o["month_addr"], "monthly_addresses", "addresses"),
            "DestroyedBlackFunds events per month": (o["month_dest_n"], "monthly_destroyed", "events"),
            "USDT destroyed per month (USD million)": (
                {k: round(v / 1e12, 2) for k, v in o["month_dest_raw"].items()},
                "monthly_destroyed", "usd_m"),
            "Unique addresses blacklisted per weekday": (o["weekday"], "weekday_addresses", "addresses")}
        cells = {q: {"cells_equal": sum(ours.get(k, 0) == v[col] for k, v in tables[t].items()),
                     "cells": len(tables[t])} for q, (ours, t, col) in grids.items()}
        headline = {
            "unique_addresses_eth": (o["per_chain"]["eth"]["unique_addresses"],
                                     fig["unique_addresses_eth"]["value"]),
            "unique_addresses_tron": (o["per_chain"]["tron"]["unique_addresses"],
                                      fig["unique_addresses_tron"]["value"]),
            "unique_addresses_total": (total("unique_addresses"),
                                       fig["unique_addresses_total"]["value"]),
            "removal_events": (o["removal_events"], fig["addresses_removed"]["value"]),
            "same_year_removed": (o["same_year"], fig["same_year_removed"]["value"]),
            "destroyed_events": (total("destroyed_events"),
                                 sum(v["events"] for v in tables["monthly_destroyed"].values())),
            "destroyed_usd_m": (round(sum(o["month_dest_raw"].values()) / 1e12, 2),
                                fig["destroyed_usd_m"]["value"])}
        equal_cells = sum(c["cells_equal"] for c in cells.values())
        all_cells = sum(c["cells"] for c in cells.values())
        equal_headline = sum(a == b for a, b in headline.values())
        out.append({"utc_offset_hours": offset, "label": f"UTC{offset:+d}" if offset else "UTC",
                    "tables": cells, "table_cells_equal": equal_cells, "table_cells": all_cells,
                    "headline": {k: {"ours": a, "theirs": b} for k, (a, b) in headline.items()},
                    "headline_equal": equal_headline, "headline_quantities": len(headline),
                    "agrees_everywhere": equal_cells == all_cells and equal_headline == len(headline)})
    agreeing = [t["label"] for t in out if t["agrees_everywhere"]]
    annual_only = [t["label"] for t in out if not t["agrees_everywhere"]
                   and t["headline_equal"] == t["headline_quantities"]]
    return {"stated_on_page": src["definition_lines"]["timezone"], "offsets": out,
            "offsets_agreeing_everywhere": agreeing,
            "offsets_failing": [t["label"] for t in out if not t["agrees_everywhere"]],
            # an offset can leave the annual totals intact and still move month and weekday cells
            "offsets_matching_annual_counts_but_not_tables": annual_only}

def compare_blocksec():
    src = json.loads(BLOCKSEC_FILE.read_text())
    fig, tables = src["figures"], src["tables"]
    o = blocksec_ours()
    per_chain, repeats = o["per_chain"], o["repeats"]
    month_addr, weekday = o["month_addr"], o["weekday"]
    month_dest_n, month_dest_raw = o["month_dest_n"], o["month_dest_raw"]
    removal_days, same_year, removal_events = o["removal_days"], o["same_year"], o["removal_events"]
    older_address_events, cohort_leftover_events = o["older_address_events"], o["cohort_leftover_events"]
    removed_addresses = o["removed_addresses"]

    total = lambda k: sum(c[k] for c in per_chain.values())
    destroyed_usd_m = round(sum(month_dest_raw.values()) / 1e12, 2)
    ordered = sorted(removal_days)

    def row(quantity, definition, ours, theirs, explanation, line):
        diff = None if theirs is None else round(ours - theirs, 2)
        if isinstance(ours, int) and isinstance(theirs, int):
            diff = ours - theirs
        return {"quantity": quantity, "definition": definition, "ours": ours, "theirs": theirs,
                "difference": diff, "explanation": explanation, "source_line": line}

    def table_row(quantity, definition, ours, table, column, explanation):
        months = {k: (ours.get(k, 0), v[column]) for k, v in tables[table].items()}
        agree = sum(a == b for a, b in months.values())
        return {"quantity": quantity, "definition": definition,
                "ours": {k: a for k, (a, b) in months.items()},
                "theirs": {k: b for k, (a, b) in months.items()},
                "cells_equal": agree, "cells": len(months),
                "difference": {k: round(a - b, 2) for k, (a, b) in months.items() if a != b},
                "explanation": explanation,
                "source_line": [v["line"] for v in tables[table].values()]}

    uniq = "addresses with at least one AddedBlackList event in calendar 2025 (UTC), counted once"
    comparisons = [
        row("Unique addresses blacklisted, Ethereum", uniq, per_chain["eth"]["unique_addresses"],
            fig["unique_addresses_eth"]["value"], "", fig["unique_addresses_eth"]["line"]),
        row("Unique addresses blacklisted, Tron", uniq, per_chain["tron"]["unique_addresses"],
            fig["unique_addresses_tron"]["value"], "", fig["unique_addresses_tron"]["line"]),
        row("Unique addresses blacklisted, both chains", uniq, total("unique_addresses"),
            fig["unique_addresses_total"]["value"], "", fig["unique_addresses_total"]["line"]),
        row("AddedBlackList events, both chains", "events, not deduplicated", total("added_events"),
            fig["unique_addresses_total"]["value"],
            f"{len(repeats)} addresses were blacklisted more than once in 2025 (listed under "
            "repeats); BlockSec's deduplication note is the source line",
            src["definition_lines"]["deduplication"]),
        row("Addresses first ever frozen in 2025, both chains",
            "first AddedBlackList of the address over all history falls in 2025",
            total("first_ever_frozen_in_year"), fig["unique_addresses_total"]["value"],
            "narrower definition than BlockSec's: an address frozen before 2025 and frozen "
            "again in 2025 is in their count and not in this one",
            fig["unique_addresses_total"]["line"]),
        row("Removals in 2025, both chains", "RemovedBlackList events in calendar 2025",
            removal_events, fig["addresses_removed"]["value"],
            "BlockSec labels the figure addresses; it equals our event count, and our count of "
            f"distinct removed addresses is {removed_addresses}",
            fig["addresses_removed"]["line"]),
        row("2025 cohort removed within 2025", "cohort address with a RemovedBlackList in 2025 "
            "after its first 2025 blacklisting", same_year, fig["same_year_removed"]["value"], "",
            fig["same_year_removed"]["line"]),
        row("2025 removal events for addresses not blacklisted in 2025", "RemovedBlackList in "
            "2025 whose address has no AddedBlackList in 2025", older_address_events,
            fig["removal_events_pre_2025_addresses"]["value"],
            f"the page's two parts sum to "
            f"{fig['same_year_removed']['value'] + fig['removal_events_pre_2025_addresses']['value']} "
            f"against its total of {fig['addresses_removed']['value']}; ours are {same_year} + "
            f"{older_address_events} + {cohort_leftover_events} = {removal_events}, the last "
            "term being removals of 2025-cohort addresses that precede the address's first 2025 "
            "blacklisting or repeat an earlier 2025 removal",
            fig["removal_events_pre_2025_addresses"]["line"]),
        row("Time to removal, mean (days)", "first 2025 blacklisting to first later 2025 removal",
            round(statistics.mean(removal_days), 1), fig["removal_mean_days"]["value"], "",
            fig["removal_mean_days"]["line"]),
        row("Time to removal, longest (days)", "same", math.floor(max(removal_days)),
            fig["removal_max_days"]["value"], "", fig["removal_max_days"]["line"]),
        row("Time to removal, median (days)", "same; interpolated median of an even-sized sample",
            round(statistics.median(removal_days), 1), fig["removal_median_days"]["value"],
            "the two middle observations are "
            f"{ordered[len(ordered) // 2 - 1]:.1f} and {ordered[len(ordered) // 2]:.1f} days; "
            "BlockSec's figure is the upper one, ours their mean",
            fig["removal_median_days"]["line"]),
        row("USDT destroyed in 2025, both chains (USD million)",
            "sum of DestroyedBlackFunds amounts, 6 decimals, calendar 2025", destroyed_usd_m,
            fig["destroyed_usd_m"]["value"], "", fig["destroyed_usd_m"]["line"]),
        row("DestroyedBlackFunds events in 2025, both chains", "events", total("destroyed_events"),
            sum(v["events"] for v in tables["monthly_destroyed"].values()),
            "their figure is the sum of their monthly table", None),
    ]
    monthly = [
        table_row("Unique addresses blacklisted per month", uniq + ", month of first 2025 event",
                  month_addr, "monthly_addresses", "addresses", ""),
        table_row("DestroyedBlackFunds events per month", "events", month_dest_n,
                  "monthly_destroyed", "events", ""),
        table_row("USDT destroyed per month (USD million)", "sum of amounts",
                  {k: round(v / 1e12, 2) for k, v in month_dest_raw.items()},
                  "monthly_destroyed", "usd_m", ""),
        table_row("Unique addresses blacklisted per weekday", uniq + ", weekday of first 2025 event",
                  weekday, "weekday_addresses", "addresses", ""),
    ]
    # every nonzero difference above, and every note attached to an equal row, in one list
    parts = fig["same_year_removed"]["value"] + fig["removal_events_pre_2025_addresses"]["value"]
    event_count = json.loads((ROOT / "results/outputs.json").read_text())["crosschecks"]

    def difference(quantity, theirs, ours_theirs, ours_ours, kind, explanation, rows, **detail):
        return {"quantity": quantity, "blocksec_value": theirs,
                "ours_under_blocksec_definition": ours_theirs, "ours_under_our_definition": ours_ours,
                "class": kind, "explanation": explanation, "comparison_rows": rows, **detail}

    differences = [
        difference(
            "Time to removal, median (days)", fig["removal_median_days"]["value"],
            round(ordered[len(ordered) // 2], 1), round(statistics.median(removal_days), 1),
            "definition",
            f"the sample has {len(ordered)} removals, an even number; BlockSec's figure equals the "
            "upper of the two middle observations, ours is their mean. The page does not state "
            "which median it uses, so this reading is inferred from the equality",
            ["Time to removal, median (days)"],
            middle_observations_days=[round(ordered[len(ordered) // 2 - 1], 2),
                                      round(ordered[len(ordered) // 2], 2)],
            source_line=fig["removal_median_days"]["line"]),
        difference(
            "Addresses removed in 2025", fig["addresses_removed"]["value"], removal_events,
            removed_addresses, "labelling",
            "BlockSec's table calls the figure addresses; it equals our count of RemovedBlackList "
            "events, and its own prose calls them removal events. Counted as distinct addresses, "
            f"which is what the label says, ours is lower by {removal_events - removed_addresses}",
            ["Removals in 2025, both chains"], source_line=fig["addresses_removed"]["line"]),
        difference(
            "Sum of BlockSec's two removal parts against its stated total", parts,
            same_year + older_address_events, removal_events,
            "internal inconsistency of the source",
            f"the page gives {fig['same_year_removed']['value']} same-year removals and "
            f"{fig['removal_events_pre_2025_addresses']['value']} removal events for older "
            f"addresses, which sum to {parts} against its total of "
            f"{fig['addresses_removed']['value']}. Ours reproduce both parts and the total; the "
            f"{cohort_leftover_events} events between them are removals of 2025-cohort addresses "
            "that precede the address's first 2025 blacklisting or repeat an earlier 2025 removal",
            ["2025 cohort removed within 2025",
             "2025 removal events for addresses not blacklisted in 2025"],
            blocksec_stated_total=fig["addresses_removed"]["value"],
            ours_parts={"same_year": same_year, "older_addresses": older_address_events,
                        "other_cohort_removals": cohort_leftover_events},
            source_line=fig["same_year_removed"]["line"]),
        difference(
            "Addresses blacklisted in 2025 against addresses first ever frozen in 2025",
            fig["unique_addresses_total"]["value"], total("unique_addresses"),
            total("first_ever_frozen_in_year"), "definition",
            "BlockSec counts an address with any AddedBlackList event in 2025; first ever frozen "
            "in 2025 also requires no earlier blacklisting. The addresses in between are listed",
            ["Addresses first ever frozen in 2025, both chains"],
            addresses=o["frozen_before_the_year"],
            source_line=fig["unique_addresses_total"]["line"]),
        difference(
            "Blacklisting events in 2025 against unique addresses",
            fig["unique_addresses_total"]["value"], total("unique_addresses"), total("added_events"),
            "definition",
            "BlockSec deduplicates to unique addresses; the event count is higher by the repeat "
            "blacklistings listed under repeats. `results/outputs.json` "
            "`.crosschecks.freezes_2025_both_chains` is the event count",
            ["AddedBlackList events, both chains"],
            published_event_count=event_count["freezes_2025_both_chains"],
            source_line=src["definition_lines"]["deduplication"]),
    ]
    explained = {q for d in differences for q in d["comparison_rows"]}
    for c in comparisons + monthly:
        if c["difference"] and c["quantity"] not in explained:
            differences.append(difference(c["quantity"], c["theirs"], c["ours"], c["ours"],
                                          "unexplained", "", [c["quantity"]]))
    return {"removal_lines": [fig["addresses_removed"]["line"], fig["same_year_removed"]["line"]],
            "source": {k: src[k] for k in ("url", "title", "published", "retrieved_at_utc",
                                           "sha256_body")},
            "definition_lines": src["definition_lines"], "year": BLOCKSEC_YEAR,
            "timezone": "UTC (stated on the page; every compared cell agrees under it, see "
                        "timezone_test)",
            "ours_by_chain": per_chain, "repeats": repeats,
            "comparisons": comparisons, "table_comparisons": monthly,
            "not_compared": "frozen balances are compared under frozen_balances; what is still "
                            "not recomputed is listed under the top-level not_compared",
            "differences": differences,
            "difference_classes": ["definition", "labelling", "internal inconsistency of the source",
                                   "unexplained"],
            "differences_unexplained": sum(d["class"] == "unexplained" for d in differences),
            "timezone_test": timezone_test(src),
            "frozen_balances": compare_frozen_balances(src)}

UNIT = {"": 1, "K": 10**3, "M": 10**6, "B": 10**9}

def as_published(raw, like):
    """A sum in base units, in the unit and decimals of the published figure it is set against."""
    value = raw / 10**6 / UNIT[like["unit"]]
    return round(value, like["decimals"]) if like["decimals"] else round(value)

def band_bounds(label):
    """Bounds in base units of a published balance band: lower included, upper excluded."""
    usd = [round(a["value"] * UNIT[a["unit"]] * 10**6)
           for a in map(parse_usd, re.findall(r"\$[\d.,]+[KMB]?", label))]
    if label.startswith("Exactly"):
        return usd[0], usd[0] + 1
    return usd[0], math.inf if label.endswith("+") else usd[1]

def load_balances(chain):
    """Balance of each freeze, keyed by (address, block of its AddedBlackList event).

    end_of_block is what a balance read at the end of the freezing block shows; frozen adds
    back what was destroyed in that same block (results/balance_at_freeze.json, definitions).
    """
    out = {}
    for r in read_csv(ROOT / BALANCE_FILES[chain]):
        raw = lambda k: int(r[k]) if r.get(k) not in (None, "") else None
        frozen, destroyed = raw("frozen_balance_raw"), raw("destroyed_in_exec_block_raw") or 0
        if chain == "eth" and frozen != raw("balance_exec_block_raw") + destroyed:
            sys.exit(f"{BALANCE_FILES[chain]}: frozen balance is not block balance plus destruction")
        out[(norm_address(chain, r["address"]), int(r["exec_block"]))] = {
            "exactness": r["exactness"], "frozen_raw": frozen,
            "end_of_block_raw": None if frozen is None else frozen - destroyed,
            "destroyed_in_block_raw": destroyed,
            "before_submission_raw": raw("balance_before_submission_raw"),
            "lower_raw": raw("lower_bound_raw"), "upper_raw": raw("upper_bound_raw")}
    return out

def year_cohort(chain):
    """First AddedBlackList event of each address in the BlockSec year, UTC: their deduplication."""
    first = {}
    adds = [r for r in load_our_blacklist(chain) if r["event"] == "AddedBlackList"]
    for r in sorted(adds, key=lambda r: (r["block"], r["log_index"] or 0)):
        if utc(r["ts"]).year == BLOCKSEC_YEAR:
            first.setdefault(r["address"], r)
    return first

def compare_frozen_balances(src):
    """BlockSec's frozen-balance figures against our balances at the freeze, same year and cohort.

    The page says balances are those at the time of freezing and no more. The measure used is
    the one of ours that reproduces its Ethereum figures; nothing is tuned beyond that choice.
    """
    pub = src["frozen"]
    name = {"eth": "Ethereum", "tron": "Tron"}
    rows = []
    for chain in USDT:
        balances = load_balances(chain)
        for address, e in year_cohort(chain).items():
            if (address, e["block"]) not in balances:
                sys.exit(f"{chain} {address}: no balance row for its {BLOCKSEC_YEAR} freeze")
            rows.append({"chain": chain, "address": address, "ts": e["ts"], "hash": e["hash"],
                         **balances[(address, e["block"])]})
    exact = [r for r in rows if r["end_of_block_raw"] is not None]
    loose = [r for r in rows if r["end_of_block_raw"] is None]
    total = lambda rs, key="end_of_block_raw": sum(r[key] for r in rs)
    of = lambda chain, rs: [r for r in rs if r["chain"] == chain]
    usd = lambda raw: round(raw / 10**6, 6)
    eth, tron = of("eth", exact), of("tron", exact)

    by_chain = {}
    for chain in USDT:
        classes = {}
        for kind in sorted({r["exactness"] for r in of(chain, rows)}):
            rs = [r for r in of(chain, rows) if r["exactness"] == kind]
            if all(r["end_of_block_raw"] is not None for r in rs):
                classes[kind] = {"addresses": len(rs), "end_of_block_usd": usd(total(rs)),
                                 "with_same_block_destruction_usd": usd(total(rs, "frozen_raw"))}
            else:
                upper = [r["upper_raw"] for r in rs if r["upper_raw"] is not None]
                classes[kind] = {"addresses": len(rs),
                                 "lower_bound_usd": usd(sum(r["lower_raw"] or 0 for r in rs)),
                                 "addresses_with_an_upper_bound": len(upper),
                                 "upper_bound_of_those_usd": usd(sum(upper)),
                                 "addresses_without_an_upper_bound": len(rs) - len(upper)}
        inexact = of(chain, loose)
        open_ended = sum(r["upper_raw"] is None for r in inexact)
        floor = total(of(chain, exact)) + sum(r["lower_raw"] or 0 for r in inexact)
        by_chain[chain] = {
            "cohort_addresses": len(of(chain, rows)), "with_exact_balance": len(of(chain, exact)),
            "by_exactness": classes, "total_at_least_usd": usd(floor),
            "total_at_most_usd": None if open_ended else usd(
                total(of(chain, exact)) + sum(r["upper_raw"] for r in inexact)),
            "addresses_without_any_upper_bound": open_ended}

    def row(quantity, unit, published, ours, ours_own, matched, kind, explanation, **detail):
        diff = ours - published["value"]
        diff = round(diff, published["decimals"]) if published["decimals"] else diff
        return {"quantity": quantity, "unit": unit, "blocksec_value": published["value"],
                "ours_blocksec_measure": ours, "ours_our_definition": ours_own, "difference": diff,
                "definition_matched": matched, "class": kind if diff else "none",
                "explanation": explanation, "source_line": published.get("line"), **detail}

    inferred, unconfirmed = "inferred from equality", "not confirmed"
    # Ethereum settles the measure: only one of our balance columns gives BlockSec's figure
    candidates = {
        label: {"usd_m": as_published(total(eth, key), pub["eth"]),
                "equals_blocksec": as_published(total(eth, key), pub["eth"]) == pub["eth"]["value"]}
        for label, key in (("balance at the end of the freezing block", "end_of_block_raw"),
                           ("the same plus what was destroyed in that block", "frozen_raw"),
                           ("balance before the proposal was submitted", "before_submission_raw"))}
    burnt = [r for r in exact if r["destroyed_in_block_raw"]]
    inexact_tron = of("tron", loose)
    lower_tron = sum(r["lower_raw"] or 0 for r in inexact_tron)

    months = {}
    for label, cell in pub["monthly"].items():
        here = lambda rs: [r for r in rs if calendar.month_abbr[utc(r["ts"]).month] == label]
        ours = as_published(total(here(exact)), cell["frozen"])
        months[label] = {
            "blocksec": cell["frozen"]["value"], "ours": ours,
            "ours_ethereum": as_published(total(here(eth)), cell["frozen"]),
            "ours_tron_exact": as_published(total(here(tron)), cell["frozen"]),
            "difference": round(ours - cell["frozen"]["value"], cell["frozen"]["decimals"]),
            "tron_addresses_without_exact_balance": len(here(loose)),
            "their_lower_bounds": as_published(sum(r["lower_raw"] or 0 for r in here(loose)),
                                               cell["frozen"]),
            "source_line": cell["line"]}
    settled = [m for m, v in months.items() if not v["tron_addresses_without_exact_balance"]]
    monthly = {
        "unit": "USD M", "by_month": months,
        "cells_equal": sum(not v["difference"] for v in months.values()), "cells": len(months),
        "difference_all_months": round(sum(v["difference"] for v in months.values()), 2),
        "months_where_every_cohort_address_has_an_exact_balance": settled,
        "difference_in_those_months": round(sum(months[m]["difference"] for m in settled), 2)}

    bands, banded = {}, 0
    for label, cell in pub["bands"].items():
        low, high = band_bounds(label)
        inside = [r for r in exact if low <= r["end_of_block_raw"] < high]
        banded += len(inside)
        value = as_published(total(inside), cell["frozen"])
        bands[label] = {
            "blocksec_addresses": cell["addresses"], "ours_addresses": len(inside),
            "difference_addresses": len(inside) - cell["addresses"],
            "blocksec_frozen": cell["frozen"]["value"], "ours_frozen": value,
            "frozen_unit": f"USD {cell['frozen']['unit']}".strip(),
            "difference_frozen": round(value - cell["frozen"]["value"], cell["frozen"]["decimals"] or 0)
            if cell["frozen"]["decimals"] else value - cell["frozen"]["value"],
            "source_line": cell["line"]}
    lowest = min(low for low, _ in map(band_bounds, pub["bands"]) if low)
    unbanded = [r for r in exact if 0 < r["end_of_block_raw"] < lowest]
    listed = sum(c["addresses"] for c in pub["bands"].values())
    band_table = {
        "by_band": bands,
        "bands_equal_in_addresses": sum(not b["difference_addresses"] for b in bands.values()),
        "bands_equal_in_frozen": sum(not b["difference_frozen"] for b in bands.values()),
        "bands": len(bands),
        "edge_rule": "lower bound included, upper bound excluded; the page does not say",
        "ours_exactly_on_a_band_edge": sum(
            r["end_of_block_raw"] == low for r in exact
            for low, _ in map(band_bounds, pub["bands"]) if low > lowest),
        "blocksec_addresses_listed": listed,
        "blocksec_addresses_in_no_band": src["figures"]["unique_addresses_total"]["value"] - listed,
        "ours_in_no_band": {"addresses": len(unbanded), "usd": usd(total(unbanded)),
                            "range_usd": f"above 0 and below {lowest / 10**6:g}"},
        "ours_without_exact_balance": len(loose)}

    ranked = sorted(exact, key=lambda r: -r["end_of_block_raw"])
    day = lambda r, months=calendar.month_abbr: f"{months[utc(r['ts']).month]} {utc(r['ts']).day}"
    top = []
    for t in pub["top_five"]:
        chain = {"ERC20": "eth", "TRC20": "tron"}[t["chain"]]
        mine = next((r for r in exact if r["chain"] == chain
                     and r["address"] == norm_address(chain, t["address"])), None)
        if mine is None:
            sys.exit(f"BlockSec's largest freeze {t['address']} has no exact balance of ours")
        ours = as_published(mine["end_of_block_raw"], t["amount"])
        top.append({"rank": t["rank"], "chain": chain, "address": t["address"],
                    "blocksec_usd_m": t["amount"]["value"], "ours_usd_m": ours,
                    "difference": round(ours - t["amount"]["value"], t["amount"]["decimals"]),
                    "ours_rank": ranked.index(mine) + 1,
                    "same_transaction": mine["hash"] == norm_hash(t["tx"]),
                    "same_date": day(mine) == t["date"], "source_line": t["line"]})
    theirs_top = {(r["chain"], norm_address(r["chain"], r["address"])) for r in top}
    own_top = sorted(exact, key=lambda r: -r["frozen_raw"])[:len(top)]
    top_five = {
        "rows": top, "equal": sum(not r["difference"] for r in top),
        "same_addresses_in_the_same_order": all(r["ours_rank"] == r["rank"] for r in top),
        "in_our_top_five_by_our_definition_but_not_in_theirs": [
            {"chain": r["chain"], "address": r["address"], "frozen_at_utc": iso(r["ts"]),
             "frozen_usd": usd(r["frozen_raw"]), "end_of_block_usd": usd(r["end_of_block_raw"]),
             "destroyed_in_the_freezing_block_usd": usd(r["destroyed_in_block_raw"])}
            for r in own_top if (r["chain"], r["address"]) not in theirs_top]}

    largest_tron = max(tron, key=lambda r: r["end_of_block_raw"])
    zero = {"value": pub["bands"]["Exactly $0"]["addresses"], "decimals": 0,
            "line": pub["bands"]["Exactly $0"]["line"]}
    could_be_zero = sum(not r["lower_raw"] for r in loose)
    exact_note = (f"ours covers the {len(tron)} of {by_chain['tron']['cohort_addresses']} Tron "
                  f"cohort addresses with an exact balance; the other {len(inexact_tron)} have "
                  f"none, their lower bounds add {as_published(lower_tron, pub['tron'])} USD M and "
                  f"{by_chain['tron']['addresses_without_any_upper_bound']} of them have no upper "
                  "bound, so our files cannot say whether they hold the rest. The monthly table, "
                  "both chains together, differs by "
                  f"{monthly['difference_in_those_months']} USD M over the {len(settled)} months "
                  "in which every cohort address has an exact balance")
    comparisons = [
        row("Total frozen, Ethereum", "USD M", pub["eth"], as_published(total(eth), pub["eth"]),
            as_published(total(eth, "frozen_raw"), pub["eth"]), inferred, "unexplained", ""),
        row("Total frozen, Tron", "USD M", pub["tron"], as_published(total(tron), pub["tron"]),
            as_published(total(tron, "frozen_raw"), pub["tron"]), unconfirmed, "unexplained",
            exact_note),
        row("Total frozen, both chains", "USD B", pub["total"],
            as_published(total(exact), pub["total"]),
            as_published(total(exact, "frozen_raw"), pub["total"]), unconfirmed, "unexplained",
            "the Tron difference above. Under our own definition the total rounds to "
            "BlockSec's figure, but only because what was destroyed in the freezing block is "
            "added on one side and the Tron shortfall is missing on the other; that is not "
            "agreement",
            blocksec_chain_totals_sum_usd_m=round(pub["eth"]["value"] + pub["tron"]["value"], 2),
            ours_blocksec_measure_usd_m=as_published(total(exact), pub["eth"]),
            ours_our_definition_usd_m=as_published(total(exact, "frozen_raw"), pub["eth"])),
        row("Average balance, Ethereum", "USD", pub["avg_balance_eth"],
            as_published(total(eth) // len(eth), pub["avg_balance_eth"]),
            as_published(total(eth, "frozen_raw") // len(eth), pub["avg_balance_eth"]),
            inferred, "unexplained", ""),
        row("Average balance, Tron", "USD", pub["avg_balance_tron"],
            as_published(total(tron) // len(tron), pub["avg_balance_tron"]),
            as_published(total(tron, "frozen_raw") // len(tron), pub["avg_balance_tron"]),
            unconfirmed, "unexplained",
            "follows from the Tron total; ours is the mean over addresses with an exact balance"),
        row("Addresses with zero balance", "addresses", zero,
            sum(r["end_of_block_raw"] == 0 for r in exact),
            sum(r["frozen_raw"] == 0 for r in exact), unconfirmed, "unexplained",
            f"of the {len(loose)} addresses without an exact balance, {could_be_zero} have no "
            "positive lower bound and could be zero, which puts ours at most at "
            f"{sum(r['end_of_block_raw'] == 0 for r in exact) + could_be_zero}",
            ours_at_most=sum(r["end_of_block_raw"] == 0 for r in exact) + could_be_zero),
        row("Largest Tron freeze", "USD M", pub["largest_tron"]["amount"],
            as_published(largest_tron["end_of_block_raw"], pub["largest_tron"]["amount"]),
            as_published(max(r["frozen_raw"] for r in tron), pub["largest_tron"]["amount"]),
            inferred, "unexplained", "",
            same_address=largest_tron["address"] == norm_address("tron", pub["largest_tron"]["address"]),
            same_date=(f"{calendar.month_name[utc(largest_tron['ts']).month]} "
                       f"{utc(largest_tron['ts']).day}") == pub["largest_tron"]["date"],
            source_line=pub["largest_tron"]["line"]),
    ]

    differences = [{"quantity": c["quantity"], "blocksec_value": c["blocksec_value"],
                    "ours_under_blocksec_definition": c["ours_blocksec_measure"],
                    "ours_under_our_definition": c["ours_our_definition"], "class": c["class"],
                    "explanation": c["explanation"]} for c in comparisons if c["difference"]]
    note = lambda quantity, theirs, ours, own, kind, why: differences.append({
        "quantity": quantity, "blocksec_value": theirs, "ours_under_blocksec_definition": ours,
        "ours_under_our_definition": own, "class": kind, "explanation": why})
    for chain, rs in (("eth", eth), ("tron", tron)):
        gone = of(chain, burnt)
        if gone:
            note(f"Total frozen, {name[chain]}: with destruction in the freezing block added",
                 pub[chain]["value"], as_published(total(rs), pub[chain]),
                 as_published(total(rs, "frozen_raw"), pub[chain]), "definition",
                 f"cohort addresses destroyed in the block that froze them: {len(gone)}, "
                 f"{as_published(total(gone, 'destroyed_in_block_raw'), pub[chain])} USD M in all. "
                 "A balance read at the end of that block no longer holds those funds; our "
                 "frozen balance adds them back")
    if monthly["cells_equal"] < monthly["cells"]:
        note("Amount frozen per month", f"{monthly['cells']} cells",
             f"{monthly['cells_equal']} cells equal", None, "unexplained",
             f"ours is lower in {sum(v['difference'] < 0 for v in months.values())} of "
             f"{monthly['cells']} months, by {-monthly['difference_all_months']} USD M over the "
             "year. BlockSec gives no monthly amounts by chain, so the months cannot be "
             "assigned to Ethereum or Tron")
    if band_table["blocksec_addresses_in_no_band"]:
        note("Addresses listed in the balance-band table", band_table["blocksec_addresses_listed"],
             banded, None, "internal inconsistency of the source",
             f"the table lists {band_table['blocksec_addresses_in_no_band']} addresses fewer than "
             "the page's count of unique addresses, and its bands leave balances "
             f"{band_table['ours_in_no_band']['range_usd']} USD without a row; "
             f"{band_table['ours_in_no_band']['addresses']} of our exact balances lie there")
    if band_table["bands_equal_in_addresses"] < band_table["bands"]:
        note("Addresses and amount per balance band", f"{band_table['bands']} bands",
             f"{band_table['bands_equal_in_addresses']} equal in addresses, "
             f"{band_table['bands_equal_in_frozen']} in amount", None, "unexplained",
             f"{len(loose)} addresses of ours have no exact balance and are in no band, which "
             "can only make our counts lower; ours is higher in "
             f"{sum(b['difference_addresses'] > 0 for b in bands.values())} bands")

    artefact = json.loads((ROOT / BALANCE_ARTEFACT).read_text())
    return {
        "definition": {
            "page_wording": pub["wording"],
            "stated_on_page": [
                "balances are those held at the time of freezing",
                "an address is counted once, at its first blacklisting event of the year"],
            "not_stated_on_page": [
                "the point of measurement around the AddedBlackList event: before it, right "
                "after it, or at the end of its block",
                "how USDT amounts are expressed in dollars",
                "which band holds a balance that lies exactly on a band edge"],
            "measure_used": "USDT balance at the end of the block that holds the address's first "
                            f"AddedBlackList event of {BLOCKSEC_YEAR} (UTC), one USDT counted as "
                            "one dollar",
            "why_this_measure": "of our balance columns it alone reproduces BlockSec's Ethereum "
                                "total (ethereum_candidates); it is an inference, the page does "
                                "not say it",
            "ethereum_candidates": candidates,
            "our_definition": artefact["definitions"]["frozen_balance"],
            "exactness_classes": artefact["exactness"],
            "balances_from": [BALANCE_FILES["eth"], BALANCE_FILES["tron"], BALANCE_ARTEFACT]},
        "ours_by_chain": by_chain,
        "comparisons": comparisons,
        "monthly": monthly, "bands": band_table, "top_five": top_five,
        "destroyed_in_the_freezing_block": [
            {"chain": r["chain"], "address": r["address"], "frozen_at_utc": iso(r["ts"]),
             "destroyed_usd": usd(r["destroyed_in_block_raw"])} for r in burnt],
        "differences": differences,
        "quantities_equal": sum(not c["difference"] for c in comparisons),
        "quantities": len(comparisons),
        "unexplained": sum(d["class"] == "unexplained" for d in differences)}

def not_compared():
    """What the two sources publish that this check does not recompute, and why."""
    lines = json.loads(BLOCKSEC_FILE.read_text())["not_compared_lines"]
    item = lambda source, what, line, reason: {"source": source, "item": what, "page_line": line,
                                               "reason": reason}
    return [
        item("BlockSec", "half-year, quarterly and per-chain monthly counts, shares, percentages "
             "and per-event averages given in prose", None,
             "not extracted from the page; totals of compared table cells follow from those "
             "cells, the rest was not recomputed"),
        item("BlockSec", "statements about other years and figures cited from third parties", None,
             "outside calendar 2025, or not BlockSec's own count of on-chain events"),
        item("BlockSec", "the freeze dashboard linked from the article", lines["dashboard"],
             "live data rather than a dated publication; not used"),
        item("BitOK", "repository files not listed in data/external/bitok/provenance.json "
             "(balances, outflows, interception classes, monthly summaries, charts)", None,
             "this check covers blacklist events and submission-to-execution windows only"),
    ]

def comparison_scope(rules):
    """Granularity and date coverage of each comparison, and our events neither one reaches."""
    year = (calendar.timegm((BLOCKSEC_YEAR, 1, 1, 0, 0, 0)),
            calendar.timegm((BLOCKSEC_YEAR + 1, 1, 1, 0, 0, 0)) - 1)
    keys = ("total", "in_bitok_window", "in_blocksec_year", "outside_both_ranges")
    counts = {}
    for chain in USDT:
        per = {event: dict.fromkeys(keys, 0) for event in EVENT_ACTION}
        for r in load_our_blacklist(chain):
            in_window = rules["ts_start"] <= r["ts"] <= rules["ts_end"]
            in_year = year[0] <= r["ts"] <= year[1]
            c = per[r["event"]]
            c["total"] += 1
            c["in_bitok_window"] += in_window
            c["in_blocksec_year"] += in_year
            c["outside_both_ranges"] += not (in_window or in_year)
        counts[chain] = per
    return {
        "bitok": {
            "granularity": [
                "event level: every blacklist event matched by transaction hash and log index",
                "proposal level: every multisig proposal matched by proposal id, with its "
                "submission and execution timestamps",
                "statistics: n, median, mean, p90, p99 and max per chain, action and period"],
            "coverage": {"from_utc": iso(rules["ts_start"]), "to_utc": iso(rules["ts_end"]),
                         "basis": "BitOK's study window, both bounds read from its scripts"}},
        "blocksec": {
            "granularity": [
                "aggregates only: annual and per-chain totals, monthly and weekday tables, "
                "removal statistics",
                "the article publishes no event or address list; its linked dashboard was not used"],
            "coverage": {"from_utc": iso(year[0]), "to_utc": iso(year[1]),
                         "basis": "calendar year in UTC, the time zone the article states"}},
        "blocksec_year_lies_inside_bitok_window":
            rules["ts_start"] <= year[0] and year[1] <= rules["ts_end"],
        "our_blacklist_events": counts,
        "our_blacklist_events_totals": {k: sum(e[k] for c in counts.values() for e in c.values())
                                        for k in keys},
    }

def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))

def provenance_timing(record, prov, blocksec_src, inputs):
    """Were our event files fixed in git before the external copies were retrieved?

    Dates only: the record cannot show that the sources were unknown when the files were made.
    """
    stamp = lambda t: iso(t.timestamp())
    commits = {p: parse_time(f["committed_at"]) for p, f in record["files"].items()}
    read = prov["bitok_article_read"]
    memo_committed = parse_time(read["memo_committed_at"])
    retrieved = {
        rel(BITOK_DIR / "provenance.json"): [f["retrieved_at_utc"] for f in prov["files"].values()],
        rel(BLOCKSEC_FILE): [blocksec_src["retrieved_at_utc"]],
        rel(INPUTS_FILE): [r["retrieved_at_utc"] for c in inputs["records"].values()
                           for r in c.values()]}
    first_retrieval = min(parse_time(t) for times in retrieved.values() for t in times)
    latest, earliest = max(commits.values()), min(commits.values())
    upstream = parse_time(prov["commit_committed_at"])
    published = datetime.strptime(blocksec_src["published"], "%B %d, %Y").replace(tzinfo=timezone.utc)
    return {
        "claim": "every event file of ours was last changed in a commit dated before any "
                 "external file was retrieved",
        "claim_holds": latest < first_retrieval,
        "our_event_files": {p: {"last_commit": f["last_commit"], "committed_at": f["committed_at"],
                                "committed_at_utc": stamp(commits[p]),
                                "sha256_at_that_commit": f["sha256_at_that_commit"]}
                            for p, f in record["files"].items()},
        "our_event_files_latest_commit_utc": stamp(latest),
        "our_event_files_earliest_last_commit_utc": stamp(earliest),
        "external_retrieval": {path: {"first_utc": stamp(min(map(parse_time, times))),
                                      "last_utc": stamp(max(map(parse_time, times))),
                                      "items": len(times)} for path, times in retrieved.items()},
        "earliest_external_retrieval_utc": stamp(first_retrieval),
        "days_from_latest_commit_to_earliest_retrieval":
            round((first_retrieval - latest).total_seconds() / 86400, 1),
        "sources_public_before_our_commits": {
            "bitok_upstream_commit_utc": stamp(upstream),
            "bitok_commit_precedes_every_event_file_commit": upstream < earliest,
            "blocksec_published": blocksec_src["published"],
            "blocksec_publication_precedes_every_event_file_commit": published < earliest},
        "bitok_article_read": {
            "date_stated_by_the_authors": read["date"],
            "memo_first_commit": read["memo_first_commit"],
            "memo_committed_at_utc": stamp(memo_committed),
            "event_files_last_committed_before_the_memo":
                sorted(p for p, t in commits.items() if t < memo_committed),
            "event_files_last_committed_after_the_memo":
                sorted(p for p, t in commits.items() if t >= memo_committed)},
        "read_from": {"git": rel(GIT_RECORD), "retrieval_times": list(retrieved),
                      "bitok_upstream_commit": prov["commit_api_url"],
                      "bitok_article_read": rel(BITOK_DIR / "provenance.json")},
        "does_not_establish": [
            "Commit dates come from the committing machine's clock. The record was written with "
            f"{record['remotes_configured']} git remotes configured, so no third party holds a "
            "timestamp for these commits.",
            "Retrieval time is when this script downloaded its copies, not when the sources "
            "became available or were first read. Whether the sources predate our commits is "
            "under sources_public_before_our_commits, and when the authors read the BitOK "
            "article is under bitok_article_read, from `bitok_article_read` in "
            "`data/external/bitok/provenance.json`.",
            "The ordering therefore shows that the files compared here were not changed after "
            "the external copies arrived. It does not show the reconstruction was made without "
            "knowledge of either source."],
    }


# ---------------------------------------------------------------- report

def fmt(x):
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:,.2f}"
    return f"{x:,}" if isinstance(x, int) else str(x)

def md_table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return out + ["| " + " | ".join(fmt(c) for c in r) + " |" for r in rows]

def render(res):
    b, s, rules = res["bitok"], res["blocksec"], res["bitok"]["rules"]
    name = {"eth": "Ethereum", "tron": "Tron"}
    L = ["# External validation against BitOK and BlockSec", "",
         "Generated by `scripts/external_validation.py`; every number is in "
         "`results/external_validation.json`. Do not edit by hand.", "",
         "## Sources", "",
         f"- BitOK: {b['repository']} at commit `{b['commit']}`, files and checksums in "
         "`data/external/bitok/PROVENANCE.md` (data CC BY 4.0, code MIT).",
         f"- BlockSec: \"{s['source']['title']}\", {s['source']['published']}, {s['source']['url']} "
         f"(read {s['source']['retrieved_at_utc']}); figures and the page line each was read from in "
         "`data/external/blocksec/figures.json`.",
         "- Calldata of unexecuted proposals: `data/external/onchain/submission_inputs.json`.", "",
         "## BitOK rules applied to our data", "",
         f"Study window {rules['ts_start_utc']} to {rules['ts_end_utc']}, pivot "
         f"{rules['ts_pivot_utc']} (`scripts/_chains.py`, `scripts/build_blocking_table.py`).", ""]
    L += [f"- {r}" for r in rules["statements"]]

    L += ["", "## 1. Event-level reconciliation in the BitOK window", ""]
    rows = []
    for chain in name:
        e = b["events"][chain]
        for event, c in e["by_event"].items():
            note = ("all matched" if not c["only_ours"] and not c["only_theirs"]
                    else "see unmatched list in the JSON")
            rows.append([name[chain], event, c["ours_in_window"], c["theirs"], c["matched"],
                         c["only_ours"], c["only_theirs"], c["ours_in_window"] - c["theirs"], note])
    L += md_table(["Chain", "Event", "Ours", "Theirs", "Matched", "Only ours", "Only theirs",
                   "Difference", "Explanation"], rows)
    L += [""]
    for chain in name:
        e = b["events"][chain]
        L.append(f"- {name[chain]}: matched on ({e['match_key']}); {len(e['field_mismatches'])} "
                 f"matched rows differ in {', '.join(e['fields_compared'])}; {len(e['unmatched'])} "
                 "unmatched rows; our nearest event to the window end is "
                 f"{e['nearest_our_event_to_window_end_s']:,} s away.")
    L += ["- Our Tron table has no event index, so Tron is keyed on (event, tx_hash); the key is "
          "unique on both sides (the matcher refuses duplicates).",
          f"- BitOK's base58 and hex spellings of each Tron address disagree in "
          f"{b['events']['tron']['their_base58_vs_hex_address_mismatches']} rows."]

    L += ["", "## 2. Window statistics, executed proposals (ours entirely from committed data)", "",
          "Window is execution minus submission timestamp; action is read from the USDT event "
          "in the execution transaction. Hours.", ""]
    rows = []
    for chain in name:
        for r in b["windows"][chain]["rows"]:
            o, t, d = r["ours"], r["theirs"], r["difference"]
            others = all(d[c] == 0 for c in ("mean_h", "p99_h", "max_h"))
            rows.append([name[chain], r["action"], r["period"], o["n_executed"], t["n_executed"],
                         d["n_executed"], o["median_h"], t["median_h"], d["median_h"],
                         o["p90_h"], t["p90_h"], d["p90_h"], "equal" if others else "differ"])
    L += md_table(["Chain", "Action", "Period", "n ours", "n theirs", "Δn", "Median ours",
                   "Median theirs", "Δ", "p90 ours", "p90 theirs", "Δ", "Mean, p99, max"], rows)
    L += ["", "Theirs: medians and p90 from `data/summary/window_stats_by_action.csv`; executed n "
          "counted from `data/{eth,tron}_blockings.csv` (rows with an execution timestamp), "
          "because the summary's n also counts unexecuted proposals (section 3).", ""]
    for chain in name:
        w = b["windows"][chain]
        L.append(f"- {name[chain]}: {w['executed']['ours']:,} executed proposals ours, "
                 f"{w['executed']['theirs']:,} theirs; only ours {w['executed']['only_ours_tx_ids']}, "
                 f"only theirs {w['executed']['only_theirs_tx_ids']}; "
                 f"{len(w['field_differences_on_shared_proposals'])} shared proposals differ in action, "
                 "submission or execution timestamp, or period. Our statistics code reproduces "
                 f"{w['bitok_summary_rows_reproduced_from_their_table']} of {len(w['rows'])} "
                 "published rows from their own per-proposal table.")
        p = b["pipeline_tables"][chain]
        L.append(f"- {name[chain]} freezes in `{p['table']}` inside the window: "
                 f"{p['rows_in_bitok_window']:,}; this script: {p['this_script']:,}; "
                 f"rows not shared: {p['rows_not_shared']}.")

    L += ["", "## 3. Published n: executed plus submitted-but-unexecuted proposals", "",
          "BitOK's n counts every in-window proposal carrying one of the three calls, executed or "
          "not. The unexecuted part of our n rests on the calldata fetched into "
          "`data/external/onchain/submission_inputs.json`; the executed part does not.", ""]
    rows = []
    for chain in name:
        for r in b["windows"][chain]["rows"]:
            o, t, d = r["ours"], r["theirs"], r["difference"]
            why = ("identical proposal sets" if d["n"] == 0 and d["n_unexecuted"] == 0
                   else "see traced tx ids below")
            rows.append([name[chain], r["action"], r["period"], o["n_executed"], o["n_unexecuted"],
                         o["n"], t["n"], d["n"], why])
    L += md_table(["Chain", "Action", "Period", "Ours executed", "Ours unexecuted (fetched)",
                   "Ours n", "Theirs n", "Difference", "Explanation"], rows)
    L += [""]
    L += ["Two counts of unexecuted proposals appear in this report. Both use the same window "
          "bounds and the same pre/post split; they differ only in the actions counted "
          "(`.bitok.windows.<chain>.unexecuted.reconciliation`).", ""]
    rows = []
    for chain in name:
        rec = b["windows"][chain]["unexecuted"]["reconciliation"]
        rows.append([name[chain], rec["all_three_actions"]["n"], rec["addBlackList_only"]["n"],
                     rec["difference"]["n"],
                     "; ".join(f"{a}: {', '.join(map(str, ids)) or 'none'}"
                               for a, ids in rec["difference"]["tx_ids_by_action"].items())])
    L += md_table(["Chain", "Unexecuted, all three actions", "Unexecuted, addBlackList only "
                   "(row addBlackList / all above)", "Difference",
                   "Proposal ids making up the difference"], rows)
    L += [""]
    for chain in name:
        u = b["windows"][chain]["unexecuted"]
        by = u["reconciliation"]["tx_ids_by_action_and_period"]
        L.append(f"- {name[chain]}, all three actions: {u['ours']} unexecuted proposals ours, "
                 f"{u['theirs']} theirs; only ours {u['only_ours_tx_ids']}, only theirs "
                 f"{u['only_theirs_tx_ids']}; "
                 f"target address differs from BitOK's in {u['bitok_target_disagreements']}; "
                 f"{u['executed_later_in_our_snapshot']} of them executed later, up to our last "
                 f"multisig event at {u['our_snapshot_last_multisig_event_utc']}.")
        for action, periods in by.items():
            for period, ids in periods.items():
                if ids:
                    L.append(f"  - {action}, {period} ({len(ids)}): {', '.join(map(str, ids))}")
        for reason, n in b["windows"][chain]["in_window_proposals_outside_both_tables"].items():
            L.append(f"- {name[chain]}: {n} in-window proposals outside both tables ({reason}).")
        for p in b["windows"][chain]["blacklist_executions_in_window_submitted_before_it"]:
            L.append(f"- {name[chain]}: proposal {p['tx_id']} ({p['action']}) executed inside the "
                     f"window at {p['executed_utc']} but was submitted {p['submitted_utc']}, before "
                     f"it ({p['window_h']:,} h). Its event is in section 1; under BitOK's rules it "
                     "has no Submission in range and is in neither window table.")

    L += ["", "## 4. Decline of the median freeze window (addBlackList)", "",
          "By BitOK period (cut at the pivot, by submission time). Hours.", ""]
    rows = []
    for chain in name:
        d = b["decline"][chain]
        for period in ("pre", "post"):
            o, t = d["by_period"][period]["ours"], d["by_period"][period]["bitok"]
            rows.append([name[chain], period, o["n"], o["median_h"], t["n"], t["median_h"],
                         round(o["median_h"] - t["median_h"], 2)])
        c = d["period_change_pct"]
        rows.append([name[chain], "change pre to post", "", f"{c['ours']:+.1f}%", "",
                     f"{c['bitok']:+.1f}%", round(c["ours"] - c["bitok"], 1)])
    L += md_table(["Chain", "Period", "n ours", "Median ours", "n BitOK", "Median BitOK",
                   "Difference"], rows)
    L += ["", "By calendar year of submission. BitOK publishes no per-year row; its column is "
          "computed here from `data/{eth,tron}_blockings.csv`. Inside the BitOK window the first "
          "and last years are partial; the full-year column is our whole reconstruction, and the "
          "last column is the value already in `results/outputs.json` `.by_year`.", ""]
    rows = []
    for chain in name:
        d = b["decline"][chain]
        for year, y in d["by_submission_year"].items():
            o, t, f, p = (y["ours_in_bitok_window"], y["bitok_in_bitok_window"],
                          y["ours_full_calendar_year"], y["published_outputs_json"])
            rows.append([name[chain], year, o["n"], o["median_h"], t["n"], t["median_h"],
                         round(o["median_h"] - t["median_h"], 2), f["n"], f["median_h"],
                         p["n"], p["median_h"]])
        for span, c in d["year_change_pct"].items():
            rows.append([name[chain], span, "", f"{c['ours_in_bitok_window']:+.1f}%", "",
                         f"{c['bitok_in_bitok_window']:+.1f}%", "", "",
                         f"{c['ours_full_calendar_year']:+.1f}%", "", ""])
    L += md_table(["Chain", "Year", "n ours (window)", "Median ours", "n BitOK", "Median BitOK",
                   "Difference", "n ours (full year)", "Median (full year)", "n outputs.json",
                   "Median outputs.json"], rows)

    L += ["", f"## 5. BlockSec, calendar {s['year']}", "",
          f"Their scope: \"{s['definition_lines']['scope']}\"", "",
          f"Their deduplication: \"{s['definition_lines']['deduplication']}\"", ""]
    L += md_table(["Quantity", "Definition", "Ours", "Theirs", "Difference", "Explanation"],
                  [[c["quantity"], c["definition"], c["ours"], c["theirs"], c["difference"],
                    c["explanation"] or "equal"] for c in s["comparisons"]])
    L += [""]
    L += md_table(["Table", "Cells equal", "Cells", "Cells that differ"],
                  [[t["quantity"], t["cells_equal"], t["cells"],
                    json.dumps(t["difference"]) if t["difference"] else "none"]
                   for t in s["table_comparisons"]])
    L += ["", "Per chain, ours:", ""]
    keys = list(next(iter(s["ours_by_chain"].values())))
    L += md_table(["Chain"] + keys, [[name[c]] + [v[k] for k in keys]
                                     for c, v in s["ours_by_chain"].items()])
    L += [""]
    for r in s["repeats"]:
        L.append(f"- Repeat blacklisting, {name[r['chain']]} `{r['address']}`: added "
                 f"{', '.join(r['added_utc'])}; removed in between: "
                 f"{'yes' if r['removed_in_between'] else 'no'}.")
    L += ["- Verbatim page lines for the removal figures: "
          + " and ".join(f'"{line}"' for line in s["removal_lines"]),
          f"- Timezone: {s['timezone']}.", f"- Not compared: {s['not_compared']}."]

    L += ["", "## 6. Differences from BlockSec, classified", "",
          "Every nonzero difference and every note of section 5, one row each "
          f"(`.blocksec.differences`). Unexplained: {s['differences_unexplained']}.", ""]
    L += md_table(["Quantity", "BlockSec", "Ours, BlockSec's definition", "Ours, our definition",
                   "Class", "Explanation"],
                  [[d["quantity"], d["blocksec_value"], d["ours_under_blocksec_definition"],
                    d["ours_under_our_definition"], d["class"], d["explanation"]]
                   for d in s["differences"]])
    for d in s["differences"]:
        for a in d.get("addresses", []):
            L.append(f"- In BlockSec's count and not first frozen in {s['year']}: "
                     f"{name[a['chain']]} `{a['address']}`, first frozen {a['first_frozen_utc']}, "
                     f"frozen again {a['frozen_again_utc']}.")

    tz = s["timezone_test"]
    L += ["", "## 7. Time zone of BlockSec's calendar cut", "",
          f"The page states: \"{tz['stated_on_page']}\" The table recounts every compared cell "
          "with the year, month and weekday cut at each offset.", ""]
    L += md_table(["Offset", "Table cells equal", "Table cells", "Headline counts equal",
                   "Headline counts", "Agrees everywhere"],
                  [[t["label"], t["table_cells_equal"], t["table_cells"], t["headline_equal"],
                    t["headline_quantities"], "yes" if t["agrees_everywhere"] else "no"]
                   for t in tz["offsets"]])
    listed = lambda labels: ", ".join(labels) or "none"
    L += ["", f"Offsets reproducing every compared cell: {listed(tz['offsets_agreeing_everywhere'])}. "
          f"Offsets that do not: {listed(tz['offsets_failing'])}. Of those, offsets that still "
          "match the annual counts and differ only in the monthly and weekday tables: "
          f"{listed(tz['offsets_matching_annual_counts_but_not_tables'])}."]

    scope = res["comparison_scope"]
    L += ["", "## 8. Granularity and coverage", ""]
    for source, label in (("bitok", "BitOK"), ("blocksec", "BlockSec")):
        c = scope[source]["coverage"]
        L.append(f"- {label}, {c['from_utc']} to {c['to_utc']} ({c['basis']}): "
                 + "; ".join(scope[source]["granularity"]) + ".")
    L += ["- BlockSec's year lies inside BitOK's window: "
          f"{'yes' if scope['blocksec_year_lies_inside_bitok_window'] else 'no'}.", "",
          "Our blacklist events by range:", ""]
    L += md_table(["Chain", "Event", "Total", "In BitOK window", f"In calendar {s['year']}",
                   "Outside both ranges"],
                  [[name[c], event, v["total"], v["in_bitok_window"], v["in_blocksec_year"],
                    v["outside_both_ranges"]]
                   for c, per in scope["our_blacklist_events"].items() for event, v in per.items()]
                  + [["Both", "all"] + list(scope["our_blacklist_events_totals"].values())])

    L += ["", "## 9. Not compared", ""]
    L += md_table(["Source", "Item", "Reason", "Where on the page"],
                  [[n["source"], n["item"], n["reason"],
                    f"`{n['page_line'].replace('|', '/')}`" if n["page_line"] else "prose"]
                   for n in res["not_compared"]])

    t = res["provenance_timing"]
    L += ["", "## 10. Provenance timing", "",
          f"Claim: {t['claim']}. Holds: {'yes' if t['claim_holds'] else 'no'} "
          f"({t['days_from_latest_commit_to_earliest_retrieval']} days between the latest such "
          "commit and the earliest retrieval). Commits are read from git into "
          f"`{t['read_from']['git']}`; retrieval times from the files named below.", ""]
    L += md_table(["Our event file", "Last commit", "Committed (UTC)"],
                  [[p, f"`{f['last_commit'][:12]}`", f["committed_at_utc"]]
                   for p, f in t["our_event_files"].items()])
    L += [""]
    L += md_table(["External copy recorded in", "First retrieved (UTC)", "Last retrieved (UTC)",
                   "Items"],
                  [[f"`{p}`", r["first_utc"], r["last_utc"], r["items"]]
                   for p, r in t["external_retrieval"].items()])
    pub = t["sources_public_before_our_commits"]
    L += ["", f"- BitOK's pinned commit is dated {pub['bitok_upstream_commit_utc']} upstream; it "
          "precedes every one of those commits: "
          f"{'yes' if pub['bitok_commit_precedes_every_event_file_commit'] else 'no'}.",
          f"- BlockSec's article is dated {pub['blocksec_published']}; it precedes every one of "
          "those commits: "
          f"{'yes' if pub['blocksec_publication_precedes_every_event_file_commit'] else 'no'}."]
    article = t["bitok_article_read"]
    L += [f"- The authors state BitOK's article was read {article['date_stated_by_the_authors']}; "
          f"the memo saying so was committed {article['memo_committed_at_utc']}, after the last "
          f"commit of {len(article['event_files_last_committed_before_the_memo'])} event files and "
          f"before that of {len(article['event_files_last_committed_after_the_memo'])}."]
    L += [f"- {x}" for x in t["does_not_establish"]]

    fb = s["frozen_balances"]
    d = fb["definition"]
    L += ["", "## 11. BlockSec's frozen balances", "",
          f"Page wording: \"{d['page_wording']['headline']}\" and "
          f"\"{d['page_wording']['at_the_time_of_freezing']}\"", "",
          f"- Stated on the page: {'; '.join(d['stated_on_page'])}.",
          f"- Not stated: {'; '.join(d['not_stated_on_page'])}.",
          f"- Measure used here: {d['measure_used']}. Why: {d['why_this_measure']}.",
          f"- Our own definition (`{d['balances_from'][2]}`): {d['our_definition']}", "",
          "Ethereum total under each of our balance columns, against BlockSec's "
          f"{fb['comparisons'][0]['blocksec_value']} USD M:", ""]
    L += md_table(["Our column", "USD M", "Equals BlockSec"],
                  [[k, v["usd_m"], "yes" if v["equals_blocksec"] else "no"]
                   for k, v in d["ethereum_candidates"].items()])
    L += [""]
    L += md_table(["Quantity", "Unit", "BlockSec", "Ours, BlockSec's measure", "Ours, our definition",
                   "Difference", "Definition matched", "Class", "Explanation"],
                  [[c["quantity"], c["unit"], c["blocksec_value"], c["ours_blocksec_measure"],
                    c["ours_our_definition"], c["difference"], c["definition_matched"], c["class"],
                    c["explanation"] or "equal"] for c in fb["comparisons"]])
    L += ["", "Our cohort by exactness of the balance (USD):", ""]
    for chain, c in fb["ours_by_chain"].items():
        for kind, v in c["by_exactness"].items():
            L.append(f"- {name[chain]}, `{kind}`: "
                     + ", ".join(f"{k.replace('_', ' ')} {fmt(x)}" for k, x in v.items()) + ".")
        most = fmt(c["total_at_most_usd"]) if c["total_at_most_usd"] is not None else "no bound"
        L.append(f"- {name[chain]} total: at least {fmt(c['total_at_least_usd'])}, at most {most} "
                 f"({c['addresses_without_any_upper_bound']} addresses without an upper bound).")
    m = fb["monthly"]
    L += ["", f"Amount frozen per month, USD M ({m['cells_equal']} of {m['cells']} cells equal):", ""]
    L += md_table(["Month", "BlockSec", "Ours", "Ours, Ethereum", "Ours, Tron exact", "Difference",
                   "Tron addresses without exact balance", "Their lower bounds"],
                  [[k, v["blocksec"], v["ours"], v["ours_ethereum"], v["ours_tron_exact"],
                    v["difference"], v["tron_addresses_without_exact_balance"],
                    v["their_lower_bounds"]] for k, v in m["by_month"].items()])
    L += ["", "Months in which every cohort address has an exact balance: "
          f"{', '.join(m['months_where_every_cohort_address_has_an_exact_balance'])}; difference "
          f"over them {m['difference_in_those_months']} USD M, over all months "
          f"{m['difference_all_months']} USD M.", ""]
    bt = fb["bands"]
    L += md_table(["Balance band", "Addresses BlockSec", "Addresses ours", "Difference",
                   "Frozen BlockSec", "Frozen ours", "Unit", "Difference"],
                  [[k.replace("$", "USD "), v["blocksec_addresses"], v["ours_addresses"],
                    v["difference_addresses"], v["blocksec_frozen"], v["ours_frozen"],
                    v["frozen_unit"], v["difference_frozen"]] for k, v in bt["by_band"].items()])
    L += ["", f"- Bands equal in addresses: {bt['bands_equal_in_addresses']} of {bt['bands']}; in "
          f"amount: {bt['bands_equal_in_frozen']}. Edge rule: {bt['edge_rule']}; "
          f"{bt['ours_exactly_on_a_band_edge']} of our balances lie exactly on an edge.",
          f"- BlockSec's bands list {bt['blocksec_addresses_listed']:,} addresses, "
          f"{bt['blocksec_addresses_in_no_band']} fewer than its unique addresses; ours in no "
          f"band: {bt['ours_in_no_band']['addresses']} ({bt['ours_in_no_band']['range_usd']} USD), "
          f"and {bt['ours_without_exact_balance']} without an exact balance.", ""]
    tf = fb["top_five"]
    L += md_table(["Rank", "Address", "BlockSec USD M", "Ours USD M", "Difference", "Our rank",
                   "Same transaction", "Same date"],
                  [[r["rank"], f"`{r['address']}`", r["blocksec_usd_m"], r["ours_usd_m"],
                    r["difference"], r["ours_rank"], "yes" if r["same_transaction"] else "no",
                    "yes" if r["same_date"] else "no"] for r in tf["rows"]])
    L += [""]
    for r in tf["in_our_top_five_by_our_definition_but_not_in_theirs"]:
        L.append(f"- {name[r['chain']]} `{r['address']}`, frozen {r['frozen_at_utc']}: "
                 f"{fmt(r['destroyed_in_the_freezing_block_usd'])} USD destroyed in the freezing "
                 f"block, {fmt(r['end_of_block_usd'])} USD left at its end. It is among our five "
                 "largest by our definition and absent from BlockSec's five.")
    L += [f"- Quantities equal: {fb['quantities_equal']} of {fb['quantities']}. Differences "
          f"classified below; unexplained: {fb['unexplained']}.", ""]
    L += md_table(["Quantity", "BlockSec", "Ours, BlockSec's measure", "Ours, our definition",
                   "Class", "Explanation"],
                  [[x["quantity"], x["blocksec_value"], x["ours_under_blocksec_definition"],
                    x["ours_under_our_definition"], x["class"], x["explanation"]]
                   for x in fb["differences"]])
    L += ["", "## What this does not show", ""]
    L += [f"- {x}" for x in res["limits"]]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fetch", action="store_true", help="download whatever is not cached")
    ap.add_argument("--record-git", action="store_true",
                    help="authors' repository only: re-read from git the last commit of each "
                         "event file")
    ap.add_argument("--memo", metavar="PATH",
                    help="authors' repository only: tracked note stating when the BitOK article "
                         "was read; re-records that date and the note's first commit")
    args = ap.parse_args()
    if args.fetch:
        fetch_bitok()
        fetch_blocksec()
        fetch_submission_inputs(bitok_rules())
    if args.record_git:
        record_git()
    if args.memo:
        record_article_read(args.memo)

    prov_path = BITOK_DIR / "provenance.json"
    for path in (prov_path, BLOCKSEC_FILE, INPUTS_FILE):
        if not path.exists():
            sys.exit(f"missing {rel(path)}; run with --fetch")
    prov = json.loads(prov_path.read_text())
    for path, f in prov["files"].items():
        if sha256_file(BITOK_DIR / path) != f["sha256"]:
            sys.exit(f"{path} no longer matches the checksum in provenance.json")
    if prov["commit"] != BITOK_COMMIT or set(prov["files"]) != set(BITOK_FILES):
        sys.exit("data/external/bitok does not hold the pinned commit's files; run with --fetch")
    if ("commit_committed_at" not in prov
            or json.loads(BLOCKSEC_FILE.read_text()).get("extraction") != BLOCKSEC_EXTRACTION):
        sys.exit("data/external predates this script's extraction; run with --fetch")
    if "bitok_article_read" not in prov:
        sys.exit("provenance.json lacks bitok_article_read; run with --memo PATH in the "
                 "authors' repository")

    rules = bitok_rules()
    inputs = json.loads(INPUTS_FILE.read_text())
    events = {c: compare_events(c, rules) for c in USDT}
    win = {c: compare_windows(c, rules, inputs) for c in USDT}
    for c in USDT:
        done = inputs["completeness"][c]
        if done["requested"] != done["received"]:
            sys.exit(f"{c}: Submission input cache is incomplete; run with --fetch")

    record, git_check = load_git_record()
    print(f"git record: {git_check}")
    external = ([rel(BITOK_DIR / p) for p in BITOK_FILES]
                + [rel(BLOCKSEC_FILE), rel(INPUTS_FILE), rel(prov_path), rel(GIT_RECORD)])
    res = {
        "generated_by": "scripts/external_validation.py",
        "inputs_sha256": {p: sha256_file(ROOT / p)
                          for p in list(EVENT_FILES + DERIVED_FILES) + external
                          + list(BALANCE_FILES.values()) + [BALANCE_ARTEFACT]},
        "bitok": {
            "repository": BITOK_REPO, "commit": BITOK_COMMIT, "licence": prov["licence"],
            "rules": {**rules, **{f"{k}_utc": iso(v) for k, v in rules.items()},
                      "statements": [
                "Events are collected from the first block at or after the window start to the "
                "first block at or after its end on Ethereum, and by block timestamp between the "
                "two bounds on Tron (`scripts/{eth,tron}_multisig_events.py`). We apply the "
                "timestamp bounds inclusively on both chains; no event of ours lies close enough "
                "to a bound for the choice to matter (nearest distances are under events).",
                "A proposal is included if it has a Submission event in the window, its "
                "destination is the USDT contract and its selector is addBlackList, "
                "removeBlackList or destroyBlackFunds (`scripts/build_blocking_table.py`).",
                "Execution time is the first Execution event in the window; ExecutionFailure is "
                "not an execution; a proposal executed after the window counts as unexecuted.",
                "Period is post when the submission timestamp is at or after the pivot, else pre.",
                "n is the number of included proposals, executed or not; median, mean and "
                "percentiles are over executed proposals, with linear interpolation, rounded to "
                "two decimals of an hour (`scripts/build_summary_tables.py`)."]},
            "events": events,
            "windows": {c: {k: v for k, v in w.items() if not k.startswith("_")}
                        for c, w in win.items()},
            "pipeline_tables": {c: pipeline_agreement(c, rules, win[c]["_executed"]) for c in USDT},
            "decline": decline(win, rules),
        },
        "blocksec": compare_blocksec(),
        "submission_inputs": {"file": rel(INPUTS_FILE), "completeness": inputs["completeness"]},
        "comparison_scope": comparison_scope(rules),
        "not_compared": not_compared(),
        "provenance_timing": provenance_timing(record, prov, json.loads(BLOCKSEC_FILE.read_text()),
                                               inputs),
        "limits": [
            "Agreement is between two reconstructions of the same public logs. It shows that "
            "our collection and pairing are complete and correctly keyed over these ranges; it "
            "does not validate either source against anything off-chain.",
            "On Tron both reconstructions read the same TronGrid contract-events endpoint "
            "(`scripts/tron_*_events.py` upstream, `scripts/fetch_tron_blacklist_events.py` and "
            "`scripts/derive_tron_windows.py` here), so Tron agreement rules out paging and keying "
            "errors on our side but would not reveal an event that endpoint omits. On Ethereum "
            "the routes differ: Etherscan's log API here, JSON-RPC `eth_getLogs` from node "
            "providers there.",
            "The BitOK comparison covers its study window only. Our events before and after it "
            "(counts per event in the JSON) have no BitOK counterpart and are not validated here.",
            "The BlockSec comparison covers counts, destroyed amounts and frozen balances for "
            "one calendar year. The frozen balances come from `results/balance_at_freeze.json`; "
            "where they differ from BlockSec's the difference is listed, not resolved.",
            "The action of an unexecuted proposal comes from calldata fetched for this check, "
            "not from the September snapshot files; the executed comparison does not depend on it.",
            "BitOK's per-year medians are computed here from its per-proposal table; BitOK itself "
            "publishes only the two periods.",
            "Identical medians say nothing about why the window shortened; composition of the "
            "freezes is outside this comparison."],
    }
    OUT_JSON.write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n")
    OUT_MD.write_text(render(res))
    print(f"-> {rel(OUT_JSON)}, {rel(OUT_MD)}")
    for c in USDT:
        w = res["bitok"]["windows"][c]
        print(f"{c}: events unmatched {len(events[c]['unmatched'])}, executed proposals "
              f"{w['executed']['ours']} vs {w['executed']['theirs']}, unexecuted "
              f"{w['unexecuted']['ours']} vs {w['unexecuted']['theirs']}")


if __name__ == "__main__":
    main()

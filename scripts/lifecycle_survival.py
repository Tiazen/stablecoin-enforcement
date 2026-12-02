#!/usr/bin/env python3
"""Censoring-aware first outcomes of a frozen USDT address: release and destruction.

Completed-event medians describe the selected addresses with an observed outcome, not
the waiting-time distribution of all frozen addresses. This script retains every
first-freeze address and censors those without a subsequent release or destruction at
the timestamp of one stated snapshot block per chain.

Estimators:
  Aalen-Johansen    - cumulative incidence function under competing risks. Release and
                      destruction compete to be the FIRST observed outcome after the first
                      freeze; these are not permanently absorbing contract states.
                      Variance: delta method (Marubini-Valsecchi form), 95% interval on the
                      complementary log-log scale, cross-checked against `lifelines` and a
                      nonparametric bootstrap over addresses.
  Kaplan-Meier      - treats the competing outcome as censoring. Answers "in a world where
                      only this outcome could happen, when would it happen?" That world does
                      not exist here, so KM overstates cumulative incidence. Descriptive only.

Usage:  python3 scripts/lifecycle_survival.py                    (offline, from cached responses)
        python3 scripts/lifecycle_survival.py --fetch-snapshot   (fill data/lifecycle_snapshot/)
Input:  data/eth_{added,removed,destroyed}.csv, data/tron_blacklist_events.csv,
        data/tron_blacklist_tx_index.csv, data/lifecycle_snapshot/ (cached chain responses),
        results/balance_at_freeze.json and data/{eth,tron}_balance_at_freeze.csv (exact balance
        and size class at the freeze), results/drain_classified_{eth,tron}.csv (superseded
        balances, kept for the old fields); needs lifelines 0.30.0
Output: results/lifecycle_survival.{md,json}, results/lifecycle_by_cohort.json,
        results/lifecycle_cohort_{ethereum,tron}.csv
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import beta, chi2

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lifecycle_order  # noqa: E402  (sibling module, not an installed package)

ROOT = Path(__file__).resolve().parent.parent
DAY = 86400
HORIZONS = [30, 90, 180, 365, 730, 1095, 1825]
CI_HORIZONS = [30, 90, 180, 365, 730]
OUTCOMES = (("release", 1), ("destruction", 2))
Z = statistics.NormalDist().inv_cdf(0.975)

# One stated block per chain: the last block of 8 September 2026 UTC. The boundary is a
# calendar instant, not an event in the data, so no observation defines its own cutoff.
SNAPSHOT_BOUNDARY = int(datetime(2026, 9, 9, tzinfo=timezone.utc).timestamp())
SNAPSHOT_BLOCK = {"Ethereum": 25936089, "Tron": 86080021}
CACHE = "data/lifecycle_snapshot"

ETH_USDT = "0xdAC17F958D2ee523a2206206994597C13D831ec7"
TRON_USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
EVENTS = ("AddedBlackList", "RemovedBlackList", "DestroyedBlackFunds")
ETH_TOPIC = {
    "AddedBlackList": "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc",
    "RemovedBlackList": "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c",
    "DestroyedBlackFunds": "0x61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6",
}
ETH_FILE = {"AddedBlackList": "data/eth_added.csv", "RemovedBlackList": "data/eth_removed.csv",
            "DestroyedBlackFunds": "data/eth_destroyed.csv"}
TRON_FILE = "data/tron_blacklist_events.csv"
ETH_PAGE, TRON_PAGE = 1000, 200
KEY_HOST = {"ETHERSCAN_API_KEY": "api.etherscan.io", "TRONGRID_API_KEY": "api.trongrid.io"}
MIN_INTERVAL = 0.6          # seconds between requests; the keys are shared with other jobs

BOOT_REPS = 2000
BOOT_SEED = {"Ethereum": 20261129, "Tron": 20261130, "decomposition": 20261131}
BLOCK_SEED = {"Ethereum": 20261141, "Tron": 20261142}
# further block-level draws: [seed, 0] for the full-year subset, [seed, year] for a cohort
CLUSTER_SEED = {"Ethereum": 20261151, "Tron": 20261152, "decomposition": 20261153}
BOOT_CHUNK = 100
LIFELINES_VERSION = "0.30.0"
# lifelines overwrites the incidence at duration 0, losing same-block exits; one second of
# offset moves every duration off zero without changing any risk set.
LIFELINES_SHIFT = 1 / DAY

MIN_COHORT_N = 50           # smaller freeze-year cohorts get counts only
SUPPORT_SHARE = 0.5         # share of a cohort that must have entered >= h days before the snapshot
MIN_AT_RISK = 20            # and addresses still at risk just before h, when not fully observed
MIN_BLOCKS = 30             # first-freeze blocks a cohort needs for a block-level equality test
MIN_OUTCOME_BLOCKS = 10     # and blocks carrying the outcome by the horizon
INTERVAL_INTERPRETATION = (
    "Each interval describes how an estimate would vary under a stated sampling model for a "
    "historical population, the addresses first frozen up to the snapshot: single addresses "
    "drawn independently for the analytic, lifelines, exact binomial and address-bootstrap "
    "intervals, whole first-freeze blocks drawn independently for the block-bootstrap "
    "intervals. It is not a forecast interval for addresses frozen after the snapshot.")
STANDARD_HORIZON = 365
EARLY_GROUP = 2021          # cohort years up to this one are pooled for standardisation
BALANCE_EDGES = [1.0, 1e3, 1e4, 1e5, 1e6]
BALANCE_LABELS = ["<=1", "1-1k", "1k-10k", "10k-100k", "100k-1M", ">1M"]
NO_BALANCE = "no exact balance"
# exact balances at the freeze, delivered with their size classes by scripts/balance_at_freeze.py
SIZE_ARTEFACT = "results/balance_at_freeze.json"
SIZE_FILE = {"Ethereum": "data/eth_balance_at_freeze.csv", "Tron": "data/tron_balance_at_freeze.csv"}
SIZE_EXACT = {"Ethereum": "exact_archive", "Tron": "exact_history"}
SIZE_EDGES = [1e3, 1e5, 1e6]    # USDT; checked against the delivered classes on every run
NO_SIZE, ALL_SIZES = "no exact class", "all sizes"
MIN_JOINT_CELL = 20            # full-year addresses per chain in a group-by-size cell
# coarsenings of the five classes (by position), tried in order within a freeze-year group
SIZE_LADDER = [[[0], [1], [2], [3], [4]], [[0], [1], [2], [3, 4]], [[0], [1, 2], [3, 4]],
               [[0], [1, 2, 3, 4]], [[0, 1, 2, 3, 4]]]
LEGACY_BALANCE_PATHS = {
    "decomposition.balance_definition": "decomposition.by_size.rules",
    "decomposition.balance_coverage": "decomposition.by_size.coverage",
    "decomposition.by_balance": "decomposition.by_size.aalen_johansen_one_year",
    "decomposition.standardised_by_balance": "decomposition.by_size.decompositions.by_size",
    "decomposition.standardised_by_cohort_and_balance":
        "decomposition.by_size.decompositions.by_cohort_and_size",
    "decomposition.observed_one_year_by_balance": "decomposition.by_size.decompositions.by_size",
}
BALANCE_FILE = {"Ethereum": "results/drain_classified_eth.csv",
                "Tron": "results/drain_classified_tron.csv"}


def load_eth():
    return lifecycle_order.load_eth(ROOT)


def load_tron():
    return lifecycle_order.load_tron(ROOT)


# --------------------------------------------------------------------------- snapshot

def _api_key(name):
    """The key from the environment, else from .env.local; never logged or cached."""
    value = os.environ.get(name)
    if value:
        return value
    env = ROOT / ".env.local"
    if env.exists():
        for line in env.read_text().splitlines():
            key, sep, val = line.partition("=")
            if sep and key.replace("export", "").strip() == name:
                return val.strip().strip("'\"")
    raise SystemExit(f"{name} is not set (environment or .env.local)")


class ChainCache:
    """Raw API responses on disk; the network is touched only when `online`."""

    def __init__(self, online=False):
        self.online = online
        self.last = 0.0

    def get(self, name, request):
        path = ROOT / CACHE / f"{name}.json.gz"
        if path.exists():
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f)["response"]
        if not self.online:
            raise SystemExit(f"{CACHE}/{name}.json.gz is not cached; rerun with --fetch-snapshot")
        response = self._fetch(name, request)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"request": {k: request[k] for k in ("host", "path", "params", "body")
                              if request.get(k) is not None},
                  "response": response}
        with open(path, "wb") as raw, \
                gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as f:
            f.write(json.dumps(record, sort_keys=True).encode("utf-8"))
        return response

    def _fetch(self, name, request):
        host = request["host"]
        key = _api_key(next(k for k, h in KEY_HOST.items() if h == host))
        params = dict(request.get("params") or {})
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if host == "api.etherscan.io":
            params["apikey"] = key
        else:
            headers["TRON-PRO-API-KEY"] = key
        url = f"https://{host}{request['path']}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body = request.get("body")
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(7):
            time.sleep(max(0.0, MIN_INTERVAL - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            try:
                call = urllib.request.Request(url, data=data, headers=headers)
                with urllib.request.urlopen(call, timeout=40) as reply:
                    payload = json.loads(reply.read())
            except urllib.error.HTTPError as error:
                if error.code not in (429, 502, 503):
                    raise SystemExit(f"{name}: HTTP {error.code}") from None
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                pass
            else:
                if "rate limit" not in str(payload.get("result", "")).lower():
                    return payload
            time.sleep(2 ** attempt)
        raise SystemExit(f"{name}: no usable response after repeated back-off")


def _eth_request(params):
    return {"host": "api.etherscan.io", "path": "/v2/api", "params": {"chainid": 1, **params}}


def _hex_index(value):
    """Etherscan returns "0x" for log index 0."""
    return 0 if value in (None, "", "0x") else int(value, 16)


def eth_block(cache, number):
    d = cache.get(f"ethereum_block_{number}", _eth_request(
        {"module": "proxy", "action": "eth_getBlockByNumber", "tag": hex(number),
         "boolean": "false"}))
    head = d.get("result")
    if not isinstance(head, dict) or int(head["number"], 16) != number:
        raise SystemExit(f"Ethereum block {number}: unexpected header response")
    return {"block": number, "timestamp": int(head["timestamp"], 16), "hash": head["hash"]}


def eth_logs(cache, event, to_block):
    """Every log of one event up to `to_block`, with one completeness row per request.

    A capped page is resumed from the last block SEEN and de-duplicated on
    (tx_hash, log_index), so logs sharing the boundary block are never dropped.
    """
    rows, requests, start = {}, [], 0
    while True:
        d = cache.get(f"ethereum_{event}_{start}_{to_block}", _eth_request(
            {"module": "logs", "action": "getLogs", "address": ETH_USDT,
             "topic0": ETH_TOPIC[event], "fromBlock": start, "toBlock": to_block,
             "page": 1, "offset": ETH_PAGE}))
        page = d.get("result")
        if not isinstance(page, list):
            raise SystemExit(f"Ethereum {event} from {start}: {d.get('message')}")
        new = 0
        for log in page:
            key = (log["transactionHash"].lower(), _hex_index(log.get("logIndex")))
            if key in rows:
                continue
            body = log["data"][2:]
            amount = str(int(body[64:128], 16)) if event == "DestroyedBlackFunds" else ""
            rows[key] = ("0x" + body[24:64].lower(), int(log["blockNumber"], 16),
                         int(log["timeStamp"], 16), amount)
            new += 1
        capped = len(page) >= ETH_PAGE
        requests.append({"from": start, "to": to_block, "returned": len(page), "new": new,
                         "capped": capped})
        if start and new == len(page):
            raise SystemExit(f"Ethereum {event}: resumed page from {start} has no overlap")
        if not capped:
            return rows, requests
        if not new:
            raise SystemExit(f"Ethereum {event}: block {start} alone exceeds one page")
        start = max(int(log["blockNumber"], 16) for log in page)


def tron_block(cache, number):
    d = cache.get(f"tron_block_{number}", {
        "host": "api.trongrid.io", "path": "/wallet/getblock",
        "body": {"id_or_num": str(number), "detail": False}})
    head = (d.get("block_header") or {}).get("raw_data") or {}
    if head.get("number") != number or head.get("timestamp", 0) % 1000:
        raise SystemExit(f"Tron block {number}: unexpected header response")
    return {"block": number, "timestamp": head["timestamp"] // 1000, "hash": d["blockID"]}


def tron_events(cache, event, to_ts):
    """Every event of one name up to `to_ts`; paged like `eth_logs`, on block time."""
    rows, requests, start = {}, [], 0
    while True:
        d = cache.get(f"tron_{event}_{start}_{to_ts}", {
            "host": "api.trongrid.io", "path": f"/v1/contracts/{TRON_USDT}/events",
            "params": {"event_name": event, "order_by": "block_timestamp,asc",
                       "limit": TRON_PAGE, "min_block_timestamp": start * 1000,
                       "max_block_timestamp": to_ts * 1000}})
        page = d.get("data")
        if not d.get("success") or not isinstance(page, list):
            raise SystemExit(f"Tron {event} from {start}: unexpected response")
        new = 0
        for item in page:
            key = (item["transaction_id"], item["event_index"])
            if key in rows:
                continue
            result = item.get("result") or {}
            address = result.get("_user") or result.get("_blackListedUser") or result.get("0")
            amount = result.get("_balance") or result.get("1") or ""
            rows[key] = (address.lower(), item["block_number"],
                         item["block_timestamp"] // 1000, str(amount))
            new += 1
        capped = len(page) >= TRON_PAGE or bool((d.get("meta") or {}).get("fingerprint"))
        requests.append({"from": start, "to": to_ts, "returned": len(page), "new": new,
                         "capped": capped})
        if start and new == len(page):
            raise SystemExit(f"Tron {event}: resumed page from {start} has no overlap")
        if not capped:
            return rows, requests
        if not new:
            raise SystemExit(f"Tron {event}: timestamp {start} alone exceeds one page")
        start = max(item["block_timestamp"] for item in page) // 1000


def _file_rows(path, event=None):
    with open(ROOT / path, newline="") as f:
        return [r for r in csv.DictReader(f) if event is None or r["event"] == event]


def _compare(chain_records, file_records, snapshot_block, requests):
    """Counts from the chain against the committed file, as multisets of full records."""
    held = Counter(r for r in file_records if r[1] <= snapshot_block)
    seen = Counter(chain_records)
    return {"on_chain": sum(seen.values()), "in_file": sum(held.values()),
            "in_file_after_snapshot": len(file_records) - sum(held.values()),
            "missing_from_file": sum((seen - held).values()),
            "not_on_chain": sum((held - seen).values()),
            "requests": requests}


def snapshot_evidence(online=False):
    """Stated block, its timestamp, and the per-event completeness check, per chain."""
    cache = ChainCache(online)
    out = {}
    for chain, block, header in (("Ethereum", SNAPSHOT_BLOCK["Ethereum"], eth_block),
                                 ("Tron", SNAPSHOT_BLOCK["Tron"], tron_block)):
        head, following = header(cache, block), header(cache, block + 1)
        if not head["timestamp"] < SNAPSHOT_BOUNDARY <= following["timestamp"]:
            raise SystemExit(f"{chain} block {block} is not the last block before the boundary")
        events = {}
        for event in EVENTS:
            if chain == "Ethereum":
                logs, requests = eth_logs(cache, event, block)
                chain_records = [(a, b, ts, amount, tx, index)
                                 for (tx, index), (a, b, ts, amount) in logs.items()]
                file_records = [(r["address"].lower(), int(r["block"]), int(r["ts"]),
                                 r["amount_raw"], r["tx_hash"].lower(), int(r["log_index"]))
                                for r in _file_rows(ETH_FILE[event])]
            else:
                # the Tron file has no event index, so records are matched without it
                logs, requests = tron_events(cache, event, head["timestamp"])
                chain_records = [(a, b, ts, amount, tx)
                                 for (tx, _), (a, b, ts, amount) in logs.items()]
                file_records = [(r["address"].lower(), int(r["block"]), int(r["ts"]),
                                 r["amount_raw"], r["tx_hash"])
                                for r in _file_rows(TRON_FILE, event)]
            events[event] = _compare(chain_records, file_records, block, requests)
        complete = all(e["on_chain"] == e["in_file"] and not e["missing_from_file"]
                       and not e["not_on_chain"] and not e["in_file_after_snapshot"]
                       for e in events.values())
        if not complete:
            raise SystemExit(f"{chain}: event files disagree with the chain at block {block}: "
                             + json.dumps({k: {f: v[f] for f in v if f != 'requests'}
                                           for k, v in events.items()}))
        out[chain] = {
            "block": block, "block_hash": head["hash"], "timestamp": head["timestamp"],
            "utc": datetime.fromtimestamp(head["timestamp"], timezone.utc).isoformat(),
            "next_block_timestamp": following["timestamp"],
            "rule": "last block with a timestamp before "
                    + datetime.fromtimestamp(SNAPSHOT_BOUNDARY, timezone.utc).isoformat(),
            "contract": ETH_USDT if chain == "Ethereum" else TRON_USDT,
            "source": ("Etherscan v2 logs.getLogs, chainid 1" if chain == "Ethereum"
                       else "TronGrid v1 contract events"),
            "files_complete_through_block": complete, "events": events,
        }
    return out


# ------------------------------------------------------------------------- estimators

def build_cohort(ev, snapshot):
    """One row per address: entry at first ban, exit at the first release or destruction that
    FOLLOWS it in chain order. Ordering and tie-breaking live in scripts/lifecycle_order.py."""
    coh = lifecycle_order.spells(ev, snapshot)
    first = ev[ev.event == "add"].sort_values("seq").drop_duplicates("address")
    coh["entry_ts"] = coh.address.map(first.set_index("address").ts).astype("int64")
    coh["cohort_year"] = pd.to_datetime(coh.entry_ts, unit="s").dt.year.astype(int)
    return coh


def km(time, code, target):
    """Kaplan-Meier survival for `target`, competing outcome treated as censoring."""
    t = np.asarray(time, float)
    ev = (np.asarray(code) == target)
    order = np.argsort(t, kind="stable")
    t, ev = t[order], ev[order]
    ut = np.unique(t[ev])
    S, surv = 1.0, []
    for u in ut:
        at_risk = int((t >= u).sum())
        d = int(((t == u) & ev).sum())
        S *= (1 - d / at_risk)
        surv.append(S)
    return ut, np.array(surv)


def risk_table(time, code, weights=None):
    """Distinct exit times with the (weighted) number at risk and exits of each type."""
    t = np.asarray(time, float)
    c = np.asarray(code, int)
    w = np.ones(len(t)) if weights is None else np.asarray(weights, float)
    ut, inverse = np.unique(t, return_inverse=True)
    at_risk = np.bincount(inverse, weights=w, minlength=len(ut))[::-1].cumsum()[::-1]
    d1 = np.bincount(inverse, weights=w * (c == 1), minlength=len(ut))
    d2 = np.bincount(inverse, weights=w * (c == 2), minlength=len(ut))
    return ut, at_risk, d1, d2


def _ratio(numerator, denominator):
    return np.divide(numerator, denominator, out=np.zeros_like(numerator, dtype=float),
                     where=denominator > 0)


def incidence_curves(at_risk, d1, d2):
    """Aalen-Johansen along the last axis: overall survival just before each time, then the
    cumulative incidence of release and of destruction just after it."""
    survival = np.cumprod(1.0 - _ratio(d1 + d2, at_risk), axis=-1)
    lagged = np.concatenate([np.ones_like(survival[..., :1]), survival[..., :-1]], axis=-1)
    # (lagged * d) / n, in that order, reproduces the earlier sequential estimator bit for bit
    return (lagged, np.cumsum(_ratio(lagged * d1, at_risk), axis=-1),
            np.cumsum(_ratio(lagged * d2, at_risk), axis=-1))


def aalen_johansen(time, code, target):
    """Cumulative incidence of `target` as a first outcome, at each time with an exit."""
    ut, at_risk, d1, d2 = risk_table(time, code)
    _, f1, f2 = incidence_curves(at_risk, d1, d2)
    exits = (d1 + d2) > 0
    return ut[exits], (f1 if target == 1 else f2)[exits]


def cif_variance(at_risk, d1, d2, target, row):
    """Delta-method (Marubini-Valsecchi) variance of the cumulative incidence at `row`."""
    lagged, f1, f2 = incidence_curves(at_risk, d1, d2)
    f, dk = (f1, d1) if target == 1 else (f2, d2)
    n, d = at_risk[:row + 1], (d1 + d2)[:row + 1]
    lagged, dk, later = lagged[:row + 1], dk[:row + 1], f[row] - f[:row + 1]
    # n == d can only be the final row, where `later` is zero and the term vanishes
    overall = np.divide(d, n * (n - d), out=np.zeros(row + 1), where=n > d)
    variance = (np.sum(later ** 2 * overall) + np.sum(lagged ** 2 * dk * (n - dk) / n ** 3)
                - 2 * np.sum(later * lagged * dk / n ** 2))
    return max(float(variance), 0.0)


def loglog_interval(estimate, se):
    """95% interval on the log(-log) scale, which cannot leave (0, 1); undefined at 0 or 1."""
    if not 0.0 < estimate < 1.0:
        return None, None
    half = Z * se / (estimate * abs(math.log(estimate)))
    return estimate ** math.exp(half), estimate ** math.exp(-half)


def cif_estimates(time, code, horizons):
    """Per outcome: estimate, standard error and 95% interval at each horizon and at the end
    of follow-up, with the number still at risk just before the horizon."""
    t = np.asarray(time, float)
    ut, at_risk, d1, d2 = risk_table(t, code)
    _, f1, f2 = incidence_curves(at_risk, d1, d2)
    points = [(str(h), float(h)) for h in horizons] + [("end", float(ut[-1]))]
    out = {}
    for label, target in OUTCOMES:
        f = f1 if target == 1 else f2
        out[label] = {}
        for name, h in points:
            row = int(np.searchsorted(ut, h, side="right")) - 1
            estimate = float(f[row]) if row >= 0 else 0.0
            se = math.sqrt(cif_variance(at_risk, d1, d2, target, row)) if row >= 0 else 0.0
            lower, upper = loglog_interval(estimate, se)
            out[label][name] = {"estimate": estimate, "se": se, "lower": lower, "upper": upper,
                                "at_risk_before": int((t >= h).sum())}
            if name == "end":
                out[label][name]["days"] = h
    return out


def _weighted_curves(weights, code, starts):
    """Both incidence curves for each row of `weights` (addresses sorted by exit time)."""
    at_risk = np.add.reduceat(weights, starts, axis=1)[:, ::-1].cumsum(axis=1)[:, ::-1]
    d1 = np.add.reduceat(weights * (code == 1), starts, axis=1)
    d2 = np.add.reduceat(weights * (code == 2), starts, axis=1)
    _, f1, f2 = incidence_curves(at_risk, d1, d2)
    return f1, f2


def _resamples(rng, n, reps):
    """Multinomial counts over `n` sampling units for `reps` bootstrap samples, in chunks."""
    p = np.full(n, 1.0 / n)
    for done in range(0, reps, BOOT_CHUNK):
        yield rng.multinomial(n, p, size=min(BOOT_CHUNK, reps - done)).astype(float)


def bootstrap_cif(time, code, horizons, seed, reps=BOOT_REPS, clusters=None):
    """Nonparametric bootstrap: SE and percentile interval per horizon. Addresses are
    resampled singly, or as whole `clusters` (one label per address) when given."""
    t = np.asarray(time, float)
    order = np.argsort(t, kind="stable")
    t, c = t[order], np.asarray(code, int)[order]
    ut, starts = np.unique(t, return_index=True)
    points = [(str(h), float(h)) for h in horizons] + [("end", float(ut[-1]))]
    rows = [int(np.searchsorted(ut, h, side="right")) - 1 for _, h in points]
    draws = {1: [], 2: []}
    rng = np.random.default_rng(seed)
    member = (None if clusters is None
              else np.unique(np.asarray(clusters)[order], return_inverse=True)[1])
    for counts in _resamples(rng, len(t) if member is None else int(member.max()) + 1, reps):
        f1, f2 = _weighted_curves(counts if member is None else counts[:, member], c, starts)
        for target, f in ((1, f1), (2, f2)):
            draws[target].append(np.stack(
                [f[:, r] if r >= 0 else np.zeros(len(f)) for r in rows], axis=1))
    out = {}
    for label, target in OUTCOMES:
        sample = np.concatenate(draws[target])
        lower, upper = np.percentile(sample, [2.5, 97.5], axis=0)
        out[label] = {name: {"mean": float(sample[:, i].mean()),
                             "se": float(sample[:, i].std(ddof=1)),
                             "lower": float(lower[i]), "upper": float(upper[i])}
                      for i, (name, _) in enumerate(points)}
    return out


def lifelines_cif(time, code, horizons):
    """The same quantities from lifelines' AalenJohansenFitter, durations offset by one
    second (see LIFELINES_SHIFT); `unshifted_estimate` shows what the raw call returns."""
    import lifelines
    if lifelines.__version__ != LIFELINES_VERSION:
        raise SystemExit(f"lifelines {LIFELINES_VERSION} required, found {lifelines.__version__}")
    t = np.asarray(time, float)
    c = np.asarray(code, int)
    points = [(str(h), float(h)) for h in horizons] + [("end", float(t.max()))]
    out = {}
    for label, target in OUTCOMES:
        # the seed only matters if lifelines jitters, which it does for mixed-type ties
        fit = lifelines.AalenJohansenFitter(seed=0).fit(
            t + LIFELINES_SHIFT, c, event_of_interest=target)
        raw = lifelines.AalenJohansenFitter(seed=0, calculate_variance=False).fit(
            t, c, event_of_interest=target)
        index = fit.cumulative_density_.index.values
        raw_index = raw.cumulative_density_.index.values
        bounds = fit.confidence_interval_
        out[label] = {}
        for name, h in points:
            row = int(np.searchsorted(index, h + LIFELINES_SHIFT, side="right")) - 1
            raw_row = int(np.searchsorted(raw_index, h, side="right")) - 1
            lower, upper = sorted(float(v) for v in bounds.iloc[row])
            out[label][name] = {
                "estimate": float(fit.cumulative_density_.iloc[row, 0]),
                "se": math.sqrt(max(float(fit.variance_.iloc[row]), 0.0)),
                "lower": lower if math.isfinite(lower) else None,
                "upper": upper if math.isfinite(upper) else None,
                "unshifted_estimate": float(raw.cumulative_density_.iloc[raw_row, 0])}
    return out


def at(ts, vals, x):
    if len(ts) == 0:
        return float("nan")
    i = int(np.searchsorted(ts, x, side="right")) - 1
    return float(vals[i]) if i >= 0 else 0.0


def median_from_surv(ts, surv):
    """First time survival drops to 0.5; None when the curve never gets there."""
    below = np.flatnonzero(surv <= 0.5)
    return float(ts[below[0]]) if len(below) else None


def analyse(name, ev, snapshot):
    coh = build_cohort(ev, snapshot)
    n = len(coh)
    res = {"chain": name, "n_addresses": int(n),
           "n_released": int((coh.code == 1).sum()),
           "n_destroyed": int((coh.code == 2).sum()),
           "n_censored": int((coh.code == 0).sum()),
           "snapshot": int(snapshot),
           "median_followup_days": float(coh.time.median()),
           "median_potential_followup_days": float(((snapshot - coh.entry_ts) / DAY).median())}
    estimates = cif_estimates(coh.time, coh.code, HORIZONS)
    for lab, target in OUTCOMES:
        kt, ks = km(coh.time, coh.code, target)
        res[lab] = {
            "km_median_days": median_from_surv(kt, ks),
            "km_min_survival": float(ks[-1]) if len(ks) else 1.0,
            "cif_final": estimates[lab]["end"]["estimate"],
            "cif_by_horizon": {str(h): estimates[lab][str(h)]["estimate"] for h in HORIZONS},
            "cif_ci": estimates[lab],
            "km_cuminc_by_horizon": {str(h): 1.0 - at(kt, ks, h) for h in HORIZONS},
            "naive_median_days_completed_only":
                float(coh.loc[coh.code == target, "time"].median())
                if (coh.code == target).any() else None,
        }
    return res, coh


# ---------------------------------------------------------------------------- cohorts

def support(sub, snapshot, horizon):
    """'full' when every address entered at least `horizon` days before the snapshot, so the
    estimate is an observed proportion; 'partial' when at least SUPPORT_SHARE did and
    MIN_AT_RISK addresses are still at risk just before it; otherwise None (not reported)."""
    entered = float(((snapshot - sub.entry_ts) / DAY >= horizon).mean())
    at_risk = int((sub.time >= horizon).sum())
    if entered == 1.0:
        status = "full"
    elif entered >= SUPPORT_SHARE and at_risk >= MIN_AT_RISK:
        status = "partial"
    else:
        status = None
    return status, entered


def _counts(sub):
    n = len(sub)
    out = {"n": int(n)}
    for key, value in (("released", 1), ("destroyed", 2), ("censored", 0)):
        k = int((sub.code == value).sum())
        out[f"n_{key}"] = k
        out[f"share_{key}"] = k / n if n else None
    return out


def block_bootstrap(sub, horizons, seed, analytic):
    """Per outcome and horizon: percentile interval when whole first-freeze blocks are
    resampled, the number of blocks, and its SE over the address-level (analytic) SE."""
    boot = bootstrap_cif(sub.time, sub.code, horizons, seed, clusters=sub.entry_ts)
    blocks = int(sub.entry_ts.nunique())
    out = {}
    for lab, target in OUTCOMES:
        out[lab] = {}
        for h in horizons:
            cell, se = boot[lab][str(h)], analytic[lab][str(h)]["se"]
            carrying = sub[(sub.code == target) & (sub.time <= h)].entry_ts.nunique()
            out[lab][str(h)] = {**cell, "clusters": blocks, "clusters_with_outcome": int(carrying),
                                "se_ratio": cell["se"] / se if se > 0 else None}
    return out


def exact_binomial(events, n):
    """Clopper-Pearson 95% interval (2.5% in each tail) for an observed proportion; it
    exists where the log(-log) interval does not, in cells with no event or only events."""
    lower = 0.0 if events == 0 else float(beta.ppf(0.025, events, n - events + 1))
    upper = 1.0 if events == n else float(beta.ppf(0.975, events + 1, n - events))
    return {"events": int(events), "n": int(n), "lower": lower, "upper": upper,
            "zero_events": events == 0}


def with_exact(cells, sub, horizon):
    """Add the exact binomial interval to each outcome's cell, for a population in which
    nothing is censored before `horizon` (the estimate is then events over addresses)."""
    out = {}
    for lab, target in OUTCOMES:
        events = int(((sub.code == target) & (sub.time <= horizon)).sum())
        out[lab] = {**cells[lab], "exact_binomial": exact_binomial(events, len(sub))}
    return out


def cohort_table(coh, snapshot, seed):
    """One row per calendar year of first freeze."""
    rows = []
    for year, sub in coh.groupby("cohort_year"):
        potential = (snapshot - sub.entry_ts) / DAY
        row = {"cohort_year": int(year), **_counts(sub),
               "share_of_chain": len(sub) / len(coh),
               "median_followup_days": float(sub.time.median()),
               "median_potential_followup_days": float(potential.median()),
               "min_potential_followup_days": float(potential.min()),
               "estimated": len(sub) >= MIN_COHORT_N, "horizons": {}}
        if row["estimated"]:
            estimates = cif_estimates(sub.time, sub.code, CI_HORIZONS)
            blocks = block_bootstrap(sub, CI_HORIZONS, [seed, int(year)], estimates)
            for h in CI_HORIZONS:
                status, entered = support(sub, snapshot, h)
                if status:
                    cells = {lab: {**estimates[lab][str(h)], "block_bootstrap": blocks[lab][str(h)]}
                             for lab, _ in OUTCOMES}
                    row["horizons"][str(h)] = {
                        "support": status, "share_entered_before": entered,
                        **(with_exact(cells, sub, h) if status == "full" else cells)}
        rows.append(row)
    return rows


def block_level_test(years, cells):
    """Equality across fully supported cohorts with block-bootstrap variances.

    A block belongs to one freeze year, so cohorts share no block and the covariance is
    diagonal. The statistic is not computed where too few blocks, or too few blocks
    carrying the outcome, would make that variance or the chi-square reference unreliable.
    """
    boots = [c["block_bootstrap"] for c in cells]
    out = {"cohorts": years, "clusters": [b["clusters"] for b in boots],
           "clusters_with_outcome": [b["clusters_with_outcome"] for b in boots],
           "variance": "block bootstrap; diagonal because cohorts share no block",
           "reference": "chi-square", "computed": False, "reason": None,
           "wald_chi2": None, "df": None, "p_value": None}
    if len(cells) < 2:
        out["reason"] = "fewer than two fully supported cohorts"
    elif min(out["clusters"]) < MIN_BLOCKS:
        out["reason"] = f"a cohort has fewer than {MIN_BLOCKS} first-freeze blocks"
    elif min(out["clusters_with_outcome"]) < MIN_OUTCOME_BLOCKS:
        out["reason"] = (f"a cohort has fewer than {MIN_OUTCOME_BLOCKS} first-freeze blocks "
                         "carrying the outcome by the horizon")
    else:
        est = np.array([c["estimate"] for c in cells])
        var = np.array([b["se"] ** 2 for b in boots])
        mean = float(np.sum(est / var) / np.sum(1 / var))
        out["wald_chi2"] = float(np.sum((est - mean) ** 2 / var))
        out["df"] = len(est) - 1
        out["p_value"] = float(chi2.sf(out["wald_chi2"], out["df"]))
        out["computed"] = True
    return out


def heterogeneity(rows):
    """Wald test that cohort-specific incidence is equal across cohorts, per horizon: the
    address-level test over every supported cohort, and a block-level one over the fully
    supported cohorts only."""
    out = []
    for h in CI_HORIZONS:
        held = [r for r in rows if str(h) in r["horizons"]]
        for lab, _ in OUTCOMES:
            est = np.array([r["horizons"][str(h)][lab]["estimate"] for r in held])
            var = np.array([r["horizons"][str(h)][lab]["se"] ** 2 for r in held])
            item = {"horizon": h, "outcome": lab,
                    "cohorts": [r["cohort_year"] for r in held],
                    "min": float(est.min()) if len(est) else None,
                    "max": float(est.max()) if len(est) else None,
                    "wald_chi2": None, "df": None, "p_value": None}
            if len(est) > 1 and (var > 0).all():
                mean = float(np.sum(est / var) / np.sum(1 / var))
                item["wald_chi2"] = float(np.sum((est - mean) ** 2 / var))
                item["df"] = len(est) - 1
                item["p_value"] = float(chi2.sf(item["wald_chi2"], item["df"]))
            partial = [r["cohort_year"] for r in held if r["horizons"][str(h)]["support"] == "partial"]
            full = [r for r in held if r["horizons"][str(h)]["support"] == "full"]
            item["includes_partial_support"] = bool(partial)
            item["partial_support_cohorts"] = partial
            item["block_level"] = block_level_test(
                [r["cohort_year"] for r in full], [r["horizons"][str(h)][lab] for r in full])
            out.append(item)
    return out


def _difference(a, b):
    """Two independent estimates: difference, its SE and a two-sided normal p-value."""
    diff = a["estimate"] - b["estimate"]
    se = math.hypot(a["se"], b["se"])
    # erfc keeps the tail; 1 - cdf(|z|) cancels to exactly zero for large |z|
    p = math.erfc(abs(diff) / se / math.sqrt(2)) if se > 0 else None
    return {"difference": diff, "se": se, "p_value": p}


def censoring_check(coh, snapshot, pooled, seed):
    """What the pooled one-year estimate leans on.

    Censoring time is fixed by the entry date, so censoring is independent of the outcome
    only if addresses frozen recently behave like those frozen earlier. Compared here: the
    two groups' early incidence, and the pooled estimate against the proportion observed
    among addresses that entered at least a year before the snapshot.
    """
    early = (snapshot - coh.entry_ts) / DAY >= STANDARD_HORIZON
    old, recent = coh[early], coh[~early]
    out = {"horizon": STANDARD_HORIZON,
           "entered_at_least_one_year_before": {**_counts(old), "share_of_chain": len(old) / len(coh)},
           "entered_within_last_year": {**_counts(recent), "share_of_chain": len(recent) / len(coh)},
           "one_year": {}, "early_incidence": []}
    if len(old):
        observed = cif_estimates(old.time, old.code, [STANDARD_HORIZON])
        blocks = block_bootstrap(old, [STANDARD_HORIZON], [seed, 0], observed)
        cells = with_exact({lab: {**observed[lab][str(STANDARD_HORIZON)],
                                  "block_bootstrap": blocks[lab][str(STANDARD_HORIZON)]}
                            for lab, _ in OUTCOMES}, old, STANDARD_HORIZON)
        for lab, _ in OUTCOMES:
            fixed = cells[lab]
            out["one_year"][lab] = {
                "pooled": pooled[lab]["cif_ci"][str(STANDARD_HORIZON)]["estimate"],
                "observed_among_entered_one_year_before": fixed,
                "pooled_minus_observed": pooled[lab]["cif_ci"][str(STANDARD_HORIZON)]["estimate"]
                                         - fixed["estimate"]}
    if len(old) and len(recent):
        horizons = [h for h in CI_HORIZONS if h < STANDARD_HORIZON]
        a, b = (cif_estimates(g.time, g.code, horizons) for g in (recent, old))
        for h in horizons:
            status, entered = support(recent, snapshot, h)
            if not status:
                continue
            for lab, _ in OUTCOMES:
                out["early_incidence"].append({
                    "horizon": h, "outcome": lab, "recent_support": status,
                    "recent_share_entered_before": entered,
                    "entered_within_last_year": a[lab][str(h)],
                    "entered_at_least_one_year_before": b[lab][str(h)],
                    **_difference(a[lab][str(h)], b[lab][str(h)])})
    return out


# ---------------------------------------------------------------------- decomposition

def load_balances(chain):
    """Balance when the first freeze executed, where the transfer history resolves it exactly."""
    d = pd.read_csv(ROOT / BALANCE_FILE[chain],
                    usecols=["address", "exec_ts", "bal_class", "remaining_at_exec"])
    d = d[d.bal_class == "exact"]
    return d.rename(columns={"exec_ts": "entry_ts", "remaining_at_exec": "balance_at_freeze"})[
        ["address", "entry_ts", "balance_at_freeze"]]


def add_strata(coh, balances):
    coh = coh.merge(balances.drop_duplicates(["address", "entry_ts"]),
                    on=["address", "entry_ts"], how="left")
    bins = np.digitize(coh.balance_at_freeze.fillna(0.0), BALANCE_EDGES, right=True)
    coh["balance_bin"] = np.where(coh.balance_at_freeze.notna(),
                                  np.array(BALANCE_LABELS)[bins], NO_BALANCE)
    coh["cohort_group"] = np.where(coh.cohort_year <= EARLY_GROUP, f"<={EARLY_GROUP}",
                                   coh.cohort_year.astype(str))
    return coh


def stratum_table(coh, column, snapshot, order):
    """First-outcome shares and one-year incidence within each stratum of one chain.

    `one_year` is the Aalen-Johansen estimate over the whole stratum, with the cohort
    support status; `observed_one_year` uses only addresses that entered at least a year
    before the snapshot, for which the one-year outcome is observed without censoring.
    """
    rows = []
    for name in order:
        sub = coh[coh[column] == name]
        if not len(sub):
            continue
        row = {"stratum": name, **_counts(sub), "share_of_chain": len(sub) / len(coh),
               "one_year": None}
        status, entered = support(sub, snapshot, STANDARD_HORIZON)
        at_risk = int((sub.time >= STANDARD_HORIZON).sum())
        if len(sub) >= MIN_COHORT_N and (status == "full" or at_risk >= MIN_AT_RISK):
            est = cif_estimates(sub.time, sub.code, [STANDARD_HORIZON])
            row["one_year"] = {"support": status, "share_entered_before": entered,
                               **{lab: est[lab][str(STANDARD_HORIZON)] for lab, _ in OUTCOMES}}
        seen = sub[(snapshot - sub.entry_ts) / DAY >= STANDARD_HORIZON]
        row["observed_one_year"] = {"n": int(len(seen))}
        if len(seen) >= MIN_COHORT_N:
            est = cif_estimates(seen.time, seen.code, [STANDARD_HORIZON])
            row["observed_one_year"].update(with_exact(
                {lab: est[lab][str(STANDARD_HORIZON)] for lab, _ in OUTCOMES}, seen, STANDARD_HORIZON))
        rows.append(row)
    return rows


def balance_coverage(coh):
    """Share of addresses with an exact balance, by first outcome: the balance tables
    describe only those addresses, so coverage that depends on the outcome matters."""
    held = coh.balance_bin != NO_BALANCE
    out = {"n": int(len(coh)), "n_exact_balance": int(held.sum()), "by_first_outcome": {}}
    for key, value in (("released", 1), ("destroyed", 2), ("censored", 0)):
        of = coh.code == value
        out["by_first_outcome"][key] = {"n": int(of.sum()), "n_exact_balance": int((of & held).sum())}
    return out


class _Arm:
    """One chain's addresses sorted by exit time, with the members of each stratum."""

    def __init__(self, coh, column, strata):
        coh = coh.sort_values("time", kind="stable")
        self.n = len(coh)
        self.code = coh.code.to_numpy()
        ut, self.starts = np.unique(coh.time.to_numpy(), return_index=True)
        self.row = int(np.searchsorted(ut, STANDARD_HORIZON, side="right")) - 1
        self.stratum = pd.Categorical(coh[column], categories=strata).codes
        self.members = [np.flatnonzero(self.stratum == i) for i in range(len(strata))]
        self.block = np.unique(coh.entry_ts.to_numpy(), return_inverse=True)[1]

    def mix(self, counts):
        return np.stack([counts[:, m].sum(axis=1) for m in self.members], axis=1) / self.n

    def incidence(self, weights):
        f1, f2 = _weighted_curves(weights, self.code, self.starts)
        return np.stack([f[:, self.row] if self.row >= 0 else np.zeros(len(f))
                         for f in (f1, f2)], axis=1)


def _standardise(source, target, source_counts, target_counts):
    """Source incidence after reweighting source addresses to the target's stratum mix."""
    ratio = _ratio(target.mix(target_counts), source.mix(source_counts))
    return source.incidence(source_counts * ratio[:, source.stratum])


def standardisation(eth, tron, column, strata, seed, labels=("release", "destruction"),
                    reps=BOOT_REPS, shared=None):
    """Each chain's one-year incidence under the other chain's stratum mix.

    `composition_share_*` is the part of the pooled Ethereum-minus-Tron gap that disappears
    when one chain is given the other's mix; the two directions need not agree. `shared`
    holds bounds already drawn elsewhere for a quantity of the same population
    ({quantity: {outcome: bounds}}); they replace this function's own draw, so that one
    estimand never carries two bootstrap intervals.
    """
    strata = [s for s in strata if (eth[column] == s).any() or (tron[column] == s).any()]
    arms = {"Ethereum": _Arm(eth, column, strata), "Tron": _Arm(tron, column, strata)}
    mix = {c: a.mix(np.ones((1, a.n)))[0] for c, a in arms.items()}
    out = {"strata": strata, "horizon": STANDARD_HORIZON,
           "mix": {c: dict(zip(strata, map(float, m))) for c, m in mix.items()},
           "n": {c: a.n for c, a in arms.items()},
           # target-mix weight sitting in strata where the reweighted chain has no address
           "unsupported_target_share": {
               "ethereum_at_tron_mix": float(mix["Tron"][mix["Ethereum"] == 0].sum()),
               "tron_at_ethereum_mix": float(mix["Ethereum"][mix["Tron"] == 0].sum())},
           "effective_sample_size": {}, "outcomes": {},
           "bootstrap": {"replicates": reps, "seed": seed}}
    for key, source, target in (("ethereum_at_tron_mix", "Ethereum", "Tron"),
                                ("tron_at_ethereum_mix", "Tron", "Ethereum")):
        w = _ratio(mix[target], mix[source])[arms[source].stratum]
        out["effective_sample_size"][key] = float(w.sum() ** 2 / (w ** 2).sum()) if w.any() else 0.0

    def quantities(eth_counts, tron_counts):
        e, t = arms["Ethereum"], arms["Tron"]
        fe, ft = e.incidence(eth_counts), t.incidence(tron_counts)
        fet = _standardise(e, t, eth_counts, tron_counts)
        fte = _standardise(t, e, tron_counts, eth_counts)
        gap = fe - ft
        return {"ethereum": fe, "tron": ft, "gap": gap, "ethereum_at_tron_mix": fet,
                "tron_at_ethereum_mix": fte,
                "composition_share_ethereum_reweighted": _ratio(fe - fet, np.abs(gap)) * np.sign(gap),
                "composition_share_tron_reweighted": _ratio(fte - ft, np.abs(gap)) * np.sign(gap)}

    point = quantities(np.ones((1, arms["Ethereum"].n)), np.ones((1, arms["Tron"].n)))
    rng = np.random.default_rng(seed)
    draws = [quantities(e, t) for e, t in zip(_resamples(rng, arms["Ethereum"].n, reps),
                                              _resamples(rng, arms["Tron"].n, reps))]
    block_seed = [seed, 1]
    block_rng = np.random.default_rng(block_seed)
    blocks = {c: int(a.block.max()) + 1 for c, a in arms.items()}
    block_draws = [quantities(e[:, arms["Ethereum"].block], t[:, arms["Tron"].block])
                   for e, t in zip(_resamples(block_rng, blocks["Ethereum"], reps),
                                   _resamples(block_rng, blocks["Tron"], reps))]
    out["block_bootstrap"] = {"replicates": reps, "seed": block_seed, "clusters": blocks}
    for i, (lab, _) in enumerate(OUTCOMES):
        if lab not in labels:
            continue
        out["outcomes"][lab] = {}
        for key in point:
            sample = np.concatenate([d[key][:, i] for d in draws])
            lower, upper = np.percentile(sample, [2.5, 97.5])
            by_block = np.percentile(np.concatenate([d[key][:, i] for d in block_draws]),
                                     [2.5, 97.5])
            out["outcomes"][lab][key] = {"estimate": float(point[key][0, i]),
                                         "bootstrap_lower": float(lower),
                                         "bootstrap_upper": float(upper),
                                         "block_bootstrap_lower": float(by_block[0]),
                                         "block_bootstrap_upper": float(by_block[1])}
    for key, by_outcome in (shared or {}).items():
        for lab, bounds in by_outcome.items():
            if lab in out["outcomes"]:
                out["outcomes"][lab][key].update(bounds)
    return out


class _Observed:
    """One chain's fully observed addresses: stratum members, outcome times, block labels."""

    def __init__(self, seen, column, strata):
        stratum = pd.Categorical(seen[column], categories=strata).codes
        self.members = [np.flatnonzero(stratum == i) for i in range(len(strata))]
        self.n = len(seen)
        self.code, self.time = seen.code.to_numpy(), seen.time.to_numpy()
        self.block = np.unique(seen.entry_ts.to_numpy(), return_inverse=True)[1]

    def rates(self, weights, target):
        """Stratum sizes, shares and one-year rates for each row of address weights."""
        hit = (self.code == target) & (self.time <= STANDARD_HORIZON)
        size = np.stack([weights[:, m].sum(axis=1) for m in self.members], axis=1)
        events = np.stack([(weights[:, m] * hit[m]).sum(axis=1) for m in self.members], axis=1)
        return size, size / size.sum(axis=1, keepdims=True), _ratio(events, size)


def _split_intervals(arms, target, seed, by_block, reps=BOOT_REPS):
    """Bootstrap SE and percentile interval of each part of the two-part split, resampling
    addresses or whole first-freeze blocks within each chain."""
    e, t = arms["Ethereum"], arms["Tron"]
    units = [int(a.block.max()) + 1 if by_block else a.n for a in (e, t)]
    rng = np.random.default_rng(seed)
    draws, empty = {}, 0
    for ce, ct in zip(_resamples(rng, units[0], reps), _resamples(rng, units[1], reps)):
        if by_block:
            ce, ct = ce[:, e.block], ct[:, t.block]
        (ne, we, pe), (nt, wt, pt) = e.rates(ce, target), t.rates(ct, target)
        empty += int(((ne == 0).any(axis=1) | (nt == 0).any(axis=1)).sum())
        composition = ((we - wt) * (pe + pt) / 2).sum(axis=1)
        within = ((pe - pt) * (we + wt) / 2).sum(axis=1)
        gap = composition + within
        for key, values in (("gap", gap), ("composition", composition), ("within_stratum", within),
                            ("composition_share", _ratio(composition, np.abs(gap)) * np.sign(gap))):
            draws.setdefault(key, []).append(values)
    out = {"replicates": reps, "seed": seed, "replicates_with_an_empty_stratum": empty}
    if by_block:
        out["clusters"] = {"Ethereum": units[0], "Tron": units[1]}
    for key, values in draws.items():
        sample = np.concatenate(values)
        lower, upper = np.percentile(sample, [2.5, 97.5])
        out[key] = {"se": float(sample.std(ddof=1)), "lower": float(lower), "upper": float(upper)}
    return out


def kitagawa(eth, tron, column, strata, snapshots, seed, labels=("release", "destruction")):
    """Exact two-part split of the observed one-year gap among addresses that entered at
    least a year before their chain's snapshot (no censoring before the horizon)."""
    cells = {}
    for chain, coh in (("Ethereum", eth), ("Tron", tron)):
        seen = coh[(snapshots[chain] - coh.entry_ts) / DAY >= STANDARD_HORIZON]
        cells[chain] = {"n": len(seen), "seen": seen,
                        "by": {s: seen[seen[column] == s] for s in strata}}
    strata = [s for s in strata if any(len(cells[c]["by"][s]) for c in cells)]
    if not all(len(cells[c]["by"][s]) for c in cells for s in strata):
        return {"strata": strata, "defined": False,
                "reason": "a stratum is empty on one chain, so its rate is undefined there"}
    out = {"strata": strata, "defined": True, "horizon": STANDARD_HORIZON,
           "n": {c: int(cells[c]["n"]) for c in cells}, "outcomes": {}}
    w = {c: np.array([len(cells[c]["by"][s]) / cells[c]["n"] for s in strata]) for c in cells}
    arms = {c: _Observed(cells[c]["seen"], column, strata) for c in cells}
    for lab, target in OUTCOMES:
        if lab not in labels:
            continue
        p = {c: np.array([float(((cells[c]["by"][s].code == target)
                                 & (cells[c]["by"][s].time <= STANDARD_HORIZON)).mean())
                          for s in strata]) for c in cells}
        totals = {c: float(w[c] @ p[c]) for c in cells}
        composition = float((w["Ethereum"] - w["Tron"]) @ (p["Ethereum"] + p["Tron"]) / 2)
        rates = float((p["Ethereum"] - p["Tron"]) @ (w["Ethereum"] + w["Tron"]) / 2)
        gap = totals["Ethereum"] - totals["Tron"]
        out["outcomes"][lab] = {
            "ethereum": totals["Ethereum"], "tron": totals["Tron"], "gap": gap,
            "composition": composition, "within_stratum": rates,
            "composition_share": composition / gap if gap else None,
            "by_stratum": [{"stratum": s, "ethereum_share": float(w["Ethereum"][i]),
                            "tron_share": float(w["Tron"][i]),
                            "ethereum_incidence": float(p["Ethereum"][i]),
                            "tron_incidence": float(p["Tron"][i]),
                            "ethereum_n": len(cells["Ethereum"]["by"][s]),
                            "tron_n": len(cells["Tron"]["by"][s]),
                            "composition_contribution": float(
                                (w["Ethereum"][i] - w["Tron"][i]) * (p["Ethereum"][i] + p["Tron"][i]) / 2),
                            "within_stratum_contribution": float(
                                (p["Ethereum"][i] - p["Tron"][i]) * (w["Ethereum"][i] + w["Tron"][i]) / 2)}
                           for i, s in enumerate(strata)],
            "bootstrap": {"address": _split_intervals(arms, target, [seed, target, 0], False),
                          "block": _split_intervals(arms, target, [seed, target, 1], True)}}
    return out


def load_sizes(chain):
    """Delivered frozen balance, exactness and size class of each address's first freeze."""
    d = pd.read_csv(ROOT / SIZE_FILE[chain],
                    usecols=["address", "first_freeze", "exec_ts", "exactness", "size_class",
                             "frozen_balance_raw"])
    return d[d.first_freeze == 1].rename(columns={"exec_ts": "entry_ts"}).drop(columns="first_freeze")


def delivered_size_classes():
    with open(ROOT / SIZE_ARTEFACT) as f:
        return json.load(f)["size_classes"]


def size_index(usdt):
    """Position of a balance among the five delivered classes (zero first)."""
    usdt = np.asarray(usdt, float)
    return np.where(usdt == 0, 0, 1 + np.digitize(usdt, SIZE_EDGES))


def add_sizes(coh, sizes, chain, labels):
    """Attach the delivered size class; an address without an exact one gets NO_SIZE."""
    coh = coh.merge(sizes, on=["address", "entry_ts"], how="left", validate="one_to_one")
    if coh.exactness.isna().any():
        raise SystemExit(f"{SIZE_FILE[chain]} lacks {int(coh.exactness.isna().sum())} "
                         "first-freeze addresses")
    exact = ((coh.exactness == SIZE_EXACT[chain]) & coh.size_class.notna()).to_numpy()
    # SIZE_EDGES serves only the legacy comparison; it must reproduce the delivered classes
    rebuilt = np.array(labels)[size_index(coh.frozen_balance_raw[exact] / 1e6)]
    if (rebuilt != coh.size_class[exact].to_numpy()).any():
        raise SystemExit(f"{SIZE_FILE[chain]}: size classes do not follow SIZE_EDGES")
    coh["size_class"] = np.where(exact, coh.size_class, NO_SIZE)
    return coh


def size_coverage(coh):
    """Who has an exact size class, by exactness class and by first outcome, so the effect
    of leaving the others out can be judged."""
    held = coh.size_class != NO_SIZE
    out = {"n": int(len(coh)), "n_exact_class": int(held.sum()),
           "by_exactness": {name: _counts(sub) for name, sub in coh.groupby("exactness")},
           "by_first_outcome": {}}
    for key, value in (("released", 1), ("destroyed", 2), ("censored", 0)):
        of = coh.code == value
        out["by_first_outcome"][key] = {"n": int(of.sum()), "n_exact_class": int((of & held).sum())}
    return out


def _cell(sub, seed):
    """One-year estimate with address-level and first-freeze-block intervals, per outcome."""
    est = cif_estimates(sub.time, sub.code, [STANDARD_HORIZON])
    blocks = block_bootstrap(sub, [STANDARD_HORIZON], seed, est)
    return {lab: {**est[lab][str(STANDARD_HORIZON)],
                  "block_bootstrap": blocks[lab][str(STANDARD_HORIZON)]} for lab, _ in OUTCOMES}


def size_tables(coh, snapshot, labels, seed, shared):
    """Per delivered size class, then the exact classes together, then the addresses without
    one: outcomes observed within a year among addresses frozen at least a year before the
    snapshot, and the Aalen-Johansen one-year incidence over all addresses. Cells follow the
    cohort rule: estimates need MIN_COHORT_N addresses, and incidence needs support.

    Where a row is the whole chain, or all of its full-year addresses, the cells already
    computed for that population (`shared`) are reused instead of drawing again.
    """
    parts = [(lab, coh[coh.size_class == lab]) for lab in labels]
    parts += [(ALL_SIZES, coh[coh.size_class != NO_SIZE]), (NO_SIZE, coh[coh.size_class == NO_SIZE])]
    full_year = int(((snapshot - coh.entry_ts) / DAY >= STANDARD_HORIZON).sum())
    observed, incidence = [], []
    for i, (label, sub) in enumerate(parts):
        seen = sub[(snapshot - sub.entry_ts) / DAY >= STANDARD_HORIZON]
        by_year = seen.time <= STANDARD_HORIZON
        released = int(((seen.code == 1) & by_year).sum())
        destroyed = int(((seen.code == 2) & by_year).sum())
        row = {"size_class": label, "n": int(len(seen)), "n_released": released,
               "n_destroyed": destroyed, "n_neither": int(len(seen)) - released - destroyed,
               "blocks": int(seen.entry_ts.nunique()), "release": None, "destruction": None}
        if len(seen) >= MIN_COHORT_N:
            row.update(shared["full_year"] if shared["full_year"] and len(seen) == full_year
                       else with_exact(_cell(seen, [seed, 1000 + i]), seen, STANDARD_HORIZON))
        observed.append(row)
        status, entered = support(sub, snapshot, STANDARD_HORIZON) if len(sub) else (None, None)
        row = {"size_class": label, **_counts(sub), "share_of_chain": len(sub) / len(coh),
               "support": status, "share_entered_before": entered,
               "at_risk_before": int((sub.time >= STANDARD_HORIZON).sum()),
               "release": None, "destruction": None}
        if status and len(sub) >= MIN_COHORT_N:
            row.update(shared["pooled"] if len(sub) == len(coh) else _cell(sub, [seed, 2000 + i]))
        incidence.append(row)
    return observed, incidence


def joint_cells(seen, groups, labels):
    """Within each freeze-year group, the first rung of SIZE_LADDER whose cells all hold
    MIN_JOINT_CELL full-year addresses on both chains; None when even the last rung fails."""
    chosen = []
    for group in groups:
        held = {c: f[f.cohort_group == group].size_class.value_counts() for c, f in seen.items()}
        if not any(len(counts) for counts in held.values()):
            continue
        for level, rung in enumerate(SIZE_LADDER):
            cells = [{"label": (ALL_SIZES if len(part) == len(labels)
                                else "+".join(labels[i] for i in part)),
                      "size_classes": [labels[i] for i in part],
                      **{f"{c.lower()}_n": int(sum(held[c].get(labels[i], 0) for i in part))
                         for c in seen}} for part in rung]
            if all(min(cell["ethereum_n"], cell["tron_n"]) >= MIN_JOINT_CELL for cell in cells):
                break
        else:
            level = None
        chosen.append({"group": group, "ladder_rung": level, "cells": cells})
    return chosen


def legacy_size_changes(coh, labels):
    """Delivered size class against the class of the earlier truncated-history balance."""
    held = coh[coh.balance_at_freeze.notna() & (coh.size_class != NO_SIZE)]
    valid = held[held.balance_at_freeze >= 0]
    legacy = np.array(labels)[size_index(valid.balance_at_freeze)]
    moved = legacy != valid.size_class.to_numpy()
    transitions = Counter(zip(legacy[moved], valid.size_class[moved]))
    return {"n": int(len(coh)), "with_legacy_balance": int(coh.balance_at_freeze.notna().sum()),
            "compared": int(len(valid)), "legacy_balance_negative": int(len(held) - len(valid)),
            "same_class": int((~moved).sum()), "changed_class": int(moved.sum()),
            "transitions": [{"legacy": a, "delivered": b, "n": int(n)}
                            for (a, b), n in sorted(transitions.items(),
                                                    key=lambda kv: (labels.index(kv[0][0]),
                                                                    labels.index(kv[0][1])))]}


def size_analysis(eth, tron, groups, snapshots, shared):
    """Outcomes and the destruction gap by delivered balance-at-freeze size class.

    The rules are assembled before any outcome is touched: classes exactly as delivered,
    Ethereum complete, Tron restricted to addresses with an exact class.
    """
    delivered = delivered_size_classes()
    labels = [c["label"] for c in delivered["classes"]]
    if len(labels) != len(SIZE_EDGES) + 2:
        raise SystemExit(f"{SIZE_ARTEFACT}: expected {len(SIZE_EDGES) + 2} size classes")
    out = {"rules": {
        "source": {"artefact": SIZE_ARTEFACT, "files": SIZE_FILE,
                   "filter": "first_freeze == 1, joined on address and exec_ts"},
        "size_classes": delivered, "exact_class": SIZE_EXACT,
        "restriction": "an address enters a size class only with the exact class of its chain; "
                       "the others are reported as one row and enter no decomposition",
        "cell_rule": "as for cohorts: estimates need rules.min_cohort_n addresses, incidence "
                     "over all addresses needs full or partial support at 365 d",
        "joint_min_cell": MIN_JOINT_CELL,
        "joint_ladder": [[[labels[i] for i in part] for part in rung] for rung in SIZE_LADDER],
        "joint_rule": "within each freeze-year group the first ladder rung is used at which "
                      "every cell holds joint_min_cell addresses frozen at least a year before "
                      "the snapshot on both chains; if a group fails every rung the joint "
                      "decomposition is not supported"},
        "inputs": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                   for path in (SIZE_ARTEFACT, *SIZE_FILE.values())}}
    frames = {c: add_sizes(f, load_sizes(c), c, labels) for c, f in (("Ethereum", eth), ("Tron", tron))}
    out["coverage"] = {c: size_coverage(f) for c, f in frames.items()}
    out["legacy_class_comparison"] = {c: legacy_size_changes(f, labels) for c, f in frames.items()}
    out["observed_one_year"], out["aalen_johansen_one_year"] = {}, {}
    for chain, frame in frames.items():
        observed, incidence = size_tables(frame, snapshots[chain], labels, CLUSTER_SEED[chain],
                                          shared[chain])
        out["observed_one_year"][chain] = observed
        out["aalen_johansen_one_year"][chain] = incidence

    exact = {c: f[f.size_class != NO_SIZE] for c, f in frames.items()}
    seen = {c: f[(snapshots[c] - f.entry_ts) / DAY >= STANDARD_HORIZON] for c, f in exact.items()}
    chosen = joint_cells(seen, groups, labels)
    seed = CLUSTER_SEED["decomposition"]
    out["decompositions"] = {
        "population": "addresses with an exact size class frozen at least a year before the snapshot",
        "all_addresses_by_cohort": "decomposition.observed_one_year_by_cohort",
        "by_cohort": kitagawa(exact["Ethereum"], exact["Tron"], "cohort_group", groups, snapshots, seed + 2),
        "by_size": kitagawa(exact["Ethereum"], exact["Tron"], "size_class", labels, snapshots, seed + 3),
        "by_cohort_and_size": {"supported": all(g["ladder_rung"] is not None for g in chosen),
                               "groups": chosen}}
    if out["decompositions"]["by_cohort_and_size"]["supported"]:
        cell_of = {(g["group"], size): f"{g['group']} | {cell['label']}"
                   for g in chosen for cell in g["cells"] for size in cell["size_classes"]}
        joint = [f.assign(cohort_size=[cell_of.get(key) for key in zip(f.cohort_group, f.size_class)])
                 for f in exact.values()]
        out["decompositions"]["by_cohort_and_size"].update(kitagawa(
            *joint, "cohort_size", list(dict.fromkeys(cell_of.values())), snapshots, seed + 4))
    else:
        out["decompositions"]["by_cohort_and_size"]["reason"] = (
            "not supported: a freeze-year group has fewer than joint_min_cell addresses on "
            "one chain even with all size classes merged")
    return out


BOUNDS = ("bootstrap_lower", "bootstrap_upper", "block_bootstrap_lower", "block_bootstrap_upper")


def decomposition(cohorts, snapshots, shared):
    """Descriptive split of the Ethereum-Tron gap by freeze-year cohort and by balance."""
    eth, tron = (add_strata(cohorts[c], load_balances(c)) for c in ("Ethereum", "Tron"))
    years = sorted(set(eth.cohort_year) | set(tron.cohort_year))
    groups = [f"<={EARLY_GROUP}"] + [str(y) for y in years if y > EARLY_GROUP]
    balance = BALANCE_LABELS + [NO_BALANCE]
    resolved = [c[c.balance_bin != NO_BALANCE] for c in (eth, tron)]
    joint = [c.assign(cohort_balance=c.cohort_group + " | " + c.balance_bin) for c in resolved]
    cells = [f"{g} | {b}" for g in groups for b in BALANCE_LABELS]
    seed = BOOT_SEED["decomposition"]
    only = ("destruction",)     # balance coverage depends on release; see balance_coverage
    # pooled one-year incidence has its bootstrap draws in the per-chain results; reuse them
    pooled = {key: {lab: dict(zip(BOUNDS, (
        shared[chain]["pooled_bootstrap"][lab]["lower"], shared[chain]["pooled_bootstrap"][lab]["upper"],
        shared[chain]["pooled"][lab]["block_bootstrap"]["lower"],
        shared[chain]["pooled"][lab]["block_bootstrap"]["upper"]))) for lab, _ in OUTCOMES}
        for key, chain in (("ethereum", "Ethereum"), ("tron", "Tron"))}
    by_balance = standardisation(*resolved, "balance_bin", BALANCE_LABELS, seed + 1, only)
    # the joint legacy split has the same populations, hence the same marginals and gap
    legacy = {key: {lab: {k: o[key][k] for k in BOUNDS} for lab, o in by_balance["outcomes"].items()}
              for key in ("ethereum", "tron", "gap")}
    out = {
        "inputs": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                   for path in BALANCE_FILE.values()},
        "balance_definition": "remaining_at_exec of the first freeze where bal_class is exact",
        "balance_coverage": {"Ethereum": balance_coverage(eth), "Tron": balance_coverage(tron)},
        "by_cohort_group": {"Ethereum": stratum_table(eth, "cohort_group", snapshots["Ethereum"], groups),
                            "Tron": stratum_table(tron, "cohort_group", snapshots["Tron"], groups)},
        "by_balance": {"Ethereum": stratum_table(eth, "balance_bin", snapshots["Ethereum"], balance),
                       "Tron": stratum_table(tron, "balance_bin", snapshots["Tron"], balance)},
        "standardised_by_cohort": standardisation(eth, tron, "cohort_group", groups, seed,
                                                  shared=pooled),
        "standardised_by_balance": by_balance,
        "standardised_by_cohort_and_balance": standardisation(
            *joint, "cohort_balance", cells, seed + 2, only, shared=legacy),
        "observed_one_year_by_cohort": kitagawa(
            eth, tron, "cohort_group", groups, snapshots, CLUSTER_SEED["decomposition"]),
        "observed_one_year_by_balance": kitagawa(
            *resolved, "balance_bin", BALANCE_LABELS, snapshots,
            CLUSTER_SEED["decomposition"] + 1, only),
    }
    out["by_size"] = size_analysis(eth, tron, groups, snapshots, shared)
    # the legacy balance blocks stay readable at their old paths; chain-keyed ones are only listed
    out["legacy_balance"] = {
        "superseded_by": "decomposition.by_size",
        "reason": "computed from truncated-history balances (results/drain_classified_*.csv), "
                  "since replaced by the exact balances of " + SIZE_ARTEFACT,
        "paths": LEGACY_BALANCE_PATHS}
    for path, replacement in LEGACY_BALANCE_PATHS.items():
        block = out[path.split(".")[1]]
        if isinstance(block, dict) and "outcomes" in block:
            block["superseded_by"] = replacement
    return out


# ------------------------------------------------------------- previous-cutoff comparison

def published_values(row, coh):
    """Every lifecycle quantity in the earlier report or manuscript table, as printed."""
    out = {"first-freeze addresses": f"{row['n_addresses']:,}",
           "released first": f"{row['n_released']:,}",
           "destroyed first": f"{row['n_destroyed']:,}",
           "censored": f"{row['n_censored']:,}",
           "censored share (%)": f"{100 * row['n_censored'] / row['n_addresses']:.1f}",
           "median follow-up (d)": f"{row['median_followup_days']:,.0f}"}
    for h in (30, 365):
        out[f"at risk before {h} d"] = f"{int((coh.time >= h).sum()):,}"
        out[f"censored before {h} d"] = f"{int(((coh.code == 0) & (coh.time < h)).sum()):,}"
    for lab, _ in OUTCOMES:
        b = row[lab]
        for h in HORIZONS:
            out[f"{lab} incidence at {h} d (%)"] = f"{100 * b['cif_by_horizon'][str(h)]:.1f}"
            out[f"{lab} KM complement at {h} d (%)"] = f"{100 * b['km_cuminc_by_horizon'][str(h)]:.1f}"
        out[f"{lab} incidence at end of follow-up (%)"] = f"{100 * b['cif_final']:.1f}"
        out[f"{lab} completed-event median (d)"] = fmt(b["naive_median_days_completed_only"])
        out[f"{lab} KM median (d)"] = fmt(b["km_median_days"])
        out[f"{lab} lowest KM survival"] = f"{b['km_min_survival']:.3f}"
    return out


def previous_cutoff_comparison(name, ev, cutoff, row, coh):
    """Quantities that print differently under the earlier shared cutoff."""
    old_row, old_coh = analyse(name, ev, cutoff)
    old, new = published_values(old_row, old_coh), published_values(row, coh)
    shift = [abs(row[lab]["cif_by_horizon"][str(h)] - old_row[lab]["cif_by_horizon"][str(h)])
             for lab, _ in OUTCOMES for h in HORIZONS]
    return {"previous_cutoff": int(cutoff), "quantities_compared": len(new),
            "changed_as_printed": [{"quantity": k, "previous": old[k], "current": new[k]}
                                   for k in new if old[k] != new[k]],
            "largest_incidence_change": float(max(shift))}


# ----------------------------------------------------------------------------- report

def fmt(x, pct=False):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "-"
    return f"{x:.1%}" if pct else f"{x:,.1f}"


def pct(x):
    return "-" if x is None else f"{100 * x:.1f}"


def interval(e, lower="lower", upper="upper"):
    exact = e.get("exact_binomial")
    if lower == "lower" and exact and exact["zero_events"]:
        return f"{pct(e['estimate'])} (0.0-{pct(exact['upper'])} exact)"
    if e[lower] is None:
        return f"{pct(e['estimate'])} (-)"
    return f"{pct(e['estimate'])} ({pct(e[lower])}-{pct(e[upper])})"


def block_interval(cell):
    """A cell's estimate with its block-bootstrap interval, and the block/address SE ratio."""
    b = cell["block_bootstrap"]
    return (interval({**b, "estimate": cell["estimate"]}),
            "-" if b["se_ratio"] is None else f"{b['se_ratio']:.2f}")


def pvalue(p):
    if p is None:
        return "-"
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def write_report(results, by_cohort, snapshots):
    L = []
    A = L.append
    A("# Freeze lifecycle under censoring: release and destruction")
    A("")
    A("Generated by `scripts/lifecycle_survival.py` from first-party events "
      "(`data/eth_{added,removed,destroyed}.csv`, `data/tron_blacklist_events.csv`; Tron "
      "hex addresses converted to base58 before joining). Machine-readable values: "
      "`results/lifecycle_survival.json`, `results/lifecycle_by_cohort.json`.")
    A("")
    A("## Why completed-event medians answer a different question")
    A("")
    A("A median computed over completed releases answers 'among addresses that were "
      "released, how long did it take?' It does not answer 'how long does a frozen "
      "address wait?', because addresses without an observed outcome are excluded. "
      "Longer waits are more likely to remain incomplete at the snapshot. "
      "The completed-event median therefore describes a selected cohort, not the "
      "waiting-time distribution of all first-freeze addresses. This analysis retains "
      "every first-freeze address and censors observations without either outcome at "
      "the snapshot of their chain.")
    A("")
    A("## Snapshot")
    A("")
    A(f"Each chain is censored at the timestamp of one stated block: the "
      f"{next(iter(snapshots.values()))['rule']}. The rule is a calendar boundary, not an "
      "event in the data. The committed event files were compared with every log of the "
      "USDT contract up to and including that block; the comparison is on full records "
      "(address, block, timestamp, amount, transaction), not only on counts.")
    A("")
    A("| chain | snapshot block | block time (UTC) | event | logs on chain | rows in file | "
      "missing from file | not on chain | file rows after block | requests (capped) |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for chain, s in snapshots.items():
        for event, e in s["events"].items():
            capped = sum(r["capped"] for r in e["requests"])
            A(f"| {chain} | {s['block']:,} | {s['utc'].replace('+00:00', 'Z')} | {event} | "
              f"{e['on_chain']:,} | {e['in_file']:,} | {e['missing_from_file']} | "
              f"{e['not_on_chain']} | {e['in_file_after_snapshot']} | "
              f"{len(e['requests'])} ({capped}) |")
    A("")
    A("A capped request is one that returned a full page; each was resumed from the last "
      "block (Ethereum) or block time (Tron) already seen and de-duplicated, and the run "
      "stops if a resumed page shows no overlap. Sources: "
      + "; ".join(f"{c}: {s['source']}" for c, s in snapshots.items())
      + f". Raw responses are cached under `{CACHE}/`.")
    A("")
    for r in results:
        c = r["previous_cutoff_comparison"]
        when = datetime.fromtimestamp(c["previous_cutoff"], timezone.utc).isoformat()
        moved = c["changed_as_printed"]
        A(f"{r['chain']}: against the earlier shared cutoff ({when.replace('+00:00', 'Z')}), "
          f"{len(moved)} of {c['quantities_compared']} printed quantities change"
          + (": " + "; ".join(f"{m['quantity']} {m['previous']} -> {m['current']}" for m in moved)
             if moved else "")
          + f". Largest change in any incidence estimate: "
            f"{100 * c['largest_incidence_change']:.4f} percentage points.")
        A("")
    A("Release and destruction compete to be the **first observed outcome after the "
      "first freeze**. They are mutually exclusive for this estimand, not permanently "
      "absorbing contract states: a later release after destruction or a later freeze "
      "does not change the first outcome.")
    A("")
    A("## Cohort")
    A("")
    A("| chain | addresses (first ban) | released first | destroyed first | no observed outcome (censored) | "
      "median follow-up (d) | median potential follow-up (d) |")
    A("|---|---|---|---|---|---|---|")
    for r in results:
        A(f"| {r['chain']} | {r['n_addresses']:,} | {r['n_released']:,} | "
          f"{r['n_destroyed']:,} | {r['n_censored']:,} "
          f"({r['n_censored']/r['n_addresses']:.1%}) | "
          f"{r['median_followup_days']:,.0f} | {r['median_potential_followup_days']:,.0f} |")
    A("")
    A("Median follow-up is the median observed time to first outcome or snapshot; potential "
      "follow-up is snapshot minus first freeze, the follow-up an address would have had "
      "without an outcome.")
    A("")
    A("## Cumulative incidence with 95% intervals (Aalen-Johansen)")
    A("")
    A("Estimated probability that each outcome is the first after the first freeze by "
      "day t, accounting for the competing outcome and assuming independent censoring. "
      "The variance is the delta-method (Marubini-Valsecchi) estimator; the interval is "
      "formed on the complementary log-log scale, log(-log F), and so stays inside (0, 1). "
      "Cells are percent, estimate (lower-upper).")
    A("")
    A(by_cohort["rules"]["interval_interpretation"] + " Where an observed proportion has no "
      "event, its cell shows the exact binomial (Clopper-Pearson) interval, marked 'exact'.")
    A("")
    names = [str(h) for h in CI_HORIZONS] + ["end"]
    A("| chain | outcome | " + " | ".join(f"{h} d" for h in CI_HORIZONS)
      + " | end of follow-up |")
    A("|---|---|" + "---|" * len(names))
    for r in results:
        for lab, _ in OUTCOMES:
            A(f"| {r['chain']} | {lab} | "
              + " | ".join(interval(r[lab]["cif_ci"][n]) for n in names) + " |")
    A("")
    A("### Three methods side by side")
    A("")
    A(f"Analytic: as above. lifelines: `AalenJohansenFitter` {LIFELINES_VERSION}, same variance "
      "form and transformation, durations offset by one second. Bootstrap: "
      f"{BOOT_REPS:,} resamples of addresses with replacement per chain, percentile "
      "interval. Standard errors are in percentage points.")
    A("")
    A("| chain | outcome | horizon | at risk before | analytic | SE | lifelines | SE | "
      "bootstrap | SE |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for r in results:
        for lab, _ in OUTCOMES:
            for n in names:
                a, l, b = (r[lab][k][n] for k in ("cif_ci", "cif_ci_lifelines", "cif_ci_bootstrap"))
                A(f"| {r['chain']} | {lab} | {n if n == 'end' else n + ' d'} | "
                  f"{a['at_risk_before']:,} | {interval(a)} | {100 * a['se']:.2f} | "
                  f"{interval(l)} | {100 * l['se']:.2f} | "
                  f"{interval({**b, 'estimate': a['estimate']})} | {100 * b['se']:.2f} |")
    A("")
    for r in results:
        g = r["method_agreement"]
        A(f"{r['chain']}: analytic and lifelines estimates differ by at most "
          f"{g['analytic_vs_lifelines_max_abs_estimate']:.1e} and their interval bounds by "
          f"{g['analytic_vs_lifelines_max_abs_bound']:.1e}. Bootstrap and analytic standard "
          f"errors have ratios from {g['bootstrap_se_ratio_min']:.3f} to "
          f"{g['bootstrap_se_ratio_max']:.3f}; interval bounds differ by at most "
          f"{100 * g['analytic_vs_bootstrap_max_abs_bound']:.2f} percentage points. "
          f"Without the one-second offset lifelines returns a one-year destruction incidence "
          f"{100 * g['lifelines_unshifted_destruction_365_shortfall']:.2f} points lower, "
          f"because it sets the incidence at duration zero to zero and "
          f"{g['day_zero_destructions']} addresses were destroyed in the block that froze them.")
        A("")
    A("### Sensitivity: addresses frozen in the same block")
    A("")
    A("All three methods treat addresses as independent. Addresses first frozen in one "
      "block may share an outcome, so the bootstrap is repeated resampling whole "
      "first-freeze blocks instead of addresses. The point estimate is unchanged; the "
      "ratio is the block-level standard error over the analytic one.")
    A("")
    A("| chain | first-freeze blocks | addresses sharing a block | outcome | horizon | "
      "analytic | block bootstrap | SE ratio |")
    A("|---|---|---|---|---|---|---|---|")
    for r in results:
        g = r["method_agreement"]
        for lab, _ in OUTCOMES:
            for n in names:
                a, b = r[lab]["cif_ci"][n], r[lab]["cif_ci_block_bootstrap"][n]
                ratio = f"{b['se'] / a['se']:.2f}" if a["se"] > 0 else "-"
                A(f"| {r['chain']} | {g['first_freeze_blocks']:,} | "
                  f"{g['addresses_sharing_a_first_freeze_block']:,} | {lab} | "
                  f"{n if n == 'end' else n + ' d'} | {interval(a)} | "
                  f"{interval({**b, 'estimate': a['estimate']})} | {ratio} |")
    A("")
    A("The same comparison for the one-year proportions observed among addresses that "
      "entered at least a year before the snapshot (blocks: first-freeze blocks among those "
      "addresses, and those carrying the outcome within a year):")
    A("")
    A("| chain | outcome | addresses | blocks (with outcome) | address-level | "
      "block bootstrap | SE ratio |")
    A("|---|---|---|---|---|---|---|")
    for chain, block in by_cohort["chains"].items():
        check = block["censoring_check"]
        for lab, v in check["one_year"].items():
            cell = v["observed_among_entered_one_year_before"]
            b = cell["block_bootstrap"]
            wide, ratio = block_interval(cell)
            A(f"| {chain} | {lab} | {check['entered_at_least_one_year_before']['n']:,} | "
              f"{b['clusters']:,} ({b['clusters_with_outcome']:,}) | {interval(cell)} | "
              f"{wide} | {ratio} |")
    A("")
    A("## Medians, and where they do not exist")
    A("")
    A("| chain | outcome | naive median over completed events only (d) | "
      "Kaplan-Meier median (d) | lowest KM survival reached |")
    A("|---|---|---|---|---|")
    for r in results:
        for lab, _ in OUTCOMES:
            b = r[lab]
            med = ("not reached" if b["km_median_days"] is None
                   else f"{b['km_median_days']:,.0f}")
            A(f"| {r['chain']} | {lab} | "
              f"{fmt(b['naive_median_days_completed_only'])} | {med} | "
              f"{b['km_min_survival']:.3f} |")
    A("")
    A("Kaplan-Meier with the competing outcome treated as censoring estimates a net-risk "
      "quantity; its complement is not the observed-world probability of the first "
      "outcome. A median among completed events replaces neither.")
    A("")
    A("| chain | outcome | KM complement at 365 d | Aalen-Johansen at 365 d | KM overstatement |")
    A("|---|---|---|---|---|")
    for r in results:
        for lab, _ in OUTCOMES:
            k = r[lab]["km_cuminc_by_horizon"]["365"]
            a = r[lab]["cif_by_horizon"]["365"]
            A(f"| {r['chain']} | {lab} | {k:.1%} | {a:.1%} | {(k - a):+.1%} |")
    A("")
    rules = by_cohort["rules"]
    A("## Freeze-year cohorts")
    A("")
    A(f"Addresses are grouped by the calendar year (UTC) of their first freeze. A cohort "
      f"with fewer than {rules['min_cohort_n']} addresses gets counts only. A horizon is "
      f"reported for a cohort when it is supported: **full** if every address entered at "
      f"least that many days before the snapshot, so nothing is censored before the "
      f"horizon and the estimate is an observed proportion; **partial** if at least "
      f"{rules['support_share']:.0%} of the cohort did and at least {rules['min_at_risk']} "
      f"addresses are still at risk just before the horizon. A partial estimate assumes "
      f"that addresses frozen late in the year behave like those frozen early in it. "
      f"Cells are percent, estimate (95% interval); partial support is marked †.")
    for chain, block in by_cohort["chains"].items():
        A("")
        A(f"### {chain}")
        A("")
        A("| year | n | released first | destroyed first | censored | median follow-up (d) | "
          "median potential follow-up (d) |")
        A("|---|---|---|---|---|---|---|")
        for c in block["cohorts"]:
            A(f"| {c['cohort_year']} | {c['n']:,} | {c['n_released']:,} | {c['n_destroyed']:,} | "
              f"{c['n_censored']:,} | {c['median_followup_days']:,.1f} | "
              f"{c['median_potential_followup_days']:,.1f} |")
        for lab, _ in OUTCOMES:
            A("")
            A(f"{chain}, {lab}:")
            A("")
            A("| year | " + " | ".join(f"{h} d" for h in CI_HORIZONS) + " |")
            A("|---|" + "---|" * len(CI_HORIZONS))
            for c in block["cohorts"]:
                if not c["estimated"]:
                    continue
                cells = []
                for h in CI_HORIZONS:
                    e = c["horizons"].get(str(h))
                    cells.append("-" if e is None else interval(e[lab])
                                 + ("†" if e["support"] == "partial" else ""))
                A(f"| {c['cohort_year']} | " + " | ".join(cells) + " |")
        A("")
        A(f"{chain}, one-year cells with block-bootstrap intervals (blocks: first-freeze "
          "blocks in the cohort; ratio: block-level over address-level standard error):")
        A("")
        A("| year | n | blocks | release | block bootstrap | SE ratio | destruction | "
          "block bootstrap | SE ratio |")
        A("|---|---|---|---|---|---|---|---|---|")
        for c in block["cohorts"]:
            e = c["horizons"].get(str(STANDARD_HORIZON))
            if e is None:
                continue
            mark = "†" if e["support"] == "partial" else ""
            cells = []
            for lab, _ in OUTCOMES:
                cells += [interval(e[lab]) + mark, *block_interval(e[lab])]
            A(f"| {c['cohort_year']} | {c['n']:,} | {e['release']['block_bootstrap']['clusters']:,} | "
              + " | ".join(cells) + " |")
        A("")
        A(f"{chain}, equality of cohort incidence (Wald test on the cohort estimates, "
          "address-level variances; the last column names cohorts that enter with partial "
          "support):")
        A("")
        A("| outcome | horizon | cohorts | lowest (%) | highest (%) | chi-square | df | p | "
          "partly supported |")
        A("|---|---|---|---|---|---|---|---|---|")
        for t in block["heterogeneity"]:
            if t["wald_chi2"] is None:
                continue
            A(f"| {t['outcome']} | {t['horizon']} d | {t['cohorts'][0]}-{t['cohorts'][-1]} | "
              f"{pct(t['min'])} | {pct(t['max'])} | {t['wald_chi2']:,.1f} | {t['df']} | "
              f"{pvalue(t['p_value'])} | "
              f"{', '.join(map(str, t['partial_support_cohorts'])) or 'none'} |")
        A("")
        A(f"{chain}, the same comparison with block-bootstrap variances, over fully "
          f"supported cohorts only. It is computed only when every cohort has at least "
          f"{rules['min_blocks']} first-freeze blocks and at least "
          f"{rules['min_outcome_blocks']} of them carry the outcome by the horizon:")
        A("")
        A("| outcome | horizon | cohorts | fewest blocks | fewest blocks with outcome | "
          "chi-square | df | p |")
        A("|---|---|---|---|---|---|---|---|")
        for t in block["heterogeneity"]:
            b = t["block_level"]
            span = f"{b['cohorts'][0]}-{b['cohorts'][-1]}" if b["cohorts"] else "-"
            fewest = [f"{min(b[k]):,}" if b[k] else "-" for k in ("clusters", "clusters_with_outcome")]
            result = (f"{b['wald_chi2']:,.1f} | {b['df']} | {pvalue(b['p_value'])}"
                      if b["computed"] else f"not computed: {b['reason']} | - | -")
            A(f"| {t['outcome']} | {t['horizon']} d | {span} | {fewest[0]} | {fewest[1]} | "
              f"{result} |")
    A("")
    A("### What the cohorts imply for the pooled estimate")
    A("")
    for chain, block in by_cohort["chains"].items():
        tests = [t for t in block["heterogeneity"] if t["p_value"] is not None]
        rejected = sum(t["p_value"] < 0.05 for t in tests)
        check = block["censoring_check"]
        old = check["entered_at_least_one_year_before"]
        by_block = [t["block_level"] for t in block["heterogeneity"] if t["block_level"]["computed"]]
        A(f"**{chain}.** Equality across cohorts is rejected at the 5% level in {rejected} of "
          f"{len(tests)} outcome-by-horizon tests with address-level variances, and in "
          f"{sum(b['p_value'] < 0.05 for b in by_block)} of the {len(by_block)} that can be "
          f"tested with block-level variances over fully supported cohorts. "
          + " ".join(
              f"One-year {lab}: pooled {pct(v['pooled'])}%, against "
              f"{interval(v['observed_among_entered_one_year_before'])}% observed among the "
              f"{old['n']:,} addresses ({old['share_of_chain']:.1%}) that entered at least a "
              f"year before the snapshot (pooled minus observed "
              f"{100 * v['pooled_minus_observed']:+.1f} points)."
              for lab, v in check["one_year"].items()))
        A("")
        if check["early_incidence"]:
            A("| outcome | horizon | entered within the last year | entered earlier | "
              "difference (points) | p |")
            A("|---|---|---|---|---|---|")
            for e in check["early_incidence"]:
                A(f"| {e['outcome']} | {e['horizon']} d | "
                  f"{interval(e['entered_within_last_year'])}"
                  f"{'†' if e['recent_support'] == 'partial' else ''} | "
                  f"{interval(e['entered_at_least_one_year_before'])} | "
                  f"{100 * e['difference']:+.1f} | {pvalue(e['p_value'])} |")
            A("")
    A("Censoring here is administrative: an address is censored only because the snapshot "
      "arrived, so its censoring time is fixed by its freeze date. Censoring is then "
      "independent of the outcome only if incidence does not depend on the freeze date. "
      "The tables above test exactly that, and where they reject it the pooled curve is "
      "not the incidence of any one cohort: its early part averages all cohorts, its "
      "later part only those old enough to be observed there. The cohort rows, each "
      "censored only within its own year, are the estimates that do not rest on that "
      "assumption across years.")
    A("")
    d = by_cohort["decomposition"]
    A("## Ethereum versus Tron: what cohort and balance composition account for")
    A("")
    A("Descriptive only. Cells are percent; † marks partial support as defined above. "
      f"Freeze years up to {EARLY_GROUP} are one group because Tron has few addresses there.")
    A("")
    A("| chain | freeze-year group | n | share of chain | released first | destroyed first | "
      "censored | one-year destruction | one-year release |")
    A("|---|---|---|---|---|---|---|---|---|")
    for chain, rows in d["by_cohort_group"].items():
        for s in rows:
            y = s["one_year"]
            cells = ["-", "-"] if y is None or y["support"] is None else [
                interval(y[lab]) + ("†" if y["support"] == "partial" else "")
                for lab in ("destruction", "release")]
            A(f"| {chain} | {s['stratum']} | {s['n']:,} | {pct(s['share_of_chain'])} | "
              f"{pct(s['share_released'])} | {pct(s['share_destroyed'])} | "
              f"{pct(s['share_censored'])} | {cells[0]} | {cells[1]} |")
    A("")
    size = d["by_size"]
    rule = size["rules"]
    A("### By balance at the freeze")
    A("")
    A(f"Balance source: the exact frozen balance of each address's first freeze from "
      f"`{rule['source']['artefact']}` "
      f"({', '.join(f'`{path}`' for path in rule['source']['files'].values())}), in the size "
      "classes delivered there: "
      + "; ".join(f"`{c['label']}` ({c['rule']})" for c in rule["size_classes"]["classes"])
      + ". The rules were fixed before any outcome by size was computed: "
      + rule["restriction"] + "; cells " + rule["cell_rule"] + ".")
    A("")
    for chain, c in size["coverage"].items():
        by = c["by_first_outcome"]
        A(f"{chain}: an exact size class exists for {c['n_exact_class']:,} of {c['n']:,} "
          "addresses; by first outcome, for "
          + ", ".join(f"{by[k]['n_exact_class']:,} of {by[k]['n']:,} {k}"
                      for k in ("released", "destroyed", "censored"))
          + ". By exactness class (n, released first, destroyed first, censored): "
          + "; ".join(f"`{name}` {e['n']:,}, {e['n_released']:,}, {e['n_destroyed']:,}, "
                      f"{e['n_censored']:,}" for name, e in c["by_exactness"].items()) + ".")
        A("")
    A("One-year outcomes observed among addresses frozen at least a year before the snapshot. "
      "Cells are percent, estimate (address-level 95% interval) [first-freeze-block 95% "
      "interval]; blocks are the first-freeze blocks of the row.")
    A("")
    A("| chain | size class | addresses | blocks | released | destroyed | neither | "
      "release (%) | destruction (%) |")
    A("|---|---|---|---|---|---|---|---|---|")

    def both(cell):
        if cell is None:
            return "-"
        b = cell["block_bootstrap"]
        if cell.get("exact_binomial", {}).get("zero_events"):
            return interval(cell)       # a resample of a cell without events is always zero
        return f"{interval(cell)} [{pct(b['lower'])}-{pct(b['upper'])}]"

    for chain, rows in size["observed_one_year"].items():
        for s in rows:
            A(f"| {chain} | {s['size_class']} | {s['n']:,} | {s['blocks']:,} | {s['n_released']:,} | "
              f"{s['n_destroyed']:,} | {s['n_neither']:,} | {both(s['release'])} | "
              f"{both(s['destruction'])} |")
    A("")
    A("Aalen-Johansen one-year incidence over all addresses of the class, under the cohort "
      "support rule (support: share of the class that entered at least a year before the "
      "snapshot; † partial, - not supported). Cells as above.")
    A("")
    A("| chain | size class | addresses | share of chain | released first | destroyed first | "
      "censored | entered a year before (%) | release (%) | destruction (%) |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for chain, rows in size["aalen_johansen_one_year"].items():
        for s in rows:
            mark = "†" if s["support"] == "partial" else ""
            A(f"| {chain} | {s['size_class']} | {s['n']:,} | {pct(s['share_of_chain'])} | "
              f"{s['n_released']:,} | {s['n_destroyed']:,} | {s['n_censored']:,} | "
              f"{pct(s['share_entered_before'])} | {both(s['release'])}{mark} | "
              f"{both(s['destruction'])}{mark} |")
    A("")
    A("### Standardised comparison")
    A("")
    A("Each chain's addresses are reweighted so that its mix over the strata equals the "
      "other chain's, and the pooled Aalen-Johansen estimate is recomputed. 'Share' is the "
      "part of the Ethereum-minus-Tron gap that disappears under that reweighting, in "
      f"percent. Intervals are bootstrap percentile intervals ({BOOT_REPS:,} resamples of "
      "addresses within each chain). ESS is the Kish effective sample size of the "
      "reweighted chain; a small ESS means few addresses carry the comparison.")
    A("")
    A("| strata | outcome | Ethereum | Tron | gap (points) | Ethereum at Tron mix | share | "
      "Tron at Ethereum mix | share | ESS (Eth, Tron) |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    boot = ("bootstrap_lower", "bootstrap_upper")
    for key, title in (("standardised_by_cohort", "freeze-year group"),):
        s = d[key]
        ess = s["effective_sample_size"]
        lost = s["unsupported_target_share"]
        for lab, o in s["outcomes"].items():
            A(f"| {title} | {lab} | {pct(o['ethereum']['estimate'])} | {pct(o['tron']['estimate'])} | "
              f"{100 * o['gap']['estimate']:+.1f} | {interval(o['ethereum_at_tron_mix'], *boot)} | "
              f"{interval(o['composition_share_ethereum_reweighted'], *boot)} | "
              f"{interval(o['tron_at_ethereum_mix'], *boot)} | "
              f"{interval(o['composition_share_tron_reweighted'], *boot)} | "
              f"{ess['ethereum_at_tron_mix']:,.0f}, {ess['tron_at_ethereum_mix']:,.0f} |")
        if any(lost.values()):
            A(f"| {title} | (no counterpart) | | | | {pct(lost['ethereum_at_tron_mix'])}% of the "
              f"Tron mix has no Ethereum address | | {pct(lost['tron_at_ethereum_mix'])}% of the "
              f"Ethereum mix has no Tron address | | |")
    A("")
    A("The same quantities with block-bootstrap intervals (whole first-freeze blocks "
      "resampled within each chain):")
    A("")
    A("| strata | outcome | quantity | estimate | address-level interval | block-level interval |")
    A("|---|---|---|---|---|---|")
    for key, title in (("standardised_by_cohort", "freeze-year group"),):
        for lab, o in d[key]["outcomes"].items():
            for name, described in (("gap", "gap (points)"),
                                    ("ethereum_at_tron_mix", "Ethereum at Tron mix"),
                                    ("composition_share_ethereum_reweighted", "share, Ethereum reweighted"),
                                    ("tron_at_ethereum_mix", "Tron at Ethereum mix"),
                                    ("composition_share_tron_reweighted", "share, Tron reweighted")):
                v = o[name]
                A(f"| {title} | {lab} | {described} | {pct(v['estimate'])} | "
                  f"{pct(v['bootstrap_lower'])} to {pct(v['bootstrap_upper'])} | "
                  f"{pct(v['block_bootstrap_lower'])} to {pct(v['block_bootstrap_upper'])} |")
    A("")
    A("### Observed one-year outcomes, split exactly")
    A("")
    A("Restricted to addresses that entered at least a year before the snapshot, so the "
      "one-year outcome is observed for every address and no censoring assumption is "
      "needed. The gap splits exactly into a composition part (different mix, average "
      "rates) and a within-stratum part (different rates, average mix).")
    A("")
    A("| strata | outcome | Ethereum (n) | Tron (n) | gap (points) | composition (points) | "
      "within stratum (points) | composition share |")
    A("|---|---|---|---|---|---|---|---|")
    splits = size["decompositions"]
    joint = splits["by_cohort_and_size"]
    listed = [("freeze-year group, all addresses", d["observed_one_year_by_cohort"]),
              ("freeze-year group, exact-class addresses", splits["by_cohort"]),
              ("size class, exact-class addresses", splits["by_size"]),
              ("freeze-year group x size class, exact-class addresses", joint)]
    for title, k in listed:
        if not k.get("defined"):
            A(f"| {title} | - | - | - | - | - | - | {k.get('reason', 'not supported')} |")
            continue
        for lab, o in k["outcomes"].items():
            A(f"| {title} | {lab} | {pct(o['ethereum'])} ({k['n']['Ethereum']:,}) | "
              f"{pct(o['tron'])} ({k['n']['Tron']:,}) | {100 * o['gap']:+.1f} | "
              f"{100 * o['composition']:+.1f} | {100 * o['within_stratum']:+.1f} | "
              f"{pct(o['composition_share'])}% |")
    A("")
    A("Composition share of the one-year destruction gap, with bootstrap 95% percentile "
      "intervals:")
    A("")
    A("| strata | strata count | share (%) | resampling addresses | resampling first-freeze blocks |")
    A("|---|---|---|---|---|")
    for title, k in listed:
        if not k.get("defined"):
            continue
        o = k["outcomes"]["destruction"]
        A(f"| {title} | {len(k['strata'])} | {pct(o['composition_share'])} | "
          + " | ".join(f"{pct(o['bootstrap'][unit]['composition_share']['lower'])} to "
                       f"{pct(o['bootstrap'][unit]['composition_share']['upper'])}"
                       for unit in ("address", "block")) + " |")
    A("")
    A(f"Joint cells: {rule['joint_rule']} (minimum {rule['joint_min_cell']}). Rungs, in "
      "order: " + "; ".join(" / ".join("+".join(part) for part in rung)
                             for rung in rule["joint_ladder"]) + ".")
    A("")
    A("| freeze-year group | rung used | cells (Ethereum n, Tron n) |")
    A("|---|---|---|")
    for g in joint["groups"]:
        A(f"| {g['group']} | {'none' if g['ladder_rung'] is None else g['ladder_rung'] + 1} | "
          + "; ".join(f"{cell['label']} ({cell['ethereum_n']:,}, {cell['tron_n']:,})"
                      for cell in g["cells"]) + " |")
    A("")
    for title, k in listed:
        if not k.get("defined"):
            continue
        for lab, o in k["outcomes"].items():
            A(f"Inputs of the split, one-year {lab} by {title} (weight: the stratum's share "
              "of the chain's addresses in the split; contributions are in points and sum to "
              "the composition and within-stratum parts above):")
            A("")
            A("| stratum | Ethereum n | weight (%) | rate (%) | Tron n | weight (%) | rate (%) | "
              "composition contribution | within-stratum contribution |")
            A("|---|---|---|---|---|---|---|---|---|")
            for s in o["by_stratum"]:
                A(f"| {s['stratum']} | {s['ethereum_n']:,} | {pct(s['ethereum_share'])} | "
                  f"{pct(s['ethereum_incidence'])} | {s['tron_n']:,} | {pct(s['tron_share'])} | "
                  f"{pct(s['tron_incidence'])} | {100 * s['composition_contribution']:+.2f} | "
                  f"{100 * s['within_stratum_contribution']:+.2f} |")
            A("")
            boot = o["bootstrap"]
            blocks = boot["block"]["clusters"]
            A(f"Bootstrap 95% percentile intervals for the split ({boot['address']['replicates']:,} "
              f"resamples within each chain; blocks: {blocks['Ethereum']:,} Ethereum, "
              f"{blocks['Tron']:,} Tron):")
            A("")
            A("| quantity | estimate | resampling addresses | resampling first-freeze blocks |")
            A("|---|---|---|---|")
            for name, described in (("gap", "gap (points)"), ("composition", "composition (points)"),
                                    ("within_stratum", "within stratum (points)"),
                                    ("composition_share", "composition share (%)")):
                A(f"| {described} | {pct(o[name])} | "
                  + " | ".join(f"{pct(boot[unit][name]['lower'])} to {pct(boot[unit][name]['upper'])}"
                               for unit in ("address", "block")) + " |")
            A("")
    legacy = d["legacy_balance"]
    A("### Superseded balance fields")
    A("")
    A("Earlier versions of this analysis used balances reconstructed from truncated transfer "
      f"histories (`{d['balance_definition']}`, `results/drain_classified_{{eth,tron}}.csv`). "
      "Those fields remain in `results/lifecycle_by_cohort.json` at their old paths and are "
      "no longer reported here: "
      + "; ".join(f"`{old}` (now `{new}`)" for old, new in legacy["paths"].items())
      + ". No reweighted Aalen-Johansen comparison is computed by size class; the exact "
        "split above replaces it. Every other table in this report uses no balance.")
    A("")
    for chain, c in size["legacy_class_comparison"].items():
        A(f"{chain}: of {c['compared']:,} addresses with both a legacy balance and an exact "
          f"size class, {c['changed_class']:,} fall in a different size class under the exact "
          f"balance and {c['same_class']:,} in the same one ({c['legacy_balance_negative']:,} "
          f"more had a negative legacy balance; {c['n'] - c['with_legacy_balance']:,} addresses "
          "had no legacy balance).")
        A("")
    A("## What this does and does not say")
    A("")
    A("- The pooled cumulative incidence estimates assume censoring is independent of "
      "first-outcome time and type in the analysed population. Administrative censoring "
      "alone does not establish that assumption; the cohort section tests it.")
    A("- The headline, cohort and standardised intervals describe sampling variation among "
      "addresses treated as independent. The block-level sensitivity shows how much wider "
      "they become when addresses first frozen in one block are resampled together; "
      "dependence across blocks (one case, one day) is not modelled.")
    A("- Entry is the address's **first** ban. Re-bans are not modelled as recurrent "
      "events; an address banned, released and banned again contributes one spell.")
    A("- The decomposition attributes parts of a gap to composition arithmetically. It "
      "does not say why cohorts or balance classes differ, and the strata are not "
      "exhaustive of what distinguishes the two chains.")
    A("- Size classes cover every Ethereum address but only Tron addresses with an exact "
      f"balance. The Tron addresses left out are not a random subset (limits in "
      f"`{SIZE_ARTEFACT.replace('.json', '.md')}`); their outcomes are listed beside the "
      "classes and enter no split.")
    A("- Nothing here is causal. These are descriptive first-outcome estimates that "
      "retain addresses without an observed release or destruction, subject to the "
      "stated observation and censoring assumptions.")
    A("")
    (ROOT / "results/lifecycle_survival.md").write_text("\n".join(L) + "\n")


def method_agreement(row, coh):
    names = [str(h) for h in HORIZONS] + ["end"]
    est, bound, ratio, boot_bound = [], [], [], []
    for lab, _ in OUTCOMES:
        for n in names:
            a, l, b = (row[lab][k][n] for k in ("cif_ci", "cif_ci_lifelines", "cif_ci_bootstrap"))
            est.append(abs(a["estimate"] - l["estimate"]))
            if a["lower"] is not None and l["lower"] is not None:
                bound += [abs(a["lower"] - l["lower"]), abs(a["upper"] - l["upper"])]
                boot_bound += [abs(a["lower"] - b["lower"]), abs(a["upper"] - b["upper"])]
            if a["se"] > 0:
                ratio.append(b["se"] / a["se"])
    year = row["destruction"]["cif_ci_lifelines"]["365"]
    exits = coh[coh.code != 0]
    per_block = coh.groupby("entry_ts").size()
    block_ratio = [row[lab]["cif_ci_block_bootstrap"][n]["se"] / row[lab]["cif_ci"][n]["se"]
                   for lab, _ in OUTCOMES for n in names if row[lab]["cif_ci"][n]["se"] > 0]
    return {"analytic_vs_lifelines_max_abs_estimate": max(est),
            "analytic_vs_lifelines_max_abs_bound": max(bound, default=0.0),
            "analytic_vs_bootstrap_max_abs_bound": max(boot_bound, default=0.0),
            "bootstrap_se_ratio_min": min(ratio, default=1.0),
            "bootstrap_se_ratio_max": max(ratio, default=1.0),
            "block_bootstrap_se_ratio_min": min(block_ratio, default=1.0),
            "block_bootstrap_se_ratio_max": max(block_ratio, default=1.0),
            "first_freeze_blocks": int(len(per_block)),
            "addresses_sharing_a_first_freeze_block": int(per_block[per_block > 1].sum()),
            "exit_times_shared_by_both_outcomes":
                int((exits.groupby("time").code.nunique() > 1).sum()),
            "lifelines_unshifted_destruction_365_shortfall":
                year["estimate"] - year["unshifted_estimate"],
            "day_zero_destructions": int(((coh.time == 0) & (coh.code == 2)).sum())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--fetch-snapshot", action="store_true",
                        help=f"fetch any chain response missing from {CACHE}/")
    args = parser.parse_args(argv)
    snapshots = snapshot_evidence(online=args.fetch_snapshot)
    ledgers = {"Ethereum": load_eth(), "Tron": load_tron()}
    previous = int(max(ev.ts.max() for ev in ledgers.values()))
    results, cohorts = [], {}
    by_cohort = {"rules": {"min_cohort_n": MIN_COHORT_N, "support_share": SUPPORT_SHARE,
                           "min_at_risk": MIN_AT_RISK, "horizons": CI_HORIZONS,
                           "min_blocks": MIN_BLOCKS, "min_outcome_blocks": MIN_OUTCOME_BLOCKS},
                 "chains": {}}
    for name, ev in ledgers.items():
        snap = snapshots[name]
        r, c = analyse(name, ev, snapshot=snap["timestamp"])
        r.update(snapshot_block=snap["block"], snapshot_verification=snap)
        boot = bootstrap_cif(c.time, c.code, HORIZONS, BOOT_SEED[name])
        # a block has one timestamp per chain, so entry_ts labels the first-freeze block
        blocks = bootstrap_cif(c.time, c.code, HORIZONS, BLOCK_SEED[name], clusters=c.entry_ts)
        other = lifelines_cif(c.time, c.code, HORIZONS)
        for lab, _ in OUTCOMES:
            r[lab]["cif_ci_lifelines"] = other[lab]
            r[lab]["cif_ci_bootstrap"] = boot[lab]
            r[lab]["cif_ci_block_bootstrap"] = {
                n: {**cell, "clusters": int(c.entry_ts.nunique()),
                    "se_ratio": (cell["se"] / r[lab]["cif_ci"][n]["se"]
                                 if r[lab]["cif_ci"][n]["se"] > 0 else None),
                    "clusters_with_outcome": int(c[(c.code == dict(OUTCOMES)[lab]) & (
                        c.time <= (r[lab]["cif_ci"][n]["days"] if n == "end" else float(n)))
                    ].entry_ts.nunique())}
                for n, cell in blocks[lab].items()}
        r["interval_method"] = {
            "variance": "delta method, Marubini-Valsecchi form", "transformation": "log(-log F)",
            "level": 0.95, "lifelines_version": LIFELINES_VERSION,
            "bootstrap": {"unit": "address", "replicates": BOOT_REPS, "seed": BOOT_SEED[name],
                          "interval": "percentile"},
            "block_bootstrap": {"unit": "first-freeze block", "replicates": BOOT_REPS,
                                "seed": BLOCK_SEED[name], "interval": "percentile"}}
        r["method_agreement"] = method_agreement(r, c)
        r["previous_cutoff_comparison"] = previous_cutoff_comparison(name, ev, previous, r, c)
        results.append(r)
        cohorts[name] = c
        c.to_csv(ROOT / f"results/lifecycle_cohort_{name.lower()}.csv", index=False)
        table = cohort_table(c, snap["timestamp"], CLUSTER_SEED[name])
        by_cohort["chains"][name] = {
            "snapshot_block": snap["block"], "snapshot": snap["timestamp"],
            "cohorts": table, "heterogeneity": heterogeneity(table),
            "censoring_check": censoring_check(c, snap["timestamp"], r, CLUSTER_SEED[name])}
    by_cohort["rules"]["interval_interpretation"] = INTERVAL_INTERPRETATION
    shared = {r["chain"]: {
        "pooled": {lab: {**r[lab]["cif_ci"][str(STANDARD_HORIZON)],
                         "block_bootstrap": r[lab]["cif_ci_block_bootstrap"][str(STANDARD_HORIZON)]}
                   for lab, _ in OUTCOMES},
        "pooled_bootstrap": {lab: r[lab]["cif_ci_bootstrap"][str(STANDARD_HORIZON)]
                             for lab, _ in OUTCOMES},
        "full_year": {lab: v["observed_among_entered_one_year_before"] for lab, v in
                      by_cohort["chains"][r["chain"]]["censoring_check"]["one_year"].items()}}
        for r in results}
    by_cohort["decomposition"] = decomposition(
        cohorts, {name: s["timestamp"] for name, s in snapshots.items()}, shared)

    write_report(results, by_cohort, snapshots)
    with open(ROOT / "results/lifecycle_survival.json", "w") as f:
        json.dump(results, f, indent=1, default=float)
    with open(ROOT / "results/lifecycle_by_cohort.json", "w") as f:
        json.dump(by_cohort, f, indent=1, default=float)
    print("[done] results/lifecycle_survival.md")
    for r in results:
        print(f"  {r['chain']}: n={r['n_addresses']} rel={r['n_released']} "
              f"des={r['n_destroyed']} cens={r['n_censored']} "
              f"CIF(rel,365)={interval(r['release']['cif_ci']['365'])} "
              f"CIF(des,365)={interval(r['destruction']['cif_ci']['365'])} "
              f"snapshot block {r['snapshot_block']}")


if __name__ == "__main__":
    main()

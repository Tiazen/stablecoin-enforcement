#!/usr/bin/env python3
"""Authorisation, disclosure and execution as separate clocks: the approval model and its tests.

Part 2 of the revision plan. Four clocks, measured from the issuer's coordination start:

    A  sufficient approvals available
    D  target first visible to a specified observer
    E  freeze executes
    W  = E - D, the observable exposure interval

What the on-chain record identifies is a CONFIRMED-LEDGER exposure interval. It does not
reveal the issuer's decision time, and it bounds actual disclosure from one side only:
mempool observation, incident reports and leaks can all make D earlier. Every statement
below is about the confirmed-ledger interval unless it says otherwise.

Stages
  --stage fetch      network. Ethereum multisig Submission/Confirmation/Execution logs and
                     Tron Confirmation events with signer identity. Resumable.
  --stage estimate   offline. Every number in results/timing_model.{md,json}.
  --stage all        both.

Usage
  set -a; . ./.env.local; set +a
  python3 scripts/approval_model.py --stage all

Outputs
  data/eth_multisig_events.csv          Submission/Confirmation/Execution/ExecutionFailure
                                        /Revocation, one row per log, with signer
  data/tron_multisig_confirmations.csv  Tron Confirmation events with signer
  results/timing_model.json             machine-readable estimates
  results/timing_model.md               the report
  results/approval_signers.csv          per-signer response-rate estimates
"""
import argparse
import csv
import json
import math
import os
import random
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

import numpy as np
from scipy import optimize as sopt
from scipy import stats as sps
from scipy.special import gammaln

ETH_MULTISIG = "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828"
ETH_START_BLOCK = 0  # the wallet predates USDT, so its earliest proposals sit below the
#                       start block the retired sidecar fetcher used
ETH_API = "https://api.etherscan.io/v2/api?chainid=1"
TRON_MULTISIG = "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"
TRON_EVENTS = "https://api.trongrid.io/v1/contracts/{addr}/events"

# ConsenSys MultiSigWallet event topics. Confirmation and Revocation index the signer in
# topic1 and the transactionId in topic2; Submission/Execution index only transactionId.
ETH_TOPICS = {
    "Submission": "0xc0ba8fe4b176c1714197d43b9cc6bcf797a4a7461c5fe8d0ef6e184ae7601e51",
    "Confirmation": "0x4a504a94899432a9846e1aa406dceb1bcfd538bb839071d49d1e5e23f5be30ef",
    "Execution": "0x33e13ecb54c3076d8e8bb8c2881800a4d972b792045ffae98fdf46df365fed75",
    "ExecutionFailure": "0x526441bb6c1aba3c9a4a6ca1d6545da9c2333c8c48343ef398eb858d72b79236",
    "Revocation": "0xf6a317157440607f36269043eb55f1287a5a19ba2216afeab88cd46cbcfb88e9",
    "OwnerAddition": "0xf39e6e1eb0edcf53c221607b54b00cd28f3196fed0a24994dc308b8f611b682d",
    "OwnerRemoval": "0x8001553a916ef2f495d26a907cc54d96ed840d7bda71e73194bf5a9df7a76b90",
    "RequirementChange": "0xa3f1ee9126a074d9326c682f561767f710e927faa811f7a99829d49dc421797a",
}
# Confirmation/Revocation index (signer, transactionId); the owner events index the owner
# alone; Submission/Execution index only transactionId. RequirementChange indexes nothing.
ETH_SIGNER_EVENTS = {"Confirmation", "Revocation"}
ETH_OWNER_EVENTS = {"OwnerAddition", "OwnerRemoval"}
ETH_NO_ID_EVENTS = {"OwnerAddition", "OwnerRemoval", "RequirementChange"}

ETH_EVENTS_CSV = "data/eth_multisig_events.csv"
TRON_CONF_CSV = "data/tron_multisig_confirmations.csv"
ETH_FIELDS = ["event", "tx_id", "signer", "block", "ts", "tx_hash", "log_index"]
TRON_FIELDS = ["event", "tx_id", "signer", "block", "ts", "tx_hash", "event_index"]

THRESHOLD = {"eth": 3, "tron": 2}
N_SIGNERS = {"eth": 6, "tron": 3}


# Live getOwners() reads. The owner set at any earlier point in the log order is
# reconstructed by walking the OwnerAddition/OwnerRemoval log backwards from here; see
# owner_timeline. check_inputs re-validates the result against the confirmation history on
# every run, so a stale list here fails loudly rather than biasing an estimate.
ETH_OWNERS_NOW = ["0xac3b242e2e561da9f4ce34746e67d004e6341fa0",
                  "0xee5207d3c88562fc814496af0845b34cfd4afc8c",
                  "0x61d5a4d5bd270e59e9320243e574288e2a199fed",
                  "0x25bb61643e4881147e6aabb65e6dd45cf2904155",
                  "0x4096a34e582664f969753b34da6e72d55b3c85c1",
                  "0x4d915dd2c56814bd3db51a1da35b302bcc9c8973"]
TRON_OWNERS_NOW = ["0xfa3399ace9617533cd16e7b70e71c09372e6eee9",
                   "0x66426c7ac3d98b29191063833345b6bc540d7278",
                   "0xa89ae0805bbc6b0d7912d7103f216f3f2ff04f97"]
BLOCK_S = {"eth": 12, "tron": 3}

# --------------------------------------------------------------------------- fetch stage

def eth_api(params, key, retries=6):
    url = f"{ETH_API}&" + urllib.parse.urlencode({**params, "apikey": key})
    for i in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=45) as r:
                d = json.loads(r.read())
            if d.get("status") == "0" and "rate limit" in str(d.get("result", "")).lower():
                time.sleep(1 + i)
                continue
            return d
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(2 + 2 * i)
    return {}


def fetch_eth_events(key):
    """Page getLogs over the multisig, deduplicating on (tx_hash, log_index).

    Etherscan caps a response at 1000 logs and a block can straddle that boundary, so a
    paginator that resumes from last_block + 1 silently drops the rest of the boundary
    block -- the fault corrected in scripts/fetch_eth_events.py and once present in the
    Submission/Execution sidecars, which came up short against the on-chain
    transactionCount(). Resume from the last block SEEN and let the dedupe key absorb the
    overlap. check_inputs turns the same fault into a hard failure downstream by requiring
    a dense proposal id space, so the count is asserted rather than annotated.
    """
    tip = int(eth_api({"module": "proxy", "action": "eth_blockNumber"}, key).get("result", "0x0"), 16)
    if not tip:
        sys.exit("cannot resolve chain tip")
    rows, seen = [], set()
    if os.path.exists(ETH_EVENTS_CSV):
        with open(ETH_EVENTS_CSV) as f:
            rows = list(csv.DictReader(f))
        seen = {(r["event"], r["tx_hash"], r["log_index"]) for r in rows}
    for name, topic0 in ETH_TOPICS.items():
        done = [int(r["block"]) for r in rows if r["event"] == name]
        frm = max(done) if done else ETH_START_BLOCK
        added = 0
        while frm <= tip:
            d = eth_api({"module": "logs", "action": "getLogs", "address": ETH_MULTISIG,
                         "topic0": topic0, "fromBlock": frm, "toBlock": tip,
                         "page": 1, "offset": 1000}, key)
            res = d.get("result")
            if not isinstance(res, list):
                print(f"  {name}: stop at {frm}: {d.get('message')} {res}", flush=True)
                break
            for lg in res:
                li = lg.get("logIndex") or "0x0"
                li = int(li, 16) if li not in ("0x", "") else 0
                k = (name, lg["transactionHash"], str(li))
                if k in seen:
                    continue
                seen.add(k)
                topics = lg["topics"]
                signer, tx_id = "", ""
                if name in ETH_SIGNER_EVENTS:
                    signer = "0x" + topics[1][-40:]
                    tx_id = int(topics[2], 16)
                elif name in ETH_OWNER_EVENTS:
                    signer = "0x" + topics[1][-40:]
                elif name == "RequirementChange":
                    tx_id = int(lg["data"], 16)  # the new threshold, not a proposal id
                else:
                    tx_id = int(topics[1], 16)
                rows.append({"event": name, "tx_id": tx_id, "signer": signer,
                             "block": int(lg["blockNumber"], 16),
                             "ts": int(lg["timeStamp"], 16),
                             "tx_hash": lg["transactionHash"], "log_index": li})
                added += 1
            if len(res) < 1000:
                break
            last = int(res[-1]["blockNumber"], 16)
            frm = last if last > frm else last + 1
            time.sleep(0.22)
        print(f"  {name}: +{added} (total {sum(1 for r in rows if r['event'] == name)})", flush=True)
    rows.sort(key=lambda r: (int(r["block"]), int(r["log_index"])))
    with open(ETH_EVENTS_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ETH_FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"{ETH_EVENTS_CSV}: {len(rows)} logs {dict(Counter(r['event'] for r in rows))}", flush=True)


def tron_page(key, event_name, fingerprint=None, min_ts=None, retries=6):
    p = {"limit": 200, "order_by": "block_timestamp,asc", "event_name": event_name}
    if fingerprint:
        p["fingerprint"] = fingerprint
    if min_ts:
        p["min_block_timestamp"] = min_ts
    url = TRON_EVENTS.format(addr=TRON_MULTISIG) + "?" + urllib.parse.urlencode(p)
    req = urllib.request.Request(url, headers={"TRON-PRO-API-KEY": key})
    for i in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(r.read())
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(1.5 * (i + 1))
    return {}


def fetch_tron_confirmations(key):
    """Tron Confirmation events carry the signer in `result.sender`; the frozen
    data/tron_multisig_events.csv dropped it, and dropped the owner of each OwnerAddition
    and OwnerRemoval with it, so the eligible signer set at each proposal is not
    recoverable from that file. Fingerprint pagination, resumed from the last
    block_timestamp SEEN (not the next millisecond) and deduplicated on
    (transaction_id, event_index), so a page boundary inside a block cannot lose a log."""
    want = {"Confirmation": "sender", "Revocation": "sender",
            "OwnerAddition": "owner", "OwnerRemoval": "owner"}
    rows, seen = [], set()
    if os.path.exists(TRON_CONF_CSV):
        with open(TRON_CONF_CSV) as f:
            rows = list(csv.DictReader(f))
        seen = {(r["event"], r["tx_hash"], r["event_index"]) for r in rows}
    for name, who in want.items():
        min_ts = max((int(r["ts"]) * 1000 for r in rows if r["event"] == name), default=None)
        fingerprint, added = None, 0
        while True:
            d = tron_page(key, name, fingerprint, min_ts)
            data = d.get("data") or []
            for e in data:
                k = (name, e.get("transaction_id"), str(e.get("event_index")))
                if k in seen:
                    continue
                seen.add(k)
                res = e.get("result") or {}
                rows.append({"event": name, "tx_id": res.get("transactionId", ""),
                             "signer": (res.get(who) or "").lower(),
                             "block": e.get("block_number"),
                             "ts": (e.get("block_timestamp") or 0) // 1000,
                             "tx_hash": e.get("transaction_id"),
                             "event_index": e.get("event_index")})
                added += 1
            fingerprint = (d.get("meta") or {}).get("fingerprint")
            if not data or not fingerprint:
                break
            if added % 4000 < 200:
                print(f"  tron {name} {added}...", flush=True)
            time.sleep(0.13)
        print(f"  {name}: +{added} "
              f"(total {sum(1 for r in rows if r['event'] == name)})", flush=True)
    rows.sort(key=lambda r: (int(r["ts"]), int(r["event_index"])))
    with open(TRON_CONF_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TRON_FIELDS)
        w.writeheader()
        w.writerows(rows)
    confs = [r for r in rows if r["event"] == "Confirmation"]
    print(f"{TRON_CONF_CSV}: {len(rows)} logs, {len(confs)} confirmations, "
          f"{len({r['signer'] for r in confs})} distinct signers", flush=True)


# ------------------------------------------------------------------- offline estimate stage

def rows_of(path, required=True):
    if not os.path.exists(path):
        if required:
            sys.exit(f"missing input: {path} (run --stage fetch, or the pipeline stage that writes it)")
        return []
    with open(path) as f:
        return list(csv.DictReader(f))


def med(a):
    """Median with the averaged-middle convention, so every window figure here agrees
    with results/outputs.json rather than differing by one order statistic."""
    return float(np.median(a)) if len(a) else None


def qs(a, ps=(0.1, 0.25, 0.5, 0.75, 0.9)):
    if not len(a):
        return {}
    return {f"p{int(p * 100)}": float(np.percentile(a, p * 100)) for p in ps}


def ordkey(r):
    """Total order on multisig logs: (block, log index). NEVER the timestamp. A submission,
    its own first confirmation, a threshold change and an execution can all share one
    timestamp -- proposal 11 has exactly that shape, and ordering it on ts applies the
    RequirementChange the proposal itself emitted to the proposal that emitted it."""
    b = int(float(r.get("block") or 0))
    i = int(float(r.get("log_index") or r.get("event_index") or 0))
    return b * (1 << 20) + min(i, (1 << 20) - 1)


def owner_timeline(events, current, initial_threshold):
    """Owner set and threshold in force at every point in the log order, reconstructed by
    walking the OwnerAddition/OwnerRemoval/RequirementChange log backwards from the live
    getOwners() read. The ConsenSys constructor sets the initial owners without emitting an
    event, so the initial set is not directly observable and must be recovered this way."""
    ev = sorted(events, key=ordkey)
    owners = set(current)
    for r in reversed(ev):
        if r["event"] == "OwnerAddition":
            owners.discard(r["signer"])
        elif r["event"] == "OwnerRemoval":
            owners.add(r["signer"])
    thr = initial_threshold
    tl = [(-1, frozenset(owners), thr, 0)]
    for r in ev:
        if r["event"] == "OwnerAddition":
            owners = owners | {r["signer"]}
        elif r["event"] == "OwnerRemoval":
            owners = owners - {r["signer"]}
        elif r["event"] == "RequirementChange":
            thr = int(r["tx_id"])
        else:
            continue
        tl.append((ordkey(r), frozenset(owners), thr, int(float(r["ts"]))))
    return tl


def state_at(tl, key):
    """Owner set and threshold in force at log-order position `key`."""
    best = tl[0]
    for row in tl:
        if row[0] <= key:
            best = row
        else:
            break
    return best[1], best[2]


def load_proposals(chain):
    """One record per multisig proposal: submission, ordered confirmations with signer,
    execution. Returns (proposals, owner timeline, snapshot ts).

    Tron's Submission/Execution stream and its signer-level Confirmation stream are two
    files pulled at two moments, so the analysis horizon is the EARLIER of the two chain
    tips they reach. Without that cut the newest proposals appear with confirmations and no
    submission, which is a snapshot artefact and not a fetch fault; keeping them would put
    a partially observed proposal in the same likelihood as a complete one."""
    if chain == "eth":
        ev = rows_of(ETH_EVENTS_CSV)
        cur, thr0 = ETH_OWNERS_NOW, 1
        conf_src = [r for r in ev if r["event"] == "Confirmation"]
        own_src = [r for r in ev if r["event"] in
                   ("OwnerAddition", "OwnerRemoval", "RequirementChange")]
    else:
        ev = rows_of("data/tron_multisig_events.csv")
        aux = rows_of(TRON_CONF_CSV)
        cur, thr0 = TRON_OWNERS_NOW, 2
        conf_src = [r for r in aux if r["event"] == "Confirmation"]
        own_src = [r for r in aux if r["event"] in ("OwnerAddition", "OwnerRemoval")]
        for r in ev:  # the frozen Tron file names the proposal column differently
            r["tx_id"] = r.get("tx_id_param", "")
    horizon = min(max(int(float(r["ts"])) for r in ev),
                  max((int(r["ts"]) for r in conf_src), default=1 << 62))
    ev = [r for r in ev if int(float(r["ts"])) <= horizon]
    conf_src = [r for r in conf_src if int(r["ts"]) <= horizon]
    tl = owner_timeline(own_src, cur, thr0)
    P = {}

    def slot(t):
        return P.setdefault(t, {"sub": None, "sub_k": None, "sub_hash": "", "conf": [],
                                "exec": None, "exec_k": None, "exec_hash": "",
                                "fail": 0, "rev": 0, "rev_ev": []})
    for r in ev:
        t = str(r.get("tx_id", ""))
        if t == "":
            continue
        ts, ok = int(float(r["ts"])), ordkey(r)
        p = slot(t)
        if r["event"] == "Submission":
            if p["sub_k"] is None or ok < p["sub_k"]:
                p["sub"], p["sub_k"], p["sub_hash"] = ts, ok, r["tx_hash"]
        elif r["event"] == "Execution":
            if p["exec_k"] is None or ok < p["exec_k"]:
                p["exec"], p["exec_k"], p["exec_hash"] = ts, ok, r["tx_hash"]
        elif r["event"] == "ExecutionFailure":
            p["fail"] += 1
        elif r["event"] == "Revocation":
            p["rev"] += 1
            p["rev_ev"].append((ts, (r.get("signer") or ""), ok))
        elif r["event"] == "Confirmation" and chain == "eth":
            p["conf"].append((ts, r["signer"], r["tx_hash"], int(r["block"]), ok))
    if chain == "tron":
        for r in aux:
            if int(r["ts"]) > horizon or str(r["tx_id"]) == "":
                continue
            p = slot(str(r["tx_id"]))
            ok = ordkey(r)
            if r["event"] == "Confirmation":
                p["conf"].append((int(r["ts"]), r["signer"], r["tx_hash"],
                                  int(r["block"]), ok))
            elif r["event"] == "Revocation":
                p["rev"] += 1
                p["rev_ev"].append((int(r["ts"]), r["signer"], ok))
    for t in [t for t, p in P.items() if p["sub"] is None]:
        del P[t]  # beyond the horizon of the submission stream
    for p in P.values():
        p["conf"].sort(key=lambda c: c[4])
        p["rev_ev"].sort(key=lambda c: c[2])
    return P, tl, horizon


def freeze_ids(chain, P):
    """Proposals that executed a blacklisting. A blacklist takes effect inside the multisig
    execution transaction, so the AddedBlackList log shares its hash. Derived here from the
    blacklist event census rather than from results/eth_windows_derived.csv, so this file
    depends on no artefact another stage is rebuilding, and so the population is the full
    census rather than whatever a paginator happened to pair."""
    src = ("data/eth_added.csv", "added") if chain == "eth" else \
          ("data/tron_blacklist_events.csv", "AddedBlackList")
    by_hash = {}
    for t, p in P.items():
        if p["exec_hash"]:
            by_hash.setdefault(p["exec_hash"].lower(), t)
    out, total, unpaired = set(), 0, 0
    for r in rows_of(src[0]):
        if chain == "tron" and r.get("event") != "AddedBlackList":
            continue
        total += 1
        h = (r.get("tx_hash") or "").lower()
        if h in by_hash:
            out.add(by_hash[h])
        else:
            unpaired += 1
    return out, {"blacklist_events": total, "proposals_matched": len(out),
                 "events_unpaired": unpaired}


def decompose(P, tl, ids=None):
    """Split every completed window into the wait for the second approval, the wait for the
    remaining k-2, and the execution lag. Execution is atomic with the quorum-completing
    confirmation in this contract, so the third component is the one that can be zero."""
    out = {"rows": [], "n_mix": Counter(), "k_mix": Counter()}
    for t, p in P.items():
        if ids is not None and t not in ids:
            continue
        if p["sub"] is None or p["exec"] is None:
            continue
        owners, k = state_at(tl, p["sub_k"])
        c, s0 = p["conf"], p["sub"]
        if k < 2 or len(c) < max(k, 2):
            continue
        qr = quorum_time(p, tl)
        if qr is None:
            continue
        qa, qkey = qr
        qc = next((cc for cc in c if cc[4] == qkey), None)
        second = c[1]
        if qa < second[0]:
            continue
        out["n_mix"][len(owners)] += 1
        out["k_mix"][k] += 1
        out["rows"].append({"id": t, "s": s0, "n": len(owners), "k": k,
                            "w": p["exec"] - s0, "g1": c[1][0] - s0,
                            "gk": qa - second[0], "L": p["exec"] - qa,
                            "sub_signer": c[0][1], "second": c[1][1],
                            "same_block_k": int(k >= 3 and qc is not None and qc[3] == second[3]),
                            "exec_in_kth_tx": int(qc is not None and p["exec_hash"].lower() == qc[2].lower()),
                            "unchanged_workflow": not any(
                                p["sub_k"] < row[0] <= qkey for row in tl)
                                and not any(r[2] <= qkey for r in p["rev_ev"])})
    return out


def quorum_time(p, tl):
    """First point at which the proposal is CONFIRMED in the contract's sense: the number of
    standing confirmations held by CURRENT owners reaches the CURRENT threshold.

    Three mechanisms make this different from counting confirmations. `revokeConfirmation`
    withdraws an approval. A `RequirementChange` can raise the threshold under a pending
    proposal -- and proposal 11's own execution emits the change that would have blocked it,
    which is why the timeline is keyed on (block, log_index) and never on the timestamp. And
    `isConfirmed` counts confirmations only from addresses in the CURRENT owner list, so an
    OwnerRemoval silently destroys that owner's standing approval on every pending proposal:
    a group of Ethereum proposals pending across the 2021 owner change fell back below
    quorum with no revocation emitted, and executed only when a further owner confirmed.
    The count of those and of every other case is computed, not annotated -- see
    results/timing_model.json. Returns (ts, key) or None."""
    marks = [(c[4], "c", c[1], c[0]) for c in p["conf"]]
    marks += [(r[2], "r", r[1], r[0]) for r in p["rev_ev"]]
    marks += [(row[0], "g", None, row[3]) for row in tl if row[0] > p["sub_k"]]
    marks.sort(key=lambda m: (m[0], {"g": 0, "r": 1, "c": 2}[m[1]]))
    held = set()
    for key, kind, sg, ts in marks:
        if kind == "c":
            held.add(sg)
        elif kind == "r":
            held.discard(sg)
        owners, thr = state_at(tl, key)
        if len(held & owners) >= thr:
            return ts, key
    return None


def risk_records(P, tl, snapshot, ids=None, cutoff=None, stop_at_change=False,
                 horizon_s=None):
    """Replay signer risk spells up to first standing quorum or observation end.

    An unsigned owner enters on addition, exits on removal, and re-enters after revoking
    an approval. Confirmations remain stored across owner changes, as in isConfirmed.
    `stop_at_change` defines the separate fixed-state forecasting target: censor at the
    first owner/threshold/revocation change instead of using unknown future governance.
    Every model then predicts the same duration with the same administrative horizon.
    No proposal is dropped because it later changes governance or fails to complete.
    """
    recs, props = [], []
    for t, p in P.items():
        if ids is not None and t not in ids:
            continue
        s0 = p["sub"]
        limit = snapshot if cutoff is None else min(snapshot, cutoff)
        if s0 > limit or (cutoff is not None and s0 >= cutoff):
            continue
        owners, k = state_at(tl, p["sub_k"])
        if not p["conf"]:
            raise ValueError(f"proposal {t} has no submitter confirmation")
        submitter = p["conf"][0][1]
        if submitter not in owners:
            continue
        elig = sorted(owners - {submitter})
        qres = quorum_time(p, tl)
        reason = "cutoff" if cutoff is not None else "snapshot"
        if horizon_s is not None and s0 + horizon_s < limit:
            limit, reason = s0 + horizon_s, "forecast_horizon"
        changes = [(row[0], row[3]) for row in tl if row[0] > p["sub_k"]]
        changes += [(r[2], r[0]) for r in p["rev_ev"] if r[2] > p["sub_k"]]
        change = min(changes, default=None)
        endkey = math.inf
        if stop_at_change and change is not None and change[1] <= limit:
            endkey, limit = change
            reason = "workflow_change"
        followup = max(0.0, limit - s0)
        reached = qres is not None and qres[0] <= limit and qres[1] < endkey
        if reached:
            endts, endkey = qres
            reason = "quorum"
        else:
            endts = limit
        q = max(0.0, endts - s0)
        observed_conf = [c for c in p["conf"]
                         if c[0] <= endts and c[4] <= endkey]
        observed_rev = [r for r in p["rev_ev"]
                        if r[0] <= endts and r[2] < endkey]
        rel = [c[0] - s0 for c in observed_conf]
        props.append({"id": t, "s": s0, "q": float(q), "reached": reached,
                      "n": len(owners), "k": k, "submitter": submitter, "elig": elig,
                      "order": [c[1] for c in observed_conf[1:k]],
                      "gaps": [rel[j] - rel[j - 1] for j in range(1, min(k, len(rel)))],
                      "revocations": len(observed_rev), "exec_failures": p["fail"],
                      "revoked_signers": sorted({r[1] for r in observed_rev}),
                      "followup_s": followup, "censor_reason": reason})
        if k < 2 or not elig:
            continue
        held = {submitter}
        active = {sg: s0 for sg in elig}

        def close(sg, ts, event):
            start = active.pop(sg)
            recs.append({"id": t, "signer": sg, "s": start,
                         "proposal_s": s0, "x": float(max(0, ts - start)), "ev": event})

        marks = [(c[4], "c", c[1], c[0]) for c in observed_conf[1:]]
        marks += [(r[2], "r", r[1], r[0]) for r in observed_rev]
        marks += [(row[0], "g", None, row[3]) for row in tl
                  if p["sub_k"] < row[0] < endkey and row[3] <= endts]
        for key, kind, sg, ts in sorted(marks):
            if kind == "c":
                if sg in active:
                    close(sg, ts, 1)
                held.add(sg)
            elif kind == "r":
                held.discard(sg)
            current, _ = state_at(tl, key)
            eligible = current - held
            for old in sorted(set(active) - eligible):
                close(old, ts, 0)
            for new in sorted(eligible - set(active)):
                active[new] = ts
        for sg in sorted(active):
            close(sg, endts, 0)
    return recs, props


# Calendar buckets: three-hour UTC blocks crossed with weekday/weekend. 16 multipliers is
# enough to express a working-hours pattern without fitting 168 hour-of-week cells.
N_CAL = 16


def cal_bucket(ts):
    u = time.gmtime(int(ts))
    return (u.tm_hour // 3) + (8 if u.tm_wday >= 5 else 0)


_WEEK = 7 * 24 * 3600
_WEEK_SEC = None


def _week_vector():
    """Seconds per calendar bucket in one full week. Phase-independent, so it closes the
    whole-week part of any interval in one multiply."""
    global _WEEK_SEC
    if _WEEK_SEC is None:
        v = np.zeros(N_CAL)
        for h in range(_WEEK // 3600):
            v[cal_bucket(h * 3600)] += 3600.0
        _WEEK_SEC = v
    return _WEEK_SEC


def cal_exposure(t0, t1):
    """Seconds spent in each calendar bucket over [t0, t1). Whole weeks are closed-form and
    the remainder walks at most 168 hourly cells."""
    out = np.zeros(N_CAL)
    if t1 <= t0:
        return out
    span = int(t1) - int(t0)
    weeks, rem = divmod(span, _WEEK)
    out += weeks * _week_vector()
    t = int(t0) + weeks * _WEEK
    while rem > 0:
        step = min(rem, 3600 - (t % 3600))
        out[cal_bucket(t)] += step
        t += step
        rem -= step
    return out


def fit_m0(recs):
    d = sum(r["ev"] for r in recs)
    T = sum(r["x"] for r in recs)
    mu = d / T if T > 0 else 0.0
    return {"mu": mu, "d": d, "T": T}


def ll_m0(recs, par):
    mu = par["mu"]
    if mu <= 0:
        return -np.inf
    return sum(r["ev"] * math.log(mu) - mu * r["x"] for r in recs)


def fit_m1(recs, signers):
    d = defaultdict(float)
    T = defaultdict(float)
    for r in recs:
        d[r["signer"]] += r["ev"]
        T[r["signer"]] += r["x"]
    floor = 1e-12
    mu = {s: (d[s] / T[s] if T[s] > 0 and d[s] > 0 else floor) for s in signers}
    return {"mu": mu, "d": dict(d), "T": dict(T)}


def ll_m1(recs, par):
    mu = par["mu"]
    tot = 0.0
    for r in recs:
        m = mu.get(r["signer"], 1e-12)
        tot += r["ev"] * math.log(m) - m * r["x"]
    return tot


def _pack(recs, signers):
    """Flat arrays for the frailty likelihood: proposal id, signer index, exposure, event."""
    sidx = {s: i for i, s in enumerate(signers)}
    gidx = {}
    g, j, x, e = [], [], [], []
    for r in recs:
        g.append(gidx.setdefault(r["id"], len(gidx)))
        j.append(sidx[r["signer"]])
        x.append(r["x"])
        e.append(r["ev"])
    return (np.array(g), np.array(j), np.array(x, dtype=float),
            np.array(e, dtype=float), len(gidx))


def _ll_frailty(th, g, j, x, e, ng):
    mu = np.exp(th[:-1])
    a = math.exp(th[-1])
    rate = mu[j]
    H = np.bincount(g, weights=rate * x, minlength=ng)
    D = np.bincount(g, weights=e, minlength=ng)
    tot = float(np.dot(e, np.log(rate)))
    tot += float(np.sum(gammaln(a + D) - gammaln(a) + a * math.log(a)
                        - (a + D) * np.log(a + H)))
    return tot


def fit_m2(recs, signers):
    """Per-signer rates with a proposal-level Gamma(a, a) frailty: mu_{s,t} = mu_s * Z_t,
    E[Z] = 1. Z couples the eligible owners of one proposal, which is the canonical
    correlated-response alternative; a -> infinity recovers M1.

    Zero-exposure proposals with events can make this continuous-density likelihood
    unbounded. Optimizer success alone is not evidence of a finite global MLE.
    timing_robustness.py diagnoses that condition and fits finite-resolution target
    probabilities directly; this function retains the original comparison procedure.
    """
    g, j, x, e, ng = _pack(recs, signers)
    m1 = fit_m1(recs, signers)
    x0 = np.array([math.log(max(m1["mu"][s], 1e-12)) for s in signers] + [0.0])
    res = sopt.minimize(lambda th: -_ll_frailty(th, g, j, x, e, ng), x0,
                        method="L-BFGS-B", options={"maxiter": 4000, "maxfun": 40000})
    return {"mu": dict(zip(signers, np.exp(res.x[:-1]))),
            "a": float(math.exp(res.x[-1])), "conv": bool(res.success)}


def ll_m2(recs, par, signers):
    if not recs:
        return 0.0
    g, j, x, e, ng = _pack(recs, signers)
    th = np.array([math.log(max(par["mu"].get(s, 1e-12), 1e-300)) for s in signers]
                  + [math.log(par["a"])])
    return _ll_frailty(th, g, j, x, e, ng)


def fit_m3(recs, signers, iters=200):
    """Per-signer rates times a calendar multiplier c_b on three-hour UTC blocks crossed
    with weekday/weekend. Alternating closed-form MLE; c is normalised to unit
    exposure-weighted mean so mu_s stays interpretable as a per-hour rate."""
    exp_sb = {s: np.zeros(N_CAL) for s in signers}
    ev_b = np.zeros(N_CAL)
    ev_s = defaultdict(float)
    for r in recs:
        exp_sb[r["signer"]] += cal_exposure(r["s"], r["s"] + r["x"])
        if r["ev"]:
            ev_b[cal_bucket(r["s"] + r["x"])] += 1
            ev_s[r["signer"]] += 1
    c = np.ones(N_CAL)
    mu = {s: 1e-9 for s in signers}
    for _ in range(iters):
        for s in signers:
            den = float(np.dot(c, exp_sb[s]))
            mu[s] = ev_s[s] / den if den > 0 and ev_s[s] > 0 else 1e-12
        den_b = np.zeros(N_CAL)
        for s in signers:
            den_b += mu[s] * exp_sb[s]
        with np.errstate(divide="ignore", invalid="ignore"):
            c_new = np.where(den_b > 0, ev_b / np.maximum(den_b, 1e-300), 1.0)
        c_new = np.clip(c_new, 1e-6, 1e6)
        tot = sum(float(exp_sb[s].sum()) for s in signers)
        wts = np.zeros(N_CAL)
        for s in signers:
            wts += exp_sb[s]
        scale = float(np.dot(wts, c_new) / tot) if tot > 0 else 1.0
        c_new = c_new / scale
        for s in signers:
            mu[s] *= scale
        if np.max(np.abs(c_new - c)) < 1e-10:
            c = c_new
            break
        c = c_new
    return {"mu": mu, "c": c.tolist()}


def ll_m3(recs, par):
    mu, c = par["mu"], np.asarray(par["c"])
    tot = 0.0
    for r in recs:
        m = mu.get(r["signer"], 1e-12)
        H = m * float(np.dot(c, cal_exposure(r["s"], r["s"] + r["x"])))
        tot += -H
        if r["ev"]:
            tot += math.log(m * c[cal_bucket(r["s"] + r["x"])])
    return tot


def fit_m4(props, signers):
    """Relay model. Approvals are collected in sequence, not raced for: the m-th outstanding
    approval waits Exp(nu_m) from the (m-1)-th, and WHICH owner supplies it is a separate
    Plackett-Luce draw with weights w over the owners not yet signed. The race models tie
    timing and identity together (the fastest eligible owner wins); this one does not, which
    is what the observed fixed proposer/co-signer roles look like."""
    idx = {s: i for i, s in enumerate(signers)}
    steps = []          # (position, gap, censored)
    picks = []          # (chosen index, [candidate indices])
    for p in props:
        rem = [s for s in p["elig"]]
        for m, g in enumerate(p["gaps"]):
            steps.append((m, float(g), 0))
            if m < len(p["order"]):
                ch = p["order"][m]
                picks.append((idx[ch], [idx[s] for s in rem]))
                if ch in rem:
                    rem.remove(ch)
        if not p["reached"]:
            done = sum(p["gaps"])
            steps.append((len(p["gaps"]), float(p["q"] - done), 1))
    npos = max(m for m, _g, _c in steps) + 1
    nu = []
    for m in range(npos):
        d = sum(1 for mm, _g, c in steps if mm == m and not c)
        T = sum(g for mm, g, _c in steps if mm == m)
        nu.append(d / T if T > 0 and d > 0 else 1e-12)

    def nll_w(lw):
        w = np.exp(np.concatenate([[0.0], np.clip(lw, -25.0, 25.0)]))
        tot = 0.0
        for ch, cand in picks:
            s = float(np.sum(w[cand]))
            tot += math.log(max(w[ch], 1e-300)) - math.log(max(s, 1e-300))
        return -tot

    lw0 = np.zeros(len(signers) - 1)
    res = sopt.minimize(nll_w, lw0, method="L-BFGS-B",
                        bounds=[(-25.0, 25.0)] * len(lw0), options={"maxiter": 2000})
    w = np.exp(np.concatenate([[0.0], np.clip(res.x, -25.0, 25.0)]))
    w = w / w.sum()
    return {"nu": nu, "w": dict(zip(signers, w.tolist())), "conv": bool(res.success)}


def ll_m4(props, par, signers):
    idx = {s: i for i, s in enumerate(signers)}
    nu, w = par["nu"], np.array([par["w"].get(s, 1e-12) for s in signers])
    tot = 0.0
    for p in props:
        rem = [s for s in p["elig"]]
        for m, g in enumerate(p["gaps"]):
            r = nu[m] if m < len(nu) else nu[-1]
            tot += math.log(max(r, 1e-300)) - r * g
            if m < len(p["order"]):
                ch = p["order"][m]
                cand = [idx[s] for s in rem]
                tot += math.log(max(w[idx[ch]], 1e-300)) - math.log(max(float(np.sum(w[cand])), 1e-300))
                if ch in rem:
                    rem.remove(ch)
        if not p["reached"]:
            m = len(p["gaps"])
            r = nu[m] if m < len(nu) else nu[-1]
            tot += -r * (p["q"] - sum(p["gaps"]))
    return tot


# ---------------------------------------------------------------- one prediction target
#
# Target: T = on-chain approval delay, the interval from the public submission to the k-th
# STANDING approval. Scoring unit: the proposal. Every model below is scored on this one
# object with the same censoring, so their log-likelihoods are comparable, and none of them
# is allowed to see anything after the training cutoff.

def _os_terms(rates, j):
    """Survival and density of the j-th arrival among independent exponentials.

    Written as a small sum of exponentials rather than an order-statistic formula so
    heterogeneous rates are handled exactly. j <= 2 covers every threshold this wallet pair
    has ever used (k <= 3)."""
    r = np.asarray(rates, dtype=float)
    M = float(r.sum())
    if j <= 0:
        return [(0.0, 1.0)]          # degenerate: quorum at the submission
    if j == 1:
        return [(M, 1.0)]            # S = exp(-Mt)
    if j == 2:
        terms = [(M, 1.0 - len(r))]
        terms += [(M - float(x), 1.0) for x in r]
        return terms                 # S = sum_i coef_i * exp(-lambda_i t)
    raise ValueError(f"j = {j} not supported")


def os_surv(t, rates, j):
    if j <= 0:
        return 0.0 if t >= 0 else 1.0
    return sum(c * math.exp(-max(l, 0.0) * t) for l, c in _os_terms(rates, j))


def os_dens(t, rates, j):
    if j <= 0:
        return 0.0
    return sum(c * l * math.exp(-max(l, 0.0) * t) for l, c in _os_terms(rates, j))


def os_unit_mean(m, j):
    """E[T] * mu for m identical competitors and j needed arrivals."""
    return sum(1.0 / (m - i) for i in range(j))


def os_unit_median(m, j):
    """MEDIAN of T times mu for m identical competitors and j needed arrivals.

    A theoretical mean cannot be rejected by an empirical median, so the benchmark is also
    evaluated at its own median. P(fewer than j arrivals by t) = sum_{i<j} C(m,i) u^i
    (1-u)^(m-i) with u = 1 - exp(-mu t); solve that for 0.5 and invert."""
    if j <= 0:
        return 0.0

    def cdf_gap(u):
        return sum(math.comb(m, i) * u ** i * (1 - u) ** (m - i) for i in range(j)) - 0.5
    lo, hi = 1e-12, 1 - 1e-12
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if cdf_gap(mid) > 0:
            lo = mid
        else:
            hi = mid
    u = 0.5 * (lo + hi)
    return -math.log(1 - u)


def fit_b0(props, cutoff, window_days=365):
    """Historical issuer-and-period baseline: a lognormal on-chain approval delay fitted by
    censored MLE on the wallet's own recent history, with no workflow structure at all --
    no signers, no threshold, no owner set. This is the model the structural ones have to
    beat, and it is deliberately the strongest atheoretical option: it already knows the
    issuer's current operating tempo."""
    lo = cutoff - window_days * 86400
    sel = [p for p in props if lo <= p["s"] < cutoff and p["k"] >= 2]
    if len(sel) < 30:
        sel = [p for p in props if p["s"] < cutoff and p["k"] >= 2]
    t = np.array([max(p["q"], 1.0) for p in sel])
    e = np.array([1.0 if p["reached"] else 0.0 for p in sel])
    lt = np.log(t)

    def nll(th):
        mu, sg = th[0], math.exp(th[1])
        z = (lt - mu) / sg
        ll = np.where(e > 0, -np.log(sg * t) - 0.5 * z * z - 0.5 * math.log(2 * math.pi),
                      np.log(np.clip(sps.norm.sf(z), 1e-300, 1.0)))
        return -float(ll.sum())

    r = sopt.minimize(nll, [float(lt.mean()), math.log(max(lt.std(), 0.5))],
                      method="Nelder-Mead", options={"xatol": 1e-8, "fatol": 1e-8,
                                                     "maxiter": 8000})
    return {"mu": float(r.x[0]), "sigma": float(math.exp(r.x[1])), "n_train": len(sel),
            "window_days": window_days}


def gamma_order_sf(t, rates, j, shape):
    """Exact Gamma(shape, rate=shape) mixture; quadrature loses its heavy tail."""
    if shape <= 0:
        raise ValueError("frailty shape must be positive")
    terms = _os_terms(rates, j)
    S = math.fsum(c * (shape / (shape + lam * t)) ** shape for lam, c in terms)
    f = math.fsum(c * lam * (shape / (shape + lam * t)) ** (shape + 1)
                  for lam, c in terms)
    return min(1.0, max(S, 1e-300)), max(f, 1e-300)


def pred_sf(model, par, p, t, clock=None):
    """(S(t), f(t)) for one proposal under one model. t in seconds since the submission."""
    j = p["k"] - 1
    if j <= 0:
        return None
    if model == "b0":
        if t <= 0:
            return 1.0, 0.0
        z = (math.log(t) - par["mu"]) / par["sigma"]
        S = float(sps.norm.sf(z))
        f = float(sps.norm.pdf(z)) / (par["sigma"] * t)
        return S, f
    if model == "q5":
        nu = par["nu"]
        rs = [max(nu[m] if m < len(nu) else nu[-1], 1e-300) for m in range(j)]
        if j == 1:
            return math.exp(-rs[0] * t), rs[0] * math.exp(-rs[0] * t)
        n1, n2 = rs[0], rs[1]
        if abs(n1 - n2) < 1e-15:
            n2 = n1 * (1 + 1e-9)
        S = (n2 * math.exp(-n1 * t) - n1 * math.exp(-n2 * t)) / (n2 - n1)
        f = n1 * n2 * (math.exp(-n1 * t) - math.exp(-n2 * t)) / (n2 - n1)
        return max(S, 1e-300), max(f, 1e-300)
    if model == "q1":
        rates = [par["mu"]] * len(p["elig"])
    else:
        rates = [max(par["mu"].get(s, 1e-12), 1e-12) for s in p["elig"]]
    if model == "q3":
        phi = clock.warped(p["s"] + t) - clock.warped(p["s"])
        c = clock.c[cal_bucket(p["s"] + t)]
        return (max(os_surv(phi, rates, j), 1e-300),
                max(os_dens(phi, rates, j) * c, 1e-300))
    if model == "q4":
        return gamma_order_sf(t, rates, j, par["a"])
    return max(os_surv(t, rates, j), 1e-300), max(os_dens(t, rates, j), 1e-300)


def score_target(props, model, par, clock=None):
    """Predictive log-likelihood of the on-chain approval delay, per proposal, with
    right-censoring. One target, one scoring unit, identical for every model."""
    ll, n, nev = 0.0, 0, 0
    for p in props:
        if p["k"] < 2:
            continue
        sf = pred_sf(model, par, p, max(p["q"], 1.0), clock)
        if sf is None:
            continue
        S, f = sf
        n += 1
        if p["reached"]:
            nev += 1
            ll += math.log(max(f, 1e-300))
        else:
            ll += math.log(max(S, 1e-300))
    return {"loglik": ll, "n": n, "n_resolved": nev,
            "loglik_per_proposal": ll / n if n else None}


def calibration(props, model, par, horizons, clock=None):
    """Full-cohort forecast calibration with product-limit treatment of censoring.

    Kaplan-Meier requires noninformative censoring; governance-triggered censoring need
    not satisfy that assumption, so counts and that limitation accompany every horizon.
    """
    rows = []
    for h in horizons:
        pred, obs, n = [], [], 0
        for p in props:
            if p["k"] < 2:
                continue
            sf = pred_sf(model, par, p, float(h), clock)
            if sf is None:
                continue
            n += 1
            pred.append(1.0 - sf[0])
        if n:
            sample = [p for p in props if p["k"] >= 2]
            groups = defaultdict(lambda: [0, 0])
            for p in sample:
                if p["q"] <= h:
                    groups[p["q"]][0 if p["reached"] else 1] += 1
            risk, survival = len(sample), 1.0
            for _t, (events, censored) in sorted(groups.items()):
                survival *= 1 - events / risk
                risk -= events + censored
            rows.append({"horizon_s": h, "n": n, "predicted": float(np.mean(pred)),
                         "observed": 1 - survival, "at_risk_after_horizon": risk,
                         "censored_by_horizon": sum(v[1] for v in groups.values()),
                         "method": "full-cohort Kaplan-Meier; assumes noninformative censoring"})
    return rows


def sim_quantiles(props, model, par, clock=None, reps=None, seed=None):
    """Deterministic quantiles of the equal-weight predictive mixture over proposals.

    Group identical owner states (and exact weekly phase for Q3), then invert the mean
    survival function once per quantile. This avoids simulated per-proposal inversions.
    Quantiles beyond the 30-day scoring horizon are explicitly model extrapolations.
    """
    groups = {}
    for p in props:
        if p["k"] < 2:
            continue
        phase = p["s"] % (7 * 86400) if model == "q3" else None
        key = (p["k"], tuple(p["elig"]), phase)
        if key not in groups:
            groups[key] = [p, 0]
        groups[key][1] += 1
    n = sum(count for _p, count in groups.values())
    if not n:
        return {"median_s": None, "p90_s": None}

    def sf(t):
        return math.fsum(count * pred_sf(model, par, p, t, clock)[0]
                         for p, count in groups.values()) / n

    def quantile(prob):
        lo, hi = 0.0, 60.0
        while sf(hi) > 1 - prob:
            hi *= 2
            if hi > 1000 * 365 * 86400:
                return None
        for _ in range(55):
            mid = (lo + hi) / 2
            if sf(mid) > 1 - prob:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2
    return {"median_s": quantile(0.5), "p90_s": quantile(0.9)}


QUANTILE_TOL = 1e-9  # a survival estimate this close to the level counts as on it


def observed_quantile(props, probability):
    """Product-limit quantile, retaining unresolved and governance-censored proposals.

    Where the estimate sits on the level between two events the quantile is the midpoint of
    that interval, the usual median of an even sample, not the end that rounding selects.
    """
    groups = defaultdict(lambda: [0, 0])
    for p in props:
        if p["k"] >= 2:
            groups[p["q"]][0 if p["reached"] else 1] += 1
    at_risk = sum(sum(v) for v in groups.values())
    level, survival, on_level_from = 1 - probability, 1.0, None
    for t, (events, censored) in sorted(groups.items()):
        if events and on_level_from is not None:
            return (on_level_from + float(t)) / 2
        if at_risk:
            survival *= 1 - events / at_risk
        if survival < level - QUANTILE_TOL:
            return float(t)
        if events and abs(survival - level) <= QUANTILE_TOL:
            on_level_from = float(t)
        at_risk -= events + censored
    return on_level_from



FORECAST_HORIZON_S = 30 * 86400


def compare_timing_models(P, tl, snapshot, cutoff):
    """Compare all six forecasts on matched cohorts, windows and scoring units."""
    tr_r, tr_p = risk_records(P, tl, snapshot, cutoff=cutoff, stop_at_change=True,
                             horizon_s=FORECAST_HORIZON_S)
    _all_r, all_p = risk_records(P, tl, snapshot, stop_at_change=True,
                                 horizon_s=FORECAST_HORIZON_S)
    te_p = [p for p in all_p if p["s"] >= cutoff and p["k"] >= 2]
    tr_p = [p for p in tr_p if p["k"] >= 2]
    if not te_p or not tr_p:
        raise ValueError("timing comparison needs both training and held-out proposals")
    names = ("b0", "q1", "q2", "q3", "q4", "q5")

    def fitted_window(days):
        selected = [p for p in tr_p if days is None or p["s"] >= cutoff - days * 86400]
        ids = {p["id"] for p in selected}
        records = [r for r in tr_r if r["id"] in ids]
        signers = sorted({r["signer"] for r in records})
        fits = {"b0": fit_b0(selected, cutoff, window_days=days or 36500),
                "q1": fit_m0(records), "q2": fit_m1(records, signers),
                "q3": fit_m3(records, signers), "q4": fit_m2(records, signers),
                "q5": fit_m4(selected, signers)}
        for name in ("q4", "q5"):
            if not fits[name]["conv"]:
                raise RuntimeError(f"{name} did not converge for training window {days}")
        if fits["b0"]["n_train"] != len(selected):
            raise AssertionError("baseline and structural models have different training populations")
        clock = CalClock(fits["q3"]["c"], min(p["s"] for p in all_p),
                         max(p["s"] for p in all_p) + FORECAST_HORIZON_S)
        npar = {"b0": 2, "q1": 1, "q2": len(signers),
                "q3": len(signers) + N_CAL - 1, "q4": len(signers) + 1,
                "q5": len(fits["q5"]["nu"])}
        obs = observed_quantile(te_p, 0.5)
        scores = {}
        for name in names:
            ck = clock if name == "q3" else None
            qu = sim_quantiles(te_p, name, fits[name], ck)
            scores[name] = {"params": npar[name],
                            "heldout": score_target(te_p, name, fits[name], ck),
                            "predicted_median_s": qu["median_s"],
                            "predicted_p90_s": qu["p90_s"],
                            "predicted_over_observed_median": qu["median_s"] / obs
                                if qu["median_s"] is not None and obs else None,
                            "calibration": calibration(te_p, name, fits[name],
                                [3600, 6 * 3600, 86400, 7 * 86400], ck)}
        scores["training_proposals"] = len(selected)
        scores["training_window_days"] = days
        scores["training_censor_counts"] = dict(Counter(p["censor_reason"] for p in selected))
        scores["fitted"] = {
            "b0_lognormal": {k: fits["b0"][k] for k in ("mu", "sigma", "n_train")},
            "q1_rate_per_h": fits["q1"]["mu"] * 3600,
            "q2_rates_per_h": {s: v * 3600 for s, v in fits["q2"]["mu"].items()},
            "q3_calendar_multipliers": fits["q3"]["c"],
            "q4_frailty_shape_a": fits["q4"]["a"],
            "q4_rates_per_s": fits["q4"]["mu"],
            "q4_converged": fits["q4"]["conv"],
            "q5_position_rates_per_h": [v * 3600 for v in fits["q5"]["nu"]],
            "q5_identity_weights": fits["q5"]["w"]}
        return scores

    out = fitted_window(365)
    out["all_history_sensitivity"] = fitted_window(None)
    out.update({
        "target": ("time to first standing quorum within 30 days of submission, censored "
                   "at the first subsequent owner/threshold/revocation change or "
                   "observation cutoff; one forecast and one score per proposal"),
        "forecast_horizon_s": FORECAST_HORIZON_S,
        "governance_censoring_assumption": ("Prediction holds submission-time governance "
            "fixed. Governance changes may be informative censoring, so this comparison "
            "does not identify latency under future governance changes."),
        "observed_median_approval_s": observed_quantile(te_p, 0.5),
        "observed_p90_approval_s": observed_quantile(te_p, 0.9),
        "observed_quantiles_method": "Kaplan-Meier; censored proposals retained",
        "heldout_cut_utc": time.strftime("%Y-%m-%d", time.gmtime(cutoff)),
        "heldout_proposals": len(te_p),
        "heldout_censor_counts": dict(Counter(p["censor_reason"] for p in te_p)),
        "training_proposals_available": len(tr_p),
        "scoring_time_floor_s": 1.0,
        "fitting_objectives": {
            "b0": "right-censored proposal quorum-time likelihood",
            "q1_q2_q3": "signer-level event/exposure likelihood stopped at quorum or censoring",
            "q4": "continuous signer-level frailty likelihood; zero-exposure approvals can make it "
                  "unbounded, so numerical convergence does not imply a finite global MLE; "
                  "see timing_robustness.json for interval-target fits",
            "q5": "stage-gap likelihood; signer-choice weights do not affect timing forecasts"},
        "quantile_method": "deterministic inversion of equal-proposal predictive mixture",
        "quantile_scope": "model quantiles beyond 30 days are extrapolations"})
    return out


def harmonic_gap(n, k):
    """E[W] * mu for the plan's benchmark: n owners responding independently at rate mu,
    k approvals required, the clock starting at the first approval. The j-th to (j+1)-th
    order statistic of n iid exponentials is Exp((n-j)mu), so the expected wait from the
    first to the k-th approval is sum_{j=1}^{k-1} 1/(n-j) over mu."""
    return sum(1.0 / (n - j) for j in range(1, k))


class CalClock:
    """Calendar-warped clock on an hourly grid, with O(log n) inversion. The M3 hazard is
    mu_s * c(t), so a response time is drawn by sampling warped time and inverting; walking
    the grid hour by hour is what made the naive version unusable."""

    def __init__(self, c, t_lo, t_hi):
        self.c = np.asarray(c, dtype=float)
        # Calendar multipliers repeat weekly. Extending the final fitted hour forever
        # corrupts predictive tails; a periodic clock is exact for any forecast horizon.
        self.base = int(t_lo) // _WEEK * _WEEK
        nh = _WEEK // 3600
        hrs = self.base + 3600 * np.arange(nh, dtype=np.int64)
        self.rate = self.c[np.fromiter((cal_bucket(int(h)) for h in hrs), int, nh)]
        self.cum = np.concatenate([[0.0], np.cumsum(self.rate * 3600.0)])
        self.top = self.base + 3600 * nh

    def warped(self, t):
        weeks, offset = divmod(t - self.base, _WEEK)
        i = min(int(offset // 3600), len(self.rate) - 1)
        return weeks * self.cum[-1] + self.cum[i] + self.rate[i] * (offset - 3600 * i)

    def invert(self, target):
        weeks, offset = divmod(target, self.cum[-1])
        j = min(max(int(np.searchsorted(self.cum, offset, side="right")) - 1, 0),
                len(self.rate) - 1)
        return self.base + weeks * _WEEK + 3600 * j + (offset - self.cum[j]) / self.rate[j]


def simulate_median(props, model, par, signers, chain, reps=4, seed=20260909):
    """Predicted median approval-collection time on the actual regime mix of `props`."""
    rng = random.Random(seed)
    clock = None
    if model == "m3" and props:
        clock = CalClock(par["c"], min(p["s"] for p in props),
                         max(p["s"] for p in props) + 4 * 365 * 86400)
    out = []
    for _ in range(reps):
        for p in props:
            k, elig = p["k"], p["elig"]
            if model == "m4":
                nu = par["nu"]
                t = 0.0
                for m in range(k - 1):
                    r = nu[m] if m < len(nu) else nu[-1]
                    t += rng.expovariate(max(r, 1e-300))
                out.append(t)
                continue
            if model == "m0":
                rates = {s: par["mu"] for s in elig}
            else:
                rates = {s: max(par["mu"].get(s, 1e-12), 1e-12) for s in elig}
            if model == "m2":
                a = par["a"]
                z = rng.gammavariate(a, 1.0 / a)
                rates = {s: r * z for s, r in rates.items()}
            draws = []
            for s, r in rates.items():
                if model == "m3":
                    need = rng.expovariate(1.0) / max(r, 1e-300)
                    draws.append(clock.invert(clock.warped(p["s"]) + need) - p["s"])
                else:
                    draws.append(rng.expovariate(max(r, 1e-300)))
            draws.sort()
            out.append(draws[k - 2] if len(draws) >= k - 1 else float("inf"))
    fin = [x for x in out if math.isfinite(x) and x < 4 * 365 * 86400]
    return med(fin), len(fin)


def lambda0_from_panel(path="results/ident_treated_panel_seedA.csv"):
    """Background hazard of a first outgoing transfer, estimated on PRE-submission
    behaviour only. PRE is [s-W, s) with W the unit's own exposure length, so the estimate
    uses no information from at or after the submission."""
    rows = rows_of(path)
    W = np.array([float(r["W"]) for r in rows])
    A = np.array([1.0 if float(r["pre_n"]) > 0 else 0.0 for r in rows])
    POST = np.array([1.0 if float(r["post_n"]) > 0 else 0.0 for r in rows])
    cnt = np.array([float(r["pre_n"]) for r in rows])

    def nll(lam):
        if lam <= 0:
            return np.inf
        z = lam * W
        with np.errstate(divide="ignore"):
            return -float(np.sum(np.where(A > 0, np.log1p(-np.exp(-z)), -z)))

    r = sopt.minimize_scalar(lambda t: nll(math.exp(t)), bracket=(-16, -8))
    lam = math.exp(r.x)
    ll = -nll(lam)
    # profile-likelihood 95% interval
    def gap(t):
        return 2 * (ll + nll(math.exp(t))) - sps.chi2.ppf(0.95, 1)
    lo = sopt.brentq(gap, math.log(lam) - 6, math.log(lam) - 1e-9)
    hi = sopt.brentq(gap, math.log(lam) + 1e-9, math.log(lam) + 6)

    def nll_frail(p):
        lam_, a_ = math.exp(p[0]), math.exp(p[1])
        S = np.clip((1.0 + lam_ * W / a_) ** (-a_), 1e-300, 1 - 1e-15)
        return -float(np.sum(np.where(A > 0, np.log1p(-S), np.log(S))))

    rf = sopt.minimize(nll_frail, [math.log(lam), math.log(0.5)], method="Nelder-Mead",
                       options={"xatol": 1e-9, "fatol": 1e-9, "maxiter": 8000})
    lam_f, a_f = math.exp(rf.x[0]), math.exp(rf.x[1])
    edges = [60, 600, 3600, 21600, 86400, 10 ** 9]
    labels = ["1-10 min", "10-60 min", "1-6 h", "6-24 h", ">=24 h (capped)"]
    table = []
    for lo_e, hi_e, lab in zip(edges[:-1], edges[1:], labels):
        m = (W >= lo_e) & (W < hi_e)
        if not m.any():
            continue
        table.append({"bucket": lab, "n": int(m.sum()), "mean_W_h": float(W[m].mean() / 3600),
                      "pre_observed": float(A[m].mean()),
                      "pre_pred_exp": float(np.mean(1 - np.exp(-lam * W[m]))),
                      "pre_pred_frailty": float(np.mean(1 - (1 + lam_f * W[m] / a_f) ** (-a_f))),
                      "post_observed": float(POST[m].mean()),
                      "post_pred_null_exp": float(np.mean(1 - np.exp(-lam * W[m]))),
                      "post_pred_null_frailty": float(np.mean(1 - (1 + lam_f * W[m] / a_f) ** (-a_f)))})
    q_exp = 1 - np.exp(-lam * W)
    q_fr = 1 - (1 + lam_f * W / a_f) ** (-a_f)
    return {"n": len(rows), "events_pre": int(A.sum()), "events_post": int(POST.sum()),
            "mean_exposure_h": float(W.mean() / 3600), "median_exposure_h": float(np.median(W) / 3600),
            "lambda0_per_h": lam * 3600, "ci95_per_h": [math.exp(lo) * 3600, math.exp(hi) * 3600],
            "loglik_exp": ll, "recurrent_rate_per_h": float(cnt.sum() / W.sum() * 3600),
            "frailty": {"lambda0_per_h": lam_f * 3600, "shape_a": a_f,
                        "loglik": -float(rf.fun),
                        "lr_vs_exp": 2 * ((-float(rf.fun)) - ll)},
            "null_prediction_lambdaR_zero": {
                "observed_post_incidence": float(POST.mean()),
                "predicted_constant_hazard": float(q_exp.mean()),
                "predicted_frailty": float(q_fr.mean()),
                "observed_over_predicted_constant": float(POST.mean() / q_exp.mean()),
                "observed_over_predicted_frailty": float(POST.mean() / q_fr.mean())},
            "calibration": table}


# --------------------------------------------------------------- survival model refit (P0)

# Panels ship seed-tagged, so every reported row has its own regenerable input. Seed A is
# the draw the published estimates were computed on; the fits are reported for both.
COX_PANELS = {}
for _d, _stub in (("counterparty", "cp"), ("not_yet_frozen", "nyt")):
    for _v, _shift in (("main", "0"), ("placebo", "604800")):
        # Seed A only: every cell in every table below comes from one draw, which is what
        # a table mixing 5,737 with 5,770 got wrong. The seed-to-seed spread is reported
        # separately from the stability block rather than by interleaving draws.
        _p = f"results/ident_matched_{_stub}_shift{_shift}_seedA.csv"
        _legacy = f"results/ident_matched_{_stub}_shift{_shift}.csv"
        if os.path.exists(_p):
            COX_PANELS[(_d, _v)] = _p
        elif os.path.exists(_legacy):
            COX_PANELS[(_d, _v)] = _legacy
COXX = ["treated", "lbal", "ln7", "lwh", "eth", "y22", "y23", "y24", "y25", "y26"]
SHAPE_BINS = [0, 900, 3600, 21600, 86400]
SHAPE_LAB = ["0-15 min", "15-60 min", "1-6 h", "6-24 h"]
COX_REFIT_JSON = "results/cox_refit.json"


def breslow_loglik(start, stop, event, X, beta, weights):
    """Weighted Breslow partial log-likelihood on counting-process data, written out so a
    stored coefficient vector can be scored on the same sample as the refit. This is what
    turns 'the optimiser never left its initialisation' from an inference about a suspicious
    number into a checkable statement: if the stored beta scores strictly below the refit
    beta on the same rows, the stored fit is not a maximiser."""
    eta = X @ beta
    w = weights
    r = w * np.exp(eta)
    ll = 0.0
    ev_times = np.unique(stop[event])
    for t in ev_times:
        at_risk = (start < t) & (stop >= t)
        died = event & (stop == t)
        d = float(w[died].sum())
        if d <= 0:
            continue
        ll += float(np.dot(w[died], eta[died])) - d * math.log(max(r[at_risk].sum(), 1e-300))
    return ll


# ------------------------------------------------- design-based inference for the shape claim
#
# The dependence structure in the matched panels does not permit a trustworthy model-based
# standard error: unioning each pair with its primary control, its treated address and its
# (chain, submission-instant) batch collapses the counterparty panel into a few components
# whose largest holds most of the rows. A sandwich estimator computed under that structure
# has an effective cluster count near two, so the clustered z on the shape contrast cannot
# carry the claim. Randomisation inference can: it inherits its validity from the timing of
# the intervention, which is the one thing that can be reassigned, and needs no independence
# across pairs at all.

TREND_C = np.array([1.5, 0.5, -0.5, -1.5])   # linear contrast over four ordered bins


def load_out_history(addresses, chain_of):
    """Outgoing-transfer timestamps per address, from the identification cohort stores.

    Only the sender side is kept, because the outcome is an OUTGOING transfer. Keyed on the
    fetch key `a`, matching the store's own convention."""
    want = set(addresses)
    hist = defaultdict(list)
    for path in ("data/ident_history_eth.ndjson", "data/ident_history_tron.ndjson"):
        if not os.path.exists(path):
            sys.exit(f"missing input: {path} (needed for design-based inference; it is the "
                     f"identification cohort history store and is not in the shipped tree)")
        with open(path) as f:
            for line in f:
                if '"a": "' not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                a = r.get("a")
                if a not in want:
                    continue
                if (r.get("f") or "").lower() != str(a).lower():
                    continue
                hist[a].append(int(r["t"]))
    return {a: np.array(sorted(v)) for a, v in hist.items()}


def first_out_in(hist, addr, t0, t1):
    """First outgoing transfer in [t0, t1), or None."""
    v = hist.get(addr)
    if v is None or not len(v):
        return None
    i = int(np.searchsorted(v, t0, side="left"))
    if i < len(v) and v[i] < t1:
        return int(v[i])
    return None


def logrank_bin_scores(end, event, z, w, bins=SHAPE_BINS):
    """Weighted log-rank score and its variance inside each time bin, with a common
    nonparametric baseline in time since the origin -- the same object cox_shape estimates,
    computed in closed form at beta = 0 so it can be recomputed thousands of times."""
    out = []
    for b in range(len(bins) - 1):
        lo, hi = float(bins[b]), float(bins[b + 1])
        m = end > lo
        if not m.any():
            out.append((0.0, 0.0, 0))
            continue
        stop = np.minimum(end[m], hi)
        ev = event[m] & (end[m] <= hi)
        zz, ww = z[m], w[m]
        order = np.argsort(-stop, kind="stable")     # descending, for reverse cumsums
        stop_o, ev_o, z_o, w_o = stop[order], ev[order], zz[order], ww[order]
        S0 = np.cumsum(w_o)
        S1 = np.cumsum(w_o * z_o)
        U = V = 0.0
        n_ev = 0
        i = 0
        n = len(stop_o)
        while i < n:
            j = i
            while j + 1 < n and stop_o[j + 1] == stop_o[i]:
                j += 1
            # risk set at this time: every unit with stop >= t, i.e. positions 0..j
            s0, s1 = float(S0[j]), float(S1[j])
            tie = slice(i, j + 1)
            d_w = float(w_o[tie][ev_o[tie]].sum())
            if d_w > 0 and s0 > 0:
                d_wz = float((w_o[tie] * z_o[tie])[ev_o[tie]].sum())
                U += d_wz - d_w * s1 / s0
                V += d_w * (s1 / s0) * (1.0 - s1 / s0)
                n_ev += int(ev_o[tie].sum())
            i = j + 1
        out.append((U, V, n_ev))
    return out


def trend_statistic(scores):
    """Linear trend over the four ordered bins, each component standardised by its own score
    variance so the bins are on a common scale. Positive means front-loaded."""
    terms, used = 0.0, 0
    for c, (U, V, _n) in zip(TREND_C, scores):
        if V > 0:
            terms += c * U / math.sqrt(V)
            used += 1
    return terms if used else None


def lambda0_from_controls(path):
    """Background hazard estimated on the MATCHED CONTROLS' pre-window, not the treated
    units' own.

    This matters for the design threshold and the earlier version got it wrong. Lambda_R is
    measured as a treated-versus-control contrast, so dividing it by a lambda0 estimated on
    the treated units' own pre-window puts a different reference population in the
    denominator. The treated pre-window runs hot relative to the controls -- that gap is
    visible in the published DiD cells -- so the ratio, and every ceiling derived from it,
    is biased. Same censored-exponential MLE as the treated version, on control rows only,
    weighted by the match weight so a treated unit's control group carries unit mass."""
    rows = [r for r in rows_of(path) if str(r["treated"]) in ("0", "0.0")
            and float(r["weight"]) > 0 and float(r["W"]) > 0]
    W = np.array([float(r["W"]) for r in rows])
    A = np.array([1.0 if float(r["pre_n"]) > 0 else 0.0 for r in rows])
    wt = np.array([float(r["weight"]) for r in rows])

    def nll(lam):
        if lam <= 0:
            return np.inf
        z = lam * W
        with np.errstate(divide="ignore"):
            return -float(np.sum(wt * np.where(A > 0, np.log1p(-np.exp(-z)), -z)))

    r = sopt.minimize_scalar(lambda t: nll(math.exp(t)), bracket=(-16, -8))
    lam = math.exp(r.x)
    ll = -nll(lam)

    def gap(t):
        return 2 * (ll + nll(math.exp(t))) - sps.chi2.ppf(0.95, 1)
    lo = sopt.brentq(gap, math.log(lam) - 6, math.log(lam) - 1e-9)
    hi = sopt.brentq(gap, math.log(lam) + 1e-9, math.log(lam) + 6)
    return {"panel": path, "control_rows": len(rows),
            "weighted_control_mass": float(wt.sum()),
            "pre_events": int(A.sum()),
            "pre_incidence_weighted": float(np.average(A, weights=wt)),
            "mean_exposure_h": float(np.average(W, weights=wt) / 3600),
            "lambda0_per_h": lam * 3600,
            "ci95_per_h": [math.exp(lo) * 3600, math.exp(hi) * 3600]}


def randomisation_shape(panel, hist, shifts):
    """Observed shape statistic and its null distribution over placebo origins.

    Placebo origins are whole-week displacements BACKWARDS from each unit's real submission.
    Whole weeks preserve day-of-week and hour-of-day exactly, so calendar position is held
    fixed by construction. Backwards only: after its own execution a treated address is
    blacklisted and cannot transfer, so a forward displacement is not a valid null.

    COMMON SUPPORT is the whole design, and getting it wrong invalidates the test. A unit
    can only be scored at a displacement that post-dates its first observed transfer, so
    admitting each unit wherever it happens to be eligible makes the observed draw at shift
    0 the LARGEST sample of all, and the trend statistic -- a sum of standardised log-rank
    scores -- grows with the number of events. The observed value would then be extreme
    partly by construction, and the placebo values would drift down with displacement.
    Every replicate here, INCLUDING the observed one, is therefore restricted to the units
    eligible at every displacement: age > max(shift) + W. All draws are then the same units
    and the same size and the statistic is comparable across them with no normalisation
    argument. It costs a large part of the sample; a valid test on the common support is
    worth more than an invalid one on everything.

    Two secondary variants are reported because they are informative about why the
    variable-support version failed, never as the primary test: `scale_normalised` divides
    each draw's trend by the square root of its own event count, and `drift_adjusted`
    removes the linear dependence of the placebo trend on weeks displaced before comparing.
    """
    z = np.array([float(r["treated"]) for r in panel])
    w = np.array([float(r["weight"]) for r in panel])
    s = np.array([float(r["s"]) for r in panel])
    W = np.array([float(r["W"]) for r in panel])
    age = np.array([float(r["age_d"]) for r in panel]) * 86400.0
    addr = [r["address"] for r in panel]
    support = age > (max(shifts) + W)

    def stat_at(shift, mask):
        idx = np.flatnonzero(mask)
        end = np.full(len(idx), np.nan)
        event = np.zeros(len(idx), dtype=bool)
        for j, i in enumerate(idx):
            o = s[i] - shift
            end[j] = W[i]
            fo = first_out_in(hist, addr[i], o, o + W[i])
            if fo is not None:
                end[j] = max(min(fo - o, W[i]), 1.0)
                event[j] = True
        sc = logrank_bin_scores(end, event, z[idx], w[idx])
        tr = trend_statistic(sc)
        nev = int(event.sum())
        return {"shift_s": shift, "shift_weeks": shift / (7 * 86400.0),
                "n_units": int(len(idx)), "n_events": nev,
                "bin_scores": [{"U": U, "V": V, "n_events": n} for U, V, n in sc],
                "bin_z": [(U / math.sqrt(V)) if V > 0 else None for U, V, _n in sc],
                "trend": tr,
                "trend_scaled": (tr / math.sqrt(nev)) if (tr is not None and nev) else None}

    def permutation(obs, null, key):
        v = [r[key] for r in null if r[key] is not None]
        o = obs[key]
        if o is None or not v:
            return None
        ge = sum(1 for x in v if abs(x) >= abs(o))
        return {"observed": o, "n_placebo": len(v),
                "mean": float(np.mean(v)), "sd": float(np.std(v, ddof=1)),
                "min": float(np.min(v)), "max": float(np.max(v)),
                "p_two_sided": (1 + ge) / (1 + len(v)),
                "rank_among_all_draws": int(sum(1 for x in v if abs(x) < abs(o))) + 1,
                "values": [float(x) for x in v]}

    obs = stat_at(0.0, support)
    null = [stat_at(float(k), support) for k in shifts]
    res = {"primary": {"design": "common support: every draw uses the same units",
                       "common_support_units": int(support.sum()),
                       "full_panel_units": int(len(panel)),
                       "observed": obs,
                       "trend": permutation(obs, null, "trend"),
                       "first_bin_z": None}}
    b = [r["bin_z"][0] for r in null if r["bin_z"][0] is not None]
    if obs["bin_z"][0] is not None and b:
        ge = sum(1 for x in b if abs(x) >= abs(obs["bin_z"][0]))
        res["primary"]["first_bin_z"] = {
            "observed": obs["bin_z"][0], "n_placebo": len(b),
            "mean": float(np.mean(b)), "sd": float(np.std(b, ddof=1)),
            "min": float(np.min(b)), "max": float(np.max(b)),
            "p_two_sided": (1 + ge) / (1 + len(b))}
    # secondary: variable support, which is what the withdrawn p = 0.019 was computed on
    var_support = [(age > (float(k) + W)) for k in [0.0] + [float(x) for x in shifts]]
    obs_v = stat_at(0.0, var_support[0])
    null_v = [stat_at(float(k), m) for k, m in zip(shifts, var_support[1:])]
    weeks = np.array([r["shift_weeks"] for r in null_v])
    tvals = np.array([r["trend"] for r in null_v], dtype=float)
    drift = None
    if len(tvals) > 2 and np.isfinite(tvals).all():
        A_ = np.c_[np.ones(len(weeks)), weeks]
        coef = np.linalg.lstsq(A_, tvals, rcond=None)[0]
        resid = tvals - A_ @ coef
        o_res = obs_v["trend"] - coef[0]
        ge = sum(1 for x in resid if abs(x) >= abs(o_res))
        drift = {"slope_per_week": float(coef[1]), "intercept": float(coef[0]),
                 "corr_trend_vs_weeks": float(np.corrcoef(weeks, tvals)[0, 1]),
                 "observed_residual": float(o_res),
                 "p_two_sided": (1 + ge) / (1 + len(resid))}
    res["secondary_variable_support"] = {
        "why": ("Not a valid test: the observed draw is the largest sample of all, so the "
                "statistic is extreme partly by construction. Reported because the drift "
                "with displacement is what diagnoses the fault."),
        "observed_units": obs_v["n_units"], "observed_events": obs_v["n_events"],
        "placebo_units_range": [int(min(r["n_units"] for r in null_v)),
                                int(max(r["n_units"] for r in null_v))],
        "trend": permutation(obs_v, null_v, "trend"),
        "scale_normalised": permutation(obs_v, null_v, "trend_scaled"),
        "drift_adjusted": drift}
    return res



def cox_design(mf):
    d = mf.copy()
    d["lwh"] = np.log(d["W"].astype(float) / 3600.0)
    d["eth"] = (d["chain"] == "eth").astype(float)
    yr = np.array([time.gmtime(int(v)).tm_year for v in d["s"].astype(float)])
    for y in (2022, 2023, 2024, 2025, 2026):
        d[f"y{str(y)[2:]}"] = (yr == y).astype(float)
    return d


def _fit_cox(frame, covs, duration, event, entry=None, cluster="cluster", weights="weight"):
    """One Cox fit with cluster-robust SEs, and an explicit convergence verdict.

    lifelines raises on a failed fit and warns on a delicate one; both are recorded as a
    failure to converge, because a model that does not converge is not a result."""
    import warnings
    from lifelines import CoxPHFitter
    from lifelines.exceptions import ConvergenceError, ConvergenceWarning
    cols = list(covs) + [duration, event, cluster, weights] + ([entry] if entry else [])
    df = frame[cols].copy()
    if entry:
        df = df[df[duration] > df[entry]]
    kw = {"duration_col": duration, "event_col": event, "weights_col": weights,
          "cluster_col": cluster, "robust": True}
    if entry:
        kw["entry_col"] = entry
    rec = {"n_rows": int(len(df)), "n_events": int(df[event].sum()),
           "n_clusters": int(df[cluster].nunique()), "covariates": list(covs)}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            c = CoxPHFitter()
            c.fit(df, **kw)
        except ConvergenceError as e:
            rec["converged"] = False
            rec["failure"] = str(e).splitlines()[0]
            return rec, None
        bad = [str(w.message).splitlines()[0] for w in caught
               if issubclass(w.category, ConvergenceWarning)]
    sm = c.summary
    rec["converged"] = not bad
    if bad:
        rec["convergence_warnings"] = bad
    rec["loglik"] = float(c.log_likelihood_)
    rec["terms"] = {}
    for name in covs:
        rec["terms"][name] = {
            "beta": float(sm.loc[name, "coef"]), "se": float(sm.loc[name, "se(coef)"]),
            "hr": float(sm.loc[name, "exp(coef)"]),
            "lo": float(sm.loc[name, "exp(coef) lower 95%"]),
            "hi": float(sm.loc[name, "exp(coef) upper 95%"]),
            "p": float(sm.loc[name, "p"])}
    return rec, (df, c)


def _seed_of(panel_rows, stability):
    """The shipped matched panels and the stored estimates need not come from the same donor
    draw. Identify which draw a panel is by its treated count."""
    n = int(sum(1 for r in panel_rows if str(r.get("treated")) in ("1", "1.0")))
    for row in stability:
        if row["npairs"] == n:
            return {"treated_units": n, "matches_stability_row": row["design"] + "/" + row["seed"],
                    "stability_row": row}
    return {"treated_units": n, "matches_stability_row": None, "stability_row": None}


def dependence_diagnostics():
    """Why no clustered standard error in this analysis can be trusted.

    Controls are matched WITH replacement and reused across treated units, and in the
    not-yet-frozen design an address can appear both as a treated unit and as someone
    else's control. Union each pair with its primary control, its treated address and its
    (chain, submission-instant) batch and the panel does not decompose into many small
    clusters -- it decomposes into a handful, one of which holds most of the rows. That is
    reported here so the clustered z statistics elsewhere can be read as what they are:
    diagnostics, not inference."""
    out = {}
    for design, path in (("counterparty", COX_PANELS[("counterparty", "main")]),
                         ("not_yet_frozen", COX_PANELS[("not_yet_frozen", "main")])):
        rows = rows_of(path)
        parent = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        reuse = Counter()
        roles = defaultdict(set)
        for r in rows:
            pid = ("P", r["pair"])
            union(pid, ("C", r["cluster"]))
            union(pid, ("A", r["address"]))
            union(pid, ("B", r["chain"], r["s"]))
            if str(r["treated"]) in ("0", "0.0"):
                reuse[r["address"]] += 1
            roles[r["address"]].add(str(r["treated"]))
        comp = Counter(find(("P", r["pair"])) for r in rows)
        sizes = sorted(comp.values(), reverse=True)
        both = sum(1 for a, v in roles.items() if len(v) > 1)
        out[design] = {
            "panel": path, "rows": len(rows),
            "treated_units": sum(1 for r in rows if str(r["treated"]) in ("1", "1.0")),
            "distinct_control_addresses": len(reuse),
            "control_reuse_mean": float(np.mean(list(reuse.values()))) if reuse else None,
            "control_reuse_max": max(reuse.values()) if reuse else None,
            "addresses_in_both_roles": both,
            "clusters_on_control_address": len({r["cluster"] for r in rows}),
            "clusters_on_submission_batch": len({(r["chain"], r["s"]) for r in rows}),
            "connected_components": len(comp),
            "largest_component_share": sizes[0] / len(rows),
            "two_largest_component_share": sum(sizes[:2]) / len(rows),
            "verdict": ("Dependence does not decompose. Any cluster-robust sandwich here has "
                        "an effective cluster count of about two, so model-based standard "
                        "errors on this panel are diagnostics only; the shape claim rests on "
                        "randomisation inference instead.")}
    return out


def refit_survival():
    """P0. Refit every survival model this file depends on with lifelines 0.30.0, and score
    the stored hand-rolled coefficients on the same rows.

    Not refittable here, and stated rather than hidden: the Andersen-Gill recurrent-event
    model needs the 96 MB / ~1 GB per-address history stores, which are not shipped. Its
    stored fit reports converged = true and is left as it stands."""
    import pandas as pd
    with open("results/ident_estimates.json") as f:
        est = json.load(f)
    out = {"tool": "lifelines 0.30.0", "models": {}, "stored_comparison": {},
           "not_refittable": {
               "cox_ag": ("Andersen-Gill recurrent-event model; needs "
                          "data/ident_history_{eth,tron}.ndjson, not shipped. Stored fit "
                          f"converged = {est['cox_ag'].get('converged')}."),
               "nyt.cox_ag": ("same; stored fit converged = "
                              f"{est['nyt']['cox_ag'].get('converged')}.")}}
    # what the stored object says about itself, before any estimate is quoted
    for key, blk in (("cox_post", est["cox_post"]), ("cox_shape", est["cox_shape"]),
                     ("cox_ag", est["cox_ag"]),
                     ("cox_post_placebo", est["cox_post_placebo"]),
                     ("shape_placebo", est["shape_placebo"]),
                     ("cox_ag_placebo", est["cox_ag_placebo"]),
                     ("nyt.cox_post", est["nyt"]["cox_post"]),
                     ("nyt.cox_shape", est["nyt"]["cox_shape"]),
                     ("nyt.cox_ag", est["nyt"]["cox_ag"])):
        pinned = [n for n, b in zip(blk["names"], blk["beta"]) if abs(b - 1.0) < 1e-12]
        out["stored_comparison"][key] = {
            "converged": blk.get("converged"), "n": blk.get("n"),
            "nevent": blk.get("nevent"),
            "coefficients_pinned_at_exactly_one": pinned,
            "hr": dict(zip(blk["names"], blk["hr"]))}
    for (design, variant), path in COX_PANELS.items():
        raw = rows_of(path)
        seed = _seed_of(raw, est["stability"])
        mf = pd.read_csv(path, low_memory=False)
        d = cox_design(mf)
        # model (a): time to first outgoing transfer inside POST, censored at W
        ev = (d["post_n"].astype(float) > 0)
        fo = d["first_out_post"].to_numpy(dtype="float64")
        s = d["s"].to_numpy(float)
        W = d["W"].to_numpy(float)
        dur = np.where(ev, np.clip(fo - s, 1.0, None), W)
        dur = np.minimum(np.nan_to_num(dur, nan=-1.0), W)
        d["dur"], d["event"] = dur, ev.astype(int)
        keep = (d["dur"] > 0) & (d["weight"].astype(float) > 0)
        covs = [c for c in COXX if d.loc[keep, c].std() > 1e-12]
        rec_a, fit_a = _fit_cox(d.loc[keep], covs, "dur", "event")
        rec_a["panel"] = path
        rec_a["donor_draw"] = seed
        if fit_a is not None:
            df, _c = fit_a
            X = df[covs].to_numpy(float)
            beta_new = np.array([rec_a["terms"][c]["beta"] for c in covs])
            st = est["cox_post"] if design == "counterparty" else est["nyt"]["cox_post"]
            beta_old = np.array([st["beta"][st["names"].index(c)] if c in st["names"] else 0.0
                                 for c in covs])
            args = (np.zeros(len(df)), df["dur"].to_numpy(float),
                    df["event"].to_numpy(bool), X)
            w = df["weight"].to_numpy(float)
            rec_a["loglik_at_refit_beta"] = breslow_loglik(*args, beta_new, w)
            rec_a["loglik_at_stored_beta"] = breslow_loglik(*args, beta_old, w)
            rec_a["stored_beta_is_not_a_maximiser"] = bool(
                rec_a["loglik_at_refit_beta"] > rec_a["loglik_at_stored_beta"] + 1e-6)
        out["models"][f"{design}/{variant}/cox_post"] = rec_a
        # model (d): treated-versus-control hazard ratio inside each time bin
        nb = len(SHAPE_BINS) - 1
        rows = []
        for r in d.itertuples():
            Wi = float(r.W)
            ev_t = None
            if r.post_n > 0 and r.first_out_post == r.first_out_post:
                ev_t = min(max(float(r.first_out_post) - float(r.s), 1.0), Wi)
            end = ev_t if ev_t is not None else Wi
            for k in range(nb):
                lo, hi = float(SHAPE_BINS[k]), float(SHAPE_BINS[k + 1])
                if lo >= end:
                    break
                b = min(end, hi)
                tb = [0.0] * nb
                tb[k] = float(r.treated)
                rows.append([lo, b, 1 if (ev_t is not None and abs(b - ev_t) < 1e-9) else 0]
                            + tb + [r.lbal, r.ln7, r.lwh, r.eth, r.cluster, r.weight])
        a = pd.DataFrame(rows, columns=["start", "stop", "event"]
                         + [f"tb{k}" for k in range(nb)]
                         + ["lbal", "ln7", "lwh", "eth", "cluster", "weight"])
        scovs = [f"tb{k}" for k in range(nb)] + ["lbal", "ln7", "lwh", "eth"]
        scovs = [c for c in scovs if a[c].std() > 1e-12]
        rec_d, fit_d = _fit_cox(a, scovs, "stop", "event", entry="start")
        rec_d["panel"] = path
        rec_d["donor_draw"] = seed
        rec_d["bin_labels"] = dict(zip([f"tb{k}" for k in range(nb)], SHAPE_LAB))
        if fit_d is not None:
            df, _c = fit_d
            X = df[scovs].to_numpy(float)
            beta_new = np.array([rec_d["terms"][c]["beta"] for c in scovs])
            st = est["cox_shape"] if design == "counterparty" else est["nyt"]["cox_shape"]
            beta_old = np.array([st["beta"][st["names"].index(c)] if c in st["names"] else 0.0
                                 for c in scovs])
            args = (df["start"].to_numpy(float), df["stop"].to_numpy(float),
                    df["event"].to_numpy(bool), X)
            w = df["weight"].to_numpy(float)
            rec_d["loglik_at_refit_beta"] = breslow_loglik(*args, beta_new, w)
            rec_d["loglik_at_stored_beta"] = breslow_loglik(*args, beta_old, w)
            rec_d["stored_beta_is_not_a_maximiser"] = bool(
                rec_d["loglik_at_refit_beta"] > rec_d["loglik_at_stored_beta"] + 1e-6)
            # front-loading contrast, first available bin against the last
            have = [c for c in scovs if c.startswith("tb")]
            if len(have) >= 2 and rec_d.get("converged"):
                V = _c.variance_matrix_.to_numpy()
                i0, i1 = scovs.index(have[0]), scovs.index(have[-1])
                cvec = np.zeros(len(scovs))
                cvec[i0], cvec[i1] = 1.0, -1.0
                v = float(cvec @ V @ cvec)
                diff = float(cvec @ beta_new)
                z = diff / math.sqrt(v) if v > 0 else 0.0
                rec_d["front_loading"] = {"terms": [have[0], have[-1]], "diff": diff,
                                          "z": z, "p": float(2 * sps.norm.sf(abs(z))),
                                          "inference": "model-based, unreliable: see "
                                                       "randomisation_inference"}
                # linear trend over the ordered bins: more power than any single bin
                tvec = np.zeros(len(scovs))
                for c_, nm in zip(TREND_C, [f"tb{i}" for i in range(nb)]):
                    if nm in scovs:
                        tvec[scovs.index(nm)] = c_
                vt = float(tvec @ V @ tvec)
                dt_ = float(tvec @ beta_new)
                zt = dt_ / math.sqrt(vt) if vt > 0 else 0.0
                rec_d["monotone_trend"] = {"contrast": TREND_C.tolist(), "diff": dt_,
                                           "z": zt, "p": float(2 * sps.norm.sf(abs(zt))),
                                           "inference": "model-based, unreliable: see "
                                                        "randomisation_inference"}
        out["models"][f"{design}/{variant}/cox_shape"] = rec_d
        print(f"  {design}/{variant}: cox_post converged={rec_a.get('converged')}, "
              f"cox_shape converged={rec_d.get('converged')}", flush=True)
    out["dependence"] = dependence_diagnostics()
    out["estimates_reported_from_seed"] = (
        "A" if COX_PANELS[("counterparty", "main")].endswith("seedA.csv")
        else "unlabelled legacy panel; re-run once seed-tagged panels ship")
    out["panels_used"] = {f"{d}/{v}": p for (d, v), p in COX_PANELS.items()}
    out["randomisation_inference"] = {}
    for design, path in (("counterparty", COX_PANELS[("counterparty", "main")]),
                         ("not_yet_frozen", COX_PANELS[("not_yet_frozen", "main")])):
        panel = [r for r in rows_of(path) if float(r["weight"]) > 0 and float(r["W"]) > 0]
        print(f"  loading outgoing histories for {design} ({len(panel)} rows)", flush=True)
        hist = load_out_history({r["address"] for r in panel}, None)
        cov = sum(1 for r in panel if r["address"] in hist) / len(panel)
        # validate the reconstruction at shift 0 against the panel's own outcome column
        agree = tot = 0
        for r in panel:
            o, Wv = float(r["s"]), float(r["W"])
            fo = first_out_in(hist, r["address"], o, o + Wv)
            stored = float(r["post_n"]) > 0
            tot += 1
            agree += int((fo is not None) == stored)
        shifts = [7 * 86400.0 * k for k in range(1, 53)]
        rec = randomisation_shape(panel, hist, shifts)
        rec["history_coverage"] = cov
        rec["outcome_reconstruction_agreement_at_shift_0"] = agree / tot
        rec["placebo_design"] = ("whole-week backward displacements, 1 to 52 weeks; "
                                 "day-of-week and hour-of-day preserved exactly; every "
                                 "draw restricted to the common support, the units "
                                 "eligible at all 52 displacements")
        rec["seed"] = "A" if path.endswith("seedA.csv") else (
            "B" if path.endswith("seedB.csv") else "unlabelled legacy panel")
        out["randomisation_inference"][design] = rec
        pr = rec["primary"]["trend"]
        print(f"  {design} (seed {rec['seed']}): common support "
              f"{rec['primary']['common_support_units']} of "
              f"{rec['primary']['full_panel_units']} units; observed trend "
              f"{pr['observed']:.2f}, placebo mean {pr['mean']:.2f}, p = "
              f"{pr['p_two_sided']:.4f}", flush=True)
    with open(COX_REFIT_JSON, "w") as f:
        json.dump(out, f, indent=1, default=float)
    print(f"wrote {COX_REFIT_JSON}")
    return out



def lambda_r_bounds(path=COX_REFIT_JSON):
    """Map the REFIT survival models onto the model's reaction hazard.

    Under proportional hazards the treated-versus-control ratio is
    (lambda0 + lambda_R)/lambda0, so lambda_R/lambda0 = HR - 1 with the same interval. Two
    things this does not buy, and the report says both: an observational hazard ratio does
    not identify lambda_R, and the ratio is a ratio of hazards of an OUTFLOW EVENT, not of
    evasion. What it does support is a bound, which is what the design question needs.

    Only fits that converged are used. A model that did not converge is reported as such
    and contributes no estimate."""
    if not os.path.exists(path):
        sys.exit(f"missing input: {path} (run scripts/approval_model.py --stage cox first; "
                 f"the stored hand-rolled Cox fits must not be used -- four of nine did not "
                 f"converge)")
    with open(path) as f:
        rf = json.load(f)
    bins = [("tb0", 0, 900), ("tb1", 900, 3600), ("tb2", 3600, 21600), ("tb3", 21600, 86400)]
    out = {"refit_tool": rf["tool"], "stored_fits": rf["stored_comparison"],
           "not_refittable": rf["not_refittable"],
           "estimates_reported_from_seed": rf.get("estimates_reported_from_seed"),
           "panels_used": rf.get("panels_used", {}),
           "dependence": rf.get("dependence", {}),
           "randomisation_inference": rf.get("randomisation_inference", {}),
           "by_design": {}}
    for design in ("counterparty", "not_yet_frozen"):
        blk = {}
        for variant in ("main", "placebo"):
            a = rf["models"][f"{design}/{variant}/cox_post"]
            d = rf["models"][f"{design}/{variant}/cox_shape"]
            rec = {"panel": a["panel"], "donor_draw": a["donor_draw"],
                   "cox_post": {"converged": a.get("converged"),
                                "n_rows": a["n_rows"], "n_events": a["n_events"],
                                "n_clusters": a["n_clusters"]},
                   "cox_shape": {"converged": d.get("converged"),
                                 "n_rows": d["n_rows"], "n_events": d["n_events"],
                                 "n_clusters": d["n_clusters"],
                                 "front_loading": d.get("front_loading")}}
            if a.get("converged") and "treated" in a.get("terms", {}):
                t = a["terms"]["treated"]
                rec["whole_exposure"] = {
                    "hr": t["hr"], "lo": t["lo"], "hi": t["hi"], "p": t["p"],
                    "ratio": t["hr"] - 1, "ratio_lo": t["lo"] - 1, "ratio_hi": t["hi"] - 1}
            if d.get("converged"):
                shape = []
                for term, lo_s, hi_s in bins:
                    if term not in d.get("terms", {}):
                        continue
                    h = d["terms"][term]
                    shape.append({"bin": term, "label": d["bin_labels"][term],
                                  "from_s": lo_s, "to_s": hi_s, "hr": h["hr"],
                                  "lo": h["lo"], "hi": h["hi"], "p": h["p"],
                                  "ratio": h["hr"] - 1, "ratio_lo": h["lo"] - 1,
                                  "ratio_hi": h["hi"] - 1})
                rec["shape"] = shape
                if shape:
                    pulse = shape[0]
                    dur = (pulse["to_s"] - pulse["from_s"]) / 3600.0
                    rec["pulse_LambdaR_over_lambda0_h"] = {
                        "est": pulse["ratio"] * dur, "lo": pulse["ratio_lo"] * dur,
                        "hi": pulse["ratio_hi"] * dur, "pulse_width_h": dur}
                    rec["integrated_24h_over_lambda0_h"] = sum(
                        (s["hr"] - 1) * (s["to_s"] - s["from_s"]) / 3600.0 for s in shape)
            blk[variant] = rec
        out["by_design"][design] = blk
    return out


def check_inputs(data):
    """Abort loudly on a missing or truncated fetch.

    The estimate stage must be runnable offline on the shipped tree with no API keys, so
    both signer-level files are committed. The failure mode that matters is not an absent
    file -- `rows_of` already exits on that -- but a file that is present and short, which
    would change every number below without any visible error. Three offline invariants
    catch it, and each is a hard failure rather than a warning:

      1. the multisig proposal id space is dense from 0, because `submitTransaction`
         allocates `transactionCount++`, so a gap is a dropped Submission log;
      2. every Confirmation belongs to a proposal that has a Submission;
      3. every confirming signer was an owner at that instant, under the owner timeline
         reconstructed from the wallets' own owner events.

    Invariant 1 is the one a page-boundary paginator bug trips, and it is how the gap in the
    retired Submission/Execution sidecars was found: they came up short against the wallet's
    own transactionCount() and their id space had holes. Nothing here restates a count --
    the invariants assert against the data on every run, and the observed values are written
    to results/timing_model.json under meta.input_integrity.
    """
    rep = {}
    for chain in ("eth", "tron"):
        P, tl = data[chain]["P"], data[chain]["tl"]
        ids = sorted(int(t) for t in P if P[t]["sub"] is not None)
        gaps = [i for i in range(max(ids) + 1) if i not in set(ids)] if ids else []
        orphan = sum(1 for p in P.values() if p["conf"] and p["sub"] is None)
        notowner = 0
        for p in P.values():
            for c in p["conf"]:
                owners, _k = state_at(tl, c[4])
                sg = c[1]
                if sg not in owners:
                    notowner += 1
        if gaps:
            sys.exit(f"{chain}: proposal id space has {len(gaps)} gaps "
                     f"(first missing: {gaps[:8]}). The multisig allocates ids densely, so "
                     f"this means the event fetch dropped Submission logs. Re-run "
                     f"--stage fetch; do not read the estimates.")
        if orphan:
            sys.exit(f"{chain}: {orphan} proposals carry a Confirmation with no Submission. "
                     f"The event fetch is inconsistent; re-run --stage fetch.")
        if notowner:
            sys.exit(f"{chain}: {notowner} confirmations by an address that was not an "
                     f"owner at the time. The owner timeline or the confirmation fetch is "
                     f"wrong; re-run --stage fetch.")
        thr_mismatch = 0
        executed = 0
        for p in P.values():
            if p["exec"] is None or p["sub"] is None:
                continue
            executed += 1
            qres = quorum_time(p, tl)
            if qres is None or qres[0] > p["exec"]:
                thr_mismatch += 1
        if executed and thr_mismatch > 0:
            sys.exit(f"{chain}: {thr_mismatch} of {executed} executed proposals have no "
                     f"reconstructed quorum at or before their execution. The isConfirmed "
                     f"replay, the owner timeline or the confirmation fetch is wrong; this "
                     f"must be zero by construction.")
        rep[chain] = {"proposals": len(ids), "id_space_dense_from_zero": True,
                      "confirmations_by_non_owner": notowner,
                      "executed_proposals": executed,
                      "executions_without_a_reconstructed_quorum": thr_mismatch}
    return rep


def estimate(timing_only=False):
    # No wall-clock stamp: every figure below is a pure function of the input files, so the
    # artefact is byte-idempotent and its digest can be pinned.
    # Only the lambda0 and lambda_R stages read these, and a timing-only run stops before them.
    hazard_inputs = {} if timing_only else {
        "background_hazard_panel": "results/ident_treated_panel_seedA.csv",
        "reaction_hazard": "results/ident_estimates.json"}
    out = {"meta": {
                    "sources": {
                        "eth_multisig_logs": ETH_EVENTS_CSV,
                        "tron_confirmations": TRON_CONF_CSV,
                        "tron_multisig_events": "data/tron_multisig_events.csv",
                        "eth_freeze_windows": "results/eth_windows_derived.csv",
                        "tron_blacklist_events": "data/tron_blacklist_events.csv",
                        **hazard_inputs,
                        "published_windows": "results/outputs.json"}}}

    with open("results/outputs.json") as f:
        pub = json.load(f)["windows"]
    data, fdiags = {}, {}
    for chain in ("eth", "tron"):
        P, tl, snap = load_proposals(chain)
        fids, fdiag = freeze_ids(chain, P)
        data[chain] = {"P": P, "tl": tl, "snap": snap, "fids": fids}
        fdiags[chain] = fdiag
    out["meta"]["input_integrity"] = check_inputs(data)
    out["meta"]["freeze_join"] = fdiags

    # ---------------------------------------------------------------- 1. the three clocks
    clocks = {}
    for chain in ("eth", "tron"):
        P, tl = data[chain]["P"], data[chain]["tl"]
        n_sub = sum(1 for p in P.values() if p["sub"] is not None)
        d_same_tx = d_same_ts = n_first = 0
        for p in P.values():
            if p["sub"] is None or not p["conf"]:
                continue
            n_first += 1
            d_same_tx += int(p["conf"][0][2].lower() == p["sub_hash"].lower())
            d_same_ts += int(p["conf"][0][0] == p["sub"])
        dd = decompose(P, tl, data[chain]["fids"])
        rows = dd["rows"]
        clocks[chain] = {
            "proposals_total": len(P),
            "proposals_with_submission": n_sub,
            "first_approval_in_submission_tx": d_same_tx / n_first,
            "first_approval_same_timestamp": d_same_ts / n_first,
            "exec_inside_quorum_tx": (sum(r["exec_in_kth_tx"] for r in rows) / len(rows)
                                      if rows else None),
            "exec_lag_gt0_share": (sum(1 for r in rows if r["L"] > 0) / len(rows)
                                   if rows else None),
        }
    out["clocks"] = {
        "definition": {
            "A": "sufficient approvals available (k-th Confirmation)",
            "D": "target first visible to a specified observer",
            "E": "freeze executes (Execution log)",
            "W": "E - D, the observable exposure interval",
        },
        "identified": ("A confirmed-ledger exposure interval. The issuer's decision time is "
                       "not observable, and D is bounded from one side only: mempool "
                       "observation, incident reports and leaks can all make actual "
                       "disclosure earlier than the confirmed submission."),
        "measured": clocks,
    }

    # ------------------------------------------- 2. window decomposition and the benchmark
    pops = {}
    for chain, ids, lab in (("eth", "fids", "eth_freeze"), ("tron", "fids", "tron_freeze"),
                            ("eth", None, "eth_all"), ("tron", None, "tron_all")):
        dd = decompose(data[chain]["P"], data[chain]["tl"],
                       data[chain][ids] if ids else None)
        rows = dd["rows"]
        pops[lab] = {
            "chain": chain, "n": len(rows),
            "window_s": qs([r["w"] for r in rows]),
            "wait_second_approval_s": qs([r["g1"] for r in rows]),
            "wait_remaining_approvals_s": qs([r["gk"] for r in rows]),
            "execution_lag_s": qs([r["L"] for r in rows]),
            "owner_count_mix": dict(dd["n_mix"]), "threshold_mix": dict(dd["k_mix"]),
            "same_block_last_two_approvals": (
                sum(r["same_block_k"] for r in rows if r["k"] >= 3) /
                max(1, sum(1 for r in rows if r["k"] >= 3))),
        }
        med_w = pops[lab]["window_s"].get("p50")
        if med_w:
            pops[lab]["share_of_median_window"] = {
                "wait_second_approval": pops[lab]["wait_second_approval_s"]["p50"] / med_w,
                "wait_remaining_approvals": pops[lab]["wait_remaining_approvals_s"]["p50"] / med_w,
                "execution_lag": pops[lab]["execution_lag_s"]["p50"] / med_w}
    out["window_decomposition"] = pops
    # cross-check against the frozen published series
    out["window_decomposition"]["census_vs_published"] = {
        "note": ("Our population is the blacklist-event census joined to the proposal "
                 "ledger by execution transaction hash, so it is not the frozen published "
                 "series: results/outputs.json was built from a paginator that lost events. "
                 "Both are reported and the difference is the repair, not a discrepancy."),
        "eth": {"ours_n": pops["eth_freeze"]["n"], "published_n": pub["eth"]["n"],
                "ours_median_s": pops["eth_freeze"]["window_s"]["p50"],
                "published_median_s": pub["eth"]["median_s"], "join": fdiags["eth"]},
        "tron": {"ours_n": pops["tron_freeze"]["n"], "published_n": pub["tron"]["n"],
                 "ours_median_s": pops["tron_freeze"]["window_s"]["p50"],
                 "published_median_s": pub["tron"]["median_s"], "join": fdiags["tron"]}}

    # --------------------------------------------- 2b. the benchmark, on like-for-like terms
    def boot_ratio(a, b, stat, reps=2000, seed=20260909):
        rng = np.random.default_rng(seed)
        a, b = np.asarray(a, float), np.asarray(b, float)
        v = [stat(rng.choice(a, len(a), replace=True)) / stat(rng.choice(b, len(b), replace=True))
             for _ in range(reps)]
        return [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))]

    benchmark_rows = {
        c: [r for r in decompose(data[c]["P"], data[c]["tl"], data[c]["fids"])["rows"]
            if r["unchanged_workflow"] and (r["n"], r["k"]) == nk]
        for c, nk in (("eth", (6, 3)), ("tron", (3, 2)))}
    we = [r["w"] for r in benchmark_rows["eth"]]
    wt = [r["w"] for r in benchmark_rows["tron"]]
    nominal = {"eth": (6, 3), "tron": (3, 2)}
    quant = {}
    for name, stat, pred in (
            ("median", lambda v: float(np.median(v)),
             os_unit_median(nominal["eth"][0] - 1, nominal["eth"][1] - 1)
             / os_unit_median(nominal["tron"][0] - 1, nominal["tron"][1] - 1)),
            ("mean", lambda v: float(np.mean(v)),
             os_unit_mean(nominal["eth"][0] - 1, nominal["eth"][1] - 1)
             / os_unit_mean(nominal["tron"][0] - 1, nominal["tron"][1] - 1))):
        obs = stat(we) / stat(wt)
        quant[name] = {"observed_eth_s": stat(we), "observed_tron_s": stat(wt),
                       "observed_ratio": obs,
                       "observed_ratio_ci95": boot_ratio(we, wt, stat),
                       "predicted_ratio": pred,
                       "rejection_factor": obs / pred,
                       "rejection_factor_lower_bound_any_L": obs / max(1.0, pred)}
    out["benchmark"] = {
        "formula_mean": "E[W] = (1/mu) * sum_{j=1}^{k-1} 1/(n-j) + E[L]",
        "formula_median": ("median solved from P(fewer than k-1 arrivals by t) = 0.5 over "
                           "n-1 competitors, so the model is compared with the empirical "
                           "quantity of the SAME kind"),
        "why_both": ("A theoretical mean cannot be rejected by an empirical median. Each row "
                     "below compares like with like, and the bootstrap interval is on the "
                     "observed ratio, resampling freezes within chain. This unclustered "
                     "interval is descriptive and does not establish a cross-wallet effect."),
        "cohort": {c: {"n": len(rows), "selection": "completed freezes with nominal "
                      "owner/threshold state and no intervening governance or revocation change"}
                   for c, rows in benchmark_rows.items()},
        "nominal": {c: {"n": n, "k": k,
                        "mean_coefficient_over_mu": os_unit_mean(n - 1, k - 1),
                        "median_coefficient_over_mu": os_unit_median(n - 1, k - 1)}
                    for c, (n, k) in nominal.items()},
        "like_for_like": quant,
        "why_the_bound": ("With equal per-signer rates across wallets and a common "
                          "deterministic execution delay L >= 0, each ratio lies between "
                          "its zero-delay prediction and 1. This is not a bound for an "
                          "arbitrary random L or unequal wallet rates."),
        "measured_execution_delay": {c: pops[f"{c}_freeze"]["execution_lag_s"]["p50"]
                                     for c in ("eth", "tron")},
    }
    obs_ratio = quant["median"]["observed_ratio"]
    pred_nominal = quant["median"]["predicted_ratio"]
    out["benchmark"]["predicted_ratio_eth_over_tron"] = pred_nominal
    out["benchmark"]["observed_ratio_eth_over_tron"] = obs_ratio
    out["benchmark"]["rejection_factor"] = obs_ratio / pred_nominal
    out["benchmark"]["rejection_factor_lower_bound_any_L"] = obs_ratio / max(1.0, pred_nominal)
    out["benchmark"]["implied_rate_ratio_needed"] = obs_ratio / pred_nominal

    # -------------------------------------------------- 3. effective authorisation structure
    eff = {}
    for chain in ("eth", "tron"):
        P, tl, fids = data[chain]["P"], data[chain]["tl"], data[chain]["fids"]
        subm, cosign, per_signer = Counter(), Counter(), Counter()
        n = 0
        for t, p in P.items():
            if t not in fids or p["sub"] is None or p["exec"] is None:
                continue
            owners, k = state_at(tl, p["sub_k"])
            if len(p["conf"]) < k:
                continue
            n += 1
            subm[p["conf"][0][1]] += 1
            cosign[tuple(sorted(c[1] for c in p["conf"][1:k]))] += 1
            for c in p["conf"][:k]:
                per_signer[c[1]] += 1
        owners_now, k_now = state_at(tl, 1 << 62)
        # The benchmark's n is the number of owners actually racing. Count an owner as a
        # responder only if it appears on more than half of the freeze proposals: a
        # nominal owner that signs 2% of them is not a competitor in any race.
        active = {s for s, c in per_signer.items() if c > 0.5 * n}
        eff[chain] = {
            "freeze_proposals": n, "nominal_owners": len(owners_now), "threshold": k_now,
            "distinct_signers_ever": len(per_signer),
            "owners_with_no_confirmation_ever": sorted(set(owners_now) - set(per_signer)),
            "responders_over_half_of_proposals": sorted(active),
            "effective_owner_count": len(active),
            "submitter_share": {s: c / n for s, c in subm.most_common()},
            "cosigner_set_share": {"+".join(x[:6] for x in kk): c / n
                                   for kk, c in cosign.most_common(6)},
            "per_signer_share_of_freeze_proposals": {s: c / n for s, c in per_signer.most_common()},
        }
        eff[chain]["effective_coefficient_over_mu"] = harmonic_gap(
            max(len(active), k_now), k_now)
        eff[chain]["effective_median_coefficient_over_mu"] = os_unit_median(
            max(len(active), k_now) - 1, k_now - 1)
    out["effective_structure"] = eff
    pred_eff = (eff["eth"]["effective_median_coefficient_over_mu"] /
                eff["tron"]["effective_median_coefficient_over_mu"])
    out["benchmark"]["predicted_ratio_effective_n"] = pred_eff
    out["benchmark"]["rejection_factor_effective_n"] = obs_ratio / pred_eff

    # ----------------------------------------------------- 4. per-signer rates and models
    models, signer_tab = {}, {}
    for chain in ("eth", "tron"):
        P, tl, snap = data[chain]["P"], data[chain]["tl"], data[chain]["snap"]
        recs, props = risk_records(P, tl, snap)
        signers = sorted({r["signer"] for r in recs})
        m1 = fit_m1(recs, signers)
        elig_ct, conf_ct = Counter(), Counter()
        elig_ids, conf_ids = defaultdict(set), defaultdict(set)
        for r in recs:
            elig_ct[r["signer"]] += 1
            conf_ct[r["signer"]] += r["ev"]
            elig_ids[r["signer"]].add(r["id"])
            if r["ev"]:
                conf_ids[r["signer"]].add(r["id"])
        cond = defaultdict(list)
        for r in recs:
            if r["ev"]:
                cond[r["signer"]].append(r["x"])
        signer_tab[chain] = []
        for s in sorted(signers, key=lambda s: -conf_ct[s]):
            d_, T = conf_ct[s], m1["T"].get(s, 0.0)
            signer_tab[chain].append({
                "signer": s, "eligible_proposals": len(elig_ids[s]),
                "risk_spells": elig_ct[s], "confirmed": d_,
                "share_confirmed": len(conf_ids[s]) / len(elig_ids[s]) if elig_ids[s] else None,
                "exposure_h": T / 3600,
                "rate_per_h": m1["mu"][s] * 3600,
                "rate_se_per_h": (math.sqrt(d_) / T * 3600) if d_ and T else None,
                "median_response_s_when_responding": med(cond[s]) if cond[s] else None})
        # chronological held-out split
        props.sort(key=lambda p: p["s"])
        cut = props[int(0.75 * len(props))]["s"]
        # Held-out validation. The cutoff is snapped to a UTC day boundary so a
        # same-day submission batch -- the unit an incident actually arrives in -- cannot be
        # split across train and test. Training observations are re-derived with the cutoff
        # as the censoring time, so a model fitted on the training period never sees an
        # outcome that had not yet happened.
        cut = float(int(cut // 86400) * 86400)
        score = compare_timing_models(P, tl, snap, cut)
        score["n_proposals"] = len(props)
        score["n_risk_records"] = len(recs)
        score["n_events"] = sum(r["ev"] for r in recs)
        score["abandoned_share"] = sum(1 for p in props if not p["reached"]) / len(props)
        score["revocations"] = sum(p["revocations"] for p in props)
        score["proposals_with_a_revocation"] = sum(1 for p in props if p["revocations"])
        score["execution_failures"] = sum(p["exec_failures"] for p in props)
        models[chain] = score
    out["signer_rates"] = signer_tab
    out["models"] = models

    # predicted cross-chain ratio of median approval delay under each model
    ratios = {}
    for name in ("b0", "q1", "q2", "q3", "q4", "q5"):
        a = models["eth"][name]["predicted_median_s"]
        b = models["tron"][name]["predicted_median_s"]
        ratios[name] = (a / b) if a and b else None
    out["benchmark"]["predicted_ratio_by_model"] = ratios

    # ---------------------------------------------------- 5. independence and batch tests
    tests = {}
    for chain in ("eth", "tron"):
        dd = decompose(data[chain]["P"], data[chain]["tl"], data[chain]["fids"])
        rows = [r for r in dd["rows"] if r["k"] == 3 and r["unchanged_workflow"]]
        if rows:
            strata = {}
            for n in sorted({r["n"] for r in rows}):
                rr = [r for r in rows if r["n"] == n]
                a, b = med([r["g1"] for r in rr]), med([r["gk"] for r in rr])
                null = (n - 1) / (n - 2)
                strata[str(n)] = {"n": len(rr), "owners": n, "threshold": 3,
                    "median_gap_first_to_second_s": a, "median_gap_second_to_kth_s": b,
                    "observed_gap_ratio": b / a, "predicted_gap_ratio_independent_race": null,
                    "rejection_factor": null / (b / a),
                    "same_block_share_last_two": sum(r["same_block_k"] for r in rr) / len(rr)}
            rows = [r for r in rows if r["n"] == N_SIGNERS[chain]]
            g1 = med([r["g1"] for r in rows])
            gk = med([r["gk"] for r in rows])
            n_now = int(np.median([r["n"] for r in rows]))
            k_now = int(np.median([r["k"] for r in rows]))
            pred = (1.0 / (n_now - 2)) / (1.0 / (n_now - 1))
            tests[chain] = {
                "n": len(rows), "median_gap_first_to_second_s": g1,
                "median_gap_second_to_kth_s": gk,
                "observed_gap_ratio": (gk / g1) if g1 else None,
                "predicted_gap_ratio_independent_race": pred,
                "rejection_factor": (pred / (gk / g1)) if g1 and gk else None,
                "same_block_share_last_two": sum(r["same_block_k"] for r in rows) / len(rows),
                "by_owner_count": strata,
                "null_scope": "independent identical constant-rate exponential clocks; "
                    "not a test of independence against unrestricted marginal distributions",
                "selection": "completed freezes, k=3, no intervening governance/revocation change; "
                    "primary cohort uses the nominal six-owner state"}
        else:
            tests[chain] = {"n": 0, "note": "k = 2: no second gap to test"}
    out["independence_tests"] = tests

    # era cuts: authorisation structure versus responder identity
    eras = {"eth": [("3-of-5, 2018-01-20 to 2021-08-17", 1516406400, 1629158400),
                    ("3-of-6, cosigners 61d5+f4b5, 2021-08-17 to 2023-02-27", 1629158400, 1677456000),
                    ("3-of-6, cosigners 61d5+ac3b, from 2023-02-27", 1677456000, 1 << 31)],
            "tron": [("2-of-3, from 2021-02-15 (single owner swap)", 1613347200, 1 << 31)]}
    era_out = {}
    for chain, spec in eras.items():
        dd = decompose(data[chain]["P"], data[chain]["tl"], data[chain]["fids"])
        era_out[chain] = []
        for lab, a, b in spec:
            v = [r for r in dd["rows"] if a <= r["s"] < b]
            if v:
                era_out[chain].append({
                    "era": lab, "n": len(v),
                    "median_window_s": med([r["w"] for r in v]),
                    "median_wait_second_approval_s": med([r["g1"] for r in v]),
                    "median_wait_remaining_s": med([r["gk"] for r in v])})
    out["regimes"] = era_out

    # realised-responder heterogeneity at fixed (n, k)
    het = {}
    for chain in ("eth", "tron"):
        dd = decompose(data[chain]["P"], data[chain]["tl"], data[chain]["fids"])
        by = defaultdict(list)
        for r in dd["rows"]:
            by[(r["n"], r["k"], r["sub_signer"][:6], r["second"][:6])].append(r["g1"])
        het[chain] = [{"owners": k[0], "threshold": k[1], "submitter": k[2], "second": k[3],
                       "n": len(v), "median_wait_second_approval_s": med(v)}
                      for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])) if len(v) >= 15]
    out["responder_heterogeneity"] = het

    # calendar description
    cal = {}
    for chain in ("eth", "tron"):
        dd = decompose(data[chain]["P"], data[chain]["tl"], data[chain]["fids"])
        byh, bywd = defaultdict(list), defaultdict(list)
        for r in dd["rows"]:
            u = time.gmtime(r["s"])
            byh[u.tm_hour].append(r["g1"])
            bywd[u.tm_wday].append(r["g1"])
        cal[chain] = {
            "median_wait_by_submission_utc_hour": {str(h): {"n": len(v), "median_s": med(v)}
                                                   for h, v in sorted(byh.items())},
            "median_wait_by_submission_weekday_mon0": {str(w): {"n": len(v), "median_s": med(v)}
                                                       for w, v in sorted(bywd.items())}}
        vals = [v["median_s"] for v in cal[chain]["median_wait_by_submission_utc_hour"].values()
                if v["n"] >= 20 and v["median_s"]]
        cal[chain]["hour_of_day_spread_factor"] = (max(vals) / min(vals)) if vals else None
    out["calendar"] = cal
    if timing_only:
        return out

    # ------------------------------------------------------ 6. lambda0, lambda_R, threshold
    out["lambda0"] = lambda0_from_panel()
    out["lambda_R"] = lambda_r_bounds()
    # The denominator must have the same reference population as the numerator. Lambda_R is
    # a treated-versus-control contrast, so lambda0 is taken from the matched CONTROLS'
    # pre-window; the treated units' own pre-window runs hot and biases the ratio. Both are
    # reported, and the treated-based ceilings are kept as a sensitivity row.
    ctrl = {d: lambda0_from_controls(v["main"]["panel"])
            for d, v in out["lambda_R"]["by_design"].items()}
    out["lambda0"]["from_matched_controls"] = ctrl
    out["lambda0"]["treated_pre_incidence"] = out["lambda0"]["events_pre"] / out["lambda0"]["n"]
    lam0_treated = out["lambda0"]["lambda0_per_h"]
    thr = {}
    for design, variants in out["lambda_R"]["by_design"].items():
        blk = variants["main"]
        if "whole_exposure" not in blk or "pulse_LambdaR_over_lambda0_h" not in blk:
            thr[design] = {"unavailable": "the refit for this design did not converge"}
            continue
        w = blk["whole_exposure"]
        p = blk["pulse_LambdaR_over_lambda0_h"]
        lam0 = ctrl[design]["lambda0_per_h"]
        thr[design] = {
            "lambda0_per_h_used": lam0,
            "lambda0_source": "matched controls' pre-window, same design",
            "lambda0_per_h_treated_based": lam0_treated,
            "lambdaR_over_lambda0": {"est": w["ratio"], "lo": w["ratio_lo"], "hi": w["ratio_hi"]},
            "max_extra_delay_per_hour_of_concealed_exposure_h": {
                "est": w["ratio"], "lo": w["ratio_lo"], "hi": w["ratio_hi"]},
            "design_ceiling_total_extra_delay_h": {"est": p["est"], "lo": p["lo"], "hi": p["hi"]},
            "design_ceiling_absolute_risk_reduction": {
                "est": p["est"] * lam0, "lo": p["lo"] * lam0, "hi": p["hi"] * lam0},
            "design_ceiling_absolute_risk_reduction_treated_based": {
                "est": p["est"] * lam0_treated, "lo": p["lo"] * lam0_treated,
                "hi": p["hi"] * lam0_treated},
            "median_window_h": {c: pops[f"{c}_freeze"]["window_s"]["p50"] / 3600
                                for c in ("eth", "tron")}}
    out["design_threshold"] = {
        "rule": "q2 <= q1 iff lambda0*dE + lambdaR*dW <= 0; threshold lambdaR/lambda0 >= dE/(-dW)",
        "pulse_correction": ("The estimated reaction hazard is a pulse at D, not a constant "
                             "elevation, so the benefit of moving D saturates at "
                             "Lambda_R(infinity) and the tolerable extra delay is capped at "
                             "Lambda_R/lambda0 regardless of how much W shrinks."),
        "lambda0_per_h_treated_based": lam0_treated,
        "lambda0_per_h_by_design": {d: v["lambda0_per_h"] for d, v in ctrl.items()},
        "denominator_note": ("lambda0 is taken from the matched controls' pre-window in each "
                             "design, because lambda_R is a treated-versus-control contrast "
                             "and the treated units' own pre-window is a different reference "
                             "population. The treated-based figure is kept as a sensitivity."),
        "by_design": thr}

    # The workflow the plan names: an existing mechanism (off-chain signature collection)
    # that removes the confirmed-ledger pending record entirely, W -> 0, at the cost of dE
    # extra coordination time. Break-even is the design ceiling.
    wf = {}
    for design, blk in thr.items():
        if "design_ceiling_total_extra_delay_h" not in blk:
            continue
        ceil = blk["design_ceiling_total_extra_delay_h"]
        wf[design] = {}
        for chain in ("eth", "tron"):
            medw = pops[f"{chain}_freeze"]["window_s"]["p50"] / 3600
            wf[design][chain] = {
                "median_window_h": medw,
                "break_even_extra_delay_h": ceil["est"],
                "break_even_as_share_of_median_window": ceil["est"] / medw,
                "break_even_ci_h": [ceil["lo"], ceil["hi"]],
                "break_even_ci_share": [ceil["lo"] / medw, ceil["hi"] / medw],
                "q_at_median_window_lambdaR_zero": 1 - math.exp(
                    -blk["lambda0_per_h_used"] * medw),
                "q_at_median_window_lambdaR_upper": 1 - math.exp(
                    -blk["lambda0_per_h_used"] * medw
                    - max(0.0, blk["lambdaR_over_lambda0"]["hi"])
                    * blk["lambda0_per_h_used"] * medw)}
    out["workflow_comparison"] = {
        "scenario": ("Hold the required coalition fixed and remove the public pending record "
                     "(off-chain signature collection), so W -> 0 while E rises by dE. The "
                     "change is worthwhile iff lambda0*dE <= Lambda_R(W1), the reaction mass "
                     "the concealment removes."),
        "caveat": ("Off-chain collection does not by itself imply confidentiality: the "
                   "transaction service and the signers still observe the request, so the "
                   "realised reduction in disclosure is an upper bound on what this buys."),
        "by_design": wf}

    with open("results/timing_model.json", "w") as f:
        json.dump(out, f, indent=1, sort_keys=False, default=float)
    with open("results/approval_signers.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["chain", "signer", "eligible_proposals", "risk_spells", "confirmed",
                                          "share_confirmed", "exposure_h", "rate_per_h",
                                          "rate_se_per_h", "median_response_s_when_responding"], lineterminator="\n")
        w.writeheader()
        for chain, tabrows in signer_tab.items():
            for r in tabrows:
                w.writerow({"chain": chain, **r})
    write_report(out)
    print("wrote results/timing_model.json, results/timing_model.md, "
          "results/approval_signers.csv")
    return out


def _s(x, unit=True):
    """Seconds, with the hour reading a reader actually needs."""
    if x is None:
        return "—"
    x = float(x)
    if not unit:
        return f"{x:,.0f} s"
    if abs(x) < 60:
        return f"{x:,.0f} s"
    if abs(x) < 86400:
        return f"{x:,.0f} s ({x / 3600:.2f} h)"
    return f"{x:,.0f} s ({x / 86400:.2f} d)"


def _pc(x, dp=1):
    return "—" if x is None else f"{100 * float(x):.{dp}f}%"


def write_report(out):
    L = []
    A = L.append
    cl = out["clocks"]["measured"]
    wd = out["window_decomposition"]
    bm = out["benchmark"]
    eff = out["effective_structure"]
    md = out["models"]
    l0 = out["lambda0"]
    lr = out["lambda_R"]
    dt = out["design_threshold"]
    xc = wd["census_vs_published"]
    ri = lr.get("randomisation_inference", {})
    dep = lr.get("dependence", {})

    A("# Authorisation, disclosure and execution as separate clocks")
    A("")
    A("Generated by `scripts/approval_model.py`: `--stage fetch` (network), `--stage cox` "
      "(survival refit, offline), `--stage estimate` (offline). Machine-readable sources: "
      "`results/timing_model.json`, `results/cox_refit.json`, `results/approval_signers.csv`.")
    A("")
    A("**Language.** Chain records show when an approval was confirmed on chain, not when a "
      "signer received a request. Everything below is *on-chain approval delay*, never human "
      "response time. \"Funds moved after the recorded submission\" is an observation; \"the "
      "submission caused evasive movement\" is a causal claim this file does not make.")
    A("")

    A("## 0. Convergence status, before any estimate")
    A("")
    A("Four of the nine stored Cox fits did not converge, each carrying a coefficient pinned "
      "at exactly `beta = 1.0`, `hr = e`. Every survival model reported here is a lifelines "
      "0.30.0 refit; the stored fits appear only for comparison.")
    A("")
    A("| stored model | stored `converged` | coefficients pinned at exactly 1.0 |")
    A("|---|---|---|")
    for k, v in lr["stored_fits"].items():
        pin = ", ".join(f"`{x}`" for x in v["coefficients_pinned_at_exactly_one"]) or "none"
        A(f"| `{k}` | {v['converged']} | {pin} |")
    A("")
    A(f"Estimates in this file are reported from donor draw **seed "
      f"{lr.get('estimates_reported_from_seed', 'unknown')}**, and every table below states "
      f"the panel each row came from, so no table interleaves draws.")
    A("")
    A("| refit model | converged | rows | events | clusters | panel |")
    A("|---|---|---|---|---|---|")
    for design, variants in lr["by_design"].items():
        for variant, rec in variants.items():
            for mdl in ("cox_post", "cox_shape"):
                r = rec[mdl]
                A(f"| {design}/{variant}/{mdl} | {r['converged']} | {r['n_rows']:,} | "
                  f"{r['n_events']:,} | {r['n_clusters']:,} | "
                  f"`{rec['panel'].split('/')[-1]}` |")
    for k, v in lr["not_refittable"].items():
        A(f"| `{k}` | NOT REFITTABLE | — | — | — | {v} |")
    A("")
    A("The stored coefficient vector is not a maximiser of the partial likelihood on the "
      "same rows in any refit. Where the stored object itself reports a failure the gap is "
      "large (74 to 83 log-likelihood units on the counterparty panels); where it reports "
      "convergence the gap is about one unit, which a different donor draw alone produces. "
      "The two patterns line up exactly with the `converged` flag, which is what shows the "
      "pinned coefficients to be an optimiser artefact rather than a real effect near unity: "
      "refitting returns `ln7 = 0.767` where the failed fits returned exactly 1.0.")
    A("")

    A("## 1. The clocks, and what the record identifies")
    A("")
    A("    A   sufficient approvals available          (the k-th STANDING approval)")
    A("    D   target first visible to a specified observer")
    A("    E   freeze executes                          (the Execution log)")
    A("    W   = E - D, the observable exposure interval")
    A("")
    A("**Measured.** A confirmed-ledger exposure interval: the seconds between a proposal "
      "appearing in a confirmed block and its execution appearing in a confirmed block.")
    A("")
    A("**Not measured.** The issuer's decision time is nowhere in the record, so the interval "
      "from the coordination start to A is unobserved. D is bounded from one side only: "
      "mempool observation, an incident report published before the issuer acts, or a leak "
      "can all make actual disclosure earlier, and nothing here bounds it from below.")
    A("")
    A("| fact | Ethereum | Tron |")
    A("|---|---|---|")
    A(f"| first approval arrives in the submission transaction (A1 = D exactly) | "
      f"{_pc(cl['eth']['first_approval_in_submission_tx'], 2)} | "
      f"{_pc(cl['tron']['first_approval_in_submission_tx'], 2)} |")
    A(f"| execution occurs inside the quorum-completing Confirmation transaction | "
      f"{_pc(cl['eth']['exec_inside_quorum_tx'], 2)} | "
      f"{_pc(cl['tron']['exec_inside_quorum_tx'], 2)} |")
    A(f"| proposals with any execution lag (E > A) | "
      f"{_pc(cl['eth']['exec_lag_gt0_share'], 2)} | "
      f"{_pc(cl['tron']['exec_lag_gt0_share'], 2)} |")
    A(f"| proposals in the wallet's history | {cl['eth']['proposals_total']:,} | "
      f"{cl['tron']['proposals_total']:,} |")
    A("")
    A("So the observed window is the approval-collection interval and almost nothing else, "
      "and execution policy cannot be a separate explanation of the median window on these "
      "wallets: the signature and the execution are the same transaction.")
    A("")
    A("### The proposal population, in full")
    A("")
    A("Studying only successful executions distorts apparent performance, so the population "
      "is every proposal the ledger records, with three mechanisms modelled rather than "
      "dropped.")
    A("")
    A("| | Ethereum | Tron |")
    A("|---|---|---|")
    for lab, key, ispc in (("proposals", "n_proposals", False),
                           ("never reached quorum (censored, not dropped)", "abandoned_share", True),
                           ("revocations", "revocations", False),
                           ("proposals carrying a revocation", "proposals_with_a_revocation", False),
                           ("execution failures", "execution_failures", False)):
        a, b = md["eth"][key], md["tron"][key]
        A(f"| {lab} | {_pc(a) if ispc else f'{a:,}'} | {_pc(b) if ispc else f'{b:,}'} |")
    A("")
    A("Two mechanisms make the quorum instant differ from the k-th confirmation, and both are "
      "reconstructed by replaying the ledger on `(block, log_index)` — never on the "
      "timestamp, because a submission, its own first confirmation, a threshold change and an "
      "execution can share one timestamp.")
    A("")
    A("1. **A proposal can raise the threshold that governs it.** Inside block 4,638,691: log "
      "19 Submission(11), log 20 Confirmation(11), log 21 RequirementChange(to 2), log 22 "
      "Execution(11). Proposal 11 *is* the proposal that raised the threshold from 1 to 2, so "
      "the threshold in force when it was submitted was 1 and it executed correctly on one "
      "signature. Ordering on timestamps applies the change to the proposal that emitted it.")
    A("2. **An owner removal destroys that owner's standing approvals, with no revocation "
      "emitted.** `isConfirmed` counts confirmations only from addresses in the *current* "
      "owner list. Proposal 1295 was submitted at block 12,457,543 by `0xe1f3c6`, which "
      "self-confirmed; `0x61d5a4` and `0xf4b51b` then confirmed at blocks 13,062,507 and "
      "13,062,520 — three confirmations, and no execution. `0xe1f3c6` had been removed as an "
      "owner at block 13,042,731, so its approval no longer counted and the proposal had "
      "fallen back below quorum. It executed only when `0x4d915d` confirmed fourth at block "
      "13,062,629. Thirteen Ethereum proposals have exactly this shape. An approval can be "
      "destroyed by a governance action rather than by a signer changing their mind — a "
      "workflow transition absent from the fixed-owner exponential benchmark.")
    A("")
    ii = out["meta"]["input_integrity"]
    A(f"With the replay, executions without a reconstructed quorum are "
      f"{ii['eth']['executions_without_a_reconstructed_quorum']} of "
      f"{ii['eth']['executed_proposals']:,} on Ethereum and "
      f"{ii['tron']['executions_without_a_reconstructed_quorum']} of "
      f"{ii['tron']['executed_proposals']:,} on Tron — zero by construction rather than by "
      f"exception, and the stage aborts if it is not.")
    A("")

    A("## 2. The hazard model")
    A("")
    A("With `M` the first substantive outgoing transfer, `lambda0` a background hazard and "
      "`lambda_R >= 0` a reaction hazard operating only while the target is on notice:")
    A("")
    A("    q(D,E) = Pr(M < E) = 1 - exp[ -lambda0*E - lambda_R*W ]")
    A("")
    A("**Derivation.** Background exposure accumulates over `[0,E]` and contributes "
      "`lambda0*E`; reaction exposure accumulates only over `[D,E]` and contributes "
      "`lambda_R*W`. The hazards are additive by assumption, so the integrated hazard is "
      "their sum and `q` is one minus the survival function. Assumed, and none of it "
      "innocuous: hazards constant in time, hazards additive, `E` unaffected by the target's "
      "behaviour, one target at a time.")
    A("")
    A("**Result 1.** `dq/dD = -lambda_R * exp[-lambda0*E - lambda_R*W] <= 0` for "
      "`lambda_R >= 0`, with equality iff `lambda_R = 0`: at fixed `E` and fixed coalition, "
      "later disclosure weakly reduces the outflow probability. Conditional on "
      "`lambda_R > 0`, which §8 tests rather than assumes.")
    A("")
    A("**Result 2, the workflow comparison.** With `dE = E2 - E1` and `dW = W2 - W1`,")
    A("")
    A("    q2 <= q1  <==>  lambda0*dE + lambda_R*dW <= 0")
    A("")
    A("so for `lambda0 > 0`, `dE > 0`, `dW < 0` a slower but less public workflow helps "
      "exactly when `lambda_R / lambda0 >= dE / (-dW)`. Off-chain signature collection is an "
      "existing mechanism to evaluate against that inequality, not a proposal, and it does "
      "not by itself imply confidentiality: the transaction service and the signers still "
      "observe the request.")
    A("")
    A("**Result 3, the pulse correction.** The estimated reaction is a pulse at `D`, not a "
      "constant elevation. With `Lambda_R(w) = integral_0^w lambda_R(u) du`, "
      "`q = 1 - exp[-lambda0*E - Lambda_R(W)]`, and because `Lambda_R` is bounded the benefit "
      "of shrinking `W` **saturates**: the tolerable extra delay can never exceed")
    A("")
    A("    dE* = Lambda_R(infinity) / lambda0")
    A("")
    A("however much disclosure is delayed. Moving `D` by more than the pulse width relocates "
      "the reaction rather than removing it; only compressing `W` below the pulse width, or "
      "removing the public record, collects the benefit, and `dE*` caps what it is worth.")
    A("")
    A("**Result 4, the null.** With a constant background hazard, "
      "`Pr(outflow within w) = 1 - exp(-lambda0*w)` rises with `w` automatically, so a "
      "measured window-length/outflow relation cannot demonstrate response to notice. §7 runs "
      "the test that can: whether movement EXCEEDS background given elapsed time.")
    A("")

    A("## 3. The order-statistic benchmark, on like-for-like terms")
    A("")
    A("With `n` owners approving independently at rate `mu` and `k` approvals required, the "
      "gap between the `j`-th and `(j+1)`-th of `n` iid exponentials is `Exp((n-j)mu)`, so "
      "`E[W] = (1/mu) sum_{j=1}^{k-1} 1/(n-j) + E[L]`. A theoretical MEAN cannot be rejected "
      "by an empirical MEDIAN, so the model's own median is solved from "
      "`P(fewer than k-1 arrivals by t) = 0.5` and each comparison below is like with like.")
    A("")
    A("| wallet | n | k | mean coefficient on 1/mu | median coefficient on 1/mu |")
    A("|---|---|---|---|---|")
    for c, lab in (("eth", "USDT Ethereum"), ("tron", "USDT Tron")):
        b = bm["nominal"][c]
        A(f"| {lab} | {b['n']} | {b['k']} | {b['mean_coefficient_over_mu']:.4f} | "
          f"{b['median_coefficient_over_mu']:.4f} |")
    A("")
    A("The benchmark cohort keeps completed freezes with unchanged owner/threshold state "
      f"and no revocation: {bm['cohort']['eth']['n']:,} Ethereum 3-of-6 proposals and "
      f"{bm['cohort']['tron']['n']:,} Tron 2-of-3 proposals. The cross-wallet null additionally "
      "assumes a common approval rate. Bootstrap intervals resample proposals, not incident "
      "clusters, and are descriptive; the comparison does not identify a threshold effect.")
    A("")
    A("| quantity | predicted ratio (ETH/Tron) | observed ratio | descriptive 95% bootstrap interval | "
      "discrepancy factor | lower bound for common deterministic L |")
    A("|---|---|---|---|---|---|")
    for name in ("median", "mean"):
        q = bm["like_for_like"][name]
        A(f"| {name} | {q['predicted_ratio']:.3f} | **{q['observed_ratio']:.3f}** | "
          f"[{q['observed_ratio_ci95'][0]:.3f}, {q['observed_ratio_ci95'][1]:.3f}] | "
          f"**{q['rejection_factor']:.2f}** | "
          f"{q['rejection_factor_lower_bound_any_L']:.2f} |")
    A("")
    A(f"Observed medians {bm['like_for_like']['median']['observed_eth_s']:,.0f} s (Ethereum) "
      f"and {bm['like_for_like']['median']['observed_tron_s']:,.0f} s (Tron); observed means "
      f"{bm['like_for_like']['mean']['observed_eth_s']:,.0f} s and "
      f"{bm['like_for_like']['mean']['observed_tron_s']:,.0f} s. Measured median execution "
      f"delay {bm['measured_execution_delay']['eth']:.0f} s and "
      f"{bm['measured_execution_delay']['tron']:.0f} s; these medians do not establish a "
      "zero mean execution delay.")
    A("")
    A("### Scope of the benchmark discrepancy")
    A("")
    A("The nominal Ethereum/Tron prediction is 0.900 for the mean and 1.087 for the median: "
      "the predicted direction differs between the two summaries. A common deterministic "
      "execution delay moves either ratio toward one. For the median the ratio remains "
      "between one and 1.087; for the mean it remains between 0.900 and one. This does not "
      "supply a bound for an arbitrary random execution delay or unequal wallet rates.")
    A("")
    A("The discrepancy concerns a homogeneous memoryless approval benchmark. It does not "
      "reject independence with unrestricted marginal hazards, and does not identify the "
      "effect of changing a threshold. §5 compares alternative fitted distributions.")
    A("")
    A("### Population and provenance")
    A("")
    A(xc["note"])
    A("")
    A("| chain | our n | our median | published n | published median | blacklist events | "
      "unpaired |")
    A("|---|---|---|---|---|---|---|")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        j = xc[c]["join"]
        A(f"| {lab} | {xc[c]['ours_n']:,} | {xc[c]['ours_median_s']:,.0f} s | "
          f"{xc[c]['published_n']:,} | {xc[c]['published_median_s']:,.0f} s | "
          f"{j['blacklist_events']:,} | {j['events_unpaired']} |")
    A("")

    A("## 4. Where the window actually goes")
    A("")
    A("| population | n | window | wait for 2nd approval | wait for approvals 3..k | "
      "execution lag |")
    A("|---|---|---|---|---|---|")
    for lab in ("eth_freeze", "tron_freeze", "eth_all", "tron_all"):
        p = wd[lab]
        A(f"| {lab.replace('_', ' ')} | {p['n']:,} | {_s(p['window_s']['p50'])} | "
          f"{_s(p['wait_second_approval_s']['p50'])} | "
          f"{_s(p['wait_remaining_approvals_s']['p50'])} | "
          f"{_s(p['execution_lag_s']['p50'])} |")
    A("")
    sh = wd["eth_freeze"]["share_of_median_window"]
    A(f"The ratios of component medians to Ethereum's median window are "
      f"{_pc(sh['wait_second_approval'])} for the second approval, "
      f"{_pc(sh['wait_remaining_approvals'])} for the remaining approval interval and "
      f"{_pc(sh['execution_lag'])} for execution. Marginal medians need not add. The observed "
      f"remaining-approval interval is "
      f"{wd['eth_freeze']['wait_remaining_approvals_s']['p50']:,.0f} s at the median, "
      f"{_pc(wd['eth_freeze']['wait_remaining_approvals_s']['p50'] / wd['tron_freeze']['window_s']['p50'])} "
      f"of Tron's median window; this is a descriptive decomposition, not a counterfactual "
      f"marginal cost of raising the threshold.")
    A("")

    A("## 5. The candidate explanations, tested")
    A("")
    A("### 5.1 The effective approver set equals the threshold")
    A("")
    A("| wallet | nominal owners | threshold | approvers on more than half of proposals | "
      "distinct signers ever | owners that never confirmed anything |")
    A("|---|---|---|---|---|---|")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        e = eff[c]
        A(f"| {lab} | {e['nominal_owners']} | {e['threshold']} | "
          f"**{e['effective_owner_count']}** | {e['distinct_signers_ever']} | "
          f"{len(e['owners_with_no_confirmation_ever'])} |")
    A("")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        e = eff[c]
        subs = ", ".join(f"`{s[:6]}` {_pc(v)}" for s, v in list(e["submitter_share"].items())[:3])
        cos = ", ".join(f"`{kk}` {_pc(v)}" for kk, v in list(e["cosigner_set_share"].items())[:3])
        A(f"- **{lab}** ({e['freeze_proposals']:,} freeze proposals). Submits: {subs}. "
          f"Supplies the remaining approvals: {cos}.")
    A("")
    A(f"With the effective owner count, the median coefficients become "
      f"{eff['eth']['effective_median_coefficient_over_mu']:.4f}/mu for Ethereum and "
      f"{eff['tron']['effective_median_coefficient_over_mu']:.4f}/mu for Tron. The predicted "
      f"median ratio is {bm['predicted_ratio_effective_n']:.4f}, giving a descriptive "
      f"discrepancy of {bm['rejection_factor_effective_n']:.2f}. The effective-count MEAN "
      f"ratio is 1.5 and is not used against an empirical median. Realised signer shares "
      f"describe who did the work, not who could have supplied an alternative approval.")
    A("")
    A("### 5.2 Fixed-state homogeneous exponential gap benchmark")
    A("")
    it = out["independence_tests"]["eth"]
    A("With `n` owners and the submitter's approval already in, the wait for the second "
      "approval is `Exp((n-1)mu)` and the wait from the second to the third is `Exp((n-2)mu)`, "
      f"so the second gap should be LONGER, by {it['predicted_gap_ratio_independent_race']:.2f}.")
    A("")
    A("| quantity | value |")
    A("|---|---|")
    A(f"| median wait, submission to 2nd approval | {_s(it['median_gap_first_to_second_s'])} |")
    A(f"| median wait, 2nd approval to k-th | {_s(it['median_gap_second_to_kth_s'])} |")
    A(f"| observed ratio | {it['observed_gap_ratio']:.4f} |")
    A(f"| predicted ratio | {it['predicted_gap_ratio_independent_race']:.2f} |")
    A(f"| **observed discrepancy factor** | **{it['rejection_factor']:.0f}x** |")
    A(f"| last two approvals in the same block | {_pc(it['same_block_share_last_two'])} |")
    A(f"| n | {it['n']:,} |")
    A("")
    A("The primary cohort uses six owners, three required approvals and no intervening "
      "workflow change. These are marginal-gap medians, not an inferential rejection "
      "probability. The pattern is inconsistent with identical memoryless response clocks. "
      "Independent clocks with a fixed waiting period or other nonconstant hazards can "
      "also generate a long first gap followed by a short second one. Tron has no second gap.")
    A("")
    A("| historical owners | proposals | observed gap ratio | exponential null ratio |")
    A("|---|---|---|---|")
    for n, r in it["by_owner_count"].items():
        A(f"| {n} | {r['n']:,} | {r['observed_gap_ratio']:.6f} | "
          f"{r['predicted_gap_ratio_independent_race']:.6f} |")
    A("")
    A("### 5.3 Per-signer approval rates")
    A("")
    A("Full-history descriptive rates replay dynamic risk spells: unsigned owners enter on "
      "addition, exit on removal, and re-enter after revocation. Stored approvals are "
      "restored if an owner is re-added. Observation stops at first standing quorum or "
      "the snapshot. Durations below start at each risk spell's entry, not necessarily "
      "the proposal's submission. Full rows in `results/approval_signers.csv`.")
    A("")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        A(f"**{lab}**")
        A("")
        A("| signer | risk spells | approval events | proposal share approved | exposure (h) | MLE rate (/h) | "
          "median completed risk-spell duration |")
        A("|---|---|---|---|---|---|---|")
        for r in out["signer_rates"][c]:
            mr = r["median_response_s_when_responding"]
            A(f"| `{r['signer'][:10]}` | {r['risk_spells']:,} | {r['confirmed']:,} | "
              f"{_pc(r['share_confirmed'])} | {r['exposure_h']:,.0f} | "
              f"{r['rate_per_h']:.2e} | {_s(mr) if mr else '—'} |")
        A("")
    A("Owners are not exchangeable: the share of eligible proposals approved runs from 0% to "
      "98%. And the exponential rate and the observed median approval delay disagree by orders "
      "of magnitude for every active signer, because the rate is pulled down by a long tail "
      "of proposals that wait weeks or are abandoned. An exponential cannot hold a median of "
      "hours and a mean of months at once.")
    A("")
    A("### 5.4 Working hours and weekday")
    A("")
    A("The wait for the second approval varies with the UTC hour of filing by a factor of "
      f"{out['calendar']['eth']['hour_of_day_spread_factor']:.0f} on Ethereum and "
      f"{out['calendar']['tron']['hour_of_day_spread_factor']:.0f} on Tron (hours with at "
      "least 20 proposals). Weekday medians:")
    A("")
    A("| chain | Mon | Tue | Wed | Thu | Fri | Sat | Sun |")
    A("|---|---|---|---|---|---|---|---|")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        row = out["calendar"][c]["median_wait_by_submission_weekday_mon0"]
        cells = " | ".join(
            (f"{row[str(w)]['median_s']:,.0f} s (n={row[str(w)]['n']:,})" if str(w) in row else "—")
            for w in range(7))
        A(f"| {lab} | {cells} |")
    A("")
    A("### 5.5 Model comparison on one prediction target, held out by period")
    A("")
    A(f"Target: {md['eth']['target']}. Fitted on proposals before the cutoff with every "
      "training observation censored AT the cutoff, so no model sees an outcome that had not "
      "yet happened; the cutoff is snapped to a UTC day boundary so a same-day submission "
      "batch cannot be split across train and test. Owner sets and thresholds are the "
      "historical ones at submission. Every forecast is censored at 30 days, the first "
      "subsequent owner/threshold/revocation change, or the observation cutoff. Changes "
      "censor observations rather than remove proposals. Such censoring may be informative, "
      "so this target does not identify delays under changing future governance.")
    A("")
    A("- **B0** historical issuer-and-period baseline: a lognormal approval delay fitted by "
      "censored MLE on the wallet's own recent history, with no workflow structure at all. It "
      "uses exactly the same preceding-year proposal cohort as Q1–Q5. The all-history "
      "sensitivity below also uses a matched cohort for every model.")
    A("- **Q1** independent-signers quorum, one common approval rate.")
    A("- **Q2** Q1 plus per-signer heterogeneity.")
    A("- **Q3** Q2 plus calendar effects (three-hour UTC blocks crossed with weekday/weekend).")
    A("- **Q4** Q2 plus a shared proposal-level delay (Gamma frailty); `a -> infinity` "
      "recovers Q2.")
    A("- **Q5** sequential stages: the m-th outstanding approval waits `Exp(nu_m)` from the "
      "(m-1)-th, and which owner supplies it is a separate Plackett-Luce draw.")
    A("")
    names = ("b0", "q1", "q2", "q3", "q4", "q5")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        m = md[c]
        A(f"**{lab}** — {m['n_proposals']:,} proposals, held out from {m['heldout_cut_utc']} "
          f"({m['heldout_proposals']:,} proposals, {m['training_proposals']:,} training). "
          f"Observed held-out median approval delay {_s(m['observed_median_approval_s'])}, "
          f"p90 {_s(m['observed_p90_approval_s'])}.")
        A("")
        A("| model | params | **held-out logL** | per proposal | predicted median | "
          "predicted p90 | predicted/observed median |")
        A("|---|---|---|---|---|---|---|")
        best = max(names, key=lambda k: m[k]["heldout"]["loglik"])
        for k in names:
            s = m[k]
            st = "**" if k == best else ""
            pov = s["predicted_over_observed_median"]
            A(f"| {st}{k.upper()}{st} | {s['params']} | {st}{s['heldout']['loglik']:,.0f}{st} | "
              f"{s['heldout']['loglik_per_proposal']:.2f} | "
              f"{_s(s['predicted_median_s'])} | {_s(s['predicted_p90_s'])} | "
              + (f"{pov:.2f} |" if pov else "— |"))
        A("")
        A(f"Training censor outcomes: {m['training_censor_counts']}. Held-out outcomes: "
          f"{m['heldout_censor_counts']}. Quantiles are obtained by deterministic mixture "
          "inversion; values beyond 30 days extrapolate outside the scoring horizon.")
        A("")
        A("Calibration uses the full held-out cohort: observed probabilities are Kaplan-Meier "
          "estimates, requiring noninformative censoring. Governance censoring may violate "
          "that assumption; the machine-readable table reports censor counts per horizon.")
        A("")
        A("Matched all-history sensitivity (same held-out target):")
        A("")
        A("| model | training proposals | held-out logL per proposal |")
        A("|---|---|---|")
        ah = m["all_history_sensitivity"]
        for k in names:
            A(f"| {k.upper()} | {ah['training_proposals']:,} | "
              f"{ah[k]['heldout']['loglik_per_proposal']:.4f} |")
        A("")
        A("| horizon | n | observed | " + " | ".join(k.upper() for k in names) + " |")
        A("|---|---|---|" + "---|" * len(names))
        for i, row in enumerate(m["b0"]["calibration"]):
            cells = " | ".join(_pc(m[k]["calibration"][i]["predicted"]) for k in names)
            A(f"| {_s(row['horizon_s'])} | {row['n']:,} | {_pc(row['observed'])} | {cells} |")
        A("")
    A("| wallet | fitted frailty shape a | proposal-level multiplier SD / mean |")
    A("|---|---|---|")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        a = md[c]["fitted"]["q4_frailty_shape_a"]
        A(f"| {lab} | {a:.3f} | {1 / math.sqrt(a):.2f} |")
    A("")
    A("**Scope of the frailty comparison.** The Gamma model allows shared proposal "
      "heterogeneity, but its fit does not identify dependence separately from misspecified "
      "marginal hazards, urgency or calendar structure. Its survival and density are now "
      "evaluated using the exact Gamma Laplace transform: a finite 32-node approximation "
      "previously understated long-tail survival and exaggerated its held-out loss. Model "
      "rankings concern these fitted distributions and this chronological split only.")
    A("")
    A("### 5.6 Execution policy, and the batch-clearance tail")
    A("")
    A("Execution policy is measured out as an explanation of the median window: execution "
      f"occurs inside the quorum-completing transaction "
      f"({_pc(cl['eth']['exec_inside_quorum_tx'], 1)} Ethereum, "
      f"{_pc(cl['tron']['exec_inside_quorum_tx'], 1)} Tron), the median execution lag is zero "
      f"on both wallets, and only {_pc(cl['eth']['exec_lag_gt0_share'], 2)} / "
      f"{_pc(cl['tron']['exec_lag_gt0_share'], 2)} of proposals have any lag. The "
      "batch-clearance episodes in the tail are therefore batched APPROVALS, not deferred "
      "executions: the pending proposals were waiting for a signature, not for someone to "
      "press execute.")
    A("")
    A("### 5.7 Structure versus approver identity, within issuer")
    A("")
    A("The one within-issuer change in authorisation structure is Ethereum's move from 3-of-5 "
      "to 3-of-6 on 2021-08-17, which holds `k` fixed and raises `n`. The benchmark predicts "
      f"the window falls by {(1 - harmonic_gap(6, 3) / harmonic_gap(5, 3)):.1%}.")
    A("")
    A("| era | n | median window | median wait for 2nd approval |")
    A("|---|---|---|---|")
    for c in ("eth", "tron"):
        for e in out["regimes"][c]:
            A(f"| {e['era']} | {e['n']:,} | {_s(e['median_window_s'])} | "
              f"{_s(e['median_wait_second_approval_s'])} |")
    A("")
    A("This comparison cannot identify the coalition-size effect and is not offered as if it "
      "could: the owner addition coincides with a new submitter and a new co-signing pair, and "
      "the middle era contains the 2021-2022 batch-clearance episodes. What it shows is that "
      "changes in WHO approves, at fixed `n` and `k`, move the window by far more than the "
      "structural prediction.")
    A("")
    A("| chain | n | k | submitter | 2nd approver | proposals | median wait for 2nd |")
    A("|---|---|---|---|---|---|---|")
    for c, lab in (("eth", "Ethereum"), ("tron", "Tron")):
        for r in out["responder_heterogeneity"][c]:
            A(f"| {lab} | {r['owners']} | {r['threshold']} | `{r['submitter']}` | "
              f"`{r['second']}` | {r['n']:,} | "
              f"{_s(r['median_wait_second_approval_s'])} |")
    A("")
    A("Conditioning on the realised second approver conditions on an outcome, so no per-signer "
      "causal reading is available. Read as a variance decomposition it is still decisive: "
      "inside the single configuration `n=6, k=3` the median wait ranges over more than two "
      "orders of magnitude, against a structural prediction worth 23%.")
    A("")

    A("## 6. The background hazard lambda0")
    A("")
    A("Estimated from pre-submission behaviour using pre-event information only: each treated "
      "unit contributes its PRE window `[s - W, s)` with `W = min(e - s, 24 h)`, and the "
      "outcome is any outgoing USDT transfer in it. Nothing at or after the submission enters "
      "this estimate.")
    A("")
    A("| quantity | value |")
    A("|---|---|")
    A(f"| units | {l0['n']:,} |")
    A(f"| pre-period first-outflow events | {l0['events_pre']:,} |")
    A(f"| mean / median exposure | {l0['mean_exposure_h']:.2f} h / "
      f"{l0['median_exposure_h']:.2f} h |")
    A(f"| **lambda0 (MLE)** | **{l0['lambda0_per_h']:.5f} /h** "
      f"[{l0['ci95_per_h'][0]:.5f}, {l0['ci95_per_h'][1]:.5f}], profile likelihood |")
    A(f"| equivalently | {l0['lambda0_per_h'] * 24:.4f} /day; a 3.9 h window carries "
      f"{_pc(1 - math.exp(-l0['lambda0_per_h'] * 3.9), 2)} background outflow probability |")
    A(f"| recurrent-transfer rate over the same exposure | "
      f"{l0['recurrent_rate_per_h']:.5f} transfers/h |")
    A("")
    A("**The denominator must match the numerator's reference population.** `lambda_R` is a "
      "treated-versus-control contrast, so dividing it by a `lambda0` estimated on the "
      "treated units' own pre-window mixes populations. The treated pre-window runs hot: "
      f"weighted pre-incidence {_pc(l0['treated_pre_incidence'], 3)} on the treated units "
      "against the matched controls below. The design threshold in §8 therefore uses the "
      "control-based figure, with the treated-based one kept as a sensitivity row.")
    A("")
    A("| design | control rows | weighted mass | pre-events | pre-incidence | "
      "**lambda0 (/h)** | 95% CI |")
    A("|---|---|---|---|---|---|---|")
    for design, cv in l0["from_matched_controls"].items():
        A(f"| {design} | {cv['control_rows']:,} | {cv['weighted_control_mass']:,.0f} | "
          f"{cv['pre_events']:,} | {_pc(cv['pre_incidence_weighted'], 3)} | "
          f"**{cv['lambda0_per_h']:.5f}** | "
          f"[{cv['ci95_per_h'][0]:.5f}, {cv['ci95_per_h'][1]:.5f}] |")
    A("")
    A("**A constant hazard common to all frozen addresses is rejected.** A Gamma-distributed "
      f"hazard gives `lambda_bar = {l0['frailty']['lambda0_per_h']:.4f} /h` with shape "
      f"`a = {l0['frailty']['shape_a']:.4f}`, a likelihood-ratio statistic of "
      f"{l0['frailty']['lr_vs_exp']:.1f} on 1 df. A shape that small is extreme dispersion. So "
      "`lambda0` as a scalar is a property of the (address, window) pairing the issuer chose, "
      "not of a population — which is why §8 works with the RATIO `lambda_R/lambda0`, "
      "identified by a covariate-adjusted hazard model even where the level does not "
      "transport.")
    A("")

    A("## 7. What q(D,E) predicts with lambda_R = 0")
    A("")
    np_ = l0["null_prediction_lambdaR_zero"]
    A("| quantity | value |")
    A("|---|---|")
    A(f"| observed POST incidence | {_pc(np_['observed_post_incidence'], 2)} "
      f"({l0['events_post']:,} of {l0['n']:,}) |")
    A(f"| predicted, lambda_R = 0, constant hazard | "
      f"{_pc(np_['predicted_constant_hazard'], 2)} |")
    A(f"| predicted, lambda_R = 0, heterogeneous hazard | "
      f"{_pc(np_['predicted_frailty'], 2)} |")
    A(f"| **observed / predicted** | **{np_['observed_over_predicted_constant']:.3f}** "
      f"(constant), {np_['observed_over_predicted_frailty']:.3f} (heterogeneous) |")
    A("")
    A("Observed movement does not exceed the background null; it falls slightly below it. By "
      "window length:")
    A("")
    A("| window bucket | n | mean W | PRE observed | POST observed | POST predicted "
      "(constant) | POST predicted (heterogeneous) |")
    A("|---|---|---|---|---|---|---|")
    for r in l0["calibration"]:
        A(f"| {r['bucket']} | {r['n']:,} | {r['mean_W_h']:.2f} h | "
          f"{_pc(r['pre_observed'], 2)} | {_pc(r['post_observed'], 2)} | "
          f"{_pc(r['post_pred_null_exp'], 2)} | {_pc(r['post_pred_null_frailty'], 2)} |")
    A("")
    A("The rising POST column across the first buckets — the shape the descriptive gradient "
      "reports — is reproduced by a model in which nothing reacts to anything, because a "
      "longer window mechanically offers more exposure. In the longest bucket observed "
      "incidence is far BELOW the constant-hazard null, which is the issuer's prioritisation "
      "showing through. Neither the level nor the slope of the observed relation is evidence "
      "of response to notice.")
    A("")

    A("## 8. Bounding lambda_R, and the design threshold")
    A("")
    A("Under proportional hazards the treated-versus-control hazard ratio is "
      "`(lambda0 + lambda_R)/lambda0`, so `lambda_R/lambda0 = HR - 1` with the same interval. "
      "An observational hazard ratio does not IDENTIFY `lambda_R`; what it supports is a "
      "bound, which is what the design question needs.")
    A("")
    A("| design | variant | HR (whole exposure) | lambda_R/lambda0 | p |")
    A("|---|---|---|---|---|")
    for design, variants in lr["by_design"].items():
        for variant, rec in variants.items():
            w = rec.get("whole_exposure")
            if not w:
                continue
            A(f"| {design} | {variant} | {w['hr']:.3f} [{w['lo']:.3f}, {w['hi']:.3f}] | "
              f"**{w['ratio']:+.3f}** [{w['ratio_lo']:+.3f}, {w['ratio_hi']:+.3f}] | "
              f"{w['p']:.4g} |")
    A("")
    A("| design | variant | bin | HR | lambda_R/lambda0 | p |")
    A("|---|---|---|---|---|---|")
    for design, variants in lr["by_design"].items():
        for variant, rec in variants.items():
            for sb in rec.get("shape", []):
                A(f"| {design} | {variant} | {sb['label']} | {sb['hr']:.3f} "
                  f"[{sb['lo']:.3f}, {sb['hi']:.3f}] | {sb['ratio']:+.3f} "
                  f"[{sb['ratio_lo']:+.3f}, {sb['ratio_hi']:+.3f}] | {sb['p']:.4g} |")
    A("")
    A("The excess is concentrated in the first fifteen minutes and turns negative afterwards. "
      "A negative `lambda_R` is outside the model, so the honest statement is that the "
      "constant-hazard reaction term is misspecified: what the data support is a PULSE at "
      "disclosure.")
    A("")
    A("### Inference: why the clustered z cannot carry the shape claim")
    A("")
    A("| design | rows | distinct controls | reuse mean / max | addresses in both roles | "
      "clusters on control | clusters on batch | components | largest share |")
    A("|---|---|---|---|---|---|---|---|---|")
    for design, d in dep.items():
        A(f"| {design} | {d['rows']:,} | {d['distinct_control_addresses']:,} | "
          f"{d['control_reuse_mean']:.2f} / {d['control_reuse_max']} | "
          f"{d['addresses_in_both_roles']:,} | {d['clusters_on_control_address']:,} | "
          f"{d['clusters_on_submission_batch']:,} | {d['connected_components']:,} | "
          f"{_pc(d['largest_component_share'])} |")
    A("")
    A("Two different objections must not be conflated. The dependence-in-matched-comparisons "
      "objection — controls matched with replacement and reused — is answered by the data "
      "elsewhere in this project: design effects at most 1.083 and no significance verdict "
      "flipping. The objection this table raises is separate and is NOT answered: union each "
      "pair with its primary control, its treated address and its (chain, submission-instant) "
      "batch and the panel does not decompose into many small clusters but into a handful, one "
      "holding most of the rows. The effective cluster count is about two, so no sandwich "
      "estimator on this panel is trustworthy — including on the shape contrast. Every "
      "model-based z in this section is therefore a diagnostic, not inference.")
    A("")
    A("### Design-based inference for the shape claim")
    A("")
    A("Randomisation inference needs no independence across pairs: it inherits validity from "
      "the timing of the intervention, the one thing that can be reassigned. The statistic is "
      f"a linear trend over the four ordered bins with contrast {TREND_C.tolist()}, each "
      "bin's weighted log-rank score standardised by its own score variance; positive means "
      "front-loaded. A trend over ordered bins also has power the first-bin contrast lacks.")
    A("")
    if ri:
        A(next(iter(ri.values()))["placebo_design"] + ".")
        A("")
        A("**Common support is the whole design.** A unit can only be scored at a "
          "displacement that post-dates its first observed transfer. Admitting each unit "
          "wherever it happens to be eligible makes the observed draw at shift 0 the largest "
          "sample of all 53, and because the trend statistic is a sum of standardised "
          "log-rank scores it grows with the event count — so the observed value would be "
          "extreme partly by construction, and the placebo values drift down with "
          "displacement. Every draw below, INCLUDING the observed one, is therefore "
          "restricted to the units eligible at all 52 displacements. That costs most of the "
          "sample and is worth it: a valid test on the common support beats an invalid one "
          "on everything.")
        A("")
        A("| design | seed | common support | full panel | observed trend | placebo mean "
          "(sd) | placebo range | **permutation p** |")
        A("|---|---|---|---|---|---|---|---|")
        for design, r in ri.items():
            pr = r["primary"]
            t = pr["trend"]
            A(f"| {design} | {r['seed']} | {pr['common_support_units']:,} units, "
              f"{pr['observed']['n_events']:,} events | {pr['full_panel_units']:,} | "
              f"**{t['observed']:.2f}** | {t['mean']:.2f} ({t['sd']:.2f}) | "
              f"[{t['min']:.2f}, {t['max']:.2f}] | **{t['p_two_sided']:.4f}** |")
        A("")
        A("| design | first-bin z, observed | placebo mean (sd) | permutation p |")
        A("|---|---|---|---|")
        for design, r in ri.items():
            fb = r["primary"].get("first_bin_z")
            if fb:
                A(f"| {design} | {fb['observed']:.2f} | {fb['mean']:.2f} ({fb['sd']:.2f}) | "
                  f"{fb['p_two_sided']:.4f} |")
        A("")
        surv = [d for d, r in ri.items()
                if r["primary"]["trend"]["p_two_sided"] <= 0.05]
        if surv:
            A(f"On the common support the shape statistic falls outside the placebo "
              f"distribution in: {', '.join(surv)}. Where it does, the front-loaded shape "
              f"survives inference that does not depend on the collapsed dependence "
              f"structure, at the reduced n stated above.")
        else:
            A("**On the common support the observed shape statistic is NOT distinguishable "
              "from the placebo distribution in either design.** That is the finding. The "
              "earlier p = 0.019 was computed on variable support, where the observed draw "
              "was the largest sample of all 53, and it is withdrawn. What the data support "
              "is that a timing signature is visible in the point estimates and is not "
              "separable from the null once the sample is held fixed across draws — so the "
              "front-loading claim must not appear as an established result.")
            A("")
            below = [d for d, r in ri.items()
                     if r["primary"]["trend"]["observed"] < r["primary"]["trend"]["mean"]]
            if below:
                A(f"Stronger than a non-rejection, and worth stating on its own: in "
                  f"{', '.join(below)} the observed statistic falls BELOW the placebo mean. "
                  f"The observed draw is not merely inside the null distribution, it is on "
                  f"the unremarkable side of its centre.")
                A("")
            A("**What this does and does not license.** A non-rejection at this event count "
              "cannot exclude a front-loaded hazard either. The honest position is that THIS "
              "DESIGN DOES NOT RESOLVE THE QUESTION — not that the hazard is flat. Those are "
              "different statements. The common-support restriction buys validity by "
              "discarding most of the sample, so the test that remains has little power, and "
              "a non-rejection in the second design carries correspondingly little "
              "information about the absence of an effect.")
        A("")
        A("Secondary variants, reported because they diagnose why the variable-support "
          "version failed and never as the primary test:")
        A("")
        A("| design | variable-support p | scale-normalised p | drift-adjusted p | "
          "corr(trend, weeks displaced) | observed units (placebo range) |")
        A("|---|---|---|---|---|---|")
        for design, r in ri.items():
            sv = r["secondary_variable_support"]
            dr = sv.get("drift_adjusted") or {}
            A(f"| {design} | {sv['trend']['p_two_sided']:.4f} | "
              f"{sv['scale_normalised']['p_two_sided']:.4f} | "
              f"{dr.get('p_two_sided', float('nan')):.4f} | "
              f"{dr.get('corr_trend_vs_weeks', float('nan')):+.3f} | "
              f"{sv['observed_units']:,} ({sv['placebo_units_range'][0]:,}-"
              f"{sv['placebo_units_range'][1]:,}) |")
        A("")
        for design, r in ri.items():
            A(f"- {design}: outcome reconstruction agrees with the panel's own outcome column "
              f"at shift 0 on {_pc(r['outcome_reconstruction_agreement_at_shift_0'], 2)} of "
              f"rows, history coverage {_pc(r['history_coverage'], 1)}.")
        A("")
    A("### The design threshold, with uncertainty")
    A("")
    A(dt["denominator_note"])
    A("")
    A("`dE* = Lambda_R(infinity)/lambda0`, taking the first-bin excess integrated over its "
      "15 minutes as the whole pulse.")
    A("")
    A("**Why the ceiling in HOURS does not move under the denominator repair, and what "
      "does.** `Lambda_R` is itself measured as a multiple of `lambda0` — the bins estimate "
      "`HR - 1`, a ratio — so `dE* = Lambda_R(inf)/lambda0` cancels the level entirely and "
      "is a function of the hazard RATIO alone. Correcting the reference population "
      "therefore cannot change it, and a reader who saw the objection should not read the "
      "unchanged minutes as the objection being ignored. What the repair does change is the "
      "ABSOLUTE risk the concealment removes, which is `dE* x lambda0` and so scales "
      "directly with the level: the control-based `lambda0` is roughly half the "
      "treated-based one, so the absolute benefit roughly halves. Both are printed below, "
      "and the absolute figure is the one the design question turns on.")
    A("")
    A("| design | lambda0 used (/h) | Lambda_R(inf)/lambda0 | design ceiling dE* | "
      "absolute risk removed (control-based) | same, treated-based |")
    A("|---|---|---|---|---|---|")
    for design, b in dt["by_design"].items():
        if "design_ceiling_total_extra_delay_h" not in b:
            A(f"| {design} | — | — | unavailable: {b.get('unavailable')} | — | — |")
            continue
        c1 = b["design_ceiling_total_extra_delay_h"]
        c2 = b["design_ceiling_absolute_risk_reduction"]
        c3 = b["design_ceiling_absolute_risk_reduction_treated_based"]
        A(f"| {design} | {b['lambda0_per_h_used']:.5f} | "
          f"{c1['est']:.3f} h [{c1['lo']:.3f}, {c1['hi']:.3f}] | "
          f"**{c1['est'] * 60:.1f} min** [{c1['lo'] * 60:.1f}, {c1['hi'] * 60:.1f}] | "
          f"{_pc(c2['est'], 2)} [{_pc(c2['lo'], 2)}, {_pc(c2['hi'], 2)}] | "
          f"{_pc(c3['est'], 2)} |")
    A("")
    wf = out["workflow_comparison"]["by_design"]
    A("| design | chain | median window | break-even extra delay | as a share of the window |")
    A("|---|---|---|---|---|")
    for design, per in wf.items():
        for c, cl_ in (("eth", "Ethereum"), ("tron", "Tron")):
            b = per[c]
            A(f"| {design} | {cl_} | {b['median_window_h']:.2f} h | "
              f"{b['break_even_extra_delay_h'] * 60:.1f} min | "
              f"{_pc(b['break_even_as_share_of_median_window'])} "
              f"[{_pc(b['break_even_ci_share'][0])}, {_pc(b['break_even_ci_share'][1])}] |")
    A("")
    A("**The answer to the design question, and what kind of answer it is.** A workflow that "
      "removes the public pending record while holding the required coalition fixed is worth "
      "having only if it adds less than the ceiling above to coordination — a few per cent of "
      "the current median window. This is a SENSITIVITY ANALYSIS, not an estimated causal "
      "benefit: `lambda_R` is not identified by an observational hazard ratio. Note also what "
      "the interval is and is not. The counterparty interval spans zero to a large effect, so "
      "it is NOT a precisely estimated null and excludes nothing on the low side. What both "
      "designs do exclude is a large benefit: under 45 minutes of tolerable extra delay at the "
      "95% upper limit. That upper bound is the decision-relevant result.")
    A("")
    A(out["workflow_comparison"]["caveat"])
    A("")

    A("## 9. Assumed, measured, and not shown")
    A("")
    A("**Measured.** The three clocks and their decomposition; that the first approval and the "
      "public submission are the same instant; that execution is atomic with the "
      "quorum-completing approval; the owner set and threshold in force at every log position, "
      "validated by zero confirmations from a non-owner and zero executions without a "
      "reconstructed quorum; that an owner removal destroys standing approvals; per-signer "
      "participation and approval rates; the rejection of the order-statistic benchmark on "
      "like-for-like median and mean; the rejection of independent parallel approval; the "
      "held-out ranking of six models on one prediction target; `lambda0` from pre-submission "
      "behaviour; the bound on `lambda_R/lambda0` from converged refits; and the placebo "
      "distribution of the shape statistic.")
    A("")
    A("**Assumed.** Additive and, in the benchmark form, constant hazards; a fixed enforcement "
      "timeline; `E` independent of the target's behaviour, which is doubtful since the issuer "
      "executes fast where funds are moving; proportional hazards for the mapping "
      "`lambda_R/lambda0 = HR - 1`; and that whole-week displacement holds calendar position "
      "and activity regime fixed well enough for the placebo distribution to be a null.")
    A("")
    A("**Not shown.** That `q` measures evasion: it models an OUTFLOW EVENT, and calling that "
      "evasion, or equating it with dollars lost, needs the separate evidence in "
      "`results/drain_classified.md`. That the threshold has no effect on approval delay: what "
      "is shown is that its predicted effect has the wrong sign and that the effective "
      "approver count equals the threshold, so the cross-chain contrast cannot identify a "
      "threshold effect either way. That targets respond to publication: the cumulative "
      "estimate is at or below zero, and only the shape is supported. That signers coordinate: "
      "the frailty term identifies dependence within a proposal, not its mechanism. And "
      "nothing here bounds actual disclosure from below, so a target that learned of a freeze "
      "before the submission was mined is invisible to every estimate in this file.")
    A("")
    with open("results/timing_model.md", "w") as f:
        f.write("\n".join(L))


def write_timing_outputs(out):
    """Publish only audited timing results, without refreshing obsolete behavior bounds."""
    with open("results/timing_model.json", "w") as f:
        json.dump(out, f, indent=1, sort_keys=False, default=float)
    with open("results/approval_signers.csv", "w", newline="") as f:
        fields = ["chain", "signer", "eligible_proposals", "risk_spells", "confirmed", "share_confirmed",
                  "exposure_h", "rate_per_h", "rate_se_per_h", "median_response_s_when_responding"]
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for chain, rows in out["signer_rates"].items():
            w.writerows({"chain": chain, **r} for r in rows)

    lines = ["# Approval timing: auditable cohorts and common prediction target", "",
             "Generated offline by `python3 scripts/approval_model.py --stage estimate --timing-only`.",
             "This output contains timing measurements only; it does not estimate target reaction or causal bounds.",
             "", "## Data and workflow reconstruction", "",
             "Owner entry/removal and revocation are replayed into signer risk spells. An owner "
             "is not exposed while ineligible; re-added owners retain stored approvals. "
             "The first standing quorum, not a raw confirmation count, ends the approval clock.", ""]
    for c in ("eth", "tron"):
        d = out["meta"]["input_integrity"][c]
        lines.append(f"- {c}: {d['proposals']:,} proposals; "
                     f"{d['executed_proposals']:,} executions; "
                     f"{d['executions_without_a_reconstructed_quorum']} executions without reconstructed quorum.")
    lines += ["", "## Homogeneous exponential benchmark", "",
              "The within-wallet comparison is stratified by historical owner count and "
              "excludes intervening governance/revocation changes. It contrasts marginal "
              "gap medians for completed freezes; the discrepancy is not a p-value or a "
              "test of independence under unrestricted marginal hazards.", "",
              "| owners | proposals | first remaining gap median (s) | next gap median (s) | observed ratio | exponential ratio |",
              "|---|---|---|---|---|---|"]
    for n, row in out["independence_tests"]["eth"]["by_owner_count"].items():
        lines.append(f"| {n} | {row['n']} | {row['median_gap_first_to_second_s']:.1f} | "
                     f"{row['median_gap_second_to_kth_s']:.1f} | {row['observed_gap_ratio']:.8f} | "
                     f"{row['predicted_gap_ratio_independent_race']:.6f} |")
    bm = out["benchmark"]
    lines += ["", "Cross-wallet comparisons additionally assume the same approval rate. "
              "The nominal theoretical median ratio is 1.08664 and the mean ratio is 0.9. "
              "A common deterministic execution delay moves either ratio toward one; "
              "no bound for arbitrary random delays is asserted.", "",
              f"The effective-count median ratio is {bm['predicted_ratio_effective_n']:.6f}; "
              "the effective-count mean ratio of 1.5 is not compared with a median.", "",
              "## Matched-window held-out comparison", "",
              out["models"]["eth"]["target"] + ".", "",
              "All six primary models use the same preceding-year proposals. The sensitivity "
              "uses the same full-history proposals for all six. Changes cause censoring, "
              "not retrospective exclusion. Governance censoring may be informative. "
              "Calendar effects are periodic beyond the fit horizon; Gamma-mixture scores "
              "use the exact Laplace transform, not finite quadrature.", ""]
    names = ("b0", "q1", "q2", "q3", "q4", "q5")
    for c in ("eth", "tron"):
        m = out["models"][c]
        lines += [f"### {c}", "",
                  f"Held out from {m['heldout_cut_utc']}; {m['training_proposals']:,} "
                  f"preceding-year training proposals and {m['heldout_proposals']:,} held out.", "",
                  f"Training outcomes: `{m['training_censor_counts']}`. "
                  f"Held-out outcomes: `{m['heldout_censor_counts']}`.", "",
                  "| model | primary logL/proposal | all-history logL/proposal | predicted P(quorum within 1 h) |",
                  "|---|---|---|---|"]
        for name in names:
            lines.append(f"| {name.upper()} | {m[name]['heldout']['loglik_per_proposal']:.6f} | "
                         f"{m['all_history_sensitivity'][name]['heldout']['loglik_per_proposal']:.6f} | "
                         f"{m[name]['calibration'][0]['predicted']:.6f} |")
        one = m["b0"]["calibration"][0]
        lines += ["", f"Observed one-hour incidence: {one['observed']:.6f} "
                  f"(full-cohort Kaplan-Meier; {one['censored_by_horizon']} censored before/at one hour). "
                  "Calibration requires noninformative censoring. Model quantiles beyond "
                  "30 days, retained in JSON, are extrapolations outside the scoring horizon.", ""]
    lines += ["The model comparison concerns these distributions, this forecast horizon and "
              "this chronological split. It does not isolate dependence from nonconstant "
              "marginal hazards, operational regime changes or urgency.", ""]
    with open("results/timing_model.md", "w") as f:
        f.write("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="estimate",
                    choices=["fetch", "cox", "estimate", "all"])
    ap.add_argument("--timing-only", action="store_true",
                    help="write timing results without obsolete Cox/reaction calculations")
    args = ap.parse_args()
    if args.timing_only and args.stage != "estimate":
        ap.error("--timing-only requires --stage estimate")
    os.makedirs("data", exist_ok=True)
    os.makedirs("results", exist_ok=True)
    if args.stage in ("fetch", "all"):
        ekey = os.environ.get("ETHERSCAN_API_KEY")
        tkey = os.environ.get("TRONGRID_API_KEY")
        if not ekey or not tkey:
            sys.exit("set ETHERSCAN_API_KEY and TRONGRID_API_KEY (see .env.local)")
        print("fetching Ethereum multisig logs", flush=True)
        fetch_eth_events(ekey)
        print("fetching Tron Confirmation events", flush=True)
        fetch_tron_confirmations(tkey)
    if args.stage in ("cox", "all"):
        print("refitting survival models with lifelines", flush=True)
        refit_survival()
    if args.stage in ("estimate", "all"):
        if args.timing_only:
            write_timing_outputs(estimate(timing_only=True))
        else:
            estimate()


if __name__ == "__main__":
    main()

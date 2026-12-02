#!/usr/bin/env python3
"""Reader for the Ethereum USDT transfer histories of the covered blacklist addresses.

Store    data/eth_histories/part-NN.csv.gz, written by scripts/fetch_eth_histories.py: one row
         per (fetch address, USDT transfer) in which the address is sender or recipient,
         from the token's first block to END_BLOCK. A transfer between two fetch addresses
         appears once under each. Rows are grouped by address and, within an address, in
         the provider's ascending order (block, then position in the block).
Columns  address, block, tx_index, ts, tx_hash, from, to, value_raw
         (value_raw in base units, 10^-6 USDT; addresses and hashes lower-case hex; the
         endpoint gives the transaction's index in its block but no log index)
Status   data/eth_histories_status.csv: per address the requests made, rows held, whether
         the history is complete to END_BLOCK, and the first and last block held. An
         incomplete history is an ascending prefix that ends on a whole block.
Fetch    data/eth_histories_spec.csv lists the fetch addresses; coverage is membership of
         that list with at least one row.

First    The descriptive drain tables and the classification were computed on a first
reading  reading of these histories, a third-party export of the same endpoint that is not
         released. Its rule, observed by comparing it row by row with this store
         (scripts/compare_eth_export.py, results/eth_histories_export_comparison.json): one
         page per address, so the first ROW_CAP rows, oldest first; within it, rows equal on
         (transaction hash, sender, recipient, value) kept once. `first_reading()` applies
         that rule, so those tables stay what they were; they flag an address that still
         holds ROW_CAP rows as a lower bound. `histories()` returns what the store holds.
"""
import csv
import gzip
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data/eth_histories"
SPEC = ROOT / "data/eth_histories_spec.csv"
STATUS = ROOT / "data/eth_histories_status.csv"
FIELDS = ["address", "block", "tx_index", "ts", "tx_hash", "from", "to", "value_raw"]
INT_FIELDS = ("block", "tx_index", "ts", "value_raw")
# Last block of the histories the published tables were computed on; the store ends there.
END_BLOCK = 25894902
ROW_CAP = 1000


def parts(store=STORE):
    found = sorted(Path(store).glob("part-*.csv.gz"))
    if not found:
        raise FileNotFoundError(f"{store}: no part-*.csv.gz (scripts/fetch_eth_histories.py)")
    return found


def histories(cap=None, store=STORE):
    """Yield (address, rows): rows are dicts in stored order, at most `cap` of them."""
    address, rows = None, []
    for path in parts(store):
        with gzip.open(path, "rt", newline="") as f:
            for r in csv.DictReader(f):
                if r["address"] != address:
                    if rows:
                        yield address, rows
                    address, rows = r["address"], []
                if cap is None or len(rows) < cap:
                    for k in INT_FIELDS:
                        r[k] = int(r[k])
                    rows.append(r)
    if rows:
        yield address, rows


def first_reading(store=STORE):
    """Yield (address, rows) under the first reading's rule (module docstring)."""
    for address, rows in histories(ROW_CAP, store):
        seen, kept = set(), []
        for r in rows:
            k = (r["tx_hash"], r["from"], r["to"], r["value_raw"])
            if k not in seen:
                seen.add(k)
                kept.append(r)
        yield address, kept

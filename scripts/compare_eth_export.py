#!/usr/bin/env python3
"""Compare the first Ethereum history source, a third-party export, with the store fetched
from the provider by scripts/fetch_eth_histories.py.

The export is not part of the release, so this runs only where the authors' copy is present;
its summary ships. Every export row is looked up in the store under the same fetch address
on (block, transaction index, timestamp, transaction hash, sender, recipient, value), as a
multiset. The export carries no log index, and neither does the endpoint both were read from.

Reported per address class (capped: the export holds ROW_CAP rows for the address):
  matched       export rows found in the store
  export_only   export rows the store lacks
  store_only    store rows the export lacks: repeats inside the first ROW_CAP rows of the
                address (rows equal on transaction hash, sender, recipient and value, which
                the export holds once), other rows inside the first ROW_CAP, and rows past it
and whether the first reading the analysis scripts use (eth_histories.first_reading: the
first ROW_CAP store rows of an address, repeats kept once) is the export's row set exactly.

Input : Eth/transfers_202609031459.csv (local only), data/eth_histories/,
        data/eth_histories_status.csv
Output: results/eth_histories_export_comparison.json
Run   : python3 scripts/compare_eth_export.py [--write-spec]
        --write-spec writes data/eth_histories_spec.csv, the export's distinct addresses
"""
import argparse, csv, hashlib, json, sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eth_histories as eh

ROOT = Path(__file__).resolve().parents[1]
EXPORT = ROOT / "Eth/transfers_202609031459.csv"
OUT = ROOT / "results/eth_histories_export_comparison.json"
USDT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
KEY = ("block", "transaction index", "timestamp", "transaction hash", "sender", "recipient",
       "value in base units")
LISTED = 50     # differing addresses written out in full


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_export():
    rows, other, columns = defaultdict(list), 0, None
    with open(EXPORT, newline="") as f:
        reader = csv.DictReader(f)
        columns = reader.fieldnames
        for r in reader:
            if r["contract_address"].lower() != USDT:
                other += 1
                continue
            rows[r["address"].lower()].append(
                (int(r["block_number"]), int(r["transaction_index"]), int(r["ts"]),
                 r["hash"].lower(), r["from_address"].lower(), r["to_address"].lower(),
                 int(r["value"])))
    return rows, other, columns


def store_key(r):
    return (r["block"], r["tx_index"], r["ts"], r["tx_hash"], r["from"], r["to"],
            r["value_raw"])


def compare():
    export, other, columns = read_export()
    with open(eh.STATUS, newline="") as f:
        status = {r["address"]: r for r in csv.DictReader(f)}
    with open(eh.SPEC, newline="") as f:
        spec = [r["address"] for r in csv.DictReader(f)]
    store = {a: [store_key(r) for r in rows] for a, rows in eh.histories()}
    reading = {a: Counter(store_key(r) for r in rows) for a, rows in eh.first_reading()}
    fields = ("addresses", "export_rows", "matched", "export_only",
              "store_only_repeats_within_cap", "store_only_other_within_cap",
              "store_only_past_cap", "store_rows", "store_complete",
              "store_full_first_page", "first_reading_equals_export")
    classes = {name: dict.fromkeys(fields, 0) for name in ("capped", "uncapped")}
    differing, cut_unflagged = [], []
    for a in sorted(set(export) | set(store) | set(spec)):
        e, s = Counter(export.get(a, ())), store.get(a, [])
        first, whole, mine = Counter(s[:eh.ROW_CAP]), Counter(s), reading.get(a, Counter())
        capped = sum(e.values()) >= eh.ROW_CAP
        c = classes["capped" if capped else "uncapped"]
        same = e == mine
        c["addresses"] += 1
        c["export_rows"] += sum(e.values())
        c["matched"] += sum((e & whole).values())
        c["export_only"] += sum((e - whole).values())
        c["store_only_repeats_within_cap"] += sum((first - mine).values())
        c["store_only_other_within_cap"] += sum((mine - e).values())
        c["store_only_past_cap"] += len(s) - sum(first.values())
        c["store_rows"] += len(s)
        c["store_complete"] += int(status.get(a, {}).get("complete") == "1")
        c["store_full_first_page"] += int(len(s) >= eh.ROW_CAP)
        c["first_reading_equals_export"] += int(same)
        if len(s) >= eh.ROW_CAP and not capped:
            cut_unflagged.append({"address": a, "export_rows": sum(e.values()),
                                  "store_rows": len(s)})
        if not same:
            differing.append({"address": a, "export_rows": sum(e.values()),
                              "store_rows": len(s),
                              "export_only": sorted((e - mine).elements()),
                              "first_reading_only": sorted((mine - e).elements())})
    total = {k: sum(c[k] for c in classes.values()) for k in fields}
    blocks = [k[0] for rows in export.values() for k in rows]
    stamps = [k[2] for rows in export.values() for k in rows]
    per_address = [len(rows) for rows in export.values()]
    return {
        "export": {
            "file": EXPORT.name, "sha256": sha256(EXPORT), "bytes": EXPORT.stat().st_size,
            "columns": columns, "usdt_rows": sum(per_address),
            "rows_of_other_tokens": other, "addresses": len(export),
            "first_block": min(blocks), "last_block": max(blocks),
            "first_ts": min(stamps), "last_ts": max(stamps),
            "most_rows_for_one_address": max(per_address),
            "addresses_at_row_cap": sum(1 for n in per_address if n >= eh.ROW_CAP),
            "fetch_addresses_equal_spec": sorted(export) == sorted(spec)},
        "store": {
            "directory": str(eh.STORE.relative_to(ROOT)), "end_block": eh.END_BLOCK,
            "parts": {p.name: sha256(p) for p in eh.parts()},
            "addresses": len(status), "rows": sum(len(s) for s in store.values()),
            "complete_addresses": sum(1 for r in status.values() if r["complete"] == "1"),
            "incomplete_addresses": sorted(a for a, r in status.items()
                                           if r["complete"] != "1")},
        "row_cap": eh.ROW_CAP,
        "compared_on": list(KEY),
        "rule": "multiset comparison per fetch address; capped = the export holds row_cap "
                "rows for the address",
        "by_class": classes, "all": total,
        "export_rows_found_in_store": f"{total['matched']} of {total['export_rows']}",
        "first_reading": {
            "rule": f"first {eh.ROW_CAP} store rows of an address in stored order, rows equal "
                    "on (transaction hash, sender, recipient, value) kept once",
            "addresses_equal_to_export": total["first_reading_equals_export"],
            "addresses": total["addresses"],
            "repeated_rows_kept_once": total["store_only_repeats_within_cap"],
            "differing_addresses": len(differing),
            "differing_listed": differing[:LISTED]},
        "full_first_page_not_at_cap_in_export": {
            "meaning": "the address fills its first page in the store, so the export's "
                       "history of it is cut, but the export holds fewer than row_cap rows "
                       "because repeated rows were kept once; a row count below the cap "
                       "did not show the cut",
            "addresses": len(cut_unflagged), "listed": cut_unflagged},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write-spec", action="store_true",
                    help="only write the export's distinct addresses to the fetch list")
    a = ap.parse_args()
    if not EXPORT.exists():
        print(f"{EXPORT.relative_to(ROOT)} is absent: nothing compared, "
              f"{OUT.relative_to(ROOT)} stays as shipped")
        return 0
    if a.write_spec:
        addresses = sorted(read_export()[0])
        eh.SPEC.write_text("address\n" + "\n".join(addresses) + "\n")
        print(f"{len(addresses)} addresses -> {eh.SPEC.relative_to(ROOT)}")
        return 0
    res = compare()
    OUT.write_text(json.dumps(res, indent=1) + "\n")
    t, c = res["all"], res["first_reading"]
    print(f"export rows found in the store: {res['export_rows_found_in_store']}; "
          f"export only {t['export_only']}; store only: {t['store_only_repeats_within_cap']} "
          f"repeats and {t['store_only_other_within_cap']} other rows inside the cap, "
          f"{t['store_only_past_cap']} past it")
    print(f"first reading equals the export for {c['addresses_equal_to_export']} of "
          f"{c['addresses']} addresses -> {OUT.relative_to(ROOT)}")
    return int(bool(t["export_only"] or c["differing_addresses"]))


if __name__ == "__main__":
    sys.exit(main())

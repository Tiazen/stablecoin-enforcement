"""Ethereum freeze/pause transaction structure across issuers."""
from __future__ import annotations

from collections import Counter

from ..config import RAW, ISSUER_CUTOFF_BLOCK, TABLES
from ..fetch.etherscan import hx
from ..fetch.issuers import FREEZE_EVENTS
from ..io import read_json, write_json

ORDER = ["USDT", "USDC", "EURC", "PYUSD", "USDP", "BUSD", "TUSD", "RLUSD", "PAXG"]


def run() -> dict:
    d = RAW / "issuers"
    rows = []
    for name in ORDER + ["FDUSD"]:
        token, sigs = FREEZE_EVENTS[name]
        all_logs = read_json(d / f"{name}_freeze_logs.json.gz")
        legacy = [lg for lg in all_logs if lg["_event"] not in sigs and hx(lg["blockNumber"]) <= ISSUER_CUTOFF_BLOCK]
        logs = [lg for lg in all_logs if lg["_event"] in sigs and hx(lg["blockNumber"]) <= ISSUER_CUTOFF_BLOCK]
        if name == "TUSD":
            logs = [lg for lg in logs if int(lg["data"][-64:] or "0", 16) == 1]
        per_tx = Counter(lg["transactionHash"].lower() for lg in logs)
        checked = read_json(d / f"{name}_checked_txs.json.gz")
        dest = Counter((t["to"] or "").lower() for t in checked)
        rows.append({
            "deployment": name, "events": len(logs), "transactions": len(per_tx),
            "checked_txs": len(checked), "direct_token_calls": dest.get(token, 0),
            "max_events_per_tx": max(per_tx.values()) if per_tx else 0,
            "checked_destinations": dict(dest.most_common(5)),
            "legacy_event_count": len(legacy),
        })
    out = {"rows": rows}
    write_json(TABLES / "batching.json", out)
    return out


if __name__ == "__main__":
    for r in run()["rows"]:
        print({k: v for k, v in r.items() if k != "checked_destinations"})

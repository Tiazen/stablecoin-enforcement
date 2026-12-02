"""Authority audit: evidence matrix, pinned role reads and gate logs."""
from __future__ import annotations

from ..config import AUTHORITY, TABLES
from ..io import read_json, sha256_file, write_json
from .census import run as census_run

POSITIVE = {"A", "B", "D"}


def gate_label(g: dict) -> str:
    if g["kind"] == "multisign":
        return f'weighted q={g["threshold"]}; {len(g["signers"])} signers'
    return f'{g["threshold"]}/{len(g["signers"])}'


def run() -> dict:
    m = read_json(AUTHORITY / "coalition_matrix.json")
    reads = read_json(AUTHORITY / "role_reads.json")
    logs = read_json(AUTHORITY / "gate_logs.json")
    census = census_run()

    checks = []
    for dep, row in m["deployments"].items():
        rec = row["transfer"].get("recorded_gate")
        if not rec:
            continue
        if dep == "USDT-TRON":
            observed = census["tron"]["final_threshold"]
        else:
            gates = reads.get(dep, {}).get("gates", [])
            observed = gate_label(gates[0]) if gates else None
        checks.append({"deployment": dep, "recorded": rec, "observed": observed, "match": rec == observed})

    cells = [(d, op, row[op]["tier"]) for d, row in m["deployments"].items() for op in m["operations"]]
    one_sig = [d for d, row in m["deployments"].items()
               if row["transfer"]["tier"] in POSITIVE and row["transfer"].get("recorded_gate", "").startswith("1/")]
    summary = {
        "deployments": len(m["deployments"]),
        "cells": len(cells),
        "positive_evidence_cells": sum(1 for *_, t in cells if t in POSITIVE),
        "unbacked_cells": sum(1 for *_, t in cells if t == "U"),
        "negative_searches": sum(1 for *_, t in cells if t == "N"),
        "transfer_supported_paths": sum(1 for d, op, t in cells if op == "transfer" and t in {"A", "B"}),
        "one_signature_transfer_paths": len(one_sig),
        "documentary_redemption_cells": sum(1 for d, op, t in cells if op == "redemption" and t == "D"),
        "withdrawal_backed_cells": sum(1 for d, op, t in cells if op == "withdrawal" and t != "U"),
        "unverified_observations": [(d, op) for d, row in m["deployments"].items()
                                    for op in m["operations"] if row[op].get("unverified")],
    }
    fdusd = next(v for v in logs.values() if "FDUSD" in v["deployments"])
    workflow = {
        "usdt_eth_executions": census["eth"]["wallet"]["executions"],
        "usdt_eth_submission_confirmation_records": census["eth"]["wallet"]["submission_confirmation_records"],
        "fdusd_safe_threshold": next(gate_label(g) for g in reads["FDUSD"]["gates"]),
        "fdusd_safe_executions": sum(fdusd["executions"].values()) - fdusd["executions"].get("ExecutionFailure(bytes32,uint256)", 0),
        "pre_execution_event_types_monitored": len(fdusd["pre_execution"]),
        "gates_without_pre_execution_events": sorted(d for v in logs.values()
                                                     if sum(v["pre_execution"].values()) == 0 for d in v["deployments"]),
    }
    artefact = {
        "matrix": m, "role_reads": reads, "gate_logs": logs,
        "gate_checks": checks, "summary": summary, "workflow": workflow,
        "input_sha256": {p.name: sha256_file(p) for p in sorted(AUTHORITY.glob("*.json"))
                         if p.name != "coalition_audit.json"},
    }
    write_json(AUTHORITY / "coalition_audit.json", artefact)
    out = {"gate_checks": checks, "summary": summary, "workflow": workflow}
    write_json(TABLES / "audit.json", out)
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(run(), indent=2))

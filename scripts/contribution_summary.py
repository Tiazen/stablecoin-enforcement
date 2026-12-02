#!/usr/bin/env python3
"""Bounded, offline evidence for cross-deployment workflows and first-freeze outcomes.

Rebuild transaction destinations from frozen logs/cache and lifecycle cohorts from
ordered raw events. Check both against the shipped analyses. No network calls;
--check compares the generated summary with the shipped file without writing.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path

import pandas as pd

import lifecycle_order
import lifecycle_survival


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results/contribution_summary.json"


def read_json(path):
    return json.loads((ROOT / path).read_text())


def csv_rows(path):
    with (ROOT / path).open(newline="") as source:
        return list(csv.DictReader(source))


# Every censused event name, by what it records. A name missing here stops the build, so a
# deployment whose freeze is logged under an unforeseen name cannot drop out unnoticed.
EVENT_CLASS = {
    "per-address freeze": (
        "AddedBlackList", "Blacklisted", "FreezeAddress", "AddressFrozen", "AccountPaused",
        "BlockedAddressesAdded", "Freeze"),
    "per-address release": (
        "RemovedBlackList", "UnBlacklisted", "UnfreezeAddress", "AddressUnfrozen",
        "AccountUnpaused", "BlockedAddressesRemoved", "Unfreeze"),
    "balance destruction": ("DestroyedBlackFunds", "FrozenAddressWiped"),
    "global pause": ("Pause", "Unpause", "Paused", "Unpaused"),
    "role or list pointer change": (
        "BlacklisterChanged", "PauserChanged", "BlocklistSet", "SanctionsListSet",
        "SanctionedAddressListUpdate"),
    "controller operation": (
        "AllMintsPaused", "FastPauseSet", "MintPaused", "RequestReclaimContract",
        "CalledReclaimToken"),
}
# Functions the freeze vocabulary matches that act on the whole token or on stray tokens.
NOT_PER_ADDRESS = {"pause", "unpause", "reclaimToken"}


def freeze_population(survey, aux, shapes, pinned_block):
    """Which surveyed Ethereum deployments have a freeze row, decided from the whole census."""
    kind = {name: label for label, names in EVENT_CLASS.items() for name in names}
    emitters = {row["freeze_contract_record"]: row["deployment"] for row in shapes}
    used, other = {}, {label: {} for label in EVENT_CLASS}
    for key, record in {**aux, **survey}.items():
        for event in record["freeze_events"]:
            label = kind[event["name"]]
            if label == "per-address freeze":
                used[key] = used.get(key, 0) + event["count"]
            elif event["count"]:
                other[label][f"{key}.{event['name']}"] = event["count"]
    assert {key for key, logs in used.items() if logs} == set(emitters), used
    without, kinds, unused = {}, {}, {}
    for key, record in survey.items():
        if key in emitters.values():
            continue
        events = [event for event in record["freeze_events"]
                  if kind[event["name"]] == "per-address freeze"]
        if not events:
            # The vocabulary scan may find functions here, but none that freezes one address.
            assert {f["name"] for f in record["freeze_functions"]} <= NOT_PER_ADDRESS, key
            kinds[key] = "no_per_address_freeze_found"
            without[key] = ("the vocabulary scan of the deployed source finds no per-address "
                            "freeze function and no per-address freeze event")
            continue
        (event,) = events
        where = "; ".join(f"{e['function']} at {e['file']}:{e['line']}"
                          for e in event["emitted_by"])
        kinds[key] = ("emitted_event_without_a_log" if where
                      else "declared_event_never_emitted")
        # Zero logs show non-use only if the deployed function logs the event.
        without[key] = (
            f"the deployed source emits {event['name']} in {where}; {event['count']} such logs "
            f"up to block {event['logs_to_block']}, so no freeze through that function is "
            "recorded up to that block" if where else
            f"{event['name']} is declared but no function of the deployed source emits it, so "
            "its absence from the logs cannot show whether the primitive was used")
        unused[key] = {"event": event["name"], "signature": event["signature"],
                       "emitted_by": event["emitted_by"], "logs": event["count"],
                       "logs_to_block": event["logs_to_block"],
                       "implementation": record["implementation_used"],
                       "not_covered": "a freeze under an earlier implementation of the proxy "
                       "that logged a different event or none"}
    (census_block,) = {row["event_census_to_block"] for row in shapes}
    assert census_block <= pinned_block
    return {
        "rule": "A surveyed Ethereum deployment has a row when the event by which its "
        "per-address freeze primitive marks an address has at least one log up to the census "
        "block. The event is logged by the token or, where the token delegates its list, by "
        "the registry it consults. An event that carries an array "
        "counts one freeze per address in it. Releases, balance destructions, global pauses, "
        "role or list-pointer changes and entries on a third-party sanctions list are not "
        "per-address freezes by the issuer and are not counted.",
        "census_block": census_block,
        "census_block_rule": "every freeze census is one log query from block 0 to this "
        "block, the same block for all deployments; events between it and the pinned read "
        "block are counted and not added",
        "pinned_block": pinned_block,
        "later_events_to_pinned_block": {row["deployment"]: row["later_events_to_pinned_block"]
                                         for row in shapes},
        "freeze_event_without_a_log": unused,
        "surveyed_ethereum_deployments": len(survey),
        "deployments_with_a_freeze": sorted(emitters.values()),
        "deployments_without_a_freeze": dict(sorted(without.items())),
        "deployments_without_a_freeze_kind": dict(sorted(kinds.items())),
        "freeze_events": sum(row["freeze_events"] for row in shapes),
        "freeze_transactions": sum(row["freeze_transactions"] for row in shapes),
        "censused_events_not_counted": {label: dict(sorted(found.items()))
                                        for label, found in other.items() if found},
        "pointer_events_without_a_log": sorted(
            f"{key}.{event['name']}" for key, record in survey.items()
            for event in record["freeze_events"]
            if kind[event["name"]] == "role or list pointer change" and not event["count"]),
    }


def independent_first_exits(events, snapshot):
    """Sequential event replay, independent of the cohort builder's dataframe joins."""
    entry, exits = {}, {}
    for event in events.itertuples():
        address = event.address
        if event.event == "add" and address not in entry:
            entry[address] = int(event.ts)
        elif address in entry and address not in exits and event.event in ("rem", "des"):
            exits[address] = (int(event.ts), 1 if event.event == "rem" else 2)
    return {
        address: ((exits.get(address, (snapshot, 0))[0] - timestamp) / 86400,
                  exits.get(address, (snapshot, 0))[1])
        for address, timestamp in entry.items()
    }


def build():
    inputs = {
        "results/cross_issuer_survey.json", "results/cross_issuer_aux.json",
        "results/cross_issuer_windows.json", "data/tx_cache.json",
        "results/authority_pinned_reads.json",
        "data/eth_added.csv", "data/eth_removed.csv", "data/eth_destroyed.csv",
        "data/tron_blacklist_events.csv", "data/tron_blacklist_tx_index.csv",
        "results/lifecycle_survival.json",
        "scripts/lifecycle_order.py", "scripts/lifecycle_survival.py",
        "scripts/survey_issuers.py", "scripts/contribution_summary.py",
    }
    survey = {row["key"]: row for row in read_json("results/cross_issuer_survey.json")}
    aux = {row["key"]: row for row in read_json("results/cross_issuer_aux.json")}
    windows = read_json("results/cross_issuer_windows.json")
    cache = read_json("data/tx_cache.json")
    shapes = []
    for expected in windows["freeze_transaction_shape"]:
        key, emitter = expected["key"], {**aux, **survey}[expected["emitter"]]
        path = f"results/logs/{emitter['key']}_{expected['event']}.csv"
        inputs.add(path)
        logs = csv_rows(path)
        census = next(event for event in emitter["freeze_events"]
                      if event["name"] == expected["event"])
        # An array event freezes as many addresses as its array holds.
        batched = census["signature"].endswith("(address[])")
        hashes = sorted({row["tx_hash"] for row in logs})
        destinations = Counter(cache[tx]["to"].lower() for tx in hashes)
        senders = Counter(cache[tx]["from"].lower() for tx in hashes)
        per_transaction = Counter()
        for row in logs:
            per_transaction[row["tx_hash"]] += int(row["data"][66:130], 16) if batched else 1
        when = {row["tx_hash"]: int(row["ts"]) for row in logs}
        periods = {}
        for tx in hashes:
            span = periods.setdefault(cache[tx]["to"].lower(), [when[tx], when[tx]])
            span[:] = min(span[0], when[tx]), max(span[1], when[tx])
        periods = {to: {"first_ts": first, "last_ts": last}
                   for to, (first, last) in sorted(periods.items())}
        assert periods == expected["call_target_periods"], key
        assert len(logs) == expected["logs"] == census["count"], key
        assert sum(per_transaction.values()) == expected["events"], key
        assert len(hashes) == expected["transactions"] == expected["checked_transactions"], key
        assert destinations == expected["call_targets"], key
        assert senders == expected["senders"], key
        assert max(per_transaction.values()) == expected["targets_per_transaction_max"], key
        # "Direct" is a call to the contract that holds the primitive: the token or its registry.
        contract = emitter["token"].lower()
        shapes.append({
            "deployment": key, "freeze_events": sum(per_transaction.values()),
            "freeze_transactions": len(hashes), "checked_transactions": len(hashes),
            "direct_token_calls": destinations[contract],
            "other_destination_calls": len(hashes) - destinations[contract],
            "call_destinations": dict(sorted(destinations.items())),
            "call_destination_periods": periods,
            "maximum_events_per_transaction": max(per_transaction.values()),
            "event_census_to_block": census["logs_to_block"],
            "later_events_to_pinned_block": census["later_events_to_pinned_block"],
            "source": path,
            "freeze_event": expected["event"], "freeze_logs": len(logs),
            "freeze_contract": contract, "freeze_contract_record": emitter["key"],
            "freeze_contract_is_token": contract == survey[key]["token"].lower(),
        })
    population = freeze_population(survey, aux, shapes, windows["measured_at_block"])

    gate_rows = []
    for gate in windows["gates"]:
        pre = gate["pre_execution_events"]
        executed = gate["execution_events"]
        assert all(item["complete"] for item in (*pre.values(), *executed.values()))
        assert sum(item["count"] for item in pre.values()) == gate["total_pre_execution_records"]
        assert sum(item["count"] for item in executed.values()) == gate["total_executions"]
        gate_rows.append({
            "deployment_label": gate["issuer"], "address": gate["address"],
            "pre_execution_topic_counts": {name: item["count"] for name, item in pre.items()},
            "execution_topic_counts": {name: item["count"] for name, item in executed.items()},
            "pre_execution_records": gate["total_pre_execution_records"],
            "executions": gate["total_executions"],
        })

    events_by_chain = {"Ethereum": lifecycle_order.load_eth(ROOT),
                       "Tron": lifecycle_order.load_tron(ROOT)}
    shipped = {row["chain"]: row for row in read_json("results/lifecycle_survival.json")}
    lifecycle = []
    for chain, events in events_by_chain.items():
        # Each chain is censored at its own verified snapshot block, not a shared timestamp.
        expected, cutoff = shipped[chain], shipped[chain]["snapshot_verification"]
        snapshot = expected["snapshot"]
        assert snapshot == cutoff["timestamp"] and expected["snapshot_block"] == cutoff["block"]
        assert cutoff["files_complete_through_block"] and int(events.ts.max()) <= snapshot, chain
        assert not lifecycle_order.unresolved_ties(events), chain
        cohort = lifecycle_order.spells(events, snapshot)
        independent = independent_first_exits(events, snapshot)
        assert len(cohort) == len(independent), chain
        for row in cohort.itertuples():
            time, code = independent[row.address]
            assert row.code == code and math.isclose(row.time, time, abs_tol=1e-12), chain
        path = f"results/lifecycle_cohort_{chain.lower()}.csv"
        inputs.add(path)
        pd.testing.assert_frame_equal(cohort, pd.read_csv(ROOT / path)[list(cohort.columns)],
                                      check_exact=False, rtol=1e-12, atol=1e-12)
        counts = {"addresses": len(cohort), "released_first": int((cohort.code == 1).sum()),
                  "destroyed_first": int((cohort.code == 2).sum()),
                  "censored": int((cohort.code == 0).sum())}
        assert list(counts.values()) == [expected[name] for name in (
            "n_addresses", "n_released", "n_destroyed", "n_censored")], chain
        horizons = {}
        for days in (30, 365):
            horizon = {"at_risk_immediately_before": int((cohort.time >= days).sum()),
                       "censored_before": int(((cohort.code == 0) & (cohort.time < days)).sum())}
            for label, target in (("release", 1), ("destruction", 2)):
                times, cif = lifecycle_survival.aalen_johansen(cohort.time, cohort.code, target)
                value = lifecycle_survival.at(times, cif, days)
                assert math.isclose(value, expected[label]["cif_by_horizon"][str(days)],
                                    abs_tol=1e-12), (chain, label, days)
                horizon[f"{label}_cumulative_incidence"] = value
                horizon[f"observed_{label}_events_by_horizon"] = int(
                    ((cohort.code == target) & (cohort.time <= days)).sum())
            horizons[str(days)] = horizon
        lifecycle.append({
            "chain": chain, "event_counts": {key: int(value) for key, value in
                                               events.event.value_counts().items()},
            **counts, "censored_fraction": counts["censored"] / counts["addresses"],
            "day_zero_first_exits": int(((cohort.time == 0) & (cohort.code != 0)).sum()),
            "completed_first_release_median_days": float(cohort.loc[cohort.code == 1, "time"].median()),
            "completed_first_destruction_median_days": float(cohort.loc[cohort.code == 2, "time"].median()),
            "horizons_days": horizons,
            "last_recorded_lifecycle_timestamp": int(events.ts.max()),
            "snapshot_block": cutoff["block"], "snapshot_block_hash": cutoff["block_hash"],
            "snapshot_timestamp": snapshot, "snapshot_utc": cutoff["utc"],
            "snapshot_rule": cutoff["rule"],
        })

    tether = survey["USDT"]
    owner = tether["role_views"]["owner()"]
    wallet = tether["holders"][owner]
    token_function = next(row for row in tether["freeze_functions"] if row["name"] == "addBlackList")
    minting = aux["USDe-minting"]
    gatekeepers = minting["accesscontrol_roles"]["GATEKEEPER_ROLE (by keccak of name)"]
    redeem = next(row for row in minting["settlement_functions"]
                  if row["name"] == "redeem" and "body" in row)
    disable = next(row for row in minting["settlement_functions"] if row["name"] == "disableMintRedeem")
    assert gatekeepers["count"] == len(gatekeepers["members"]) == 4
    assert gatekeepers["logs_complete"]
    assert all(minting["holders"][address]["kind"] == "EOA" for address in gatekeepers["members"])
    assert "usde.burnFrom" in redeem["body"] and "_transferToBeneficiary" in redeem["body"]
    assert "globalConfig.globalMaxRedeemPerBlock = 0" in disable["body"]
    pinned = read_json("results/authority_pinned_reads.json")["ethereum"]
    stamp = tether["state_read"]
    assert pinned["agreement"]["disagreements"] == 0
    assert pinned["block"]["number"] == windows["measured_at_block"] == stamp["block"]
    assert all(node["state_read"]["block"] == stamp["block"]
               for node in (wallet, aux["USDT-multisig"], minting, *minting["holders"].values()))
    return {
        "generated_by": "scripts/contribution_summary.py",
        "inputs_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                          for path in sorted(inputs)},
        "workflow": {
            "ethereum_gate_log_cutoff_block": windows["measured_at_block"],
            "scope": "Purposive deployments share issuers and infrastructure. Gate counts "
            "cover all recorded gate operations up to the cutoff block, not just freezes; "
            "the log pages behind them are cached and replay offline. Zero monitored "
            "pre-execution topics does not establish zero off-chain or mempool notice.",
            "transaction_coverage_rule": "The destination of every distinct freeze "
            "transaction is read; none is sampled. A destination is the `to` address of the "
            "outer transaction, so a freeze reached through a nested call is attributed to "
            "the outermost contract called.",
            "freeze_population": population,
            "transaction_shapes": shapes, "gates": gate_rows,
        },
        "lifecycle": {
            "cutoff_rule": "Each chain is censored at its own snapshot block, recorded per "
            "chain below and verified against the chain in results/lifecycle_survival.json "
            "(snapshot_verification). The two cutoffs are not a shared timestamp.",
            "estimand": "First removal or balance-destruction event after the first observed "
            "freeze of each address. These are terminal outcomes of the first-event analysis, "
            "not necessarily permanent address states; later freezes or removals can occur.",
            "scope": "Administrative right censoring retained. Cumulative incidence is "
            "an Aalen-Johansen point estimate requiring independent censoring for population "
            "interpretation; calendar-cohort differences may violate that assumption. "
            "Completed-event medians condition on observed exits. Confidence intervals for "
            "these incidences are in results/lifecycle_survival.json (cif_ci, per outcome "
            "and horizon) and are not restated here. No legal disposition or eventual "
            "recovery claim is made.",
            "chains": lifecycle,
        },
        "deployment_examples": {
            "snapshot_scope": "Role, storage and code probes were read at one Ethereum "
            f"block, {stamp['block']} ({stamp['block_utc']}), which is also the gate-log "
            "cutoff. Each value was returned identically by two archive endpoints; "
            "per-read records are in results/authority_pinned_reads.json.",
            "state_read": stamp,
            "USDT_ETH": {
                "token": tether["token"], "only_owner_declaration": token_function,
                "owner": owner, "required": wallet["probes"]["required()"],
                "owner_keys": wallet["probes"]["getOwners()"],
                "wallet_interface": aux["USDT-multisig"]["governance_functions"],
                "wallet_state_declarations": aux["USDT-multisig"]["state_declarations"],
                "claim_scope": "Recorded three-key authorization route through the owner "
                "wallet; not an exhaustive minimal blocking family, a historical constant "
                "quorum, or a count of organizations. Transfer and wallet execution bodies "
                "are not captured by these source extracts.",
            },
            "USDe_redemption": {
                "token": survey["USDe"]["token"], "minting_contract": minting["token"],
                "redeem": redeem, "disable_mint_redeem": disable,
                "gatekeeper_role": gatekeepers,
                "claim_scope": "Each of four recorded EOA role members can invoke the "
                "captured cap-zeroing function. The captured redeem function names the "
                "global-cap guard and calls burnFrom then collateral transfer. The guard's "
                "body is not archived; this is a supported recorded control route, not a "
                "complete proof over every possible redemption or transfer path.",
            },
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    summary = build()
    if args.check:
        if read_json(str(OUT.relative_to(ROOT))) != summary:
            raise SystemExit("contribution summary differs from its frozen inputs")
        print("contribution summary matches raw-event rebuilds and frozen observations")
    else:
        OUT.write_text(json.dumps(summary, indent=2) + "\n")
        print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

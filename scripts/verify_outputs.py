#!/usr/bin/env python3
"""Assert that a pipeline run reproduces pinned values of two result files.

The expectations are pinned here so that a reader running scripts/run_all.sh --offline
gets a pass/fail answer instead of comparing figures by eye. They exist to catch silent
regressions in the two mistakes that have already happened once each in this project:

  * deriving a window from a timestamp column that is not a submission time;
  * mispairing the transfer deduplication key with the grouping key, which either
    double-counts freeze-target-to-freeze-target transfers or deletes them.

Both show up here as a changed number, not as an exception.

Reads results/outputs.json (descriptive windows, activity gradient, lifecycle counts) and
results/exact_outflows.json (in-window outflows from complete Transfer logs).
Run: python3 scripts/verify_outputs.py
Exit status 0 if every expectation holds, 1 otherwise.
"""
import json
import sys

# (json path, expected value, tolerance)
EXPECTED = [
    # --- enforcement windows, first-party Submission -> Execution pairing
    # The five Ethereum window pins below moved when the pairing was rebuilt from
    # data/eth_multisig_events.csv: derive_eth_windows.py's own paginator had dropped 16
    # Submission and 8 Execution logs at page boundaries, costing seven freezes. Every
    # previously paired row is unchanged in value; the movement is the seven additions.
    ("windows.eth.n", 3109, 0),                    # was 3102
    ("windows.eth.median_s", 14184, 0),            # was 14106
    ("windows.eth.median_h", 3.94, 0.005),         # was 3.92
    ("windows.eth.p90_h", 357.9, 0.05),            # was 337.1
    ("windows.eth.share_under_60s", 3.9, 0.05),
    ("windows.eth.share_over_24h", 21.7, 0.05),    # was 21.5
    ("windows.eth.same_block_pct", 3.8, 0.05),
    ("windows.tron.n", 8273, 0),
    ("windows.tron.median_s", 4878, 0),
    ("windows.tron.median_h", 1.35, 0.005),
    ("windows.tron.p90_h", 36.1, 0.05),
    ("windows.tron.share_under_60s", 1.8, 0.05),
    ("windows.tron.share_over_24h", 14.3, 0.05),

    # --- Tron drain, window-bounded outflow over first-party window bounds. In-window
    #     movers, amount and transfer count are pinned in EXACT_OUTFLOWS below.
    ("drain_detail.tron.freezes", 8273, 0),
    ("drain_detail.tron.movers_pre24h", 2164, 0),
    ("drain_detail.tron.usd_pre24h_m", 1250.1, 0.05),
    ("drain_detail.tron.pre_active", 2863, 0),

    # --- Ethereum drain on the third-party export; in-window values are in EXACT_OUTFLOWS.
    ("drain_detail.eth.freezes", 3109, 0),   # was 3102: the seven page-boundary freezes
    ("drain_detail.eth.covered", 2546, 0),   # was 2540: six of the seven have export coverage
    ("drain_detail.eth.covered_pct", 81.9, 0.05),
    ("drain_detail.eth.movers_pre24h", 344, 0),
    ("drain_detail.eth.usd_pre24h_m", 136.9, 0.05),
    ("drain_detail.eth.balance_at_submission_m", 1544.8, 0.05),

    # --- freeze lifecycle
    ("lifecycle.eth_added_events", 3109, 0),
    ("lifecycle.eth_unique_banned", 3099, 0),
    ("lifecycle.eth_rebanned_addresses", 10, 0),
    ("lifecycle.eth_burn_events", 1276, 0),
    ("lifecycle.eth_burn_usd_m", 854.1, 0.05),
    ("lifecycle.eth_burn_addrs", 1179, 0),
    ("lifecycle.eth_burned_share_pct", 38.0, 0.05),
    ("lifecycle.eth_burn_median_days", 43.9, 0.05),
    ("lifecycle.eth_releases", 347, 0),
    ("lifecycle.eth_release_median_days", 381, 0.5),
    ("lifecycle.eth_releases_matched", 346, 0),
    ("lifecycle.eth_release_p10_days", 16.9, 0.05),
    ("lifecycle.eth_release_p90_days", 576, 0.5),
    ("lifecycle.eth_release_max_days", 1428, 0.5),
    ("lifecycle.eth_burn_median_usd", 34971.0, 0.5),
    ("lifecycle.eth_burn_max_usd_m", 87.5, 0.05),
    ("lifecycle.eth_burn_within_30d_pct", 45.1, 0.05),
    ("lifecycle.eth_burn_beyond_1y_pct", 18.4, 0.05),
    ("lifecycle.eth_burn_max_days", 2764, 0.5),
    ("lifecycle.eth_burn_usd_m_by_year.2024", 81.6, 0.05),
    ("lifecycle.eth_burn_usd_m_by_year.2025", 430.8, 0.05),
    ("lifecycle.eth_releases_by_year.2025", 173, 0),
    ("lifecycle.tron_burn_events", 1174, 0),
    ("lifecycle.tron_burn_usd_m", 585.3, 0.05),
    ("lifecycle.tron_releases", 966, 0),

    # --- multisig-level Tron series (all proposal types) and published cross-checks
    ("tron_multisig_all_proposals.executions", 10631, 0),
    ("tron_multisig_all_proposals.median_h", 1.81, 0.005),
    ("tron_multisig_all_proposals.share_over_24h", 15.7, 0.05),
    ("crosschecks.paired_freezes_total", 11382, 0),   # was 11375: +7 Ethereum freezes
    ("crosschecks.freezes_2025_both_chains", 4166, 0),

    # --- per-year medians behind the right panel of fig-windows
    ("by_year.tron_median_h.2026", 0.19, 0.005),
    ("by_year.tron_n.2026", 2940, 0),
    ("by_year.eth_median_h.2026", 0.55, 0.005),
    ("by_year.eth_n.2018", 8, 0),
]

# Read from results/exact_outflows.json. Each line replaces a pin on a lower-bound figure built
# from row-capped histories; the earlier values are in its reconciliation.<chain>.published.
EXACT_OUTFLOWS = [
    ("chains.eth.freezes", 3109, 0),
    ("chains.eth.movers", 122, 0),                          # was 99 on the covered subset
    ("chains.eth.gross_outflow_usdt", 89067851.79, 0.005),  # was 50.8 M on the covered subset
    ("chains.tron.freezes", 8273, 0),
    ("chains.tron.movers", 504, 0),                         # was 502
    ("chains.tron.gross_outflow_usdt", 169274602.89, 0.005),  # was 169.3 M (169,263,581.46)
    ("chains.tron.transfers", 7581, 0),                     # was 7641 rows, timestamp rule
    ("chains.tron.zero_value_transfers", 80, 0),
    # The earlier figures must still follow from the per-freeze tables they are reconciled with.
    ("reconciliation.eth.published_claim.reproduced_from_per_freeze_tables", True, 0),
    ("reconciliation.tron.published_claim.reproduced_from_per_freeze_tables", True, 0),
]

# Activity-conditioned drain gradient, pre-submission predicate, strict bucket boundaries.
# bucket -> (freezes, pre_active, drained_pct, per_100_active_h)
GRADIENT = {
    "<1min":   (149, 81, 0.0, 0.00),
    "1min-1h": (3638, 1376, 6.1, 22.08),
    "1-24h":   (3302, 1344, 22.0, 4.35),
    "1-7d":    (970, 62, 45.2, 0.97),
    ">7d":     (214, 0, None, None),
}

# PROVENANCE GATE. Every quantity the manuscript states must resolve to a pipeline
# artefact, or be declared here with an explicit disposition. A manuscript number that is
# neither is how a value no script can reproduce gets printed.
#
# disposition -> meaning
#   "regenerate" : must be emitted by the pipeline; the JSON path is checked and its
#                  absence FAILS the run.
#   "external"   : a third party's published figure, cited, not ours to reproduce.
#   "withdraw"   : has no artefact and cannot get one; must be deleted from the manuscript.
#   "unresolved" : nobody has decided. FAILS, deliberately.
PROVENANCE = [
    ("Arbitrum's 37 bans are too few to analyse", "withdraw", None),
    ("1,511 rows where ts == max(confirmation) span multiple blocks", "withdraw", None),
    ("annual burn value 2024 and 2025", "regenerate", "lifecycle.eth_burn_usd_m_by_year"),
    ("releases by year, 2025 and 2026", "regenerate", "lifecycle.eth_releases_by_year"),
    ("2025 listing count against BlockSec's published total", "regenerate", "crosschecks.freezes_2025_both_chains"),
    ("per-year median windows behind the figure's right panel", "regenerate", "by_year.tron_median_h"),
    ("multisig-level Tron median and over-24h share", "regenerate", "tron_multisig_all_proposals.median_h"),
    ("Ethereum balance at submission", "regenerate", "drain_detail.eth.balance_at_submission_m"),
    ("Ethereum transfer coverage share", "regenerate", "drain_detail.eth.covered_pct"),
    ("exposure-normalised drain rate per bucket", "regenerate", "gradient"),
    ("AMLBot and Circle frozen-value totals", "external", None),
    ("BitOK and BlockSec published window medians", "external", None),
    ("Wu et al. pre-execution drain shares", "external", None),
    ("government bitcoin holdings", "external", None),
]


def dig(doc, path):
    node = doc
    for part in path.split("."):
        if node is None:
            return None
        node = node.get(part) if isinstance(node, dict) else None
    return node


def close(got, want, tol):
    if want is None:
        return got is None
    if got is None:
        return False
    return abs(float(got) - float(want)) <= tol


def main():
    docs = {}
    for name in ("results/outputs.json", "results/exact_outflows.json"):
        try:
            with open(name) as f:
                docs[name] = json.load(f)
        except FileNotFoundError:
            print(f"FAIL {name} absent — run scripts/run_all.sh --offline first")
            return 1
    doc = docs["results/outputs.json"]

    bad = []
    for path, want, tol in EXPECTED:
        got = dig(doc, path)
        if not close(got, want, tol):
            bad.append((path, want, got))
    for path, want, tol in EXACT_OUTFLOWS:
        got = dig(docs["results/exact_outflows.json"], path)
        if not close(got, want, tol):
            bad.append((f"exact_outflows.json {path}", want, got))

    rows = {r["bucket"]: r for r in (doc.get("gradient") or [])}
    for bucket, (freezes, pre_active, drained, hazard) in GRADIENT.items():
        row = rows.get(bucket)
        if row is None:
            bad.append((f"gradient[{bucket}]", "present", "absent"))
            continue
        for field, want, tol in (("freezes", freezes, 0), ("pre_active", pre_active, 0),
                                 ("drained_pct", drained, 0.05),
                                 ("per_100_active_h", hazard, 0.05)):
            got = row.get(field)
            if not close(got, want, tol):
                bad.append((f"gradient[{bucket}].{field}", want, got))

    unbacked = []
    for claim, disposition, path in PROVENANCE:
        if disposition == "regenerate":
            if dig(doc, path) is None:
                unbacked.append(f'"{claim}" claims a pipeline source at {path}, which is absent')
        elif disposition == "unresolved":
            unbacked.append(f'"{claim}" has no decided disposition')
        elif disposition not in ("external", "withdraw"):
            unbacked.append(f'"{claim}" carries an unknown disposition {disposition!r}')

    checked = len(EXPECTED) + 4 * len(GRADIENT) + len(PROVENANCE)
    if bad or unbacked:
        print(f"FAIL {len(bad) + len(unbacked)} of {checked} checks")
        for path, want, got in bad:
            print(f"  value  {path}: expected {want}, got {got}")
        for msg in unbacked:
            print(f"  source {msg}")
        return 1
    withdraw = [c for c, d, _ in PROVENANCE if d == "withdraw"]
    print(f"PASS all {checked} checks: {len(EXPECTED) + 4 * len(GRADIENT)} values reproduce, "
          f"{len(PROVENANCE)} manuscript quantities have a declared source")
    if withdraw:
        print("     manuscript claims with no obtainable artefact, marked for withdrawal:")
        for c in withdraw:
            print(f"       - {c}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

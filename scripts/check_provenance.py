#!/usr/bin/env python3
"""Upstream-digest guard: prove a derived artefact is not STALE against its inputs.

What this adds over `results/MANIFEST.md`. The manifest pins a sha256 per artefact, so it
proves the internal consistency of one artefact's own bytes: the file has not been edited or
torn since it was pinned. It says nothing about whether the file is still the correct output
of the inputs it was built from, because the pin and the artefact move together. An artefact
regenerated from changed inputs gets a new pin and audits clean; an artefact NOT regenerated
after its inputs changed keeps its old pin and also audits clean. That second case is the
dangerous one, and it has already happened here: `results/eth_windows_derived.csv` was
corrected from 3,102 to 3,109 rows, while `results/cross_issuer_windows.json` still carries
the series derived from the old file (n=3,102, median 14,106 s). Both files pass every
provenance check the repository had, while asserting different values for one quantity.

This script records, per derived artefact, the digest each of its upstreams had AT THE
MOMENT THE ARTEFACT WAS GENERATED. A later run compares the upstreams' current digests
against that record, so a changed input surfaces as a named failure instead of as two
artefacts quietly disagreeing.

What it does NOT show.

  * It detects a CHANGED UPSTREAM, not a WRONG GENERATOR. An artefact built by faulty code
    from unchanged inputs passes here. Generator code is tracked only where explicitly
    listed as an upstream; changing an unlisted dependency remains outside the guard.
  * It cannot tell a semantically irrelevant input change from a relevant one. A rewritten
    comment line, a re-sorted column, or a byte appended to an unused field all read as
    STALE. Every failure needs a human to decide whether regeneration changes any number.
  * It is baseline-relative, so it cannot see staleness that PREDATES adoption. `--update`
    records whatever the tree currently holds as consistent — including, when the guard was
    first adopted, the `cross_issuer_windows.json` case described above. The guard prevents
    the next drift; it does not retroactively detect the last one.
  * Absence of an artefact from `results/provenance.json` is reported UNRECORDED and does
    not fail, so the guard can be adopted one artefact at a time. Unrecorded means
    unchecked, not clean.

Usage
  python3 scripts/check_provenance.py --update   record current digests for every artefact
  python3 scripts/check_provenance.py           verify; exit 1 on STALE or on an artefact
                                                regenerated without re-recording
"""
from __future__ import annotations

import datetime as dt
import functools
import glob
import hashlib
import json
import os
import sys

RECORD = "results/provenance.json"
TRUNC = 16  # match results/MANIFEST.md, which truncates sha256 to 16 hex characters

# make_paper_assets.py --check rejects any latex/table-*.tex it does not write, so the glob
# is exactly its table output and cannot keep naming a table that was removed.
PAPER_ASSETS = (["latex/generated-results.tex", "latex/figures/rolling-scores.tex",
                 "latex/supp-model-specification.tex"]   # generated text, not a table
                + sorted(glob.glob("latex/table-*.tex")))

# (generator, artefacts it writes, upstreams it reads). Every edge below was read out of the
# generator's source, not inferred from file names. A directory upstream stands for every
# file under it: one digest over the sorted relative paths and their contents.
EDGES = [
    # scripts/derive_eth_windows.py: CENSUS = data/eth_multisig_events.csv, plus the
    # AddedBlackList stream it pairs each Execution against.
    ("scripts/derive_eth_windows.py",
     ["results/eth_windows_derived.csv"],
     ["data/eth_multisig_events.csv", "data/eth_added.csv"]),

    # scripts/survey_issuers.py, the four --offline modes: every request is answered from
    # the raw-response cache; --windows also summarises both paired-window tables, --tron
    # anchors on the last event of the Tron ledger, replays the wallet's events and
    # confirmations and writes out the verified Tron source held in the cache, and the
    # comparison block reads the earlier head-state capture.
    ("scripts/survey_issuers.py --offline, then --aux, --windows and --tron",
     ["results/cross_issuer_survey.json", "results/cross_issuer_aux.json",
      "results/cross_issuer_windows.json", "results/cross_issuer_tron.json",
      "results/authority_pinned_reads.json", "results/logs", "data/authority/tron_source"],
     ["scripts/survey_issuers.py", "data/authority/pinned", "data/authority/unpinned_capture",
      "data/tx_cache.json", "data/tron_blacklist_events.csv",
      "data/tron_multisig_events.csv", "data/tron_multisig_confirmations.csv",
      "results/eth_windows_derived.csv", "data/tron_freeze_windows_input.csv"]),

    # scripts/coalition_audit.py: SURVEY, AUXF, WINDOWS, TRON, REPORT, PINNED, the excerpts
    # of record in TERMS, the bibliography bib_ok() looks keys up in, and the Tron source
    # files tron_source_closed() hashes. The full terms texts are no upstream: they do not
    # ship, and the audit writes the same file without them.
    ("scripts/coalition_audit.py",
     ["results/coalition_audit.json"],
     ["scripts/coalition_audit.py", "results/cross_issuer_survey.json",
      "results/cross_issuer_aux.json", "results/cross_issuer_windows.json",
      "results/cross_issuer_tron.json", "results/cross_issuer.md",
      "results/authority_pinned_reads.json", "data/authority/tron_source",
      "data/terms/snapshots.json", "latex/references.bib"]),

    # scripts/lifecycle_survival.py: events come in through scripts/lifecycle_order.py's
    # load_eth()/load_tron(); the snapshot blocks are verified against the cached chain
    # responses, and the size strata read the balances at the freeze.
    ("scripts/lifecycle_survival.py",
     ["results/lifecycle_survival.json", "results/lifecycle_survival.md",
      "results/lifecycle_by_cohort.json",
      "results/lifecycle_cohort_ethereum.csv", "results/lifecycle_cohort_tron.csv"],
     ["scripts/lifecycle_survival.py", "scripts/lifecycle_order.py",
      "data/eth_added.csv", "data/eth_removed.csv", "data/eth_destroyed.csv",
      "data/tron_blacklist_events.csv", "data/tron_blacklist_tx_index.csv",
      "data/lifecycle_snapshot",
      "data/eth_balance_at_freeze.csv", "data/tron_balance_at_freeze.csv",
      "results/balance_at_freeze.json",
      "results/drain_classified_eth.csv", "results/drain_classified_tron.csv"]),

    # scripts/make_outputs.py: windows(), gradient(), lifecycle(), the all-proposal Tron
    # series, and the drain_summary.json merged in verbatim as outputs.json["drain_detail"].
    ("scripts/make_outputs.py",
     ["results/outputs.json", "results/table_windows.csv", "results/table_gradient.csv",
      "results/table_lifecycle.csv", "results/table_lifecycle_by_year.csv",
      "results/eth_burn_latency.csv", "results/eth_unban_latency.csv"],
     ["results/eth_windows_derived.csv", "data/tron_freeze_windows_input.csv",
      "results/drain_tron_final.csv", "data/eth_added.csv", "data/eth_removed.csv",
      "data/eth_destroyed.csv", "data/tron_blacklist_events.csv",
      "results/tron_windows_derived.csv", "results/drain_summary.json"]),

    # scripts/analyse_coverage_gap.py: main() reads the gap table and the transfer history.
    ("scripts/analyse_coverage_gap.py",
     ["results/eth_coverage_gap_recovered.csv", "results/eth_coverage_gap_recovered.json"],
     ["results/eth_coverage_gap.csv", "data/eth_coverage_gap_history.ndjson",
      "data/eth_coverage_gap_status.csv", "results/drain_classified_eth.csv"]),

    # scripts/exact_outflows.py: STATUS, LOGS and PAIRED, the TronScan copy of the Tron
    # logs, then the published per-freeze tables and the three earlier transfer sources it
    # reconciles against; eth_histories.py holds the rule the first of them is read under.
    ("scripts/exact_outflows.py",
     ["results/exact_outflows.json", "results/exact_outflows.md"],
     ["scripts/exact_outflows.py", "scripts/eth_histories.py",
      "data/exact_outflows_fetch_status.csv",
      "data/exact_outflows_eth.csv", "data/exact_outflows_tron.csv",
      "data/exact_outflows_tronscan.csv", "data/exact_outflows_tronscan_status.csv",
      "results/eth_windows_derived.csv", "data/tron_freeze_windows_input.csv",
      "results/drain_classified.json", "results/drain_classified_eth.csv",
      "results/drain_classified_tron.csv", "results/eth_coverage_gap_recovered.csv",
      "results/eth_coverage_gap_recovered.json", "data/eth_histories",
      "data/eth_coverage_gap_history.ndjson", "data/tron_drain_transfers.csv"]),

    # scripts/balance_at_freeze.py: its INPUTS list. Named file by file because the cache
    # directory also holds two page caches that only the fetcher's replay reads.
    ("scripts/balance_at_freeze.py",
     ["results/balance_at_freeze.json", "results/balance_at_freeze.md",
      "data/eth_balance_at_freeze.csv", "data/tron_balance_at_freeze.csv"],
     ["scripts/balance_at_freeze.py", "scripts/exact_outflows.py",
      "scripts/fetch_balances_at_freeze.py",
      "data/balance_at_freeze/eth_rpc.jsonl.gz", "data/balance_at_freeze/tron_history.csv",
      "data/balance_at_freeze/tron_history_at_destroy.csv",
      "data/balance_at_freeze/tron_history_meta.json",
      "data/balance_at_freeze/tron_head.jsonl.gz",
      "data/balance_at_freeze/tron_events_after_snapshot.csv",
      "data/balance_at_freeze/tron_events_after_snapshot.json",
      "data/tron_later_inflows.csv", "data/tron_later_inflows_status.csv",
      "data/tron_history_completeness.csv", "data/tron_history_differences.csv",
      "data/exact_outflows_fetch_status.csv", "data/exact_outflows_eth.csv",
      "data/exact_outflows_tron.csv", "data/eth_added.csv", "data/eth_removed.csv",
      "data/eth_destroyed.csv", "data/tron_blacklist_events.csv",
      "data/tron_blacklist_tx_index.csv"]),

    ("scripts/approval_model.py --stage estimate --timing-only",
     ["results/timing_model.json", "results/timing_model.md", "results/approval_signers.csv"],
     ["scripts/approval_model.py", "data/eth_multisig_events.csv",
      "data/tron_multisig_events.csv", "data/tron_multisig_confirmations.csv",
      "results/eth_windows_derived.csv", "data/tron_blacklist_events.csv", "results/outputs.json"]),

    # scripts/fetch_submission_calls.py: EVENTS, TOKEN_EVENTS and CROSS_CHECK. The provider
    # answers it decodes sit in a cache outside the tree, which no digest here covers.
    ("scripts/fetch_submission_calls.py",
     ["data/eth_submission_calls.csv", "data/tron_submission_calls.csv",
      "data/token_events_outside_wallet.csv", "data/token_owner_calls_before_wallet.csv",
      "data/submission_calls_fetch_status.json"],
     ["scripts/fetch_submission_calls.py", "data/eth_multisig_events.csv",
      "data/tron_multisig_events.csv", "data/eth_added.csv", "data/eth_removed.csv",
      "data/eth_destroyed.csv", "data/tron_blacklist_events.csv",
      "data/external/onchain/submission_inputs.json"]),

    # scripts/timing_robustness.py: the `sources` set of main(), the files of its
    # input_sha256 block.
    ("scripts/timing_robustness.py",
     ["results/timing_robustness.json", "results/timing_robustness.md",
      "results/timing_robustness_periods.csv"],
     ["scripts/timing_robustness.py", "scripts/approval_model.py",
      "data/eth_multisig_events.csv", "data/tron_multisig_events.csv",
      "data/tron_multisig_confirmations.csv", "data/eth_added.csv",
      "data/eth_removed.csv", "data/eth_destroyed.csv", "data/tron_blacklist_events.csv",
      "data/eth_submission_calls.csv", "data/tron_submission_calls.csv",
      "data/token_events_outside_wallet.csv", "data/token_owner_calls_before_wallet.csv"]),

    # scripts/external_validation.py: EVENT_FILES, DERIVED_FILES, BALANCE_FILES,
    # BALANCE_ARTEFACT and everything under data/external.
    ("scripts/external_validation.py",
     ["results/external_validation.json", "results/external_validation.md"],
     ["scripts/external_validation.py", "data/external",
      "data/eth_added.csv", "data/eth_removed.csv", "data/eth_destroyed.csv",
      "data/tron_blacklist_events.csv", "data/eth_multisig_events.csv",
      "data/tron_multisig_events.csv", "results/eth_windows_derived.csv",
      "data/tron_freeze_windows_input.csv", "results/outputs.json",
      "data/eth_balance_at_freeze.csv", "data/tron_balance_at_freeze.csv",
      "results/balance_at_freeze.json"]),

    # scripts/contribution_summary.py: the `inputs` set of build(). It adds one event census
    # per surveyed freeze event, so the census directory stands for however many there are.
    ("scripts/contribution_summary.py",
     ["results/contribution_summary.json"],
     ["scripts/contribution_summary.py", "scripts/lifecycle_order.py",
      "scripts/lifecycle_survival.py", "scripts/survey_issuers.py",
      "results/cross_issuer_survey.json", "results/cross_issuer_aux.json",
      "results/cross_issuer_windows.json", "results/authority_pinned_reads.json",
      "data/tx_cache.json",
      "data/eth_added.csv", "data/eth_removed.csv", "data/eth_destroyed.csv",
      "data/tron_blacklist_events.csv", "data/tron_blacklist_tx_index.csv",
      "results/lifecycle_survival.json",
      "results/lifecycle_cohort_ethereum.csv", "results/lifecycle_cohort_tron.csv",
      "results/logs"]),

    # scripts/compare_independent.py: the release-side files its tables name, and the store
    # its last block reads through eth_histories.py. The files it reads under independent/
    # are no upstream here: the script accepts the pinned git tree only and records their
    # checksums in the artefact (inputs_sha256).
    ("scripts/compare_independent.py",
     ["results/independent_agreement.json", "results/independent_agreement.md"],
     ["scripts/compare_independent.py", "scripts/eth_histories.py",
      "scripts/compare_eth_export.py", "results/timing_model.json",
      "results/timing_robustness.json", "results/outputs.json", "results/exact_outflows.json",
      "results/lifecycle_survival.json", "results/contribution_summary.json",
      "results/coalition_audit.json", "results/authority_pinned_reads.json",
      "data/eth_multisig_events.csv", "data/tron_multisig_events.csv", "data/eth_histories"]),

    # scripts/make_paper_assets.py: every result file of its ARTEFACTS table and the wallet
    # event files of WALLET_FILES.
    ("scripts/make_paper_assets.py",
     PAPER_ASSETS,
     ["scripts/make_paper_assets.py", "results/timing_model.json",
      "results/timing_robustness.json", "results/external_validation.json",
      "results/outputs.json", "results/lifecycle_survival.json",
      "results/lifecycle_by_cohort.json", "results/coalition_audit.json",
      "results/authority_pinned_reads.json", "results/contribution_summary.json",
      "results/exact_outflows.json", "results/balance_at_freeze.json",
      "data/eth_multisig_events.csv", "data/tron_multisig_events.csv",
      "data/tron_multisig_confirmations.csv"]),
]

DEPS = {art: ups for _, arts, ups in EDGES for art in arts}
GENERATOR = {art: gen for gen, arts, _ in EDGES for art in arts}

ABSENT = "(absent)"


@functools.lru_cache(maxsize=None)  # one run reads each upstream for many artefacts
def digest(path):
    h = hashlib.sha256()
    if os.path.isdir(path):
        for root, dirs, names in os.walk(path):
            dirs.sort()
            for name in sorted(n for n in names if not n.startswith(".")):
                member = os.path.join(root, name)
                h.update(os.path.relpath(member, path).encode() + b"\0")
                h.update(digest(member).encode() + b"\n")
        return h.hexdigest()[:TRUNC]
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:TRUNC]


def load_record():
    try:
        with open(RECORD) as f:
            return json.load(f).get("artefacts", {})
    except FileNotFoundError:
        return {}


def update():
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    previous = load_record()
    artefacts, skipped = {}, []
    for art in sorted(DEPS):
        if not os.path.exists(art):
            skipped.append(art)
            continue
        upstream = {u: digest(u) for u in sorted(DEPS[art]) if os.path.exists(u)}
        missing = [u for u in sorted(DEPS[art]) if not os.path.exists(u)]
        entry = {"generator": GENERATOR[art], "digest": digest(art), "upstream": upstream}
        was = previous.get(art, {})
        # An unchanged entry keeps its timestamp, so re-pinning an unchanged tree is a no-op.
        unchanged = {k: v for k, v in was.items() if k != "recorded_utc"} == entry
        entry["recorded_utc"] = was["recorded_utc"] if unchanged else now
        artefacts[art] = entry
        skipped.extend(f"{art} <- {u}" for u in missing)

    with open(RECORD, "w") as f:
        json.dump({"note": "digest of each artefact and of every upstream as it stood when "
                           "the artefact was last generated; sha256 truncated to "
                           f"{TRUNC} hex characters, as in results/MANIFEST.md",
                   "artefacts": artefacts}, f, indent=1, sort_keys=True)
        f.write("\n")

    ups = sum(len(a["upstream"]) for a in artefacts.values())
    print(f"[done] {RECORD}: {len(artefacts)} artefacts, {ups} upstream digests, at {now}")
    for s in skipped:
        print(f"  skipped (absent) {s}")
    return 0


def verify():
    rec = load_record()
    bad, unrecorded, verified, checked = [], [], 0, 0
    for art in sorted(DEPS):
        if not os.path.exists(art):
            continue
        r = rec.get(art)
        if r is None:
            unrecorded.append(art)
            continue
        verified += 1
        checked += 1

        got = digest(art)
        if got != r.get("digest"):
            bad.append(f"REGENERATED-NOT-RECORDED {art}: recorded {r.get('digest')}, now "
                       f"{got} — rerun scripts/check_provenance.py --update to re-pin it "
                       f"against the inputs it was actually built from")

        for u in sorted(DEPS[art]):
            was = r.get("upstream", {}).get(u, ABSENT)
            now = digest(u) if os.path.exists(u) else ABSENT
            checked += 1
            if was != now:
                bad.append(f"STALE {art}: upstream {u} was {was} when the artefact was "
                           f"generated, is {now} now — regenerate with "
                           f"{GENERATOR[art]}")

    if bad:
        print(f"FAIL {len(bad)} of {checked} provenance checks")
        for msg in bad:
            print(f"  {msg}")
        for art in unrecorded:
            print(f"  UNRECORDED {art}: no upstream digests on record, not checked")
        return 1
    print(f"PASS all {checked} provenance checks: {verified} artefacts current against "
          f"their recorded upstreams, {len(unrecorded)} unrecorded")
    for art in unrecorded:
        print(f"  UNRECORDED {art}: no upstream digests on record, not checked")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--update":
        sys.exit(update())
    if args:
        sys.exit(f"usage: {sys.argv[0]} [--update]")
    sys.exit(verify())

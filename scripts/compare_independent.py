#!/usr/bin/env python3
"""Compare the independent implementation under independent/ with this release's result files.

independent/ holds a second, compact implementation of the reconstruction, the pairing, the
gap benchmark, the Ethereum in-window outflow and the first-outcome counts, written by one
of the authors for the submitted version of the article. This script reads the tables that
implementation shipped (independent/outputs/tables/*.json) and the result files of this
release, and writes results/independent_agreement.json and its report
results/independent_agreement.md:

  * every quantity both sides compute on the same definition, with both values, the file
    and field each comes from, and whether they are equal under a stated rule;
  * the quantities that are not required to agree, with the reason: a different definition
    on the two sides, a table that predates the revised article, or a quantity only one
    side computes.

It runs no code of the independent implementation and uses no network. Before reading, it
recomputes the git tree hash of the files under independent/ and stops unless that hash is
the pinned upstream tree, so the comparison is always with the pinned bytes.

One block is about data, not results. The independent package holds a reduced extract of
the third-party transfer list the drain tables were first computed on (EXTRACT below); the full
list is not in the release. The block sets the extract beside data/eth_histories/, the
store the release reads, row by row. Where the authors' copy of the full list is present
it is also set beside the extract; elsewhere that part is carried over from the record as
shipped, the convention of scripts/compare_eth_export.py.

Usage
  python3 scripts/compare_independent.py [DIRECTORY]

DIRECTORY is the independent implementation; without it the script reads the directory
named by INDEPENDENT_SRC and otherwise independent/ in the repository root. It exits
non-zero when that directory does not exist, when its files are not the pinned ones, or
when a quantity that must agree does not.
"""
from __future__ import annotations

import ast
import csv
import gzip
import hashlib
import json
import os
import re
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare_eth_export
import eth_histories

ROOT = Path(__file__).resolve().parents[1]
SUBTREE = "independent"
NOTE = "NOTE.md"            # ours; the one file under independent/ that is not upstream's
SOURCE_ENV = "INDEPENDENT_SRC"      # scripts/survey_issuers.py reads the same variable
# scripts/make_repro.sh holds the same two hashes and refuses to build when they differ.
UPSTREAM = {
    "repository": "https://github.com/Tiazen/stablecoin-enforcement",
    "commit": "f2f901f1825e9adc6e86fc3c56dada769477ecfe",
    "tree": "7b737bc91ff149b34ecf82f35f27e93026a4be3f",
}
# What installing and running the package leaves in its directory; upstream tracks none.
BYPRODUCTS = {".git", ".venv", "__pycache__", ".env"}
OUT_JSON, OUT_MD = "results/independent_agreement.json", "results/independent_agreement.md"

T = "independent/outputs/tables/"
CENSUS, OUTFLOW, LIFECYCLE = T + "census.json", T + "outflow.json", T + "lifecycle.json"
AUDIT, BATCHING, FORECAST = T + "audit.json", T + "batching.json", T + "forecast.json"
CONFIG = "independent/enforcement/config.py"
ISSUERS = "independent/enforcement/fetch/issuers.py"
MATRIX = "independent/data/authority/coalition_matrix.json"
EXTRACT = "independent/data/raw/eth/export_extract.json.gz"
EXTRACT_COLUMNS = ["block", "timestamp", "sender", "recipient", "value in base units"]
TIMING, ROBUST = "results/timing_model.json", "results/timing_robustness.json"
OUTPUTS, EXACT = "results/outputs.json", "results/exact_outflows.json"
SURVIVAL, SUMMARY = "results/lifecycle_survival.json", "results/contribution_summary.json"
COALITION = "results/coalition_audit.json"
WALLET_EVENTS = {"eth": "data/eth_multisig_events.csv", "tron": "data/tron_multisig_events.csv"}
CHAINS = (("eth", "Ethereum"), ("tron", "Tron"))

EXACT_RULE = "exact"
HOURS = (Fraction(1, 3600), "divided by 3600", 2)
MILLIONS = (Fraction(1, 10 ** 12), "in base units, divided by 10^12", 2)


def percent(decimals):
    return (Fraction(100), "times 100", decimals)


def as_printed(decimals):
    return (Fraction(1), "as stored", decimals)


def _kept(directory, top):
    """Entries of a directory that belong to the pinned tree, in name order."""
    return sorted((entry for entry in os.scandir(directory)
                   if entry.name not in BYPRODUCTS and not (top and entry.name == NOTE)),
                  key=lambda entry: entry.name)


def files(directory, top=True):
    """Relative paths of the files git_tree() hashes."""
    found = []
    for entry in _kept(directory, top):
        if entry.is_dir() and not entry.is_symlink():
            found += [f"{entry.name}/{name}" for name in files(entry.path, top=False)]
        else:
            found.append(entry.name)
    return found


def git_tree(directory, top=True):
    """Git tree hash of a directory's files, as `git rev-parse HEAD^{tree}` gives for a commit of them."""
    entries = []
    for entry in _kept(directory, top):
        name = entry.name.encode()
        if entry.is_symlink():
            entries.append((name, b"120000", name, _blob(os.readlink(entry.path).encode())))
        elif entry.is_dir():
            child = git_tree(entry.path, top=False)
            if child:                                   # git records no empty directory
                entries.append((name + b"/", b"40000", name, child))
        else:
            mode = b"100755" if os.access(entry.path, os.X_OK) else b"100644"
            entries.append((name, mode, name, _blob(Path(entry.path).read_bytes())))
    if not entries:
        return None
    body = b"".join(mode + b" " + name + b"\0" + bytes.fromhex(oid)
                    for _, mode, name, oid in sorted(entries))
    return hashlib.sha1(b"tree %d\0" % len(body) + body).hexdigest()


def _blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def locate(argument=None):
    """The directory of the independent implementation, or exit: an absent subtree is a failure."""
    directory = Path(argument or os.environ.get(SOURCE_ENV) or ROOT / SUBTREE)
    if directory.is_dir():
        return directory
    raise SystemExit(
        f"no independent implementation at {directory}: the release holds it under "
        f"{SUBTREE}/, the files of {UPSTREAM['repository']} at commit {UPSTREAM['commit']}; "
        "the comparison is not skipped")


def dig(node, path):
    """Follow a dotted path; `[key=value,...]` selects a list item and `#` gives a length."""
    for part in re.findall(r"\[[^\]]+\]|[^.\[\]]+", path):
        if part.startswith("["):
            want = dict(pair.split("=", 1) for pair in part[1:-1].split(","))
            node = next(item for item in node if all(str(item.get(k)) == v for k, v in want.items()))
        elif part == "#":
            node = len(node)
        elif isinstance(node, list):
            node = node[int(part)]
        else:
            node = node[part]
    return node


def agree(independent, release, rule):
    """Equal as stored, or the release value within half a unit of the independent value's last decimal."""
    if rule == EXACT_RULE:
        return type(independent) is not bool and independent == release
    scale, _, decimals = rule
    gap = abs(Fraction(str(independent)) - Fraction(str(release)) * scale)
    return gap <= Fraction(1, 2 * 10 ** decimals)


def rule_text(rule):
    if rule == EXACT_RULE:
        return "exact"
    _, how, decimals = rule
    return (f"release value {how}, within half a unit of decimal {decimals} "
            "of the independent value")


class Reader:
    """Reads fields of both sides and keeps the checksum of every file read."""

    def __init__(self, independent):
        self.independent = Path(independent)
        self.sha256, self._cache = {}, {}

    def _path(self, name):
        if name.startswith(SUBTREE + "/"):
            return self.independent / name[len(SUBTREE) + 1:]
        return ROOT / name

    def _load(self, name):
        if name not in self._cache:
            data = self._path(name).read_bytes()
            self.sha256[name] = hashlib.sha256(data).hexdigest()
            if name.endswith(".json"):
                self._cache[name] = json.loads(data)
            elif name.endswith(".csv"):
                self._cache[name] = list(csv.DictReader(data.decode().splitlines()))
            else:                                       # a Python source, read and never run
                self._cache[name] = {
                    node.targets[0].id: ast.literal_eval(node.value)
                    for node in ast.parse(data.decode()).body
                    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                    and isinstance(node.value, ast.Constant)}
        return self._cache[name]

    def note(self, name):
        """Record the checksum of a shipped table that no row reads a value from."""
        self.sha256.setdefault(name, hashlib.sha256(self._path(name).read_bytes()).hexdigest())

    def value(self, name, field):
        try:
            doc = self._load(name)
            if name.endswith(".csv"):
                column, wanted = field[len("rows with "):].split(" = ")
                return sum(1 for row in doc if row[column] == wanted)
            return dig(doc, field)
        except (OSError, KeyError, IndexError, StopIteration, ValueError) as error:
            raise SystemExit(f"{name}: field `{field}` cannot be read ({type(error).__name__}: {error})")

    def side(self, source):
        name, field = source
        return {"file": name, "field": field, "value": self.value(name, field)}


def must_agree():
    """(group, quantity, independent source, release source, rule, note) on one definition."""
    rows = []

    def add(group, quantity, independent, release, rule=EXACT_RULE, note=None):
        rows.append((group, quantity, independent, release, rule, note))

    for chain, label in CHAINS:
        add("Reconstruction", f"{label}: wallet proposals", (CENSUS, f"{chain}.proposals"),
            (TIMING, f"meta.input_integrity.{chain}.proposals"))
        for theirs, event in (("submissions", "Submission"), ("confirmations", "Confirmation"),
                              ("executions", "Execution"), ("execution_failures", "ExecutionFailure"),
                              ("revocations", "Revocation")):
            add("Reconstruction", f"{label}: wallet {event} events", (CENSUS, f"{chain}.wallet.{theirs}"),
                (WALLET_EVENTS[chain], f"rows with event = {event}"))
    for chain, label in CHAINS:
        add("Pairing", f"{label}: blacklist events", (CENSUS, f"{chain}.freeze_events"),
            (TIMING, f"meta.freeze_join.{chain}.blacklist_events"))
        add("Pairing", f"{label}: freezes paired with a proposal", (CENSUS, f"{chain}.paired_freezes"),
            (OUTPUTS, f"windows.{chain}.n"))
        add("Pairing", f"{label}: blacklist events without a proposal", (CENSUS, f"{chain}.unpaired_freezes"),
            (TIMING, f"meta.freeze_join.{chain}.events_unpaired"))
        add("Pairing", f"{label}: median window of paired freezes (h)",
            (CENSUS, f"{chain}.median_paired_window_h"), (OUTPUTS, f"windows.{chain}.median_s"), HOURS)
    for owners in ("5", "6"):
        ours = f"independence_tests.eth.by_owner_count.{owners}"
        theirs = f"benchmark.rows[owners={owners}]"
        name = f"Ethereum, {owners} owners"
        add("Gap benchmark", f"{name}: completed freezes", (CENSUS, f"{theirs}.N"), (TIMING, f"{ours}.n"))
        add("Gap benchmark", f"{name}: median first gap (s)", (CENSUS, f"{theirs}.G1_median_s"),
            (TIMING, f"{ours}.median_gap_first_to_second_s"))
        add("Gap benchmark", f"{name}: median second gap (s)", (CENSUS, f"{theirs}.G2_median_s"),
            (TIMING, f"{ours}.median_gap_second_to_kth_s"))
        add("Gap benchmark", f"{name}: ratio of the medians", (CENSUS, f"{theirs}.ratio"),
            (TIMING, f"{ours}.observed_gap_ratio"), as_printed(4))
        add("Gap benchmark", f"{name}: ratio under independent signers", (CENSUS, f"{theirs}.null_ratio"),
            (TIMING, f"{ours}.predicted_gap_ratio_independent_race"), as_printed(3))
        theirs, ours = f"second_stage_diagnostic.{owners}", f"gap_selection.{owners}"
        for quantity, left, right in (
                ("proposals reaching a second approval", "entrants", "second_approval_reached"),
                ("of them censored before quorum", "censored_before_quorum", "second_but_no_quorum_before_censor"),
                ("of them never at quorum", "never_quorum_by_snapshot", "second_but_no_quorum_ever_observed"),
                ("median second gap, completed proposals (s)", "completed_only_median_s",
                 "completed_all_types_second_gap_median_s"),
                ("median second gap, Kaplan-Meier (s)", "km_median_s", "km_second_gap_median_s")):
            add("Gap benchmark", f"{name}: {quantity}", (CENSUS, f"{theirs}.{left}"), (ROBUST, f"{ours}.{right}"))
    window = ("the independent window is a block range (after the submission block, up to the execution "
              "block); the release places each transfer by its position between the two logs and holds "
              "the same count under the block rule at chains.eth.boundary_placement.block_timestamp."
              "submission_block_out_execution_block_in")
    theirs = "complete_logs.ledger_window"
    add("Outflow, Ethereum", "freezes", (OUTFLOW, f"{theirs}.freezes"), (EXACT, "chains.eth.freezes"))
    add("Outflow, Ethereum", "freezes with an outgoing transfer in the window", (OUTFLOW, f"{theirs}.movers"),
        (EXACT, "chains.eth.movers"), EXACT_RULE, window)
    add("Outflow, Ethereum", "share of freezes with an outgoing transfer (%)", (OUTFLOW, f"{theirs}.mover_pct"),
        (EXACT, "chains.eth.mover_share"), percent(3))
    add("Outflow, Ethereum", "gross amount sent in the window (million USDT)", (OUTFLOW, f"{theirs}.million_usdt"),
        (EXACT, "chains.eth.gross_outflow_raw"), MILLIONS, window)
    for chain, label in CHAINS:
        ours, summary = f"[chain={label}]", f"lifecycle.chains[chain={label}]"
        add("First outcomes", f"{label}: blacklist events", (LIFECYCLE, f"{chain}.freeze_events"),
            (SUMMARY, f"{summary}.event_counts.add"))
        add("First outcomes", f"{label}: addresses with a first freeze", (LIFECYCLE, f"{chain}.first_freeze_addresses"),
            (SURVIVAL, f"{ours}.n_addresses"))
        add("First outcomes", f"{label}: released first", (LIFECYCLE, f"{chain}.first_release"),
            (SURVIVAL, f"{ours}.n_released"))
        add("First outcomes", f"{label}: balance destroyed first", (LIFECYCLE, f"{chain}.first_destruction"),
            (SURVIVAL, f"{ours}.n_destroyed"))
        add("First outcomes", f"{label}: neither by the end of follow-up", (LIFECYCLE, f"{chain}.censored_at_cutoff"),
            (SURVIVAL, f"{ours}.n_censored"))
        add("First outcomes", f"{label}: share with neither (%)", (LIFECYCLE, f"{chain}.censored_pct"),
            (SUMMARY, f"{summary}.censored_fraction"), percent(1))
        add("First outcomes", f"{label}: first outcome at the time of the freeze", (LIFECYCLE, f"{chain}.same_block_exits"),
            (SUMMARY, f"{summary}.day_zero_first_exits"))
    return rows


def not_required():
    """Groups of (kind, subject, reason, rows); a row is (quantity, independent, release, rule, signed gap)."""
    groups = []
    cutoff = ("The independent implementation ends follow-up of both chains at one timestamp, the constant "
              "LIFECYCLE_CUTOFF of independent/enforcement/config.py written to cutoff_ts. The release ends "
              "follow-up of each chain at its own snapshot block (results/contribution_summary.json, "
              "lifecycle.cutoff_rule and snapshot_rule per chain). The article uses the release's blocks.")
    groups.append(("different definition", "End of follow-up of the first-outcome analysis", cutoff, [
        (f"{label}: end of follow-up (Unix time)", (LIFECYCLE, "cutoff_ts"),
         (SURVIVAL, f"[chain={label}].snapshot"), EXACT_RULE, True) for _, label in CHAINS]))
    pooled = ("Both sides give the pooled Aalen-Johansen estimate one year after the first freeze, each under "
              "its own end of follow-up (group above). The revised article prints the pooled estimate for "
              "comparison only: its headline is the proportion observed among addresses frozen at least a "
              "year before the snapshot (results/lifecycle_survival.json and results/lifecycle_by_cohort.json).")
    rows = []
    for chain, label in CHAINS:
        ours = f"[chain={label}]"
        rows += [(f"{label}: pooled one-year release (%)", (LIFECYCLE, f"{chain}.one_year_release_pct"),
                  (SURVIVAL, f"{ours}.release.cif_by_horizon.365"), percent(1), False),
                 (f"{label}: pooled one-year destruction (%)", (LIFECYCLE, f"{chain}.one_year_destruction_pct"),
                  (SURVIVAL, f"{ours}.destruction.cif_by_horizon.365"), percent(1), False),
                 (f"{label}: addresses followed for a year or more", (LIFECYCLE, f"{chain}.at_risk_before_one_year"),
                  (SURVIVAL, f"{ours}.release.cif_ci.365.at_risk_before"), EXACT_RULE, False)]
    groups.append(("different definition", "Pooled one-year incidence", pooled, rows))

    census = ("Each side ends the freeze censuses of the surveyed Ethereum deployments at its own block: the "
              "constant ISSUER_CUTOFF_BLOCK of independent/enforcement/config.py, and "
              "workflow.freeze_population.census_block of results/contribution_summary.json. The article "
              "uses the release's block. The independent implementation inspects the destination of at "
              "most CHECK_LIMIT transactions per deployment (independent/enforcement/fetch/issuers.py); "
              "the release inspects every freeze transaction. The independent table has a row without "
              "events for FDUSD and none for USDY; the release has a row for USDY and records FDUSD under "
              "workflow.freeze_population.deployments_without_a_freeze. Its table predates the revised "
              "article.")
    rows = [("census block of the surveyed deployments", (CONFIG, "ISSUER_CUTOFF_BLOCK"),
             (SUMMARY, "workflow.freeze_population.census_block"), EXACT_RULE, True),
            ("freeze transactions inspected per deployment, at most", (ISSUERS, "CHECK_LIMIT"), None, None, False)]
    for name in ("USDT", "USDC", "EURC", "PYUSD", "USDP", "BUSD", "TUSD", "RLUSD", "PAXG"):
        theirs, ours = f"rows[deployment={name}]", f"workflow.transaction_shapes[deployment={name}]"
        rows += [(f"{name}: freeze events", (BATCHING, f"{theirs}.events"), (SUMMARY, f"{ours}.freeze_events"),
                  EXACT_RULE, False),
                 (f"{name}: freeze transactions", (BATCHING, f"{theirs}.transactions"),
                  (SUMMARY, f"{ours}.freeze_transactions"), EXACT_RULE, False),
                 (f"{name}: freeze transactions inspected", (BATCHING, f"{theirs}.checked_txs"),
                  (SUMMARY, f"{ours}.checked_transactions"), EXACT_RULE, False)]
    groups.append(("different definition", "Freeze censuses of the surveyed deployments", census, rows))

    split = ("The independent implementation also rebuilds the outflow of the submitted version, which split "
             "the Ethereum freezes between a third-party export capped per address and histories fetched "
             "again for the addresses the export lacks (export_split). The revised article reports the "
             "outflow from complete Transfer logs only (group Outflow above); the release keeps the figures "
             "of the earlier sources under reconciliation.eth to reconcile them freeze by freeze, and "
             "reports the export's row cap on its own rule under "
             "reconciliation.eth.published_history_row_cap. The export_split figures are not results of "
             "the revised article, and its count-based upper endpoint has no counterpart in it.")
    ours = "reconciliation.eth.by_published_subset"
    groups.append(("predates the revised article", "Outflow by the export split of the submitted version", split, [
        ("freezes the export covers", (OUTFLOW, "export_split.original_covered.freezes"),
         (EXACT, f"{ours}.covered.freezes"), EXACT_RULE, False),
        ("of them with an outgoing transfer, on the export", (OUTFLOW, "export_split.original_covered.movers"),
         (EXACT, f"{ours}.covered.published_movers"), EXACT_RULE, False),
        ("amount on the export (million USDT)", (OUTFLOW, "export_split.original_covered.million_usdt"),
         (EXACT, f"{ours}.covered.published_usdt"), (Fraction(1, 10 ** 6), "divided by 10^6", 2), False),
        ("freezes the export lacks", (OUTFLOW, "export_split.recovered.freezes"),
         (EXACT, f"{ours}.recovered.freezes"), EXACT_RULE, False),
        ("of them with an outgoing transfer", (OUTFLOW, "export_split.recovered.movers"),
         (EXACT, f"{ours}.recovered.exact_movers"), EXACT_RULE, False),
        ("their amount (million USDT)", (OUTFLOW, "export_split.recovered.million_usdt"),
         (EXACT, f"{ours}.recovered.exact_usdt"), (Fraction(1, 10 ** 6), "divided by 10^6", 2), False),
        ("both parts: freezes with an outgoing transfer", (OUTFLOW, "export_split.combined.movers"),
         (EXACT, "reconciliation.eth.published.movers"), EXACT_RULE, False),
        ("both parts: amount (million USDT)", (OUTFLOW, "export_split.combined.million_usdt"),
         (EXACT, "reconciliation.eth.published.gross_outflow_raw"), MILLIONS, False),
        ("export histories at the row cap", (OUTFLOW, "export_split.capped_histories"),
         (EXACT, "reconciliation.eth.published_history_row_cap.at_cap.freezes"), EXACT_RULE, False),
        ("count-based upper endpoint of the share (%)", (OUTFLOW, "export_split.count_upper_endpoint_pct"),
         None, None, False)]))

    audit = ("The independent audit table was built for the submitted version from its own evidence matrix "
             "(independent/data/authority/coalition_matrix.json) and its own role reads "
             "(independent/data/authority/role_reads.json). The revised article gives the Tron owner wallet "
             "as a configuration reconstructed at a stated block and marks it with a tier of its own "
             "(summary.tier_meaning in results/coalition_audit.json); the independent matrix records that "
             "cell with the tier of a read kept only in a report. The revised article also repeats every "
             "Ethereum read at earlier blocks and records each read with its endpoints "
             "(results/authority_pinned_reads.json). Counts are shown side by side; agreement is not "
             "required.")
    summary = "summary.per_operation_status"
    groups.append(("predates the revised article", "Authority audit", audit, [
        ("deployments", (AUDIT, "summary.deployments"), (COALITION, "summary.n_deployments"), EXACT_RULE, False),
        ("block of the Ethereum role reads", ("independent/data/authority/role_reads.json", "USDT-ETH.block"),
         ("results/authority_pinned_reads.json", "ethereum.block.number"), EXACT_RULE, False),
        ("cells", (AUDIT, "summary.cells"), (COALITION, "summary.cell_census.n_cells"), EXACT_RULE, False),
        ("cells with positive evidence", (AUDIT, "summary.positive_evidence_cells"),
         (COALITION, "summary.cell_census.backed"), EXACT_RULE, False),
        ("cells without public evidence", (AUDIT, "summary.unbacked_cells"),
         (COALITION, "summary.cell_census.unbacked"), EXACT_RULE, False),
        ("searches that found no path", (AUDIT, "summary.negative_searches"),
         (COALITION, "summary.cell_census.not_found"), EXACT_RULE, False),
        ("deployments with a recorded transfer gate", (AUDIT, "summary.transfer_supported_paths"),
         (COALITION, f"{summary}.transfer.backed"), EXACT_RULE, False),
        ("of them needing one signature", (AUDIT, "summary.one_signature_transfer_paths"),
         (COALITION, "summary.transfer_recorded_min_keys_equal_one.#"), EXACT_RULE, False),
        ("redemption cells resting on issuer terms", (AUDIT, "summary.documentary_redemption_cells"),
         (COALITION, f"{summary}.redeem.documentary"), EXACT_RULE, False),
        ("evidence tier of the USDT transfer gate on Tron", (MATRIX, "deployments.USDT-TRON.transfer.tier"),
         (COALITION, "summary.cell_census.rows[deployment=USDT-TRON,operation=transfer].cell_tier"),
         EXACT_RULE, False),
        ("USDT owner wallet on Ethereum: executions", (AUDIT, "workflow.usdt_eth_executions"),
         (SUMMARY, "workflow.gates[deployment_label=USDT].executions"), EXACT_RULE, False),
        ("USDT owner wallet on Ethereum: submissions and confirmations",
         (AUDIT, "workflow.usdt_eth_submission_confirmation_records"),
         (SUMMARY, "workflow.gates[deployment_label=USDT].pre_execution_records"), EXACT_RULE, False),
        ("FDUSD gate: executions", (AUDIT, "workflow.fdusd_safe_executions"),
         (SUMMARY, "workflow.gates[deployment_label=FDUSD].executions"), EXACT_RULE, False),
        ("recorded and observed threshold of each gate", (AUDIT, "gate_checks"), None, None, False)]))

    forecast = ("The independent forecast table evaluates the lognormal baseline and the signer-level "
                "models of the submitted version. The revised article adds "
                "a baseline by the call type known at submission, calls the evaluation "
                "exploratory, and reports that this baseline has the highest pooled score on both wallets "
                "(results/timing_robustness.json, chains.<chain>.call_type). The fits were run separately on "
                "each side; the values are shown side by side and agreement is not required. Every other "
                "field of the independent table (fitted parameters, scores of single models, periods, "
                "intervals, calibration by period) is compared with nothing.")
    rows = []
    for chain, label in CHAINS:
        ours = f"chains.{chain}.rolling.pooled"
        rows += [
            (f"{label}: date of the single split", (FORECAST, f"{chain}.initial.split_date"),
             (TIMING, f"models.{chain}.heldout_cut_utc"), EXACT_RULE, False),
            (f"{label}: training proposals", (FORECAST, f"{chain}.initial.training"),
             (TIMING, f"models.{chain}.training_proposals"), EXACT_RULE, False),
            (f"{label}: held-out proposals", (FORECAST, f"{chain}.initial.held_out"),
             (TIMING, f"models.{chain}.heldout_proposals"), EXACT_RULE, False),
            (f"{label}: proposals in the rolling periods", (FORECAST, f"{chain}.rolling.pooled.N"),
             (ROBUST, f"{ours}.deadline_calibration.3600.n"), EXACT_RULE, False),
            (f"{label}: pooled score difference, lognormal baseline less shared-frailty model",
             (FORECAST, f"{chain}.rolling.pooled.diff"), (ROBUST, f"{ours}.interval_target_refit.7.b0_minus_q4"),
             as_printed(4), False),
            (f"{label}: completed within one hour, rolling periods (%)",
             (FORECAST, f"{chain}.calibration[deadline_s=3600].observed_km_pct"),
             (ROBUST, f"{ours}.deadline_calibration.3600.observed_completion_km"), percent(1), False)]
    groups.append(("predates the revised article", "Forecast evaluation", forecast, rows))

    withdrawn = ("These tables belong to the analyses that the revised article withdrew; independent/NOTE.md "
                 "names them. The article does not rely on them, the release runs neither, and the result "
                 "file of one of them that the release retains is not regenerated and is compared with "
                 "nothing.")
    groups.append(("independent only", "Tables of the withdrawn analyses", withdrawn, [
        ("every field", ("independent/outputs/tables/placebo.json", "*"), None, None, False),
        ("every field", ("independent/outputs/tables/conditional.json", "*"), None, None, False)]))
    groups.append(("independent only", "Internal checks of the independent implementation",
                   "Each is a check of that implementation against itself and has no counterpart here.", [
        (f"{label}: addresses on which its two cohort constructions differ",
         (LIFECYCLE, f"{chain}.sequential_replay_mismatches"), None, None, False) for chain, label in CHAINS]))
    added = ("The tables of the independent implementation hold no counterpart of these result files and "
             "fields.")
    groups.append(("release only", "Result files without a counterpart", added, [
        ("in-window outflow on Tron", None, (EXACT, "chains.tron"), None, False),
        ("balances at the proposal and at the freeze, funds at stake", None,
         ("results/balance_at_freeze.json", "*"), None, False),
        ("comparison with external measurements", None, ("results/external_validation.json", "*"), None, False),
        ("baseline by call type and roll-back periods", None, (ROBUST, "chains.<chain>.call_type, chains.<chain>.rollback"),
         None, False),
        ("first outcomes by freeze-year cohort and by size", None, ("results/lifecycle_by_cohort.json", "*"), None, False),
        ("freeze census of USDY", None, (SUMMARY, "workflow.transaction_shapes[deployment=USDY]"), None, False)]))
    return groups


def transfer_list(reader):
    """The extract of the earlier transfer list beside the store, and beside the list itself."""
    reader.note(EXTRACT)
    with gzip.open(reader._path(EXTRACT)) as f:
        packed = json.load(f)
    extract = {address: [(b, ts, sender, recipient, int(value)) for b, ts, sender, recipient, value in item["rows"]]
               for address, item in packed["addresses"].items()}
    cap, store = eth_histories.ROW_CAP, {}
    for path in eth_histories.parts():
        reader.note(path.relative_to(ROOT).as_posix())
    for address, rows in eth_histories.histories(cap):
        store[address] = [(r["block"], r["ts"], r["from"], r["to"], r["value_raw"]) for r in rows]
    shared = sorted(set(extract) & set(store))
    rows = sum(map(len, extract.values()))
    found = sum(sum((Counter(extract[a]) & Counter(store[a])).values()) for a in shared)
    only_extract = sorted(set(extract) - set(store))
    block = {
        "extract": {
            "file": EXTRACT, "source_named_in_the_file": packed["source"],
            "source_sha256_named_in_the_file": packed["source_sha256"],
            "columns": ["address"] + EXTRACT_COLUMNS, "addresses": len(extract),
            "addresses_with_rows": sum(1 for r in extract.values() if r), "rows": rows,
            "most_rows_for_one_address": max(map(len, extract.values())),
            "addresses_at_row_cap": sum(1 for r in extract.values() if len(r) >= cap)},
        "store": {"directory": eth_histories.STORE.relative_to(ROOT).as_posix(),
                  "reader": "scripts/eth_histories.py", "addresses": len(store), "row_cap": cap},
        "compared_on": ["address"] + EXTRACT_COLUMNS,
        "rule": f"per address, the rows of the extract against the first {cap} rows the store "
                "holds for it, as a multiset and in order",
        "extract_against_store": {
            "addresses_in_both": len(shared), "addresses_only_in_extract": len(only_extract),
            "rows_of_addresses_only_in_extract": sum(len(extract[a]) for a in only_extract),
            "addresses_only_in_store": len(set(store) - set(extract)),
            "extract_rows_found_in_store": found, "extract_rows_not_in_store": rows - found,
            "addresses_whose_extract_is_the_first_rows_of_the_store_in_order":
                sum(1 for a in shared if extract[a] == store[a])},
        "full_list_against_extract": None,
    }
    if compare_eth_export.EXPORT.exists():
        listed = {address: Counter((b, ts, sender, recipient, value) for b, _, ts, _, sender, recipient, value in items)
                  for address, items in compare_eth_export.read_export()[0].items()}
        total = sum(sum(c.values()) for c in listed.values())
        matched = sum(sum((c & Counter(extract.get(a, ()))).values()) for a, c in listed.items())
        block["full_list_against_extract"] = {
            "measured": "where the authors' copy of the full list is present; elsewhere this "
                        "entry is carried over from the record as shipped",
            "file": compare_eth_export.EXPORT.name,
            "sha256": compare_eth_export.sha256(compare_eth_export.EXPORT),
            "list_addresses": len(listed),
            "list_addresses_in_extract": sum(1 for a in listed if a in extract),
            "list_rows": total, "list_rows_found_in_extract": matched,
            "list_rows_not_in_extract": total - matched}
    elif (ROOT / OUT_JSON).exists():
        block["full_list_against_extract"] = json.loads((ROOT / OUT_JSON).read_text()).get(
            "earlier_transfer_list", {}).get("full_list_against_extract")
    return block


def shown(value):
    return json.dumps(value) if isinstance(value, (list, dict)) and len(json.dumps(value)) <= 60 else value


def compare(directory):
    """The agreement record of one directory. Raises SystemExit when it is not the pinned tree."""
    found = git_tree(directory)
    if found != UPSTREAM["tree"]:
        raise SystemExit(
            f"{directory}: the git tree hash of its files is {found}, the pinned upstream tree is "
            f"{UPSTREAM['tree']}; restore the files of commit {UPSTREAM['commit']} (a run of the "
            "package rewrites files under outputs/ and data/authority/)")
    reader = Reader(directory)
    quantities = []
    for group, quantity, independent, release, rule, note in must_agree():
        left, right = reader.side(independent), reader.side(release)
        row = {"group": group, "quantity": quantity, "independent": left, "release": right,
               "rule": rule_text(rule), "equal": agree(left["value"], right["value"], rule)}
        if note:
            row["note"] = note
        quantities.append(row)

    others = []
    for kind, subject, reason, rows in not_required():
        entries = []
        for quantity, independent, release, rule, signed in rows:
            entry = {"quantity": quantity, "independent": None, "release": None}
            for key, source in (("independent", independent), ("release", release)):
                if source is None:
                    continue
                name, field = source
                if "*" in field or "<" in field:        # a file or a family of fields, named only
                    entry[key] = {"file": name, "field": field}
                elif isinstance(reader.value(name, field), (list, dict)):
                    entry[key] = {"file": name, "field": field}
                else:
                    entry[key] = reader.side(source)
            both = all(entry[key] and "value" in entry[key] for key in ("independent", "release"))
            if both and rule:
                entry["rule"] = rule_text(rule)
                entry["coincide"] = agree(entry["independent"]["value"], entry["release"]["value"], rule)
            if both and signed:
                entry["release_minus_independent"] = entry["release"]["value"] - entry["independent"]["value"]
            entries.append(entry)
        others.append({"kind": kind, "subject": subject, "reason": reason, "rows": entries})

    for name in sorted(p.name for p in (Path(directory) / "outputs/tables").glob("*.json")):
        reader.note(T + name)
    listing = transfer_list(reader)
    unequal = [row["quantity"] for row in quantities if not row["equal"]]
    return {
        "schema_version": 2,
        "generated_by": "scripts/compare_independent.py",
        "upstream": {**UPSTREAM, "directory": SUBTREE,
                     "tree_recomputed_from_the_files_read": found,
                     "excluded_from_the_tree": [f"{SUBTREE}/{NOTE}"]},
        "rules": {
            "exact": "the two stored values are equal; used for counts, medians in seconds and labels",
            "rounded": "the release value, converted as the row says, lies within half a unit of the "
                       "last decimal the independent value is stored with (the bound included); used "
                       "for hours, percentages, ratios and amounts in million USDT",
            "must_agree": "quantities both sides compute on the same definition; one unequal row makes "
                          "the script exit non-zero",
            "not_required_to_agree": "a different definition, a table that predates the revised article, "
                                     "or a quantity one side only computes; `coincide` is reported and "
                                     "decides nothing",
        },
        "summary": {"must_agree": len(quantities), "equal": len(quantities) - len(unequal), "unequal": unequal},
        "quantities": quantities,
        "not_required_to_agree": others,
        "earlier_transfer_list": listing,
        "inputs_sha256": dict(sorted(reader.sha256.items())),
    }


def cell(side, with_value=True):
    if side is None:
        return ("none", "") if with_value else "none"
    where = f"`{side['file']}` `{side['field']}`"
    return (where, f"{shown(side['value'])}" if "value" in side else "") if with_value else where


def report(record):
    up, summary = record["upstream"], record["summary"]
    lines = [
        "# Agreement of the independent implementation with the result files",
        "",
        "Written by `scripts/compare_independent.py`; the same content, with the checksum of every",
        "file read, is in `results/independent_agreement.json`.",
        "",
        f"The independent implementation is `{up['directory']}/`: {up['repository']}, commit",
        f"`{up['commit']}`, git tree `{up['tree']}`. The script recomputed that tree hash from",
        f"the files it read (`{up['excluded_from_the_tree'][0]}` is not part of it).",
        "",
        "Rules. *exact*: the two stored values are equal. *rounded*: the release value, converted as",
        "the row says, lies within half a unit of the last decimal the independent value is stored",
        "with. Counts and medians in seconds are compared exactly; hours, percentages, ratios and",
        "amounts in million USDT by the rounding rule.",
        "",
        "## Quantities that must agree",
        "",
        f"{summary['equal']} of {summary['must_agree']} are equal.",
        "",
        "| Quantity | Independent: file, field | Value | Release: file, field | Value | Rule | Equal |",
        "|---|---|---|---|---|---|---|",
    ]
    group = None
    for row in record["quantities"]:
        if row["group"] != group:
            group = row["group"]
            lines.append(f"| **{group}** | | | | | | |")
        (left, a), (right, b) = cell(row["independent"]), cell(row["release"])
        lines.append(f"| {row['quantity']} | {left} | {a} | {right} | {b} | {row['rule']} | "
                     f"{'yes' if row['equal'] else 'NO'} |")
    notes = list(dict.fromkeys((row["group"], row["note"]) for row in record["quantities"] if "note" in row))
    if notes:
        lines += ["", "Notes on the rows above:", ""] + [f"- {group}: {note}." for group, note in notes]
    lines += ["", "## Quantities that are not required to agree", "",
              "Each group gives its reason first. The last column says whether the two values coincide",
              "under the rule of the row; it is reported and decides nothing."]
    for item in record["not_required_to_agree"]:
        lines += ["", f"### {item['subject']} ({item['kind']})", "", item["reason"], "",
                  "| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |",
                  "|---|---|---|---|---|---|"]
        for row in item["rows"]:
            (left, a), (right, b) = cell(row["independent"]), cell(row["release"])
            coincide = {True: "yes", False: "no", None: ""}[row.get("coincide")]
            if "release_minus_independent" in row:
                coincide += f" (release less independent: {row['release_minus_independent']})"
            lines.append(f"| {row['quantity']} | {left} | {a} | {right} | {b} | {coincide} |")
    listing = record["earlier_transfer_list"]
    extract, store, beside = listing["extract"], listing["store"], listing["extract_against_store"]
    cap, full = store["row_cap"], listing["full_list_against_extract"]
    lines += [
        "", "## The earlier Ethereum transfer list", "",
        "The per-freeze drain tables of this release were first computed on a list of USDT transfers per address that",
        "a third party had prepared. The full list, with all its columns, is not in this release: the",
        f"pipeline reads `{store['directory']}/`, which the authors fetched from the ledger. The",
        f"independent package holds a reduced extract of the list, `{extract['file']}`: per address,",
        f"the {', '.join(EXTRACT_COLUMNS)} of each row, at most {cap} rows",
        "for an address. The table sets that extract beside the store.",
        "`results/eth_histories_export_comparison.json` sets the full list beside the store.", "",
        "| Quantity | Field of `earlier_transfer_list` | Value |", "|---|---|---|",
        f"| addresses in the extract | `extract.addresses` | {extract['addresses']} |",
        f"| of them with rows | `extract.addresses_with_rows` | {extract['addresses_with_rows']} |",
        f"| rows in the extract | `extract.rows` | {extract['rows']} |",
        f"| addresses holding {cap} rows in the extract | `extract.addresses_at_row_cap` | {extract['addresses_at_row_cap']} |",
        f"| addresses in the store | `store.addresses` | {store['addresses']} |",
        f"| addresses in both | `extract_against_store.addresses_in_both` | {beside['addresses_in_both']} |",
        f"| extract rows found among the first {cap} store rows of the address | "
        f"`extract_against_store.extract_rows_found_in_store` | {beside['extract_rows_found_in_store']} |",
        f"| extract rows not found there | `extract_against_store.extract_rows_not_in_store` | {beside['extract_rows_not_in_store']} |",
        f"| addresses whose extract is the first {cap} store rows, in order | "
        "`extract_against_store.addresses_whose_extract_is_the_first_rows_of_the_store_in_order` | "
        f"{beside['addresses_whose_extract_is_the_first_rows_of_the_store_in_order']} |",
    ]
    if full:
        lines += [
            f"| rows of the full list (`{full['file']}`) | `full_list_against_extract.list_rows` | {full['list_rows']} |",
            "| of them found in the extract on the same columns | "
            f"`full_list_against_extract.list_rows_found_in_extract` | {full['list_rows_found_in_extract']} |",
            "", "The last two rows were measured where the authors' copy of the full list was present,",
            "and are carried over unchanged where it is not.",
        ]
    else:
        lines += ["", "The full list was not present and no earlier record holds its comparison with the extract."]
    return "\n".join(lines) + "\n"


def build(directory):
    """(JSON text, report text) for the independent implementation in `directory`."""
    record = compare(directory)
    return json.dumps(record, indent=1) + "\n", report(record), record


def main(argv):
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        raise SystemExit(f"usage: {Path(__file__).name} [DIRECTORY]")
    directory = locate(argv[0] if argv else None)
    as_json, as_report, record = build(directory)
    (ROOT / OUT_JSON).write_text(as_json)
    (ROOT / OUT_MD).write_text(as_report)
    summary = record["summary"]
    print(f"[done] {OUT_JSON}, {OUT_MD}: read {directory}, tree {record['upstream']['tree']}")
    print(f"       {summary['equal']} of {summary['must_agree']} quantities that must agree are equal; "
          f"{sum(len(g['rows']) for g in record['not_required_to_agree'])} further rows are not required to agree")
    for quantity in summary["unequal"]:
        row = next(r for r in record["quantities"] if r["quantity"] == quantity)
        print(f"  UNEQUAL {quantity}: independent {row['independent']['value']} "
              f"({row['independent']['file']} {row['independent']['field']}), release "
              f"{row['release']['value']} ({row['release']['file']} {row['release']['field']})")
    missing = record["earlier_transfer_list"]["extract_against_store"]["extract_rows_not_in_store"]
    if missing:
        print(f"  UNEQUAL {missing} rows of {EXTRACT} are not in the store")
    return 1 if summary["unequal"] or missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

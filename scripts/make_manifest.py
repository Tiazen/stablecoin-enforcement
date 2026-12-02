#!/usr/bin/env python3
"""Write results/MANIFEST.md: manuscript float -> file -> generator -> result file -> checksum.

The lists below name every data, result and manuscript file of the release; code and tests
ship whole. scripts/make_repro.sh copies exactly the paths printed by --paths, so a file
missing from these lists is missing from the release and not silently unchecked. Checksums,
sizes, float numbers and presence flags are computed at run time.

Usage
  python3 scripts/make_manifest.py             seal: exit 1 while any row is provisional
  python3 scripts/make_manifest.py --refresh   write, report provisional rows, exit 0
  python3 scripts/make_manifest.py --paths     print the listed files and write nothing

A row is `frozen` when its digest equals the digest in the previous manifest and its path is
not listed in results/.writers. A digest that moved, or that was never pinned before, is
`provisional`: a pin taken while a file is still being rewritten records a snapshot and not
a settled value. The settledness test is therefore: refresh, let every writer stop, refresh
again, and require the second run to exit zero with no movement. Equal snapshots establish
byte stability only, not that a generator is correct.

The float table is also written into README.md between its `floats` markers.
"""
import ast
import glob
import hashlib
import os
import re
import sys
from pathlib import Path

OUT = "results/MANIFEST.md"
README = "README.md"
WRITERS = "results/.writers"
LATEX = Path("latex")
ASSETS = "scripts/make_paper_assets.py"


def render_sources():
    """Generated LaTeX file -> result files its call in make_paper_assets.render() is given."""
    tree = ast.parse(Path(ASSETS).read_text())
    names = next(ast.literal_eval(node.value) for node in tree.body
                 if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "ARTEFACTS")
    render = next(node for node in tree.body
                  if isinstance(node, ast.FunctionDef) and node.name == "render")

    def keys(expression, alias):
        """Artefact keys an expression reads, directly or through a local name, in order."""
        found = []
        for node in ast.walk(expression):
            if isinstance(node, ast.Subscript) and getattr(node.value, "id", "") == "artefacts":
                found.append(node.slice.value)
            elif isinstance(node, ast.Name):
                found += alias.get(node.id, [])
        return list(dict.fromkeys(found))

    def file_names(key):
        """Files a key of `files` stands for; a key formatted in a loop matches by pattern."""
        if isinstance(key, ast.Constant):
            return ["latex/" + key.value]
        pattern = "".join(part.value if isinstance(part, ast.Constant) else "*" for part in key.values)
        return sorted(glob.glob("latex/" + pattern))

    alias, sources = {}, {}
    for node in render.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Tuple):
            alias.update({t.id: keys(v, alias) for t, v in zip(node.targets[0].elts, node.value.elts)})
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            alias[node.targets[0].id] = keys(node.value, alias)
    for node in ast.walk(render):
        target = node.targets[0] if isinstance(node, ast.Assign) else None
        if isinstance(target, ast.Subscript) and getattr(target.value, "id", "") == "files":
            for name in file_names(target.slice):
                sources[name] = ["results/" + names[k] for k in keys(node.value, alias)]
    if not sources or not all(sources.values()):
        raise SystemExit(f"{ASSETS}: render() no longer names the artefacts of each file it writes")
    return sources


# Read from the generator, so the table of floats cannot drift from the code that writes them.
FLOAT_SOURCES = render_sources()

# Generated text that is not a float: file -> what it holds.
GENERATED_TEXT = {
    "latex/supp-model-specification.tex": "Model specification, text of the Supplementary Note",
}

SURVEY = "scripts/survey_issuers.py --offline"
TIMING = "scripts/approval_model.py --stage estimate --timing-only"
BALANCES = "scripts/fetch_balances_at_freeze.py"

# (role, file, generator) of every result file the manuscript's numbers come from.
RESULTS = [
    ("Authority audit: evidence tier of every deployment and operation", "results/coalition_audit.json", "scripts/coalition_audit.py"),
    ("Ledger of every role, storage and code read with its block and endpoints", "results/authority_pinned_reads.json", f"{SURVEY} (every mode)"),
    ("Token records at the pinned block", "results/cross_issuer_survey.json", SURVEY),
    ("Delegate-contract records at the pinned block", "results/cross_issuer_aux.json", f"{SURVEY} --aux"),
    ("Freeze workflows, gate logs and paired windows", "results/cross_issuer_windows.json", f"{SURVEY} --windows"),
    ("Tron owner-wallet reading and its event-history argument", "results/cross_issuer_tron.json", f"{SURVEY} --tron"),
    ("Survey report whose quoted reads the audit cites", "results/cross_issuer.md", "scripts/survey_issuers.py output with author-written prose"),
    ("Report of the audit census, compared with the audit by a regression test", "results/coalition_model.md", "author-written report; tests/test_coalition_audit.py reads it"),
    ("Freeze workflows by deployment and first-freeze outcome cross-check", "results/contribution_summary.json", "scripts/contribution_summary.py"),
    ("Proposal windows by year and descriptive lifecycle counts", "results/outputs.json", "scripts/make_outputs.py"),
    ("Approval clocks, gap benchmark and single-split forecasts", "results/timing_model.json", TIMING),
    ("Timing report", "results/timing_model.md", TIMING),
    ("Signer-level approval estimates", "results/approval_signers.csv", TIMING),
    ("Rolling-origin evaluation, six models, roll-back periods, calibration", "results/timing_robustness.json", "scripts/timing_robustness.py"),
    ("Rolling-origin report", "results/timing_robustness.md", "scripts/timing_robustness.py"),
    ("Score difference and interval per rolling period", "results/timing_robustness_periods.csv", "scripts/timing_robustness.py"),
    ("Comparison with BitOK and BlockSec on their own definitions", "results/external_validation.json", "scripts/external_validation.py"),
    ("External-validation report", "results/external_validation.md", "scripts/external_validation.py"),
    ("In-window outflows from complete Transfer logs, with reconciliation", "results/exact_outflows.json", "scripts/exact_outflows.py"),
    ("In-window outflow report", "results/exact_outflows.md", "scripts/exact_outflows.py"),
    ("Balance at the proposal and at the freeze, funds at stake, size classes", "results/balance_at_freeze.json", "scripts/balance_at_freeze.py"),
    ("Balance report", "results/balance_at_freeze.md", "scripts/balance_at_freeze.py"),
    ("First-freeze cumulative incidence with intervals and snapshot verification", "results/lifecycle_survival.json", "scripts/lifecycle_survival.py"),
    ("Lifecycle report", "results/lifecycle_survival.md", "scripts/lifecycle_survival.py"),
    ("Incidence by freeze-year cohort and cross-chain decomposition", "results/lifecycle_by_cohort.json", "scripts/lifecycle_survival.py"),
    ("First-freeze cohort, Ethereum", "results/lifecycle_cohort_ethereum.csv", "scripts/lifecycle_survival.py"),
    ("First-freeze cohort, Tron", "results/lifecycle_cohort_tron.csv", "scripts/lifecycle_survival.py"),
    ("Upstream digests of every generated file", "results/provenance.json", "scripts/check_provenance.py --update"),
]

# (role, file or directory, where it comes from) of every input the offline run reads.
INPUTS = [
    ("Ethereum AddedBlackList events", "data/eth_added.csv", "scripts/fetch_eth_events.py"),
    ("Ethereum RemovedBlackList events", "data/eth_removed.csv", "scripts/fetch_eth_events.py"),
    ("Ethereum DestroyedBlackFunds events", "data/eth_destroyed.csv", "scripts/fetch_eth_events.py"),
    ("Tron blacklist, removal and destruction events", "data/tron_blacklist_events.csv", "scripts/fetch_tron_blacklist_events.py"),
    ("Tron transaction order inside blocks with several events for one address", "data/tron_blacklist_tx_index.csv", "TronGrid block reads; see scripts/lifecycle_order.py"),
    ("Ethereum owner-wallet events with signer and log order", "data/eth_multisig_events.csv", "scripts/approval_model.py --stage fetch"),
    ("Tron owner-wallet events", "data/tron_multisig_events.csv", "scripts/derive_tron_windows.py"),
    ("Tron confirmations, revocations and owner changes", "data/tron_multisig_confirmations.csv", "scripts/approval_model.py --stage fetch"),
    ("Tron freeze windows, one row per freeze", "data/tron_freeze_windows_input.csv", "scripts/derive_tron_freeze_windows.py"),
    ("Sender-filtered Transfer logs inside every Ethereum freeze window", "data/exact_outflows_eth.csv", "scripts/fetch_exact_outflows.py"),
    ("Sender-filtered Transfer logs inside every Tron freeze window", "data/exact_outflows_tron.csv", "scripts/fetch_exact_outflows.py"),
    ("Fetch status and boundary positions of every freeze", "data/exact_outflows_fetch_status.csv", "scripts/fetch_exact_outflows.py"),
    ("TronScan copy of the Tron in-window Transfer logs, for the cross-provider check", "data/exact_outflows_tronscan.csv", "scripts/fetch_exact_outflows.py --verify-tronscan"),
    ("Fetch status of that copy", "data/exact_outflows_tronscan_status.csv", "scripts/fetch_exact_outflows.py --verify-tronscan"),
    ("Entry call of every Ethereum owner-wallet submission", "data/eth_submission_calls.csv", "scripts/fetch_submission_calls.py"),
    ("Entry call of every Tron owner-wallet submission", "data/tron_submission_calls.csv", "scripts/fetch_submission_calls.py"),
    ("Fetch status of the submission calls", "data/submission_calls_fetch_status.json", "scripts/fetch_submission_calls.py"),
    ("Token events outside an owner-wallet execution, with the call that emitted each", "data/token_events_outside_wallet.csv", "scripts/fetch_submission_calls.py"),
    ("Calls of those senders up to the wallet's first executed call on the token", "data/token_owner_calls_before_wallet.csv", "scripts/fetch_submission_calls.py"),
    ("Archive balance reads of every Ethereum freeze, per endpoint", "data/balance_at_freeze/eth_rpc.jsonl.gz", f"{BALANCES} --eth"),
    ("Tron history sums at the two boundaries of every freeze", "data/balance_at_freeze/tron_history.csv", f"{BALANCES} --tron-histories"),
    ("Tron history sums at every destruction", "data/balance_at_freeze/tron_history_at_destroy.csv", f"{BALANCES} --tron-histories"),
    ("Digests and fetch records of the history stores behind those sums", "data/balance_at_freeze/tron_history_meta.json", f"{BALANCES} --tron-histories"),
    ("Head-state balance and blacklist flag of every frozen Tron address", "data/balance_at_freeze/tron_head.jsonl.gz", f"{BALANCES} --tron-head"),
    ("Tron blacklist events later than the event file", "data/balance_at_freeze/tron_events_after_snapshot.csv", f"{BALANCES} --tron-head"),
    ("Read record of those later events", "data/balance_at_freeze/tron_events_after_snapshot.json", f"{BALANCES} --tron-head"),
    ("Incoming Tron transfers between a freeze and the later level its balance is tested against", "data/tron_later_inflows.csv", f"{BALANCES} --tronscan"),
    ("Read status of each of those windows", "data/tron_later_inflows_status.csv", f"{BALANCES} --tronscan"),
    ("Tron histories compared with a second listing, one row per freeze compared", "data/tron_history_completeness.csv", f"{BALANCES} --tronscan"),
    ("Transfers found in only one of the two, if any", "data/tron_history_differences.csv", f"{BALANCES} --tronscan"),
    ("Raw chain responses that fix and verify the lifecycle snapshot blocks", "data/lifecycle_snapshot", "scripts/lifecycle_survival.py --fetch-snapshot"),
    ("Raw responses behind every authority read and gate log", "data/authority/pinned", "scripts/survey_issuers.py (every mode, without --offline)"),
    ("Earlier head-state capture the pinned reads are compared with", "data/authority/unpinned_capture", "frozen copy of the earlier survey files"),
    ("Verified source of the Tron token and of its owner wallet, as the explorer published it", "data/authority/tron_source", "scripts/survey_issuers.py --tron, from the cached explorer response"),
    ("Dated source excerpts of the USDT token and its owner wallet", "data/authority/usdt-source-supplement-2026-09-10.md", "verified-source page excerpts with retrieval record"),
    ("Issuer terms the audit cites: address, dates and checksum of each document, and the cited clauses as short excerpts", "data/terms/snapshots.json", "scripts/coalition_audit.py --excerpts, from the full texts, which are not redistributed"),
    ("Transaction metadata behind the freeze-workflow destinations", "data/tx_cache.json", "scripts/survey_issuers.py --windows"),
    ("BitOK event tables, proposal tables, scripts and licences (third party)", "data/external/bitok", "scripts/external_validation.py --fetch"),
    ("BlockSec figures with the page line each was read from (third party)", "data/external/blocksec", "scripts/external_validation.py --fetch"),
    ("Submission calldata of unexecuted proposals in the BitOK window", "data/external/onchain", "scripts/external_validation.py --fetch"),
    ("Last commit and digest of each event file in the authors' repository", "data/external/our_event_files_git.json", "scripts/external_validation.py --record-git"),
    ("Per-deployment freeze-event censuses", "results/logs", "scripts/survey_issuers.py"),
    ("Transfer histories of the covered Ethereum blacklist addresses, to the end block", "data/eth_histories", "scripts/fetch_eth_histories.py"),
    ("Fetch status of the covered-address histories", "data/eth_histories_status.csv", "scripts/fetch_eth_histories.py"),
    ("Addresses requested for the covered-address histories", "data/eth_histories_spec.csv", "frozen copy; input of scripts/fetch_eth_histories.py"),
    ("Refetched histories of the frozen addresses that list lacks", "data/eth_coverage_gap_history.ndjson", "scripts/fetch_eth_control_history.py"),
    ("Fetch status of those histories", "data/eth_coverage_gap_status.csv", "scripts/fetch_eth_control_history.py"),
    ("Addresses requested for those histories", "data/eth_coverage_gap_spec.csv", "distinct addresses of results/eth_coverage_gap.csv"),
    ("Tron transfers around each freeze window (earlier pull)", "data/tron_drain_transfers.csv", "scripts/fetch_tron_drain.py"),
    ("Address list of the first Tron history fetch", "data/ident_cohort_spec_tron.csv", "frozen copy; input of scripts/fetch_identification_cohort.py"),
    ("Fetch record of the first Tron history store", "data/ident_history_tron_status.csv", "scripts/fetch_identification_cohort.py"),
    ("Address list of the deeper Tron history fetch", "data/drain_balance_spec_tron.csv", "scripts/classify_drain.py, with the first store present"),
    ("Fetch record of the deeper Tron history store", "data/drain_balance_tron_status.csv", "scripts/fetch_identification_cohort.py"),
]

DRAIN = "scripts/classify_drain.py"
OUTPUTS = "scripts/make_outputs.py"

# (role, file, generator) of files the offline run reads or rewrites that no float prints.
SUPPORTING = [
    ("Ethereum freeze windows, one row per freeze", "results/eth_windows_derived.csv", "scripts/derive_eth_windows.py"),
    ("Tron owner-wallet windows, all proposal types", "results/tron_windows_derived.csv", "scripts/derive_tron_windows.py"),
    ("Per-freeze outflow on the row-capped histories, Ethereum", "results/drain_eth_final.csv", "scripts/derive_drain_tables.py"),
    ("Per-freeze outflow on the earlier pull, Tron", "results/drain_tron_final.csv", "scripts/derive_drain_tables.py"),
    ("Outflow scalars and window-length series of those tables", "results/drain_summary.json", "scripts/derive_drain_tables.py"),
    ("Ethereum outflow series by window length", "results/table_drain_eth.csv", "scripts/derive_drain_tables.py"),
    ("Window summary", "results/table_windows.csv", OUTPUTS),
    ("Activity-conditioned outflow gradient", "results/table_gradient.csv", OUTPUTS),
    ("Lifecycle scalars over completed events", "results/table_lifecycle.csv", OUTPUTS),
    ("Lifecycle counts by year", "results/table_lifecycle_by_year.csv", OUTPUTS),
    ("Freeze-to-destruction latency of completed events", "results/eth_burn_latency.csv", OUTPUTS),
    ("Freeze-to-release latency of completed events", "results/eth_unban_latency.csv", OUTPUTS),
    ("Window distribution plot", "latex/fig-windows.pdf", OUTPUTS),
    ("Outflow-gradient plot", "latex/fig-drain-gradient.pdf", OUTPUTS),
    ("Lifecycle latency plot", "latex/fig-lifecycle-data.pdf", OUTPUTS),
    ("Annual blacklist-count plot", "latex/fig-ban-counts.pdf", OUTPUTS),
    ("Window-tail diagnostics", "results/anomaly_diagnostics.json", "scripts/diagnose_anomalies.py"),
    ("Lifecycle tie and ordering record", "results/lifecycle_order.json", "scripts/lifecycle_order.py"),
    ("Outflow classification on the earlier histories", "results/drain_classified.json", DRAIN),
    ("Outflow classification report", "results/drain_classified.md", DRAIN),
    ("Per-freeze classification and balance at submission, Ethereum", "results/drain_classified_eth.csv", DRAIN),
    ("Per-freeze classification and balance at submission, Tron", "results/drain_classified_tron.csv", DRAIN),
    ("Transfer chains between frozen addresses", "results/drain_principal_chains.csv", DRAIN),
    ("Freezes the row-capped histories do not cover", "results/eth_coverage_gap.csv", DRAIN),
    ("Tron balance at submission, kept in place of the raw history store", "results/drain_balance_tron.csv", DRAIN),
    ("Run record of the classification", "results/drain_classified_run.json", DRAIN),
    ("Recovered histories, per freeze", "results/eth_coverage_gap_recovered.csv", "scripts/analyse_coverage_gap.py"),
    ("Recovered-history summary", "results/eth_coverage_gap_recovered.json", "scripts/analyse_coverage_gap.py"),
    ("Balance at the proposal and at the freeze, Ethereum, one row per freeze", "data/eth_balance_at_freeze.csv", "scripts/balance_at_freeze.py"),
    ("Balance at the proposal and at the freeze, Tron, one row per freeze", "data/tron_balance_at_freeze.csv", "scripts/balance_at_freeze.py"),
    ("Agreement of the independent implementation with the result files, quantity by quantity", "results/independent_agreement.json", "scripts/compare_independent.py"),
    ("Agreement report", "results/independent_agreement.md", "scripts/compare_independent.py"),
    ("Retained result file of an analysis the article does not use", "results/temporal_placebo.json", "not regenerated by this release"),
    ("First Ethereum history source, whose full list is not in the release, compared row by row with the fetched histories", "results/eth_histories_export_comparison.json", "scripts/compare_eth_export.py, with that list present"),
]

# Rewritten with a timestamp on every run, so its digest is not a pin.
UNPINNED = {"results/drain_classified_run.json"}

GENERATOR = {path: script for _, path, script in RESULTS}


def manuscript():
    """Source, generated fragments and diagrams, with the float each file holds."""
    held = {row["file"]: row["float"] for row in floats()}
    rows = [("Article source (canonical)", "latex/main.tex", "author-maintained LaTeX"),
            ("Supplementary Note source", "latex/supplement.tex", "author-maintained LaTeX"),
            ("Bibliography", "latex/references.bib", "author-maintained BibTeX"),
            ("Every number printed in the text, as macros", "latex/generated-results.tex", ASSETS)]
    for path in sorted(glob.glob("latex/table-*.tex") + glob.glob("latex/supp-*.tex")):
        if path not in FLOAT_SOURCES:
            raise SystemExit(f"{path}: render() of {ASSETS} does not write it")
        rows.append((GENERATED_TEXT.get(path) or held.get(path, "not used by a float"), path, ASSETS))
    for path in sorted(glob.glob("latex/figures/*.tex")):
        script = ASSETS if path in FLOAT_SOURCES else "author-maintained TikZ diagram"
        rows.append((held.get(path, "not used by a float"), path, script))
    return rows


def floats():
    """Every table and figure of the article and the Supplementary Note, in printed order."""
    rows = []
    for source, prefix in (("main.tex", ""), ("supplement.tex", "S")):
        counters = {"table": 0, "figure": 0}

        def scan(path):
            text = re.sub(r"(?m)^\s*%.*\n", "", path.read_text())
            pattern = r"\\begin\{(table|figure)\*?\}(.*?)\\end\{\1\*?\}|\\input\{([^}]+)\}"
            for match in re.finditer(pattern, text, re.S):
                if match[3]:                              # a section file may hold floats
                    child = LATEX / (match[3] + ".tex")
                    if child.exists():
                        scan(child)
                    continue
                kind, body = match[1], match[2]
                counters[kind] += 1
                name = ("Table " if kind == "table" else "Fig. ") + prefix + str(counters[kind])
                included = re.search(r"\\input\{([^}]+)\}", body)
                rows.append({"float": name, "label": re.search(r"\\label\{([^}]+)\}", body)[1],
                             "file": f"latex/{included[1]}.tex" if included else path.as_posix()})

        scan(LATEX / source)
    return rows


def float_table():
    lines = ["| Float | Label | LaTeX file | Written by | Result file and its generator |",
             "|---|---|---|---|---|"]
    for row in floats():
        sources = FLOAT_SOURCES.get(row["file"])
        if sources:
            written = f"`{ASSETS}`"
            backing = "; ".join(f"`{s}` from `{GENERATOR[s]}`" for s in sources)
        elif "/figures/" in row["file"]:
            written, backing = "TikZ diagram source", "diagram, no data"
        else:
            written, backing = "typed in that file", "text, no data"
        lines.append(f"| {row['float']} | `{row['label']}` | `{row['file']}` | {written} | {backing} |")
    return "\n".join(lines)


def generated_text():
    """One sentence per generated file that is not a float."""
    return "\n".join(
        f"`{path}` ({holds}) is not a float; the same script writes it from "
        + " and ".join(f"`{s}` (`{GENERATOR[s]}`)" for s in FLOAT_SOURCES[path]) + "."
        for path, holds in GENERATED_TEXT.items())


def members(path):
    """The files a listed path stands for: itself, or everything under a directory."""
    if not os.path.isdir(path):
        return [path]
    found = []
    for root, dirs, names in os.walk(path):
        dirs.sort()
        found += [os.path.join(root, n) for n in sorted(names) if not n.startswith(".")]
    return found


def file_digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def digest(path):
    """A file's digest, or the directory digest scripts/check_provenance.py also uses."""
    if not os.path.isdir(path):
        return file_digest(path)
    h = hashlib.sha256()
    for member in members(path):
        h.update(os.path.relpath(member, path).encode() + b"\0")
        h.update(file_digest(member).encode() + b"\n")
    return h.hexdigest()[:16]


def human(n):
    for unit in ("B", "K", "M"):
        if n < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.1f}G"


def size(path):
    files = members(path)
    total = human(sum(os.path.getsize(f) for f in files))
    return f"{total} in {len(files)} files" if os.path.isdir(path) else total


def load_active():
    """Paths being rewritten right now. One path per line, `#` comments."""
    if not os.path.exists(WRITERS):
        return set()
    out = set()
    for line in open(WRITERS):
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line)
    return out


def load_prev():
    """Digests pinned by the previous manifest: only a diff can see a mid-write pin."""
    if not os.path.exists(OUT):
        return {}
    with open(OUT) as f:
        return dict(re.findall(r"\| `([^`]+)` \| `[^`]+` \| `([0-9a-f]{16})`", f.read()))


PREV = load_prev()
ACTIVE = load_active()
PROVISIONAL: set = set()
NOW: dict = {}


def rows(entries):
    out = []
    for label, path, script in entries:
        if not os.path.exists(path):
            out.append((label, path, script, "—", "—", "absent"))
            PROVISIONAL.add(path)
            continue
        if path in UNPINNED:
            out.append((label, path, script, "—", size(path), "rewritten every run, not pinned"))
            continue
        dg = NOW[path] = digest(path)
        if path in ACTIVE:
            status = "provisional, being rewritten"
        elif path not in PREV:
            status = "provisional, first pin not yet reproduced"
        elif PREV[path] != dg:
            status = "provisional, digest moved since the previous manifest"
        else:
            status = "frozen"
        if status != "frozen":
            PROVISIONAL.add(path)
        out.append((label, path, script, dg, size(path), status))
    return out


def table(entries, head):
    lines = [f"| {head} | File | Generator or source | sha256 (first 16) | Size | Status |",
             "|---|---|---|---|---|---|"]
    for label, path, script, dg, sz, status in rows(entries):
        lines.append(f"| {label} | `{path}` | `{script}` | `{dg}` | {sz} | {status} |")
    return "\n".join(lines)


def title():
    return re.search(r"\\title\{([^{}]+)\}", (LATEX / "main.tex").read_text())[1]


def availability():
    """Where the repository and its archive are, from the two macros the article prints."""
    text = (LATEX / "ieee-access/availability.tex").read_text()
    url, doi = (re.search(r"\\newcommand\{\\%s\}\{([^{}]*)\}" % name, text)[1].strip()
                for name in ("RepositoryURL", "ArchiveDOI"))
    where = f"This repository is public at <{url}>." if url else "The repository address is not set yet."
    archived = (f"The release used for the article is archived under the DOI [{doi}](https://doi.org/{doi})."
                if doi else "The release used for the article receives its DOI when it is archived.")
    return f"{where}\n{archived}"


def sync_readme(blocks):
    """Keep the README's generated blocks equal to what the manuscript source gives."""
    if not os.path.exists(README):
        return
    text = new = open(README).read()
    for name, block in blocks.items():
        new = re.sub(rf"(<!-- {name} -->\n).*?(<!-- /{name} -->)",
                     lambda m: m[1] + block + "\n" + m[2], new, flags=re.S)
    if new != text:
        with open(README, "w") as f:
            f.write(new)
        print(f"-> {README} (title, addresses and float table)")


def main():
    if "--paths" in sys.argv:
        listed = [p for _, p, _ in manuscript() + RESULTS + INPUTS + SUPPORTING]
        print("\n".join(m for path in listed for m in members(path)))
        return 0

    block = float_table()
    body = f"""# MANIFEST

Manuscript: *{title()}*.

Every data and result file of the release and the canonical manuscript source are listed
here with the script that writes each. Regenerate everything with
`bash scripts/run_all.sh --offline`; that run ends by
refreshing this file. Checksums are SHA-256 truncated to 16 hexadecimal characters; a
directory has one checksum over the sorted relative paths and contents of its files.

A `frozen` row has the same digest as in the previous manifest. A `provisional` row is new
or has moved; refresh again once nothing is being written and require
`python3 scripts/make_manifest.py` to exit zero. Equal digests show that bytes are stable.
They do not show that a generator is correct or that an input is complete: the offline run,
`scripts/check_provenance.py`, `scripts/make_paper_assets.py --check` and the regression
tests are the separate checks for that.

## Tables and figures

{block}

`{ASSETS}` writes each generated file from the result files named in its row and writes
`latex/generated-results.tex`, the macros behind every number in the text;
`python3 {ASSETS} --macro-table` lists each macro with its result file and field.
{generated_text()}

## Manuscript source and generated fragments

{table(manuscript(), "Holds")}

`latex/ieee-access/` holds the same article as built in the journal's format: its text, the
Data and Code Availability and Acknowledgment sections, which `latex/main.tex` also reads,
and copies of the fragments above. Those files are a build of the rows above and are not
listed separately.

## Result files

{table(RESULTS, "Role")}

## Inputs and caches

{table(INPUTS, "Role")}

DATA.md says how each input was obtained, how to refetch it, and which inputs are too large
to ship.

## Supporting files

{table(SUPPORTING, "Role")}

The offline run reads or rewrites these files, and no table or figure prints them directly.
The last row is a result file no script in this release regenerates.

## Independent implementation

`independent/` is not listed above. It holds the tracked files of one earlier commit of the
public repository, moved there unchanged, and `independent/NOTE.md`, which says what it is. The commit and
the git tree hash are under `upstream` in `results/independent_agreement.json`, and the
checksum of every file the comparison read is under `inputs_sha256` there;
`independent/data/MANIFEST.json` is that implementation's own list of its data files.
"""
    with open(OUT, "w") as f:
        f.write(body)
    print(f"-> {OUT}")
    sync_readme({"title": f"*{title()}*", "archive": availability(), "floats": block})

    # A refresh that races a writer pins a torn state and still self-audits clean, because
    # the audit and the pin read the same bytes; only this diff makes it visible.
    moved = sorted(p for p in NOW if p in PREV and PREV[p] != NOW[p])
    added = sorted(p for p in NOW if p not in PREV)
    for p in moved:
        print(f"   moved:  {p}  {PREV[p]} -> {NOW[p]}")
    for p in added:
        print(f"   new:    {p}  {NOW[p]}")
    if not moved and not added:
        print("   no digest moved since the previous manifest")
    for p in sorted(p for p in PROVISIONAL if not os.path.exists(p)):
        print(f"   absent: {p}")

    if PROVISIONAL:
        print(f"\nWARN {len(PROVISIONAL)} file(s) are provisional or missing, not frozen:")
        for p in sorted(PROVISIONAL):
            print(f"   provisional: {p}")
        if ACTIVE:
            print(f"   ({len(ACTIVE)} path(s) listed as being rewritten in {WRITERS})")
        if "--refresh" in sys.argv:
            print("RESULT refreshed, NOT SEALED — provisional rows above; run without "
                  "--refresh to gate on them")
            return 0
        print("RESULT NOT SEALED — refresh again once every writer has stopped; a seal "
              "requires no movement and no active writer")
        return 1
    print("\nRESULT sealed — every listed file exists and matches its previous pin")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

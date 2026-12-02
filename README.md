# Code, data and results of the IEEE Access article

<!-- title -->
*Measuring Stablecoin Enforcement: Authority, Approval Performance and Post-Freeze Outcomes*
<!-- /title -->

by Artem Barger, Georgi Danilov, Vladimir Gorgadze and Nezer J. Zaidenberg.

<!-- archive -->
This repository is public at <https://github.com/Tiazen/stablecoin-enforcement>.
The release used for the article receives its DOI when it is archived.
<!-- /archive -->

This repository holds the analysis code, the input data and provider-response caches, the
result files and the manuscript source of the article. Once the Python packages are
installed, one command regenerates every data table, the data figure and every reported
number of the article and of its Supplementary Note from the inputs shipped here, without
network access. The diagrams and the one table of text are typed sources and hold no
data.
This file says how to run it and where each table
and figure comes from; [DATA.md](DATA.md) says what each input is, how it was obtained and
what cannot be rebuilt from this repository alone.

The article states the findings. This file does not restate them: every number is in a
result file under `results/`, and `python3 scripts/make_paper_assets.py --macro-table`
prints each number of the text with the result file and field it is read from.

## Reproduce

Python 3.10 is required (checked with CPython 3.10.6); the pinned package versions are in
[requirements.txt](requirements.txt).

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
bash scripts/run_all.sh --offline
```

`pip install` downloads the packages and needs network access once. After that the run
uses no network access and no API key. It takes a few minutes of wall-clock time on a
12-core laptop (Apple M2 Max); the rolling forecast evaluation, the bootstrap intervals
of the lifecycle estimates, the approval model, the drain classification, the regression
tests and the balances take most of it. Each step prints its duration, and the full
output of every step goes to `results/run_logs/`.

The run ends with one line per step and a result line:

```
OK       re-pin upstream digests  0s
OK       refresh results/MANIFEST.md  0s

RESULT   all required steps completed
log      results/run_logs/run-<UTC time>.log
```

Any other result line, or a step marked `FAILED` or `MISSING`, means the run did not
reproduce the results; the exit status is then non-zero.

After a run from an unmodified copy, `git status` shows the following files as changed
and no others. `results/drain_classified_run.json` carries the time of the run.
`results/drain_classified.json` and its report `results/drain_classified.md` lose the
fields that need history stores too large to ship; DATA.md lists them. No table, figure
or number of the article reads those fields. `results/provenance.json` and
`results/MANIFEST.md` then record the new digests of those files.

### What the command runs

| Stage | Steps | Writes |
|---|---|---|
| derive | pair every blacklisting with its wallet proposal on both chains; per-freeze transfer tables | `results/eth_windows_derived.csv`, `data/tron_freeze_windows_input.csv`, `results/drain_*_final.csv` |
| analyse | window statistics; lifecycle ordering; drain classification; coverage-gap recovery of the earlier Ethereum transfer source; in-window outflows from complete Transfer logs; balances at the proposal and at the freeze, with the checks of the Tron balances; first-freeze incidence with intervals and cohorts; authority reads replayed at the pinned block; authority audit; freeze workflows; distribution diagnostics; approval model; call types of the wallet proposals and the token events outside the wallet, rebuilt only where their response cache is present and read as shipped otherwise; rolling forecast evaluation with call types; external validation; comparison with the independent implementation under `independent/` | the result files of the table below and their reports, the per-freeze balance tables `data/{eth,tron}_balance_at_freeze.csv`, and `results/independent_agreement.{json,md}` |
| outputs | tables, the generated figure, the model specification of the Supplementary Note and the macros of every number in the text | `latex/table-*.tex`, `latex/figures/rolling-scores.tex`, `latex/supp-model-specification.tex`, `latex/generated-results.tex` |
| verify | regression tests; check that the generated LaTeX equals what the result files give; pinned values; event-coverage checks; upstream digests; manifest | `results/provenance.json`, `results/MANIFEST.md` |

`bash scripts/run_all.sh --help` lists the options, including `--stage NAME` to run one
stage. To check the manuscript fragments without rerunning the analyses:

```sh
python3 scripts/make_paper_assets.py --check
python3 scripts/verify_paper.py
```

## Tables and figures

Each row gives the LaTeX file a table or figure is read from, the script that writes that
file, and the result file with the script that computes it. The offline run regenerates
every data table, the data figure and every reported number. The rows whose
"Written by" column reads `TikZ diagram source` are schematic drawings with no data, and
the row that reads `typed in that file` is a table of text; the run does not write
those. Numbers follow the article; `S` marks the Supplementary Note.
`scripts/make_manifest.py` rewrites this table from the manuscript source on every run.

<!-- floats -->
| Float | Label | LaTeX file | Written by | Result file and its generator |
|---|---|---|---|---|
| Fig. 1 | `fig:study` | `latex/figures/study-map.tex` | TikZ diagram source | diagram, no data |
| Table 1 | `tab:audit` | `latex/table-transfer-gates.tex` | `scripts/make_paper_assets.py` | `results/coalition_audit.json` from `scripts/coalition_audit.py` |
| Fig. 2 | `fig:usdt-route` | `latex/figures/usdt-control-path.tex` | TikZ diagram source | diagram, no data |
| Table 2 | `tab:workflows` | `latex/table-workflows.tex` | `scripts/make_paper_assets.py` | `results/contribution_summary.json` from `scripts/contribution_summary.py`; `results/coalition_audit.json` from `scripts/coalition_audit.py` |
| Fig. 3 | `fig:notice` | `latex/figures/notice-timeline.tex` | TikZ diagram source | diagram, no data |
| Table 3 | `tab:validation` | `latex/table-validation.tex` | `scripts/make_paper_assets.py` | `results/external_validation.json` from `scripts/external_validation.py` |
| Table 4 | `tab:windows-year` | `latex/table-windows-year.tex` | `scripts/make_paper_assets.py` | `results/outputs.json` from `scripts/make_outputs.py` |
| Table 5 | `tab:gaps` | `latex/table-gaps.tex` | `scripts/make_paper_assets.py` | `results/timing_model.json` from `scripts/approval_model.py --stage estimate --timing-only` |
| Table 6 | `tab:sixmodel` | `latex/table-sixmodel.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table 7 | `tab:calltype` | `latex/table-calltype.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table 8 | `tab:periods` | `latex/table-periods.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Fig. 4 | `fig:rolling` | `latex/figures/rolling-scores.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table 9 | `tab:calibration` | `latex/table-calibration.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table 10 | `tab:outflows` | `latex/table-outflows.tex` | `scripts/make_paper_assets.py` | `results/exact_outflows.json` from `scripts/exact_outflows.py`; `results/timing_model.json` from `scripts/approval_model.py --stage estimate --timing-only` |
| Table 11 | `tab:atstake` | `latex/table-atstake.tex` | `scripts/make_paper_assets.py` | `results/balance_at_freeze.json` from `scripts/balance_at_freeze.py` |
| Fig. 5 | `fig:first-outcome` | `latex/figures/first-freeze-outcomes.tex` | TikZ diagram source | diagram, no data |
| Table 12 | `tab:cohorts` | `latex/table-cohorts.tex` | `scripts/make_paper_assets.py` | `results/lifecycle_by_cohort.json` from `scripts/lifecycle_survival.py` |
| Table 13 | `tab:lifecycle` | `latex/table-lifecycle.tex` | `scripts/make_paper_assets.py` | `results/lifecycle_survival.json` from `scripts/lifecycle_survival.py`; `results/lifecycle_by_cohort.json` from `scripts/lifecycle_survival.py` |
| Table 14 | `tab:bysize` | `latex/table-bysize.tex` | `scripts/make_paper_assets.py` | `results/lifecycle_by_cohort.json` from `scripts/lifecycle_survival.py` |
| Table 15 | `tab:verification` | `latex/ieee-access/acknowledgment.tex` | typed in that file | text, no data |
| Fig. S1 | `fig:routes` | `latex/figures/control-routes.tex` | TikZ diagram source | diagram, no data |
| Table S1 | `tab:audit-matrix` | `latex/table-supp-authority-matrix.tex` | `scripts/make_paper_assets.py` | `results/coalition_audit.json` from `scripts/coalition_audit.py` |
| Table S2 | `tab:tron-write-sites` | `latex/table-supp-tron-write-sites.tex` | `scripts/make_paper_assets.py` | `results/authority_pinned_reads.json` from `scripts/survey_issuers.py --offline (every mode)` |
| Table S3 | `tab:blocksec-differences` | `latex/table-supp-blocksec-differences.tex` | `scripts/make_paper_assets.py` | `results/external_validation.json` from `scripts/external_validation.py` |
| Table S4 | `tab:bitok-windows` | `latex/table-supp-bitok-windows.tex` | `scripts/make_paper_assets.py` | `results/external_validation.json` from `scripts/external_validation.py` |
| Table S5 | `tab:models` | `latex/table-supp-models.tex` | `scripts/make_paper_assets.py` | `results/timing_model.json` from `scripts/approval_model.py --stage estimate --timing-only` |
| Table S6 | `tab:native-rolling` | `latex/table-supp-native-rolling.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table S7 | `tab:fit-resolution` | `latex/table-supp-fit-resolution.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table S8 | `tab:calltype-periods` | `latex/table-supp-calltype-periods.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table S9 | `tab:refit-eth` | `latex/table-supp-refit-eth.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table S10 | `tab:refit-tron` | `latex/table-supp-refit-tron.tex` | `scripts/make_paper_assets.py` | `results/timing_robustness.json` from `scripts/timing_robustness.py` |
| Table S11 | `tab:cohort-tests` | `latex/table-supp-cohort-tests.tex` | `scripts/make_paper_assets.py` | `results/lifecycle_by_cohort.json` from `scripts/lifecycle_survival.py` |
| Table S12 | `tab:bysize-blocks` | `latex/table-supp-bysize-blocks.tex` | `scripts/make_paper_assets.py` | `results/lifecycle_by_cohort.json` from `scripts/lifecycle_survival.py` |
| Table S13 | `tab:decomposition` | `latex/table-supp-decomposition.tex` | `scripts/make_paper_assets.py` | `results/lifecycle_by_cohort.json` from `scripts/lifecycle_survival.py` |
<!-- /floats -->

Numbers quoted in the running text are macros in `latex/generated-results.tex`, written
by `scripts/make_paper_assets.py` from the same result files.
[results/MANIFEST.md](results/MANIFEST.md) lists every data, result and manuscript file
with its generator and checksum.

## Two levels of reproduction

**Regenerated from the shipped data and caches.** Everything the article reports: the
pairing of blacklistings with proposals, the window statistics, the comparison with the
two external measurements, the approval model and the rolling forecast evaluation, the
in-window outflows, the balances at the proposal and at the freeze, the lifecycle
estimates with their intervals and cohorts, the authority audit with the block and date
of every read, and every data table, the data figure and every reported number. The
schematic drawings and the table of text are typed sources. The offline run recomputes these
from the event logs, Transfer logs, balance reads and provider-response caches under
`data/` and `results/logs/`. Offline means after the packages of
`requirements.txt` are installed; installing them is the one step that needs the network.

**Needs a refetch or the larger histories.** The offline run does not rebuild the items
below. DATA.md names every file concerned and gives the command that refetches it.

- *The inputs themselves.* The event logs, the in-window Transfer logs, the balance reads,
  the submission calls and the caches are shipped as they were fetched. Rebuilding them
  means querying the providers again, with an API key where DATA.md names one.
- *Raw provider responses.* The responses behind the in-window Transfer logs, behind the
  submission calls and behind the second-provider checks of the Tron balances are not
  shipped; the tables built from them are, with their fetch status.
- *Tron balances.* No balance read at a past block was attempted on Tron
  (`method.tron.historical_read` in `results/balance_at_freeze.json`). The probes of
  contract state recorded in `results/authority_pinned_reads.json` obtained no read at a
  past block through the documented interface and the tested endpoints
  (`tron.historical_read_probe_summary`); that does not show that no service could serve
  one. Each Tron balance at the freeze is reconstructed from the transfer history of its
  address. Those address histories are not shipped. The offline run computes the balances
  from shipped per-address sums over the histories and reads the shipped comparison of
  the histories with a second provider; the sums and the comparison themselves can be
  rebuilt only with the histories present.
- *History-dependent fields of the drain classification.* They need the same Tron
  address histories. The article does not use them.

## Snapshot blocks

The article's numbers hold for stated blocks, which are recorded in the result files and
printed in the article's tables:

- lifecycle follow-up ends, per chain, at `snapshot_block` in
  `results/lifecycle_survival.json`, with the block hash, time, selection rule and the
  comparison of the event files with the chain under `snapshot_verification`;
- every Ethereum role, storage and code read of the authority audit is taken at
  `ethereum.block` in `results/authority_pinned_reads.json`, and is repeated at the
  blocks under `ethereum.repeated_at`;
- no read of the Tron owner wallet at a past block was obtained (same file,
  `tron.historical_read_obtained`, with the probes under `tron.historical_read_probes`):
  its reading is bracketed by `tron.block_before` and `tron.block_after`, with the
  event-history argument under `tron.unchanged_since_snapshot`; its configuration at the
  block under `tron.reconstruction.block` is derived from the creation transactions and
  the governance events up to that block;
- the freeze censuses of all surveyed deployments end at one Ethereum block,
  `workflow.freeze_population.census_block` in `results/contribution_summary.json`; the
  freeze events between that block and the pinned read block are counted per deployment
  under `workflow.freeze_population.later_events_to_pinned_block` and are not added.

## Build the article

`latex/main.tex` (article) and `latex/supplement.tex` (Supplementary Note) compile as
shipped with a current TeX Live that has TikZ, PGFPlots, EB Garamond and the IEEEtran
bibliography style:

```sh
cd latex
latexmk -norc -pdf -interaction=nonstopmode -halt-on-error main.tex
latexmk -norc -pdf -interaction=nonstopmode -halt-on-error supplement.tex
```

`latexmk` writes the PDFs and its logs next to the sources: `latex/main.log` and
`latex/supplement.log`. To check a build, run in `latex/`:

```sh
grep -E 'LaTeX Error|undefined references|Citation .* undefined|Reference .* undefined|Overfull|Float too large' main.log supplement.log
```

It prints nothing when every reference and citation resolved, no line is overfull and no
float is too large for its page.
The logs of the authors' own builds are not in this repository.

`latex/ieee-access/` holds the same article as built in the journal's format: `main.tex`
with the abstract and body cut from `latex/main.tex`, the author block, and copies of the
tables, figures, macros and bibliography. Compiling that version needs the journal's LaTeX
template, which is not redistributed here. Unpack the class, bibliography style, font and
logo files of
<https://ieeeaccess.ieee.org/wp-content/uploads/2026/05/ACCESS_latex_template_20260513-1-1.zip>
(SHA-256 `60c7efc9db8ac9e8bdb31c550ad4e03cb6f258a878ececc0bc690b6203e45a67`) next to
`latex/ieee-access/main.tex`, and add the author portraits the biographies include.

[paper.md](paper.md) is a text companion generated from `latex/main.tex` by
`python3 scripts/export_paper.py` (needs Pandoc). The PDF is the authority for diagrams,
table layout and equation numbers.

## Layout

| Path | Holds |
|---|---|
| `scripts/` | analysis, fetch and verification code; `run_all.sh` runs it in order |
| `tests/` | regression tests, run by `scripts/verify_paper.py` |
| `data/` | event logs of both chains, in-window Transfer logs, the earlier per-address transfer histories, balance reads and the checks of the Tron balances, provider-response caches, external comparison files, and references to the issuers' terms with the cited clauses as short excerpts (the full texts are not redistributed) |
| `results/` | result files, their reports, the per-deployment event files and the manifest |
| `latex/` | manuscript source, generated tables and figures |
| `independent/` | An independent, compact implementation of the reconstruction, the pairing, the gap benchmark, the Ethereum outflow and the first-outcome counts, written by one of the authors for the submitted version of the article; its files are those of the earlier commit of the public repository that [independent/NOTE.md](independent/NOTE.md) names, moved into this directory unchanged, and the note says how to run it and where it differs from the revised article. The offline run compares the quantities it shares with this repository and writes the table to [results/independent_agreement.md](results/independent_agreement.md). |
| `.gitleaks.toml` | configuration of the secret scanner gitleaks for this repository: every default rule, and narrow exceptions for public contract addresses and source checksums on lines of a stated shape in named files |
| `.gitattributes` | one rule that makes git store and check out every file byte for byte, because the checksums of the manifest are of those bytes |

## Licence

The code and the authors' data and result files are under the MIT License. Third-party
files keep their own terms; [LICENCE](LICENCE) lists them, and DATA.md says where each
came from. `independent/` keeps the `LICENSE` file it came with, the same MIT terms in the
name of the same authors; [LICENCE](LICENCE) remains the licence file of this repository.

# Note on this directory

This directory is not part of the pipeline in the repository root. It is an independent,
compact implementation, written by one of the authors, of the reconstruction of the wallet
proposals, the pairing of blacklist events with proposals, the approval-gap benchmark, the
Ethereum in-window outflow and the counts of first outcomes, as they stood in the submitted
version of the article. Every file here except this note is copied unchanged from
<https://github.com/Tiazen/stablecoin-enforcement> at commit
`f2f901f1825e9adc6e86fc3c56dada769477ecfe`. `README.md`, `DATA.md` and `LICENSE` in this
directory are that repository's own files; this note is not.

The article was revised after this implementation was written. The numbers of the revised
article come from the pipeline in the repository root (`bash scripts/run_all.sh --offline`
there), not from this directory. Where the two differ, the root pipeline is the article's.

## What agrees

[../results/independent_agreement.md](../results/independent_agreement.md) lists every
quantity that this implementation and the root pipeline compute on the same definition, with
both values and the file and field each comes from: the counts of the wallet reconstruction,
the pairing and the median window, the approval-gap benchmark, the Ethereum outflow from
complete Transfer logs and the counts of first outcomes. It then lists the quantities that are
not required to agree, each with the reason. `python3 scripts/compare_independent.py`, run
from the repository root and part of the offline run, rewrites that table from the files under
`outputs/tables/` here. It first checks that the files of this directory are those of the
commit above, and stops if they are not.

## What the revised article does not use, and where this directory differs from it

**Withdrawn analyses.** The temporal-placebo diagnostic (`enforcement/analysis/placebo.py`,
`outputs/tables/placebo.json`) and the conditional first-outflow model
(`enforcement/analysis/conditional.py`, `outputs/tables/conditional.json`) were withdrawn in
the revised article, and the article does not rely on them. They are here, unchanged, only
because this directory is a copy of the other repository. `README.md` and `targets.json` in
this directory still describe them as results.

**Outflow.** `outputs/tables/outflow.json` holds the outflow in the blocks `complete_logs`
and `export_split`. The first is the one that agrees with the revised article. The second
rebuilds the figures of the submitted version, which rested on a third-party export capped
per address and on histories fetched again for the addresses that export lacks, and it adds a
count-based upper endpoint. The revised article reports neither the split nor the endpoint. It
reports the outflow from complete Transfer logs on both chains; this directory has no outflow
for Tron.

**Earlier transfer list.** `data/raw/eth/export_extract.json.gz` is a reduced extract of that
third-party list: for each address the block, time, sender, recipient and value of each row,
up to the list's cap of rows per address. It is here because it is part of this
implementation as published. The pipeline in the repository root does not read it and does
not redistribute the full list, with all its columns; it reads its own store of the same
transfers, fetched from the ledger (`../data/eth_histories/`).
`../results/eth_histories_export_comparison.json` sets the full list beside that store, and
the last section of [../results/independent_agreement.md](../results/independent_agreement.md)
sets this extract beside the store and beside the full list.

**Forecast evaluation.** `outputs/tables/forecast.json` and the figure under
`outputs/figures/` evaluate the lognormal baseline `B0` and the signer-level models `Q1` to
`Q5` of the submitted version, and `targets.json` assigns the pooled Ethereum difference
between `B0` and `Q4` to the abstract. The revised article adds a baseline by the call type
known at submission, calls the evaluation exploratory, and reports that this added baseline
has the highest pooled score on both wallets; its abstract no longer states the difference
between `B0` and `Q4`. The fitted values of the two implementations are close and not
identical.

**Authority audit.** `data/authority/coalition_matrix.json` records the transfer gate of USDT
on Tron with tier `B`, a read kept in a report. The revised article states that no read of the
Tron owner wallet at a past block was obtained, gives its configuration as reconstructed at a
stated block from the creation transactions and the governance events, and marks it with a
tier of its own, `R`. The counts of deployments and cells are the same on both sides.

**Blocks and the end of follow-up.** The constant `ISSUER_CUTOFF_BLOCK` of
`enforcement/config.py`, at which the freeze censuses of the other issuers end here, is not the
census block of the revised article (`workflow.freeze_population.census_block` in
`../results/contribution_summary.json`). The first-outcome analysis here ends follow-up of
both chains at one timestamp, `LIFECYCLE_CUTOFF`; the revised article ends it at one snapshot
block per chain, the last block of a day in Coordinated Universal Time. The counts of first
outcomes are the same under both. `DATA.md` in this directory describes the cutoffs of this
implementation only.

**Freeze transactions by issuer.** `outputs/tables/batching.json` inspects the destination of
a capped number of transactions per deployment (`CHECK_LIMIT` in
`enforcement/fetch/issuers.py`), has a row without events for FDUSD and no row for USDY. The
table of the revised article inspects every freeze transaction, has a row for USDY and none
for FDUSD.

**First outcomes.** `outputs/tables/lifecycle.json` gives one pooled one-year estimate per
chain and outcome, and `targets.json` assigns the share of addresses with neither outcome to
the abstract. The revised article takes as its headline the proportions observed among
addresses frozen at least a year before the snapshot, by freeze year and by size, and prints
the pooled estimates for comparison only.

**Expected values.** `targets.json` holds values of the submitted version, and its `where`
fields use the section, table and figure numbers of that version, which are not those of the
revised article. Entries marked `known_gap` are values of the submitted version that this
implementation itself does not reproduce.

## Running it

From this directory, with [uv](https://docs.astral.sh/uv/) installed:

```sh
uv sync
uv run python -m enforcement analyze
```

`uv sync` downloads the packages pinned in `uv.lock` and needs network access once.
`analyze` reads files under `data/` only and needs no key and no network. `.env.example`
lists the names of the keys that the separate `fetch` command reads and holds no value.

On a fresh checkout that command stops with exit status 1: it reports target `T5-ETH-4` of
`targets.json` as `DIFFERS` (expected -0.0883, obtained -0.0783), and it skips one step,
printing `SKIPPED: input missing`, for a history file that is not in the repository
(`data/raw/eth/histories.json.gz`). The pipeline in the repository root does not run that
command.

In detail, as observed in a run of this copy with the Python version that `pyproject.toml`
requires and the packages of `uv.lock`, on macOS on Apple silicon:

- It compares the data files with `data/MANIFEST.json` first. It prints `absent` for the
  history files that `DATA.md` lists as not in git, and `CHANGED` for the uncompressed JSON
  files, followed by a warning, and continues. The checksums in `data/MANIFEST.json` are
  those of copies with CRLF line endings, while `.gitattributes` here stores these files with
  LF; converted to CRLF, each file has the listed checksum and size.
- It rewrites the tables under `outputs/tables/`, both files under `outputs/figures/` and
  `data/authority/coalition_audit.json` in place. The step of the withdrawn temporal-placebo
  diagnostic needs the absent history files: the command prints `SKIPPED: input missing` for
  it and leaves `outputs/tables/placebo.json` as shipped.
- Every rewritten table came out byte for byte as shipped except `outputs/tables/forecast.json`:
  refitting the models gave other parameter values, and the figure files changed with it.
- It ends by comparing the tables with `targets.json`, and exits with a non-zero status when
  an entry is reported as `DIFFERS` or `MISSING`. In that run an entry of the forecast table
  was reported as `DIFFERS`, so the status was non-zero.

A run changes files of this directory. The comparison in the repository root reads the
shipped tables and refuses a changed directory; `git status independent/` in the repository
root shows what a run changed, and `git checkout -- independent/` restores it.

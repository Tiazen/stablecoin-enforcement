# Data: what ships, where it came from, and what the offline run cannot rebuild

[README.md](README.md) gives the command that regenerates the article's results.
This file describes the inputs behind that command. For every input it gives the script
that fetched it, so that a reader with provider keys can fetch it again. It then lists
what the offline run does not rebuild, because rebuilding it needs data that is not in
this repository. [results/MANIFEST.md](results/MANIFEST.md) lists every file with its
checksum.

No count, size or date is typed into this file. Where one matters, the text names the
file and field that holds it.

## 1. What the offline run regenerates

`bash scripts/run_all.sh --offline` reads only files in this repository and rewrites:

- the pairing of blacklistings with wallet proposals (`results/eth_windows_derived.csv`,
  `data/tron_freeze_windows_input.csv`) and the per-freeze transfer tables;
- every result file in the "Result files" table of the manifest except the two reports
  named in section 3, among them the ones the
  article's tables and figures are built from: `results/outputs.json`,
  `results/external_validation.json`, `results/timing_model.json`,
  `results/timing_robustness.json`, `results/exact_outflows.json`,
  `results/balance_at_freeze.json`, `results/lifecycle_survival.json`,
  `results/lifecycle_by_cohort.json`, `results/coalition_audit.json`,
  `results/authority_pinned_reads.json` and `results/contribution_summary.json`;
- the per-freeze balance tables `data/eth_balance_at_freeze.csv` and
  `data/tron_balance_at_freeze.csv`, from the cached reads and tables in
  `data/balance_at_freeze/` and the Tron check tables under `data/` (section 2, "Balances
  at the proposal and at the freeze");
- the survey files `results/cross_issuer_{survey,aux,windows,tron}.json` and the
  per-deployment event files under `results/logs/`, replayed from the cached provider
  responses in `data/authority/pinned/`; a request that is not in the cache stops the run;
- the generated LaTeX: `latex/generated-results.tex`, `latex/table-*.tex`,
  `latex/figures/rolling-scores.tex` and `latex/supp-model-specification.tex`;
- the comparison with the independent implementation, `results/independent_agreement.json`
  and its report (section 2, "Data of the independent implementation").

A second run rewrites the same bytes, with one exception by design:
`results/drain_classified_run.json` holds the time of the run.

Two blocks of `results/timing_robustness.json` are sensitivity analyses and not primary
results, and the file says so where it holds them. Under
`chains.<chain>.resolution_sensitivity` three models are fitted again at other bin widths
and scored at the width of each fit, beside the original fits scored at that width;
`status` states what was and was not refitted, and `sets` holds the rows per set of
periods. Under `chains.<chain>.rollback.moving_block_ranges` the roll-back score
differences get ranges from a moving-block resampling, with its `rule` and
`assumptions`; `rollback_interval_label` states what the roll-back intervals of the file
do and do not cover.

The run was repeated in a fresh virtual environment, in a copy of this repository placed
outside the authors' working tree. It rewrote every file above byte for byte, except the
drain-classification files described in section 3.

Equal output shows that the code, applied to the shipped inputs, gives the shipped
results. It does not show that an input is complete or that a model is right. For
completeness of the inputs see section 4.

## 2. Inputs, and how to fetch each again

All inputs are shipped as they were fetched. Fetching needs network access and, where the
last column says so, a provider key in the environment or in `.env.local`
(`ETHERSCAN_API_KEY`, `TRONGRID_API_KEY`); no key is in this repository. A new fetch reads
the chain as it is on that day. Ledger history does not change, so a fetch bounded by the
blocks of section 4 returns the same records. A fetch that runs to the chain head
returns later events as well and so changes the population the article describes.

### Event logs and wallet records

| File | Fetched by | Key |
|---|---|---|
| `data/eth_added.csv`, `data/eth_removed.csv`, `data/eth_destroyed.csv` | `python3 scripts/fetch_eth_events.py` | Etherscan |
| `data/tron_blacklist_events.csv` | `python3 scripts/fetch_tron_blacklist_events.py` | TronGrid |
| `data/eth_multisig_events.csv`, `data/tron_multisig_confirmations.csv` | `python3 scripts/approval_model.py --stage fetch` | both |
| `data/tron_multisig_events.csv`, `results/tron_windows_derived.csv` | `python3 scripts/derive_tron_windows.py` | TronGrid |
| `data/tron_blacklist_tx_index.csv` | no script: the transaction order inside the Tron blocks listed in the file, read from TronGrid `wallet/getblockbynum`; `scripts/lifecycle_order.py` states the rule that uses it | TronGrid |
| `data/eth_submission_calls.csv`, `data/tron_submission_calls.csv`, `data/token_events_outside_wallet.csv`, `data/token_owner_calls_before_wallet.csv`, `data/submission_calls_fetch_status.json` | `python3 scripts/fetch_submission_calls.py` | both |

The submission-call files hold, for every proposal submitted to an owner wallet, the
function the submitting transaction called and the call the proposal carries.
`data/token_events_outside_wallet.csv` holds every blacklist event of the token
(`AddedBlackList`, `RemovedBlackList`, `DestroyedBlackFunds`) whose transaction is not an
execution by the owner wallet, with the sender, the contract called, the function and its
argument. `data/token_owner_calls_before_wallet.csv` lists, for each such sender, its own
transactions from its last such event to the wallet's first executed call on the token.
The status file records the coverage of the fetch per chain. One command writes all of
these files, and `scripts/timing_robustness.py` reads every table among them.

The raw wallet transaction lists and transactions behind them are **not shipped**. The
fetch script appends every accepted provider answer to a cache outside the repository
(`$SUBMISSION_CALLS_CACHE`, by default `~/.cache/assets_lock/submission_calls`). With a
full cache, `python3 scripts/fetch_submission_calls.py --offline` rebuilds the files
with no key and no network. Without the cache, `python3 scripts/fetch_submission_calls.py`
repeats every request and needs both keys. The offline run does the first where the
cache directory exists; where it does not, it reads the shipped files and says so in its
summary with a line that starts with `SHIPPED`.

### In-window Transfer logs

| File | Fetched by | Key |
|---|---|---|
| `data/exact_outflows_eth.csv`, `data/exact_outflows_tron.csv`, `data/exact_outflows_fetch_status.csv` | `python3 scripts/fetch_exact_outflows.py --chain both --validate-tron` | both |
| `data/exact_outflows_tronscan.csv`, `data/exact_outflows_tronscan_status.csv` | `python3 scripts/fetch_exact_outflows.py --verify-tronscan` | none |

The files of the first row hold every Transfer log a frozen address sent between the
block of its freeze proposal and the block of its execution, with block, transaction
index and log index, and one status row per freeze with its block range. The files of
the second row hold the transfers the same Tron addresses sent between the timestamps
of the same boundary blocks, as another provider, Tronscan, lists them: transaction,
block, recipient and amount, without a position inside the block, and one status row per
freeze that records how its listing was paged: the requests made, the pages that held
rows, any rows returned after a short or an empty page, and the empty pages read at its
end. Rows of both sets are keyed by the
columns `address` and `tx_id`, the number of the wallet proposal.
`scripts/exact_outflows.py` refuses to produce a total unless every freeze has a complete
status row that agrees with its logs, and it reports the comparison of the providers in
`results/exact_outflows.json` under `independent_provider`.

The raw provider responses of both fetches are **not shipped**. The fetch script keeps
them in a cache outside the repository (`$EXACT_OUTFLOWS_CACHE`, by default
`~/.cache/assets_lock/exact_outflows`). With that cache,
`python3 scripts/fetch_exact_outflows.py --chain both --validate-tron --offline` rebuilds
the files of the first row without a key, and
`python3 scripts/fetch_exact_outflows.py --verify-tronscan --offline` those of the second
row. Without it, the commands of the table repeat every request. What the fetch did to
establish completeness is recorded in `results/exact_outflows.json` under `fetch`, and
described in `results/exact_outflows.md`.

### Provider-response caches that ship

| Directory or file | Holds | Refilled by | Key |
|---|---|---|---|
| `data/lifecycle_snapshot/` | the responses that fix each chain's snapshot block and compare the event logs with the chain up to it | `python3 scripts/lifecycle_survival.py --fetch-snapshot` | both |
| `data/authority/pinned/` | every role, storage, code and log response behind the authority audit, as returned by each endpoint | `python3 scripts/survey_issuers.py`, then the same with `--aux`, `--windows` and `--tron` | both |
| `data/authority/unpinned_capture/` | the survey files of an earlier reading of head state, kept so that the pinned reads can be compared with it | not refetched: the capture records no block, so its reads cannot be requested again as they were made | none |
| `data/tx_cache.json` | sender, destination and block of every freeze transaction | `python3 scripts/survey_issuers.py --windows` | Etherscan |
| `data/authority/tron_source/` | the verified source of the Tron token and of its owner wallet, one file per source unit, as the explorer Tronscan published it | written by `python3 scripts/survey_issuers.py --tron` from the cached explorer response; the offline run rewrites the same bytes | none |

A read of head state belongs to the day it was made. The offline run replays the recorded
answers from these caches and from those of the next table; a new fetch reads the head of
the day it runs.

`results/authority_pinned_reads.json` records each Tron source file with its checksum
under `tron.source_closure.<contract>.files`, where `<contract>` is `wallet` or `token`,
the explorer's record of the verification under `.source` and the comparison with a
second public copy under `.second_copy`. The source was compiled with the compiler release
recorded under `tron.source_closure.<contract>.compilation.compiler` (`release`, its
checksums, `version` and the `command` that ran it), and the same block compares the
compiled runtime code with the deployed code. The offline run does not compile. It reads
the result of that compilation from `data/authority/pinned/tron.jsonl.gz`, where it is
cached like a provider response, and stops if the cache holds no result for these source
files. A new compilation runs only when the cache holds none: it downloads the compiler
release and runs it in a container, so it needs network access and Docker.

### Balances at the proposal and at the freeze

`python3 scripts/balance_at_freeze.py` takes no option, uses no network and no key, and
is part of the offline run. It reads the files of this table marked "input" and writes
the ones marked "output". `results/balance_at_freeze.json` lists every file it read with
its checksum under `inputs`, and says under `method.reproduction` which command needs
which file.

| File | Holds | Written by | Endpoint and key | Ships |
|---|---|---|---|---|
| `data/eth_balance_at_freeze.csv` (output) | one row per Ethereum freeze: the balance at the end of the block before the proposal and at the end of the execution block, the outflow in the window and the funds at stake | `python3 scripts/balance_at_freeze.py` | none | yes |
| `data/tron_balance_at_freeze.csv` (output) | the same for each Tron freeze, with the class of the balance (exact, bounded or unknown) and the bounds where it is bounded | `python3 scripts/balance_at_freeze.py` | none | yes |
| `data/balance_at_freeze/eth_rpc.jsonl.gz` (input) | the archive reads of `balanceOf` for each Ethereum balance and the block headers, as returned by each endpoint | `python3 scripts/fetch_balances_at_freeze.py --eth`; with `--offline` it only checks that every read is in the cache | the public Ethereum archive endpoints listed as `ENDPOINTS` in the script; no key | yes |
| `data/balance_at_freeze/tron_history.csv`, `data/balance_at_freeze/tron_history_at_destroy.csv`, `data/balance_at_freeze/tron_history_meta.json` (input) | per-address sums over the Tron history stores of section 3 at the boundaries of each freeze and at each later destruction, with the fetch record of each address; the digests of the stores and of their fetch records | `python3 scripts/fetch_balances_at_freeze.py --tron-histories`, with the stores present | none: it reads the stores only | yes |
| `data/balance_at_freeze/tron_head.jsonl.gz` (input) | the balance and the blacklist flag of every frozen Tron address at the chain head, from each endpoint, each batch between the head block before and after it | `python3 scripts/fetch_balances_at_freeze.py --tron-head` | the public Tron endpoints listed as `TRON_HEAD_ENDPOINTS` in the script; no key | yes |
| `data/balance_at_freeze/tron_events_after_snapshot.csv`, `data/balance_at_freeze/tron_events_after_snapshot.json` (input) | the blacklist events later than `data/tron_blacklist_events.csv`, so that a release or destruction before the head read is known; the block the re-read covers | the same `--tron-head` command | TronGrid contract events, read without a key | yes |
| `data/tron_later_inflows.csv`, `data/tron_later_inflows_status.csv` (input) | every incoming USDT transfer of a Tron address between its freeze and the later on-chain level its balance is tested against; one status row per window with the number of requests and whether it was read to the end | `python3 scripts/fetch_balances_at_freeze.py --tronscan` | Tronscan `apilist.tronscanapi.com/api/transfer/trc20`; no key | yes |
| `data/tron_history_completeness.csv`, `data/tron_history_differences.csv` (input) | for a seeded sample of addresses and for the groups named in the column `reason`, the comparison of the local history with the Tronscan listing up to the freeze: one row per freeze with the transfers matched and those found on one side only; one row per transfer found on one side only | the same `--tronscan` command, with the stores present | the same; no key | yes |
| `data/balance_at_freeze/tronscan_later_inflows.jsonl.gz` | the Tronscan pages behind the later-inflow files | the same `--tronscan` command | the same; no key | **no** |
| `data/balance_at_freeze/tronscan_histories.jsonl.gz` | the Tronscan pages behind the history comparison | the same `--tronscan` command | the same; no key | **no** |

What the offline run needs, and what it does not:

- `scripts/balance_at_freeze.py` and its regression test read every shipped file of the
  table, and read neither page cache nor the history stores. The offline run therefore
  needs nothing that is absent from this repository.
- `python3 scripts/fetch_balances_at_freeze.py --tronscan --offline` rewrites the files
  under `data/tron_later_inflows*` and `data/tron_history_*` from the page caches, and its
  history comparison reads the history stores as well. Neither the page caches nor the
  stores ship, so in this repository the command reports what is missing and leaves the
  files as they are. They can be rebuilt only by a new fetch
  (`python3 scripts/fetch_balances_at_freeze.py --tronscan`, with the stores present for
  the comparison), which reads the listing as it is on that day.
- `--tron-histories` without the stores reports them absent and leaves the tables as
  they are.
- `--tron-head` has no replay: it always reads the head of the day it runs.

### Earlier transfer sources

| File | Fetched by | Key |
|---|---|---|
| `data/eth_histories/part-NN.csv.gz`, `data/eth_histories_status.csv` | `python3 scripts/fetch_eth_histories.py` | Etherscan |
| `data/eth_histories_spec.csv` | the addresses that fetch reads, a frozen list | none |
| `data/eth_coverage_gap_history.ndjson`, `data/eth_coverage_gap_status.csv` | `python3 scripts/fetch_eth_control_history.py --spec data/eth_coverage_gap_spec.csv --out data/eth_coverage_gap_history.ndjson --status data/eth_coverage_gap_status.csv` | Etherscan |
| `data/eth_coverage_gap_spec.csv` | the distinct addresses of `results/eth_coverage_gap.csv` | none |
| `data/tron_drain_transfers.csv` | `python3 scripts/fetch_tron_drain.py` | TronGrid |

These sources predate the in-window Transfer logs. The article's in-window outflows do not
rest on them: `scripts/exact_outflows.py` reads them only to reconcile, freeze by freeze,
the earlier figures with the exact ones (`results/exact_outflows.json`, `reconciliation`).
The drain classification still reads them for the balance of an address at submission.

`data/eth_histories/` holds the USDT transfer history of every covered address from the
token's first block to the end block of the store, read from the ledger through the
provider; `scripts/eth_histories.py` gives its format, and the status file says for each
address whether its history is complete. The earlier tables were first computed on a list
of the same transfers that a third party had prepared. The full list, with all its columns,
is not redistributed by this pipeline, which reads the store instead. A reduced extract of
the list (block, time, sender, recipient and value of each row, per address, with the
list's cap of rows per address) is part of the independent implementation,
`independent/data/raw/eth/export_extract.json.gz`, as published in its own repository. The list
held one page per address, oldest transfers first, with rows equal on transaction, sender,
recipient and value kept once. The earlier tables are computed under that rule
(`first_reading()` in `scripts/eth_histories.py`), so they are what they were. They flag an
address as a lower bound when its first reading holds a full page of rows; the record
below lists, under `full_first_page_not_at_cap_in_export`, the addresses whose history is
cut although their reading holds fewer.
`results/eth_histories_export_comparison.json` records the row-by-row comparison of that
list with the store: the list's file name, checksum and size (`export`), the store it was
compared with (`store`), the rows found on both sides and on one side only, by class of
address and in all (`by_class`, `all`), and whether the first reading equals the list for
every address (`first_reading`: `rule`, `addresses_equal_to_export`,
`differing_addresses`). `python3 scripts/compare_eth_export.py` rebuilds the record only
where the full list is present. The offline run reads the record as shipped and prints a
line that starts with `SHIPPED` for it. `earlier_transfer_list` in
`results/independent_agreement.json` sets the extract beside the store row by row
(`extract`, `store`, `extract_against_store`) and, measured where the full list was
present and carried over elsewhere, beside the full list (`full_list_against_extract`);
`results/independent_agreement.md` prints both.

In the shipped `data/eth_coverage_gap_history.ndjson` some histories stop at exactly one
full request of the endpoint as it was when the store was fetched, although their status
rows say `exhausted`. `scripts/exact_outflows.py` treats such a history as cut (`near_cap()`
at `ETH_OLD_CAP`; `reconciliation.eth.published_history_row_cap.at_cap` of
`results/exact_outflows.json`, subset `by_subset.recovered`).
`scripts/analyse_coverage_gap.py` counts it as recovered and records the number of these
histories under `recovery.histories_filling_one_request` of
`results/eth_coverage_gap_recovered.json`, with the size of a request under
`recovery.request_rows`. The fetch command of this store is unchanged, but the fetcher now
reads a history that exceeds one request in several, so a run today reads whole histories
and would not reproduce the shipped files. It reads the key from the environment or from
`.env.local`.

### External comparison files and documents

| Directory or file | Holds | Fetched by |
|---|---|---|
| `data/external/bitok/` | BitOK's event tables, per-proposal tables, the scripts that define their window and statistics, and both licence files, as verbatim copies under their upstream paths | `python3 scripts/external_validation.py --fetch` |
| `data/external/blocksec/figures.json` | the figures of BlockSec's article with the page line each was read from | same |
| `data/external/onchain/submission_inputs.json` | calldata of the proposals in BitOK's window that were submitted and never executed | same (both keys) |
| `data/external/our_event_files_git.json` | for each event file compared with BitOK, the last commit that changed it in the authors' repository, its dates and the digest of the file at that commit | `python3 scripts/external_validation.py --record-git`, inside that repository |
| `data/terms/snapshots.json` | references to the terms of service of Circle and Tether that the authority audit cites. Per document: its address, the date it carries, the date and method of the read, and checksum and size of the text as read (`snapshot`); each cited clause as a short excerpt with its place in that text and its own checksum (`excerpts`); and the Internet Archive copy nearest the read (`archived_copy`). The full texts are not redistributed. `results/coalition_audit.json` repeats address and checksum under `documents` | `python3 scripts/coalition_audit.py --excerpts`, which needs the full texts and therefore runs on the authors' machine only |
| `data/authority/usdt-source-supplement-2026-09-10.md` | excerpts of the verified source of the USDT token and its owner wallet, with retrieval record and checksums | captured by hand |

`data/external/bitok/provenance.json` records the source repository, the commit and the
checksum, size and retrieval time of every BitOK file, and under `bitok_article_read` the
date on which the authors read BitOK's article, with the commit of their repository that
records it (`python3 scripts/external_validation.py --memo PATH`, inside that repository).
`scripts/external_validation.py` stops if a file no longer matches its checksum, or if an
event file no longer matches the digest in the commit record.

The audit of the offline run reads `data/terms/snapshots.json` alone: it checks every
excerpt against its checksum and against the statements that cite it, and writes the same
`results/coalition_audit.json` whether or not the full texts are present.

### Data of the independent implementation

`independent/data/` belongs to the implementation under `independent/` and feeds no result
of the article. It holds the raw provider responses that implementation fetched for the
submitted version of the article; `independent/DATA.md` describes them and names the
history files that implementation does not ship, and `independent/data/MANIFEST.json` lists
its data files with checksums. Its freeze censuses of the surveyed deployments end at the block of its constant
`ISSUER_CUTOFF_BLOCK` (`independent/enforcement/config.py`), and ours at
`workflow.freeze_population.census_block` in `results/contribution_summary.json`. The two
blocks differ and the article uses ours; `results/independent_agreement.md`, written by
`python3 scripts/compare_independent.py` in the offline run, prints both blocks and their
difference beside every quantity the two implementations share.

## 3. What the offline run does not rebuild

**Raw provider responses.** The responses behind the in-window Transfer logs and behind
the submission calls stay in caches outside the repository, and the Tronscan pages behind
the checks of the Tron balances are left out (section 2). The tables built from them ship
with their fetch status.

**Full texts of the issuer terms.** The texts of the three issuer documents are not in
this repository. `data/terms/snapshots.json` holds the reference to each and the excerpts
the audit cites (section 2); the offline run reads that file and does not rebuild it.

**Tron address histories.** The following stores are not in this repository; each is
larger than the per-file limit of the hosting service.

| Store | Holds | Fetched by |
|---|---|---|
| `data/ident_history_tron.ndjson` | USDT transfer histories of the addresses listed in `data/ident_cohort_spec_tron.csv`, read backwards from the time given there | `python3 scripts/fetch_identification_cohort.py --spec data/ident_cohort_spec_tron.csv --out data/ident_history_tron.ndjson --status data/ident_history_tron_status.csv` |
| `data/drain_balance_tron.ndjson` | deeper histories of the addresses whose balance the first store leaves open, listed in `data/drain_balance_spec_tron.csv` | `python3 scripts/fetch_identification_cohort.py --spec data/drain_balance_spec_tron.csv --out data/drain_balance_tron.ndjson --status data/drain_balance_tron_status.csv --max-pages 40` |

The address lists and the fetch record of each store ship
(`data/ident_cohort_spec_tron.csv`, `data/ident_history_tron_status.csv`,
`data/drain_balance_spec_tron.csv`, `data/drain_balance_tron_status.csv`). A status row
says how many transfers were read for an address and whether its history was read to
the end.

Two results rest on these stores.

- *Tron balances at the freeze.* No balance read at a past block was attempted on Tron:
  the balance analysis reads Tron balances at the chain head only
  (`method.tron.historical_read` in `results/balance_at_freeze.json`). The probes recorded
  in `results/authority_pinned_reads.json` asked for contract state at past blocks and
  obtained no such read through the documented interface and the tested endpoints (every
  probe under `tron.historical_read_probes`, the numbers of probes and hosts under
  `tron.historical_read_probe_summary`, the reason as recorded under
  `tron.why_not_pinned`). This does not show that no service could serve
  one. `scripts/balance_at_freeze.py` calls a Tron balance exact
  only where a history that was read to the end reconstructs it; otherwise it reports a
  bound or "unknown", and never imputes a value. `results/balance_at_freeze.json` gives
  the rule of each class under `exactness` (`exact_history`, `bounded`, `unknown`) and
  the number of freezes in each class under `coverage.tron.by_exactness`. The article's
  Tron balance results cover the exact class only.

  An exact balance rests on the per-address sums in
  `data/balance_at_freeze/tron_history.csv` and `tron_history_at_destroy.csv`;
  `tron_history_meta.json` records the digests of the stores and of their fetch records,
  and `coverage.tron.history_stores` repeats them. The offline run reads these files;
  rebuilding them needs the stores.

  The exact balances are then tested against evidence that does not come from the
  stores, each test reported under `checks.tron` of the same file: the amount destroyed
  later (`destroyed_against_frozen_balance`); the balance at the chain head of an address
  still blacklisted (`head_state`); for a later level above the balance, the incoming
  transfers Tronscan lists between the freeze and that level, which must account for the
  whole difference (`inflows_after_the_freeze`, from `data/tron_later_inflows.csv`); and
  the transfer-by-transfer comparison of histories with the Tronscan listing
  (`history_against_second_listing`, from `data/tron_history_completeness.csv` and
  `data/tron_history_differences.csv`). A balance counted back from a later level is
  reported under `balance_counted_back_from_a_later_level` and is not used as a class.

  The head reads are replayed from `data/balance_at_freeze/tron_head.jsonl.gz`. They were
  taken at the chain head, not at a pinned block, and were not read again at the same
  blocks. The Tronscan listings are read from the shipped tables; the pages behind them
  and the history side of the comparison are not in this repository. `limits` in the
  same file lists what these tests do not show.
- *History-dependent fields of the drain classification.* `scripts/classify_drain.py`
  writes `results/drain_classified.json` and its report `results/drain_classified.md`.
  Without the stores it reads `results/drain_balance_tron.csv` for the balance at
  submission, sets `tron.meta.tron_balance_source` to `derived_table`, names the absent
  stores under `tron.meta.missing_history_stores` and cannot fill the
  fields that count or cross-check history rows: `tron.burn_validation`, the history
  counters and `cross_check` under `tron.meta`, and the lifetime fields under
  `tron.principal`. A counter then reads zero, the lifetime fields and
  `tron.meta.refetch_spec_addresses` are null, and `cross_check` is left out. All of these mean
  "not computed in this run", not a measured zero. Every other field of the file, and the
  per-freeze tables `results/drain_classified_{eth,tron}.csv`, come out byte for byte.
  The shipped copies of the file and of its report are the ones computed with the stores
  present. No table, figure or number of the article reads the affected fields.

**Files no script rebuilds.** `results/cross_issuer.md` is the survey report with the
authors' prose, whose quoted reads the authority audit cites. `results/coalition_model.md`
is the authors' report of the audit census; a regression test compares the census counts
it states with `results/coalition_audit.json`.

`results/temporal_placebo.json` is a retained result file of an analysis the article does
not use. No script of this repository regenerates it, and no table, figure or number
reads it. It is kept because its set counts are cited elsewhere. For each of its top-level
keys, `counterparty` and `not_yet_frozen`, the counts are under `primary.selection`: the
sets before any screen (`full_matched_sets`), those that pass the age rule
(`age_eligible_matched_sets_before_history_screen`), those of them removed for an
incomplete history (`age_eligible_sets_excluded_for_history`) and those with a complete
history (`history_eligible_matched_sets`). The sets kept after both screens are
`primary.common_support_matched_sets`, the events among them `primary.observed.n_events`,
and the number of reference dates is the length of `primary.trend.values`.
`population_definition.source_screen` states the history screen in words.

## 4. Blocks the results hold for

- **Lifecycle snapshot, per chain.** `results/lifecycle_survival.json`: `snapshot_block`
  and `snapshot` (its timestamp) for each chain, and under `snapshot_verification` the
  block hash, the time, the rule that selects the block and, per event type, how many
  events the chain holds up to that block, how many the event file holds, and how many
  are in one and not the other (`events.<name>.on_chain`, `.in_file`,
  `.missing_from_file`, `.not_on_chain`, `.in_file_after_snapshot`).
- **Authority reads on Ethereum.** `results/authority_pinned_reads.json`:
  `ethereum.block` (number, hash, time and the endpoints that served the header);
  `ethereum.agreement` counts the reads that the endpoints returned identically;
  `ethereum.repeated_at` lists the earlier blocks at which every read was repeated and
  how many differed; `ethereum.reads` is the ledger of single reads.
- **Authority reads on Tron.** No read at a past block was obtained through the
  documented interface and the tested endpoints: `tron.historical_read_obtained`, one
  refusal quoted under `tron.historical_read_probe`, every probe with its host, interface,
  request and outcome under `tron.historical_read_probes`, and the numbers of probes and
  hosts under `tron.historical_read_probe_summary`. The reading is of head state, bracketed by
  `tron.block_before` and `tron.block_after`, and tied to the event snapshot by the
  wallet's governance event history under `tron.unchanged_since_snapshot`. The
  configuration at a stated past block is derived, not read: `tron.reconstruction` gives
  the block (`block`, chosen by `block_rule`), the creation transactions and governance
  events replayed up to it, the checks that the event history is complete
  (`event_completeness`), its agreement with the head read (`equals_head_read`) and the
  behaviour of the wallet's signers in the ledger (`observed_behaviour`).
  `tron.blacklist_gate` records calls simulated at head state, between the two blocks
  named there, that show which caller the token's blacklisting function accepts.
  The earlier capture of head state, `data/authority/unpinned_capture/cross_issuer_tron.json`,
  is dated by the ledger under `tron.earlier_state_read`: the value of the wallet's proposal
  counter that the capture read (`capture.transaction_count`); the submissions that
  bound the read (`lower_bound`, `upper_bound`), each with its proposal number,
  transaction, block number, block hash and time, confirmed by the full node's receipt and
  by a second index (`second_index`); the block interval that follows (`read_interval`) and
  its distance from the reconstruction block (`after_reconstruction_block`); whether the
  values read equal the derived configuration and the later head read (`equals`); and the
  rule, the checks, the origin of the capture file and what the dating does not show
  (`rule`, `checks`, `capture.origin`, `does_not_show`). The submission events behind the
  bounds are listed under `events` with their endpoint and retrieval time, and the
  responses are in `data/authority/pinned/tron.jsonl.gz`. `tron.source_closure` records,
  per contract, every place where the deployed source writes the state that decides who
  may freeze (`writes`), the checks on those writes and on the compiled code (`checks`,
  and `counter` for the wallet's proposal counter), and under `remaining_dependency` what
  the argument still rests on.
- **Freeze censuses of the surveyed deployments.** Every census is one log query that ends
  at the same Ethereum block for all deployments:
  `workflow.freeze_population.census_block` in `results/contribution_summary.json`, with
  the rule under `census_block_rule` and the pinned read block under `pinned_block`.
  Freeze events between the two blocks are counted per deployment under
  `workflow.freeze_population.later_events_to_pinned_block` and are not added to the
  census; the same two values stand per deployment in `workflow.transaction_shapes`
  (`event_census_to_block`, `later_events_to_pinned_block`).
- **Gate logs.** `measured_at_block` in `results/cross_issuer_windows.json`.
- **In-window Transfer logs.** One block range per freeze, from the block of its proposal
  to the block of its execution, in `data/exact_outflows_fetch_status.csv`.
- **Balances.** On Ethereum, one read at the end of the block before the proposal and one
  at the end of the execution block of each freeze; the blocks are in
  `data/eth_balance_at_freeze.csv` (`pre_block`, `exec_block`) and the definitions in
  `results/balance_at_freeze.json` under `definitions`. On Tron the balances are
  reconstructed at the same boundaries by block timestamp (`method.tron.boundaries`);
  the head reads that test them span the blocks under `checks.tron.head_state.head_blocks`,
  and the re-read of later blacklist events reaches `complete_through_block` in
  `data/balance_at_freeze/tron_events_after_snapshot.json`.
- **External comparison.** The study window of the BitOK comparison is
  `bitok.rules` in `results/external_validation.json`; the calendar year of the BlockSec
  comparison is `blocksec.year`.

Completeness of the event logs is checked against the same two providers the logs came
from, Etherscan and TronGrid. The agreement with BitOK and BlockSec is between
reconstructions of the same public logs. `results/external_validation.json` lists under
`limits` what that agreement does and does not show, and each report under `results/`
ends with a section on what its result does not show.

## 5. Third-party material

- **BitOK** (`data/external/bitok/`). Data files under CC BY 4.0, credit BitOK
  (bitok.org); scripts under the MIT License. Both licence texts are shipped beside the
  files (`LICENSE-DATA`, `LICENSE`). The files are unmodified. This repository uses the
  data to compare event sets and window statistics, and reads the scripts only for the
  constants and rules that define BitOK's study window.
- **BlockSec** (`data/external/blocksec/figures.json`). Figures and the lines stating
  them, quoted from one published article whose address is in the file. The article
  itself is not redistributed.
- **Issuer terms** (`data/terms/snapshots.json`). The terms of service of Circle and
  Tether are quoted in short excerpts, each with the address of its document, the date
  the document carries, the date it was read and a checksum. The full texts are not
  redistributed. Rights remain with the issuers.
- **Contract source** (the source supplement under `data/authority/`, the verified Tron
  source under `data/authority/tron_source/`, and the source text returned by the block
  explorer inside `data/authority/pinned/`, `data/authority/unpinned_capture/` and
  `results/cross_issuer_*.json`). Quoted as a source so that every statement of the
  authority audit can be checked against the text it cites. The verified-source metadata
  returned by the block explorer carries the local file paths of whoever verified each
  contract and is shipped unaltered. Rights remain with the contracts' authors.

[LICENCE](LICENCE) states the terms of the authors' own code and data, and lists the
material above. `independent/` is not third-party material: it is an implementation by
one of the authors and keeps the licence file it came with, `independent/LICENSE` (MIT
License). The contract source under `independent/contracts_source/` is the deployers'
published text, as in the item on contract source above.

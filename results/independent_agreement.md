# Agreement of the independent implementation with the result files

Written by `scripts/compare_independent.py`; the same content, with the checksum of every
file read, is in `results/independent_agreement.json`.

The independent implementation is `independent/`: https://github.com/Tiazen/stablecoin-enforcement, commit
`f2f901f1825e9adc6e86fc3c56dada769477ecfe`, git tree `7b737bc91ff149b34ecf82f35f27e93026a4be3f`. The script recomputed that tree hash from
the files it read (`independent/NOTE.md` is not part of it).

Rules. *exact*: the two stored values are equal. *rounded*: the release value, converted as
the row says, lies within half a unit of the last decimal the independent value is stored
with. Counts and medians in seconds are compared exactly; hours, percentages, ratios and
amounts in million USDT by the rounding rule.

## Quantities that must agree

58 of 58 are equal.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Rule | Equal |
|---|---|---|---|---|---|---|
| **Reconstruction** | | | | | | |
| Ethereum: wallet proposals | `independent/outputs/tables/census.json` `eth.proposals` | 5693 | `results/timing_model.json` `meta.input_integrity.eth.proposals` | 5693 | exact | yes |
| Ethereum: wallet Submission events | `independent/outputs/tables/census.json` `eth.wallet.submissions` | 5693 | `data/eth_multisig_events.csv` `rows with event = Submission` | 5693 | exact | yes |
| Ethereum: wallet Confirmation events | `independent/outputs/tables/census.json` `eth.wallet.confirmations` | 16389 | `data/eth_multisig_events.csv` `rows with event = Confirmation` | 16389 | exact | yes |
| Ethereum: wallet Execution events | `independent/outputs/tables/census.json` `eth.wallet.executions` | 5338 | `data/eth_multisig_events.csv` `rows with event = Execution` | 5338 | exact | yes |
| Ethereum: wallet ExecutionFailure events | `independent/outputs/tables/census.json` `eth.wallet.execution_failures` | 75 | `data/eth_multisig_events.csv` `rows with event = ExecutionFailure` | 75 | exact | yes |
| Ethereum: wallet Revocation events | `independent/outputs/tables/census.json` `eth.wallet.revocations` | 16 | `data/eth_multisig_events.csv` `rows with event = Revocation` | 16 | exact | yes |
| Tron: wallet proposals | `independent/outputs/tables/census.json` `tron.proposals` | 10756 | `results/timing_model.json` `meta.input_integrity.tron.proposals` | 10756 | exact | yes |
| Tron: wallet Submission events | `independent/outputs/tables/census.json` `tron.wallet.submissions` | 10756 | `data/tron_multisig_events.csv` `rows with event = Submission` | 10756 | exact | yes |
| Tron: wallet Confirmation events | `independent/outputs/tables/census.json` `tron.wallet.confirmations` | 21391 | `data/tron_multisig_events.csv` `rows with event = Confirmation` | 21391 | exact | yes |
| Tron: wallet Execution events | `independent/outputs/tables/census.json` `tron.wallet.executions` | 10631 | `data/tron_multisig_events.csv` `rows with event = Execution` | 10631 | exact | yes |
| Tron: wallet ExecutionFailure events | `independent/outputs/tables/census.json` `tron.wallet.execution_failures` | 7 | `data/tron_multisig_events.csv` `rows with event = ExecutionFailure` | 7 | exact | yes |
| Tron: wallet Revocation events | `independent/outputs/tables/census.json` `tron.wallet.revocations` | 8 | `data/tron_multisig_events.csv` `rows with event = Revocation` | 8 | exact | yes |
| **Pairing** | | | | | | |
| Ethereum: blacklist events | `independent/outputs/tables/census.json` `eth.freeze_events` | 3109 | `results/timing_model.json` `meta.freeze_join.eth.blacklist_events` | 3109 | exact | yes |
| Ethereum: freezes paired with a proposal | `independent/outputs/tables/census.json` `eth.paired_freezes` | 3109 | `results/outputs.json` `windows.eth.n` | 3109 | exact | yes |
| Ethereum: blacklist events without a proposal | `independent/outputs/tables/census.json` `eth.unpaired_freezes` | 0 | `results/timing_model.json` `meta.freeze_join.eth.events_unpaired` | 0 | exact | yes |
| Ethereum: median window of paired freezes (h) | `independent/outputs/tables/census.json` `eth.median_paired_window_h` | 3.94 | `results/outputs.json` `windows.eth.median_s` | 14184.0 | release value divided by 3600, within half a unit of decimal 2 of the independent value | yes |
| Tron: blacklist events | `independent/outputs/tables/census.json` `tron.freeze_events` | 8302 | `results/timing_model.json` `meta.freeze_join.tron.blacklist_events` | 8302 | exact | yes |
| Tron: freezes paired with a proposal | `independent/outputs/tables/census.json` `tron.paired_freezes` | 8273 | `results/outputs.json` `windows.tron.n` | 8273 | exact | yes |
| Tron: blacklist events without a proposal | `independent/outputs/tables/census.json` `tron.unpaired_freezes` | 29 | `results/timing_model.json` `meta.freeze_join.tron.events_unpaired` | 29 | exact | yes |
| Tron: median window of paired freezes (h) | `independent/outputs/tables/census.json` `tron.median_paired_window_h` | 1.35 | `results/outputs.json` `windows.tron.median_s` | 4878.0 | release value divided by 3600, within half a unit of decimal 2 of the independent value | yes |
| **Gap benchmark** | | | | | | |
| Ethereum, 5 owners: completed freezes | `independent/outputs/tables/census.json` `benchmark.rows[owners=5].N` | 502 | `results/timing_model.json` `independence_tests.eth.by_owner_count.5.n` | 502 | exact | yes |
| Ethereum, 5 owners: median first gap (s) | `independent/outputs/tables/census.json` `benchmark.rows[owners=5].G1_median_s` | 51166.5 | `results/timing_model.json` `independence_tests.eth.by_owner_count.5.median_gap_first_to_second_s` | 51166.5 | exact | yes |
| Ethereum, 5 owners: median second gap (s) | `independent/outputs/tables/census.json` `benchmark.rows[owners=5].G2_median_s` | 741.0 | `results/timing_model.json` `independence_tests.eth.by_owner_count.5.median_gap_second_to_kth_s` | 741.0 | exact | yes |
| Ethereum, 5 owners: ratio of the medians | `independent/outputs/tables/census.json` `benchmark.rows[owners=5].ratio` | 0.0145 | `results/timing_model.json` `independence_tests.eth.by_owner_count.5.observed_gap_ratio` | 0.014482131863621706 | release value as stored, within half a unit of decimal 4 of the independent value | yes |
| Ethereum, 5 owners: ratio under independent signers | `independent/outputs/tables/census.json` `benchmark.rows[owners=5].null_ratio` | 1.333 | `results/timing_model.json` `independence_tests.eth.by_owner_count.5.predicted_gap_ratio_independent_race` | 1.3333333333333333 | release value as stored, within half a unit of decimal 3 of the independent value | yes |
| Ethereum, 5 owners: proposals reaching a second approval | `independent/outputs/tables/census.json` `second_stage_diagnostic.5.entrants` | 1205 | `results/timing_robustness.json` `gap_selection.5.second_approval_reached` | 1205 | exact | yes |
| Ethereum, 5 owners: of them censored before quorum | `independent/outputs/tables/census.json` `second_stage_diagnostic.5.censored_before_quorum` | 6 | `results/timing_robustness.json` `gap_selection.5.second_but_no_quorum_before_censor` | 6 | exact | yes |
| Ethereum, 5 owners: of them never at quorum | `independent/outputs/tables/census.json` `second_stage_diagnostic.5.never_quorum_by_snapshot` | 2 | `results/timing_robustness.json` `gap_selection.5.second_but_no_quorum_ever_observed` | 2 | exact | yes |
| Ethereum, 5 owners: median second gap, completed proposals (s) | `independent/outputs/tables/census.json` `second_stage_diagnostic.5.completed_only_median_s` | 599 | `results/timing_robustness.json` `gap_selection.5.completed_all_types_second_gap_median_s` | 599.0 | exact | yes |
| Ethereum, 5 owners: median second gap, Kaplan-Meier (s) | `independent/outputs/tables/census.json` `second_stage_diagnostic.5.km_median_s` | 601.0 | `results/timing_robustness.json` `gap_selection.5.km_second_gap_median_s` | 601.0 | exact | yes |
| Ethereum, 6 owners: completed freezes | `independent/outputs/tables/census.json` `benchmark.rows[owners=6].N` | 2602 | `results/timing_model.json` `independence_tests.eth.by_owner_count.6.n` | 2602 | exact | yes |
| Ethereum, 6 owners: median first gap (s) | `independent/outputs/tables/census.json` `benchmark.rows[owners=6].G1_median_s` | 12618.0 | `results/timing_model.json` `independence_tests.eth.by_owner_count.6.median_gap_first_to_second_s` | 12618.0 | exact | yes |
| Ethereum, 6 owners: median second gap (s) | `independent/outputs/tables/census.json` `benchmark.rows[owners=6].G2_median_s` | 144.0 | `results/timing_model.json` `independence_tests.eth.by_owner_count.6.median_gap_second_to_kth_s` | 144.0 | exact | yes |
| Ethereum, 6 owners: ratio of the medians | `independent/outputs/tables/census.json` `benchmark.rows[owners=6].ratio` | 0.0114 | `results/timing_model.json` `independence_tests.eth.by_owner_count.6.observed_gap_ratio` | 0.011412268188302425 | release value as stored, within half a unit of decimal 4 of the independent value | yes |
| Ethereum, 6 owners: ratio under independent signers | `independent/outputs/tables/census.json` `benchmark.rows[owners=6].null_ratio` | 1.25 | `results/timing_model.json` `independence_tests.eth.by_owner_count.6.predicted_gap_ratio_independent_race` | 1.25 | release value as stored, within half a unit of decimal 3 of the independent value | yes |
| Ethereum, 6 owners: proposals reaching a second approval | `independent/outputs/tables/census.json` `second_stage_diagnostic.6.entrants` | 4117 | `results/timing_robustness.json` `gap_selection.6.second_approval_reached` | 4117 | exact | yes |
| Ethereum, 6 owners: of them censored before quorum | `independent/outputs/tables/census.json` `second_stage_diagnostic.6.censored_before_quorum` | 6 | `results/timing_robustness.json` `gap_selection.6.second_but_no_quorum_before_censor` | 6 | exact | yes |
| Ethereum, 6 owners: of them never at quorum | `independent/outputs/tables/census.json` `second_stage_diagnostic.6.never_quorum_by_snapshot` | 5 | `results/timing_robustness.json` `gap_selection.6.second_but_no_quorum_ever_observed` | 5 | exact | yes |
| Ethereum, 6 owners: median second gap, completed proposals (s) | `independent/outputs/tables/census.json` `second_stage_diagnostic.6.completed_only_median_s` | 156 | `results/timing_robustness.json` `gap_selection.6.completed_all_types_second_gap_median_s` | 156.0 | exact | yes |
| Ethereum, 6 owners: median second gap, Kaplan-Meier (s) | `independent/outputs/tables/census.json` `second_stage_diagnostic.6.km_median_s` | 156.0 | `results/timing_robustness.json` `gap_selection.6.km_second_gap_median_s` | 156.0 | exact | yes |
| **Outflow, Ethereum** | | | | | | |
| freezes | `independent/outputs/tables/outflow.json` `complete_logs.ledger_window.freezes` | 3109 | `results/exact_outflows.json` `chains.eth.freezes` | 3109 | exact | yes |
| freezes with an outgoing transfer in the window | `independent/outputs/tables/outflow.json` `complete_logs.ledger_window.movers` | 122 | `results/exact_outflows.json` `chains.eth.movers` | 122 | exact | yes |
| share of freezes with an outgoing transfer (%) | `independent/outputs/tables/outflow.json` `complete_logs.ledger_window.mover_pct` | 3.924 | `results/exact_outflows.json` `chains.eth.mover_share` | 0.039241 | release value times 100, within half a unit of decimal 3 of the independent value | yes |
| gross amount sent in the window (million USDT) | `independent/outputs/tables/outflow.json` `complete_logs.ledger_window.million_usdt` | 89.07 | `results/exact_outflows.json` `chains.eth.gross_outflow_raw` | 89067851785273 | release value in base units, divided by 10^12, within half a unit of decimal 2 of the independent value | yes |
| **First outcomes** | | | | | | |
| Ethereum: blacklist events | `independent/outputs/tables/lifecycle.json` `eth.freeze_events` | 3109 | `results/contribution_summary.json` `lifecycle.chains[chain=Ethereum].event_counts.add` | 3109 | exact | yes |
| Ethereum: addresses with a first freeze | `independent/outputs/tables/lifecycle.json` `eth.first_freeze_addresses` | 3099 | `results/lifecycle_survival.json` `[chain=Ethereum].n_addresses` | 3099 | exact | yes |
| Ethereum: released first | `independent/outputs/tables/lifecycle.json` `eth.first_release` | 335 | `results/lifecycle_survival.json` `[chain=Ethereum].n_released` | 335 | exact | yes |
| Ethereum: balance destroyed first | `independent/outputs/tables/lifecycle.json` `eth.first_destruction` | 1179 | `results/lifecycle_survival.json` `[chain=Ethereum].n_destroyed` | 1179 | exact | yes |
| Ethereum: neither by the end of follow-up | `independent/outputs/tables/lifecycle.json` `eth.censored_at_cutoff` | 1585 | `results/lifecycle_survival.json` `[chain=Ethereum].n_censored` | 1585 | exact | yes |
| Ethereum: share with neither (%) | `independent/outputs/tables/lifecycle.json` `eth.censored_pct` | 51.1 | `results/contribution_summary.json` `lifecycle.chains[chain=Ethereum].censored_fraction` | 0.5114553081639238 | release value times 100, within half a unit of decimal 1 of the independent value | yes |
| Ethereum: first outcome at the time of the freeze | `independent/outputs/tables/lifecycle.json` `eth.same_block_exits` | 17 | `results/contribution_summary.json` `lifecycle.chains[chain=Ethereum].day_zero_first_exits` | 17 | exact | yes |
| Tron: blacklist events | `independent/outputs/tables/lifecycle.json` `tron.freeze_events` | 8302 | `results/contribution_summary.json` `lifecycle.chains[chain=Tron].event_counts.add` | 8302 | exact | yes |
| Tron: addresses with a first freeze | `independent/outputs/tables/lifecycle.json` `tron.first_freeze_addresses` | 8272 | `results/lifecycle_survival.json` `[chain=Tron].n_addresses` | 8272 | exact | yes |
| Tron: released first | `independent/outputs/tables/lifecycle.json` `tron.first_release` | 964 | `results/lifecycle_survival.json` `[chain=Tron].n_released` | 964 | exact | yes |
| Tron: balance destroyed first | `independent/outputs/tables/lifecycle.json` `tron.first_destruction` | 1129 | `results/lifecycle_survival.json` `[chain=Tron].n_destroyed` | 1129 | exact | yes |
| Tron: neither by the end of follow-up | `independent/outputs/tables/lifecycle.json` `tron.censored_at_cutoff` | 6179 | `results/lifecycle_survival.json` `[chain=Tron].n_censored` | 6179 | exact | yes |
| Tron: share with neither (%) | `independent/outputs/tables/lifecycle.json` `tron.censored_pct` | 74.7 | `results/contribution_summary.json` `lifecycle.chains[chain=Tron].censored_fraction` | 0.746977756286267 | release value times 100, within half a unit of decimal 1 of the independent value | yes |
| Tron: first outcome at the time of the freeze | `independent/outputs/tables/lifecycle.json` `tron.same_block_exits` | 2 | `results/contribution_summary.json` `lifecycle.chains[chain=Tron].day_zero_first_exits` | 2 | exact | yes |

Notes on the rows above:

- Outflow, Ethereum: the independent window is a block range (after the submission block, up to the execution block); the release places each transfer by its position between the two logs and holds the same count under the block rule at chains.eth.boundary_placement.block_timestamp.submission_block_out_execution_block_in.

## Quantities that are not required to agree

Each group gives its reason first. The last column says whether the two values coincide
under the rule of the row; it is reported and decides nothing.

### End of follow-up of the first-outcome analysis (different definition)

The independent implementation ends follow-up of both chains at one timestamp, the constant LIFECYCLE_CUTOFF of independent/enforcement/config.py written to cutoff_ts. The release ends follow-up of each chain at its own snapshot block (results/contribution_summary.json, lifecycle.cutoff_rule and snapshot_rule per chain). The article uses the release's blocks.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| Ethereum: end of follow-up (Unix time) | `independent/outputs/tables/lifecycle.json` `cutoff_ts` | 1788904221 | `results/lifecycle_survival.json` `[chain=Ethereum].snapshot` | 1788911999 | no (release less independent: 7778) |
| Tron: end of follow-up (Unix time) | `independent/outputs/tables/lifecycle.json` `cutoff_ts` | 1788904221 | `results/lifecycle_survival.json` `[chain=Tron].snapshot` | 1788911997 | no (release less independent: 7776) |

### Pooled one-year incidence (different definition)

Both sides give the pooled Aalen-Johansen estimate one year after the first freeze, each under its own end of follow-up (group above). The revised article prints the pooled estimate for comparison only: its headline is the proportion observed among addresses frozen at least a year before the snapshot (results/lifecycle_survival.json and results/lifecycle_by_cohort.json).

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| Ethereum: pooled one-year release (%) | `independent/outputs/tables/lifecycle.json` `eth.one_year_release_pct` | 5.7 | `results/lifecycle_survival.json` `[chain=Ethereum].release.cif_by_horizon.365` | 0.0571456953766338 | yes |
| Ethereum: pooled one-year destruction (%) | `independent/outputs/tables/lifecycle.json` `eth.one_year_destruction_pct` | 34.8 | `results/lifecycle_survival.json` `[chain=Ethereum].destruction.cif_by_horizon.365` | 0.34844581390837276 | yes |
| Ethereum: addresses followed for a year or more | `independent/outputs/tables/lifecycle.json` `eth.at_risk_before_one_year` | 1394 | `results/lifecycle_survival.json` `[chain=Ethereum].release.cif_ci.365.at_risk_before` | 1394 | yes |
| Tron: pooled one-year release (%) | `independent/outputs/tables/lifecycle.json` `tron.one_year_release_pct` | 11.8 | `results/lifecycle_survival.json` `[chain=Tron].release.cif_by_horizon.365` | 0.11781299224619499 | yes |
| Tron: pooled one-year destruction (%) | `independent/outputs/tables/lifecycle.json` `tron.one_year_destruction_pct` | 14.4 | `results/lifecycle_survival.json` `[chain=Tron].destruction.cif_by_horizon.365` | 0.1443257666865541 | yes |
| Tron: addresses followed for a year or more | `independent/outputs/tables/lifecycle.json` `tron.at_risk_before_one_year` | 3528 | `results/lifecycle_survival.json` `[chain=Tron].release.cif_ci.365.at_risk_before` | 3528 | yes |

### Freeze censuses of the surveyed deployments (different definition)

Each side ends the freeze censuses of the surveyed Ethereum deployments at its own block: the constant ISSUER_CUTOFF_BLOCK of independent/enforcement/config.py, and workflow.freeze_population.census_block of results/contribution_summary.json. The article uses the release's block. The independent implementation inspects the destination of at most CHECK_LIMIT transactions per deployment (independent/enforcement/fetch/issuers.py); the release inspects every freeze transaction. The independent table has a row without events for FDUSD and none for USDY; the release has a row for USDY and records FDUSD under workflow.freeze_population.deployments_without_a_freeze. Its table predates the revised article.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| census block of the surveyed deployments | `independent/enforcement/config.py` `ISSUER_CUTOFF_BLOCK` | 25940894 | `results/contribution_summary.json` `workflow.freeze_population.census_block` | 25940896 | no (release less independent: 2) |
| freeze transactions inspected per deployment, at most | `independent/enforcement/fetch/issuers.py` `CHECK_LIMIT` | 400 | none |  |  |
| USDT: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=USDT].events` | 3109 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDT].freeze_events` | 3109 | yes |
| USDT: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=USDT].transactions` | 3109 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDT].freeze_transactions` | 3109 | yes |
| USDT: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=USDT].checked_txs` | 400 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDT].checked_transactions` | 3109 | no |
| USDC: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=USDC].events` | 866 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDC].freeze_events` | 866 | yes |
| USDC: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=USDC].transactions` | 866 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDC].freeze_transactions` | 866 | yes |
| USDC: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=USDC].checked_txs` | 400 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDC].checked_transactions` | 866 | no |
| EURC: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=EURC].events` | 604 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=EURC].freeze_events` | 604 | yes |
| EURC: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=EURC].transactions` | 604 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=EURC].freeze_transactions` | 604 | yes |
| EURC: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=EURC].checked_txs` | 400 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=EURC].checked_transactions` | 604 | no |
| PYUSD: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=PYUSD].events` | 144 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=PYUSD].freeze_events` | 144 | yes |
| PYUSD: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=PYUSD].transactions` | 45 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=PYUSD].freeze_transactions` | 45 | yes |
| PYUSD: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=PYUSD].checked_txs` | 45 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=PYUSD].checked_transactions` | 45 | yes |
| USDP: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=USDP].events` | 78 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDP].freeze_events` | 78 | yes |
| USDP: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=USDP].transactions` | 17 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDP].freeze_transactions` | 17 | yes |
| USDP: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=USDP].checked_txs` | 17 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDP].checked_transactions` | 17 | yes |
| BUSD: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=BUSD].events` | 246 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=BUSD].freeze_events` | 246 | yes |
| BUSD: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=BUSD].transactions` | 246 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=BUSD].freeze_transactions` | 246 | yes |
| BUSD: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=BUSD].checked_txs` | 246 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=BUSD].checked_transactions` | 246 | yes |
| TUSD: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=TUSD].events` | 6 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=TUSD].freeze_events` | 6 | yes |
| TUSD: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=TUSD].transactions` | 6 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=TUSD].freeze_transactions` | 6 | yes |
| TUSD: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=TUSD].checked_txs` | 6 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=TUSD].checked_transactions` | 6 | yes |
| RLUSD: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=RLUSD].events` | 213 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=RLUSD].freeze_events` | 213 | yes |
| RLUSD: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=RLUSD].transactions` | 23 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=RLUSD].freeze_transactions` | 23 | yes |
| RLUSD: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=RLUSD].checked_txs` | 23 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=RLUSD].checked_transactions` | 23 | yes |
| PAXG: freeze events | `independent/outputs/tables/batching.json` `rows[deployment=PAXG].events` | 7 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=PAXG].freeze_events` | 7 | yes |
| PAXG: freeze transactions | `independent/outputs/tables/batching.json` `rows[deployment=PAXG].transactions` | 7 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=PAXG].freeze_transactions` | 7 | yes |
| PAXG: freeze transactions inspected | `independent/outputs/tables/batching.json` `rows[deployment=PAXG].checked_txs` | 7 | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=PAXG].checked_transactions` | 7 | yes |

### Outflow by the export split of the submitted version (predates the revised article)

The independent implementation also rebuilds the outflow of the submitted version, which split the Ethereum freezes between a third-party export capped per address and histories fetched again for the addresses the export lacks (export_split). The revised article reports the outflow from complete Transfer logs only (group Outflow above); the release keeps the figures of the earlier sources under reconciliation.eth to reconcile them freeze by freeze, and reports the export's row cap on its own rule under reconciliation.eth.published_history_row_cap. The export_split figures are not results of the revised article, and its count-based upper endpoint has no counterpart in it.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| freezes the export covers | `independent/outputs/tables/outflow.json` `export_split.original_covered.freezes` | 2546 | `results/exact_outflows.json` `reconciliation.eth.by_published_subset.covered.freezes` | 2546 | yes |
| of them with an outgoing transfer, on the export | `independent/outputs/tables/outflow.json` `export_split.original_covered.movers` | 99 | `results/exact_outflows.json` `reconciliation.eth.by_published_subset.covered.published_movers` | 99 | yes |
| amount on the export (million USDT) | `independent/outputs/tables/outflow.json` `export_split.original_covered.million_usdt` | 50.78 | `results/exact_outflows.json` `reconciliation.eth.by_published_subset.covered.published_usdt` | 50784291.865391 | yes |
| freezes the export lacks | `independent/outputs/tables/outflow.json` `export_split.recovered.freezes` | 563 | `results/exact_outflows.json` `reconciliation.eth.by_published_subset.recovered.freezes` | 563 | yes |
| of them with an outgoing transfer | `independent/outputs/tables/outflow.json` `export_split.recovered.movers` | 19 | `results/exact_outflows.json` `reconciliation.eth.by_published_subset.recovered.exact_movers` | 19 | yes |
| their amount (million USDT) | `independent/outputs/tables/outflow.json` `export_split.recovered.million_usdt` | 37.87 | `results/exact_outflows.json` `reconciliation.eth.by_published_subset.recovered.exact_usdt` | 37871580.904382 | yes |
| both parts: freezes with an outgoing transfer | `independent/outputs/tables/outflow.json` `export_split.combined.movers` | 118 | `results/exact_outflows.json` `reconciliation.eth.published.movers` | 115 | no |
| both parts: amount (million USDT) | `independent/outputs/tables/outflow.json` `export_split.combined.million_usdt` | 88.66 | `results/exact_outflows.json` `reconciliation.eth.published.gross_outflow_raw` | 88547038287604 | no |
| export histories at the row cap | `independent/outputs/tables/outflow.json` `export_split.capped_histories` | 45 | `results/exact_outflows.json` `reconciliation.eth.published_history_row_cap.at_cap.freezes` | 73 | no |
| count-based upper endpoint of the share (%) | `independent/outputs/tables/outflow.json` `export_split.count_upper_endpoint_pct` | 5.243 | none |  |  |

### Authority audit (predates the revised article)

The independent audit table was built for the submitted version from its own evidence matrix (independent/data/authority/coalition_matrix.json) and its own role reads (independent/data/authority/role_reads.json). The revised article gives the Tron owner wallet as a configuration reconstructed at a stated block and marks it with a tier of its own (summary.tier_meaning in results/coalition_audit.json); the independent matrix records that cell with the tier of a read kept only in a report. The revised article also repeats every Ethereum read at earlier blocks and records each read with its endpoints (results/authority_pinned_reads.json). Counts are shown side by side; agreement is not required.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| deployments | `independent/outputs/tables/audit.json` `summary.deployments` | 16 | `results/coalition_audit.json` `summary.n_deployments` | 16 | yes |
| block of the Ethereum role reads | `independent/data/authority/role_reads.json` `USDT-ETH.block` | 25941326 | `results/authority_pinned_reads.json` `ethereum.block.number` | 25941326 | yes |
| cells | `independent/outputs/tables/audit.json` `summary.cells` | 48 | `results/coalition_audit.json` `summary.cell_census.n_cells` | 48 | yes |
| cells with positive evidence | `independent/outputs/tables/audit.json` `summary.positive_evidence_cells` | 18 | `results/coalition_audit.json` `summary.cell_census.backed` | 18 | yes |
| cells without public evidence | `independent/outputs/tables/audit.json` `summary.unbacked_cells` | 28 | `results/coalition_audit.json` `summary.cell_census.unbacked` | 28 | yes |
| searches that found no path | `independent/outputs/tables/audit.json` `summary.negative_searches` | 2 | `results/coalition_audit.json` `summary.cell_census.not_found` | 2 | yes |
| deployments with a recorded transfer gate | `independent/outputs/tables/audit.json` `summary.transfer_supported_paths` | 13 | `results/coalition_audit.json` `summary.per_operation_status.transfer.backed` | 13 | yes |
| of them needing one signature | `independent/outputs/tables/audit.json` `summary.one_signature_transfer_paths` | 7 | `results/coalition_audit.json` `summary.transfer_recorded_min_keys_equal_one.#` | 7 | yes |
| redemption cells resting on issuer terms | `independent/outputs/tables/audit.json` `summary.documentary_redemption_cells` | 4 | `results/coalition_audit.json` `summary.per_operation_status.redeem.documentary` | 4 | yes |
| evidence tier of the USDT transfer gate on Tron | `independent/data/authority/coalition_matrix.json` `deployments.USDT-TRON.transfer.tier` | B | `results/coalition_audit.json` `summary.cell_census.rows[deployment=USDT-TRON,operation=transfer].cell_tier` | R | no |
| USDT owner wallet on Ethereum: executions | `independent/outputs/tables/audit.json` `workflow.usdt_eth_executions` | 5338 | `results/contribution_summary.json` `workflow.gates[deployment_label=USDT].executions` | 5338 | yes |
| USDT owner wallet on Ethereum: submissions and confirmations | `independent/outputs/tables/audit.json` `workflow.usdt_eth_submission_confirmation_records` | 22082 | `results/contribution_summary.json` `workflow.gates[deployment_label=USDT].pre_execution_records` | 22082 | yes |
| FDUSD gate: executions | `independent/outputs/tables/audit.json` `workflow.fdusd_safe_executions` | 2175 | `results/contribution_summary.json` `workflow.gates[deployment_label=FDUSD].executions` | 2175 | yes |
| recorded and observed threshold of each gate | `independent/outputs/tables/audit.json` `gate_checks` |  | none |  |  |

### Forecast evaluation (predates the revised article)

The independent forecast table evaluates the lognormal baseline and the signer-level models of the submitted version. The revised article adds a baseline by the call type known at submission, calls the evaluation exploratory, and reports that this baseline has the highest pooled score on both wallets (results/timing_robustness.json, chains.<chain>.call_type). The fits were run separately on each side; the values are shown side by side and agreement is not required. Every other field of the independent table (fitted parameters, scores of single models, periods, intervals, calibration by period) is compared with nothing.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| Ethereum: date of the single split | `independent/outputs/tables/forecast.json` `eth.initial.split_date` | 2025-05-27 | `results/timing_model.json` `models.eth.heldout_cut_utc` | 2025-05-27 | yes |
| Ethereum: training proposals | `independent/outputs/tables/forecast.json` `eth.initial.training` | 1260 | `results/timing_model.json` `models.eth.training_proposals` | 1260 | yes |
| Ethereum: held-out proposals | `independent/outputs/tables/forecast.json` `eth.initial.held_out` | 1424 | `results/timing_model.json` `models.eth.heldout_proposals` | 1424 | yes |
| Ethereum: proposals in the rolling periods | `independent/outputs/tables/forecast.json` `eth.rolling.pooled.N` | 1059 | `results/timing_robustness.json` `chains.eth.rolling.pooled.deadline_calibration.3600.n` | 1059 | yes |
| Ethereum: pooled score difference, lognormal baseline less shared-frailty model | `independent/outputs/tables/forecast.json` `eth.rolling.pooled.diff` | -0.08832057947168247 | `results/timing_robustness.json` `chains.eth.rolling.pooled.interval_target_refit.7.b0_minus_q4` | -0.08829106810336605 | yes |
| Ethereum: completed within one hour, rolling periods (%) | `independent/outputs/tables/forecast.json` `eth.calibration[deadline_s=3600].observed_km_pct` | 36.908912617127854 | `results/timing_robustness.json` `chains.eth.rolling.pooled.deadline_calibration.3600.observed_completion_km` | 0.36908912617127854 | yes |
| Tron: date of the single split | `independent/outputs/tables/forecast.json` `tron.initial.split_date` | 2026-04-02 | `results/timing_model.json` `models.tron.heldout_cut_utc` | 2026-04-02 | yes |
| Tron: training proposals | `independent/outputs/tables/forecast.json` `tron.initial.training` | 4932 | `results/timing_model.json` `models.tron.training_proposals` | 4932 | yes |
| Tron: held-out proposals | `independent/outputs/tables/forecast.json` `tron.initial.held_out` | 2691 | `results/timing_model.json` `models.tron.heldout_proposals` | 2691 | yes |
| Tron: proposals in the rolling periods | `independent/outputs/tables/forecast.json` `tron.rolling.pooled.N` | 4982 | `results/timing_robustness.json` `chains.tron.rolling.pooled.deadline_calibration.3600.n` | 4982 | yes |
| Tron: pooled score difference, lognormal baseline less shared-frailty model | `independent/outputs/tables/forecast.json` `tron.rolling.pooled.diff` | 0.07164500036107882 | `results/timing_robustness.json` `chains.tron.rolling.pooled.interval_target_refit.7.b0_minus_q4` | 0.0702387121902271 | no |
| Tron: completed within one hour, rolling periods (%) | `independent/outputs/tables/forecast.json` `tron.calibration[deadline_s=3600].observed_km_pct` | 54.41589723002834 | `results/timing_robustness.json` `chains.tron.rolling.pooled.deadline_calibration.3600.observed_completion_km` | 0.5441589723002834 | yes |

### Tables of the withdrawn analyses (independent only)

These tables belong to the analyses that the revised article withdrew; independent/NOTE.md names them. The article does not rely on them, the release runs neither, and the result file of one of them that the release retains is not regenerated and is compared with nothing.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| every field | `independent/outputs/tables/placebo.json` `*` |  | none |  |  |
| every field | `independent/outputs/tables/conditional.json` `*` |  | none |  |  |

### Internal checks of the independent implementation (independent only)

Each is a check of that implementation against itself and has no counterpart here.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| Ethereum: addresses on which its two cohort constructions differ | `independent/outputs/tables/lifecycle.json` `eth.sequential_replay_mismatches` | 0 | none |  |  |
| Tron: addresses on which its two cohort constructions differ | `independent/outputs/tables/lifecycle.json` `tron.sequential_replay_mismatches` | 0 | none |  |  |

### Result files without a counterpart (release only)

The tables of the independent implementation hold no counterpart of these result files and fields.

| Quantity | Independent: file, field | Value | Release: file, field | Value | Coincide |
|---|---|---|---|---|---|
| in-window outflow on Tron | none |  | `results/exact_outflows.json` `chains.tron` |  |  |
| balances at the proposal and at the freeze, funds at stake | none |  | `results/balance_at_freeze.json` `*` |  |  |
| comparison with external measurements | none |  | `results/external_validation.json` `*` |  |  |
| baseline by call type and roll-back periods | none |  | `results/timing_robustness.json` `chains.<chain>.call_type, chains.<chain>.rollback` |  |  |
| first outcomes by freeze-year cohort and by size | none |  | `results/lifecycle_by_cohort.json` `*` |  |  |
| freeze census of USDY | none |  | `results/contribution_summary.json` `workflow.transaction_shapes[deployment=USDY]` |  |  |

## The earlier Ethereum transfer list

The per-freeze drain tables of this release were first computed on a list of USDT transfers per address that
a third party had prepared. The full list, with all its columns, is not in this release: the
pipeline reads `data/eth_histories/`, which the authors fetched from the ledger. The
independent package holds a reduced extract of the list, `independent/data/raw/eth/export_extract.json.gz`: per address,
the block, timestamp, sender, recipient, value in base units of each row, at most 1000 rows
for an address. The table sets that extract beside the store.
`results/eth_histories_export_comparison.json` sets the full list beside the store.

| Quantity | Field of `earlier_transfer_list` | Value |
|---|---|---|
| addresses in the extract | `extract.addresses` | 2672 |
| of them with rows | `extract.addresses_with_rows` | 2609 |
| rows in the extract | `extract.rows` | 176808 |
| addresses holding 1000 rows in the extract | `extract.addresses_at_row_cap` | 52 |
| addresses in the store | `store.addresses` | 2609 |
| addresses in both | `extract_against_store.addresses_in_both` | 2609 |
| extract rows found among the first 1000 store rows of the address | `extract_against_store.extract_rows_found_in_store` | 176808 |
| extract rows not found there | `extract_against_store.extract_rows_not_in_store` | 0 |
| addresses whose extract is the first 1000 store rows, in order | `extract_against_store.addresses_whose_extract_is_the_first_rows_of_the_store_in_order` | 2609 |
| rows of the full list (`transfers_202609031459.csv`) | `full_list_against_extract.list_rows` | 176603 |
| of them found in the extract on the same columns | `full_list_against_extract.list_rows_found_in_extract` | 176603 |

The last two rows were measured where the authors' copy of the full list was present,
and are carried over unchanged where it is not.

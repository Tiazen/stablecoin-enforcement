# MANIFEST

Manuscript: *Measuring Stablecoin Enforcement: Authority, Approval Performance and Post-Freeze Outcomes*.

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

`scripts/make_paper_assets.py` writes each generated file from the result files named in its row and writes
`latex/generated-results.tex`, the macros behind every number in the text;
`python3 scripts/make_paper_assets.py --macro-table` lists each macro with its result file and field.
`latex/supp-model-specification.tex` (Model specification, text of the Supplementary Note) is not a float; the same script writes it from `results/timing_robustness.json` (`scripts/timing_robustness.py`).

## Manuscript source and generated fragments

| Holds | File | Generator or source | sha256 (first 16) | Size | Status |
|---|---|---|---|---|---|
| Article source (canonical) | `latex/main.tex` | `author-maintained LaTeX` | `377551eb9fda3e9f` | 80K | frozen |
| Supplementary Note source | `latex/supplement.tex` | `author-maintained LaTeX` | `8fe714ae1dc442ec` | 42K | frozen |
| Bibliography | `latex/references.bib` | `author-maintained BibTeX` | `d0b387b99adb59f4` | 16K | frozen |
| Every number printed in the text, as macros | `latex/generated-results.tex` | `scripts/make_paper_assets.py` | `339cb1e781fd8d3d` | 66K | frozen |
| Model specification, text of the Supplementary Note | `latex/supp-model-specification.tex` | `scripts/make_paper_assets.py` | `53a15f39d901bc70` | 20K | frozen |
| Table 11 | `latex/table-atstake.tex` | `scripts/make_paper_assets.py` | `cfba9f8b3195e071` | 850B | frozen |
| Table 14 | `latex/table-bysize.tex` | `scripts/make_paper_assets.py` | `27a690d2dc6087d5` | 1K | frozen |
| Table 9 | `latex/table-calibration.tex` | `scripts/make_paper_assets.py` | `959da2756a944355` | 1K | frozen |
| Table 7 | `latex/table-calltype.tex` | `scripts/make_paper_assets.py` | `b3a200875dbd5753` | 2K | frozen |
| Table 12 | `latex/table-cohorts.tex` | `scripts/make_paper_assets.py` | `29d18a28e1254796` | 1K | frozen |
| Table 5 | `latex/table-gaps.tex` | `scripts/make_paper_assets.py` | `73b498aa24ebc4d8` | 404B | frozen |
| Table 13 | `latex/table-lifecycle.tex` | `scripts/make_paper_assets.py` | `f2f5a8cf08060cea` | 1K | frozen |
| Table 10 | `latex/table-outflows.tex` | `scripts/make_paper_assets.py` | `0a30a5a4290c8a53` | 835B | frozen |
| Table 8 | `latex/table-periods.tex` | `scripts/make_paper_assets.py` | `d73190526f49464d` | 2K | frozen |
| Table 6 | `latex/table-sixmodel.tex` | `scripts/make_paper_assets.py` | `3db8fac8109b153f` | 785B | frozen |
| Table S1 | `latex/table-supp-authority-matrix.tex` | `scripts/make_paper_assets.py` | `3bc4fd6ac40c54a1` | 767B | frozen |
| Table S4 | `latex/table-supp-bitok-windows.tex` | `scripts/make_paper_assets.py` | `ebe914e59a2f9c48` | 3K | frozen |
| Table S3 | `latex/table-supp-blocksec-differences.tex` | `scripts/make_paper_assets.py` | `fc86ae67400141de` | 2K | frozen |
| Table S12 | `latex/table-supp-bysize-blocks.tex` | `scripts/make_paper_assets.py` | `87e66d02719a674b` | 1K | frozen |
| Table S8 | `latex/table-supp-calltype-periods.tex` | `scripts/make_paper_assets.py` | `fe6ea3fee2fccf8a` | 5K | frozen |
| Table S11 | `latex/table-supp-cohort-tests.tex` | `scripts/make_paper_assets.py` | `44a66b36449449d2` | 2K | frozen |
| Table S13 | `latex/table-supp-decomposition.tex` | `scripts/make_paper_assets.py` | `90c1e0afb4258c80` | 2K | frozen |
| Table S7 | `latex/table-supp-fit-resolution.tex` | `scripts/make_paper_assets.py` | `4d8838a5a4f8fb4a` | 2K | frozen |
| Table S5 | `latex/table-supp-models.tex` | `scripts/make_paper_assets.py` | `52a6133e6e9e301c` | 927B | frozen |
| Table S6 | `latex/table-supp-native-rolling.tex` | `scripts/make_paper_assets.py` | `6e2ba90e1da2f153` | 649B | frozen |
| Table S9 | `latex/table-supp-refit-eth.tex` | `scripts/make_paper_assets.py` | `006ccfb62258ba56` | 5K | frozen |
| Table S10 | `latex/table-supp-refit-tron.tex` | `scripts/make_paper_assets.py` | `939ecdb03984a8fa` | 5K | frozen |
| Table S2 | `latex/table-supp-tron-write-sites.tex` | `scripts/make_paper_assets.py` | `5314fb80c5aceb65` | 2K | frozen |
| Table 1 | `latex/table-transfer-gates.tex` | `scripts/make_paper_assets.py` | `7c3aaadc4278ff43` | 935B | frozen |
| Table 3 | `latex/table-validation.tex` | `scripts/make_paper_assets.py` | `45a9859dab3580f0` | 1K | frozen |
| Table 4 | `latex/table-windows-year.tex` | `scripts/make_paper_assets.py` | `8d4354202d46df20` | 675B | frozen |
| Table 2 | `latex/table-workflows.tex` | `scripts/make_paper_assets.py` | `dcf84c13b07dd325` | 729B | frozen |
| Fig. S1 | `latex/figures/control-routes.tex` | `author-maintained TikZ diagram` | `c3341b3bceff668f` | 719B | frozen |
| Fig. 5 | `latex/figures/first-freeze-outcomes.tex` | `author-maintained TikZ diagram` | `9480ef205747849b` | 1K | frozen |
| Fig. 3 | `latex/figures/notice-timeline.tex` | `author-maintained TikZ diagram` | `5206230b8dc87e37` | 2K | frozen |
| Fig. 4 | `latex/figures/rolling-scores.tex` | `scripts/make_paper_assets.py` | `a023f9227a79e104` | 2K | frozen |
| Fig. 1 | `latex/figures/study-map.tex` | `author-maintained TikZ diagram` | `0a3694f14eda9c2c` | 2K | frozen |
| Fig. 2 | `latex/figures/usdt-control-path.tex` | `author-maintained TikZ diagram` | `c7a7c8b6af23f087` | 2K | frozen |

`latex/ieee-access/` holds the same article as built in the journal's format: its text, the
Data and Code Availability and Acknowledgment sections, which `latex/main.tex` also reads,
and copies of the fragments above. Those files are a build of the rows above and are not
listed separately.

## Result files

| Role | File | Generator or source | sha256 (first 16) | Size | Status |
|---|---|---|---|---|---|
| Authority audit: evidence tier of every deployment and operation | `results/coalition_audit.json` | `scripts/coalition_audit.py` | `6596f1b682e32632` | 221K | frozen |
| Ledger of every role, storage and code read with its block and endpoints | `results/authority_pinned_reads.json` | `scripts/survey_issuers.py --offline (every mode)` | `6450e78a8584a0a9` | 1M | frozen |
| Token records at the pinned block | `results/cross_issuer_survey.json` | `scripts/survey_issuers.py --offline` | `a56f275a08d10be4` | 256K | frozen |
| Delegate-contract records at the pinned block | `results/cross_issuer_aux.json` | `scripts/survey_issuers.py --offline --aux` | `4c9ae685e91060bb` | 131K | frozen |
| Freeze workflows, gate logs and paired windows | `results/cross_issuer_windows.json` | `scripts/survey_issuers.py --offline --windows` | `ae586016c7270e9b` | 43K | frozen |
| Tron owner-wallet reading and its event-history argument | `results/cross_issuer_tron.json` | `scripts/survey_issuers.py --offline --tron` | `92961c1655dd3042` | 909B | frozen |
| Survey report whose quoted reads the audit cites | `results/cross_issuer.md` | `scripts/survey_issuers.py output with author-written prose` | `8610865d005ecf30` | 53K | frozen |
| Report of the audit census, compared with the audit by a regression test | `results/coalition_model.md` | `author-written report; tests/test_coalition_audit.py reads it` | `c7149ceb13218777` | 14K | frozen |
| Freeze workflows by deployment and first-freeze outcome cross-check | `results/contribution_summary.json` | `scripts/contribution_summary.py` | `72a0e7d619e7ee8e` | 39K | frozen |
| Proposal windows by year and descriptive lifecycle counts | `results/outputs.json` | `scripts/make_outputs.py` | `5beab9d34662d09e` | 7K | frozen |
| Approval clocks, gap benchmark and single-split forecasts | `results/timing_model.json` | `scripts/approval_model.py --stage estimate --timing-only` | `4fb98ee606782145` | 71K | frozen |
| Timing report | `results/timing_model.md` | `scripts/approval_model.py --stage estimate --timing-only` | `3bdb6375f8fd1a61` | 4K | frozen |
| Signer-level approval estimates | `results/approval_signers.csv` | `scripts/approval_model.py --stage estimate --timing-only` | `bf84d319e2c76f26` | 2K | frozen |
| Rolling-origin evaluation, six models, roll-back periods, calibration | `results/timing_robustness.json` | `scripts/timing_robustness.py` | `f78d4a2674aa3eb5` | 6M | frozen |
| Rolling-origin report | `results/timing_robustness.md` | `scripts/timing_robustness.py` | `5b5556fd531be344` | 116K | frozen |
| Score difference and interval per rolling period | `results/timing_robustness_periods.csv` | `scripts/timing_robustness.py` | `165caf70ba02845c` | 36K | frozen |
| Comparison with BitOK and BlockSec on their own definitions | `results/external_validation.json` | `scripts/external_validation.py` | `b8a686d606db58b1` | 190K | frozen |
| External-validation report | `results/external_validation.md` | `scripts/external_validation.py` | `8ea4c8feadf82a17` | 35K | frozen |
| In-window outflows from complete Transfer logs, with reconciliation | `results/exact_outflows.json` | `scripts/exact_outflows.py` | `e5fc8c0c9b2d308d` | 60K | frozen |
| In-window outflow report | `results/exact_outflows.md` | `scripts/exact_outflows.py` | `bd7b624e1fe7457d` | 14K | frozen |
| Balance at the proposal and at the freeze, funds at stake, size classes | `results/balance_at_freeze.json` | `scripts/balance_at_freeze.py` | `23d59cfe02273df5` | 96K | frozen |
| Balance report | `results/balance_at_freeze.md` | `scripts/balance_at_freeze.py` | `b6d90578aeb75df6` | 28K | frozen |
| First-freeze cumulative incidence with intervals and snapshot verification | `results/lifecycle_survival.json` | `scripts/lifecycle_survival.py` | `3e7113d51ccf46b7` | 41K | frozen |
| Lifecycle report | `results/lifecycle_survival.md` | `scripts/lifecycle_survival.py` | `dbfad6b92decc6ca` | 48K | frozen |
| Incidence by freeze-year cohort and cross-chain decomposition | `results/lifecycle_by_cohort.json` | `scripts/lifecycle_survival.py` | `715ba41bbb11757d` | 236K | frozen |
| First-freeze cohort, Ethereum | `results/lifecycle_cohort_ethereum.csv` | `scripts/lifecycle_survival.py` | `210b6410a3eb44c9` | 239K | frozen |
| First-freeze cohort, Tron | `results/lifecycle_cohort_tron.csv` | `scripts/lifecycle_survival.py` | `110ee0287533b657` | 571K | frozen |
| Upstream digests of every generated file | `results/provenance.json` | `scripts/check_provenance.py --update` | `dc9bf6207bf62559` | 68K | frozen |

## Inputs and caches

| Role | File | Generator or source | sha256 (first 16) | Size | Status |
|---|---|---|---|---|---|
| Ethereum AddedBlackList events | `data/eth_added.csv` | `scripts/fetch_eth_events.py` | `d3e69c5ff4e5bb1f` | 412K | frozen |
| Ethereum RemovedBlackList events | `data/eth_removed.csv` | `scripts/fetch_eth_events.py` | `d651bb98f8cc4380` | 46K | frozen |
| Ethereum DestroyedBlackFunds events | `data/eth_destroyed.csv` | `scripts/fetch_eth_events.py` | `8eef5453400ba85a` | 182K | frozen |
| Tron blacklist, removal and destruction events | `data/tron_blacklist_events.csv` | `scripts/fetch_tron_blacklist_events.py` | `1ad2ad8edfad451d` | 1M | frozen |
| Tron transaction order inside blocks with several events for one address | `data/tron_blacklist_tx_index.csv` | `TronGrid block reads; see scripts/lifecycle_order.py` | `d74dc91a137df097` | 342B | frozen |
| Ethereum owner-wallet events with signer and log order | `data/eth_multisig_events.csv` | `scripts/approval_model.py --stage fetch` | `3fd3bdbe5ac6e1ca` | 4M | frozen |
| Tron owner-wallet events | `data/tron_multisig_events.csv` | `scripts/derive_tron_windows.py` | `a483773cac4b699e` | 4M | frozen |
| Tron confirmations, revocations and owner changes | `data/tron_multisig_confirmations.csv` | `scripts/approval_model.py --stage fetch` | `ca1ac41009c7a7b9` | 3M | frozen |
| Tron freeze windows, one row per freeze | `data/tron_freeze_windows_input.csv` | `scripts/derive_tron_freeze_windows.py` | `71878e07a06de558` | 510K | frozen |
| Sender-filtered Transfer logs inside every Ethereum freeze window | `data/exact_outflows_eth.csv` | `scripts/fetch_exact_outflows.py` | `8b0a4eb06632ecd3` | 97K | frozen |
| Sender-filtered Transfer logs inside every Tron freeze window | `data/exact_outflows_tron.csv` | `scripts/fetch_exact_outflows.py` | `8fd5a0bb820cb179` | 1M | frozen |
| Fetch status and boundary positions of every freeze | `data/exact_outflows_fetch_status.csv` | `scripts/fetch_exact_outflows.py` | `9e265c383ce7551a` | 1M | frozen |
| TronScan copy of the Tron in-window Transfer logs, for the cross-provider check | `data/exact_outflows_tronscan.csv` | `scripts/fetch_exact_outflows.py --verify-tronscan` | `42eabb1a50a78cb2` | 1M | frozen |
| Fetch status of that copy | `data/exact_outflows_tronscan_status.csv` | `scripts/fetch_exact_outflows.py --verify-tronscan` | `aeaa4f22c81f7eed` | 671K | frozen |
| Entry call of every Ethereum owner-wallet submission | `data/eth_submission_calls.csv` | `scripts/fetch_submission_calls.py` | `fa3f0e27f7d325fc` | 2M | frozen |
| Entry call of every Tron owner-wallet submission | `data/tron_submission_calls.csv` | `scripts/fetch_submission_calls.py` | `883dd26c5e7369b6` | 3M | frozen |
| Fetch status of the submission calls | `data/submission_calls_fetch_status.json` | `scripts/fetch_submission_calls.py` | `3196ad2d6b96bb2a` | 40K | frozen |
| Token events outside an owner-wallet execution, with the call that emitted each | `data/token_events_outside_wallet.csv` | `scripts/fetch_submission_calls.py` | `a0022af2cfef1c4c` | 18K | frozen |
| Calls of those senders up to the wallet's first executed call on the token | `data/token_owner_calls_before_wallet.csv` | `scripts/fetch_submission_calls.py` | `998c12bcd50dca83` | 2K | frozen |
| Archive balance reads of every Ethereum freeze, per endpoint | `data/balance_at_freeze/eth_rpc.jsonl.gz` | `scripts/fetch_balances_at_freeze.py --eth` | `cadc4bb134ba4465` | 1M | frozen |
| Tron history sums at the two boundaries of every freeze | `data/balance_at_freeze/tron_history.csv` | `scripts/fetch_balances_at_freeze.py --tron-histories` | `3c9381527e304853` | 1M | frozen |
| Tron history sums at every destruction | `data/balance_at_freeze/tron_history_at_destroy.csv` | `scripts/fetch_balances_at_freeze.py --tron-histories` | `467660537be314c2` | 90K | frozen |
| Digests and fetch records of the history stores behind those sums | `data/balance_at_freeze/tron_history_meta.json` | `scripts/fetch_balances_at_freeze.py --tron-histories` | `f684ac69f50221fd` | 1K | frozen |
| Head-state balance and blacklist flag of every frozen Tron address | `data/balance_at_freeze/tron_head.jsonl.gz` | `scripts/fetch_balances_at_freeze.py --tron-head` | `6ae0016e1e3dd03e` | 527K | frozen |
| Tron blacklist events later than the event file | `data/balance_at_freeze/tron_events_after_snapshot.csv` | `scripts/fetch_balances_at_freeze.py --tron-head` | `ff40593a00efda93` | 197K | frozen |
| Read record of those later events | `data/balance_at_freeze/tron_events_after_snapshot.json` | `scripts/fetch_balances_at_freeze.py --tron-head` | `907655c58971118d` | 297B | frozen |
| Incoming Tron transfers between a freeze and the later level its balance is tested against | `data/tron_later_inflows.csv` | `scripts/fetch_balances_at_freeze.py --tronscan` | `6ed059259ea22f86` | 2M | frozen |
| Read status of each of those windows | `data/tron_later_inflows_status.csv` | `scripts/fetch_balances_at_freeze.py --tronscan` | `5883388014ccec3e` | 206K | frozen |
| Tron histories compared with a second listing, one row per freeze compared | `data/tron_history_completeness.csv` | `scripts/fetch_balances_at_freeze.py --tronscan` | `c41fb50baef4f88d` | 111K | frozen |
| Transfers found in only one of the two, if any | `data/tron_history_differences.csv` | `scripts/fetch_balances_at_freeze.py --tronscan` | `634c09f56b051aaf` | 51B | frozen |
| Raw chain responses that fix and verify the lifecycle snapshot blocks | `data/lifecycle_snapshot` | `scripts/lifecycle_survival.py --fetch-snapshot` | `fe1514b942b30fd3` | 1M in 64 files | frozen |
| Raw responses behind every authority read and gate log | `data/authority/pinned` | `scripts/survey_issuers.py (every mode, without --offline)` | `a680a88327d6432d` | 8M in 3 files | frozen |
| Earlier head-state capture the pinned reads are compared with | `data/authority/unpinned_capture` | `frozen copy of the earlier survey files` | `5835a4f5995c0549` | 263K in 4 files | frozen |
| Verified source of the Tron token and of its owner wallet, as the explorer published it | `data/authority/tron_source` | `scripts/survey_issuers.py --tron, from the cached explorer response` | `c3b3375709a3e453` | 40K in 11 files | frozen |
| Dated source excerpts of the USDT token and its owner wallet | `data/authority/usdt-source-supplement-2026-09-10.md` | `verified-source page excerpts with retrieval record` | `850df86f82bb7765` | 9K | frozen |
| Issuer terms the audit cites: address, dates and checksum of each document, and the cited clauses as short excerpts | `data/terms/snapshots.json` | `scripts/coalition_audit.py --excerpts, from the full texts, which are not redistributed` | `dd931b299b3be8cf` | 13K | frozen |
| Transaction metadata behind the freeze-workflow destinations | `data/tx_cache.json` | `scripts/survey_issuers.py --windows` | `69dfa2caddbda886` | 858K | frozen |
| BitOK event tables, proposal tables, scripts and licences (third party) | `data/external/bitok` | `scripts/external_validation.py --fetch` | `84f1614a697cd0e9` | 4M in 16 files | frozen |
| BlockSec figures with the page line each was read from (third party) | `data/external/blocksec` | `scripts/external_validation.py --fetch` | `6a9eae379f03ddaa` | 16K in 1 files | frozen |
| Submission calldata of unexecuted proposals in the BitOK window | `data/external/onchain` | `scripts/external_validation.py --fetch` | `abe0bb20718c6e49` | 256K in 1 files | frozen |
| Last commit and digest of each event file in the authors' repository | `data/external/our_event_files_git.json` | `scripts/external_validation.py --record-git` | `75276719f44ec07f` | 2K | frozen |
| Per-deployment freeze-event censuses | `results/logs` | `scripts/survey_issuers.py` | `f5cbe324555736e3` | 2M in 33 files | frozen |
| Transfer histories of the covered Ethereum blacklist addresses, to the end block | `data/eth_histories` | `scripts/fetch_eth_histories.py` | `c7e4bc7d33d197a6` | 19M in 1 files | frozen |
| Fetch status of the covered-address histories | `data/eth_histories_status.csv` | `scripts/fetch_eth_histories.py` | `e0e2edce4e06212a` | 180K | frozen |
| Addresses requested for the covered-address histories | `data/eth_histories_spec.csv` | `frozen copy; input of scripts/fetch_eth_histories.py` | `6225d1aaa295b2a2` | 110K | frozen |
| Refetched histories of the frozen addresses that list lacks | `data/eth_coverage_gap_history.ndjson` | `scripts/fetch_eth_control_history.py` | `fdcb3f454a246a81` | 21M | frozen |
| Fetch status of those histories | `data/eth_coverage_gap_status.csv` | `scripts/fetch_eth_control_history.py` | `f86da7c47b4b6b46` | 28K | frozen |
| Addresses requested for those histories | `data/eth_coverage_gap_spec.csv` | `distinct addresses of results/eth_coverage_gap.csv` | `edceaccf05176c81` | 24K | frozen |
| Tron transfers around each freeze window (earlier pull) | `data/tron_drain_transfers.csv` | `scripts/fetch_tron_drain.py` | `cbff145ff02b8b81` | 13M | frozen |
| Address list of the first Tron history fetch | `data/ident_cohort_spec_tron.csv` | `frozen copy; input of scripts/fetch_identification_cohort.py` | `119c947571eb8f3a` | 849K | frozen |
| Fetch record of the first Tron history store | `data/ident_history_tron_status.csv` | `scripts/fetch_identification_cohort.py` | `c64fa44c4cd8710e` | 898K | frozen |
| Address list of the deeper Tron history fetch | `data/drain_balance_spec_tron.csv` | `scripts/classify_drain.py, with the first store present` | `9d595c2cc82905e1` | 7K | frozen |
| Fetch record of the deeper Tron history store | `data/drain_balance_tron_status.csv` | `scripts/fetch_identification_cohort.py` | `c6d9ec4349c044d3` | 44K | frozen |

DATA.md says how each input was obtained, how to refetch it, and which inputs are too large
to ship.

## Supporting files

| Role | File | Generator or source | sha256 (first 16) | Size | Status |
|---|---|---|---|---|---|
| Ethereum freeze windows, one row per freeze | `results/eth_windows_derived.csv` | `scripts/derive_eth_windows.py` | `6b5c2a5d46824ce4` | 299K | frozen |
| Tron owner-wallet windows, all proposal types | `results/tron_windows_derived.csv` | `scripts/derive_tron_windows.py` | `7c2c8bd694a705aa` | 2M | frozen |
| Per-freeze outflow on the row-capped histories, Ethereum | `results/drain_eth_final.csv` | `scripts/derive_drain_tables.py` | `e7111bd72505877e` | 252K | frozen |
| Per-freeze outflow on the earlier pull, Tron | `results/drain_tron_final.csv` | `scripts/derive_drain_tables.py` | `3cea2cc68edf71ed` | 480K | frozen |
| Outflow scalars and window-length series of those tables | `results/drain_summary.json` | `scripts/derive_drain_tables.py` | `0783fea086ee5c21` | 3K | frozen |
| Ethereum outflow series by window length | `results/table_drain_eth.csv` | `scripts/derive_drain_tables.py` | `d7bfe43d27cfad52` | 413B | frozen |
| Window summary | `results/table_windows.csv` | `scripts/make_outputs.py` | `1b80178559a4a4fb` | 197B | frozen |
| Activity-conditioned outflow gradient | `results/table_gradient.csv` | `scripts/make_outputs.py` | `43effe6c13f863a9` | 305B | frozen |
| Lifecycle scalars over completed events | `results/table_lifecycle.csv` | `scripts/make_outputs.py` | `b6155e6724cbfabd` | 592B | frozen |
| Lifecycle counts by year | `results/table_lifecycle_by_year.csv` | `scripts/make_outputs.py` | `12b40d2a1d937d36` | 594B | frozen |
| Freeze-to-destruction latency of completed events | `results/eth_burn_latency.csv` | `scripts/make_outputs.py` | `46ade67230d683ef` | 117K | frozen |
| Freeze-to-release latency of completed events | `results/eth_unban_latency.csv` | `scripts/make_outputs.py` | `4da4ee14c3878bab` | 29K | frozen |
| Window distribution plot | `latex/fig-windows.pdf` | `scripts/make_outputs.py` | `e97bf7eab932d7ee` | 31K | frozen |
| Outflow-gradient plot | `latex/fig-drain-gradient.pdf` | `scripts/make_outputs.py` | `21073fcae805a802` | 15K | frozen |
| Lifecycle latency plot | `latex/fig-lifecycle-data.pdf` | `scripts/make_outputs.py` | `ef73c49ea45d3fba` | 17K | frozen |
| Annual blacklist-count plot | `latex/fig-ban-counts.pdf` | `scripts/make_outputs.py` | `f8ebaf65df261092` | 13K | frozen |
| Window-tail diagnostics | `results/anomaly_diagnostics.json` | `scripts/diagnose_anomalies.py` | `c28257a4375b47da` | 10K | frozen |
| Lifecycle tie and ordering record | `results/lifecycle_order.json` | `scripts/lifecycle_order.py` | `0c8d7c26a984dba3` | 1K | frozen |
| Outflow classification on the earlier histories | `results/drain_classified.json` | `scripts/classify_drain.py` | `4a97f0ba380c3d45` | 9K | frozen |
| Outflow classification report | `results/drain_classified.md` | `scripts/classify_drain.py` | `0710f0cd83c1f0a7` | 37K | frozen |
| Per-freeze classification and balance at submission, Ethereum | `results/drain_classified_eth.csv` | `scripts/classify_drain.py` | `d14ba25bf1b3f921` | 502K | frozen |
| Per-freeze classification and balance at submission, Tron | `results/drain_classified_tron.csv` | `scripts/classify_drain.py` | `2c1aa82de28d0330` | 1M | frozen |
| Transfer chains between frozen addresses | `results/drain_principal_chains.csv` | `scripts/classify_drain.py` | `28efe46e4f79c832` | 1M | frozen |
| Freezes the row-capped histories do not cover | `results/eth_coverage_gap.csv` | `scripts/classify_drain.py` | `3caa712654f1f8ac` | 50K | frozen |
| Tron balance at submission, kept in place of the raw history store | `results/drain_balance_tron.csv` | `scripts/classify_drain.py` | `a6f01affc2b5da26` | 608K | frozen |
| Run record of the classification | `results/drain_classified_run.json` | `scripts/classify_drain.py` | `—` | 87B | rewritten every run, not pinned |
| Recovered histories, per freeze | `results/eth_coverage_gap_recovered.csv` | `scripts/analyse_coverage_gap.py` | `baa77c3966a30e98` | 56K | frozen |
| Recovered-history summary | `results/eth_coverage_gap_recovered.json` | `scripts/analyse_coverage_gap.py` | `edfe1dd95b3d4b02` | 3K | frozen |
| Balance at the proposal and at the freeze, Ethereum, one row per freeze | `data/eth_balance_at_freeze.csv` | `scripts/balance_at_freeze.py` | `4d4f3661a216d3bc` | 930K | frozen |
| Balance at the proposal and at the freeze, Tron, one row per freeze | `data/tron_balance_at_freeze.csv` | `scripts/balance_at_freeze.py` | `dbc1d8615ae018b5` | 1M | frozen |
| Agreement of the independent implementation with the result files, quantity by quantity | `results/independent_agreement.json` | `scripts/compare_independent.py` | `4122f4c14c46bbd6` | 69K | frozen |
| Agreement report | `results/independent_agreement.md` | `scripts/compare_independent.py` | `a67f0736928274f3` | 39K | frozen |
| Retained result file of an analysis the article does not use | `results/temporal_placebo.json` | `not regenerated by this release` | `a3df9c270041ac91` | 134K | frozen |
| First Ethereum history source, whose full list is not in the release, compared row by row with the fetched histories | `results/eth_histories_export_comparison.json` | `scripts/compare_eth_export.py, with that list present` | `47f0ba23b1305a39` | 4K | frozen |

The offline run reads or rewrites these files, and no table or figure prints them directly.
The last row is a result file no script in this release regenerates.

## Independent implementation

`independent/` is not listed above. It holds the tracked files of one earlier commit of the
public repository, moved there unchanged, and `independent/NOTE.md`, which says what it is. The commit and
the git tree hash are under `upstream` in `results/independent_agreement.json`, and the
checksum of every file the comparison read is under `inputs_sha256` there;
`independent/data/MANIFEST.json` is that implementation's own list of its data files.

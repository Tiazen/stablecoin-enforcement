# Data

All inputs are public blockchain records. File hashes are in `data/MANIFEST.json`;
`python -m enforcement analyze` checks them before running.

## Cutoffs

| Constant | Value | Applies to |
|---|---|---|
| `ETH_CUTOFF_BLOCK` | 25,941,326 (2026-09-09 17:32:11 UTC) | Ethereum wallet logs, USDT lifecycle, gate logs, role reads |
| `ISSUER_CUTOFF_BLOCK` | 25,940,894 | other issuers' freeze/pause logs |
| `LIFECYCLE_CUTOFF` | 2026-09-08 21:50:21 UTC | lifecycle censoring; end of Tron histories |

## In git (`data/raw`, `data/authority`)

| File | Source | Content |
|---|---|---|
| `eth/wallet_logs.json.gz` | Etherscan | owner-wallet events (`0xc6cd…a828`) |
| `eth/wallet_txs.json.gz` | Etherscan | owner-wallet transactions and constructor |
| `eth/usdt_*.json.gz` | Etherscan | USDT blacklist, release and destruction events |
| `eth/window_outflows.json.gz` | Etherscan | outgoing transfers inside each proposal window |
| `eth/export_extract.json.gz` | Etherscan export, 2026-09-03 | per-address transfer lists, capped at 1,000 rows |
| `tron/wallet_events.json.gz` | TronGrid | owner-wallet events (`TBPx…HgATto`) |
| `tron/wallet_txs.json.gz` | TronGrid | owner-wallet transactions |
| `tron/wallet_creation.json` | Tronscan, TronGrid | wallet creation transaction |
| `tron/usdt_*.json.gz` | TronGrid | USDT lifecycle events |
| `tron/block_tx_order.json.gz` | TronGrid | within-block transaction order |
| `issuers/*.json.gz` | Etherscan | other issuers' freeze/pause logs and checked transactions |
| `authority/coalition_matrix.json` | curated | deployment × operation evidence tiers |
| `authority/role_reads.json` | archive `eth_call` | authority → gate → threshold and signers |
| `authority/gate_logs.json` | Etherscan | gate executions and pre-execution events |
| `authority/source_excerpts.json` | verified sources | contract excerpts with hashes |

## Not in git

Needed only for the placebo analysis.

| File | Size | Content |
|---|---|---|
| `tron/export_histories.json.gz` | 150 MB | Tron USDT histories of frozen addresses (Tronscan export, 2026-09-05/06) |
| `eth/histories.json.gz` | 26 MB | USDT transfer logs of frozen Ethereum addresses |
| `eth/donor_histories.json.gz` | 7 MB | USDT histories of 1,500 sampled counterparties |
| `tron/donor_histories.json.gz` | 32 MB | USDT histories of 1,500 sampled counterparties |

`python -m enforcement.fetch.histories eth` and `... donors` regenerate the last three.

# stablecoin-enforcement

Measurement code for stablecoin freezing authority, multisig approval timing and
post-freeze outcomes of USDT on Ethereum and Tron.

Accompanies *Measuring Stablecoin Enforcement: Authority, Approval Performance and
Post-Freeze Outcomes* (Barger, Danilov, Gorgadze, Zaidenberg).

## Usage

```bash
uv sync
uv run python -m enforcement analyze   # all outputs from data/, offline
uv run python -m enforcement fetch     # re-fetch inputs; API keys in .env (see .env.example)
```

`analyze` writes tables to `outputs/tables/` and figures to `outputs/figures/`, then compares
them with `targets.json`.

## Outputs

| File | Module | Content |
|---|---|---|
| `audit.json` | `analysis/audit.py` | freezing authority, gate thresholds and signers |
| `batching.json` | `analysis/batching.py` | freeze/pause transaction structure across issuers |
| `census.json` | `analysis/census.py` | proposal/freeze pairing, approval-gap benchmark |
| `forecast.json` | `analysis/forecast.py` | time-to-quorum forecasts, rolling evaluation, calibration |
| `outflow.json` | `analysis/outflow.py` | in-window outflow of frozen addresses |
| `placebo.json` | `analysis/placebo.py` | temporal-placebo diagnostic on matched panels |
| `lifecycle.json` | `analysis/lifecycle_cif.py` | first release or destruction (Aalen–Johansen) |
| `conditional.json` | `analysis/conditional.py` | conditional first-outflow model |
| `rolling_scores.pdf` | `analysis/rolling_figure.py` | rolling-period score differences |

## Layout

```
enforcement/       fetch/, build/, models/, stats/, analysis/, verify.py
data/              inputs and MANIFEST.json (see DATA.md)
outputs/           tables and figures
targets.json       expected values
contracts_source/  verified Solidity sources
```

Uses public blockchain records only. On-chain events are ledger operations, not legal outcomes.

## License

MIT

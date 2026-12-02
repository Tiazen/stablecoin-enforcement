# Approval timing: auditable cohorts and common prediction target

Generated offline by `python3 scripts/approval_model.py --stage estimate --timing-only`.
This output contains timing measurements only; it does not estimate target reaction or causal bounds.

## Data and workflow reconstruction

Owner entry/removal and revocation are replayed into signer risk spells. An owner is not exposed while ineligible; re-added owners retain stored approvals. The first standing quorum, not a raw confirmation count, ends the approval clock.

- eth: 5,693 proposals; 5,338 executions; 0 executions without reconstructed quorum.
- tron: 10,756 proposals; 10,631 executions; 0 executions without reconstructed quorum.

## Homogeneous exponential benchmark

The within-wallet comparison is stratified by historical owner count and excludes intervening governance/revocation changes. It contrasts marginal gap medians for completed freezes; the discrepancy is not a p-value or a test of independence under unrestricted marginal hazards.

| owners | proposals | first remaining gap median (s) | next gap median (s) | observed ratio | exponential ratio |
|---|---|---|---|---|---|
| 5 | 502 | 51166.5 | 741.0 | 0.01448213 | 1.333333 |
| 6 | 2602 | 12618.0 | 144.0 | 0.01141227 | 1.250000 |

Cross-wallet comparisons additionally assume the same approval rate. The nominal theoretical median ratio is 1.08664 and the mean ratio is 0.9. A common deterministic execution delay moves either ratio toward one; no bound for arbitrary random delays is asserted.

The effective-count median ratio is 1.771553; the effective-count mean ratio of 1.5 is not compared with a median.

## Matched-window held-out comparison

time to first standing quorum within 30 days of submission, censored at the first subsequent owner/threshold/revocation change or observation cutoff; one forecast and one score per proposal.

All six primary models use the same preceding-year proposals. The sensitivity uses the same full-history proposals for all six. Changes cause censoring, not retrospective exclusion. Governance censoring may be informative. Calendar effects are periodic beyond the fit horizon; Gamma-mixture scores use the exact Laplace transform, not finite quadrature.

### eth

Held out from 2025-05-27; 1,260 preceding-year training proposals and 1,424 held out.

Training outcomes: `{'quorum': 1223, 'forecast_horizon': 32, 'workflow_change': 1, 'cutoff': 4}`. Held-out outcomes: `{'quorum': 1382, 'forecast_horizon': 32, 'workflow_change': 7, 'snapshot': 3}`.

| model | primary logL/proposal | all-history logL/proposal | predicted P(quorum within 1 h) |
|---|---|---|---|
| B0 | -11.393431 | -11.206497 | 0.194059 |
| Q1 | -15.132054 | -17.043444 | 0.001179 |
| Q2 | -15.091109 | -16.347161 | 0.000803 |
| Q3 | -14.564815 | -15.738439 | 0.003583 |
| Q4 | -11.646918 | -11.802952 | 0.126569 |
| Q5 | -14.203402 | -16.030102 | 0.003062 |

Observed one-hour incidence: 0.360173 (full-cohort Kaplan-Meier; 3 censored before/at one hour). Calibration requires noninformative censoring. Model quantiles beyond 30 days, retained in JSON, are extrapolations outside the scoring horizon.

### tron

Held out from 2026-04-02; 4,932 preceding-year training proposals and 2,691 held out.

Training outcomes: `{'quorum': 4863, 'forecast_horizon': 60, 'cutoff': 7, 'workflow_change': 2}`. Held-out outcomes: `{'quorum': 2656, 'forecast_horizon': 32, 'snapshot': 3}`.

| model | primary logL/proposal | all-history logL/proposal | predicted P(quorum within 1 h) |
|---|---|---|---|
| B0 | -9.660608 | -9.748413 | 0.422302 |
| Q1 | -11.643002 | -12.180517 | 0.048441 |
| Q2 | -11.600993 | -12.201697 | 0.048013 |
| Q3 | -11.371177 | -11.874507 | 0.072277 |
| Q4 | -9.783195 | -9.872999 | 0.452472 |
| Q5 | -11.643002 | -12.180517 | 0.048441 |

Observed one-hour incidence: 0.538090 (full-cohort Kaplan-Meier; 0 censored before/at one hour). Calibration requires noninformative censoring. Model quantiles beyond 30 days, retained in JSON, are extrapolations outside the scoring horizon.

The model comparison concerns these distributions, this forecast horizon and this chronological split. It does not isolate dependence from nonconstant marginal hazards, operational regime changes or urgency.

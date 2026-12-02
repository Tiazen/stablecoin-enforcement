#!/usr/bin/env python3
"""Offline timing sensitivities: B0/Q4 target refits, six-model rolling scores, design record.

No network and no changes to primary results.
Run from the repository root: python3 scripts/timing_robustness.py
"""
from collections import Counter, defaultdict
import argparse
import calendar
from concurrent.futures import ProcessPoolExecutor
import csv
import functools
import hashlib
import json
import os
from pathlib import Path
import time

import numpy as np
from scipy import optimize, stats

import approval_model as am

DAY = 86400
WEEK = 7 * DAY
SEED = 20260910
SCHEMA_VERSION = 3
MODELS = ("b0", "q1", "q2", "q3", "q4", "q5")
DEADLINES_S = (3600, 86400)
PERIOD_DAYS, TRAINING_DAYS, PRIMARY_PERIODS, MIN_TRAINING, MIN_HELDOUT = 90, 365, 4, 30, 1
BLOCK_DAYS = (7, 28)
RESOLUTIONS_S = (1, 60)  # scored without refitting, next to each wallet's block-time bin
RATE_BOX, SHAPE_BOX, CALENDAR_BOX = (1e-12, 1e3), (1e-4, 1e4), (1e-6, 1e6)
RATE_BOUNDS = (np.log(RATE_BOX[0]), np.log(RATE_BOX[1]))
SHAPE_BOUNDS = (np.log(SHAPE_BOX[0]), np.log(SHAPE_BOX[1]))
CALENDAR_BOUNDS = (np.log(CALENDAR_BOX[0]), np.log(CALENDAR_BOX[1]))
NELDER_MEAD = {"maxiter": 3000, "xatol": 1e-8, "fatol": 1e-7}
LBFGSB = {"maxiter": 3000, "maxfun": 30000, "ftol": 1e-11}
FREEZE = "addBlackList"
# Token events name the call a proposal executed; None means the file has its own event column.
CALL_EVENTS = {"eth": {"data/eth_added.csv": FREEZE, "data/eth_removed.csv": "removeBlackList",
                       "data/eth_destroyed.csv": "destroyBlackFunds"},
               "tron": {"data/tron_blacklist_events.csv": None}}
EVENT_CALLS = {"AddedBlackList": FREEZE, "RemovedBlackList": "removeBlackList",
               "DestroyedBlackFunds": "destroyBlackFunds"}
SUBMISSION_CALLS = {chain: f"data/{chain}_submission_calls.csv" for chain in CALL_EVENTS}
TOKEN_ORIGINS = "data/token_events_outside_wallet.csv"
OWNER_CALLS = "data/token_owner_calls_before_wallet.csv"
CALL_GROUPS = {FREEZE: "freeze", "destroyBlackFunds": "destruction", "removeBlackList": "removal"}
GROUPS = (*CALL_GROUPS.values(), "other")
COMPARISONS = (("b0", "q4"), ("b0", "b0_type"), ("b0_type", "q4"))
REVISION_SENSITIVITY = (
    "Sensitivity analysis added in revision, not a primary result. B0, Q4 and B0-type are refitted to "
    "the interval target at each other bin width on the same training sets, with the same starting "
    "points, boxes, optimiser rule and selection as at the wallet's block-time bin, and each refit is "
    "scored at its own width; the fits made at the block-time bin and rescored at that width are shown "
    "beside them. Nothing is tuned: a fit that does not converge is recorded and its period leaves "
    "that row, and an estimate on a box edge is flagged. The other four models are not refitted.")
ROLLBACK_INTERVAL_LABEL = (
    "Resampling sensitivity range without demonstrated 95% coverage. Calendar blocks are resampled "
    "independently, which does not preserve the adjacent-block correlation reported under "
    "adjacent_block_dependence. This applies to every interval computed on roll-back periods in this "
    "file; the roll-back result is the observed pooled score difference.")
MOVING_BLOCK_RULE = (
    "Runs of L consecutive active 7-day blocks, in calendar order and wrapping at the end, are resampled "
    "with replacement until the number of active blocks is reached; L is the cube root of that number "
    "rounded up, fixed before any range was computed. The statistic is the proposal-weighted mean.")
MOVING_BLOCK_ASSUMPTIONS = (
    "It assumes that the series of weekly block means is stationary and that its dependence dies out "
    "within about L weeks. The delay regime drifts over the roll-back history, so that assumption is "
    "doubtful and this range has no demonstrated coverage either.")
TYPED = ("b0", "b0_type", "q4")
# Written into the artefact before any score by submission-time call type existed; do not tune.
CALL_TYPE_DESIGN = {
    "written": "Before any forecast was scored by submission-time call type. The only related "
        "result seen beforehand was the execution-defined freeze subset under `freeze_only`.",
    "source": "data/{eth,tron}_submission_calls.csv: the wallet call decoded from the input of each "
        "submitting transaction by scripts/fetch_submission_calls.py. It is known at submission; "
        "no later event is used.",
    "groups": {
        "freeze": "inner call addBlackList(address) on the chain's USDT contract",
        "destruction": "inner call destroyBlackFunds(address) on the chain's USDT contract",
        "removal": "inner call removeBlackList(address) on the chain's USDT contract",
        "other": "every other proposal: another function, another destination, or no inner call"},
    "population": "The existing held-out cohorts, unchanged: every eligible proposal of a period, "
        "executed or not. Unexecuted and governance-interrupted proposals are censored as the "
        "target defines.",
    "subset_scoring": "(a) For each group the existing all-proposal fits are scored on that "
        "group's held-out proposals without refitting: mean log score of B0, B0-type and Q4 on the "
        "interval target at the wallet's block-time bin, and the paired differences B0 minus Q4, "
        "B0 minus B0-type and B0-type minus Q4. A difference X minus Y is negative when Y scores "
        "better. Deadline calibration at one hour and one day sets the Kaplan-Meier completion of "
        "the subset against each model's mean predicted completion.",
    "b0_type": "(b) One new model. For each training window the training proposals are split by "
        f"group. A group with at least {MIN_TRAINING} training proposals gets its own lognormal, "
        "fitted exactly as B0 is: approval_model.fit_b0 as the start, then the same target refits "
        "for the density and the interval target. A smaller group, or one whose fit does not "
        "converge, uses that period's pooled B0 fit. A held-out proposal is forecast by its own "
        "group's fit. B0-type is compared with B0 and with Q4 on all held-out proposals and "
        "within each group.",
    "pooling": "Per primary period; pooled over the primary periods; pooled over all roll-back "
        "periods; pooled over the roll-back periods before the initial training year. Pooling is "
        "proposal-weighted and each proposal keeps the forecast of its own training origin.",
    "intervals": "The existing ones: seeded 7-day and 28-day calendar-block percentile bootstrap "
        "and the delete-one-block t interval. 7-day blocks lead; a percentile interval with too "
        "few blocks is marked unsupported by the existing rule.",
    "headline": "For (a): pooled primary B0 minus Q4 within the freeze group, interval target, "
        "7-day blocks. For (b): pooled primary B0 minus B0-type and B0-type minus Q4 over all "
        "held-out proposals, interval target, 7-day blocks. Density-target versions are secondary.",
    "fixed": "No other model, no covariate search, no regrouping after scoring, no minimum subset "
        "size, no multiplicity correction. Every group and comparison named here is reported "
        "whatever it shows. The six-model rankings are not recomputed; B0-type's place among the "
        "seven models is reported beside them.",
    "min_training_proposals_per_group": MIN_TRAINING}
ELIGIBILITY = {
    "rule": f"Every multisig proposal submitted inside the {PERIOD_DAYS}-day period is forecast, "
        "whatever contract call it carries, provided its submitter is an owner and the confirmation "
        "threshold at submission is at least 2, so that at least one further approval is outstanding. "
        "The outcome is the time from submission to the first standing quorum (confirmations held by "
        "current owners reach the current threshold), not to execution. Follow-up ends at the first "
        "owner, threshold or revocation change after submission, "
        f"{am.FORECAST_HORIZON_S // DAY} days after submission, or the snapshot, whichever is first; "
        "proposals cut off that way stay in the cohort as censored observations.",
    "proposal_types": "all; call type is neither used nor observable at submission",
    "min_threshold_at_submission": 2, "submitter_must_be_owner": True,
    "cohort_days": PERIOD_DAYS, "horizon_days": am.FORECAST_HORIZON_S // DAY,
    "endpoint": "first standing quorum, not execution",
    "governance_stability": "censored at the first owner, threshold or revocation change after submission"}
CALL_TYPE_SOURCE = (
    "Execution-defined classification, kept as a historical sensitivity analysis. A proposal's call "
    "type is read here from the token event its execution transaction emitted (AddedBlackList, "
    "RemovedBlackList, DestroyedBlackFunds); an executed proposal with none of them is "
    "other_executed_call. A proposal not executed by the snapshot is not_executed in this "
    "classification: its type was unavailable in the original event-only files. The calldata decoded "
    "since gives every proposal, executed or not, a type at submission; that typing is under call_type.")
ROLLBACK_RULE = (
    f"Admission rule, written down before the first roll-back scoring run: the same {PERIOD_DAYS}-day "
    f"cohorts and {TRAINING_DAYS}-day training window are stepped back from the first primary period; "
    "a period is admitted while its training window starts on or after the UTC day of the wallet's "
    f"first recorded submission and the sufficiency rule holds (at least {MIN_TRAINING} training "
    f"proposals and {MIN_HELDOUT} held-out proposal); roll-back stops at the first period that fails. "
    "Scoring history: the roll-back was scored twice. The first run fitted every box-constrained model "
    "with L-BFGS-B and dropped a whole period when any model's fit failed; the periods under "
    "first_run_handling.dropped_periods were lost because an auxiliary model, not B0 or Q4, aborted "
    "its line search. Failure handling was then changed so that a failed auxiliary model leaves only "
    "its own rankings, one- and two-parameter fits moved to bounded Nelder-Mead, and the roll-back was "
    "rerun with every admitted period. B0 and Q4 fits do not depend on that handling, so their "
    "per-period scores are the same in both runs; first_run_handling holds the pooled values under "
    "the first run's handling next to the final ones. A period is excluded now only if its B0 or Q4 "
    "fit fails (failed_fits). Periods with status before_initial_training_year end on or before the "
    "start of the initial split's training year: they were never scored as held-out forecasts and lie "
    f"outside the initial {TRAINING_DAYS}-day training year, but approval_model's all-history "
    "sensitivity fit trained on them and the model classes were chosen with the whole history in view.")
BOXES = [("b0", "mu, mean of log delay", None, "log seconds"),
         ("b0", "sigma, optimised as log sigma", None, "log seconds"),
         ("q1", "one signer rate shared by all signers", RATE_BOX, "1/s"),
         ("q2", "signer rate, one per signer", RATE_BOX, "1/s"),
         ("q3", "signer rate, one per signer", RATE_BOX, "1/s"),
         ("q3", f"calendar multiplier relative to the busiest training bucket, {am.N_CAL - 1} free",
          CALENDAR_BOX, "dimensionless"),
         ("q4", "signer rate, one per signer", RATE_BOX, "1/s"),
         ("q4", "Gamma frailty shape", SHAPE_BOX, "dimensionless"),
         ("q5", "stage rate, one per outstanding approval", RATE_BOX, "1/s")]
STARTS = {"b0": "one: approval_model.fit_b0, the censored lognormal fit on the same training window",
          "q1": "one: approval_model.fit_m0, events over exposure",
          "q2": "two: approval_model.fit_m1 signer rates; all signers at their mean rate",
          "q3": "three: approval_model.fit_m3 rates and calendar; those rates with a flat calendar; "
                "mean rate with a flat calendar",
          "q4": "three: approval_model.fit_m1 signer rates with shape 0.2; with shape 1; mean rate with shape 1",
          "q5": "two: approval_model.fit_m4 stage rates; the same rates in reverse order"}
# 0.1% of a bound; the earlier 1e-5 sat inside L-BFGS-B termination noise (see boundary_record).
BOUNDARY_LOG_TOL = 1e-3
LEGACY_BOUNDARY_LOG_TOL = 1e-5
MIN_REFERENCE_COVERAGE = 0.90
TIE_NATS = 1e-6  # scores this close are one model reached by two optimiser paths
DEADLINE_SCOPE = (
    "Calibration-in-the-large for the final rolling finite-interval target fits, not "
    "individual calibration or demonstrated operational usefulness. At each aligned "
    "deadline h, predict P(T<h)=1-S(h). A completed bin contributes an event at its "
    "upper endpoint; censoring stays at the rounded-down observation endpoint. "
    "Event endpoints at h count before censoring at h, whereas raw events at h belong "
    "to the following bin and do not count. KM assumes noninformative censoring; "
    "unsupported horizons return null, not an extrapolated observed probability. "
    "Pooled KM is recomputed on all held-out outcomes, not averaged across folds; "
    "predictions use each proposal's own training-origin fit. No confidence intervals "
    "or calibration slope are claimed; censoring may depend on governance and outcomes."
)
MEDIAN_RULE = (
    "Medians are product-limit medians, and where the survival estimate equals one half between two "
    "events the median is the midpoint of those two event times, which is the usual sample median "
    "of an even number of uncensored intervals.")

SPEC_COMMON = ("notation", "observation", "order_statistic", "density_target", "interval_target",
               "score", "fitting", "starting_values", "failure", "prediction")
SPEC_FIELDS = ("quantity", "distribution", "parameters", "covariates", "prediction", "censored",
               "interval_target", "fitting", "fallbacks", "numerical")
SPEC_MODELS = ("b0", "b0_type", "q1", "q2", "q3", "q4", "q5")


def ten(x):
    """A box edge as LaTeX; the boxes are powers of ten."""
    exponent = int(round(np.log10(x)))
    if not np.isclose(x, 10.0 ** exponent):
        raise ValueError(f"{x} is not a power of ten")
    return f"10^{{{exponent}}}"


def model_specification():
    """Each forecast model as this file and approval_model implement it; strings are LaTeX-ready."""
    def box(pair, unit=""):
        return f"$[{ten(pair[0])}, {ten(pair[1])}]${unit}"

    floor = ten(RATE_BOX[0])
    rate_box, shape_box, calendar_box = box(RATE_BOX, r" $\mathrm{s}^{-1}$"), box(SHAPE_BOX), box(CALENDAR_BOX)
    horizon = am.FORECAST_HORIZON_S // DAY
    bins = ", ".join(f"{w} s on {WALLETS[c]}" for c, w in am.BLOCK_S.items())
    deadlines = " and ".join(f"{h} s" for h in DEADLINES_S)
    weekend = am.N_CAL // 2
    signer_rule = (
        "Signers are identified by address. A rate is fitted for every signer that is in the "
        "eligible set of at least one training proposal. Such a signer with no approval in "
        rf"training starts at ${floor}$ $\mathrm{{s}}^{{-1}}$, the lower box edge, and is free to "
        "move inside the box. A signer that is eligible on a held-out "
        "proposal but on no training proposal is not fitted and is given the fixed rate "
        rf"${floor}$ $\mathrm{{s}}^{{-1}}$, which makes it absent on any forecast horizon. "
        rf"In scoring every signer rate is floored at ${floor}$ $\mathrm{{s}}^{{-1}}$.")
    race_interval = (
        r"$S_i(\ell_i) - S_i(\ell_i + w) = \sum_r a_r e^{-b_r \ell_i}\,(1 - e^{-b_r w})$, "
        r"computed with $\mathrm{expm1}$.")
    common = {
        "notation": (
            r"Proposal $i$ is submitted at $s_i$, the block timestamp in whole seconds (UTC) of its "
            r"Submission event. $O_i$ and $k_i$ are the owner set and the confirmation threshold in "
            r"force at that event's position in log order (block, then log index); they are "
            r"reconstructed by replaying OwnerAddition, OwnerRemoval and RequirementChange events "
            r"backwards from the current owner list. The submitter $a_i$ is the signer of the "
            r"proposal's first Confirmation in log order. A proposal with "
            r"$a_i \notin O_i$ is not forecast. $E_i = O_i \setminus \{a_i\}$ is the eligible set, "
            r"$m_i = |E_i|$, and $j_i = k_i - 1$ further approvals are needed. Only $k_i \ge 2$ is "
            r"forecast. $T_i$ is the time in seconds from $s_i$ to the first standing quorum: the "
            r"first log position at which the confirmations given and not revoked by current "
            r"owners number at least the current threshold. Every model supplies a survival "
            r"function $S_i(t) = P(T_i > t)$ and a density $f_i = -S_i'$ given $(s_i, E_i, k_i)$, "
            r"with the owner set and threshold held fixed at their values at submission."),
        "observation": (
            r"Observation of proposal $i$ ends $F_i$ seconds after $s_i$, at the earliest of: the "
            r"data snapshot; for a training proposal, the forecast origin $c$; "
            rf"$s_i + {horizon}$ days; and the first change of the owner set or threshold after "
            r"submission, or the first revocation on this proposal. $\delta_i = 1$ if the quorum "
            r"timestamp is no later than that end and, when a change ended the observation, the "
            r"quorum precedes the change in log order. $q_i = \min(T_i, F_i)$. $F_i$ is the "
            r"administrative end also for a completed proposal. For origin $c$ the training set "
            rf"is every proposal with $c - {TRAINING_DAYS}\,\mathrm{{d}} \le s_i < c$ and $k_i \ge 2$, "
            rf"and the held-out set every proposal with $c \le s_i < c + {PERIOD_DAYS}\,\mathrm{{d}}$ "
            rf"and $k_i \ge 2$. A period needs at least {MIN_TRAINING} training and {MIN_HELDOUT} "
            r"held-out proposals. Nothing observed after $c$ enters a fit."),
        "order_statistic": (
            r"For independent exponential clocks with rates $\lambda_s$, $s \in E$, "
            r"$\Lambda = \sum_{s \in E} \lambda_s$ and $m = |E|$, the survival function of the "
            r"$j$-th arrival is $G_1(x) = e^{-\Lambda x}$ and "
            r"$G_2(x) = (1 - m)\,e^{-\Lambda x} + \sum_{s \in E} e^{-(\Lambda - \lambda_s) x}$. "
            r"Both are written $G_j(x) = \sum_r a_r e^{-b_r x}$ with terms $(b_r, a_r)$. "
            r"$j > 2$ is not implemented: Q1 to Q4 stop with an error in scoring, and Q5 would "
            r"apply its two-stage formula. The code notes that no threshold above 3 occurs."),
        "density_target": (
            r"$t_i = \max(q_i, 1\,\mathrm{s})$. A completed proposal contributes $\log f_i(t_i)$ "
            r"and a censored one $\log S_i(t_i)$. Two consequences: a delay of zero seconds is "
            r"scored at one second, and a proposal censored with no follow-up contributes "
            r"$\log S_i(1\,\mathrm{s})$, not zero."),
        "interval_target": (
            rf"The bin width $w$ is the chain's block time ({bins}). Follow-up is rounded down to a "
            r"bin boundary, $e_i = w \lfloor F_i / w \rfloor$. Proposal $i$ is an event if and only "
            r"if $\delta_i = 1$ and $q_i < e_i$; then $\ell_i = w \lfloor q_i / w \rfloor$ and it "
            r"contributes $\log[S_i(\ell_i) - S_i(\ell_i + w)]$, the probability of the left-closed "
            r"bin $[\ell_i, \ell_i + w)$. Otherwise it contributes $\log S_i(e_i)$. That includes a "
            r"proposal that completed inside the incomplete final bin $[e_i, F_i]$, which is "
            r"treated as censored at $e_i$. A proposal with $e_i = 0$ contributes $\log S_i(0) = 0$. "
            r"The event bins below $e_i$ and the mass $S_i(e_i)$ sum to one."),
        "score": (
            r"The log score of a model on a set of proposals is the mean contribution. A "
            r"probability is floored at $10^{-300}$ before the logarithm. A probability below "
            r"$-10^{-10}$ or a non-finite one stops that period with an error."),
        "fitting": (
            "Each model is fitted twice on each training set, by maximising the summed training "
            "contributions of the density target and, separately, of the interval target. The "
            "interval-target fit is the one scored on the interval target and used for deadline "
            "probabilities. Positive parameters are optimised as logarithms inside a box: signer "
            f"and stage rates in {rate_box}, the frailty shape in {shape_box}, calendar multipliers "
            f"in {calendar_box}. B0 has no box. A fit with at most two free parameters uses "
            f"Nelder-Mead ({', '.join(f'{k} {v:g}' for k, v in NELDER_MEAD.items())}), inside the box "
            "when there is one; a larger fit uses L-BFGS-B with finite-difference gradients "
            f"({', '.join(f'{k} {v:g}' for k, v in LBFGSB.items())}). Each fit is run from the "
            "deterministic starting points listed with its model. Among the starts whose optimiser "
            "reports success with a finite objective, the one with the highest training score is "
            f"kept. An estimate within {BOUNDARY_LOG_TOL:g} of a box edge on the log scale is "
            "flagged and left as it is."),
        "starting_values": (
            r"Starting values use signer risk spells from the training proposals: each "
            r"$s \in E_i$ is at risk from $s_i$ until its own confirmation (an event) or until "
            r"$s_i + q_i$ (censored). $d_s$ and $x_s$ are the events and the exposure in seconds "
            r"of signer $s$. These spell-level fits only start the optimiser; the reported "
            r"models maximise the proposal-level target above."),
        "failure": (
            "If no start reports success the fit fails. A failed B0 or Q4 fit removes the period: "
            "a primary period stops the run and a roll-back period is listed as failed. A failed "
            "Q1, Q2, Q3 or Q5 fit removes that model from the period's rankings only."),
        "prediction": (
            r"For a new proposal the forecast is $P(T \le t) = 1 - S(t)$ from the interval-target "
            r"fit at the forecast origin of its period, evaluated with the proposal's own $(s, E, k)$. "
            rf"Deadline probabilities are $1 - S(h)$ at $h$ = {deadlines}; $h$ must be a multiple "
            r"of $w$. Changes of owners or threshold after submission are not forecast.")}
    lognormal = {
        "distribution": (
            r"$\log T \sim \mathcal{N}(\mu, \sigma^2)$: $S(t) = 1 - \Phi(z_t)$ and "
            r"$f(t) = \phi(z_t) / (\sigma t)$ with $z_t = (\log t - \mu)/\sigma$, and $S(0) = 1$."),
        "censored": r"$\log S(t_i)$ on the density target and $\log S(e_i)$ on the interval target.",
        "interval_target": (
            r"$\Phi(z_{\ell_i + w}) - \Phi(z_{\ell_i})$, with $\Phi(z_0) = 0$ so that the first bin "
            r"is $[0, w)$. It is evaluated as a difference of normal distribution functions when "
            r"$z_{\ell_i} < 0$ and of survival functions otherwise."),
        "numerical": "No box, so no boundary flag. Nothing is floored except the common probability floor."}
    models = {
        "b0": {
            "quantity": r"$T$ with one distribution for every proposal of the wallet.",
            **lognormal,
            "parameters": r"$\mu \in \mathbb{R}$ and $\sigma > 0$, optimised as $(\mu, \log \sigma)$.",
            "covariates": "None. Owner set, threshold, signer identity and calendar do not enter.",
            "prediction": r"$S_i(t) = 1 - \Phi((\log t - \mu)/\sigma)$ for every proposal.",
            "fitting": (
                r"One start: the censored lognormal maximum-likelihood fit of $\max(q_i, 1)$ "
                r"(approval_model.fit_b0), itself a Nelder-Mead search started at the mean and the "
                r"standard deviation of $\log \max(q_i, 1)$, the latter floored at 0.5. Then "
                r"Nelder-Mead on the target from that start."),
            "fallbacks": (
                "approval_model.fit_b0 would use all earlier proposals if it were given fewer than "
                f"30 in its window. The rolling design requires {MIN_TRAINING} training proposals, "
                "so that branch is never taken here.")},
        "b0_type": {
            "quantity": (
                r"$T$ given the call group $g_i \in \{" + ", ".join(rf"\mathrm{{{g}}}" for g in GROUPS)
                + r"\}$ of the proposal, decoded from the calldata of the submitting transaction "
                r"(definitions under `call_type_design.groups`)."),
            **lognormal,
            "distribution": (
                r"$\log T \mid g \sim \mathcal{N}(\mu_g, \sigma_g^2)$, with $S$ and $f$ as for B0 "
                r"using $(\mu_{g_i}, \sigma_{g_i})$."),
            "parameters": (
                r"$(\mu_g, \sigma_g)$ for each group with its own fit; the pooled B0 pair "
                r"$(\mu, \sigma)$ of the same period for every other group."),
            "covariates": "The call group only. It is known at submission.",
            "prediction": r"$S_i(t) = 1 - \Phi((\log t - \mu_{g_i})/\sigma_{g_i})$.",
            "fitting": (
                "The training proposals are split by group. Each group with at least "
                f"{MIN_TRAINING} training proposals is fitted exactly as B0 is, on its own "
                "proposals, for each target."),
            "fallbacks": (
                f"A group with fewer than {MIN_TRAINING} training proposals, or whose fit fails, "
                "uses the pooled B0 fit of that period for both targets and for deadline "
                "probabilities.")},
        "q1": {
            "quantity": r"$T$ as the $j_i$-th arrival among $m_i$ exchangeable signer clocks.",
            "distribution": (
                r"Each eligible signer approves after an independent $\mathrm{Exp}(\mu)$ time. "
                r"$S_i(t) = G_{j_i}(t)$ with $\lambda_s = \mu$: $e^{-m\mu t}$ for $j = 1$ and "
                r"$m\,e^{-(m-1)\mu t} - (m-1)\,e^{-m\mu t}$ for $j = 2$. "
                r"$f_i(t) = \sum_r a_r b_r e^{-b_r t}$."),
            "parameters": rf"One rate $\mu$ in {rate_box}.",
            "covariates": r"$m_i$ and $k_i$ only. Signer identity and calendar do not enter.",
            "prediction": r"$S_i(t) = G_{k_i - 1}(t)$ over $m_i$ clocks of rate $\mu$.",
            "censored": r"$\log S_i(t_i)$ on the density target and $\log S_i(e_i)$ on the interval target.",
            "interval_target": race_interval,
            "fitting": (
                r"One start, $\mu = \sum_s d_s / \sum_s x_s$ (approval_model.fit_m0). "
                r"Nelder-Mead inside the box."),
            "fallbacks": "None.",
            "numerical": rf"The start is floored at ${floor}$ before the logarithm."},
        "q2": {
            "quantity": r"$T$ as the $j_i$-th arrival among independent signer clocks with signer-specific rates.",
            "distribution": (
                r"Signer $s$ approves after an independent $\mathrm{Exp}(\mu_s)$ time. "
                r"$S_i(t) = G_{j_i}(t)$ with $\lambda_s = \mu_s$, $s \in E_i$, and "
                r"$f_i(t) = \sum_r a_r b_r e^{-b_r t}$."),
            "parameters": rf"One rate $\mu_s$ per fitted signer, each in {rate_box}.",
            "covariates": r"The identities in $E_i$ and $k_i$. " + signer_rule,
            "prediction": r"$S_i(t) = G_{k_i - 1}(t)$ with the rates of the signers in $E_i$.",
            "censored": r"$\log S_i(t_i)$ on the density target and $\log S_i(e_i)$ on the interval target.",
            "interval_target": race_interval,
            "fitting": (
                rf"Two starts: $\mu_s = d_s / x_s$, or ${floor}$ when $d_s = 0$ or $x_s = 0$ "
                r"(approval_model.fit_m1); and every signer at the mean of those rates. L-BFGS-B, or "
                r"Nelder-Mead when only two signers are fitted."),
            "fallbacks": "The fixed rate for a signer unseen in training, as stated under covariates.",
            "numerical": (
                "Individual signer rates need not be identified by quorum times alone; a rate on "
                "the box is flagged, and rates above one per bin or below one per forecast horizon "
                "are listed per fit.")},
        "q3": {
            "quantity": r"$T$ as in Q2, on a clock that runs at a calendar-dependent speed.",
            "distribution": (
                r"Signer $s$ has hazard $\mu_s\,c_{b(u)}$ at calendar time $u$. With "
                r"$\Phi_i(t) = \int_{s_i}^{s_i + t} c_{b(u)}\,du = \sum_b c_b\,X_{ib}(t)$, where "
                r"$X_{ib}(t)$ is the number of seconds of $[s_i, s_i + t)$ in bucket $b$, "
                r"$S_i(t) = G_{j_i}(\Phi_i(t))$ with $\lambda_s = \mu_s$ and "
                r"$f_i(t) = c_{b(s_i + t)} \sum_r a_r b_r e^{-b_r \Phi_i(t)}$."),
            "parameters": (
                rf"One rate $\mu_s$ per fitted signer in {rate_box}; {am.N_CAL} multipliers $c_b$, "
                rf"one fixed at 1 and {am.N_CAL - 1} free in {calendar_box}."),
            "covariates": (
                rf"The identities in $E_i$, $k_i$, and the calendar bucket "
                rf"$b(u) = \lfloor \mathrm{{hour}}_{{\mathrm{{UTC}}}}(u) / 3 \rfloor + {weekend}\cdot"
                r"\mathbf{1}\{u \text{ falls on a Saturday or Sunday in UTC}\}$: buckets 0 to "
                rf"{weekend - 1} are the three-hour UTC blocks of Monday to Friday and {weekend} to "
                rf"{am.N_CAL - 1} those of the weekend. No local time zone and no holiday calendar is "
                r"used; the pattern repeats weekly and exposure is counted to the second. The "
                r"reference bucket, fixed at $c = 1$, is the bucket holding the most training "
                r"events, an event being placed at $s_i$ plus its lower observation bound ($t_i$ on "
                r"the density target, $\ell_i$ on the interval target); ties go to the lowest "
                r"index. It is chosen again for every training set and target. " + signer_rule),
            "prediction": (
                r"$S_i(t) = G_{k_i - 1}(\Phi_i(t))$: the Q2 formula evaluated at the warped time "
                r"from the proposal's own submission instant."),
            "censored": r"$\log S_i(t_i)$ on the density target and $\log S_i(e_i)$ on the interval target.",
            "interval_target": (
                r"$\sum_r a_r e^{-b_r \Phi_i(\ell_i)}\,(1 - e^{-b_r [\Phi_i(\ell_i + w) - \Phi_i(\ell_i)]})$."),
            "fitting": (
                r"Three starts. (1) approval_model.fit_m3 on the risk spells: alternate "
                r"$\mu_s = d_s / \sum_b c_b x_{sb}$ and $c_b = d_b / \sum_s \mu_s x_{sb}$, where "
                r"$x_{sb}$ is the exposure of signer $s$ in bucket $b$ and $d_b$ the approvals "
                rf"falling in bucket $b$; $c_b$ is clipped to {calendar_box}, set to 1 where a bucket "
                r"has no exposure, and rescaled each round to exposure-weighted mean one; a signer "
                rf"with no approval gets ${floor}$; at most "
                rf"{am.fit_m3.__defaults__[0]} rounds. The result is re-expressed against the reference "
                r"bucket as $\mu_s c_{\mathrm{ref}}$ and $c_b / c_{\mathrm{ref}}$. (2) Those "
                r"$\mu_s$ with every $c_b = 1$. (3) Every signer at the mean rate with every "
                r"$c_b = 1$. L-BFGS-B."),
            "fallbacks": "The fixed rate for a signer unseen in training, as stated under covariates.",
            "numerical": (
                "Only the products of rates and multipliers are identified, hence the reference "
                "bucket. A bucket with no training exposure has zero gradient and keeps its "
                "starting value. Boundary and rate flags as for Q2.")},
        "q4": {
            "quantity": r"$T$ as in Q2, with one random speed shared by the signers of a proposal.",
            "distribution": (
                r"$Z_i \sim \mathrm{Gamma}(\text{shape } \alpha, \text{rate } \alpha)$, so "
                r"$E[Z_i] = 1$ and $\mathrm{Var}[Z_i] = 1/\alpha$, independent across proposals. "
                r"Given $Z_i$, signer $s \in E_i$ approves after an independent "
                r"$\mathrm{Exp}(Z_i \mu_s)$ time. Integrating $Z_i$ out in closed form, "
                r"$S_i(t) = E[G_{j_i}(Z_i t)] = \sum_r a_r \left(\frac{\alpha}{\alpha + b_r t}\right)^{\alpha}$ "
                r"and $f_i(t) = \sum_r a_r b_r \left(\frac{\alpha}{\alpha + b_r t}\right)^{\alpha + 1}$, "
                r"with $(b_r, a_r)$ the terms of $G_{j_i}$ for $\lambda_s = \mu_s$. "
                r"$\alpha \to \infty$ gives Q2."),
            "parameters": (
                rf"One rate $\mu_s$ per fitted signer in {rate_box} and the shape $\alpha$ in {shape_box}."),
            "covariates": r"The identities in $E_i$ and $k_i$. " + signer_rule,
            "prediction": (
                r"$S_i(t) = \sum_r a_r (\alpha / (\alpha + b_r t))^{\alpha}$ with the terms built "
                r"from the rates of the signers in $E_i$ and $j = k_i - 1$. No quadrature or "
                r"simulation is used."),
            "censored": r"$\log S_i(t_i)$ on the density target and $\log S_i(e_i)$ on the interval target.",
            "interval_target": (
                r"$\sum_r a_r \left(\frac{\alpha}{\alpha + b_r \ell_i}\right)^{\alpha} "
                r"\left[1 - \left(1 + \frac{b_r w}{\alpha + b_r \ell_i}\right)^{-\alpha}\right]$, "
                r"computed with $\mathrm{log1p}$ and $\mathrm{expm1}$."),
            "fitting": (
                r"Three starts: the Q2 starting rates with $\alpha = 0.2$; the same rates with "
                r"$\alpha = 1$; every signer at the mean rate with $\alpha = 1$. L-BFGS-B. The "
                r"frailty likelihood on signer risk spells (approval_model.fit_m2) is not used to "
                r"fit or start Q4 in the rolling and roll-back periods; it is the native "
                r"comparison fit there, and the starting point only in the single-split sensitivity."),
            "fallbacks": "The fixed rate for a signer unseen in training, as stated under covariates.",
            "numerical": (
                "The spell-level frailty likelihood is unbounded when a proposal has an approval "
                "at zero exposure, which is why the target is fitted directly. Boundary and rate "
                "flags as for Q2.")},
        "q5": {
            "quantity": r"$T$ as a sum of $j_i$ successive stage waits; signers are not distinguished.",
            "distribution": (
                r"$T_i = W_1 + \dots + W_{j_i}$ with independent $W_r \sim \mathrm{Exp}(\nu_r)$. "
                r"For $j = 1$: $S(t) = e^{-\nu_1 t}$, $f(t) = \nu_1 e^{-\nu_1 t}$. For $j = 2$: "
                r"$S(t) = \frac{\nu_2 e^{-\nu_1 t} - \nu_1 e^{-\nu_2 t}}{\nu_2 - \nu_1}$ and "
                r"$f(t) = \frac{\nu_1 \nu_2 (e^{-\nu_1 t} - e^{-\nu_2 t})}{\nu_2 - \nu_1}$, with the "
                r"limit $S(t) = (1 + \nu t)\,e^{-\nu t}$, $f(t) = \nu^2 t\,e^{-\nu t}$ when "
                r"$\nu_1 = \nu_2 = \nu$."),
            "parameters": (
                rf"Stage rates $\nu_r$ in {rate_box}, $r = 1, \dots, \max_i k_i - 1$ over the "
                r"training proposals."),
            "covariates": (
                r"$k_i$ only. The owner set, its size and the signer identities do not enter the "
                r"quorum time. approval_model.fit_m4 also fits Plackett-Luce weights for which "
                r"owner signs next; they do not affect $T$ and are neither refitted nor scored here."),
            "prediction": r"$S_i(t)$ is the one-stage formula if $k_i = 2$ and the two-stage formula otherwise.",
            "censored": r"$\log S_i(t_i)$ on the density target and $\log S_i(e_i)$ on the interval target.",
            "interval_target": (
                r"$S(\ell_i)\,(1 - e^{-\nu_1 w})$ for $j = 1$ and $S(\ell_i) - S(\ell_i + w)$ for $j = 2$."),
            "fitting": (
                r"Two starts: $\nu_r = d_r / x_r$ from the training proposals, where $d_r$ counts "
                r"observed $r$-th waits (submission to first further approval, then between "
                r"successive approvals) and $x_r$ adds their lengths plus, for a proposal without "
                rf"quorum, the time since its last approval at its current stage; a stage with no "
                rf"observed wait gets ${floor}$ (approval_model.fit_m4); and the same rates in reverse order. "
                r"Nelder-Mead inside the box."),
            "fallbacks": (
                r"If every training proposal has $k = 2$ only $\nu_1$ is fitted, and a held-out "
                r"proposal with $k = 3$ uses $\nu_2 = \nu_1$."),
            "numerical": (
                r"With $\nu_- = \min(\nu_1, \nu_2)$, $\nu_+ = \max(\nu_1, \nu_2)$ and "
                r"$x = (\nu_+ - \nu_-)\,t$, the code evaluates "
                r"$S(t) = e^{-\nu_- t}\,(1 + \nu_- t\,\rho(x))$ and "
                r"$f(t) = \nu_- \nu_+ t\,e^{-\nu_- t}\,\rho(x)$ with $\rho(x) = (1 - e^{-x})/x$, "
                r"replaced by $1 - x/2$ for $x \le 10^{-8}$, so equal rates need no special case. "
                r"Rates are floored at $10^{-300}$ in scoring.")}}
    return {"derived_from": "scripts/timing_robustness.py and scripts/approval_model.py",
            "common": common, "models": models}


def cohorts(P, tl, snapshot, cutoff, end=None):
    records, train = am.risk_records(P, tl, snapshot, cutoff=cutoff,
                                    stop_at_change=True, horizon_s=am.FORECAST_HORIZON_S)
    _, observed = am.risk_records(P, tl, snapshot, stop_at_change=True,
                                 horizon_s=am.FORECAST_HORIZON_S)
    train = [p for p in train if p["k"] >= 2 and cutoff - 365 * DAY <= p["s"] < cutoff]
    ids = {p["id"] for p in train}
    records = [r for r in records if r["id"] in ids]
    test = [p for p in observed if p["k"] >= 2 and p["s"] >= cutoff
            and (end is None or p["s"] < end)]
    return records, train, test


def observations(props, width=None):
    """A disjoint coarsened observation space, including administrative censoring.

    Width None reproduces the paper's density score with a one-second floor.
    Otherwise event bins are [w floor(t/w), w(floor(t/w)+1)). The observation
    endpoint is rounded DOWN to a bin boundary; events in its incomplete final bin
    become censored there. Event bins plus the terminal survival mass then partition
    the common observation space. Zero follow-up is uninformative, not an event.
    This is deliberately a coarser ledger-delay target, not inferred human response time.
    """
    t = np.array([p["q"] for p in props], dtype=float)
    event = np.array([p["reached"] for p in props], dtype=bool)
    if width is None:
        return np.maximum(t, 1.0), None, event
    end = np.floor(np.array([p["followup_s"] for p in props]) / width) * width
    event &= t < end
    lo = np.where(event, np.floor(t / width) * width, end)
    return lo, lo + width, event


def packed_terms(props, rates):
    """Order-statistic terms per proposal; a scalar is Q1's one rate shared by every signer."""
    rate = rates.get if isinstance(rates, dict) else (lambda _signer, _floor: rates)
    terms = [am._os_terms([max(rate(s, 1e-12), 1e-12) for s in p["elig"]],
                          p["k"] - 1) for p in props]
    n = max(map(len, terms))
    lam, coef = np.zeros((len(props), n)), np.zeros((len(props), n))
    for i, row in enumerate(terms):
        for j, (rate, weight) in enumerate(row):
            lam[i, j], coef[i, j] = rate, weight
    return lam, coef


_HOUR_BUCKET = np.array([am.cal_bucket(h * 3600) for h in range(WEEK // 3600)])
_CUMULATIVE_EXPOSURE = np.vstack([np.zeros(am.N_CAL),
                                  np.cumsum(3600.0 * np.eye(am.N_CAL)[_HOUR_BUCKET], axis=0)])


def cumulative_exposure(t):
    """Seconds spent in each calendar bucket from an epoch-aligned week start to t >= 0."""
    weeks, offset = np.divmod(np.asarray(t, dtype=float), WEEK)
    hour = np.minimum((offset // 3600).astype(int), len(_HOUR_BUCKET) - 1)
    out = weeks[:, None] * _CUMULATIVE_EXPOSURE[-1] + _CUMULATIVE_EXPOSURE[hour]
    out[np.arange(len(hour)), _HOUR_BUCKET[hour]] += offset - 3600.0 * hour
    return out


def calendar_design(props, width=None):
    """Q3 bucket exposure from submission to each observation bound, linear in the multipliers."""
    lo, hi, _ = observations(props, width)
    submitted = np.array([p["s"] for p in props], dtype=float)
    phase = submitted % WEEK  # exposure differences depend only on the weekly phase
    origin = cumulative_exposure(phase)
    upper = None if hi is None else cumulative_exposure(phase + hi) - origin
    bucket = _HOUR_BUCKET[(((phase + lo) % WEEK) // 3600).astype(int)]
    return cumulative_exposure(phase + lo) - origin, upper, bucket


def log_scores(model, par, props, width=None, terms=None, exposure=None):
    """Per-proposal log probability of the observed outcome under one fitted model.

    Q1-Q3 are exponential races over the eligible signers (Q3 on calendar-warped time),
    Q4 adds a Gamma frailty and Q5 is a relay of stage rates that ignores signer identity.
    """
    lo, hi, event = observations(props, width)
    if model == "b0":
        with np.errstate(divide="ignore"):
            z = (np.log(lo) - par["mu"]) / par["sigma"]
        survival = stats.norm.sf(z)
        if width is None:
            mass = stats.norm.pdf(z) / (par["sigma"] * lo)
        else:
            upper = (np.log(hi) - par["mu"]) / par["sigma"]
            # Use CDF differences in the left tail, survival differences in the right.
            mass = np.where(z < 0, stats.norm.cdf(upper) - stats.norm.cdf(z),
                            stats.norm.sf(z) - stats.norm.sf(upper))
    elif model == "q5":
        rates = np.maximum(np.asarray(par["nu"], dtype=float), 1e-300)
        first, second = rates[0], rates[min(1, len(rates) - 1)]
        slow, fast = min(first, second), max(first, second)
        single = np.array([p["k"] == 2 for p in props])

        def relay(t):
            x = (fast - slow) * t
            # (1 - exp(-x)) / x, written to stay exact when the two stage rates coincide.
            ratio = np.where(x > 1e-8, -np.expm1(-x) / np.maximum(x, 1e-300), 1 - x / 2)
            decay = np.exp(-slow * t)
            return (np.where(single, np.exp(-first * t), decay * (1 + slow * t * ratio)),
                    np.where(single, first * np.exp(-first * t), slow * fast * t * decay * ratio))

        survival, mass = relay(lo)
        if width is not None:
            mass = np.where(single, survival * -np.expm1(-first * width), survival - relay(hi)[0])
    elif model != "q4":
        lam, coef = terms if terms is not None else packed_terms(props, par["mu"])
        start, stop, intensity = lo, hi, 1.0
        if model == "q3":
            lower, upper, bucket = exposure if exposure is not None else calendar_design(props, width)
            multipliers = np.asarray(par["c"], dtype=float)
            # einsum, not BLAS matmul: threaded BLAS dominates on these small products.
            start, intensity = np.einsum("ib,b->i", lower, multipliers), multipliers[bucket]
            stop = None if upper is None else np.einsum("ib,b->i", upper, multipliers)
        decay = coef * np.exp(-lam * start[:, None])
        survival = decay.sum(axis=1)
        if width is None:
            mass = intensity * np.sum(decay * lam, axis=1)
        else:
            mass = np.sum(decay * -np.expm1(-lam * (stop - start)[:, None]), axis=1)
    else:
        lam, coef = terms if terms is not None else packed_terms(props, par["mu"])
        lam = lam * par.get("scale", 1.0)
        a = par["a"]
        base = a / (a + lam * lo[:, None])
        survival = np.sum(coef * base ** a, axis=1)
        if width is None:
            mass = np.sum(coef * lam * base ** (a + 1), axis=1)
        else:
            delta = -np.expm1(-a * np.log1p(lam * width / (a + lam * lo[:, None])))
            mass = np.sum(coef * base ** a * delta, axis=1)
    probability = np.where(event, mass, survival)
    if np.any(probability < -1e-10) or np.any(~np.isfinite(probability)):
        raise ArithmeticError("invalid forecast probability")
    return np.log(np.maximum(probability, 1e-300))


def race_design(props, signers):
    """Signer masks and order-statistic weights, one group per (threshold, eligible set)."""
    index = {s: i for i, s in enumerate(signers)}
    groups, mapping, masks, coefficients = {}, [], [], []
    for p in props:
        key = (p["k"], tuple(p["elig"]))
        if key not in groups:
            groups[key] = len(groups)
            eligible = np.zeros(len(signers))
            eligible[[index[s] for s in p["elig"]]] = 1
            rows, weights = [eligible.copy()], [1 if p["k"] == 2 else 1 - len(p["elig"])]
            for signer in signers:
                row = eligible.copy()
                row[index[signer]] = 0
                rows.append(row)
                weights.append(int(p["k"] == 3 and signer in p["elig"]))
            masks.append(rows)
            coefficients.append(weights)
        mapping.append(groups[key])
    mapping = np.array(mapping)
    return np.array(masks), np.array(coefficients)[mapping], mapping


def target_refit(model, par, train, width=None, nelder_mead=None):
    """Train-only full target-likelihood fit. Width None uses the one-second floor.

    Signer rates (and Q3's calendar multipliers) are nuisance parameters: quorum-only
    outcomes need not identify each one. Deterministic starts are selected by training
    score. The finite numerical box and any boundary estimates are disclosed. B0 is an
    unconstrained Nelder-Mead fit and so has no box to sit on.
    """
    exposure = free = None
    if model == "b0":
        starts, bounds, names = [[par["mu"], np.log(par["sigma"])]], [], ["mu", "log_sigma"]
    elif model == "q5":
        stages = max(p["k"] for p in train) - 1
        seed = [np.log(max(par["nu"][min(m, len(par["nu"]) - 1)], 1e-12)) for m in range(stages)]
        starts = [seed, seed[::-1]]
        bounds, names = [RATE_BOUNDS] * stages, [f"stage_{m + 1}" for m in range(stages)]
    else:
        shared = model == "q1"
        signers = sorted({s for p in train for s in p["elig"]}) if shared else sorted(par["mu"])
        masks, coefficient_rows, mapping = race_design(train, signers)
        rate = (lambda _signer: par["mu"]) if shared else par["mu"].__getitem__
        seed = [np.log(max(rate(s), 1e-12)) for s in signers]
        average_rate = float(np.mean([rate(s) for s in signers]))
        level = [np.log(max(average_rate, 1e-12))] * len(signers)
        if shared:
            starts, bounds, names = [seed[:1]], [RATE_BOUNDS], ["shared_rate"]
        elif model == "q2":
            starts, bounds, names = [seed, level], [RATE_BOUNDS] * len(signers), signers
        elif model == "q4":
            starts = [seed + [np.log(shape)] for shape in (.2, 1.0)] + [level + [0.0]]
            bounds, names = [RATE_BOUNDS] * len(signers) + [SHAPE_BOUNDS], signers + ["shape"]
        else:
            exposure = calendar_design(train, width)
            _, _, event = observations(train, width)
            # Only rate-multiplier products are identified; the busiest bucket is the unit.
            reference = int(np.argmax(np.bincount(exposure[2][event], minlength=am.N_CAL)))
            free = [b for b in range(am.N_CAL) if b != reference]
            native = np.asarray(par["c"], dtype=float)
            flat = [0.0] * len(free)
            starts = [(np.array(seed) + np.log(native[reference])).tolist()
                      + np.log(native[free] / native[reference]).tolist(), seed + flat, level + flat]
            bounds = [RATE_BOUNDS] * len(signers) + [CALENDAR_BOUNDS] * len(free)
            names = signers + [f"calendar_{b}" for b in free]

    def unpack(theta):
        if model == "b0":
            return {"mu": float(theta[0]), "sigma": float(np.exp(theta[1]))}
        if model == "q5":
            return {"nu": np.exp(theta).tolist()}
        if model == "q1":
            return {"mu": float(np.exp(theta[0]))}
        fitted = {"mu": dict(zip(signers, np.exp(theta[:len(signers)]).tolist()))}
        if model == "q4":
            fitted["a"] = float(np.exp(theta[-1]))
        elif model == "q3":
            multipliers = np.ones(am.N_CAL)
            multipliers[free] = np.exp(theta[len(signers):])
            fitted["c"] = multipliers.tolist()
        return fitted

    def objective(theta):
        terms = None
        if model not in ("b0", "q5"):
            rates = np.exp(theta[:len(signers)]) * np.ones(len(signers))
            terms = np.einsum("gts,s->gt", masks, rates)[mapping], coefficient_rows
        return -log_scores(model, unpack(theta), train, width, terms, exposure).sum()

    if nelder_mead is None:
        # B0, Q1, Q5, two-signer Q2: L-BFGS-B line searches abort on one- and two-parameter targets.
        nelder_mead = len(starts[0]) <= 2
    if nelder_mead:
        results = [optimize.minimize(objective, start, method="Nelder-Mead", bounds=bounds or None,
            options=NELDER_MEAD) for start in starts]
    else:
        results = [optimize.minimize(objective, start,
            method="L-BFGS-B", bounds=bounds, options=LBFGSB) for start in starts]
    successful = [r for r in results if r.success and np.isfinite(r.fun)]
    if not successful:
        raise RuntimeError(f"{model} target fits failed: {[str(r.message) for r in results]}")
    result = min(successful, key=lambda r: r.fun)
    fitted = unpack(result.x)
    distance = [float(min(v - lo, hi - v)) for v, (lo, hi) in zip(result.x, bounds)]
    flagged = [i for i, d in enumerate(distance) if d < BOUNDARY_LOG_TOL]
    clamp_change = None
    if flagged:
        clamped = np.array(result.x)
        for i in flagged:
            clamped[i] = bounds[i][0] if result.x[i] - bounds[i][0] < BOUNDARY_LOG_TOL else bounds[i][1]
        clamp_change = float((result.fun - objective(clamped)) / len(train))
    return fitted, {"converged": True, "training_log_score": float(-result.fun / len(train)),
                    "parameters": fitted,
                    "starts": [{"converged": bool(r.success), "objective": float(r.fun)} for r in results],
                    "bounded": bool(bounds), "parameter_names": names,
                    "optimizer": "Nelder-Mead" if nelder_mead else "L-BFGS-B",
                    "log_distance_to_nearest_bound": distance,
                    "boundary_parameter_indices": flagged,
                    "boundary_parameter_indices_legacy_tolerance":
                        [i for i, d in enumerate(distance) if d < LEGACY_BOUNDARY_LOG_TOL],
                    "boundary_clamp_training_score_change": clamp_change,
                    # A rate above one per bin is an effectively instantaneous approver; one
                    # below one per forecast horizon is a signer the fit treats as absent.
                    "sub_resolution_rate_indices": [i for i, (v, b) in enumerate(zip(result.x, bounds))
                        if b == RATE_BOUNDS and np.exp(v) * (width or 1.0) >= 1],
                    "inactive_rate_indices": [i for i, (v, b) in enumerate(zip(result.x, bounds))
                        if b == RATE_BOUNDS and np.exp(v) * am.FORECAST_HORIZON_S < 1]}


def percentile_reference_coverage(n_blocks):
    """Coverage of a nominal 95% percentile block bootstrap for equal-sized normal blocks.

    The bootstrap spread of a mean of B blocks is s*sqrt((B-1)/B)/sqrt(B), while the
    exact pivot is Student t with B-1 degrees of freedom.
    """
    if n_blocks < 2:
        return 0.0
    half_width = stats.norm.ppf(.975) * np.sqrt((n_blocks - 1) / n_blocks)
    return float(2 * stats.t.cdf(half_width, n_blocks - 1) - 1)


MIN_BLOCKS = next(b for b in range(2, 1000)
                  if percentile_reference_coverage(b) >= MIN_REFERENCE_COVERAGE)


def block_summary(props, difference, block_days=7, reps=2000):
    """Calendar-block percentile bootstrap of a paired mean, conditional on fitted forecasts.

    All proposals in a block move together; the estimand remains the proposal-
    weighted mean difference. Blocks are assumed exchangeable. This does not
    include fitting uncertainty or guarantee independence across calendar blocks.
    With fewer than MIN_BLOCKS blocks the percentile interval is reported but marked
    unsupported; the delete-one-block jackknife t interval is the small-sample check.
    """
    difference = np.asarray(difference, dtype=float)
    blocks = defaultdict(list)
    for p, value in zip(props, difference):
        blocks[int(p["s"] // (block_days * DAY))].append(float(value))
    ordered = [blocks[k] for k in sorted(blocks)]
    totals = np.array([sum(v) for v in ordered])
    counts = np.array([len(v) for v in ordered])
    rng = np.random.default_rng(SEED)
    draws = rng.integers(0, len(ordered), size=(reps, len(ordered)))
    means = totals[draws].sum(axis=1) / counts[draws].sum(axis=1)
    mean, interval = float(difference.mean()), np.quantile(means, [.025, .975]).tolist()
    jackknife = None
    if len(ordered) > 1:
        leave_one = (totals.sum() - totals) / (counts.sum() - counts)
        spread = np.sqrt((len(ordered) - 1) / len(ordered) * np.sum((leave_one - leave_one.mean()) ** 2))
        half_width = float(stats.t.ppf(.975, len(ordered) - 1) * spread)
        jackknife = [mean - half_width, mean + half_width]
    return {"n": len(props), "mean_difference": mean, "block_days": block_days,
            "active_calendar_blocks": len(ordered), "bootstrap_replicates": reps,
            "percentile_interval_95": interval,
            "percentile_interval_contains_zero": bool(interval[0] <= 0 <= interval[1]),
            "percentile_interval_supported": len(ordered) >= MIN_BLOCKS,
            "percentile_reference_coverage": percentile_reference_coverage(len(ordered)),
            "jackknife_t_interval_95": jackknife,
            "jackknife_t_contains_zero": None if jackknife is None
                else bool(jackknife[0] <= 0 <= jackknife[1])}


def paired_summary(props, b0, q4, block_days=7, reps=2000):
    """B0-minus-Q4 block summary; negative values favour Q4."""
    summary = block_summary(props, np.asarray(b0) - np.asarray(q4), block_days, reps)
    return {"b0_mean": float(np.mean(b0)), "q4_mean": float(np.mean(q4)),
            "b0_minus_q4": summary.pop("mean_difference"), **summary}


def ranking(props, values):
    """Order models by mean log score; every paired difference is B0 minus the model."""
    means = {name: float(np.mean(v)) for name, v in values.items()}
    order = sorted(means, key=lambda name: (-round(means[name] / TIE_NATS), name))
    return {"order": order,
            "tied_with_next": [round(means[a] / TIE_NATS) == round(means[b] / TIE_NATS)
                               for a, b in zip(order, order[1:])],
            "leader_minus_runner_up": {str(days): block_summary(
                props, values[order[0]] - values[order[1]], days) for days in BLOCK_DAYS},
            "models": {name: {"mean_log_score": means[name], "rank": order.index(name) + 1,
                              "b0_minus_model": None if name == "b0" else {
                                  str(days): block_summary(props, values["b0"] - values[name], days)
                                  for days in BLOCK_DAYS}} for name in order}}


def block_lag1(props, difference, block_days=7):
    """Correlation of adjacent calendar-block means: dependence the block length ignores."""
    blocks = defaultdict(list)
    for p, value in zip(props, difference):
        blocks[int(p["s"] // (block_days * DAY))].append(float(value))
    means = {k: float(np.mean(v)) for k, v in blocks.items()}
    pairs = np.array([(means[k], means[k + 1]) for k in sorted(means) if k + 1 in means])
    if len(pairs) < 3 or np.ptp(pairs[:, 0]) == 0 or np.ptp(pairs[:, 1]) == 0:
        return {"block_days": block_days, "adjacent_pairs": len(pairs), "correlation": None}
    return {"block_days": block_days, "adjacent_pairs": len(pairs),
            "correlation": float(np.corrcoef(pairs[:, 0], pairs[:, 1])[0, 1])}


def fit_pair(records, train, cutoff):
    signers = sorted({r["signer"] for r in records})
    b0, q4 = am.fit_b0(train, cutoff), am.fit_m2(records, signers)
    if not q4["conv"]:
        raise RuntimeError("signer-history Q4 fit did not converge")
    return {"b0": b0, "q4": q4}


def zero_exposure_diagnostic(records):
    """Sufficient, not exhaustive, witness of an unbounded continuous likelihood.

    Under common rate scaling c, each positive-exposure group contributes -a log(c)
    asymptotically and each zero-exposure group contributes D_g log(c). If the latter
    contain an event, a small fixed positive shape makes the total coefficient positive.
    Absence of this witness does not prove existence of a finite global MLE.
    """
    signers = sorted({r["signer"] for r in records})
    g, j, x, e, ng = am._pack(records, signers)
    exposure = np.bincount(g, weights=x, minlength=ng)
    events = np.bincount(g, weights=e, minlength=ng)
    proposal_ids = list(dict.fromkeys(r["id"] for r in records))
    zero_events, positive_groups = float(events[exposure == 0].sum()), int((exposure > 0).sum())
    out = {"zero_exposure_proposals_with_events": int(((exposure == 0) & (events > 0)).sum()),
           "zero_exposure_proposal_ids": [proposal_ids[i] for i in np.flatnonzero((exposure == 0) & (events > 0))],
           "events_on_zero_exposure_proposals": zero_events, "positive_exposure_proposals": positive_groups,
           "zero_exposure_unboundedness_witness_found": zero_events > 0}
    if zero_events and positive_groups:
        shape = zero_events / (2 * positive_groups)
        rates = am.fit_m1(records, signers)["mu"]
        initial = np.array([np.log(max(rates[s], 1e-12)) for s in signers])
        out.update({"fixed_shape_for_divergence_witness": shape,
                    "asymptotic_log_scale_coefficient": zero_events - shape * positive_groups,
                    "rate_scale_loglik_witness": [{"rate_multiplier": c,
                        "loglik": am._ll_frailty(np.r_[initial + np.log(c), np.log(shape)], g, j, x, e, ng)}
                        for c in (1, 1e6, 1e12, 1e24)]})
    return out


def compare_pair(props, fits, width=None):
    values = {name: log_scores(name, par, props, width) for name, par in fits.items()}
    return {str(days): paired_summary(props, values["b0"], values["q4"], days)
            for days in (7, 28)}, values


def deadline_predictions(props, fits, width, deadlines=DEADLINES_S):
    """Use the same fitted survival distribution at bin-aligned deadlines."""
    out = {}
    for horizon in deadlines:
        if width <= 0 or horizon <= 0 or horizon % width:
            raise ValueError("deadline must be a positive multiple of the bin width")
        # A terminal censoring observation at h has exactly the survival mass S(h).
        terminal = [{**p, "q": horizon, "reached": False, "followup_s": horizon}
                    for p in props]
        out[str(horizon)] = {
            name: (-np.expm1(log_scores(name, par, terminal, width))).tolist()
            for name, par in fits.items()}
    return out


def deadline_calibration(props, predictions, width):
    """Marginal deadline calibration using KM on the coarsened target outcomes.

    Event-bin upper endpoints and boundary censoring times give a discrete survival
    representation of the same event bins scored by log_scores. Ties remove events
    before censors because censoring at h rules out every completed bin ending at h.
    A horizon with no surviving observation support is not extrapolated, unless all
    subjects have already experienced an observed event (KM survival is zero).
    """
    lo, hi, event = observations(props, width)
    duration = np.where(event, hi, lo)
    groups = defaultdict(lambda: [0, 0])
    for t, occurred in zip(duration, event):
        groups[float(t)][0 if occurred else 1] += 1
    out = {}
    for key, models in predictions.items():
        horizon = int(key)
        if width <= 0 or horizon <= 0 or horizon % width:
            raise ValueError("deadline must be a positive multiple of the bin width")
        if any(len(values) != len(props) for values in models.values()):
            raise ValueError("one deadline prediction is required per held-out proposal")
        risk, survival = len(props), 1.0
        for t, (events, censored) in sorted(groups.items()):
            if t > horizon:
                break
            survival *= 1 - events / risk
            risk -= events + censored
        at_deadline = int((duration >= horizon).sum())
        supported = bool(at_deadline or (len(props) and survival == 0))
        observed = float(1 - survival) if supported else None
        out[key] = {
            "n": len(props), "bin_width_s": width, "deadline_s": horizon,
            "events_by_deadline": int((event & (duration <= horizon)).sum()),
            "censored_before_deadline": int((~event & (duration < horizon)).sum()),
            "risk_at_deadline": at_deadline,
            "horizon_supported": supported, "observed_completion_km": observed,
            "models": {name: {
                "mean_predicted_completion": float(np.mean(values)),
                "predicted_minus_observed": float(np.mean(values) - observed)
                    if observed is not None else None}
                for name, values in models.items()}}
    return out


def primary_sensitivity(P, tl, snapshot, cutoff, block_seconds):
    records, train, test = cohorts(P, tl, snapshot, cutoff)
    fits = fit_pair(records, train, cutoff)
    density, values = compare_pair(test, fits)
    zeros = np.array([p["reached"] and p["q"] == 0 for p in test])
    difference = values["b0"] - values["q4"]
    out = {"split_utc": time.strftime("%Y-%m-%d", time.gmtime(cutoff)),
           "training_n": len(train), "heldout_n": len(test), "density": density,
           "q4_original_fit": fits["q4"],
           "raw_joint_zero_exposure": zero_exposure_diagnostic(records),
           "zero_delay_n": int(zeros.sum()),
           "zero_delay_b0_minus_q4_sum": float(difference[zeros].sum()),
           "total_b0_minus_q4_sum": float(difference.sum()), "resolutions": []}
    for width in (None, *sorted({1, block_seconds, 60})):
        refits, diagnostics = {}, {}
        for name in ("b0", "q4"):
            refits[name], diagnostics[name] = target_refit(name, fits[name], train, width)
        original, _ = compare_pair(test, fits, width)
        retrained, _ = compare_pair(test, refits, width)
        _, _, event = observations(test, width)
        out["resolutions"].append({"bin_width_s": width,
            "scoring_only_original_fits": original, "target_refitted": retrained,
            "event_n_after_coarsening": int(event.sum()), "fit_diagnostics": diagnostics})
    return out


def utc_day(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def day_ts(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%d"))


@functools.lru_cache(maxsize=None)
def load_chain(chain):
    return am.load_proposals(chain)


def delay_summary(props):
    """Approval delay on the forecast target; Kaplan-Meier keeps censored proposals."""
    completed = [p["q"] for p in props if p["reached"]]
    days = defaultdict(list)
    for p in props:
        days[p["s"] // DAY].append(p)
    # Same-day batches share one delay; the per-day view keeps one batch from setting the median.
    daily = [np.median([p["q"] for p in batch if p["reached"]])
             for batch in days.values() if any(p["reached"] for p in batch)]
    return {"n": len(props), "completed_n": len(completed),
            "km_median_s": am.observed_quantile(props, .5),
            "km_p90_s": am.observed_quantile(props, .9),
            "completed_median_s": float(np.median(completed)) if completed else None,
            "submission_days": len(days),
            "largest_submission_day_share": max(map(len, days.values())) / len(props) if props else None,
            "median_of_daily_completed_medians_s": float(np.median(daily)) if daily else None}


@functools.lru_cache(maxsize=None)
def call_types(chain):
    """Call type per proposal, read from the token events in its execution transaction.

    Execution-defined: a proposal that never executed is not_executed here. Its type at submission
    comes from the calldata, see submission_calls.
    """
    P = load_chain(chain)[0]
    emitted = defaultdict(set)
    for path, call in CALL_EVENTS[chain].items():
        for r in am.rows_of(path):
            emitted[r["tx_hash"].lower()].add(call or EVENT_CALLS[r["event"]])
    types = {t: ("+".join(sorted(emitted[p["exec_hash"].lower()])) or "other_executed_call")
             if p["exec_hash"] else "not_executed" for t, p in P.items()}
    if {t for t, kind in types.items() if kind == FREEZE} != am.freeze_ids(chain, P)[0]:
        raise ValueError("freeze proposals disagree with approval_model.freeze_ids")
    return types


def freeze_endpoint(chain, freezes):
    """Whether an executed freeze proposal executes in the transaction that completes its quorum."""
    P, tl, _ = load_chain(chain)
    same, later, unreconstructed = 0, [], 0
    for p in freezes:
        full = P[p["id"]]
        quorum = am.quorum_time(full, tl)
        if quorum is None:
            unreconstructed += 1
            continue
        final = [c for c in full["conf"] if c[4] == quorum[1]]
        if final and final[0][2].lower() == full["exec_hash"].lower():
            same += 1
        else:
            later.append(full["exec"] - quorum[0])
    return {"executed_freeze_n": len(freezes),
            "quorum_within_forecast_target_n": sum(p["reached"] for p in freezes),
            "no_reconstructed_quorum_n": unreconstructed,
            "same_transaction_n": same,
            "same_transaction_share": same / len(freezes) if freezes else None,
            "separate_transaction_n": len(later),
            "execution_minus_quorum_s": {
                **{f"p{q}": float(np.percentile(later, q)) for q in (10, 25, 50, 75, 90)},
                "min": float(min(later)), "max": float(max(later))} if later else None}


def population(chain, props):
    """Who is forecast: held-out proposals by executed call type, and the freeze endpoint."""
    kinds = call_types(chain)
    counts = Counter(kinds[p["id"]] for p in props)
    freezes = [p for p in props if kinds[p["id"]] == FREEZE]
    return {"heldout_n": len(props),
            "by_call_type": {kind: {"n": n, "share": n / len(props)} for kind, n in sorted(counts.items())},
            "freeze_n": len(freezes), "freeze_share": len(freezes) / len(props),
            "other_n": len(props) - len(freezes), "other_share": 1 - len(freezes) / len(props),
            "freeze_endpoint": freeze_endpoint(chain, freezes)}


def freeze_delay(chain, props):
    """Freeze subset: the forecast target next to the submission-to-execution interval."""
    P = load_chain(chain)[0]
    kinds = call_types(chain)
    freezes = [p for p in props if kinds[p["id"]] == FREEZE]
    # One product-limit median rule for both, so the two columns differ only in the endpoint.
    executed = [{"k": p["k"], "q": float(P[p["id"]]["exec"] - p["s"]), "reached": True} for p in freezes]
    return {"n": len(freezes), "quorum_km_median_s": am.observed_quantile(freezes, .5),
            "execution_median_s": am.observed_quantile(executed, .5)}


@functools.lru_cache(maxsize=None)
def submission_calls(chain):
    """The decoded submitting call of every proposal, keyed like the proposals."""
    calls = {r["tx_id"]: r for r in am.rows_of(SUBMISSION_CALLS[chain])}
    missing = [t for t in load_chain(chain)[0] if t not in calls]
    if missing:
        raise ValueError(f"{chain}: {len(missing)} proposals have no submission-call row")
    return calls


def call_group(row):
    """Submission-time group; a token function on another destination is not that token call."""
    return CALL_GROUPS.get(row["function"], "other") if row["destination_is_usdt"] == "1" else "other"


def call_type_validation(chain):
    """Submission-time call types against what the execution transactions later emitted."""
    P = load_chain(chain)[0]
    calls, executed = submission_calls(chain), call_types(chain)
    frozen = defaultdict(set)
    for path, call in CALL_EVENTS[chain].items():
        for r in am.rows_of(path):
            if (call or EVENT_CALLS[r["event"]]) == FREEZE:
                frozen[r["tx_hash"].lower()].add(r["address"].lower())
    compared, wrong_type, wrong_target = Counter(), [], []
    for t, p in P.items():
        if executed[t] == "not_executed":
            continue
        row = calls[t]
        submitted = row["function"] if call_group(row) != "other" else "other_executed_call"
        compared[executed[t]] += 1
        if submitted != executed[t]:
            wrong_type.append({"tx_id": t, "submitted_function": row["function"] or row["inner_selector"],
                               "destination_is_usdt": row["destination_is_usdt"] == "1",
                               "execution_type": executed[t]})
        if executed[t] == FREEZE and {row["target"]} != frozen[p["exec_hash"].lower()]:
            wrong_target.append({"tx_id": t, "submitted_target": row["target"],
                                 "event_addresses": sorted(frozen[p["exec_hash"].lower()])})
    unexecuted = [t for t in P if executed[t] == "not_executed"]
    return {"submission_call_rows": len(calls), "proposals": len(P), "proposals_without_a_row": 0,
            "proposals_by_group": dict(Counter(call_group(calls[t]) for t in P)),
            "executed_proposals_compared": sum(compared.values()),
            "executed_by_execution_type": dict(compared),
            "type_agreements": sum(compared.values()) - len(wrong_type),
            "type_disagreements": wrong_type,
            "paired_freezes": compared[FREEZE],
            "target_agreements": compared[FREEZE] - len(wrong_target),
            "target_disagreements": wrong_target,
            "not_executed": len(unexecuted),
            "not_executed_by_group": dict(Counter(call_group(calls[t]) for t in unexecuted))}


def utc_second(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))


def token_event_reconciliation(chain):
    """Token events of each action against executed wallet proposals typed at submission."""
    P, tl, _ = load_chain(chain)
    calls = submission_calls(chain)
    wallet = next(iter(calls.values()))["outer_to"]
    executions = {p["exec_hash"].lower().removeprefix("0x"): t for t, p in P.items() if p["exec_hash"]}
    origin = {r["tx_hash"]: r for r in am.rows_of(TOKEN_ORIGINS) if r["chain"] == chain}
    first_submission = min(p["sub"] for p in P.values())
    events = defaultdict(list)
    for path, call in CALL_EVENTS[chain].items():
        for r in am.rows_of(path):
            events[call or EVENT_CALLS[r["event"]]].append(
                {**r, "tx": r["tx_hash"].lower().removeprefix("0x"), "block": int(float(r["block"])),
                 "ts": int(float(r["ts"]))})
    actions = {}
    for event, action in EVENT_CALLS.items():
        rows = events[action]
        executed = {t for t, p in P.items() if p["exec_hash"] and call_group(calls[t]) == CALL_GROUPS[action]}
        inside = [r["tx"] for r in rows if r["tx"] in executions]
        causes = defaultdict(list)
        for r in rows:
            if r["tx"] not in executions:
                o = origin[r["tx"]]
                causes[o["sender"], o["called_is_usdt"] == "1", o["function"] or o["selector"]].append(r)
        actions[action] = {
            "event": event, "events": len(rows),
            "first_event_block": min(r["block"] for r in rows), "last_event_block": max(r["block"] for r in rows),
            "executed_proposals_typed_at_submission": len(executed),
            "events_minus_executed_proposals": len(rows) - len(executed),
            "events_in_a_wallet_execution_transaction": len(inside),
            "events_in_an_execution_of_another_call_type": sum(executions[tx] not in executed for tx in inside),
            "most_events_in_one_wallet_execution_transaction": max(Counter(inside).values(), default=0),
            "executed_proposals_without_an_event": len(executed - {executions[tx] for tx in inside}),
            "duplicate_event_rows": len(rows) - len({(r["tx"], r["address"].lower()) for r in rows}),
            "events_outside_a_wallet_execution": len(rows) - len(inside),
            "outside_by_cause": [
                {"cause": ("direct call to the token contract by an address that is not the wallet"
                           if on_token and entry == action else "another transaction"),
                 "sender": sender, "sender_ever_a_wallet_owner": any(sender in owners for _, owners, _, _ in tl),
                 "called_contract_is_the_token": on_token, "entry_function": entry, "events": len(group),
                 "first_block": min(r["block"] for r in group), "last_block": max(r["block"] for r in group),
                 "first_utc": utc_second(min(r["ts"] for r in group)),
                 "last_utc": utc_second(max(r["ts"] for r in group)),
                 "events_before_the_wallets_first_submission": sum(r["ts"] < first_submission for r in group),
                 "call_argument_is_the_event_address": sum(
                     origin[r["tx"]]["argument"] == r["address"].lower() for r in group)}
                for (sender, on_token, entry), group in sorted(causes.items())]}
    window = [r for r in am.rows_of(OWNER_CALLS) if r["chain"] == chain]
    on_the_token = [p["exec"] for t, p in P.items()
                    if p["exec_hash"] and calls[t]["destination_is_usdt"] == "1"]
    return {"actions": actions,
            "wallet_first_submission_utc": utc_second(first_submission),
            "wallet_first_execution_on_the_token_utc": utc_second(min(on_the_token)),
            "last_token_event_outside_the_wallet_utc":
                utc_second(max(int(r["ts"]) for r in origin.values())) if origin else None,
            "outside_senders_calls_until_the_wallets_first_token_execution": dict(Counter(
                r["function"] or r["selector"] for r in window)),
            "ownership_transfers_in_that_window": [
                {"utc": utc_second(r["ts"]), "block": int(r["block"]), "tx_hash": r["tx_hash"],
                 "sender": r["sender"], "called_contract_is_the_token": r["called_is_usdt"] == "1",
                 "new_owner": r["argument"], "new_owner_is_the_wallet": r["argument"] == wallet,
                 "result": r["result"]}
                for r in window if r["function"] == "transferOwnership"]}


def native_fits(records, train, start):
    """Each model under its own approval_model objective, as in compare_timing_models.

    The native Q4 likelihood is unbounded when zero-exposure proposals carry approvals;
    its optimiser can then leave the floating-point range. Such a fit is reported as
    failed and the model is left out of that period's native ranking.
    """
    signers = sorted({r["signer"] for r in records})
    fits = {"b0": am.fit_b0(train, start), "q1": am.fit_m0(records),
            "q2": am.fit_m1(records, signers), "q3": am.fit_m3(records, signers),
            "q5": am.fit_m4(train, signers)}
    try:
        fits["q4"] = am.fit_m2(records, signers)
    except (ValueError, OverflowError) as exc:
        return fits, {"q4": f"{type(exc).__name__}: {exc}"}
    return fits, {}


def native_scores(test, fits):
    """Per-proposal density scores, checked against approval_model.score_target."""
    values = {}
    for name, par in fits.items():
        values[name] = log_scores(name, par, test)
        clock = am.CalClock(par["c"], min(p["s"] for p in test),
                            max(p["s"] for p in test) + am.FORECAST_HORIZON_S) if name == "q3" else None
        reference = am.score_target(test, name, par, clock)["loglik"]
        if abs(values[name].sum() - reference) > 1e-6 * max(1.0, abs(reference)):
            raise ArithmeticError(f"{name} vectorised score disagrees with score_target")
    return values


def b0_type(group_of, train, test, start, width, scores, predictions):
    """B0 stratified by submission-time call group, as CALL_TYPE_DESIGN fixes it.

    Starts from the pooled B0 scores and forecasts; each group with enough training proposals
    and a converged fit overwrites its own held-out proposals.
    """
    values = {design: scores[design]["b0"].copy()
              for design in ("target_refit_density", "target_refit_interval")}
    forecast = {h: list(models["b0"]) for h, models in predictions.items()}
    groups = [group_of(p) for p in test]
    record = {}
    for group in GROUPS:
        members = [p for p in train if group_of(p) == group]
        index = [i for i, g in enumerate(groups) if g == group]
        record[group] = {"training_n": len(members), "heldout_n": len(index), "own_fit": False,
                         "fit_failure": None, "parameters": None}
        if len(members) < MIN_TRAINING:
            continue
        try:
            seed = am.fit_b0(members, start)
            density, _ = target_refit("b0", seed, members)
            interval, _ = target_refit("b0", seed, members, width)
        except RuntimeError as exc:
            record[group]["fit_failure"] = str(exc)
            continue
        record[group].update(own_fit=True, parameters={"density": density, "interval": interval})
        subset = [test[i] for i in index]
        if subset:
            values["target_refit_density"][index] = log_scores("b0", density, subset)
            values["target_refit_interval"][index] = log_scores("b0", interval, subset, width)
            # A forecast is updated only where the caller asked for deadline probabilities.
            for h, own in (deadline_predictions(subset, {"b0": interval}, width) if forecast else {}).items():
                for i, value in zip(index, own["b0"]):
                    forecast[h][i] = value
    return {"groups": groups, "values": values, "predictions": forecast}, record


def other_width(group_of, train, test, start, width, seeds, rescored, nominal_groups):
    """B0, B0-type and Q4 at another bin width: the nominal-bin fits rescored, and refits made there."""
    groups = [group_of(p) for p in test]
    kept = {"b0": rescored["b0"], "b0_type": rescored["b0"].copy(), "q4": rescored["q4"]}
    for group, record in nominal_groups.items():
        index = [i for i, g in enumerate(groups) if g == group]
        if record["own_fit"] and index:
            kept["b0_type"][index] = log_scores("b0", record["parameters"]["interval"],
                                                [test[i] for i in index], width)
    fits, diagnostics, failures, refit, group_fits = {}, {}, {}, None, None
    for name in ("b0", "q4"):
        try:
            fits[name], diagnostics[name] = target_refit(name, seeds[name], train, width)
        except RuntimeError as exc:
            failures[name] = str(exc)
    if not failures:
        refit = {name: log_scores(name, par, test, width) for name, par in fits.items()}
        typed, group_fits = b0_type(group_of, train, test, start, width,
                                    {design: {"b0": refit["b0"]} for design in
                                     ("target_refit_density", "target_refit_interval")}, {})
        refit["b0_type"] = typed["values"]["target_refit_interval"]
        for record in group_fits.values():
            record["parameters"] = record["parameters"] and {"interval": record["parameters"]["interval"]}
    return ({"rescored": kept, "refit": refit},
            {"fit_diagnostics": diagnostics, "fit_failures": failures, "group_fits": group_fits})


def evaluate_period(chain, start):
    """Fit all six models before `start` and score the following 90-day submission cohort."""
    P, tl, snapshot = load_chain(chain)
    width = am.BLOCK_S[chain]
    records, train, test = cohorts(P, tl, snapshot, start, start + PERIOD_DAYS * DAY)
    if len(train) < MIN_TRAINING or len(test) < MIN_HELDOUT:
        raise ValueError("rolling fold lacks sufficient training or test proposals")
    native, native_failures = native_fits(records, train, start)
    seeds = {**native, "q4": {"mu": native["q2"]["mu"], "a": .5}}
    fits, refits, fit_diagnostics, target_failures = {}, {}, {}, {}
    for name in MODELS:
        try:
            density_fit = target_refit(name, seeds[name], train)
            interval_fit = target_refit(name, seeds[name], train, width)
        except RuntimeError as exc:
            # Without B0 or Q4 there is no period; any other model only leaves its rankings.
            if name in ("b0", "q4"):
                raise
            target_failures[name] = str(exc)
            continue
        fits[name], refits[name] = density_fit[0], interval_fit[0]
        fit_diagnostics[name] = {"density": density_fit[1], "interval": interval_fit[1]}
    density, density_values = compare_pair(test, fits)
    interval, interval_values = compare_pair(test, refits, width)
    values = {"native_density": native_scores(test, native), "target_refit_density": density_values,
              "target_refit_interval": interval_values}
    predictions = deadline_predictions(test, refits, width)
    resolution = {str(w): {name: log_scores(name, par, test, w) for name, par in refits.items()}
                  for w in RESOLUTIONS_S if w != width}
    calls = submission_calls(chain)

    def group_of(p):
        return call_group(calls[p["id"]])

    typed, group_fits = b0_type(group_of, train, test, start, width, values, predictions)
    widths = {str(w): other_width(group_of, train, test, start, w, seeds, resolution[str(w)], group_fits)
              for w in RESOLUTIONS_S if w != width}
    # The first roll-back run fitted every boxed model with L-BFGS-B and dropped a period on any failure.
    first_run_failures = dict(target_failures)
    for name, by_target in fit_diagnostics.items():
        for label, bin_width in (("density", None), ("interval", width)):
            if by_target[label]["bounded"] and by_target[label]["optimizer"] == "Nelder-Mead":
                try:
                    target_refit(name, seeds[name], train, bin_width, nelder_mead=False)
                except RuntimeError as exc:
                    first_run_failures[name] = str(exc)
    fold = {"start_utc": utc_day(start), "end_utc_exclusive": utc_day(start + PERIOD_DAYS * DAY),
            "training_n": len(train), "heldout_n": len(test),
            "fit_diagnostics": fit_diagnostics,
            "raw_joint_zero_exposure": zero_exposure_diagnostic(records),
            "training_censor_counts": dict(Counter(p["censor_reason"] for p in train)),
            "heldout_censor_counts": dict(Counter(p["censor_reason"] for p in test)),
            "density_target_refit": density, "interval_target_refit": interval,
            "deadline_calibration": deadline_calibration(test, pair_only(predictions), width),
            "delay": {"training": delay_summary(train), "heldout": delay_summary(test),
                      "heldout_freeze": freeze_delay(chain, test)},
            "population": population(chain, test),
            "call_type": {"group_fits": group_fits},
            "resolution_refits": {w: record for w, (_, record) in widths.items()},
            "six_model": {
                "native_converged": {name: bool(native[name]["conv"]) for name in ("q4", "q5")
                                     if name in native},
                "native_fit_failures": native_failures,
                "target_fit_failures": target_failures,
                "first_run_optimizer_failures": first_run_failures,
                "deadline_calibration_interval_refit": deadline_calibration(test, predictions, width),
                **{design: ranking(test, scores) for design, scores in values.items()}}}
    return {"fold": fold, "test": test, "values": values, "predictions": predictions,
            "resolution": resolution, "typed": typed,
            "widths": {w: scores for w, (scores, _) in widths.items()}}


def pair_only(predictions):
    return {h: {name: models[name] for name in ("b0", "q4")} for h, models in predictions.items()}


def pool_periods(evaluations, width):
    """Proposal-weighted pooling; each proposal keeps the forecast of its own training origin."""
    props = [p for e in evaluations for p in e["test"]]
    # A model enters a pooled ranking only if every pooled period scored it.
    values = {design: {name: np.concatenate([e["values"][design][name] for e in evaluations])
                       for name in MODELS if all(name in e["values"][design] for e in evaluations)}
              for design in evaluations[0]["values"]}
    predictions = {h: {name: [v for e in evaluations for v in e["predictions"][h][name]]
                       for name in values["target_refit_interval"]}
                   for h in evaluations[0]["predictions"]}
    pair = {key: {str(days): paired_summary(props, values[design]["b0"], values[design]["q4"], days)
                  for days in BLOCK_DAYS}
            for key, design in (("density", "target_refit_density"),
                                ("interval_target_refit", "target_refit_interval"))}
    difference = values["target_refit_interval"]["b0"] - values["target_refit_interval"]["q4"]
    return {**pair, "periods": len(evaluations),
            "deadline_calibration": deadline_calibration(props, pair_only(predictions), width),
            "delay": {"heldout": delay_summary(props)},
            "adjacent_block_dependence": {str(days): block_lag1(props, difference, days)
                                          for days in BLOCK_DAYS},
            "six_model": {
                "deadline_calibration_interval_refit": deadline_calibration(props, predictions, width),
                **{design: ranking(props, scores) for design, scores in values.items()}}}


def primary_starts(snapshot):
    # Four disjoint 90-day submission cohorts, each with complete 30-day administrative
    # follow-up available. Each origin refits from the preceding 365 days only.
    end = (snapshot // DAY) * DAY - am.FORECAST_HORIZON_S
    return list(range(end - PRIMARY_PERIODS * PERIOD_DAYS * DAY, end, PERIOD_DAYS * DAY))


def rollback_starts(chain):
    """Earlier cohorts of the same design, admitted by the stated rule before any is scored."""
    P, tl, snapshot = load_chain(chain)
    first_day = (min(p["sub"] for p in P.values()) // DAY) * DAY
    starts, start = [], primary_starts(snapshot)[0]
    while True:
        start -= PERIOD_DAYS * DAY
        if start - TRAINING_DAYS * DAY < first_day:
            reason = {"rule": "training_window_precedes_first_submission"}
            break
        _, train, test = cohorts(P, tl, snapshot, start, start + PERIOD_DAYS * DAY)
        if len(train) < MIN_TRAINING or len(test) < MIN_HELDOUT:
            reason = {"rule": "sufficiency", "training_n": len(train), "heldout_n": len(test)}
            break
        starts.append(start)
    return starts, {**reason, "first_submission_utc": utc_day(first_day),
                    "rejected_start_utc": utc_day(start)}


def evaluate_rollback(chain, start):
    """A fit that does not converge is recorded, not silently dropped."""
    try:
        return evaluate_period(chain, start)
    except (RuntimeError, ArithmeticError) as exc:
        return {"failed": {"start_utc": utc_day(start), "error": f"{type(exc).__name__}: {exc}"}}


def design_overlap(start, test, cutoff):
    """Where one test cohort falls relative to the initial single-split windows."""
    stop, training_start = start + PERIOD_DAYS * DAY, cutoff - TRAINING_DAYS * DAY
    heldout_days = max(0, stop - max(start, cutoff)) // DAY
    training_days = max(0, min(stop, cutoff) - max(start, training_start)) // DAY
    if heldout_days:
        status = "inside_initial_heldout" if heldout_days == PERIOD_DAYS else "partly_in_initial_heldout"
    elif training_days:
        status = ("inside_initial_training_year" if training_days == PERIOD_DAYS
                  else "partly_in_initial_training_year")
    else:
        status = "before_initial_training_year"
    inside = sum(p["s"] >= cutoff for p in test)
    year = sum(training_start <= p["s"] < cutoff for p in test)
    return {"status": status, "days_in_initial_heldout": int(heldout_days),
            "days_in_initial_training_year": int(training_days),
            "initial_heldout_overlap_from_utc": utc_day(max(start, cutoff)) if heldout_days else None,
            "heldout_n_in_initial_heldout": inside,
            "heldout_n_in_initial_training_year": year,
            "heldout_n_in_neither": len(test) - inside - year,
            "rolling_training_days_in_initial_heldout":
                int(max(0, start - max(start - TRAINING_DAYS * DAY, cutoff)) // DAY),
            # approval_model's all-history sensitivity trained on everything before the split.
            "outcomes_in_all_history_sensitivity_training": bool(start < cutoff)}


def spearman(x, y):
    if len(x) < 3 or len(set(x)) < 2 or len(set(y)) < 2:
        return {"n": len(x), "rho": None, "p_value_t_approximation": None}
    result = stats.spearmanr(x, y)
    return {"n": len(x), "rho": float(result.statistic),
            "p_value_t_approximation": float(result.pvalue)}


def serial_association(x, y):
    """Companions to a Spearman rho for periods in time order, which are not independent.

    Circular shifts of one series keep both serial orders; first differences drop a shared trend.
    """
    observed = abs(stats.spearmanr(x, y).statistic)
    shifted = [abs(stats.spearmanr(x, np.roll(y, s)).statistic) for s in range(1, len(x))]
    dx, dy = np.diff(x), np.diff(y)
    differenced = (float(stats.spearmanr(dx, dy).statistic)
                   if len(dx) >= 3 and np.ptp(dx) and np.ptp(dy) else None)
    return {"circular_shift_p_value": (1 + sum(v >= observed - 1e-12 for v in shifted)) / len(x),
            "circular_shift_arrangements": len(x),
            "first_difference_rho": differenced, "first_difference_n": len(dx)}


def association(rows, x_of, y_of):
    """Spearman rho over periods, with serial companions when the periods are consecutive."""
    out = spearman([x_of(r) for r in rows], [y_of(r) for r in rows])
    ordered = sorted(rows, key=lambda r: r["start_utc"])
    gaps = {day_ts(b["start_utc"]) - day_ts(a["start_utc"]) for a, b in zip(ordered, ordered[1:])}
    out["consecutive_periods"] = gaps <= {PERIOD_DAYS * DAY}
    if out["rho"] is None or not out["consecutive_periods"]:
        return {**out, **dict.fromkeys(("circular_shift_p_value", "circular_shift_arrangements",
                                        "first_difference_rho", "first_difference_n"))}
    return {**out, **serial_association([x_of(r) for r in ordered], [y_of(r) for r in ordered])}


def stationarity(chain, cutoff, designs):
    """Approval delay by rolling period and calendar year, and how B0-minus-Q4 moves with it."""
    P, tl, snapshot = load_chain(chain)
    _, observed = am.risk_records(P, tl, snapshot, stop_at_change=True,
                                  horizon_s=am.FORECAST_HORIZON_S)
    eligible = [p for p in observed if p["k"] >= 2]
    # Kept as first published (Ethereum only); `freeze` below covers both wallets.
    freezes = am.freeze_ids(chain, P)[0] if chain == "eth" else None
    years = defaultdict(list)
    for p in eligible:
        years[time.gmtime(p["s"]).tm_year].append(p)
    by_year = []
    for year, props in sorted(years.items()):
        by_year.append({"year": year, **delay_summary(props),
                        "first_submission_utc": utc_day(min(p["s"] for p in props)),
                        "last_submission_utc": utc_day(max(p["s"] for p in props)),
                        "freeze_executing": None if freezes is None else delay_summary(
                            [p for p in props if p["id"] in freezes]),
                        "freeze": freeze_delay(chain, props)})
    by_period, tracking = [], {}
    for design, folds in designs.items():
        rows = []
        for fold in folds:
            heldout, training = fold["delay"]["heldout"], fold["delay"]["training"]
            score = fold["interval_target_refit"]["7"]
            ratio = (float(np.log(heldout["km_median_s"] / training["km_median_s"]))
                     if heldout["km_median_s"] and training["km_median_s"] else None)
            rows.append({"design": design, "start_utc": fold["start_utc"],
                         "heldout_n": fold["heldout_n"],
                         "heldout_km_median_s": heldout["km_median_s"],
                         "training_km_median_s": training["km_median_s"],
                         "log_heldout_over_training_median": ratio,
                         "b0_mean": score["b0_mean"], "q4_mean": score["q4_mean"],
                         "b0_minus_q4": score["b0_minus_q4"],
                         "freeze_n": fold["delay"]["heldout_freeze"]["n"],
                         "freeze_quorum_km_median_s": fold["delay"]["heldout_freeze"]["quorum_km_median_s"],
                         "freeze_execution_median_s": fold["delay"]["heldout_freeze"]["execution_median_s"]})
        by_period += rows
    for label, rows in (("primary", [r for r in by_period if r["design"] == "primary"]),
                        ("all_periods", by_period)):
        usable = [r for r in rows if r["heldout_km_median_s"] is not None]
        drift = [r for r in usable if r["log_heldout_over_training_median"] is not None]
        tracking[label] = {
            "b0_minus_q4_vs_heldout_median": association(
                usable, lambda r: r["heldout_km_median_s"], lambda r: r["b0_minus_q4"]),
            "b0_minus_q4_vs_log_heldout_over_training_median": association(
                drift, lambda r: r["log_heldout_over_training_median"], lambda r: r["b0_minus_q4"]),
            "heldout_median_vs_period_order": association(
                usable, lambda r: day_ts(r["start_utc"]), lambda r: r["heldout_km_median_s"])}
    return {"target": "submission to first standing quorum, fixed governance, 30-day horizon; "
                      "threshold >= 2; all proposal types unless a freeze subset is named",
            "median_rule": MEDIAN_RULE,
            "initial_split_utc": utc_day(cutoff), "by_calendar_year": by_year,
            "by_period": by_period, "tracking": tracking,
            "tracking_note": "No calibrated p-value is offered. p_value_t_approximation treats periods as "
                "independent, which they are not: adjacent periods share "
                f"{TRAINING_DAYS - PERIOD_DAYS} of {TRAINING_DAYS} training days and the delay series "
                "trends. circular_shift_p_value is the share of the T circular shifts of one series "
                "(identity included) whose |rho| reaches the observed one; it keeps each series' serial "
                "order, cannot fall below 1/T, and still assumes stationarity. first_difference_rho "
                "correlates period-to-period changes and so removes a shared trend. All three are "
                "descriptive; the serial fields are null unless the periods are consecutive."}


def evidence(folds, pooled):
    """Counts behind the summary statement; every list holds 1-based period numbers."""
    def periods(test):
        return [i + 1 for i, fold in enumerate(folds) if test(fold["interval_target_refit"])]

    def excludes(key, flag, sign):
        return periods(lambda s: s[key][flag] is False and sign * s[key]["b0_minus_q4"] > 0)

    out = {"periods": len(folds),
           "median_period_b0_minus_q4": float(np.median(
               [fold["interval_target_refit"]["7"]["b0_minus_q4"] for fold in folds])) if folds else None,
           "q4_ahead_point": periods(lambda s: s["7"]["b0_minus_q4"] < 0),
           "b0_ahead_point": periods(lambda s: s["7"]["b0_minus_q4"] > 0),
           "unsupported_28d_percentile_intervals":
               periods(lambda s: not s["28"]["percentile_interval_supported"]),
           "unsupported_7d_percentile_intervals":
               periods(lambda s: not s["7"]["percentile_interval_supported"])}
    for name, key, flag in (("7d_percentile", "7", "percentile_interval_contains_zero"),
                            ("28d_percentile", "28", "percentile_interval_contains_zero"),
                            ("7d_jackknife_t", "7", "jackknife_t_contains_zero")):
        out[f"q4_ahead_{name}_excludes_zero"] = excludes(key, flag, -1)
        out[f"b0_ahead_{name}_excludes_zero"] = excludes(key, flag, 1)
    if pooled is not None:
        out["pooled"] = {days: {k: pooled["interval_target_refit"][days][k] for k in (
            "n", "b0_minus_q4", "active_calendar_blocks", "percentile_interval_95",
            "percentile_interval_contains_zero", "percentile_interval_supported",
            "jackknife_t_interval_95", "jackknife_t_contains_zero")} for days in ("7", "28")}
    out["six_model_ranks"] = {design: {name: [fold["six_model"][design]["models"].get(name, {}).get("rank")
                                              for fold in folds] for name in MODELS}
                              for design in ("native_density", "target_refit_density",
                                             "target_refit_interval")}
    return out


def restricted(evaluation, keep=lambda p: True):
    """One evaluation's B0/Q4 interval scores and deadline forecasts on some held-out proposals."""
    index = [i for i, p in enumerate(evaluation["test"]) if keep(p)]
    scores = evaluation["values"]["target_refit_interval"]
    return {"test": [evaluation["test"][i] for i in index],
            "values": {name: scores[name][index] for name in ("b0", "q4")},
            "predictions": {h: {name: [models[name][i] for i in index] for name in ("b0", "q4")}
                            for h, models in evaluation["predictions"].items()}}


def pair_scores(parts, width):
    """Scoring only: pooled B0-minus-Q4 and deadline calibration over restricted evaluations."""
    props = [p for part in parts for p in part["test"]]
    if not props:
        return None
    values = {name: np.concatenate([part["values"][name] for part in parts]) for name in ("b0", "q4")}
    predictions = {h: {name: [v for part in parts for v in part["predictions"][h][name]]
                       for name in ("b0", "q4")} for h in parts[0]["predictions"]}
    return {"periods": sum(bool(part["test"]) for part in parts), "n": len(props),
            "completed_n": sum(p["reached"] for p in props),
            "interval_target_refit": {str(days): paired_summary(props, values["b0"], values["q4"], days)
                                      for days in BLOCK_DAYS},
            "deadline_calibration": deadline_calibration(props, predictions, width)}


def freeze_sensitivity(chain, evaluations, width):
    """The all-proposal forecasts scored on executed freeze proposals and on the rest."""
    kinds = call_types(chain)
    split = [(e, restricted(e, lambda p: kinds[p["id"]] == FREEZE),
              restricted(e, lambda p: kinds[p["id"]] != FREEZE)) for e in evaluations]
    return {"scope": "Execution-defined subset, kept as a historical sensitivity analysis. Scoring "
                "only: the all-proposal fits are not refitted. A freeze proposal is here one whose "
                "execution transaction emitted AddedBlackList, so membership is known only after "
                "execution; freeze requests that never executed sit in `other`, and almost every "
                "member has completed. This shows how the forecasts score on proposals that turned "
                "out to be executed freezes. The submission-time typing under call_type includes "
                "the unexecuted freeze requests.",
            "periods": [{"start_utc": e["fold"]["start_utc"], "heldout_n": len(e["test"]),
                         "freeze": pair_scores([freeze], width), "other": pair_scores([other], width)}
                        for e, freeze, other in split],
            "pooled": {"freeze": pair_scores([freeze for _, freeze, _ in split], width),
                       "other": pair_scores([other for _, _, other in split], width)}}


def fit_and_resolution(evaluations, width):
    """Pooled B0-minus-Q4 and model order under each fitting objective and each score, kept apart."""
    props = [p for e in evaluations for p in e["test"]]
    settings = [("native_objective", "density_1s_floor", None, False,
                 lambda e: e["values"]["native_density"]),
                ("target_density", "density_1s_floor", None, True,
                 lambda e: e["values"]["target_refit_density"])]
    bins = {width: lambda e: e["values"]["target_refit_interval"],
            **{int(w): lambda e, w=w: e["resolution"][w] for w in evaluations[0]["resolution"]}}
    settings += [("target_interval_at_block_bin", "interval", w, w == width, bins[w]) for w in sorted(bins)]
    rows = []
    for fit, score, bin_width, refitted, values_of in settings:
        scored = [values_of(e) for e in evaluations]
        # A model is ranked only if every period scored it; B0-Q4 uses the periods that scored both.
        stacked = {m: np.concatenate([s[m] for s in scored]) for m in MODELS if all(m in s for s in scored)}
        both = [(e, s) for e, s in zip(evaluations, scored) if "b0" in s and "q4" in s]
        pair_props = [p for e, _ in both for p in e["test"]]
        rank = ranking(props, stacked)
        rows.append({"fit": fit, "score": score, "bin_width_s": bin_width,
                     "fitting_target": fit.replace("target_interval_at_block_bin", "interval target")
                                          .replace("target_density", "density target")
                                          .replace("native_objective", "native objective of each model"),
                     "fitting_bin_width_s": width if score == "interval" else None,
                     "scoring_bin_width_s": bin_width, "refit": refitted,
                     "label": ("fitted to this score" if refitted else
                               "nominal-bin fits rescored" if score == "interval" else
                               "native fits scored on the density target"),
                     "fitted_to_this_score": refitted, "models_ranked": list(stacked),
                     "order": order_text(rank),
                     "mean_log_score": {m: rank["models"][m]["mean_log_score"] for m in stacked},
                     "b0_minus_q4_periods": len(both),
                     "b0_minus_q4": {str(days): paired_summary(
                         pair_props, np.concatenate([s["b0"] for _, s in both]),
                         np.concatenate([s["q4"] for _, s in both]), days) for days in BLOCK_DAYS}
                         if both else None})
    return rows


def moving_block_range(props, difference, block_days=BLOCK_DAYS[0], reps=2000):
    """Percentile range of a paired mean when runs of adjacent calendar blocks are resampled together."""
    blocks = defaultdict(list)
    for p, value in zip(props, difference):
        blocks[int(p["s"] // (block_days * DAY))].append(float(value))
    ordered = [blocks[k] for k in sorted(blocks)]
    totals, counts = np.array([sum(v) for v in ordered]), np.array([len(v) for v in ordered])
    run = int(np.ceil(round(len(ordered) ** (1 / 3), 9)))
    rng = np.random.default_rng(SEED)
    starts = rng.integers(0, len(ordered), size=(reps, int(np.ceil(len(ordered) / run))))
    draws = ((starts[:, :, None] + np.arange(run)) % len(ordered)).reshape(reps, -1)[:, :len(ordered)]
    means = totals[draws].sum(axis=1) / counts[draws].sum(axis=1)
    low, high = np.quantile(means, [.025, .975]).tolist()
    return {"block_days": block_days, "active_calendar_blocks": len(ordered), "run_length_blocks": run,
            "bootstrap_replicates": reps, "mean_difference": float(np.mean(difference)),
            "range_95": [low, high], "range_contains_zero": bool(low <= 0 <= high)}


def typed_values(evaluation):
    return {"b0": evaluation["values"]["target_refit_interval"]["b0"],
            "b0_type": evaluation["typed"]["values"]["target_refit_interval"],
            "q4": evaluation["values"]["target_refit_interval"]["q4"]}


def moving_block_ranges(sets):
    """The dependence-preserving second range for the pooled roll-back comparisons."""
    def cell(group):
        if not group:
            return None
        props = [p for e in group for p in e["test"]]
        stacked = {m: np.concatenate([typed_values(e)[m] for e in group]) for m in TYPED}
        return {f"{a}_minus_{b}": moving_block_range(props, stacked[a] - stacked[b]) for a, b in COMPARISONS}

    return {"rule": MOVING_BLOCK_RULE, "assumptions": MOVING_BLOCK_ASSUMPTIONS,
            **{name: cell(group) for name, group in sets.items()}}


def resolution_sensitivity(sets, width):
    """Three paired comparisons at each bin width: nominal-bin fits rescored, and refits at that width."""
    def row(group, values_of, fitted_at, scored_at):
        used = [(e, values) for e in group for values in [values_of(e)] if values is not None]
        props = [p for e, _ in used for p in e["test"]]
        if not props:
            return None
        stacked = {m: np.concatenate([values[m] for _, values in used]) for m in TYPED}
        return {"fitting_target": "interval target", "fitting_bin_width_s": fitted_at,
                "scoring_bin_width_s": scored_at, "refit": fitted_at == scored_at,
                "label": "refitted at the scoring width" if fitted_at == scored_at
                         else "nominal-bin fits rescored",
                "periods": len(used), "periods_without_a_converged_refit": len(group) - len(used),
                "n": len(props), "mean_log_score": {m: float(stacked[m].mean()) for m in TYPED},
                **{f"{a}_minus_{b}": {str(days): block_summary(props, stacked[a] - stacked[b], days)
                                      for days in BLOCK_DAYS} for a, b in COMPARISONS}}

    def agreement(kept, refit):
        if kept is None or refit is None or refit["periods_without_a_converged_refit"]:
            return None
        out = {}
        for a, b in COMPARISONS:
            key = f"{a}_minus_{b}"
            zero = {days: {"rescored": kept[key][days]["percentile_interval_contains_zero"],
                           "refit": refit[key][days]["percentile_interval_contains_zero"]}
                    for days in map(str, BLOCK_DAYS)}
            means = kept[key][str(BLOCK_DAYS[0])]["mean_difference"], refit[key][str(BLOCK_DAYS[0])]["mean_difference"]
            out[key] = {"rescored_mean_difference": means[0], "refit_mean_difference": means[1],
                        "same_sign": (means[0] < 0) == (means[1] < 0), "interval_contains_zero": zero,
                        "same_zero_status": all(z["rescored"] == z["refit"] for z in zero.values())}
        return out

    def fits(group, w):
        records = [e["fold"]["resolution_refits"][w] for e in group]
        own = [d for r in records for d in r["fit_diagnostics"].values()]
        strata = [g for r in records if r["group_fits"] for g in r["group_fits"].values()]
        return {"periods": len(records), "fits": len(own),
                "fit_failures": {m: sum(m in r["fit_failures"] for r in records) for m in ("b0", "q4")},
                "starts_run": sum(len(d["starts"]) for d in own),
                "starts_not_converged": sum(not s["converged"] for d in own for s in d["starts"]),
                "fits_with_boundary_parameters": {
                    m: sum(bool(r["fit_diagnostics"][m]["boundary_parameter_indices"])
                           for r in records if m in r["fit_diagnostics"]) for m in ("b0", "q4")},
                "nominal_bin_fits_with_boundary_parameters": {
                    m: sum(bool(e["fold"]["fit_diagnostics"][m]["interval"]["boundary_parameter_indices"])
                           for e in group) for m in ("b0", "q4")},
                "b0_type_group_fits": {"own": sum(g["own_fit"] for g in strata),
                                       "failed": sum(g["fit_failure"] is not None for g in strata),
                                       "pooled_fallback": sum(not g["own_fit"] for g in strata)}}

    out = {"status": REVISION_SENSITIVITY, "nominal_bin_width_s": width, "sets": {}}
    for name, group in sets.items():
        if not group:
            out["sets"][name] = None
            continue
        rows, agree, summary = [row(group, typed_values, width, width)], {}, {}
        for w in group[0]["widths"]:
            kept = row(group, lambda e, w=w: e["widths"][w]["rescored"], width, int(w))
            refit = row(group, lambda e, w=w: e["widths"][w]["refit"], int(w), int(w))
            rows += [r for r in (kept, refit) if r is not None]
            agree[w], summary[w] = agreement(kept, refit), fits(group, w)
        out["sets"][name] = {"rows": rows, "agreement": agree, "refit_summary": summary}
    return out


def first_run_handling(earlier, untouched, width):
    """Pooled B0-minus-Q4 as the first roll-back run handled failures: any failed fit drops the period."""
    def kept(group):
        return [restricted(e) for e in group if not e["fold"]["six_model"]["first_run_optimizer_failures"]]

    return {"dropped_periods": [
                {"start_utc": e["fold"]["start_utc"],
                 "failed_models": sorted(e["fold"]["six_model"]["first_run_optimizer_failures"])}
                for e in earlier if e["fold"]["six_model"]["first_run_optimizer_failures"]],
            "pooled_all": pair_scores(kept(earlier), width),
            "pooled_before_initial_training_year": pair_scores(kept(untouched), width)}


def typed_part(evaluation, keep=lambda group: True):
    """B0, B0-type and Q4 scores and deadline forecasts on held-out proposals of chosen groups."""
    typed = evaluation["typed"]
    index = [i for i, group in enumerate(typed["groups"]) if keep(group)]

    def of(source, own):
        return {"b0": source["b0"], "b0_type": own, "q4": source["q4"]}

    return {"test": [evaluation["test"][i] for i in index],
            "values": {design: {name: np.asarray(v)[index] for name, v in of(
                           evaluation["values"][design], typed["values"][design]).items()}
                       for design in typed["values"]},
            "predictions": {h: {name: [v[i] for i in index] for name, v in of(
                                models, typed["predictions"][h]).items()}
                            for h, models in evaluation["predictions"].items()}}


def typed_scores(parts, width):
    """One cell of the call-type design: three models, three paired differences, calibration."""
    props = [p for part in parts for p in part["test"]]
    if not props:
        return None
    out = {"periods": sum(bool(part["test"]) for part in parts), "n": len(props),
           "completed_n": sum(p["reached"] for p in props)}
    for key, design in (("interval", "target_refit_interval"), ("density", "target_refit_density")):
        stacked = {name: np.concatenate([part["values"][design][name] for part in parts])
                   for name in TYPED}
        out[key] = {"mean_log_score": {name: float(stacked[name].mean()) for name in TYPED},
                    **{f"{a}_minus_{b}": {str(days): block_summary(props, stacked[a] - stacked[b], days)
                                          for days in BLOCK_DAYS}
                       for a, b in (("b0", "q4"), ("b0", "b0_type"), ("b0_type", "q4"))}}
    predictions = {h: {name: [v for part in parts for v in part["predictions"][h][name]]
                       for name in TYPED} for h in parts[0]["predictions"]}
    out["deadline_calibration"] = deadline_calibration(props, predictions, width)
    return out


def call_type_evaluation(primary, earlier, untouched, width, six):
    """Every cell CALL_TYPE_DESIGN names: all proposals and each group, per period and pooled."""
    pools = {"primary_pooled": primary, "rollback_all": earlier,
             "rollback_before_initial_training_year": untouched}

    def cells(keep):
        return {"primary_periods": [{"start_utc": e["fold"]["start_utc"],
                                     "scores": typed_scores([typed_part(e, keep)], width)}
                                    for e in primary],
                **{name: typed_scores([typed_part(e, keep) for e in group], width) if group else None
                   for name, group in pools.items()}}

    everything = cells(lambda group: True)
    order = {}
    for key, design in (("interval", "target_refit_interval"), ("density", "target_refit_density")):
        means = {name: m["mean_log_score"] for name, m in six[design]["models"].items()}
        means["b0_type"] = everything["primary_pooled"][key]["mean_log_score"]["b0_type"]
        ranked = sorted(means, key=lambda name: (-round(means[name] / TIE_NATS), name))
        order[key] = {"order": ranked, "b0_type_rank": ranked.index("b0_type") + 1, "mean_log_score": means,
                      "tied_with_next": [round(means[a] / TIE_NATS) == round(means[b] / TIE_NATS)
                                         for a, b in zip(ranked, ranked[1:])]}
    return {"all_proposals": everything,
            "by_group": {group: cells(lambda g, group=group: g == group) for group in GROUPS},
            "seven_model_order_primary_pooled": order}


def analyse_chain(chain, evaluations):
    """Assemble one wallet from period evaluations keyed by start timestamp."""
    P, tl, snapshot = load_chain(chain)
    _, all_props = am.risk_records(P, tl, snapshot)
    all_props.sort(key=lambda p: p["s"])
    cutoff = (all_props[int(.75 * len(all_props))]["s"] // DAY) * DAY
    width = am.BLOCK_S[chain]

    def annotated(group):
        for e in group:
            e["fold"]["design_overlap"] = design_overlap(day_ts(e["fold"]["start_utc"]), e["test"], cutoff)
        return [e["fold"] for e in group]

    primary = [evaluations[start] for start in primary_starts(snapshot)]
    starts, stopped = rollback_starts(chain)
    attempted = [evaluations[start] for start in starts]
    earlier = sorted((e for e in attempted if "failed" not in e),
                     key=lambda e: e["fold"]["start_utc"])
    untouched = [e for e in earlier if day_ts(e["fold"]["end_utc_exclusive"])
                 <= cutoff - TRAINING_DAYS * DAY]
    rolling = {"folds": annotated(primary), "pooled": pool_periods(primary, width)}
    rollback = {"folds": annotated(earlier), "stopped": stopped,
                "failed_fits": [e["failed"] for e in attempted if "failed" in e],
                "pooled_all": pool_periods(earlier, width) if earlier else None,
                "pooled_before_initial_training_year":
                    pool_periods(untouched, width) if untouched else None,
                "first_run_handling": first_run_handling(earlier, untouched, width),
                "interval_label": ROLLBACK_INTERVAL_LABEL,
                "moving_block_ranges": moving_block_ranges(
                    {"pooled_all": earlier, "pooled_before_initial_training_year": untouched})}
    rolling["pooled"]["fit_and_resolution"] = fit_and_resolution(primary, width)
    overlap = [f["design_overlap"] for f in rolling["folds"]]
    earlier_overlap = [f["design_overlap"] for f in rollback["folds"]]
    untouched_folds = [e["fold"] for e in untouched]
    return {"primary": primary_sensitivity(P, tl, snapshot, cutoff, width),
            "rolling": rolling, "rollback": rollback,
            "design_selection": {
                "initial_split_utc": utc_day(cutoff),
                "initial_training_window_utc": [utc_day(cutoff - TRAINING_DAYS * DAY), utc_day(cutoff)],
                "initial_heldout_window_utc": [utc_day(cutoff), utc_day(snapshot)],
                "primary_periods": [{"start_utc": f["start_utc"], "end_utc_exclusive": f["end_utc_exclusive"],
                                     **f["design_overlap"]} for f in rolling["folds"]],
                "primary_heldout_n_in_initial_heldout":
                    sum(f["design_overlap"]["heldout_n_in_initial_heldout"] for f in rolling["folds"]),
                "primary_heldout_n": sum(f["heldout_n"] for f in rolling["folds"]),
                "primary_heldout_n_in_initial_training_year":
                    sum(o["heldout_n_in_initial_training_year"] for o in overlap),
                "primary_heldout_n_in_neither": sum(o["heldout_n_in_neither"] for o in overlap),
                "rollback_periods_by_status": dict(Counter(
                    f["design_overlap"]["status"] for f in rollback["folds"])),
                "rollback_heldout_n": {
                    "in_initial_heldout": sum(o["heldout_n_in_initial_heldout"] for o in earlier_overlap),
                    "in_initial_training_year":
                        sum(o["heldout_n_in_initial_training_year"] for o in earlier_overlap),
                    "in_neither": sum(o["heldout_n_in_neither"] for o in earlier_overlap)},
                "all_history_sensitivity":
                    "approval_model's all-history sensitivity fit trained on every eligible proposal "
                    "submitted before the initial split. Roll-back periods with status "
                    "before_initial_training_year were never scored as held-out forecasts and lie "
                    f"outside the initial {TRAINING_DAYS}-day training year; they are not untouched by "
                    "every earlier fit.",
                "rollback_before_initial_training_year_heldout_n_in_all_history_training":
                    sum(f["heldout_n"] for f in untouched_folds
                        if f["design_overlap"]["outcomes_in_all_history_sensitivity_training"])},
            "population": {"eligibility": ELIGIBILITY, "call_type_source": CALL_TYPE_SOURCE,
                           "primary_pooled": population(chain, [p for e in primary for p in e["test"]])},
            "freeze_only": freeze_sensitivity(chain, primary, width),
            "call_type": {"validation": call_type_validation(chain),
                          **call_type_evaluation(primary, earlier, untouched, width,
                                                 rolling["pooled"]["six_model"])},
            "token_event_reconciliation": token_event_reconciliation(chain),
            "resolution_sensitivity": resolution_sensitivity(
                {"primary_pooled": primary, "rollback_all": earlier,
                 "rollback_before_initial_training_year": untouched}, width),
            "stationarity": stationarity(chain, cutoff, {"primary": rolling["folds"],
                                                         "rollback": rollback["folds"]}),
            "evidence": {"primary": evidence(rolling["folds"], rolling["pooled"]),
                         "rollback_all": evidence(rollback["folds"], rollback["pooled_all"]),
                         "rollback_before_initial_training_year": evidence(
                             untouched_folds, rollback["pooled_before_initial_training_year"])}}


def refresh_deadline_calibration(output):
    """Reuse archived fits only after input, cohort and original-score checks.

    This optional fast path adds the new diagnostics without changing any existing
    fit or score. The default full analysis below still reproduces all fields from
    source, including re-fitting every training origin.
    """
    if output["schema_version"] != SCHEMA_VERSION:
        raise ValueError("archived result has another schema; run full analysis")
    for path, expected in output["input_sha256"].items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError(f"archived fit input changed: {path}; run full analysis")
    for chain, results in output["chains"].items():
        P, tl, snapshot = am.load_proposals(chain)
        width, pooled = am.BLOCK_S[chain], []
        pooled_predictions = {str(h): {"b0": [], "q4": []} for h in DEADLINES_S}
        for fold in results["rolling"]["folds"]:
            start = calendar.timegm(time.strptime(fold["start_utc"], "%Y-%m-%d"))
            end = calendar.timegm(time.strptime(fold["end_utc_exclusive"], "%Y-%m-%d"))
            _, train, test = cohorts(P, tl, snapshot, start, end)
            if len(train) != fold["training_n"] or len(test) != fold["heldout_n"]:
                raise ValueError("archived fit cohort changed; run full analysis")
            fits = {name: fold["fit_diagnostics"][name]["interval"]["parameters"]
                    for name in ("b0", "q4")}
            for name, par in fits.items():
                score = float(log_scores(name, par, test, width).mean())
                if abs(score - fold["interval_target_refit"]["28"][f"{name}_mean"]) > 1e-10:
                    raise ValueError("archived forecast score changed; run full analysis")
            predictions = deadline_predictions(test, fits, width)
            fold["deadline_calibration"] = deadline_calibration(test, predictions, width)
            pooled.extend(test)
            for horizon, models in predictions.items():
                for name, values in models.items():
                    pooled_predictions[horizon][name].extend(values)
        results["rolling"]["pooled"]["deadline_calibration"] = deadline_calibration(
            pooled, pooled_predictions, width)
    output["deadline_calibration_scope"] = DEADLINE_SCOPE
    return output


def km_median(rows):
    """Product-limit median of (duration, event) pairs, by approval_model's quantile and its tie rule."""
    return am.observed_quantile([{"k": 2, "q": duration, "reached": event} for duration, event in rows], .5)


def gap_selection(P, tl, snapshot):
    """All proposal types, k=3; first governance/revocation change censors follow-up.

    An unresolved proposal's action is not identifiable from these event-only files.
    Consequently this is an all-proposal diagnostic alongside the completed-freeze
    benchmark, not an invented census of unexecuted freeze requests.
    """
    _, props = am.risk_records(P, tl, snapshot, stop_at_change=True)
    groups = defaultdict(list)
    for p in props:
        if p["k"] == 3:
            groups[p["n"]].append(p)
    freeze_ids, _ = am.freeze_ids("eth", P)
    completed = am.decompose(P, tl, freeze_ids)["rows"]
    out = {}
    for n, rows in sorted(groups.items()):
        second = [p for p in rows if p["gaps"]]
        first_gap = [(p["gaps"][0], True) if p["gaps"] else (p["q"], False) for p in rows]
        second_gap = [(p["q"] - p["gaps"][0], p["reached"]) for p in second]
        g1, g2 = km_median(first_gap), km_median(second_gap)
        resolved = [p for p in rows if p["reached"]]
        pending_second = [p for p in second if not p["reached"]]
        final_quorums = [am.quorum_time(P[p["id"]], tl) for p in pending_second]
        frozen = [p for p in completed if p["n"] == n and p["k"] == 3 and p["unchanged_workflow"]]
        complete_g1 = float(np.median([p["gaps"][0] for p in resolved])) if resolved else None
        complete_g2 = float(np.median([p["q"] - p["gaps"][0] for p in resolved])) if resolved else None
        out[str(n)] = {"owners": n, "proposals": len(rows), "second_approval_reached": len(second),
            "quorum_before_change_or_snapshot": len(resolved),
            "second_but_no_quorum_before_censor": len(pending_second),
            "second_but_no_quorum_before_censor_ids": [p["id"] for p in pending_second],
            "second_but_no_quorum_censor_reasons": dict(Counter(p["censor_reason"] for p in pending_second)),
            "second_but_no_quorum_ever_observed": sum(q is None or q[0] > snapshot for q in final_quorums),
            "km_first_gap_median_s": g1, "km_second_gap_median_s": g2,
            "km_marginal_gap_ratio": g2 / g1 if g1 and g2 is not None else None,
            "km_g2_population": "conditional on observed second approval before censoring",
            "completed_all_types_first_gap_median_s": complete_g1,
            "completed_all_types_second_gap_median_s": complete_g2,
            "completed_freezes_n": len(frozen),
            "completed_freeze_first_gap_median_s": float(np.median([p["g1"] for p in frozen])) if frozen else None,
            "completed_freeze_second_gap_median_s": float(np.median([p["gk"] for p in frozen])) if frozen else None,
            "exponential_reference_ratio": (n - 1) / (n - 2)}
    return out


TABLE_COLUMNS = [
    "design", "chain", "period", "start_utc", "end_utc_exclusive", "training_n", "heldout_n",
    "initial_split_overlap", "blocks_7d", "blocks_28d", "b0_minus_q4",
    "ci7_low", "ci7_high", "ci7_contains_zero", "ci7_supported",
    "ci28_low", "ci28_high", "ci28_contains_zero", "ci28_supported",
    "t7_low", "t7_high", "t7_contains_zero",
    "density_b0_minus_q4", "density_ci7_low", "density_ci7_high", "density_ci7_contains_zero",
    "density_ci28_low", "density_ci28_high", "density_ci28_contains_zero",
    "b0_density_boundary", "b0_interval_boundary", "q4_density_boundary", "q4_interval_boundary",
    "q4_density_boundary_legacy", "q4_interval_boundary_legacy",
    "observed_1h", "b0_predicted_1h", "q4_predicted_1h",
    "observed_24h", "b0_predicted_24h", "q4_predicted_24h",
    "heldout_km_median_s", "training_km_median_s",
    "order_native_density", "order_target_refit_density", "order_target_refit_interval",
    "t28_low", "t28_high", "t28_contains_zero", "coverage_7d", "coverage_28d", "freeze_n", "freeze_share"]
RANKINGS = {"native_density": "native objective, density score (1 s floor)",
            "target_refit_density": "target-matched fit, density score (1 s floor)",
            "target_refit_interval": "target-matched fit, block-interval score"}


def order_text(rank):
    text = rank["order"][0]
    for name, tied in zip(rank["order"][1:], rank["tied_with_next"]):
        text += ("=" if tied else ">") + name
    return text


def table_row(design, chain, period, block, folds):
    """One CSV row; `block` is a fold or a pooled summary over `folds`."""
    fold = block if "fit_diagnostics" in block else None
    interval = block["interval_target_refit"]
    density = block["density_target_refit" if fold else "density"]
    calibration = block["deadline_calibration"]

    def boundary(model, fit, key="boundary_parameter_indices"):
        fits = [f["fit_diagnostics"][model][fit] for f in ([fold] if fold else folds)]
        if not fits[0]["bounded"]:
            return "unbounded"
        if fold:
            return ";".join(map(str, fits[0][key])) or "none"
        return f"{sum(bool(d[key]) for d in fits)}/{len(fits)} periods"

    row = {"design": design, "chain": chain, "period": period,
           "start_utc": (fold or folds[0])["start_utc"],
           "end_utc_exclusive": (fold or folds[-1])["end_utc_exclusive"],
           "training_n": fold["training_n"] if fold else None,
           "heldout_n": interval["7"]["n"],
           "initial_split_overlap": fold["design_overlap"]["status"] if fold else None,
           "blocks_7d": interval["7"]["active_calendar_blocks"],
           "blocks_28d": interval["28"]["active_calendar_blocks"],
           "b0_minus_q4": interval["7"]["b0_minus_q4"],
           "t7_low": (interval["7"]["jackknife_t_interval_95"] or [None, None])[0],
           "t7_high": (interval["7"]["jackknife_t_interval_95"] or [None, None])[1],
           "t7_contains_zero": interval["7"]["jackknife_t_contains_zero"],
           "density_b0_minus_q4": density["7"]["b0_minus_q4"],
           "heldout_km_median_s": block["delay"]["heldout"]["km_median_s"],
           "training_km_median_s": fold["delay"]["training"]["km_median_s"] if fold else None}
    for prefix, summary, support in (("ci7", interval["7"], True), ("ci28", interval["28"], True),
                                     ("density_ci7", density["7"], False),
                                     ("density_ci28", density["28"], False)):
        row[f"{prefix}_low"], row[f"{prefix}_high"] = summary["percentile_interval_95"]
        row[f"{prefix}_contains_zero"] = summary["percentile_interval_contains_zero"]
        if support:
            row[f"{prefix}_supported"] = summary["percentile_interval_supported"]
    for model in ("b0", "q4"):
        for fit in ("density", "interval"):
            row[f"{model}_{fit}_boundary"] = boundary(model, fit)
    for fit in ("density", "interval"):
        row[f"q4_{fit}_boundary_legacy"] = boundary(
            "q4", fit, "boundary_parameter_indices_legacy_tolerance")
    for horizon, label in (("3600", "1h"), ("86400", "24h")):
        row[f"observed_{label}"] = calibration[horizon]["observed_completion_km"]
        for model in ("b0", "q4"):
            row[f"{model}_predicted_{label}"] = \
                calibration[horizon]["models"][model]["mean_predicted_completion"]
    for design_name in RANKINGS:
        row[f"order_{design_name}"] = order_text(block["six_model"][design_name])
    for days in BLOCK_DAYS:
        row[f"coverage_{days}d"] = interval[str(days)]["percentile_reference_coverage"]
    row["t28_low"], row["t28_high"] = interval["28"]["jackknife_t_interval_95"] or [None, None]
    row["t28_contains_zero"] = interval["28"]["jackknife_t_contains_zero"]
    row["freeze_n"] = sum(f["population"]["freeze_n"] for f in ([fold] if fold else folds))
    row["freeze_share"] = row["freeze_n"] / row["heldout_n"]
    return row


def table_rows(output):
    rows = []
    for chain, results in output["chains"].items():
        rolling, rollback = results["rolling"], results["rollback"]
        groups = [("primary", rolling["folds"], [("pooled", rolling["pooled"], rolling["folds"])]),
                  ("rollback", rollback["folds"], [
                      ("pooled_all", rollback["pooled_all"], rollback["folds"]),
                      ("pooled_before_initial_training_year",
                       rollback["pooled_before_initial_training_year"],
                       [f for f in rollback["folds"]
                        if f["design_overlap"]["status"] == "before_initial_training_year"])])]
        for design, folds, pooled in groups:
            rows += [table_row(design, chain, str(i + 1), fold, folds) for i, fold in enumerate(folds)]
            rows += [table_row(design, chain, label, block, members)
                     for label, block, members in pooled if block is not None]
    return rows


def all_fits(output):
    for chain, results in output["chains"].items():
        for resolution in results["primary"]["resolutions"]:
            fit = "density" if resolution["bin_width_s"] is None else f"{resolution['bin_width_s']}s_interval"
            for model, diagnostics in resolution["fit_diagnostics"].items():
                yield chain, "single_split", results["primary"]["split_utc"], model, fit, diagnostics
        for design in ("rolling", "rollback"):
            for fold in results[design]["folds"]:
                for model, fits in fold["fit_diagnostics"].items():
                    for fit, diagnostics in fits.items():
                        yield chain, design, fold["start_utc"], model, fit, diagnostics


def boundary_record(output):
    """Flag counts across tolerances and every fit whose flags moved with the new tolerance."""
    bounded = [row for row in all_fits(output) if row[-1]["bounded"]]
    ladder = (1e-6, LEGACY_BOUNDARY_LOG_TOL, 1e-4, BOUNDARY_LOG_TOL, 1e-2, 1e-1, 1.0)

    def count(rows, tolerance):
        return sum(d < tolerance for row in rows for d in row[-1]["log_distance_to_nearest_bound"])

    headline = [row for row in bounded if row[1] == "rolling" and row[3] == "q4"]
    clamp = [abs(row[-1]["boundary_clamp_training_score_change"]) for row in bounded
             if row[-1]["boundary_clamp_training_score_change"] is not None]
    near = sorted(d for row in headline for d in row[-1]["log_distance_to_nearest_bound"] if d < 1.0)
    return {
        "tolerance_log_units": BOUNDARY_LOG_TOL, "legacy_tolerance_log_units": LEGACY_BOUNDARY_LOG_TOL,
        "rule": "A fitted log-parameter closer than the tolerance to either end of its optimiser box "
            "is flagged; 1e-3 is 0.1% of the bound in natural units. L-BFGS-B stops on the projected "
            "gradient and relative objective change, not on distance to an active bound, so a "
            "parameter the likelihood pushes onto the bound can stop a few 1e-5 log units short. "
            "The previous 1e-5 tolerance therefore depended on termination noise. The ladder shows "
            "how many parameters each tolerance flags; the clamp field shows the largest training "
            "score change when flagged parameters are set exactly on their bounds. B0 is fitted "
            "without a box and cannot be flagged.",
        "flagged_parameters_by_tolerance": {
            "primary_q4_fits": {repr(t): count(headline, t) for t in ladder},
            "all_bounded_fits": {repr(t): count(bounded, t) for t in ladder}},
        "primary_q4_log_distances_below_one": near,
        "max_abs_training_score_change_when_flagged_clamped": max(clamp, default=None),
        "fits_whose_flags_changed": [
            {"chain": chain, "design": design, "start_utc": start, "model": model, "fit": fit,
             "legacy_indices": d["boundary_parameter_indices_legacy_tolerance"],
             "indices": d["boundary_parameter_indices"]}
            for chain, design, start, model, fit, d in bounded
            if d["boundary_parameter_indices"] != d["boundary_parameter_indices_legacy_tolerance"]],
        "primary_fits_with_boundary_parameters": {
            chain: {model: {fit: sum(bool(d["boundary_parameter_indices"])
                                     for c, design, _s, m, f, d in bounded
                                     if (c, design, m, f) == (chain, "rolling", model, fit))
                            for fit in ("density", "interval")} for model in MODELS[1:]}
            for chain in output["chains"]},
        "primary_fits_with_legacy_boundary_parameters": {
            chain: {model: {fit: sum(bool(d["boundary_parameter_indices_legacy_tolerance"])
                                     for c, design, _s, m, f, d in bounded
                                     if (c, design, m, f) == (chain, "rolling", model, fit))
                            for fit in ("density", "interval")} for model in MODELS[1:]}
            for chain in output["chains"]}}


def fitting_record(output):
    """How each model is fitted to the scored target, with what actually happened in this run."""
    fits = list(all_fits(output))
    periods = [f for results in output["chains"].values() for design in ("rolling", "rollback")
               for f in results[design]["folds"]]
    models = {}
    for model in MODELS:
        own = [row[-1] for row in fits if row[3] == model]
        models[model] = {
            "box_constrained": all(d["bounded"] for d in own),
            "starting_points": STARTS[model],
            "fits": len(own),
            "optimizers_used": dict(Counter(d["optimizer"] for d in own)),
            "starts_run": sum(len(d["starts"]) for d in own),
            "starts_not_converged": sum(not s["converged"] for d in own for s in d["starts"]),
            "fits_with_boundary_parameters": sum(bool(d["boundary_parameter_indices"]) for d in own)}
    return {
        "description": "B0 is an unconstrained maximum-likelihood fit; Q1 to Q5 are maximum-likelihood "
            "fits of the scored target inside a finite numerical box, each run from one to three "
            "deterministic starting points, keeping the best start the optimiser reports as converged; "
            "an estimate on the box is flagged, not treated as an interior optimum.",
        "box": [{"model": model, "parameter": parameter, "box_constrained": box is not None,
                 "lower": box[0] if box else None, "upper": box[1] if box else None, "units": units,
                 "optimised_on_log_scale": box is not None or "log sigma" in parameter}
                for model, parameter, box, units in BOXES],
        "optimizer_rule": "Fits with at most two free parameters use Nelder-Mead (inside the box for "
            "Q1 to Q5); larger fits use L-BFGS-B with numerical gradients inside the box.",
        "optimizer_options": {"Nelder-Mead": NELDER_MEAD, "L-BFGS-B": LBFGSB},
        "selection": "Among the starts whose optimiser reports success, the one with the highest "
            "training score is kept; convergence of every start is recorded per fit under `starts`.",
        "failure_handling": "If no start converges the fit fails. A failed B0 or Q4 fit removes the "
            "period (a primary period stops the run; a roll-back period is listed under failed_fits). "
            "A failed Q1, Q2, Q3 or Q5 fit removes that model from the period's rankings "
            "(target_fit_failures). A native Q4 fit that leaves the floating-point range is removed "
            "from the native ranking (native_fit_failures).",
        "models": models,
        "realised": {
            "periods_fitted": len(periods),
            "periods_lost_to_b0_or_q4_failure": sum(
                len(results["rollback"]["failed_fits"]) for results in output["chains"].values()),
            "target_fit_failures": sum(len(f["six_model"]["target_fit_failures"]) for f in periods),
            "native_fit_failures": sum(len(f["six_model"]["native_fit_failures"]) for f in periods)}}


def interval_support_record(rows):
    """Which block length the per-period table can lead with, from the block counts themselves."""
    periods = [r for r in rows if r["design"] == "primary" and r["period"] != "pooled"]
    blocks = {days: [r[f"blocks_{days}d"] for r in periods] for days in BLOCK_DAYS}
    supported = [days for days in BLOCK_DAYS if min(blocks[days]) >= MIN_BLOCKS]
    return {
        "rule": "A 95% percentile interval is marked supported only when its normal-reference "
            "coverage is at least min_reference_coverage. For B equal-sized normal blocks the "
            "percentile bootstrap has half-width z*s*sqrt((B-1)/B)/sqrt(B) while the exact pivot is "
            "Student t with B-1 degrees of freedom, so coverage is P(|t_(B-1)| <= z*sqrt((B-1)/B)).",
        "min_reference_coverage": MIN_REFERENCE_COVERAGE, "min_blocks": MIN_BLOCKS,
        "primary_period_blocks": {str(days): {"min": min(v), "max": max(v)} for days, v in blocks.items()},
        "reference_coverage_by_blocks": {str(b): percentile_reference_coverage(b) for b in sorted(
            {r[f"blocks_{days}d"] for r in rows for days in BLOCK_DAYS})},
        "lead_block_days": max(supported) if supported else None,
        "lead_reason": "Lead with the longest block length whose interval is supported in every "
            "primary period. Longer blocks absorb more serial dependence, but a 90-day cohort "
            "holds too few 28-day blocks for a percentile interval; the 28-day interval stays "
            "meaningful for pooled rows only. Even supported per-period intervals are mildly "
            "anti-conservative (see reference_coverage_by_blocks); the delete-one-block t interval "
            "is the small-sample check, and adjacent_block_dependence reports what weekly blocks ignore."}


def write_table(rows, path):
    with open(path, "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TABLE_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: "" if value is None else str(value).lower()
                             if isinstance(value, bool) else repr(value)
                             if isinstance(value, float) else value for key, value in row.items()})


def finalise(output):
    """Derived records and the CSV/Markdown views; a pure function of the fitted results."""
    rows = table_rows(output)
    output["per_period_table"] = {"columns": TABLE_COLUMNS, "rows": rows}
    output["interval_support"] = interval_support_record(rows)
    output["boundary_rule"] = boundary_record(output)
    output["fitting"] = fitting_record(output)
    output["model_specification"] = model_specification()
    text = json.dumps(output, indent=2, sort_keys=True, allow_nan=False) + "\n"
    Path("results/timing_robustness.json").write_text(text)
    write_table(rows, "results/timing_robustness_periods.csv")
    # Render from the serialised form so the report is reproducible from the JSON file alone.
    Path("results/timing_robustness.md").write_text(render_report(json.loads(text)))


WALLETS = {"eth": "Ethereum", "tron": "Tron"}


def nats(x):
    return "n/a" if x is None else f"{x:+.4f}"


def span(pair):
    return "n/a" if pair is None else f"[{pair[0]:+.4f}, {pair[1]:+.4f}]"


def percent(x):
    return "n/a" if x is None else f"{100 * x:.1f}"


def minutes(x):
    return "n/a" if x is None else f"{x / 60:.1f}"


def listing(items):
    return ", ".join(map(str, items)) if items else "none"


def markdown_table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows])


def zero_verdict(seven, twenty_eight):
    inside = [f"{days}-day" for days, s in (("7", seven), ("28", twenty_eight))
              if s["percentile_interval_contains_zero"]]
    if not inside:
        return "both block intervals exclude zero"
    if len(inside) == 2:
        return "both block intervals include zero, so the difference is not distinguishable from zero"
    return f"the {inside[0]} block interval includes zero and the other excludes it"


def difference_text(cell):
    return (f"{nats(cell['7']['mean_difference'])} nats per proposal, 7-day-block interval "
            f"{span(cell['7']['percentile_interval_95'])}, 28-day-block interval "
            f"{span(cell['28']['percentile_interval_95'])}")


def excludes_zero(cell):
    return not any(cell[days]["percentile_interval_contains_zero"] for days in ("7", "28"))


def range_text(cell):
    return ("resampling sensitivity ranges without demonstrated coverage: independent 7-day blocks "
            f"{span(cell['7']['percentile_interval_95'])}, independent 28-day blocks "
            f"{span(cell['28']['percentile_interval_95'])}")


def both_lengths(cell):
    """Zero status at each block length, spelled out from the fields."""
    return " and ".join(
        f"the {days}-day-block interval "
        f"{'includes' if cell[days]['percentile_interval_contains_zero'] else 'excludes'} zero"
        for days in map(str, BLOCK_DAYS))


def call_type_statements(results):
    """What the submission-time call-type evaluation shows for one wallet, and what it does not."""
    everything = results["call_type"]["all_proposals"]
    freeze = results["call_type"]["by_group"]["freeze"]["primary_pooled"]
    pooled = everything["primary_pooled"]["interval"]
    over_b0, over_q4 = pooled["b0_minus_b0_type"], pooled["b0_type_minus_q4"]
    periods = [p["scores"]["interval"] for p in everything["primary_periods"]]
    helps = over_b0["7"]["mean_difference"] < 0
    ahead = "B0-type" if over_q4["7"]["mean_difference"] > 0 else "Q4"
    order = results["call_type"]["seven_model_order_primary_pooled"]["interval"]
    shown, limits = [], []
    if freeze is not None:
        cell = freeze["interval"]["b0_minus_q4"]
        same = (cell["7"]["mean_difference"] < 0) == (pooled["b0_minus_q4"]["7"]["mean_difference"] < 0)
        shown.append(
            f"Typed at submission: on the {freeze['n']:,} held-out proposals submitted as addBlackList "
            f"on USDT ({freeze['n'] - freeze['completed_n']:,} of them censored before quorum), pooled "
            f"B0 minus Q4 = {difference_text(cell)}: {'the same sign as' if same else 'the opposite sign to'} "
            f"the all-proposal result, and {zero_verdict(cell['7'], cell['28'])}.")
        if not excludes_zero(cell):
            limits.append("That either of B0 and Q4 forecasts freeze proposals better: on the proposals "
                          "typed as freezes at submission a pooled interval includes zero.")
    shown.append(
        f"B0-type, the lognormal baseline fitted separately for each call group known at submission, "
        f"has {'a higher' if helps else 'no higher a'} pooled score than B0: B0 minus B0-type = "
        f"{difference_text(over_b0)}; {zero_verdict(over_b0['7'], over_b0['28'])}. It is ahead of B0 "
        f"on the point estimate in {sum(p['b0_minus_b0_type']['7']['mean_difference'] < 0 for p in periods)} "
        f"of {len(periods)} periods.")
    shown.append(
        f"Against Q4, {ahead} has the higher pooled score: B0-type minus Q4 = {difference_text(over_q4)}; "
        f"{zero_verdict(over_q4['7'], over_q4['28'])}. B0-type is ahead of Q4 on the point estimate in "
        f"{sum(p['b0_type_minus_q4']['7']['mean_difference'] > 0 for p in periods)} of {len(periods)} "
        f"periods and ranks {order['b0_type_rank']} of {len(order['order'])} models on the pooled "
        "interval score.")
    early = everything["rollback_before_initial_training_year"]
    if early is not None:
        past = early["interval"]
        shown.append(
            f"In the {early['periods']} roll-back periods before the initial training year "
            f"({early['n']:,} proposals), the observed pooled differences are B0 minus B0-type = "
            f"{nats(past['b0_minus_b0_type']['7']['mean_difference'])} "
            f"({range_text(past['b0_minus_b0_type'])}) and B0-type minus Q4 = "
            f"{nats(past['b0_type_minus_q4']['7']['mean_difference'])} "
            f"({range_text(past['b0_type_minus_q4'])}). No advantage is established there.")
    if not helps:
        limits.append("That stratifying the baseline by call type improves it: B0-type does not score "
                      "higher than B0 over the primary periods.")
    elif not excludes_zero(over_b0):
        limits.append("That stratifying the baseline by call type improves it beyond the point "
                      "estimate: a pooled interval of B0 minus B0-type includes zero.")
    if ahead == "B0-type" or not excludes_zero(over_q4):
        limits.append(
            "That Q4 forecasts better than a baseline that only knows the call type at submission: "
            + ("B0-type has the higher pooled score" if ahead == "B0-type"
               else "Q4 has the higher pooled score but an interval includes zero")
            + f"; for B0-type minus Q4 {both_lengths(over_q4)}.")
    verdict = (f"against the baseline stratified by call type at submission, {ahead} has the higher "
               f"pooled score; for B0-type minus Q4 {both_lengths(over_q4)}")
    return verdict, shown, limits


def wallet_statements(results):
    """Sentences the counts in `evidence` support, and the ones they do not."""
    ev = results["evidence"]["primary"]
    early = results["evidence"]["rollback_before_initial_training_year"]
    pooled, k = ev["pooled"], ev["periods"]
    difference = pooled["7"]["b0_minus_q4"]
    lead, trail = ("q4", "b0") if difference < 0 else ("b0", "q4")
    ahead, behind = ev[f"{lead}_ahead_point"], ev[f"{trail}_ahead_point"]
    clear = ev[f"{lead}_ahead_7d_percentile_excludes_zero"]
    against = ev[f"{trail}_ahead_7d_percentile_excludes_zero"]
    open_periods = k - len(clear) - len(against)
    supported = [
        f"Pooled over the {k} primary periods ({pooled['7']['n']:,} proposals), {lead.upper()} has the "
        f"higher mean interval log score: B0 minus Q4 = {nats(difference)} nats per proposal, 7-day-block "
        f"interval {span(pooled['7']['percentile_interval_95'])}, 28-day-block interval "
        f"{span(pooled['28']['percentile_interval_95'])}; {zero_verdict(pooled['7'], pooled['28'])}.",
        f"By period, {lead.upper()} is ahead on the point estimate in {len(ahead)} of {k} "
        f"(periods: {listing(ahead)}) and {trail.upper()} in {len(behind)} (periods: {listing(behind)}). "
        f"The 7-day-block interval excludes zero in favour of {lead.upper()} in {len(clear)} "
        f"(periods: {listing(clear)}), in favour of {trail.upper()} in {len(against)} "
        f"(periods: {listing(against)}), and includes zero in {open_periods}. The delete-one-block "
        f"t interval excludes zero in favour of {lead.upper()} in "
        f"{len(ev[f'{lead}_ahead_7d_jackknife_t_excludes_zero'])} and of {trail.upper()} in "
        f"{len(ev[f'{trail}_ahead_7d_jackknife_t_excludes_zero'])}."]
    same_sign = None
    if early["periods"]:
        past = early["pooled"]
        same_sign = (past["7"]["b0_minus_q4"] < 0) == (difference < 0)
        moving = results["rollback"]["moving_block_ranges"]["pooled_before_initial_training_year"]["b0_minus_q4"]
        supported.append(
            f"In the {early['periods']} rule-admitted roll-back periods that precede the initial split's "
            f"training year ({past['7']['n']:,} proposals, never scored as held-out forecasts but "
            f"inside the all-history sensitivity fit), {'Q4' if past['7']['b0_minus_q4'] < 0 else 'B0'} "
            f"had the higher observed pooled score: B0 minus Q4 = {nats(past['7']['b0_minus_q4'])}, "
            f"{'the same sign as' if same_sign else 'the opposite sign to'} the primary periods "
            f"({range_text(past)}, runs of adjacent 7-day blocks {span(moving['range_95'])}). Q4 had "
            f"the higher observed score in {len(early['q4_ahead_point'])} of {early['periods']} periods "
            f"and the median period difference is {nats(early['median_period_b0_minus_q4'])}. "
            "No advantage is established there.")
    rank = results["rolling"]["pooled"]["six_model"]["target_refit_interval"]
    means = [rank["models"][name]["mean_log_score"] for name in rank["order"]]
    supported.append(
        f"With all six models fitted to the interval target, the pooled order is "
        f"{order_text(rank).upper()}. The first two are {means[0] - means[1]:.4f} nats apart and the "
        f"third is a further {means[1] - means[2]:.4f} nats behind; "
        f"{rank['order'][0].upper()} ranks first in "
        f"{ev['six_model_ranks']['target_refit_interval'][rank['order'][0]].count(1)} of {k} periods.")
    frozen = results["freeze_only"]["pooled"]["freeze"]
    if frozen is not None:
        subset = frozen["interval_target_refit"]
        supported.append(
            f"Scored on the {frozen['n']:,} held-out proposals that executed a freeze, without "
            f"refitting, pooled B0 minus Q4 = {nats(subset['7']['b0_minus_q4'])}, 7-day-block interval "
            f"{span(subset['7']['percentile_interval_95'])}, 28-day-block interval "
            f"{span(subset['28']['percentile_interval_95'])}: "
            f"{'the same sign as' if (subset['7']['b0_minus_q4'] < 0) == (difference < 0) else 'the opposite sign to'}"
            f" the all-proposal result, and {zero_verdict(subset['7'], subset['28'])}.")
    typed_verdict, typed_shown, typed_limits = call_type_statements(results)
    supported += typed_shown
    unsupported = []
    if len(ahead) < k:
        unsupported.append(f"Any consistent ordering across the primary periods: the point estimates "
                           f"split {len(ahead)} to {len(behind)}.")
    elif open_periods or against:
        unsupported.append(
            f"\"{lead.upper()} leads in all {k} periods\" as more than a statement about point "
            f"estimates: {len(clear)} of {k} period intervals exclude zero in its favour.")
    if any(pooled[days]["percentile_interval_contains_zero"] for days in ("7", "28")):
        unsupported.append("That either model forecasts this wallet better over the primary periods: "
                           "a pooled interval includes zero.")
    if early["periods"]:
        unsupported.append("That the primary-period ordering extends to the wallet's earlier history: "
                           + ("in the roll-back the observed pooled difference has the opposite sign."
                              if not same_sign else
                              "in the roll-back the observed pooled difference has the same sign, but "
                              "its ranges have no demonstrated coverage."))
    unsupported += typed_limits
    calibration = results["rolling"]["pooled"]["deadline_calibration"]
    gaps = "; ".join(
        f"within {label}, {percent(c['observed_completion_km'])}% observed against "
        f"{percent(c['models']['b0']['mean_predicted_completion'])}% (B0) and "
        f"{percent(c['models']['q4']['mean_predicted_completion'])}% (Q4) predicted"
        for label, c in (("1 h", calibration["3600"]), ("24 h", calibration["86400"])))
    design = results["design_selection"]
    unsupported += [
        f"Operational usefulness of either model: {gaps}.",
        f"A confirmatory or general result: {design['primary_heldout_n_in_initial_heldout']:,} of "
        f"{design['primary_heldout_n']:,} primary held-out proposals lie inside the initial split's "
        "held-out window, the intervals condition on the fitted forecasts, and both wallets belong "
        "to one issuer."]
    pooled_clear = not any(pooled[days]["percentile_interval_contains_zero"] for days in ("7", "28"))
    line = (f"{lead.upper()} leads only as pooled point-and-interval evidence over the primary periods"
            if pooled_clear and (open_periods or against) else
            f"{lead.upper()} leads in the pooled result and in every period-level interval" if pooled_clear
            else "Neither model leads: a pooled interval includes zero")
    if pooled_clear and (open_periods or against):
        line += f"; {open_periods + len(against)} of {k} period-level 7-day intervals do not exclude zero in its favour"
    if early["periods"]:
        past_lead = "Q4" if early["pooled"]["7"]["b0_minus_q4"] < 0 else "B0"
        line += (f"; in the earlier-history roll-back {past_lead} had the higher observed pooled score, "
                 "which establishes no advantage")
    return f"{line}; {typed_verdict}.", supported, unsupported


def period_label(row):
    return row["period"] if row["period"].isdigit() else row["period"].replace("_", " ")


def triple(calibration, horizon):
    c = calibration[horizon]
    return "/".join(percent(v) for v in (c["observed_completion_km"],
                                         c["models"]["b0"]["mean_predicted_completion"],
                                         c["models"]["q4"]["mean_predicted_completion"]))


def call_mix(by_call_type):
    return "; ".join(f"{kind.replace('_', ' ')} {c['n']:,} ({percent(c['share'])}%)"
                     for kind, c in sorted(by_call_type.items(), key=lambda item: (-item[1]["n"], item[0])))


def call_type_report(output, heading):
    """Report section for the submission-time call-type design: data, rules, (a), (b)."""
    chains, design = output["chains"], output["call_type_design"]

    def quad(cell, horizon):
        c = cell["deadline_calibration"][horizon]
        return "/".join(percent(v) for v in (
            c["observed_completion_km"], *(c["models"][name]["mean_predicted_completion"] for name in TYPED)))

    def sets(block):
        return ([(p["start_utc"], p["scores"]) for p in block["primary_periods"]]
                + [("primary pooled", block["primary_pooled"]), ("roll-back, all", block["rollback_all"]),
                   ("roll-back, before initial training year", block["rollback_before_initial_training_year"])])

    def interval(cell):
        return span(cell["percentile_interval_95"]) + ("" if cell["percentile_interval_supported"] else " †")

    def pair(cell):
        return [nats(cell["7"]["mean_difference"]), interval(cell["7"]), interval(cell["28"]),
                span(cell["7"]["jackknife_t_interval_95"])]

    def fits(folds):
        rows = [f["call_type"]["group_fits"] for f in folds]
        return [f"{sum(r[g]['own_fit'] for r in rows)}/{sum(r[g]['fit_failure'] is not None for r in rows)}"
                for g in GROUPS]

    checks = {chain: results["call_type"]["validation"] for chain, results in chains.items()}
    return [
        "", heading("Call type at submission: freeze proposals and a type-stratified baseline"), "",
        design["source"] + " Fetch coverage per request is in `data/submission_calls_fetch_status.json`.", "",
        markdown_table(
            ["Wallet", "Proposals", "Without a row", "Executed", "Type agrees with execution event",
             "Type disagrees", "Executed freezes", "Target equals blacklisted address", "Target differs",
             "Not executed (" + "/".join(GROUPS) + ")"],
            [[WALLETS[chain], f"{v['proposals']:,}", v["proposals_without_a_row"],
              f"{v['executed_proposals_compared']:,}", f"{v['type_agreements']:,}",
              len(v["type_disagreements"]), f"{v['paired_freezes']:,}", f"{v['target_agreements']:,}",
              len(v["target_disagreements"]),
              "/".join(str(v["not_executed_by_group"].get(g, 0)) for g in GROUPS)]
             for chain, v in checks.items()]),
        "", "Rules, written to `call_type_design` before any forecast was scored by submission-time "
        "call type:", "",
        *(f"- {name}: {design['groups'][name]}" for name in GROUPS),
        *(f"- {design[key]}" for key in ("population", "subset_scoring", "b0_type", "pooling",
                                         "intervals", "headline", "fixed")),
        "", "(a) B0 minus Q4 by call group at submission, interval target, existing fits. A negative "
        "value means Q4 scored higher. † marks a percentile interval the existing block-count rule does "
        "not support. Roll-back rows carry resampling sensitivity ranges without demonstrated coverage. "
        "Calibration columns are observed/B0/B0-type/Q4 in percent.", "",
        markdown_table(
            ["Wallet", "Group", "Set", "n", "Completed", "B0-Q4", "95% 7-day blocks", "95% 28-day blocks",
             "95% t (7-day)", "1 h %", "24 h %"],
            [[WALLETS[chain], group, label, f"{cell['n']:,}", f"{cell['completed_n']:,}",
              *pair(cell["interval"]["b0_minus_q4"]), quad(cell, "3600"), quad(cell, "86400")]
             for chain, results in chains.items() for group in GROUPS
             for label, cell in sets(results["call_type"]["by_group"][group]) if cell is not None]),
        "", "(b) B0-type against B0 and against Q4 on all held-out proposals, interval target. "
        "B0 minus B0-type is negative when B0-type scores better; B0-type minus Q4 is negative when "
        "Q4 scores better. Roll-back rows carry resampling sensitivity ranges without demonstrated "
        "coverage.", "",
        markdown_table(
            ["Wallet", "Set", "n", "B0-B0type", "95% 7-day blocks", "95% 28-day blocks", "95% t (7-day)",
             "B0type-Q4", "95% 7-day blocks", "95% 28-day blocks", "95% t (7-day)"],
            [[WALLETS[chain], label, f"{cell['n']:,}", *pair(cell["interval"]["b0_minus_b0_type"]),
              *pair(cell["interval"]["b0_type_minus_q4"])]
             for chain, results in chains.items()
             for label, cell in sets(results["call_type"]["all_proposals"]) if cell is not None]),
        "", "B0-type within each group, pooled primary periods, with the density-target version of "
        "the all-proposal comparison as the secondary result.", "",
        markdown_table(
            ["Wallet", "Subset", "Target", "n", "B0-B0type", "95% 7-day blocks", "B0type-Q4",
             "95% 7-day blocks", "1 h %", "24 h %"],
            [[WALLETS[chain], label, target, f"{cell['n']:,}",
              nats(cell[target]["b0_minus_b0_type"]["7"]["mean_difference"]),
              interval(cell[target]["b0_minus_b0_type"]["7"]),
              nats(cell[target]["b0_type_minus_q4"]["7"]["mean_difference"]),
              interval(cell[target]["b0_type_minus_q4"]["7"]), quad(cell, "3600"), quad(cell, "86400")]
             for chain, results in chains.items()
             for label, cell, target in
             [("all proposals", results["call_type"]["all_proposals"]["primary_pooled"], "interval"),
              ("all proposals", results["call_type"]["all_proposals"]["primary_pooled"], "density")]
             + [(group, results["call_type"]["by_group"][group]["primary_pooled"], "interval")
                for group in GROUPS] if cell is not None]),
        "", "Group fits behind B0-type: periods with an own fit / periods where the group fit failed, "
        f"per group; the rest had fewer than {design['min_training_proposals_per_group']} training "
        "proposals and used the pooled B0 fit.", "",
        markdown_table(
            ["Wallet", "Periods", "n periods", *GROUPS, "Seven-model order (pooled primary, interval)"],
            [[WALLETS[chain], label, len(folds), *fits(folds),
              order_text(results["call_type"]["seven_model_order_primary_pooled"]["interval"])
              .upper().replace("_", "-")
              if label == "primary" else ""]
             for chain, results in chains.items()
             for label, folds in (("primary", results["rolling"]["folds"]),
                                  ("roll-back", results["rollback"]["folds"]))]),
        "", "What this shows.", "",
        *(f"- {WALLETS[chain]}: {sentence}" for chain, results in chains.items()
          for sentence in call_type_statements(results)[1])]


def reconciliation_report(chains, heading):
    """Token events against executed wallet proposals, and where the surplus events come from."""
    blocks = {chain: results["token_event_reconciliation"] for chain, results in chains.items()}
    lines = ["", heading("Token events against executed wallet proposals"), "",
             "Each token event file is set against the wallet proposals that executed and whose call, "
             "decoded at submission, is that action on the token. An event is inside the wallet when "
             "its transaction is a wallet execution; the sender and entry point of every other event "
             "transaction are in `data/token_events_outside_wallet.csv`.", "",
             markdown_table(
                 ["Wallet", "Action", "Events", "Executed proposals", "Events in a wallet execution",
                  "Executed proposals without an event", "Most events in one execution", "Duplicate rows",
                  "Events outside the wallet", "Event blocks"],
                 [[WALLETS[chain], action, f"{a['events']:,}", f"{a['executed_proposals_typed_at_submission']:,}",
                   f"{a['events_in_a_wallet_execution_transaction']:,}", a["executed_proposals_without_an_event"],
                   a["most_events_in_one_wallet_execution_transaction"], a["duplicate_event_rows"],
                   a["events_outside_a_wallet_execution"], f"{a['first_event_block']:,} to {a['last_event_block']:,}"]
                  for chain, block in blocks.items() for action, a in block["actions"].items()]), ""]
    causes = [(chain, action, c) for chain, block in blocks.items()
              for action, a in block["actions"].items() for c in a["outside_by_cause"]]
    if causes:
        lines += [markdown_table(
            ["Wallet", "Action", "Cause", "Sender", "Sender ever a wallet owner", "Events",
             "Before the wallet's first submission", "Blocks", "From (UTC)", "To (UTC)"],
            [[WALLETS[chain], action, f"{c['cause']} ({c['entry_function']})", f"`{c['sender']}`",
              "yes" if c["sender_ever_a_wallet_owner"] else "no", c["events"],
              c["events_before_the_wallets_first_submission"],
              f"{c['first_block']:,} to {c['last_block']:,}", c["first_utc"], c["last_utc"]]
             for chain, action, c in causes]), ""]
    for chain, block in blocks.items():
        for move in block["ownership_transfers_in_that_window"]:
            lines += [f"{WALLETS[chain]}: the last token event outside the wallet is at "
                      f"{block['last_token_event_outside_the_wallet_utc']}. At {move['utc']} (block "
                      f"{move['block']:,}) the same sender `{move['sender']}` called transferOwnership on "
                      f"the token with new owner `{move['new_owner']}`, which "
                      f"{'is' if move['new_owner_is_the_wallet'] else 'is not'} the wallet; the wallet's "
                      f"first executed call on the token is at "
                      f"{block['wallet_first_execution_on_the_token_utc']}.", ""]
    return lines[:-1]


COMPARISON_LABELS = {"b0_minus_q4": "B0-Q4", "b0_type_minus_q4": "B0type-Q4", "b0_minus_b0_type": "B0-B0type"}
SET_LABELS = {"primary_pooled": "primary pooled", "rollback_all": "roll-back, all †",
              "rollback_before_initial_training_year": "roll-back, before initial training year †"}


def resolution_report(chains):
    """Interval fits rescored at another bin against refits made at that bin."""
    blocks = {chain: results["resolution_sensitivity"] for chain, results in chains.items()}
    sets = [(chain, name, s) for chain, block in blocks.items() for name, s in block["sets"].items() if s]

    def both(cell):
        return (f"{nats(cell['7']['mean_difference'])} {span(cell['7']['percentile_interval_95'])} / "
                f"{span(cell['28']['percentile_interval_95'])}")

    def zero(pair):
        return "/".join("yes" if pair[k] else "no" for k in ("rescored", "refit"))

    return [
        "", next(iter(blocks.values()))["status"] + " † marks roll-back sets, whose ranges have no "
        "demonstrated coverage. Each cell is the difference with its 7-day and 28-day block intervals.", "",
        markdown_table(
            ["Wallet", "Set", "Fitting bin (s)", "Scoring bin (s)", "Refit at the scoring bin", "Periods", "n",
             *COMPARISON_LABELS.values()],
            [[WALLETS[chain], SET_LABELS[name], r["fitting_bin_width_s"], r["scoring_bin_width_s"],
              "yes" if r["refit"] else "no, rescored", r["periods"], f"{r['n']:,}",
              *(both(r[key]) for key in COMPARISON_LABELS)]
             for chain, name, s in sets for r in s["rows"]]),
        "", "Agreement of the refits with the rescored fits, per comparison. Zero columns read "
        "rescored/refit.", "",
        markdown_table(
            ["Wallet", "Set", "Scoring bin (s)", "Comparison", "Rescored", "Refit", "Same sign",
             "0 in 7-day", "0 in 28-day", "Same zero status"],
            [[WALLETS[chain], SET_LABELS[name], w, COMPARISON_LABELS[key], nats(a["rescored_mean_difference"]),
              nats(a["refit_mean_difference"]), "yes" if a["same_sign"] else "no",
              zero(a["interval_contains_zero"]["7"]), zero(a["interval_contains_zero"]["28"]),
              "yes" if a["same_zero_status"] else "no"]
             for chain, name, s in sets for w, agree in s["agreement"].items() if agree
             for key, a in ((key, agree[key]) for key in COMPARISON_LABELS)]),
        "", "Refit diagnostics. Boundary columns count Q4 fits with a parameter on the box, at the "
        "refit bin and at the block-time bin; no B0 fit has a box.", "",
        markdown_table(
            ["Wallet", "Set", "Bin (s)", "Periods", "Fit failures B0/Q4", "Starts not converged / run",
             "Q4 boundary fits, refit bin", "Q4 boundary fits, block-time bin",
             "B0-type group fits own/failed/pooled fallback"],
            [[WALLETS[chain], SET_LABELS[name], w, f["periods"],
              f"{f['fit_failures']['b0']}/{f['fit_failures']['q4']}",
              f"{f['starts_not_converged']} / {f['starts_run']}", f["fits_with_boundary_parameters"]["q4"],
              f["nominal_bin_fits_with_boundary_parameters"]["q4"],
              "/".join(str(f["b0_type_group_fits"][k]) for k in ("own", "failed", "pooled_fallback"))]
             for chain, name, s in sets for w, f in s["refit_summary"].items()])]


def moving_block_report(chains):
    """The second roll-back range, set beside the independent-block one."""
    first = next(iter(chains.values()))["rollback"]["moving_block_ranges"]
    pairs = (("pooled_all", "rollback_all"),
             ("pooled_before_initial_training_year", "rollback_before_initial_training_year"))
    return [
        "Second sensitivity range for the pooled roll-back differences. " + first["rule"] + " "
        + first["assumptions"], "",
        markdown_table(
            ["Wallet", "Set", "Comparison", "Observed pooled difference", "Independent 7-day blocks", "0 in",
             "Runs of adjacent 7-day blocks", "0 in", "Run length L", "Active blocks"],
            [[WALLETS[chain], SET_LABELS[name].rstrip(" †"), COMPARISON_LABELS[key], nats(m["mean_difference"]),
              span(i["percentile_interval_95"]), "yes" if i["percentile_interval_contains_zero"] else "no",
              span(m["range_95"]), "yes" if m["range_contains_zero"] else "no",
              m["run_length_blocks"], m["active_calendar_blocks"]]
             for chain, results in chains.items() for moving, name in pairs
             if results["rollback"]["moving_block_ranges"][moving]
             for key in COMPARISON_LABELS
             for m in [results["rollback"]["moving_block_ranges"][moving][key]]
             for i in [results["call_type"]["all_proposals"][name]["interval"][key]["7"]]])]


def specification_report(spec, heading):
    """The model specification as report text; the strings are the JSON's, in a fixed order."""
    names = {name: name.upper().replace("_", "-").replace("TYPE", "type") for name in SPEC_MODELS}

    def entry(key, text):
        return f"- **{key.replace('_', ' ').capitalize()}.** {text}"

    lines = [heading("Model specification"), "",
             f"Derived from {spec['derived_from']}; the same strings are under the top-level field "
             "`model_specification`. Mathematics is LaTeX between dollar signs.", "",
             "### Common definitions", ""]
    lines += [entry(key, spec["common"][key]) for key in SPEC_COMMON]
    for name in SPEC_MODELS:
        lines += ["", f"### {names[name]}", ""]
        lines += [entry(field, spec["models"][name][field]) for field in SPEC_FIELDS]
    return lines + [""]


def render_report(output):
    rows = output["per_period_table"]["rows"]
    support, boundary, fitting = output["interval_support"], output["boundary_rule"], output["fitting"]
    lead_days, lead = support["lead_block_days"], str(support["lead_block_days"])
    chains = output["chains"]
    sections = iter(range(1, 100))

    def heading(title):
        return f"## {next(sections)}. {title}"

    def adjacent(block):
        return "; ".join(
            f"{days}-day {d['correlation']:+.2f} ({d['adjacent_pairs']} pairs)"
            if d["correlation"] is not None else f"{days}-day n/a"
            for days in BLOCK_DAYS for d in [block["adjacent_block_dependence"][str(days)]])

    text = [
        "# Rolling forecast evaluation: B0 versus Q4, and all six models",
        "",
        f"Generated by `scripts/timing_robustness.py` (schema {output['schema_version']}, seed "
        f"{output['seed']}) from `results/timing_robustness.json`; the same rows are in "
        "`results/timing_robustness_periods.csv`. Scores are mean log probabilities in nats per "
        "proposal. Differences are B0 minus Q4, so a negative value means Q4 scored higher. This is an "
        "exploratory, retrospective evaluation.",
        "", heading("What the evidence supports"), ""]
    for chain, results in chains.items():
        line, supported, unsupported = wallet_statements(results)
        text += [f"### {WALLETS[chain]}", "", f"In one sentence: {line}", "", "Supported:", ""]
        text += [f"- {s}" for s in supported]
        text += ["", "Not supported:", ""] + [f"- {s}" for s in unsupported] + [""]

    eligibility = chains["eth"]["population"]["eligibility"]
    text += [heading("Forecast population and endpoint; execution-defined call types "
                     "(historical sensitivity analysis)"), "",
             eligibility["rule"], "", chains["eth"]["population"]["call_type_source"], "",
             markdown_table(
                 ["Wallet", "Period", "Held-out n", "Executed freeze n (%)", "Other n (%)",
                  "By executed call type", "Freeze executed in its quorum transaction",
                  "Separate transaction n", "Execution minus quorum, median (max), s"],
                 [[WALLETS[chain], label, f"{p['heldout_n']:,}",
                   f"{p['freeze_n']:,} ({percent(p['freeze_share'])})",
                   f"{p['other_n']:,} ({percent(p['other_share'])})", call_mix(p["by_call_type"]),
                   f"{e['same_transaction_n']:,} of {e['executed_freeze_n']:,} "
                   f"({percent(e['same_transaction_share'])}%)", e["separate_transaction_n"],
                   "n/a" if e["execution_minus_quorum_s"] is None else
                   f"{e['execution_minus_quorum_s']['p50']:,.0f} ({e['execution_minus_quorum_s']['max']:,.0f})"]
                  for chain, results in chains.items()
                  for label, p in [(f["start_utc"], f["population"]) for f in results["rolling"]["folds"]]
                  + [("pooled", results["population"]["primary_pooled"])] for e in [p["freeze_endpoint"]]]),
             "",
             "Quantiles of execution minus quorum for the separate-transaction cases are under "
             "`population.primary_pooled.freeze_endpoint.execution_minus_quorum_s` (p10 to p90, min, max).",
             "", heading("Per-period table (primary design, interval target)"), "",
             markdown_table(
                 ["Wallet", "Period", "Start", "n", "Blocks 7d/28d", "B0-Q4", "95% 7-day blocks", "0 in",
                  "95% t (7-day)", "0 in", "95% 28-day blocks", "0 in", "95% t (28-day)",
                  "Reference coverage 7d/28d", "28-day supported",
                  "Q4 boundary dens/int", "1 h obs/B0/Q4 %", "24 h obs/B0/Q4 %"],
                 [[WALLETS[r["chain"]], period_label(r), r["start_utc"], f"{r['heldout_n']:,}",
                   f"{r['blocks_7d']}/{r['blocks_28d']}", nats(r["b0_minus_q4"]),
                   span([r["ci7_low"], r["ci7_high"]]), "yes" if r["ci7_contains_zero"] else "no",
                   span([r["t7_low"], r["t7_high"]]), "yes" if r["t7_contains_zero"] else "no",
                   span([r["ci28_low"], r["ci28_high"]]), "yes" if r["ci28_contains_zero"] else "no",
                   span([r["t28_low"], r["t28_high"]]),
                   f"{r['coverage_7d']:.3f}/{r['coverage_28d']:.3f}",
                   "yes" if r["ci28_supported"] else "no",
                   f"{r['q4_density_boundary']} / {r['q4_interval_boundary']}",
                   "/".join(percent(r[f"{m}_1h"]) for m in ("observed", "b0_predicted", "q4_predicted")),
                   "/".join(percent(r[f"{m}_24h"]) for m in ("observed", "b0_predicted", "q4_predicted"))]
                  for r in rows if r["design"] == "primary"]),
             "",
             f"Interval support. {support['rule']} The threshold is "
             f"{support['min_reference_coverage']:.2f}, which requires at least {support['min_blocks']} "
             "blocks. Primary periods hold "
             + " and ".join(f"{v['min']}-{v['max']} {days}-day blocks" for days in BLOCK_DAYS
                            for v in [support["primary_period_blocks"][str(days)]])
             + "; reference coverage by block count: "
             + ", ".join(f"{b} blocks {support['reference_coverage_by_blocks'][str(b)]:.3f}"
                         for b in sorted({r[f"blocks_{d}d"] for r in rows for d in BLOCK_DAYS
                                          if r["design"] == "primary"}))
             + f". The table should lead with {lead_days}-day blocks. {support['lead_reason']} "
             "The reference coverage is that of the percentile interval; the t interval has its "
             "nominal coverage under the same reference.",
             "",
             "Adjacent-block correlation of the pooled B0-minus-Q4 block means. "
             + " ".join(
                 f"{WALLETS[chain]}: primary {adjacent(results['rolling']['pooled'])}; all roll-back "
                 f"periods {adjacent(results['rollback']['pooled_all'])}; roll-back before the initial "
                 f"training year {adjacent(results['rollback']['pooled_before_initial_training_year'])}."
                 for chain, results in chains.items()),
             "", heading("Freeze-only sensitivity, execution-defined (historical; scoring only)"), "",
             chains["eth"]["freeze_only"]["scope"], "",
             markdown_table(
                 ["Wallet", "Period", "Subset", "n", "Completed", "Blocks 7d", "B0-Q4", "95% 7-day blocks",
                  "0 in", "95% t (7-day)", "1 h obs/B0/Q4 %", "24 h obs/B0/Q4 %"],
                 [[WALLETS[chain], label, subset, f"{s['n']:,}", f"{s['completed_n']:,}",
                   pair["active_calendar_blocks"], nats(pair["b0_minus_q4"]),
                   span(pair["percentile_interval_95"]),
                   "yes" if pair["percentile_interval_contains_zero"] else "no",
                   span(pair["jackknife_t_interval_95"]),
                   triple(s["deadline_calibration"], "3600"), triple(s["deadline_calibration"], "86400")]
                  for chain, results in chains.items()
                  for label, block in [(p["start_utc"], p) for p in results["freeze_only"]["periods"]]
                  + [("pooled", results["freeze_only"]["pooled"])]
                  for subset in ("freeze", "other") if block[subset] is not None
                  for s in [block[subset]] for pair in [s["interval_target_refit"][lead]]]),
             *call_type_report(output, heading),
             *reconciliation_report(chains, heading),
             "", heading("Fitting objective versus time resolution"), "",
             "Pooled primary periods. Each row changes one thing: which objective the models were "
             "fitted to, or the bin at which the same interval-target fits are scored. The interval "
             "models in this table are fitted once, at the wallet's block-time bin; the rows at other "
             "bins are those fits rescored, not refits. Raw scores differ in scale between rows; only "
             "differences within a row are comparable.", "",
             markdown_table(
                 ["Wallet", "Fitting target", "Fitting bin (s)", "Score", "Scoring bin (s)",
                  "Refit for this score", "Row", "B0-Q4", "95% 7-day blocks", "Periods with both",
                  "Model order"],
                 [[WALLETS[chain], r["fitting_target"], "none" if r["fitting_bin_width_s"] is None
                   else r["fitting_bin_width_s"], r["score"].replace("_", " "),
                   "none" if r["scoring_bin_width_s"] is None else r["scoring_bin_width_s"],
                   "yes" if r["refit"] else "no", r["label"],
                   nats(pair and pair[lead]["b0_minus_q4"]),
                   span(pair and pair[lead]["percentile_interval_95"]),
                   f"{r['b0_minus_q4_periods']} of {len(results['rolling']['folds'])}", r["order"].upper()]
                  for chain, results in chains.items()
                  for r in results["rolling"]["pooled"]["fit_and_resolution"] for pair in [r["b0_minus_q4"]]]),
             *resolution_report(chains),
             "", heading("Fitting procedure and boundary flags"), "",
             fitting["description"] + " " + fitting["optimizer_rule"] + " " + fitting["selection"]
             + " " + fitting["failure_handling"], "",
             markdown_table(["Model", "Parameter", "Box-constrained", "Lower", "Upper", "Units"],
                            [[b["model"].upper(), b["parameter"], "yes" if b["box_constrained"] else "no",
                              "none" if b["lower"] is None else f"{b['lower']:g}",
                              "none" if b["upper"] is None else f"{b['upper']:g}", b["units"]]
                             for b in fitting["box"]]),
             "",
             markdown_table(["Model", "Starting points", "Fits", "Optimisers used", "Starts run",
                             "Starts not converged", "Fits with a parameter on the box"],
                            [[m.upper(), d["starting_points"], d["fits"],
                              ", ".join(f"{name} {n}" for name, n in sorted(d["optimizers_used"].items())),
                              d["starts_run"], d["starts_not_converged"], d["fits_with_boundary_parameters"]]
                             for m in MODELS for d in [fitting["models"][m]]]),
             "",
             f"In this run: {fitting['realised']['periods_fitted']} periods fitted, "
             f"{fitting['realised']['periods_lost_to_b0_or_q4_failure']} lost to a B0 or Q4 failure, "
             f"{fitting['realised']['target_fit_failures']} auxiliary target fits failed, "
             f"{fitting['realised']['native_fit_failures']} native fits failed.",
             "",
             boundary["rule"], "",
             markdown_table(["Tolerance (log units)", "Primary Q4 parameters flagged", "All bounded fits"],
                            [[t, ladder["primary_q4_fits"][t], ladder["all_bounded_fits"][t]]
                             for ladder in [boundary["flagged_parameters_by_tolerance"]]
                             for t in sorted(ladder["primary_q4_fits"], key=float)]),
             "",
             f"Tolerance used: {boundary['tolerance_log_units']!r} (was "
             f"{boundary['legacy_tolerance_log_units']!r}). Largest training-score change when flagged "
             f"parameters are clamped onto their bounds: "
             f"{boundary['max_abs_training_score_change_when_flagged_clamped']:.3g} nats per proposal. "
             "Primary Q4 fits with at least one boundary parameter, old -> new tolerance: "
             + "; ".join(
                 f"{WALLETS[chain]} {fit} {boundary['primary_fits_with_legacy_boundary_parameters'][chain]['q4'][fit]}"
                 f" -> {counts['q4'][fit]} of {len(chains[chain]['rolling']['folds'])}"
                 for chain, counts in boundary["primary_fits_with_boundary_parameters"].items()
                 for fit in ("density", "interval")) + ".",
             "",
             "Single-split and primary-period fits whose flags changed (indices follow "
             "`parameter_names`); the JSON field `boundary_rule.fits_whose_flags_changed` also lists "
             f"{sum(c['design'] == 'rollback' for c in boundary['fits_whose_flags_changed'])} roll-back fits:", "",
             markdown_table(["Wallet", "Design", "Start", "Model", "Fit", "Old indices", "New indices"],
                            [[WALLETS[c["chain"]], c["design"].replace("_", " "), c["start_utc"],
                              c["model"].upper(), c["fit"], c["legacy_indices"], c["indices"]]
                             for c in boundary["fits_whose_flags_changed"] if c["design"] != "rollback"]),
             "",
             "The box is not the only sign that Q4's signer rates are nuisance parameters. Signer-rate "
             "parameters of the primary Q4 interval fits, by kind: "
             + "; ".join(
                 f"{WALLETS[chain]} {sum(len(d['parameters']['mu']) for d in fits)} rates, "
                 f"{sum(len(set(d['boundary_parameter_indices']) - {len(d['parameters']['mu'])}) for d in fits)} on the box, "
                 f"{sum(len(d['inactive_rate_indices']) for d in fits)} below one expected approval per 30 days "
                 f"(box included), {sum(len(d['sub_resolution_rate_indices']) for d in fits)} above one per bin, "
                 f"with at least one above-bin rate in {sum(bool(d['sub_resolution_rate_indices']) for d in fits)} "
                 f"of {len(fits)} fits"
                 for chain, results in chains.items()
                 for fits in [[f["fit_diagnostics"]["q4"]["interval"] for f in results["rolling"]["folds"]]]) + ".",
             "", heading("All six models in the rolling design"), "",
             "Three separate rankings; scores from different rankings are not comparable and must "
             "not be merged. Same training window, held-out proposals and censoring as B0/Q4. "
             "`=` marks scores within 1e-6 nats.", ""]
    for design, title in RANKINGS.items():
        text += [f"### {title}", "",
                 markdown_table(
                     ["Wallet", "Period", "Order (best first)"] + [m.upper() for m in MODELS],
                     [[WALLETS[chain], label, order_text(block["six_model"][design]).upper()]
                      + [f"{block['six_model'][design]['models'][m]['mean_log_score']:.4f}"
                         if m in block["six_model"][design]["models"] else "n/a" for m in MODELS]
                      for chain, results in chains.items()
                      for label, block in [(f["start_utc"], f) for f in results["rolling"]["folds"]]
                      + [("pooled", results["rolling"]["pooled"])]]), ""]
    text += ["Pooled B0 minus each model (negative means the model scored higher), target-matched interval fits, "
             "7-day / 28-day block intervals:", "",
             markdown_table(
                 ["Wallet", "Model", "B0 minus model", "95% 7-day blocks", "95% 28-day blocks"],
                 [[WALLETS[chain], m.upper(), nats(s["7"]["mean_difference"]),
                   span(s["7"]["percentile_interval_95"]), span(s["28"]["percentile_interval_95"])]
                  for chain, results in chains.items()
                  for models in [results["rolling"]["pooled"]["six_model"]["target_refit_interval"]["models"]]
                  for m in MODELS[1:] if m in models for s in [models[m]["b0_minus_model"]]]),
             "",
             "Models left out of a ranking because a fit failed (the pooled ranking keeps only models "
             "scored in every period): "
             + "; ".join(
                 f"{WALLETS[chain]} {design} {f['start_utc']} "
                 f"{'native' if key == 'native_fit_failures' else 'target'} {m.upper()}"
                 for chain, results in chains.items() for design in ("rolling", "rollback")
                 for f in results[design]["folds"] for key in ("native_fit_failures", "target_fit_failures")
                 for m in sorted(f["six_model"][key])) + ".",
             "", heading("Design selection and the roll-back evaluation"), "",
             output["design_selection_scope"], "",
             markdown_table(
                 ["Wallet", "Initial split", "Period", "Status", "Days in initial held-out",
                  "Days in initial training year", "Held-out n in initial held-out",
                  "Held-out n in initial training year", "Held-out n in neither"],
                 [[WALLETS[chain], results["design_selection"]["initial_split_utc"],
                   f"{p['start_utc']} to {p['end_utc_exclusive']}", p["status"].replace("_", " "),
                   p["days_in_initial_heldout"], p["days_in_initial_training_year"],
                   f"{p['heldout_n_in_initial_heldout']:,}", f"{p['heldout_n_in_initial_training_year']:,}",
                   f"{p['heldout_n_in_neither']:,}"]
                  for chain, results in chains.items()
                  for p in results["design_selection"]["primary_periods"]]),
             "",
             "Primary held-out proposals by overlap with the initial split: "
             + "; ".join(
                 f"{WALLETS[chain]} {d['primary_heldout_n_in_initial_heldout']:,} in its held-out window, "
                 f"{d['primary_heldout_n_in_initial_training_year']:,} in its training year, "
                 f"{d['primary_heldout_n_in_neither']:,} in neither, of {d['primary_heldout_n']:,}"
                 for chain, results in chains.items() for d in [results["design_selection"]]) + ". "
             + chains["eth"]["design_selection"]["all_history_sensitivity"],
             "", output["rollback_rule"], "",
             "Roll-back stopped: " + "; ".join(
                 f"{WALLETS[chain]} at {results['rollback']['stopped']['rejected_start_utc']} "
                 f"({results['rollback']['stopped']['rule'].replace('_', ' ')}), "
                 f"{len(results['rollback']['folds'])} periods scored, "
                 f"{len(results['rollback']['failed_fits'])} periods lost to a failed B0 or Q4 fit"
                 for chain, results in chains.items()) + ".", "",
             output["rollback_interval_label"], "",
             *moving_block_report(chains), "",
             "First-run handling against the final handling, pooled over the roll-back periods before "
             "the initial training year:", "",
             markdown_table(
                 ["Wallet", "Periods the first run dropped (failed model)", "Handling", "Periods", "n",
                  "B0-Q4", "7-day resampling range", "28-day resampling range"],
                 [[WALLETS[chain],
                   "; ".join(f"{d['start_utc']} ({', '.join(d['failed_models']).upper()})"
                             for d in first["dropped_periods"]) or "none",
                   label, block["periods"], f"{pair['7']['n']:,}", nats(pair["7"]["b0_minus_q4"]),
                   span(pair["7"]["percentile_interval_95"]), span(pair["28"]["percentile_interval_95"])]
                  for chain, results in chains.items() for first in [results["rollback"]["first_run_handling"]]
                  for label, block in (("first run", first["pooled_before_initial_training_year"]),
                                       ("final", results["rollback"]["pooled_before_initial_training_year"]))
                  if block is not None for pair in [block["interval_target_refit"]]]),
             "",
             markdown_table(
                 ["Wallet", "Period", "Start", "Status", "n", "Blocks 7d", "B0-Q4", "7-day resampling range",
                  "0 in range", "7-day supported", "28-day resampling range (pooled only)"],
                 [[WALLETS[r["chain"]], period_label(r), r["start_utc"],
                   (r["initial_split_overlap"] or "").replace("_", " "), f"{r['heldout_n']:,}", r["blocks_7d"],
                   nats(r["b0_minus_q4"]), span([r["ci7_low"], r["ci7_high"]]),
                   "yes" if r["ci7_contains_zero"] else "no", "yes" if r["ci7_supported"] else "no",
                   "" if r["period"].isdigit() else span([r["ci28_low"], r["ci28_high"]])]
                  for r in rows if r["design"] == "rollback"]),
             "", heading("Stationarity of the forecast target"), ""]
    for chain, results in chains.items():
        drift = results["stationarity"]
        text += [f"### {WALLETS[chain]}", "", f"Target: {drift['target']}. Freeze columns cover "
                 "proposals that executed a freeze: the same target on that subset, and their "
                 "submission-to-execution interval. " + drift["median_rule"], "",
                 markdown_table(
                     ["Year", "n", "Completed", "KM median (min)", "KM p90 (min)", "Submission days",
                      "Largest one-day share %", "Median of daily medians (min)", "Freeze n",
                      "Freeze quorum KM median (min)", "Freeze execution median (min)"],
                     [[y["year"], f"{y['n']:,}", f"{y['completed_n']:,}", minutes(y["km_median_s"]),
                       minutes(y["km_p90_s"]), y["submission_days"], percent(y["largest_submission_day_share"]),
                       minutes(y["median_of_daily_completed_medians_s"]), f"{y['freeze']['n']:,}",
                       minutes(y["freeze"]["quorum_km_median_s"]), minutes(y["freeze"]["execution_median_s"])]
                      for y in drift["by_calendar_year"]]),
                 "",
                 markdown_table(
                     ["Design", "Period start", "n", "Training KM median (min)", "Held-out KM median (min)",
                      "Freeze n", "Freeze quorum KM median (min)", "Freeze execution median (min)",
                      "B0 mean", "Q4 mean", "B0-Q4"],
                     [[p["design"], p["start_utc"], f"{p['heldout_n']:,}", minutes(p["training_km_median_s"]),
                       minutes(p["heldout_km_median_s"]), f"{p['freeze_n']:,}",
                       minutes(p["freeze_quorum_km_median_s"]), minutes(p["freeze_execution_median_s"]),
                       f"{p['b0_mean']:.4f}", f"{p['q4_mean']:.4f}",
                       nats(p["b0_minus_q4"])] for p in sorted(drift["by_period"], key=lambda p: p["start_utc"])]),
                 "",
                 markdown_table(
                     ["Periods", "Association", "n", "Spearman rho", "Circular-shift p (smallest attainable)",
                      "Rho of period-to-period changes (n)"],
                     [[title, name, s["n"], "n/a" if s["rho"] is None else f"{s['rho']:+.2f}",
                       "n/a" if s["circular_shift_p_value"] is None else
                       f"{s['circular_shift_p_value']:.3f} ({1 / s['circular_shift_arrangements']:.3f})",
                       "n/a" if s["first_difference_rho"] is None else
                       f"{s['first_difference_rho']:+.2f} ({s['first_difference_n']})"]
                      for label, title in (("primary", "primary"), ("all_periods", "primary and roll-back"))
                      for key, name in (
                          ("heldout_median_vs_period_order", "held-out median delay against period order"),
                          ("b0_minus_q4_vs_heldout_median", "B0 minus Q4 against held-out median delay"),
                          ("b0_minus_q4_vs_log_heldout_over_training_median",
                           "B0 minus Q4 against log ratio of held-out to training median"))
                      for s in [drift["tracking"][label][key]]]),
                 "", drift["tracking_note"] + " Same-day batches also move a period's median (see the "
                 "one-day share by year).", ""]
    text += specification_report(output["model_specification"], heading)
    text += [heading("Field guide"), "",
             "Paths are relative to `.chains.<wallet>` unless they start at the top level.", "",
             "- Pooled primary B0 minus Q4, interval target: `rolling.pooled.interval_target_refit.<block days>` "
             "with `b0_minus_q4`, `percentile_interval_95`, `jackknife_t_interval_95`, "
             "`percentile_reference_coverage`, `percentile_interval_supported`. The same keys sit under "
             "`rolling.folds[i].interval_target_refit.<block days>` per period; per-period 28-day "
             f"percentile intervals are marked unsupported and {lead_days}-day blocks lead.",
             "- Deadline calibration: `rolling.pooled.deadline_calibration` and "
             "`rolling.folds[i].deadline_calibration`.",
             "- Population and endpoint: `population` and `rolling.folds[i].population`.",
             "- Freeze-only scoring: `freeze_only.pooled.freeze`, `freeze_only.periods[i].freeze`, and "
             "the complement under `.other`.",
             "- Fit versus resolution: `rolling.pooled.fit_and_resolution`.",
             "- Call type at submission: top-level `call_type_design`; `call_type.validation`; "
             "`call_type.by_group.<group>` and `call_type.all_proposals`, each with `primary_periods[i].scores`, "
             "`primary_pooled`, `rollback_all`, `rollback_before_initial_training_year`; inside a cell "
             "`interval.<b0_minus_q4|b0_minus_b0_type|b0_type_minus_q4>.<block days>` and "
             "`deadline_calibration`; group fits under `rolling.folds[i].call_type.group_fits`.",
             "- Six-model rankings: `rolling.folds[i].six_model.<ranking>` and `rolling.pooled.six_model.<ranking>`.",
             "- Design overlap: `design_selection`; roll-back: `rollback`, with `rollback.first_run_handling`.",
             "- Delay regime: `stationarity.by_period`, `stationarity.by_calendar_year`, "
             "`stationarity.tracking`, `stationarity.tracking_note`.",
             "- Bin-width refits: `resolution_sensitivity.sets.<set>.rows[]` (`fitting_bin_width_s`, "
             "`scoring_bin_width_s`, `refit`, the three comparisons), `.agreement.<bin>` and "
             "`.refit_summary.<bin>`; per-period fits under `<design>.folds[i].resolution_refits.<bin>`; "
             "the same descriptor fields on `rolling.pooled.fit_and_resolution[]`.",
             "- Roll-back ranges: `rollback.interval_label` and `rollback.moving_block_ranges.<set>.<comparison>`.",
             "- Token events against wallet proposals: `token_event_reconciliation.actions.<action>` with "
             "`outside_by_cause`, and `token_event_reconciliation.ownership_transfers_in_that_window`.",
             "- Model specification: top-level `model_specification.common.<item>` and "
             "`model_specification.models.<b0|b0_type|q1|q2|q3|q4|q5>.<item>`.",
             "- Adjacent-block correlation of B0 minus Q4: `rolling.pooled.adjacent_block_dependence.<block days>`, "
             "`rollback.pooled_all.adjacent_block_dependence.<block days>` and "
             "`rollback.pooled_before_initial_training_year.adjacent_block_dependence.<block days>`, each "
             "with `correlation` and `adjacent_pairs`.",
             "- Top level: `fitting`, `boundary_rule`, `interval_support`, `rollback_rule`, "
             "`rollback_min_training_proposals` and the other `rollback_*` parameters, `per_period_table`.",
             ""]
    return "\n".join(text)


def evaluate_task(task):
    chain, start, earlier = task
    return (evaluate_rollback if earlier else evaluate_period)(chain, start)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deadline-only", action="store_true",
                        help="add deadline diagnostics from checked archived rolling fits")
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1),
                        help="worker processes; results do not depend on this")
    args = parser.parse_args()
    if args.deadline_only:
        finalise(refresh_deadline_calibration(
            json.loads(Path("results/timing_robustness.json").read_text())))
        return
    sources = sorted({"data/eth_multisig_events.csv", "data/tron_multisig_events.csv",
                      "data/tron_multisig_confirmations.csv", *SUBMISSION_CALLS.values(),
                      TOKEN_ORIGINS, OWNER_CALLS,
                      *(path for files in CALL_EVENTS.values() for path in files)})
    output = {"schema_version": SCHEMA_VERSION, "seed": SEED,
        "input_sha256": {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in sources},
        "scope": "B0 and Q4 in the single-split sensitivities; all six models in the rolling and "
            "roll-back periods; all eligible proposal types; fixed-governance 30-day target",
        "binning": "Completed delays in left-closed bins; administrative follow-up rounded down. "
            "Events in an incomplete final bin become censored. 1 s uses timestamp encoding resolution; "
            "12 s ETH and 3 s Tron are nominal block-scale coarsenings, not exact bounds on latent delay. "
            "60 s is an additional coarsening. Raw probability scores cannot be compared across widths.",
        "target_refit": "B0 refits both lognormal parameters; Q4 refits all signer rates and frailty shape "
            "using the same proposal-level score and training cohort. Individual Q4 signer rates need "
            "not be identifiable from quorum times alone. Density uses the stated 1-second floor; "
            "interval fits maximize coarsened outcome probabilities. No future outcomes enter fitting. "
            "In the rolling and roll-back periods Q1 refits one shared signer rate, Q2 all signer rates, "
            "Q3 signer rates and calendar multipliers relative to the busiest training bucket, and Q5 "
            "its stage rates, each on that same score and cohort.",
        "optimizer": "Target Q4 fits use three deterministic starts selected on training score "
            "(two signer-rate starts with different shapes and one homogeneous-rate start); "
            "rates in [1e-12,1e3]/s and shape in [1e-4,1e4]. Boundary estimates and convergence are "
            "recorded. Rolling results use target fits rather than the raw continuous signer likelihood, "
            "which is unbounded in the presence of zero-exposure proposals with approvals. "
            "Q1, Q2, Q3 and Q5 use the same optimiser and rate box, calendar multipliers in "
            "[1e-6,1e6], and starts from the native fit (Q1), native and homogeneous rates (Q2), "
            "native calendar, flat calendar and homogeneous rates (Q3), native and reversed stage "
            "rates (Q5).",
        "uncertainty": "Paired 7/28-day calendar-block percentile bootstrap, 2000 seeded replicates. "
            "Conditional on fitted forecasts and exchangeable calendar blocks; no training-fit uncertainty. "
            "Four 90-day rolling cohorts are nonoverlapping; final origin leaves 30 days of follow-up. "
            "This remains one issuer, not external validation. interval_support states when a "
            "percentile interval has too few blocks; the delete-one-block jackknife t interval is "
            "the small-sample check.",
        "six_model_scope": "Three separate rankings per period and pooled. native_density: each model "
            "fitted by its own approval_model objective and scored by approval_model.score_target "
            "(density, 1-second floor); the native Q4 likelihood can be unbounded. "
            "target_refit_density and target_refit_interval: every model refitted to the scored "
            "target. Scores from different rankings must not be merged. Paired differences are B0 "
            "minus model, so negative values favour the model. tied_with_next marks scores within "
            "1e-6 nats, which arise when two models reduce to the same family for a wallet's "
            "governance. A model whose fit fails is left out of that ranking and listed.",
        "design_selection_scope": "The primary periods are mechanical: the last four 90-day submission "
            "cohorts that leave 30 days of follow-up before the snapshot, each trained on the "
            "preceding 365 days. That design was adopted after the single-split diagnostics under "
            "`primary` had been examined. design_selection records, from the dates alone, how each "
            "period overlaps that split's held-out window and its 365-day training year; "
            "approval_model's all-history sensitivity also trained on every proposal before the split.",
        "rollback_rule": ROLLBACK_RULE,
        "rollback_min_training_proposals": MIN_TRAINING,
        "rollback_min_heldout_proposals": MIN_HELDOUT,
        "rollback_period_days": PERIOD_DAYS, "rollback_step_days": PERIOD_DAYS,
        "rollback_training_days": TRAINING_DAYS,
        "forecast_horizon_days": am.FORECAST_HORIZON_S // DAY,
        "call_type_design": CALL_TYPE_DESIGN,
        "resolution_sensitivity_status": REVISION_SENSITIVITY,
        "rollback_interval_label": ROLLBACK_INTERVAL_LABEL,
        "deadline_calibration_scope": DEADLINE_SCOPE,
        "gap_selection_scope": "All-proposal diagnostic: unresolved proposal intent is unavailable. "
            "No quorum observed does not prove abandonment. KM assumes noninformative censoring; "
            "second-stage KM conditions on reaching second approval. No general direction-of-bias claim.",
        "chains": {}}
    tasks = [(chain, start, earlier) for chain in ("eth", "tron")
             for earlier, starts in ((False, primary_starts(load_chain(chain)[2])),
                                     (True, rollback_starts(chain)[0])) for start in starts]
    if args.jobs > 1:
        with ProcessPoolExecutor(args.jobs) as pool:
            done = list(pool.map(evaluate_task, tasks))
    else:
        done = [evaluate_task(task) for task in tasks]
    for chain in ("eth", "tron"):
        output["chains"][chain] = analyse_chain(chain, {
            start: result for (c, start, _), result in zip(tasks, done) if c == chain})
        if chain == "eth":
            output["gap_selection"] = gap_selection(*load_chain(chain))
        print(f"{chain}: timing robustness complete", flush=True)
    finalise(output)
    print("results/timing_robustness.json")


if __name__ == "__main__":
    main()

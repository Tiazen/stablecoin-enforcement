#!/usr/bin/env bash
# Single end-to-end reproduction: inputs -> derived tables -> every table, figure and number.
#
#   scripts/run_all.sh --offline     reproduce every analysis from the shipped inputs and caches
#   scripts/run_all.sh               refetch the event streams from the chains first
#
# Idempotent: the offline stages are pure functions of their inputs, so a second run
# rewrites byte-identical outputs. The fetch stages are resumable and skip work already
# on disk. Every run appends a log under results/run_logs/.
#
# The block-pinned caches (in-window Transfer logs, lifecycle snapshot responses, authority
# reads, external comparison files) are replayed in both modes and never refetched here;
# DATA.md gives the refetch command for each. See README.md for prerequisites and runtime.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
ROOT=$(pwd)
PY=${PYTHON:-python3}

OFFLINE=0
ONLY=""
WITH_OPTIONAL=0
SKIP_MISSING=0

usage() {
    sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
    cat <<'EOF'

Options
  --offline           skip every network stage; requires data/ to be populated
  --stage NAME        run one stage only: fetch derive analyse outputs verify
                      (verify also refreshes results/MANIFEST.md)
  --with-optional     without --offline, also refill the authority-read cache from the
                      network; it adds nothing to an offline run
  --skip-missing      warn instead of failing when a required script is absent
  -h, --help          this text

Exit status is non-zero if any required step failed or was missing.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --offline) OFFLINE=1 ;;
        --stage)
            ONLY=${2:?--stage needs a name}
            shift
            ;;
        --with-optional) WITH_OPTIONAL=1 ;;
        --skip-missing) SKIP_MISSING=1 ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            echo "unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

mkdir -p results/run_logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="results/run_logs/run-$STAMP.log"
: >"$LOG"
ln -sf "run-$STAMP.log" results/run_logs/latest.log

# Credentials: loaded into this process only, never echoed. The log records whether a key
# was present, never its value.
if [ "$OFFLINE" -eq 0 ] && [ -f .env.local ]; then
    set -a
    # shellcheck source=/dev/null
    . ./.env.local
    set +a
fi

FAILED=0
declare -a SUMMARY=()

say() { printf '%s\n' "$*" | tee -a "$LOG"; }

# step <required|optional> <label> <script> [args...]
step() {
    local need=$1 label=$2 script=$3
    shift 3
    if [ ! -f "$script" ]; then
        if [ "$need" = required ] && [ "$SKIP_MISSING" -eq 0 ]; then
            say "MISSING  $label -> $script not in the repository"
            SUMMARY+=("MISSING  $label ($script)")
            FAILED=1
        else
            say "SKIP     $label -> $script absent"
            SUMMARY+=("SKIP     $label ($script absent)")
        fi
        return 0
    fi
    local t0 t1
    t0=$(date +%s)
    say ""
    say "=== $label"
    say "    $PY $script $*"
    if "$PY" "$script" "$@" >>"$LOG" 2>&1; then
        t1=$(date +%s)
        say "OK       $label  ($((t1 - t0))s)"
        SUMMARY+=("OK       $label  $((t1 - t0))s")
    else
        t1=$(date +%s)
        say "FAILED   $label  ($((t1 - t0))s) — see $LOG"
        SUMMARY+=("FAILED   $label  $((t1 - t0))s")
        FAILED=1
    fi
}

want() { [ -z "$ONLY" ] || [ "$ONLY" = "$1" ]; }

say "run_all.sh  $STAMP"
say "root       $ROOT"
say "python     $($PY -V 2>&1)"
say "offline    $OFFLINE"
say "keys       ETHERSCAN_API_KEY=$([ -n "${ETHERSCAN_API_KEY:-}" ] && echo present || echo absent) TRONGRID_API_KEY=$([ -n "${TRONGRID_API_KEY:-}" ] && echo present || echo absent)"
say "log        $LOG"

# ---------------------------------------------------------------- stage 1: fetch (network)
if want fetch; then
    if [ "$OFFLINE" -eq 1 ]; then
        say ""
        say "=== fetch — skipped (--offline)"
        for f in data/eth_added.csv data/eth_removed.csv data/eth_destroyed.csv \
            data/tron_blacklist_events.csv data/tron_blacklist_tx_index.csv \
            data/tron_multisig_events.csv \
            data/tron_drain_transfers.csv data/eth_multisig_events.csv \
            data/eth_coverage_gap_history.ndjson \
            data/eth_histories_spec.csv data/eth_histories_status.csv \
            data/tron_multisig_confirmations.csv \
            data/exact_outflows_eth.csv data/exact_outflows_tron.csv \
            data/exact_outflows_fetch_status.csv \
            data/exact_outflows_tronscan.csv data/exact_outflows_tronscan_status.csv \
            data/eth_submission_calls.csv data/tron_submission_calls.csv \
            data/token_events_outside_wallet.csv data/token_owner_calls_before_wallet.csv \
            data/balance_at_freeze/eth_rpc.jsonl.gz data/balance_at_freeze/tron_history.csv \
            data/balance_at_freeze/tron_history_at_destroy.csv \
            data/balance_at_freeze/tron_history_meta.json \
            data/balance_at_freeze/tron_head.jsonl.gz \
            data/balance_at_freeze/tron_events_after_snapshot.csv \
            data/balance_at_freeze/tron_events_after_snapshot.json \
            data/tron_later_inflows.csv data/tron_later_inflows_status.csv \
            data/tron_history_completeness.csv data/tron_history_differences.csv \
            data/external/our_event_files_git.json \
            data/authority/pinned/eth_rpc.jsonl.gz data/authority/pinned/etherscan.jsonl.gz \
            data/authority/pinned/tron.jsonl.gz \
            data/external/bitok/provenance.json data/external/blocksec/figures.json \
            data/external/onchain/submission_inputs.json \
            data/tx_cache.json results/logs/USDT_AddedBlackList.csv results/drain_balance_tron.csv; do
            if [ -s "$f" ]; then
                say "    present  $f"
            else
                say "    MISSING  $f — --offline cannot proceed without it"
                FAILED=1
            fi
        done
        if ls data/eth_histories/part-*.csv.gz >/dev/null 2>&1; then
            say "    present  data/eth_histories/part-*.csv.gz"
        else
            say "    MISSING  data/eth_histories/part-*.csv.gz"
            FAILED=1
        fi
        if ls data/lifecycle_snapshot/*.json.gz >/dev/null 2>&1; then
            say "    present  data/lifecycle_snapshot/*.json.gz"
        else
            say "    MISSING  data/lifecycle_snapshot/*.json.gz"
            FAILED=1
        fi
        # The large Tron history stores feed only a few history-dependent fields of the
        # drain classification; DATA.md lists them.
        for f in data/ident_history_tron.ndjson data/drain_balance_tron.ndjson; do
            if [ -s "$f" ]; then
                say "    present  $f"
            else
                say "    absent   $f (optional raw store; the classification stage reads results/drain_balance_tron.csv instead)"
            fi
        done
    else
        step required "fetch Ethereum lifecycle events" scripts/fetch_eth_events.py
        step required "fetch Tron blacklist events" scripts/fetch_tron_blacklist_events.py
        step required "refresh Ethereum multisig sidecars" scripts/derive_eth_windows.py --fetch
        step required "derive Tron multisig windows" scripts/derive_tron_windows.py
        step required "fetch Tron in-window transfers" scripts/fetch_tron_drain.py
        step required "fetch signer-level multisig events" scripts/approval_model.py --stage fetch
        # Tron balance reconstruction: classify_drain.py writes the spec of unresolved
        # addresses, this refetches them, and the next classify pass consumes the result. A
        # zero-byte status file from a crashed run yields a headerless CSV that kills every
        # later run, so drop it first. --limit keeps each invocation short: the fetcher only
        # flushes its status every 500 addresses, so a long run killed mid-flight loses work.
        if [ -s data/drain_balance_spec_tron.csv ]; then
            [ -f data/drain_balance_tron_status.csv ] && [ ! -s data/drain_balance_tron_status.csv ] &&
                rm -f data/drain_balance_tron_status.csv
            step optional "refetch Tron balance histories" scripts/fetch_identification_cohort.py \
                --spec data/drain_balance_spec_tron.csv --out data/drain_balance_tron.ndjson \
                --status data/drain_balance_tron_status.csv --qps 8 --workers 12 --max-pages 40 --limit 60
        fi
    fi
fi

# Inherited-tree check, BEFORE anything is regenerated: does every derived artefact still
# match the inputs it was built from? Inside a full run every artefact is rebuilt, so the
# guard can only be meaningful here; the matching --update re-pins at the end.
if want derive; then
    step required "upstream-digest staleness guard (inherited tree)" scripts/check_provenance.py
fi

# ------------------------------------------------------- stage 2: derive (offline, pure)
if want derive; then
    # The Ethereum pairing is now a pure function of the committed multisig census, so it
    # runs offline. It used to run only behind the network fetch, which is how a
    # page-boundary loss in that fetcher stayed in a frozen artefact.
    step required "pair Ethereum freeze windows" scripts/derive_eth_windows.py
    step required "pair Tron freeze windows" scripts/derive_tron_freeze_windows.py
    step required "per-freeze drain tables" scripts/derive_drain_tables.py
    # Pure block inside an otherwise chain-measured artefact; refreshed here so it cannot
    # go stale against the corrected pairing.
    step required "refresh cross-issuer paired windows" scripts/survey_issuers.py --windows-refresh
fi

# ------------------------------------------------------ stage 3: analyse (offline, pure)
if want analyse; then
    # First because two later analyses read results/outputs.json: the approval model and
    # the external validation. Its own inputs all come from the derive stage.
    step required "descriptive window, gradient and lifecycle tables" scripts/make_outputs.py
    step required "lifecycle event ordering (ties)" scripts/lifecycle_order.py
    step required "drain classification" scripts/classify_drain.py
    step required "Ethereum coverage-gap recovery" scripts/analyse_coverage_gap.py
    # Reconciles against the two per-freeze tables written just above.
    step required "exact in-window outflows from complete Transfer logs" scripts/exact_outflows.py
    # The full list of the first Ethereum history source is not in the release; with the
    # authors' copy present its row-by-row comparison with data/eth_histories/ is rebuilt.
    if ls Eth/transfers_*.csv >/dev/null 2>&1; then
        step required "first Ethereum history source against the fetched histories" scripts/compare_eth_export.py
    else
        say ""
        say "=== first Ethereum history source — results/eth_histories_export_comparison.json read as shipped"
        SUMMARY+=("SHIPPED  comparison of the first Ethereum history source (its full list is not in the release)")
    fi
    # Reads the exact outflows; the size strata of the lifecycle step read its balances.
    step required "balance at the proposal and at the freeze, funds at stake" scripts/balance_at_freeze.py
    step required "censored lifecycle incidence, intervals and cohorts" scripts/lifecycle_survival.py
    # Authority reads replayed from data/authority/pinned/; an uncached request fails.
    # --windows reads the token and delegate records, so the order below is fixed.
    step required "authority reads at the pinned block: tokens" scripts/survey_issuers.py --offline
    step required "authority reads at the pinned block: delegates" scripts/survey_issuers.py --aux --offline
    step required "freeze workflows and gate logs to the pinned block" scripts/survey_issuers.py --windows --offline
    step required "Tron owner-wallet read (bracketed head state)" scripts/survey_issuers.py --tron --offline
    step required "operation-indexed coalition audit" scripts/coalition_audit.py
    # Uses the survey records, the pinned reads and the lifecycle estimates above.
    step required "workflow and first-freeze lifecycle evidence" scripts/contribution_summary.py
    step required "distribution anomaly diagnostics" scripts/diagnose_anomalies.py
    step required "governance-aware 30-day approval forecasts" scripts/approval_model.py --stage estimate --timing-only
    # The wallet and token transaction answers behind the call types are raw provider
    # answers kept outside the release; where that cache exists the tables are rebuilt.
    CALLS_CACHE=${SUBMISSION_CALLS_CACHE:-$HOME/.cache/assets_lock/submission_calls}
    if [ -d "$CALLS_CACHE" ]; then
        step required "submission call types and token events outside the wallet, from the cached answers" scripts/fetch_submission_calls.py --offline
    else
        say ""
        say "=== submission call types — data/{eth,tron}_submission_calls.csv and data/token_*_wallet.csv read as shipped"
        SUMMARY+=("SHIPPED  submission call types and token events (read as fetched; no response cache here)")
    fi
    step required "rolling-origin forecast evaluation, call types and roll-back periods" scripts/timing_robustness.py
    step required "external validation against BitOK and BlockSec" scripts/external_validation.py
    # Reads result files written above and independent/, and fails when that directory is
    # absent or is not the pinned tree.
    step required "agreement with the independent implementation" scripts/compare_independent.py
fi

# ---------------------------------------------- stage 4: outputs (offline, must run last)
if want outputs; then
    step required "manuscript tables, figure and result macros" scripts/make_paper_assets.py
fi

# --------------------------------------------------------------- optional network stage
if [ "$WITH_OPTIONAL" -eq 1 ]; then
    if [ "$OFFLINE" -eq 1 ]; then
        say ""
        say "=== --with-optional adds nothing to an offline run"
    else
        step optional "refill authority reads: tokens" scripts/survey_issuers.py
        step optional "refill authority reads: delegates" scripts/survey_issuers.py --aux
        step optional "refill authority reads: workflows and gates" scripts/survey_issuers.py --windows
        step optional "refill authority reads: Tron" scripts/survey_issuers.py --tron
    fi
fi

# ------------------------------------------------------------- stage 5: verify + manifest
if want verify; then
    step required "publication-boundary regression tests and asset drift" scripts/verify_paper.py
    step required "verify published numbers" scripts/verify_outputs.py
    if [ "$OFFLINE" -eq 1 ]; then
        step required "event-coverage regression (offline)" scripts/verify_event_coverage.py --offline
    else
        step required "event-coverage regression" scripts/verify_event_coverage.py
    fi
    # Re-pin: a full run rebuilt every derived artefact, so the record must now describe
    # what they were actually built from. The failing form of this guard runs before the
    # derive stage, against the tree as inherited.
    step required "re-pin upstream digests" scripts/check_provenance.py --update
    # --refresh reports provisional rows without failing the run; a seal is a separate,
    # explicit `python3 scripts/make_manifest.py`, which exits non-zero while any artefact
    # declared final has moved since the previous manifest or has an active owner.
    step required "refresh results/MANIFEST.md" scripts/make_manifest.py --refresh
fi

say ""
say "---- summary"
for line in "${SUMMARY[@]}"; do say "$line"; done
say ""
if [ "$FAILED" -eq 0 ]; then
    say "RESULT   all required steps completed"
else
    say "RESULT   at least one required step failed or was missing"
fi
say "log      $LOG"
exit "$FAILED"

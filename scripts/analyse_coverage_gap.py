#!/usr/bin/env python3
"""Close the Ethereum transfer-coverage gap by measurement instead of assertion.

The gap: 563 of 3,109 paired Ethereum freezes had no USDT transfer history, because the
address list the first histories were read for was a *currently blacklisted*
population and 343 of the 346 ever-released addresses had already been removed from the
blacklist when it was taken. `results/drain_classified.md` handled that by asserting a
direction -- that the covered-set drain share is an **upper** bound on the population
share, because the uncovered set is release-selected and releases are addresses the issuer
decided did not warrant a freeze.

That direction was not identified by anything in the data. Two things are wrong with
asserting it:

  * With 563 of 3,109 freezes absent, the bounds conditional on complete covered
    histories are [3.18%, 21.29%]. Forty covered histories are also capped; allowing
    their unobserved outflows broadens the bounds further.
  * Within the recovered subset, RELEASED freezes have a higher observed mover share
    than not-released ones (3.50% against 1.82%). This is descriptive, not a causal
    test of why the issuer released an address.

The absent histories are recovered without asserting a direction of selection bias.
`scripts/fetch_eth_control_history.py` fetches the distinct uncovered addresses from
Etherscan `account/tokentx`, and this script measures each freeze's own interval from that
store. How many rows per address the store holds, and what the complete Transfer logs add
to it, is recorded in `results/exact_outflows.json` under `reconciliation.eth`. The store
was fetched with one request per address, and the fetch flagged a history as truncated
only at 10,000 rows while a request returned at most REQUEST_ROWS. A history that fills
one request may therefore be cut although unflagged; `recovery` in the output counts them.

Definition, stated because it differs slightly from the covered set's: outflow is summed
over `(submit_ts, exec_ts]` in timestamp space, where `exec_ts = submit_ts + window_s`.
`scripts/classify_drain.py` sums the covered set over the same interval in BLOCK space
(`submit_block < b <= exec_block`). The recovered store has no block or log-order fields.
The combined result therefore reports observed flow under those two stated boundary
conventions, not a newly validated transaction-order classification. It does not assign
clean/partial/racing classes to recovered observations.

Inputs : results/eth_coverage_gap.csv, data/eth_coverage_gap_history.ndjson
Output : results/eth_coverage_gap_recovered.csv, results/eth_coverage_gap_recovered.json
Run    : python3 scripts/analyse_coverage_gap.py
"""
from __future__ import annotations

import collections
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
MICRO = 1e6
DAY = 86400
REQUEST_ROWS = 1000      # most rows one request returned when the store was fetched

def load_history(path):
    hist = collections.defaultdict(list)
    with open(path) as f:
        for line in f:
            d = json.loads(line)
            hist[d["a"]].append((int(d["t"]), d["f"], d["o"], int(d["v"])))
    for a in hist:
        hist[a].sort()
    return hist


def measure(gap, hist):
    rows = []
    for r in gap.itertuples():
        h = hist.get(r.address, [])
        bal = win_out = win_in = pre24 = 0.0
        n_out = 0
        for t, fr, to, v in h:
            val = v / MICRO
            if t <= r.submit_ts:
                if to == r.address:
                    bal += val
                if fr == r.address:
                    bal -= val
            if r.submit_ts < t <= r.exec_ts:
                if fr == r.address:
                    win_out += val
                    n_out += 1
                if to == r.address:
                    win_in += val
            if r.submit_ts - DAY <= t <= r.submit_ts and fr == r.address:
                pre24 += val
        rows.append({"address": r.address, "submit_ts": int(r.submit_ts),
                     "exec_ts": int(r.exec_ts), "window_s": int(r.window_s),
                     "released": int(r.released), "burned": int(r.burned),
                     "n_history_transfers": len(h),
                     "bal_at_sub": round(bal, 6), "win_out": round(win_out, 6),
                     "win_in": round(win_in, 6), "win_out_txs": n_out,
                     "pre24_out": round(pre24, 6),
                     "drained": int(win_out > 0)})
    return pd.DataFrame(rows)


def bounds(d_cov, n_cov, n_unc):
    """No-assumption bounds on the population share with `n_unc` freezes unobserved.

    Worst case every unobserved freeze drained, best case none did. This is what the
    covered-set share could legitimately have been reported as before recovery.
    """
    n = n_cov + n_unc
    return {"lower": d_cov / n, "upper": (d_cov + n_unc) / n,
            "width": n_unc / n, "n_total": n}


def combined_summary(covered, recovered):
    """Observed counts/value only; retain the original rich classes as a subset analysis."""
    def count(frame):
        return {"freezes": int(len(frame)), "movers": int((frame.win_out > 0).sum()),
                "observed_gross_outflow_usd": float(frame.win_out.sum())}
    a, b = count(covered), count(recovered)
    total = {k: a[k] + b[k] for k in a}
    total["observed_mover_share"] = total["movers"] / total["freezes"]
    capped = int((covered.bal_class == "lower_bound").sum())
    unknown_movers = int(((covered.bal_class == "lower_bound") &
                         (covered.win_out <= 0)).sum())
    incidence_bounds = bounds(total["movers"], total["freezes"] - unknown_movers,
                             unknown_movers)
    incidence_bounds["scope"] = "Conditional on the two stated interval conventions; " \
                                "capped zero-observed-flow rows may hide outflows."
    return {"covered_subset": a, "recovered_subset": b, "combined_observed": total,
            "rich_classes_scope": "original covered subset only; recovered rows not classified",
            "covered_lower_bound_histories": capped,
            "capped_rows_with_unknown_mover_status": unknown_movers,
            "incidence_bounds_after_recovery": incidence_bounds,
            "boundary_caveat": "Covered rows use submit_block < block <= exec_block; "
                               "recovered rows use submit_ts < timestamp <= exec_ts. "
                               "Recovered source lacks block/log ordering. Counts and gross are "
                               "observed under these conventions, not exact evasion or unique principal.",
            "coverage_caveat": "Original covered histories marked lower_bound remain capped; "
                               "recovering previously absent histories does not repair those caps."}


def recovered_history_counts(recovered):
    """Keep address counts distinct from repeated freeze observations."""
    has_history = recovered.n_history_transfers > 0
    return {
        "addresses_with_any_usdt_history": int(recovered.loc[has_history, "address"].nunique()),
        "addresses_with_no_usdt_history_ever": int(recovered.loc[~has_history, "address"].nunique()),
        "freeze_observations_with_usdt_history": int(has_history.sum()),
        "freeze_observations_without_usdt_history": int((~has_history).sum()),
    }


def main():
    gap = pd.read_csv(ROOT / "results/eth_coverage_gap.csv")
    gap["address"] = gap.address.astype(str).str.lower()
    gap["exec_ts"] = gap.submit_ts + gap.window_s
    hist = load_history(ROOT / "data/eth_coverage_gap_history.ndjson")
    status = pd.read_csv(ROOT / "data/eth_coverage_gap_status.csv")
    status["address"] = status.address.astype(str).str.lower()
    status = status.drop_duplicates("address", keep="last").set_index("address")
    selected = status.reindex(gap.address.unique())
    if selected.isna().any().any() or not (selected.ok == 1).all():
        raise ValueError("Recovery status is absent or failed for an uncovered address")
    if not (selected.exhausted == 1).all():
        raise ValueError("Recovery is truncated; cannot report the recovered sample as complete")
    for address, st in selected.iterrows():
        if len(hist.get(address, [])) != int(st.n_transfers):
            raise ValueError(f"Recovered history/status row count mismatch: {address}")
    g = measure(gap, hist)
    classified = pd.read_csv(ROOT / "results/drain_classified_eth.csv")
    covered = classified[classified.bal_class != "unresolved"].copy()
    # Two distinct freezes can share an address and submission second but have different
    # execution times. Preserve multiplicity as well as interval identity in this gate.
    key = lambda f: collections.Counter(zip(f.address.astype(str).str.lower(),
                                            f.submit_ts.astype(int), f.exec_ts.astype(int)))
    if key(covered) & key(g) or key(covered) + key(g) != key(classified):
        raise ValueError("Covered/recovered rows do not partition the classified freeze population")
    n_cov, d_cov = len(covered), int((covered.win_out > 0).sum())

    n_unc = len(g)
    d_unc = int(g.drained.sum())
    n = n_cov + n_unc
    b = bounds(d_cov, n_cov, n_unc)
    b["assumption"] = "Treats original covered histories as complete; ignores their caps."
    summary = combined_summary(covered, g)
    unknown_capped = summary["capped_rows_with_unknown_mover_status"]
    cap_aware_before = bounds(d_cov, n_cov - unknown_capped, n_unc + unknown_capped)
    rel, notrel = g[g.released == 1], g[g.released == 0]
    out = {
        "uncovered_freezes": n_unc,
        "distinct_addresses": int(g.address.nunique()),
        **recovered_history_counts(g),
        "recovery": {"attempted": int(g.address.nunique()), "failed": 0, "truncated": 0,
                     "request_rows": REQUEST_ROWS,
                     "histories_filling_one_request":
                         int((selected.n_transfers >= REQUEST_ROWS).sum())},
        "covered_freezes": n_cov,
        "covered_drained": d_cov,
        "drained_uncovered": d_unc,
        "share_covered": d_cov / n_cov,
        "share_uncovered": d_unc / n_unc,
        "share_population": (d_cov + d_unc) / n,
        "covered_minus_population_pp": 100 * (d_cov / n_cov - (d_cov + d_unc) / n),
        "no_assumption_bounds_before_recovery": b,
        "cap_aware_bounds_before_recovery": cap_aware_before,
        "mechanism_test": {
            "scope": "recovered subset only; descriptive, not a causal mechanism test",
            "share_uncovered_released": float((rel.drained == 1).mean()),
            "n_uncovered_released": int(len(rel)),
            "share_uncovered_not_released": float((notrel.drained == 1).mean()),
            "n_uncovered_not_released": int(len(notrel)),
            "released_drain_more": bool((rel.drained == 1).mean()
                                        > (notrel.drained == 1).mean()),
        },
        "balance_recovered": {
            "aggregate_at_submission_usd": float(g.bal_at_sub.clip(lower=0).sum()),
            "freezes_with_balance_over_1usd": int((g.bal_at_sub > 1).sum()),
            "aggregate_in_window_outflow_usd": float(g.win_out.sum()),
        },
        "drained_uncovered_detail": {
            "released": int(g.loc[g.drained == 1, "released"].sum()),
            "burned": int(g.loc[g.drained == 1, "burned"].sum()),
        },
        "outflow_summary": summary,
    }
    g.to_csv(ROOT / "results/eth_coverage_gap_recovered.csv", index=False)
    with open(ROOT / "results/eth_coverage_gap_recovered.json", "w") as f:
        json.dump(out, f, indent=1)

    print("[done] results/eth_coverage_gap_recovered.{csv,json}")
    print(f"  uncovered freezes recovered: {n_unc} over {out['distinct_addresses']} "
          f"addresses ({out['addresses_with_no_usdt_history_ever']} have no USDT "
          f"transfer ever)")
    print(f"  drain share  covered {100*out['share_covered']:.3f}%  "
          f"uncovered {100*out['share_uncovered']:.3f}%  "
          f"combined observed {100*out['share_population']:.3f}%")
    print(f"  bounds before recovery, conditional on covered completeness: "
          f"[{100*b['lower']:.3f}%, {100*b['upper']:.3f}%], "
          f"width {100*b['width']:.1f} pp")
    after = summary["incidence_bounds_after_recovery"]
    print(f"  cap-aware incidence bounds after recovery: "
          f"[{100*after['lower']:.3f}%, {100*after['upper']:.3f}%]")
    print(f"  descriptive recovered subset: released move "
          f"{100*out['mechanism_test']['share_uncovered_released']:.3f}% vs not-released "
          f"{100*out['mechanism_test']['share_uncovered_not_released']:.3f}% "
          f"-> released drain "
          f"{'MORE' if out['mechanism_test']['released_drain_more'] else 'less'}")
    print(f"  balance recovered: "
          f"${out['balance_recovered']['aggregate_at_submission_usd']/1e6:,.2f}M over "
          f"{out['balance_recovered']['freezes_with_balance_over_1usd']} freezes >$1")


if __name__ == "__main__":
    main()

"""Join multisig events + payloads to build per-blocking record:
  chain, txId, target_address, submission_ts, execution_ts, window_seconds,
  signers, executed, period (pre/post)
Output: data/{eth,tron}_blockings.csv
"""
import csv, sys, json
from pathlib import Path
from collections import defaultdict
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent

# selectors of interest on USDT contract
SEL_ADD = "0x0ecb93c0"   # addBlackList(address)
SEL_REM = "0xe4997dc5"   # removeBlackList(address)
SEL_DESTROY = "0xf3bdc228"  # destroyBlackFunds(address)

ARTICLE_PIVOT_TS = 1746057600  # 2025-05-01 UTC

def build(chain):
    print(f"\n== {chain.upper()} ==")
    ev = pd.read_csv(ROOT / f"data/{chain}_multisig_events.csv")
    pl = pd.read_csv(ROOT / f"data/{chain}_multisig_payloads.csv")
    pl["selector"] = pl["selector"].fillna("").str.lower()
    pl_map = pl.set_index("txId")[["destination","selector","targetAddr","executed"]].to_dict(orient="index")

    usdt_addr_lc = {
        "eth":  "0xdac17f958d2ee523a2206206994597c13d831ec7",
        "tron": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t".lower(),
    }[chain]

    # required confirmations
    required = 3 if chain == "eth" else 2

    rows = []
    grp = ev.groupby("transactionId")
    for txid, g in grp:
        g = g.sort_values(["blockNumber","logIndex"])
        info = pl_map.get(int(txid))
        if not info: continue
        dest_lc = str(info["destination"]).lower()
        if dest_lc != usdt_addr_lc: continue
        sel = info["selector"]
        if sel not in (SEL_ADD, SEL_REM, SEL_DESTROY): continue
        action = {SEL_ADD: "addBlackList", SEL_REM: "removeBlackList", SEL_DESTROY: "destroyBlackFunds"}[sel]
        sub = g[g["event"]=="Submission"]
        if sub.empty: continue
        sub_ts = int(sub.iloc[0]["timestamp"])
        confirms = g[g["event"].isin(["Submission","Confirmation"])].sort_values(["blockNumber","logIndex"])
        # Submission counts as 1 implicit confirmation by submitter
        threshold_ts = None
        # collect distinct signers (Submission has none; need from tx data, but for window purposes use confirmation count)
        # NB: Gnosis-classic Submission auto-confirms by msg.sender — but the contract emits Confirmation as well.
        # So count of Confirmation events alone reaches `required`.
        confirms_only = g[g["event"]=="Confirmation"].sort_values(["blockNumber","logIndex"])
        if len(confirms_only) >= required:
            threshold_ts = int(confirms_only.iloc[required-1]["timestamp"])
        signers = sorted({s for s in confirms_only["signer"].dropna() if s and s != "nan"})
        exe = g[g["event"]=="Execution"]
        exe_ts = int(exe.iloc[0]["timestamp"]) if not exe.empty else None
        rows.append({
            "chain":          chain,
            "txId":           int(txid),
            "action":         action,
            "target":         info["targetAddr"],
            "submission_ts":  sub_ts,
            "threshold_ts":   threshold_ts,
            "execution_ts":   exe_ts,
            "window_sec":     (threshold_ts - sub_ts) if threshold_ts else None,
            "exec_window_sec":(exe_ts - sub_ts) if exe_ts else None,
            "signers":        ";".join(signers),
            "n_confirmations":len(confirms_only),
            "executed":       bool(info["executed"]),
            "period":         "post" if sub_ts >= ARTICLE_PIVOT_TS else "pre",
        })
    out = ROOT / f"data/{chain}_blockings.csv"
    pd.DataFrame(rows).to_csv(out, index=False)
    print(f"  saved -> {out}  ({len(rows)} rows)")
    return rows

if __name__ == "__main__":
    for c in ("eth", "tron"):
        try:
            build(c)
        except FileNotFoundError as e:
            print(f"  skip {c}: {e}")

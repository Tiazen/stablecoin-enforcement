"""Generate summary tables in CSV form for the article appendix."""
import sys
from pathlib import Path
import pandas as pd
import numpy as np
ROOT = Path(__file__).resolve().parent.parent

OUT = ROOT/"data/summary"
OUT.mkdir(exist_ok=True)

def fmt_secs_to_hm(s):
    s=int(s); h=s//3600; m=(s%3600)//60
    if h>=24: return f"{h//24}d{h%24}h"
    return f"{h}h{m:02d}m"

# Per-chain per-period window summary
rows=[]
for chain in ("eth","tron"):
    bl = pd.read_csv(ROOT/f"data/{chain}_blockings.csv")
    bl["window_h"] = bl["exec_window_sec"]/3600
    for action in ("addBlackList","removeBlackList","destroyBlackFunds"):
        sub = bl[bl.action==action]
        for period in ("pre","post","all"):
            seg = sub if period=="all" else sub[sub.period==period]
            if seg.empty: continue
            v = seg["window_h"].dropna()
            rows.append({
                "chain": chain.upper(),
                "action": action,
                "period": period,
                "n": len(seg),
                "median_h": round(v.median(),2),
                "mean_h": round(v.mean(),2),
                "p90_h": round(v.quantile(.9),2),
                "p99_h": round(v.quantile(.99),2),
                "max_h": round(v.max(),2),
                "median_hm": fmt_secs_to_hm(v.median()*3600) if len(v) else "",
                "mean_hm": fmt_secs_to_hm(v.mean()*3600) if len(v) else "",
            })
pd.DataFrame(rows).to_csv(OUT/"window_stats_by_action.csv", index=False)

# ETH drained (insider) summary by period and window-bucket
bal = pd.read_csv(ROOT/"data/eth_balances.csv")
bl  = pd.read_csv(ROOT/"data/eth_blockings.csv").set_index("txId")
bal["exec_window_h"] = bal["txId"].map(bl["exec_window_sec"])/3600
bal["period"]        = bal["txId"].map(bl["period"])
buckets = pd.cut(bal["exec_window_h"], bins=[0,0.5,4,24,1000],
                 labels=["<30m","30m-4h","4-24h",">1d"])
bal["bucket"] = buckets
d = bal[bal.drained]
piv = d.groupby(["bucket","period"]).agg(n=("outflow","count"), sum_usdt=("outflow","sum")).fillna(0)
piv["sum_m"] = (piv["sum_usdt"]/1e6).round(3)
piv.to_csv(OUT/"eth_drained_by_bucket.csv")

# Top 20 drained ETH cases (overall)
top = bal[bal.drained].sort_values("outflow", ascending=False).head(20).copy()
top["date"] = pd.to_datetime(top["txId"].map(bl["submission_ts"]), unit="s", utc=True).dt.strftime("%Y-%m-%d %H:%M")
top["window_hm"] = top["exec_window_h"].apply(lambda h: fmt_secs_to_hm(h*3600) if not pd.isna(h) else "")
top["bal_sub_m"] = (top["bal_sub"]/1e6).round(3)
top["outflow_m"] = (top["outflow"]/1e6).round(3)
top["explorer"] = top["target"].apply(lambda a: f"https://etherscan.io/address/{a}")
top[["date","target","window_hm","bal_sub_m","outflow_m","sub_block","exe_block","period","explorer"]] \
    .to_csv(OUT/"top_eth_drained.csv", index=False)

# Monthly addBlackList counts
for chain in ("eth","tron"):
    f = ROOT/f"data/{chain}_blockings.csv"
    df = pd.read_csv(f)
    df["dt"] = pd.to_datetime(df["submission_ts"], unit="s", utc=True)
    df["month"] = df["dt"].dt.to_period("M").astype(str)
    a = df[df.action=="addBlackList"].groupby("month").size().rename("addBlackList")
    r = df[df.action=="removeBlackList"].groupby("month").size().rename("removeBlackList")
    de = df[df.action=="destroyBlackFunds"].groupby("month").size().rename("destroyBlackFunds")
    out = pd.concat([a,r,de],axis=1).fillna(0).astype(int)
    out.to_csv(OUT/f"{chain}_actions_per_month.csv")

# Destroyed amounts per month
for chain in ("eth","tron"):
    f = ROOT/f"data/{chain}_blacklist_events.csv"
    if not f.exists(): continue
    df = pd.read_csv(f)
    df = df[df.event=="DestroyedBlackFunds"].copy()
    df["amount_usdt"] = pd.to_numeric(df["amount_usdt"], errors="coerce")
    df["dt"] = pd.to_datetime(df["timestamp"], unit="s", utc=True)
    df["month"] = df["dt"].dt.to_period("M").astype(str)
    out = df.groupby("month")["amount_usdt"].agg(["count","sum"]).rename(columns={"count":"events","sum":"total_usdt"})
    out["total_m_usdt"] = (out["total_usdt"]/1e6).round(2)
    out.to_csv(OUT/f"{chain}_destroyed_per_month.csv")

print("summary tables saved to", OUT)

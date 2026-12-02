"""Shared helpers — endpoints, JSON-RPC client, block timestamp utilities."""
import os, time, requests
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

QN_ETH    = os.environ["QUIKNODE_API_KEY_ETH"].rstrip("/")
QN_TRON   = os.environ["QUIKNODE_API_KEY_TRON"].rstrip("/")
NN_KEY    = os.environ["NOWNODES_API_KEY"]
TRONGRID  = os.environ["TRONGRIN_API_KEY"]

NN_ETH    = "https://eth.nownodes.io"
NN_TRON   = "https://trx.nownodes.io"
TG_BASE   = "https://api.trongrid.io"

NN_HEADERS = {"api-key": NN_KEY}
TG_HEADERS = {"TRON-PRO-API-KEY": TRONGRID}

# --- USDT contracts ---
USDT_ETH       = "0xdAC17F958D2ee523a2206206994597C13D831ec7"
USDT_TRON_B58  = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

# --- multisig owners ---
MS_ETH         = "0xC6CDE7C39eB2f0F0095F41570af89eFC2C1Ea828"
MS_TRON_B58    = "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"

# --- event topics ---
TOPIC = {
    "AddedBlackList":     "0x42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc",
    "RemovedBlackList":   "0xd7e9ec6e6ecd65492dce6bf513cd6867560d49544421d0783ddf06e76c24470c",
    "DestroyedBlackFunds":"0x61e6e66b0d6339b2980aecc6ccc0039736791f0ccde9ed512e789a7fbdd698c6",
    "Submission":         "0xc0ba8fe4b176c1714197d43b9cc6bcf797a4a7461c5fe8d0ef6e184ae7601e51",
    "Confirmation":       "0x4a504a94899432a9846e1aa406dceb1bcfd538bb839071d49d1e5e23f5be30ef",
    "Execution":          "0x33e13ecb54c3076d8e8bb8c2881800a4d972b792045ffae98fdf46df365fed75",
    "ExecutionFailure":   "0x526441bb6c1aba3c9a4a6ca1d6545da9c2333c8c48343ef398eb858d72b79236",
    "Revocation":         "0xf6a317157440607f36269043eb55f1287a5a19ba2216afeab88cd46cbcfb88e9",
}

def jrpc(url, method, params, headers=None, retries=5, timeout=120):
    """JSON-RPC with automatic chunk-halving on timeout for eth_getLogs."""
    err = None
    for i in range(retries):
        try:
            r = requests.post(url, json={"jsonrpc":"2.0","id":1,"method":method,"params":params},
                              headers=headers or {}, timeout=timeout)
            j = r.json()
            if "error" in j:
                raise RuntimeError(j["error"])
            return j["result"]
        except Exception as e:
            err = e
            time.sleep(1.0 + 1.5 * i)
    raise err

def jrpc_batch(url, calls, headers=None, batch=200, timeout=120, throttle=0.0):
    """calls: list of (method, params).  Returns list of results in input order.

    throttle: minimum seconds between batches (rate limiting helper).
    Halves batch size on persistent rate-limit errors.
    """
    out = [None] * len(calls)
    i = 0
    while i < len(calls):
        chunk = calls[i:i+batch]
        body = [{"jsonrpc":"2.0","id":j,"method":m,"params":p} for j,(m,p) in enumerate(chunk)]
        ok = False
        for attempt in range(6):
            try:
                r = requests.post(url, json=body, headers=headers or {}, timeout=timeout)
                arr = r.json()
                if not isinstance(arr, list):
                    raise RuntimeError(f"unexpected response: {arr}")
                rate_limited = False
                for item in arr:
                    if "error" in item:
                        msg = str(item["error"])
                        if "limit reached" in msg or "rate limit" in msg.lower() or "-32007" in msg:
                            rate_limited = True
                            break
                        raise RuntimeError(item["error"])
                if rate_limited:
                    raise RuntimeError("rate-limited")
                for item in arr:
                    out[i + item["id"]] = item["result"]
                ok = True
                break
            except Exception as e:
                if "rate" in str(e).lower() or "-32007" in str(e):
                    if batch > 5:
                        batch = max(batch // 2, 5)
                    time.sleep(2.0 + attempt)
                else:
                    if attempt == 5: raise
                    time.sleep(1.5 ** attempt)
        if not ok:
            raise RuntimeError("batch failed after retries")
        i += len(chunk)
        if throttle > 0:
            time.sleep(throttle)
    return out

def get_logs_safe(url, headers, params, chunk=200_000, timeout=60):
    """eth_getLogs split into chunks; halves on timeout. params must contain hex from/to and address/topics."""
    fb = int(params["fromBlock"], 16)
    tb = int(params["toBlock"], 16)
    out = []
    cur = fb
    while cur <= tb:
        end = min(cur + chunk - 1, tb)
        sub = dict(params)
        sub["fromBlock"] = hex(cur)
        sub["toBlock"]   = hex(end)
        try:
            logs = jrpc(url, "eth_getLogs", [sub], headers, retries=2, timeout=timeout)
            out.extend(logs)
            cur = end + 1
        except Exception as e:
            if chunk <= 5000:
                raise
            chunk = max(chunk // 2, 5000)
            print(f"   timeout, halving chunk -> {chunk}")
    return out

def eth_block_for_ts(ts, head=None):
    """Binary search ETH block whose timestamp >= ts."""
    if head is None:
        head = int(jrpc(NN_ETH, "eth_blockNumber", [], NN_HEADERS), 16)
    lo, hi = 1, head
    while lo < hi:
        mid = (lo + hi) // 2
        b = jrpc(NN_ETH, "eth_getBlockByNumber", [hex(mid), False], NN_HEADERS)
        if int(b["timestamp"], 16) < ts:
            lo = mid + 1
        else:
            hi = mid
    return lo

def tron_block_for_ts(ts):
    """Binary search Tron block whose ms-timestamp >= ts*1000."""
    head_b = requests.get(f"{TG_BASE}/wallet/getnowblock", headers=TG_HEADERS, timeout=30).json()
    head_n = head_b["block_header"]["raw_data"]["number"]
    lo, hi = 1, head_n
    while lo < hi:
        mid = (lo + hi) // 2
        b = requests.post(f"{TG_BASE}/wallet/getblockbynum", json={"num": mid},
                          headers=TG_HEADERS, timeout=30).json()
        bts = b["block_header"]["raw_data"]["timestamp"] // 1000
        if bts < ts:
            lo = mid + 1
        else:
            hi = mid
        time.sleep(0.05)
    return lo

# Timestamps for our analysis window
TS_START   = 1714521600  # 2024-05-01 00:00 UTC
TS_PIVOT   = 1746057600  # 2025-05-01 00:00 UTC (article publication ~ this date)
TS_END     = 1778284800  # 2026-05-09 00:00 UTC

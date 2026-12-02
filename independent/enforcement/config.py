"""Paths, snapshot cutoffs, contract addresses and analysis constants."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
DERIVED = DATA / "derived"
AUTHORITY = DATA / "authority"
OUTPUTS = ROOT / "outputs"
TABLES = OUTPUTS / "tables"
FIGURES = OUTPUTS / "figures"


def load_env() -> None:
    """Load ROOT/.env without python-dotenv's stack inspection (breaks under stdin)."""
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


ETH_CUTOFF_BLOCK = 25_941_326
ISSUER_CUTOFF_BLOCK = 25_940_894
LIFECYCLE_CUTOFF = datetime(2026, 9, 8, 21, 50, 21, tzinfo=timezone.utc)
LIFECYCLE_CUTOFF_TS = int(LIFECYCLE_CUTOFF.timestamp())
ETH_CUTOFF_TS = 1_788_975_131
TRON_CUTOFF_TS = LIFECYCLE_CUTOFF_TS

ETH_CHAINID = 1
ETH_USDT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
ETH_WALLET = "0xc6cde7c39eb2f0f0095f41570af89efc2c1ea828"

TRON_USDT_B58 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
TRON_WALLET_B58 = "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"

FORECAST_HORIZON_S = 30 * 86400
TRAIN_WINDOW_DAYS = 365
ROLLING_PERIOD_DAYS = 90
ROLLING_PERIODS = 4
BOOTSTRAP_REPS = 2000
BOOTSTRAP_BLOCK_DAYS = (7, 28)
BOOTSTRAP_SEED = 20260910
SCORE_FLOOR_S = 1.0
BIN_WIDTHS = {"eth": (1, 12, 60), "tron": (1, 3, 60)}
NOMINAL_BIN = {"eth": 12, "tron": 3}
RATE_BOUNDS = (1e-12, 1e3)
SHAPE_BOUNDS = (1e-4, 1e4)
DEADLINES_S = (3600, 86400)
PLACEBO_WEEKS = 52
PLACEBO_BIN_EDGES_S = (0, 15 * 60, 3600, 6 * 3600, 24 * 3600)
PLACEBO_WEIGHTS = (1.5, 0.5, -0.5, -1.5)
MATCH_SEED = "A"

"""Command-line interface.

    python -m enforcement {fetch,analyze,verify,all,manifest}
"""
from __future__ import annotations

import importlib
import json
import sys
import time

from .config import DATA, OUTPUTS, RAW
from .io import sha256_file

FETCH = [
    "enforcement.fetch.eth",
    "enforcement.fetch.tron",
    "enforcement.fetch.tron_order",
    "enforcement.fetch.issuers",
    "enforcement.fetch.authority",
    "enforcement.fetch.eth_outflow",
]

ANALYZE = [
    "enforcement.analysis.census",
    "enforcement.analysis.audit",
    "enforcement.analysis.batching",
    "enforcement.analysis.forecast",
    "enforcement.analysis.rolling_figure",
    "enforcement.analysis.outflow",
    "enforcement.analysis.placebo",
    "enforcement.analysis.lifecycle_cif",
    "enforcement.analysis.conditional",
]


def _run(mods: list[str], entry: str) -> list[str]:
    failed = []
    for m in mods:
        t = time.time()
        print(f"--> {m}", flush=True)
        try:
            getattr(importlib.import_module(m), entry)()
            print(f"    ok ({time.time() - t:.0f}s)")
        except FileNotFoundError as e:
            print(f"    SKIPPED: input missing ({e.filename})")
            failed.append(m)
    return failed


def manifest() -> None:
    files = sorted(p for p in RAW.rglob("*") if p.is_file() and not p.name.startswith("_"))
    files += sorted((DATA / "authority").glob("*.json"))
    out = {str(p.relative_to(DATA)).replace("\\", "/"): {"bytes": p.stat().st_size, "sha256": sha256_file(p)}
           for p in files}
    (DATA / "MANIFEST.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(out)} entries to {DATA / 'MANIFEST.json'}")


def check_manifest() -> int:
    """Frozen-input agreement: every listed input must match its hash."""
    path = DATA / "MANIFEST.json"
    if not path.exists():
        print("no data/MANIFEST.json; run `python -m enforcement manifest`")
        return 0
    bad = 0
    for rel, meta in json.loads(path.read_text(encoding="utf-8")).items():
        p = DATA / rel
        if not p.exists():
            print(f"  absent   {rel}")
        elif sha256_file(p) != meta["sha256"]:
            print(f"  CHANGED  {rel}")
            bad += 1
    return bad


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "analyze"
    if cmd in ("fetch", "all"):
        _run(FETCH, "main")
    if cmd in ("analyze", "all"):
        if check_manifest():
            print("WARNING: inputs differ from data/MANIFEST.json")
        OUTPUTS.mkdir(parents=True, exist_ok=True)
        _run(ANALYZE, "run")
    if cmd in ("verify", "analyze", "all"):
        from .verify import main as verify
        return verify()
    if cmd == "manifest":
        manifest()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

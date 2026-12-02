"""Gzipped JSON, file hashes and retried HTTP."""
from __future__ import annotations

import gzip
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import requests


def write_json(path: Path, obj: Any, *, gz: bool | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    gz = path.suffix == ".gz" if gz is None else gz
    data = json.dumps(obj, indent=None if gz else 2, sort_keys=False, default=str)
    if gz:
        with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
            fh.write(data.encode("utf-8"))
    else:
        path.write_text(data + "\n", encoding="utf-8")
    return path


def read_json(path: Path) -> Any:
    path = Path(path)
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def get_json(url: str, *, params: dict | None = None, headers: dict | None = None,
             method: str = "GET", body: Any = None, retries: int = 8,
             delay: float = 0.0, timeout: int = 60) -> Any:
    """HTTP JSON with exponential backoff on network errors, 429 and 5xx."""
    last = None
    safe = _redact(url)
    for attempt in range(retries):
        try:
            if method == "GET":
                r = requests.get(url, params=params, headers=headers, timeout=timeout)
            else:
                r = requests.post(url, params=params, headers=headers, json=body, timeout=timeout)
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}: {r.text[:200]}"
                time.sleep(min(60, 2 ** attempt))
                continue
            if 400 <= r.status_code < 500:
                try:
                    return r.json()
                except ValueError:
                    raise RuntimeError(f"HTTP {r.status_code} from {safe}: {r.text[:200]}") from None
            if delay:
                time.sleep(delay)
            return r.json()
        except (requests.RequestException, ValueError) as e:
            last = type(e).__name__
            time.sleep(min(60, 2 ** attempt))
    raise RuntimeError(f"request failed after {retries} attempts: {safe} :: {last}")


def _redact(url: str) -> str:
    """Scheme and host only: paths and queries may embed API keys."""
    from urllib.parse import urlsplit
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}/..."

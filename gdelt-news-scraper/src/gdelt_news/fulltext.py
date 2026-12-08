"""Full-text fetch: direct request -> trafilatura, Wayback fallback. Resumable, polite per domain.

Raw text is for your own analysis; don't redistribute it.
"""

from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import requests
import trafilatura

WAYBACK = "https://archive.org/wayback/available"


class DomainThrottle:
    """At most one request per `min_delay` seconds to any single host."""

    def __init__(self, min_delay: float):
        self.min_delay = min_delay
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._guard = threading.Lock()

    def wait(self, host: str) -> None:
        with self._guard:
            lock = self._locks.setdefault(host, threading.Lock())
        with lock:
            gap = self.min_delay - (time.monotonic() - self._last.get(host, 0.0))
            if gap > 0:
                time.sleep(gap)
            self._last[host] = time.monotonic()


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def is_paywalled(domain: str, paywalled: tuple[str, ...]) -> bool:
    return any(domain == p or domain.endswith("." + p) for p in paywalled)


def fetch_one(url: str, session: requests.Session, throttle: DomainThrottle, ua: str) -> tuple[str, str | None]:
    """Returns (status, text). status in ok | ok_wayback | failed."""
    host = host_of(url)
    text = None
    try:
        throttle.wait(host)
        r = session.get(url, timeout=15, headers={"User-Agent": ua})
        if r.ok:
            text = trafilatura.extract(r.text)
    except Exception:
        text = None
    if text:
        return "ok", text
    try:
        a = session.get(WAYBACK, params={"url": url}, timeout=15).json()
        snap = a.get("archived_snapshots", {}).get("closest", {}).get("url")
        if snap:
            throttle.wait("web.archive.org")
            text = trafilatura.extract(session.get(snap, timeout=20, headers={"User-Agent": ua}).text)
            if text:
                return "ok_wayback", text
    except Exception:
        pass
    return "failed", None


def _row(url, domain, status, text) -> dict:
    return {
        "url": url,
        "domain": domain,
        "status": status,
        "text": text,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def run(
    urls: pd.DataFrame,
    out_dir: Path,
    *,
    paywalled: tuple[str, ...],
    ua: str,
    workers: int = 16,
    domain_delay: float = 1.0,
    batch: int = 500,
) -> None:
    """`urls` needs a `url` column; `domain` is derived if missing. Writes part-NNNN.parquet files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = sorted(out_dir.glob("part-*.parquet"))
    done = set()
    for p in parts:
        done.update(pd.read_parquet(p, columns=["url"])["url"])
    df = urls.drop_duplicates("url")
    if "domain" not in df:
        df = df.assign(domain=df["url"].map(host_of))
    todo = [(u, d) for u, d in zip(df["url"], df["domain"]) if u not in done]
    print(f"{len(todo)} urls to fetch ({len(done)} already done)")

    throttle = DomainThrottle(domain_delay)
    session = requests.Session()
    n = len(parts)

    def work(item):
        url, domain = item
        if is_paywalled(domain, paywalled):
            return _row(url, domain, "skipped_paywall", None)
        status, text = fetch_one(url, session, throttle, ua)
        return _row(url, domain, status, text)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i in range(0, len(todo), batch):
            rows = list(pool.map(work, todo[i : i + batch]))
            n += 1
            pd.DataFrame(rows).to_parquet(out_dir / f"part-{n:04d}.parquet", index=False)
            ok = sum(r["status"].startswith("ok") for r in rows)
            print(f"  batch {n}: {ok}/{len(rows)} fetched")

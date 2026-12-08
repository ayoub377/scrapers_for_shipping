"""Zero-cost fallback: GDELT DOC 2.0 API (2017-01 onward, max 250 records per call).

No themes or tone, but titles and URLs with no BigQuery involved at all. Resumable:
finished (domain, window) pairs are checkpointed, so you can stop and restart overnight.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"
MAX_RECORDS = 250
MIN_SPAN = timedelta(hours=1)


class DocApiError(RuntimeError):
    pass


def _fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")


class DocApiClient:
    def __init__(self, session=None, delay: float = 5.0, sleep=time.sleep, user_agent: str = "gdelt-news-scraper"):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        self.delay = delay
        self.sleep = sleep
        self._last = 0.0

    def _wait(self) -> None:
        gap = self.delay - (time.monotonic() - self._last)
        if gap > 0:
            self.sleep(gap)
        self._last = time.monotonic()

    def _call(self, domain: str, start: datetime, end: datetime) -> list[dict]:
        params = {
            "query": f"domain:{domain}",
            "mode": "artlist",
            "maxrecords": MAX_RECORDS,
            "format": "json",
            "startdatetime": _fmt(start),
            "enddatetime": _fmt(end),
        }
        for attempt in range(6):
            self._wait()
            r = self.session.get(ENDPOINT, params=params, timeout=60)
            text = r.text.strip()
            if r.status_code == 429 or "limit requests" in text.lower() or r.status_code >= 500:
                self.sleep(min(60, 10 * (attempt + 1)))
                continue
            if not text:
                return []
            try:
                return r.json().get("articles", [])
            except ValueError:
                raise DocApiError(f"non-JSON reply for {domain} {params['startdatetime']}: {text[:200]}")
        raise DocApiError(f"gave up after retries: {domain} {params['startdatetime']}")

    def window(self, domain: str, start: datetime, end: datetime) -> list[dict]:
        """Fetch a window; if it hits the 250 cap, split it in half until it doesn't."""
        arts = self._call(domain, start, end)
        if len(arts) >= MAX_RECORDS and (end - start) > MIN_SPAN:
            mid = start + (end - start) / 2
            mid = mid.replace(microsecond=0)
            return self.window(domain, start, mid) + self.window(domain, mid, end)
        return arts


def weekly_windows(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    out, cur = [], start
    while cur < end:
        out.append((cur, min(cur + timedelta(days=7), end)))
        cur += timedelta(days=7)
    return out


def collect(client: DocApiClient, domains, start: datetime, end: datetime, out_dir: Path) -> Path:
    """Loop domain x week, appending to JSONL, then consolidate to a deduped Parquet."""
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl, done_path = out_dir / "articles.jsonl", out_dir / "_done.txt"
    done = set(done_path.read_text().split("\n")) if done_path.exists() else set()
    wins = weekly_windows(start, end)
    todo = [(d, w) for d in domains for w in wins if f"{d}|{_fmt(w[0])}" not in done]
    print(f"{len(todo)} calls left (~{len(todo) * client.delay / 3600:.1f} h at {client.delay:.0f}s/call, more if windows split)")
    with jsonl.open("a", encoding="utf-8") as out, done_path.open("a") as ck:
        for i, (domain, (ws, we)) in enumerate(todo, 1):
            for a in client.window(domain, ws, we):
                out.write(json.dumps({"domain": domain, **a}, ensure_ascii=False) + "\n")
            out.flush()
            ck.write(f"{domain}|{_fmt(ws)}\n")
            ck.flush()
            if i % 25 == 0:
                print(f"  {i}/{len(todo)}")
    return consolidate(jsonl, out_dir / "articles.parquet")


def consolidate(jsonl: Path, parquet: Path) -> Path:
    if not jsonl.exists():
        raise SystemExit(f"nothing collected yet: {jsonl} missing")
    df = pd.read_json(jsonl, lines=True, dtype=False)
    df = df.drop_duplicates(subset="url")
    if "seendate" in df:
        df["seen_utc"] = pd.to_datetime(df["seendate"], format="%Y%m%dT%H%M%SZ", utc=True, errors="coerce")
        df["gkg_ts"] = df["seen_utc"].dt.strftime("%Y%m%d%H%M%S").astype("Int64")
    df.to_parquet(parquet, index=False)
    return parquet

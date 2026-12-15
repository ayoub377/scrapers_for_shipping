"""Cleaning step: raw topic extract -> one tidy headline table.

Input is the `gkg_topic` parquets from `extract --topic` (columns gkg_ts, domain, url, tone,
title, tier). Pure pandas, no BigQuery, free to re-run. Rules, in order:

1. Files that start before TITLES_START are skipped (titles do not exist in GKG before then).
2. Titles: HTML entities decoded, whitespace collapsed. Empty, bot-wall ("StackPath") and
   over-long (page text, not a headline) titles are dropped.
3. Topic re-check with the SQL regexes, except TEU must be upper case in the title. The SQL
   lower-cases everything, so Catalan/Portuguese "teu" ("your") matched as the TEU unit.
   `title_match` marks rows where the title itself matched (False = only the URL slug did).
4. Week assignment with windows.add_week_column (Thu 12:00 UK rule). Weeks the data does not
   fully cover (the first and last partial ones) are dropped.
5. Duplicates: same URL once; same domain + same title in the same week once.
6. `syndicated_domains` counts how many distinct domains ran the same title that week (a
   story-prominence signal, kept instead of deleting the copies).
7. Optional cap of articles per domain per week, strongest and earliest first.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, time, timezone
from pathlib import Path

import pandas as pd

from . import queries
from .windows import UK, add_week_column

TITLES_START = date(2019, 9, 22)
MAX_TITLE_LEN = 300
MIN_TITLE_LEN = 3
JUNK_TITLES = {
    "stackpath", "access denied", "just a moment", "just a moment...", "attention required",
    "attention required! | cloudflare", "page not found", "404 not found", "403 forbidden",
    "error", "untitled", "redirecting", "please wait", "loading",
}

_TEU_UPPER = re.compile(r"(?<![A-Za-z])TEUs?(?![A-Za-z])")  # also matches 24000TEU, not "teu"
_NORM_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_FILE_RANGE = re.compile(r"(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.parquet$")


def _without_teu(terms: list[str]) -> list[str]:
    return [t for t in terms if t != r"teus?"]


def _regexes() -> tuple[re.Pattern, re.Pattern, re.Pattern]:
    strong = queries._alt(_without_teu(queries.TOPIC_STRONG))
    weak = queries._alt(queries.TOPIC_WEAK)
    ctx = queries._alt(_without_teu(queries.TOPIC_CONTEXT))
    return re.compile(strong), re.compile(weak), re.compile(ctx)


def normalise_title(title: str) -> str:
    """Decode entities and collapse whitespace (display form of the headline)."""
    return re.sub(r"\s+", " ", html.unescape(title or "")).strip()


def dedupe_key(title: str) -> str:
    return _NORM_NON_ALNUM.sub(" ", title.lower()).strip()


def topic_tier(title: str, url: str) -> str | None:
    """'strong', 'weak' or None, the SQL rule with TEU made case-sensitive (title only)."""
    strong_re, weak_re, ctx_re = _regexes()
    txt = _NORM_NON_ALNUM.sub(" ", f"{title} {url}".lower())
    teu = bool(_TEU_UPPER.search(title))
    if teu or strong_re.search(txt):
        return "strong"
    if weak_re.search(txt) and ctx_re.search(txt):
        return "weak"
    return None


def title_is_usable(title: str) -> bool:
    if not (MIN_TITLE_LEN <= len(title) <= MAX_TITLE_LEN):
        return False
    return title.lower().strip(" .!|-") not in JUNK_TITLES


def parse_tone(raw: str | None) -> tuple[float | None, int | None]:
    """V2Tone is 'tone,pos,neg,polarity,activity,self,wordcount'; keep tone and word count."""
    if not raw:
        return None, None
    parts = raw.split(",")
    try:
        return float(parts[0]), int(float(parts[-1])) if len(parts) >= 7 else None
    except ValueError:
        return None, None


def file_range(path: Path) -> tuple[date, date] | None:
    m = _FILE_RANGE.search(path.name)
    if not m:
        return None
    return date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))


def select_files(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    """(kept, skipped). Skips files before TITLES_START or without a date range in the name."""
    kept, skipped = [], []
    for p in sorted(paths):
        rng = file_range(p)
        (kept if rng and rng[0] >= TITLES_START else skipped).append(p)
    return kept, skipped


def coverage_of(paths: list[Path]) -> tuple[datetime, datetime]:
    """UTC [start, end) the files cover, from their names (end date exclusive)."""
    ranges = [file_range(p) for p in paths]
    start = min(r[0] for r in ranges)
    end = max(r[1] for r in ranges)
    return (
        datetime.combine(start, time.min, tzinfo=timezone.utc),
        datetime.combine(end, time.min, tzinfo=timezone.utc),
    )


def clean_frame(
    df: pd.DataFrame,
    *,
    coverage: tuple[datetime, datetime] | None = None,
    max_per_domain_week: int = 50,
) -> tuple[pd.DataFrame, dict]:
    """Apply the rules to one frame. Returns (clean, report) where report counts every drop."""
    rep: dict = {"input": len(df)}
    out = df.copy()

    out["title"] = out["title"].fillna("").map(normalise_title)
    keep = out["title"].map(title_is_usable)
    rep["bad_title"] = int((~keep).sum())
    out = out[keep]

    tiers = [topic_tier(t, u) for t, u in zip(out["title"], out["url"])]
    out = out.assign(tier=tiers)
    # False when only the URL slug matched (8% of rows; mixed quality, includes foreign-language hits)
    out["title_match"] = [topic_tier(t, "") is not None for t in out["title"]]
    rep["off_topic"] = int(out["tier"].isna().sum())
    out = out[out["tier"].notna()]

    out = add_week_column(out)
    if coverage is not None:
        c0, c1 = coverage
        wk = pd.to_datetime(out["week_release"])
        # window of release t is [t-7d 12:00 UK, t 12:00 UK); compare in UTC
        end_utc = wk.dt.tz_localize(UK).add(pd.Timedelta(hours=12)).dt.tz_convert("UTC")
        start_utc = end_utc - pd.Timedelta(days=7)
        full = (start_utc >= pd.Timestamp(c0)) & (end_utc <= pd.Timestamp(c1))
        rep["partial_week"] = int((~full).sum())
        out = out[full.values]
    else:
        rep["partial_week"] = 0

    out["key"] = out["title"].map(dedupe_key)
    out["_strong"] = (out["tier"] == "strong").astype(int)
    out = out.sort_values(["_strong", "gkg_ts"], ascending=[False, True], kind="stable")
    before = len(out)
    out = out.drop_duplicates("url")
    rep["dup_url"] = before - len(out)
    before = len(out)
    out = out.drop_duplicates(["domain", "week_release", "key"])
    rep["dup_domain_title_week"] = before - len(out)

    out["syndicated_domains"] = out.groupby(["week_release", "key"])["domain"].transform("nunique").astype("int32")

    if max_per_domain_week > 0:
        rank = out.groupby(["week_release", "domain"], sort=False).cumcount()
        capped = rank >= max_per_domain_week
        rep["capped"] = int(capped.sum())
        out = out[~capped]
    else:
        rep["capped"] = 0

    parsed = out["tone"].map(parse_tone)
    out["tone"] = [p[0] for p in parsed]
    out["word_count"] = pd.array([p[1] for p in parsed], dtype="Int32")
    out["seen_at"] = pd.to_datetime(out["gkg_ts"].astype(str), format="%Y%m%d%H%M%S", utc=True)

    cols = ["week_release", "seen_at", "domain", "title", "url", "tier", "title_match", "tone", "word_count", "syndicated_domains"]
    out = out.sort_values(["week_release", "seen_at", "url"]).reset_index(drop=True)[cols]
    rep["output"] = len(out)
    return out, rep


def clean_files(
    paths: list[Path], *, max_per_domain_week: int = 50
) -> tuple[pd.DataFrame, dict, list[Path]]:
    kept, skipped = select_files(paths)
    if not kept:
        raise FileNotFoundError("no topic parquet files on or after " + TITLES_START.isoformat())
    df = pd.concat([pd.read_parquet(p) for p in kept], ignore_index=True)
    c0, c1 = coverage_of(kept)
    clean, rep = clean_frame(df, coverage=(c0, c1), max_per_domain_week=max_per_domain_week)
    rep["files"] = len(kept)
    rep["coverage"] = (c0.date().isoformat(), c1.date().isoformat())
    return clean, rep, skipped


MIN_DAYS_COVERED = 5  # a week with fewer days of data than this is flagged `thin`


def week_coverage(df: pd.DataFrame) -> pd.DataFrame:
    """One row per release Thursday from first to last, including weeks with no rows at all.

    `days_covered` counts distinct UTC dates with at least one headline (max 7). The topic
    filter yields ~50 rows a day, so a week with fewer than MIN_DAYS_COVERED days means GDELT
    had an outage, not a quiet week: treat its features as missing (NaN), never zero.
    """
    weeks = pd.date_range(min(df["week_release"]), max(df["week_release"]), freq="7D").date
    g = df.groupby("week_release")
    cov = pd.DataFrame({
        "articles": g.size(),
        "domains": g["domain"].nunique(),
        "days_covered": g["seen_at"].apply(lambda s: min(7, s.dt.date.nunique())),
    }).reindex(weeks, fill_value=0)
    cov.index.name = "week_release"
    cov["thin"] = cov["days_covered"] < MIN_DAYS_COVERED
    return cov.reset_index()

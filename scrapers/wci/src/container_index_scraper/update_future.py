"""
Add each new Drewry WCI week (from 10 Dec 2026 on) to data/raw/wci/wci-futur.csv.

Usage (from scrapers/wci):
    uv run python -m container_index_scraper.update_future

Safe to run as often as you like: one row per Thursday, no duplicates. A run
also picks up weeks missed earlier.

AKShare comes first. Composite or Shanghai-Rotterdam values it lacks are read
from the Drewry reports on Hellenic Shipping News (WordPress API), and marked
"scraped" in the _source columns. AKShare replaces them if it has them later.

Exit code is 1 while the latest Thursday is still not fully in the file.
"""

import re
import sys
from datetime import date, timedelta

import pandas as pd
from bs4 import BeautifulSoup

from container_index_scraper.crawl_ci import SITE, extract, get, normalize
from container_index_scraper.test_akshare import DATA_DIR, SYMBOLS, col_name, fetch_all

START = pd.Timestamp("2026-12-10")
OUT = DATA_DIR / "wci-futur.csv"
COLS = [col_name(s) for s in SYMBOLS]
TARGETS = ["composite", "shanghai_rotterdam"]
SOURCES = [c + "_source" for c in TARGETS]


def to_thursday(dates):
    """Move off-day dates to their Thursday (Mon-Wed forward, Fri-Sun back)."""
    shift = (6 - dates.dt.day_of_week) % 7 - 3
    return dates + pd.to_timedelta(shift, unit="D")


def merge(old, new):
    """One row per Thursday. New values win; an empty new value keeps the old one."""
    new = new.assign(date=to_thursday(new.date))
    both = pd.concat([old, new[new.date >= START]], ignore_index=True)
    # last() takes the last non-empty value in each column
    out = both.groupby("date", as_index=False).last()
    # drop columns AKShare has never filled, and weeks with no value at all
    out = out.reindex(columns=["date"] + [c for c in COLS + SOURCES if c in out.columns])
    values = [c for c in out.columns if c in COLS]
    return out.dropna(how="all", subset=values).sort_values("date")


def mark_akshare(df):
    for c in TARGETS:
        if c in df.columns:
            df[c + "_source"] = df[c].notna().map({True: "akshare", False: None})
    return df


def missing_weeks(out, today):
    """Thursdays since START without both target values."""
    weeks = pd.date_range(START, latest_thursday(today), freq="W-THU")
    have = out.dropna(subset=[c for c in TARGETS if c in out.columns])
    if not set(TARGETS) <= set(out.columns):
        have = out.iloc[:0]
    return [w for w in weeks if w not in set(have.date)]


def scrape_wp(since):
    """WCI reports published on Hellenic Shipping News from `since` on."""
    r = get(f"{SITE}/wp-json/wp/v2/posts", params={
        "search": "World Container Index", "after": f"{since:%Y-%m-%d}T00:00:00",
        "per_page": 100, "_fields": "date,link,title,content"})
    if r is None:
        print("  WordPress API: request failed")
        return []
    rows = []
    for post in r.json():
        title = BeautifulSoup(post["title"]["rendered"], "lxml").get_text()
        if (not re.search(r"Container Index|\bWCI\b", title, re.I)
                or re.search(r"Intra.?Asia", title, re.I)):  # a different index
            continue
        row = extract(post["content"]["rendered"], normalize(post["link"]),
                      post["date"][:10])
        # "check" = the sentence mixes routes, so the number can't be trusted
        if row["rotterdam_flag"]:
            row["shanghai_rotterdam_usd_40ft"] = ""
        print(f"  {row['assessment_date']} comp={row['composite_usd_40ft']} "
              f"rtm={row['shanghai_rotterdam_usd_40ft']}  {row['url']}")
        rows.append(row)
    return rows


def fill(out, rows, weeks):
    """Put scraped values into the empty target cells of the missing weeks."""
    out = out.set_index("date").reindex(columns=[
        c for c in COLS + SOURCES if c in out.columns or c in TARGETS + SOURCES])
    out[SOURCES] = out[SOURCES].astype(object)
    for row in rows:
        if not row["assessment_date"]:
            continue
        week = to_thursday(pd.Series([pd.Timestamp(row["assessment_date"])]))[0]
        if week not in weeks:
            continue
        for c in TARGETS:
            value = row[c + "_usd_40ft"]
            if value != "" and (week not in out.index or pd.isna(out.at[week, c])):
                out.loc[week, c] = value
                out.loc[week, c + "_source"] = "scraped"
    return out.sort_index().rename_axis("date").reset_index()


def latest_thursday(today):
    return today - timedelta(days=(today.weekday() - 3) % 7)


def main():
    old = (pd.read_csv(OUT, parse_dates=["date"]) if OUT.exists()
           else pd.DataFrame({"date": pd.Series(dtype="datetime64[ns]")}))

    print("Fetching from AKShare...")
    try:
        new = mark_akshare(fetch_all())
    except Exception as e:  # AKShare down: the fallback must still run
        print(f"  AKShare failed: {e.__class__.__name__}: {e}")
        new = old.iloc[:0]
    out = merge(old, new)

    weeks = missing_weeks(out, date.today())
    if weeks:
        print(f"\nAKShare lacks {len(weeks)} week(s); trying Hellenic Shipping News...")
        out = fill(out, scrape_wp(weeks[0]), weeks)

    tmp = OUT.with_suffix(".tmp")
    out.to_csv(tmp, index=False, date_format="%Y-%m-%d")
    tmp.replace(OUT)
    print(f"\n{OUT}: {len(out)} weeks ({len(out) - len(old)} new)")

    weeks = missing_weeks(out, date.today())
    if weeks:
        print("Still incomplete:", ", ".join(f"{w:%Y-%m-%d}" for w in weeks))
        sys.exit(1)


if __name__ == "__main__":
    main()

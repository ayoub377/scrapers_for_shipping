"""
Check a crawled WCI file and mark which values to trust, re-read or fill.

Usage:
    python check_wci.py wci_weekly.csv                     # one file
    python check_wci.py wci_weekly.csv wci_old.csv         # merge several crawls first

Writes:
    wci_weekly_checked.csv   all weeks, with rotterdam_status / composite_status columns
                             (this is the input for ocr_tables.py)
    wci_to_verify.csv        only the rows that need the table image or a look
    wci_missing_weeks.csv    Thursdays with no report at all

Checks:
  * Rotterdam: the ratio Shanghai-Rotterdam / composite moves slowly from week
    to week. A value more than 15% off the local median ratio (9-week window)
    is probably another route's number that the regex grabbed -> 'verify'.
  * Composite: its week-on-week change is compared with the % in the article
    headline ("...-up-4-last-week"). More than 1.5 points apart -> 'verify'.
  * Rotterdam values the crawler flagged 'check' (sentence mixes routes) -> 'verify'.
  * Missing Rotterdam -> 'missing_need_ocr'.
"""

import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).resolve().parents[4] / "data" / "raw" / "wci"


def slug_pct(url):
    """Week-on-week % from the article's URL slug, e.g. 'down-2-7' -> -2.7."""
    s = str(url).rstrip("/").split("/")[-1]
    m = re.search(r"(up|down|increased|rises|rose|falls|fell|decreased|retreated)"
                  r"-(?:by-)?(\d+)(?:-(\d))?(?!\d)", s)
    if not m:
        return np.nan
    v = float(m.group(2) + ("." + m.group(3) if m.group(3) else ""))
    if v > 60 or re.search(r"(year|than|versus|since)", s[m.end():m.end() + 25]):
        return np.nan  # year-on-year figures, not weekly
    return -v if m.group(1) in ("down", "falls", "fell", "decreased", "retreated") else v


def main(paths):
    frames = []
    for i, p in enumerate(paths):
        f = pd.read_csv(p)
        f["source_rank"] = i  # earlier files win when two crawls have the same week
        frames.append(f)
    df = pd.concat(frames, ignore_index=True)
    df["assessment_date"] = pd.to_datetime(df["assessment_date"], errors="coerce")
    df = df.dropna(subset=["assessment_date"])
    df = df[df.composite_usd_40ft.notna()]  # drops non-WCI posts (e.g. FBX articles)

    # one row per week. Rank the rows of a week: a Rotterdam value first, then a date
    # read from the text, then file order (first file on the command line wins).
    df["has_rtm"] = df.shanghai_rotterdam_usd_40ft.notna()
    df["text_date"] = df["date_source"].eq("text") if "date_source" in df else False
    df = df.sort_values(["assessment_date", "has_rtm", "text_date", "source_rank"],
                        ascending=[True, False, False, True])
    # Combine instead of discarding: each column takes the best-ranked non-empty value
    # of that week, and table images from ALL rows are kept.
    imgs = (df.groupby("assessment_date")["table_images"]
              .agg(lambda s: " ".join(dict.fromkeys(" ".join(s.dropna().astype(str)).split()))))
    n_rows = df.groupby("assessment_date").size().rename("n_sources")
    df = df.groupby("assessment_date", as_index=False).first()
    df["table_images"] = df.assessment_date.map(imgs).replace("", np.nan)
    df["n_sources"] = df.assessment_date.map(n_rows)
    c, r = df.composite_usd_40ft, df.shanghai_rotterdam_usd_40ft

    # --- Rotterdam check
    ratio = r / c
    med = ratio.rolling(9, center=True, min_periods=3).median()
    dev = ratio / med - 1
    df["rotterdam_status"] = "ok"
    df.loc[r.isna(), "rotterdam_status"] = "missing_need_ocr"
    df.loc[r.notna() & (dev.abs() > 0.15), "rotterdam_status"] = "verify"
    # the crawler flags sentences that mix Rotterdam with another route: re-read
    # those from the table too (a few cents, and it catches errors the ratio misses)
    if "rotterdam_flag" in df.columns:
        df.loc[r.notna() & df.rotterdam_flag.eq("check"), "rotterdam_status"] = "verify"

    # --- Composite check against the headline %
    df["composite_status"] = "ok"
    gap = df.assessment_date.diff().dt.days
    calc = c.pct_change() * 100
    title = df.url.map(slug_pct)
    bad = (gap == 7) & title.notna() & ((calc - title).abs() > 1.5)
    df.loc[bad, "composite_status"] = "verify"

    # --- Missing Thursdays
    cal = pd.date_range(df.assessment_date.min(), df.assessment_date.max(), freq="W-THU")
    missing = sorted(set(cal) - set(df.assessment_date))

    cols = ["assessment_date", "composite_usd_40ft", "composite_status",
            "shanghai_rotterdam_usd_40ft", "rotterdam_status", "date_source",
            "table_images", "url"]
    out = df[[k for k in cols if k in df.columns]].copy()
    out["assessment_date"] = out.assessment_date.dt.date
    out.to_csv(DATA_DIR / "wci_weekly_checked.csv", index=False)
    todo = out[(out.rotterdam_status != "ok") | (out.composite_status != "ok")]
    todo.to_csv(DATA_DIR / "wci_to_verify.csv", index=False)
    pd.DataFrame({"missing_week": [d.date() for d in missing]}).to_csv(
        DATA_DIR / "wci_missing_weeks.csv", index=False)

    print(f"weeks: {len(out)}  ({out.assessment_date.min()} -> {out.assessment_date.max()})")
    print("Rotterdam:", out.rotterdam_status.value_counts().to_dict())
    print("Composite:", out.composite_status.value_counts().to_dict())
    print(f"missing weeks: {len(missing)}")
    print("wrote wci_weekly_checked.csv, wci_to_verify.csv, wci_missing_weeks.csv")


if __name__ == "__main__":
    main(sys.argv[1:] or [DATA_DIR / "wci_hellenic.csv"])
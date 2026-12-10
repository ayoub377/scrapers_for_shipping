"""
Get every Drewry WCI series through AKShare (Drewry's own Infogram chart data),
merge them on date, check them, and cross-check against your scraped series.

Usage:
    uv pip install akshare pandas          (or: pip install akshare pandas)
    python wci_akshare.py                                # fetch + merge + check
    python wci_akshare.py --scraped ../../data/raw/wci/wci_weekly_final.csv # also compare and fill gaps

Writes:
    wci_akshare_all_routes.csv   date + composite + the 8 routes (USD per 40ft)
    wci_master.csv               only with --scraped: AKShare first, your scraped
                                 values fill weeks AKShare lacks (incl. pre-2016),
                                 with a source column per value
    wci_compare.csv              only with --scraped: weeks where the two disagree > 1%
"""

import argparse
import time
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parents[4] / "data" / "raw" / "wci"

SYMBOLS = ["composite", "shanghai-rotterdam", "rotterdam-shanghai",
           "shanghai-los angeles", "los angeles-shanghai", "shanghai-genoa",
           "new york-rotterdam", "rotterdam-new york"]


def col_name(symbol):
    """'shanghai-los angeles' -> 'shanghai_los_angeles'"""
    return symbol.replace("-", "_").replace(" ", "_")


def fetch_all():
    import akshare as ak
    merged = None
    for s in SYMBOLS:
        for attempt in range(3):
            try:
                df = ak.index_wci_drewry(symbol=s)
                break
            except Exception as e:
                print(f"  {s}: {e.__class__.__name__}: {e}; retrying...")
                time.sleep(5 * (attempt + 1))
        else:
            print(f"  {s}: FAILED, skipped")
            continue
        df = df.dropna(subset=["date"]).rename(columns={"wci": col_name(s)})
        df["date"] = pd.to_datetime(df["date"])
        df = df.drop_duplicates("date", keep="last")
        print(f"  {s:22s} {len(df):4d} weeks  {df.date.min().date()} -> {df.date.max().date()}")
        merged = df if merged is None else merged.merge(df, on="date", how="outer")
        time.sleep(1)
    return merged.sort_values("date").reset_index(drop=True)


def check(df, cols):
    """Print non-Thursday dates, missing Thursdays and empty values."""
    not_thu = df[df.date.dt.dayofweek != 3]
    if len(not_thu):
        print(f"\n  {len(not_thu)} dates are not Thursdays (first: {not_thu.date.iloc[0].date()})")
    cal = pd.date_range(df.date.min(), df.date.max(), freq="W-THU")
    missing = sorted(set(cal) - set(df.date))
    print(f"\n  Thursdays covered: {len(cal)}, missing from the table: {len(missing)}")
    if missing:
        print("  missing:", ", ".join(str(d.date()) for d in missing[:15]),
              "..." if len(missing) > 15 else "")
    for c in cols:
        n = df[c].isna().sum()
        if n:
            print(f"  {c}: {n} empty values")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scraped", help="your scraped series, e.g. wci_weekly_final.csv")
    args = ap.parse_args()
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    print("Fetching from AKShare...")
    ak_df = fetch_all()
    cols = [c for c in ak_df.columns if c != "date"]
    check(ak_df, cols)
    out = ak_df.copy()
    out["date"] = out.date.dt.date
    out.to_csv(DATA_DIR / "wci_akshare_all_routes.csv", index=False)
    print("\nwrote wci_akshare_all_routes.csv")

    if not args.scraped:
        return

    # ---- compare with the scraped series on the weeks both have
    sc = pd.read_csv(args.scraped, parse_dates=["assessment_date"])
    sc = sc.rename(columns={"assessment_date": "date",
                            "composite_usd_40ft": "composite_scraped",
                            "shanghai_rotterdam_usd_40ft": "shanghai_rotterdam_scraped"})
    sc = sc[["date", "composite_scraped", "shanghai_rotterdam_scraped"]]
    m = ak_df.merge(sc, on="date", how="outer").sort_values("date")

    rows = []
    for a, b in [("composite", "composite_scraped"),
                 ("shanghai_rotterdam", "shanghai_rotterdam_scraped")]:
        both = m[a].notna() & m[b].notna()
        diff = (m[a] - m[b]).abs() / m[a]
        bad = m[both & (diff > 0.01)]
        print(f"\n  {a}: {both.sum()} weeks in both sources, "
              f"{len(bad)} disagree by more than 1%")
        for _, r in bad.iterrows():
            rows.append({"date": r.date.date(), "series": a,
                         "akshare": r[a], "scraped": r[b]})
    pd.DataFrame(rows).to_csv(DATA_DIR / "wci_compare.csv", index=False)

    # ---- master: AKShare first, scraped fills its gaps (and the years before it)
    master = m[["date"]].copy()
    for a, b in [("composite", "composite_scraped"),
                 ("shanghai_rotterdam", "shanghai_rotterdam_scraped")]:
        master[a] = m[a].combine_first(m[b])
        master[a + "_source"] = m[a].notna().map({True: "akshare", False: "scraped"})
        master.loc[master[a].isna(), a + "_source"] = "none"
    for c in cols:  # the other routes: AKShare only
        if c not in ("composite", "shanghai_rotterdam"):
            master[c] = m[c]
    master["date"] = master.date.dt.date
    master.to_csv(DATA_DIR / "wci_master.csv", index=False)

    print("\n  Shanghai-Rotterdam sources in wci_master.csv:",
          master.shanghai_rotterdam_source.value_counts().to_dict())
    print("wrote wci_master.csv and wci_compare.csv")


if __name__ == "__main__":
    main()
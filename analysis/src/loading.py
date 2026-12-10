"""Load the scraped data. Paths are found from this file, so it works from any folder."""

from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parents[2] / "data"
RAW = DATA / "raw"
PROCESSED = DATA / "processed"


def load_wci() -> pd.DataFrame:
    """Regular weekly series. Build it first with: python analysis/src/preprocess.py"""
    return pd.read_csv(PROCESSED / "wci_weekly.csv", parse_dates=["date"])


def load_wci_raw() -> pd.DataFrame:
    return pd.read_csv(RAW / "wci" / "wci_master.csv", parse_dates=["date"])


def load_disasters() -> pd.DataFrame:
    return pd.read_parquet(RAW / "news" / "gdacs" / "weekly.parquet")


def load_news() -> pd.DataFrame:
    files = sorted((RAW / "news" / "gkg").glob("gkg_*.parquet"))
    files = [f for f in files if not f.stem.endswith("_weeks")]
    return pd.concat(map(pd.read_parquet, files), ignore_index=True)

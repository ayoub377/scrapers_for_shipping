"""Turn the cleaned headline table into numeric weekly features that a forecaster can take as covariates.

Input: data/processed/news_headlines.parquet and news_weeks.parquet (from `gdelt-news clean`).
Row t of the output is the release Thursday t and describes the headlines of the week that ENDS at t
(Thu 12:00 UK of t-7 to Thu 12:00 UK of t), so everything in it is known when the WCI of week t is published.

Transformation of a week's headlines:
- only rows whose title matched (title_match), not URL-only matches, and one row per distinct title (syndicated copies removed)
- volume:  log1p(number of distinct headlines)
- tone:    mean GDELT tone, and the share of headlines with negative tone
- tier:    share of headlines that matched a strong shipping term
- topics:  share of headlines containing a word from each keyword group (see TOPICS). Shares, not counts, so a busy
           news week does not look like a "topic" week.
Weeks flagged `thin` (GDELT outage) or without headlines are NaN, never zero.
`rolling(window)` then averages each feature over the trailing `window` weeks (the current week and earlier ones only).
"""

import html
import re
from pathlib import Path

import numpy as np
import pandas as pd

PROC = Path(__file__).resolve().parents[2] / "data" / "processed"

TOPICS = {
    "kw_disruption": r"red sea|houthi|suez|cape of good hope|reroute|rerout|diver[st]|attack|missile|drone|piracy",
    "kw_congestion": r"congest|backlog|delay|strike|queue|bottleneck|shortage|disrupt",
    "kw_rates": r"freight rate|rates? (?:rise|rises|rose|jump|jumps|surge|surges|soar|soars|fall|falls|fell|drop|drops|slump|slide)|surcharge|\bgri\b|spot rate|rate hike|rate increase",
    "kw_capacity": r"blank sailing|overcapacity|over-capacity|capacity|newbuild|orderbook|order book|idle|fleet",
    "kw_policy": r"tariff|trade war|sanction|\bban\b|embargo|duties|customs",
}
_TOPICS = {k: re.compile(v) for k, v in TOPICS.items()}


def weekly_news_features(headlines: pd.DataFrame, weeks: pd.DataFrame) -> pd.DataFrame:
    h = headlines[headlines.title_match].copy()
    h["week"] = pd.to_datetime(h["week_release"])
    h["t"] = h["title"].map(lambda s: html.unescape(s).lower().strip())
    h = h.drop_duplicates(["week", "t"])
    for name, rx in _TOPICS.items():
        h[name] = h["t"].str.contains(rx)
    h["neg"] = h["tone"] < 0
    h["strong"] = h["tier"] == "strong"
    g = h.groupby("week")
    f = pd.DataFrame({"log_articles": np.log1p(g.size()), "tone_mean": g["tone"].mean(), "tone_neg_share": g["neg"].mean(),
                      "strong_share": g["strong"].mean(), **{k: g[k].mean() for k in TOPICS}})
    thin = weeks.assign(week=pd.to_datetime(weeks["week_release"])).set_index("week")["thin"]
    f.loc[f.index.intersection(thin[thin].index)] = np.nan
    return f


def rolling(features: pd.DataFrame, window: int = 5, min_periods: int = 3) -> pd.DataFrame:
    """Trailing mean over `window` weeks. Uses only the current and earlier weeks."""
    return features.rolling(window, min_periods=min_periods).mean().add_suffix(f"_{window}w")


def load_features() -> pd.DataFrame:
    """Weekly features of every week with headlines (unrolled)."""
    headlines = pd.read_parquet(PROC / "news_headlines.parquet")
    weeks = pd.read_parquet(PROC / "news_weeks.parquet")
    return weekly_news_features(headlines, weeks)

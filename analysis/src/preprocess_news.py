"""Preprocess the cleaned news headlines (data/processed/news_headlines.parquet).

Run (from analysis/):  uv run python src/preprocess_news.py

Steps, applied in order (each takes and returns a DataFrame and prints what it did):
  1. drop_duplicates   same normalized title in the same release week -> keep the earliest row
  2. keep_english      fastText language ID on the title -> drop non-English, print the share
  3. (not defined yet)
  4. (not defined yet)

Add a step by writing a function df -> df and appending it to STEPS.

The language model is the public fastText lid.176.ftz. Download once with:
  curl -fL -o data/external/fasttext/lid.176.ftz \
    https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.ftz
"""

import html
import re
import sys
from pathlib import Path

import fasttext
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
IN = ROOT / "data" / "processed" / "news_headlines.parquet"
OUT = ROOT / "data" / "processed" / "news_headlines_preprocessed.parquet"
MODEL = ROOT / "data" / "external" / "fasttext" / "lid.176.ftz"

_NON_WORD = re.compile(r"\W+")


def _normalize(title: pd.Series) -> pd.Series:
    """Lower-case, unescape HTML entities, drop punctuation, so near-identical titles match."""
    return (
        title.map(html.unescape)
        .str.lower()
        .str.replace(_NON_WORD, " ", regex=True)
        .str.strip()
    )


def drop_duplicates(df: pd.DataFrame) -> pd.DataFrame:
    """Drop repeated headlines within a release week, keeping the earliest sighting.

    URL and domain+title+week duplicates were already removed by `gdelt-news clean`, so what is
    left is the same headline syndicated across different domains. The same title in different
    weeks is kept (a recurring headline is a real signal for that week). `syndicated_domains`
    already records how many domains ran the title, so that information is not lost.
    """
    before = len(df)
    out = df.sort_values("seen_at", kind="stable").reset_index(drop=True)
    key = pd.DataFrame({"title": _normalize(out["title"]), "week": out["week_release"]})
    out = out.loc[~key.duplicated()].reset_index(drop=True)
    removed = before - len(out)
    print(f"[1] drop_duplicates: {before:,} -> {len(out):,} rows "
          f"({removed:,} removed, {removed / before:.1%})")
    return out


def detect_language(titles: pd.Series, model_path: Path = MODEL) -> pd.DataFrame:
    """Return a DataFrame with `lang` (ISO code) and `lang_prob` for each title."""
    model = fasttext.load_model(str(model_path))
    # fastText predicts one line at a time: strip newlines and surrounding whitespace.
    clean = titles.map(html.unescape).str.replace(r"\s+", " ", regex=True).str.strip().tolist()
    # One call per title: the list form of predict() differs between fasttext builds.
    preds = [model.predict(t, k=1) for t in clean]
    return pd.DataFrame(
        {
            "lang": [p[0][0].removeprefix("__label__") for p in preds],
            "lang_prob": [float(p[1][0]) for p in preds],
        },
        index=titles.index,
    )


def keep_english(df: pd.DataFrame) -> pd.DataFrame:
    """Detect each title's language with fastText and drop everything that is not English."""
    before = len(df)
    df = df.join(detect_language(df["title"]))
    is_en = df["lang"] == "en"
    non_en = before - int(is_en.sum())
    print(f"[2] keep_english: {non_en:,} of {before:,} titles are non-English "
          f"({non_en / before:.2%}); kept {before - non_en:,}")
    top = df.loc[~is_en, "lang"].value_counts().head(10)
    print("    top non-English languages: "
          + ", ".join(f"{k}={v:,}" for k, v in top.items()))
    return df.loc[is_en].reset_index(drop=True)


STEPS = [drop_duplicates, keep_english]


def main() -> None:
    df = pd.read_parquet(IN)
    print(f"Loaded {len(df):,} rows from {IN}")
    for step in STEPS:
        df = step(df)
    df.to_parquet(OUT, index=False)
    print(f"Wrote {len(df):,} rows to {OUT}")


if __name__ == "__main__":
    sys.exit(main())


## label 300 headlines as either positive, neutral, negative, or irrelevant.

import os
from pathlib import Path

import pandas as pd


N, SEED = 500, 42

# Paths are found from this file, so it works from any folder (same as loading.py).
# Set LABELING_DATA_DIR to point at a different processed-data folder.
PROCESSED = Path(os.environ.get(
    "LABELING_DATA_DIR",
    Path(__file__).resolve().parents[2] / "data" / "processed",
))
SRC = PROCESSED / "news_headlines_relevant.parquet"
SAMPLE = PROCESSED / "news_headlines_sample.parquet"
OUT = PROCESSED / "news_headlines_labeled.parquet"

def generate_annotated_sample():
    # step 1 get a sample of 500 from the full headlines dataset:
    if not os.path.exists(SAMPLE):
        full = pd.read_parquet(SRC)
        if "id" not in full.columns:
            full = full.reset_index().rename(columns={"index": "id"})
        full = full.drop_duplicates(subset="title")
        full.sample(n=N, random_state=SEED).to_parquet(SAMPLE, index=False)

    df = pd.read_parquet(SAMPLE)
    done = pd.read_parquet(OUT) if os.path.exists(OUT) else pd.DataFrame(columns=["id","headline","label"])
    keys = {"u": "positive", "d": "negative", "n": "neutral", "i": "irrelevant", "s": "unsure"}

    for _, row in df[~df["id"].isin(done["id"])].iterrows():
        print(f"\n[{len(done)+1}/{len(df)}] {row['week_release']}  {row['title']}")
        k = ""
        while k not in keys and k != "q":
            k = input("u=up  d=down  n=neutral  i=irrelevant  s=unsure  q=quit > ").strip().lower()
        if k == "q":
            break
        done.loc[len(done)] = [row["id"], row["title"], keys[k]]
        done.to_parquet(OUT, index=False)

if __name__ == '__main__':
    generate_annotated_sample()

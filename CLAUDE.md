# CLAUDE.md

Freight-rate forecasting dataset. Target: Drewry World Container Index (WCI), weekly. Features: container-shipping news headlines (GDELT via BigQuery) and disaster events (GDACS). Everything joins on the **release Thursday**. More detail: `README.md`, `DATA_COLLECTION.md` (how the first dataset was built), `notes.md` (running log, problems and fixes, open questions).

## Layout

```
scrapers/
  news/                    gdelt-news CLI (own uv env)
    config.toml            BigQuery project/table, budget caps, site list, paywalled sites
    src/gdelt_news/
      cli.py               commands (extract, clean, headlines, weeks, gdacs, fulltext, doc-fetch, discover, doctor, budget)
      clean.py             cleaning step: raw topic parquets -> data/processed/news_headlines.parquet (+ news_weeks.parquet)
      queries.py           SQL builders: extract_sql (site list), topic_sql (topic filter, all sites)
      bq.py, budget.py     BigQuery wrapper: dry run, per-query cap, local ledger
      windows.py           week rule (Thursday 12:00 UK) and add_week_column
      headlines.py         page-title fetcher (slow; mostly unneeded, see Gotchas)
      fulltext.py          article text fetcher (not used; text is not part of the dataset)
      gdacs.py, doc_api.py, config.py
    tests/                 57 offline tests
  wci/                     Drewry WCI target series (own uv env)
    src/container_index_scraper/   test_akshare.py (final source), update_future.py, crawl_ci.py/check_wci.py (first attempt)
analysis/                  notebooks/01_explore.ipynb, src/loading.py, src/preprocess.py (own uv env, package=false)
data/
  raw/wci/                 wci_master.csv  (FINAL target, in git), other WCI intermediates (in git)
  raw/news/gkg/            lean extract: 130 monthly parquets, Mar 2016 to Dec 2026, mostly superseded
  raw/news/gkg_topic/      TOPIC extract with titles: monthly parquets, 22 Sep 2019 to 3 Dec 2026 (the real dataset)
  raw/news/gdacs/          GDACS output (to be re-downloaded)
  raw/news/ledger.json     BigQuery spend ledger for this tool
  processed/               cleaned/merged data (not in git)
```

`data/` is gitignored except `data/raw/wci/*.csv|txt`. News and GDACS data live only locally until pushed to Hugging Face (planned, private repo).

## Environments

Each of `scrapers/news`, `scrapers/wci`, `analysis` has its own uv environment. `cd` into the folder and use `uv run` / `uv sync`. Do not `pip install` into whichever Python is active. Add dependencies with `uv add`. Python 3.13 (news needs >=3.11).

## Commands (run in `scrapers/news`)

```
uv run gdelt-news doctor                 # auth check + free dry run of one day
uv run gdelt-news budget                 # this month's usage (this tool only)

# topic dataset (the one we use). Without --run it is a free dry run.
uv run gdelt-news extract --topic --start 2019-09-22 --end 2026-12-04
uv run gdelt-news extract --topic --start 2019-09-22 --end 2026-12-04 --run   # resumes; finished months are skipped

# older lean pass (site list, no titles)
uv run gdelt-news extract --start 2016-03-03 --end 2026-12-04 --columns lean [--run]

uv run gdelt-news clean                  # FREE, local only: gkg_topic/ -> data/processed/news_headlines.parquet
                                         #   options: --input DIR, --out FILE, --max-per-domain-week N (default 50, 0 = no cap)
uv run gdelt-news weeks <parquet>        # adds week_release, writes <name>_weeks.parquet
uv run gdelt-news gdacs                  # free; disaster events + weekly route features
uv run gdelt-news headlines <glob> [--limit N]   # fetch titles from the web (slow)
uv run pytest -q                         # all offline tests

# WCI (in scrapers/wci)
uv run python src/container_index_scraper/test_akshare.py   # AKShare download, compare, master
```

## How the news query works

- Date range: `_PARTITIONTIME` filter in `queries.partition_filter`, required on every query (checked in code and tests). One BigQuery query per calendar month; output one parquet per month.
- Lean mode filters rows with `SourceCommonName IN UNNEST(@domains)`; the list comes from `config.toml` and is passed as a query parameter, not written into the SQL.
- Topic mode (`--topic`) has no site list. It matches the page title plus URL with regexes (`TOPIC_STRONG`, `TOPIC_WEAK`, `TOPIC_CONTEXT` in `queries.py`). Weak terms (container, Red Sea, Houthi, MSC, Evergreen, liner, Cape of Good Hope) count only next to a shipping word. Output columns: `gkg_ts, domain, url, tone, title, tier` (`strong` or `weak`).
- Paywalled sites are excluded only from the lean site list. Topic mode includes them, since titles come from GDELT.
- Weeks are assigned after download, never in SQL. Release Thursday `t` covers [Thu 12:00 UK of t-7, Thu 12:00 UK of t). A row stamped exactly 12:00 goes to the next week. GDELT times are UTC; 12:00 UK = 12:00 UTC in winter, 11:00 UTC in summer.

## Rules for working here

- **BigQuery cost:** BigQuery bills columns scanned, not rows kept, so topic filters do not lower the cost. Always do the dry run first and read the GiB estimate. Titles mode is about 2.6x lean.
- **Caps:** `monthly_cap_gib` (now 880, was 800) and `per_query_cap_gib` (150) in `config.toml`. The project is a sandbox with no billing account, so going over Google's 1,024 GiB/month fails instead of charging. Do not raise the cap without asking. The ledger does not include usage from before the old laptop was lost (about 140 GiB in December), so real usage is higher than `budget` shows.
- Do not run a full `--run` on a new query or filter without testing one month first and looking at a sample of rows.
- Keep BigQuery probes tiny (one day, one column) and run them through the tool's `Bq` wrapper so the ledger records them.
- Every downloader must be resumable: write to a temp file, then rename. Failed requests are reported, never saved as empty results.
- Add or change SQL builders together with an offline test in `scrapers/news/tests/`.
- Never commit anything under `data/raw/news/` or `data/processed/`. Do not commit or push unless asked.
- Hugging Face uploads go to a **private** repo. Article text is not part of the dataset (analysis only, not redistribution).

## Gotchas and known issues

- **Titles exist only from 22-23 Sept 2019** in `gkg_partitioned` (`PAGE_TITLE` inside `Extras`). Before that the title column is empty, so topic matching is URL-only. The title-less `gkg_topic_2019-06-01_2019-07-01.parquet` is a test file; keep it out of the dataset.
- Titles contain HTML entities (`&#x2013;`): run `html.unescape`.
- Cleaning (`clean.py`): TEU must be upper case in the title (Catalan/Portuguese "teu" means "your"); dedupe is URL, then domain + title + week; aggregators (yahoo, msn, biztoc) are kept because they carry real headlines; `title_match` is False for rows that matched only through the URL slug; `syndicated_domains` counts domains running the same title that week.
- Gap in GDELT: the BigQuery table has no partitions from 15 June to 1 July 2025. `news_weeks.parquet` flags those weeks `thin`; treat them as missing, never as zero news.
- 2024 has about twice the rows of other years (Red Sea terms, probably) and 51% of its rows are `weak`. Test with `strong` only as well.
- Reuters dominated the lean data (89%) and its GKG volume collapses after 2020, so lean data is unreliable across years. Cause not confirmed.
- Other GDELT tables with titles: `ggg` (from 2017-04-06, about a fifth of GKG volume), `gdg_partitioned` (from 2018-08-27, untested). Nothing has titles for Mar 2016 to Mar 2017.
- The GDELT DOC API rate-limits hard (429 at one request per 5 seconds) and rejects 2016 dates.
- Fetching titles from pages is slow: reuters.com returns 401, so the Wayback fallback runs at about 1 request per second.
- GDACS alert levels can leak future information (`_max_alert`, `_new_orange_red`); `_active` is safer.
- `analysis/src/loading.py`: the WCI paths are correct (`raw/wci/`). `load_news()` still reads the old lean `raw/news/gkg/` files instead of `data/processed/news_headlines.parquet`, and `load_disasters()` needs `raw/news/gdacs/weekly.parquet`, which does not exist until `gdelt-news gdacs` is re-run.
- `analysis/notebooks/01_explore.ipynb` imports `prophet` and `tensorflow`, which are not in `analysis/pyproject.toml`. Its kernelspec is the generic `python3`, and the venv's own `kernel.json` runs a bare `python` from PATH, so a Jupyter outside the venv picks the wrong Python (this caused `No module named 'numpy'`). Fix, done 15 Dec: a user-level kernel `freight-analysis` with the absolute venv path (`.venv/Scripts/python.exe -m ipykernel install --user --name freight-analysis`). Choose that kernel in the notebook. prophet and tensorflow are now installed in `analysis/.venv`.
- Windows and Git Bash: Bash tool uses POSIX paths. Run Python on downloaded files with `uv run python -I`.

## Status (15 Dec 2026)

Done: WCI master series; lean extract; topic extract with titles for 22 Sep 2019 to 3 Dec 2026 (220,774 articles, 9,325 sites, 31 MB); cleaning step (196,845 headlines, 374 weeks with data, 9,040 domains, 18.5 MB in `data/processed/`). Not done: hand-check of a 200-row sample, GDACS re-download, Hugging Face upload, committing the new code (`queries.py`, `cli.py`, `clean.py`, `headlines.py`, `tests/test_topic.py`, `tests/test_clean.py`, `config.toml`, `pyproject.toml`, `uv.lock`), joining with WCI.

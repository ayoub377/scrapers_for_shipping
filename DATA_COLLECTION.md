# Data collection: shipping freight-rate forecasting dataset

Status as of 9 December 2026.

This document records how the dataset was built, step by step: the sources, the methods, the checks, and the system it runs on. The dataset has three parts that join on one weekly key:

| Part | What it is | Folder | Status |
|---|---|---|---|
| **Target** | Drewry World Container Index (WCI), Shanghai→Rotterdam and composite, USD per 40ft container | `data/raw/wci/` | Done |
| **News** | Shipping and trade news metadata from GDELT, 2016 to 2026 | `data/raw/news/gkg/` | Downloading (36 of 132 months) |
| **Disasters** | GDACS disaster events on the Shanghai–Rotterdam route, as weekly features | `data/raw/news/gdacs/` | Done |

The join key is the **release Thursday** (`week_release` / `date`), defined in [Method 1](#method-1-the-weekly-time-window).

---

## 1. System

### Machine and tools

| Item | Value |
|---|---|
| Operating system | Windows 11 Pro |
| Shells | PowerShell and Git Bash |
| Python | 3.13 |
| Package and environment manager | `uv` 0.13 (one virtual environment per project, locked dependencies) |
| Version control | Git, hosted on GitHub (`ayoub377/scrapers_for_shipping`) |

### Python libraries

| Library | Used for |
|---|---|
| `google-cloud-bigquery` 3.47 | Querying GDELT on Google BigQuery |
| `pandas` 3.1, `pyarrow` 26 | Tables, Parquet files |
| `requests` 2.34 | HTTP APIs (GDACS, GDELT DOC API, Wayback Machine) |
| `trafilatura` 2.4 | Extracting article text from web pages |
| `akshare` 1.20 | Drewry WCI chart data |
| `beautifulsoup4`, `lxml`, `python-dateutil` | HTML parsing and dates in the first WCI crawler |
| `tzdata` | The `Europe/London` time zone (UK summer time) |
| `pytest` | Offline tests |

### External services

| Service | Cost | Used for |
|---|---|---|
| Google BigQuery, **sandbox** project (no billing account) | Free up to 1 TiB scanned per month; queries past it fail instead of charging | GDELT Global Knowledge Graph |
| AKShare (`index_wci_drewry`) | Free | WCI values from Drewry's published charts |
| GDACS API | Free, no key | Disaster events and cyclone tracks |
| Hellenic Shipping News, Wayback Machine | Free | First WCI attempt (replaced) |

### Storage format

Everything is stored as **local files**. There is no database, and no tables are created in BigQuery (sandbox tables expire after 60 days). The main format is **Parquet**: compressed and columnar, readable by pandas, Polars and DuckDB. Each file is a flat table. The WCI series is CSV.

### Projects in the repository

```
scraper-dataset/
├── scrapers/
│   ├── wci/                     WCI target series
│   │   └── src/container_index_scraper/
│   │       ├── crawl_ci.py      first attempt: web crawl
│   │       ├── check_wci.py     first attempt: quality checks
│   │       └── test_akshare.py  final source: AKShare download, compare, master
│   └── news/                    news + disasters, one command-line tool: gdelt-news
│       ├── config.toml          project, data folder, budget caps, news sites, paywalled sites
│       ├── src/gdelt_news/
│       │   ├── cli.py           commands
│       │   ├── bq.py            BigQuery wrapper (dry run, cap, ledger)
│       │   ├── budget.py        spending ledger
│       │   ├── queries.py       SQL builders
│       │   ├── windows.py       week rule
│       │   ├── doc_api.py       free GDELT DOC API fallback
│       │   ├── fulltext.py      article text fetcher
│       │   └── gdacs.py         GDACS disasters
│       └── tests/               26 offline tests
├── data/
│   ├── raw/
│   │   ├── wci/                 wci_master.csv (FINAL target series) and intermediate files (in git)
│   │   └── news/                news and disaster outputs (not in git)
│   └── processed/               cleaned and merged data (not in git)
└── analysis/
    ├── notebooks/               01_explore.ipynb
    └── src/                     loading.py
```

---

## 2. Target series: Drewry World Container Index

Drewry publishes the WCI every Thursday. The target is the **Shanghai→Rotterdam** rate, with the composite index alongside.

### Step 2.1: First attempt, web crawl with OCR (replaced)

Drewry's history isn't freely downloadable, so the first approach rebuilt it from copies on the web.

1. **Finding report pages** (`crawl_ci.py`). Four sources fed one pool:
   - the Hellenic Shipping News WordPress search API, with three search terms because older posts were titled differently;
   - the site's XML sitemaps, matched with a loose pattern that also catches real typos in addresses ("drwery-", "drery-");
   - the Wayback Machine index of archived Hellenic Shipping News addresses;
   - Wayback snapshots of Drewry's own WCI pages (the latest snapshot in each week).
2. **Fetching** each page live, falling back to the Wayback copy, 1.5 s between requests.
3. **Extracting** with regular expressions:
   - the date, from "assessment for Thursday, …", or else the publication date moved back to the previous Thursday;
   - the composite and Shanghai→Rotterdam values, flagging sentences that mix routes;
   - the table image addresses.
4. **Quality checks** (`check_wci.py`):
   - Rotterdam ÷ composite more than 15% off its 9-week rolling median was marked `verify`;
   - a weekly composite change more than 1.5 points from the % in the headline was marked `verify`;
   - missing Rotterdam values were marked for OCR.
5. **OCR** of rate-table images with two vision models (`claude-haiku-5.5`, `ling-3.0-flash-vl`). 108 weeks were attempted and a table was found in 36. Both models gave the same Shanghai→Rotterdam value in all 36. The output is `ocr_results.csv`.
6. **Result:** `wci_weekly_final.csv`, 318 weeks from Jul 2019, with no Rotterdam value in 122 weeks. `missing_weeks.txt` listed 468 Thursdays without a report since 2011.

**Why it was replaced:** coverage was patchy, Rotterdam values were often missing, and reading numbers from prose and images needed constant checking. **OCR values are not used in the final series.**

### Step 2.2: Final source, AKShare (`test_akshare.py`)

1. **Download:** AKShare's `index_wci_drewry` returns the data behind Drewry's published WCI charts. The result is the composite plus 4 routes: Shanghai→Rotterdam, Shanghai→Los Angeles, New York→Rotterdam and Rotterdam→New York. That's 546 weeks, 10 Mar 2016 to 3 Dec 2026, in `wci_akshare_all_routes.csv`.
2. **Cross-check** against the first attempt: 14 weeks where the two differ by more than 1%, listed in `wci_compare.csv`.
3. **Master series** (`wci_master.csv`): AKShare values first. Where AKShare has a gap, the first attempt's text values fill it. A `_source` column per value says which (`akshare`, `scraped`, `none`).

### Step 2.3: Moving every date to a Thursday (commit `1b0c24e`)

29 rows were dated off the Thursday release, so they wouldn't join with the weekly news and disaster data:

| Day | Count | Years | Moved |
|---|---|---|---|
| Wednesday | 23 | 2017 | +1 day |
| Friday | 5 | 2023, 2025 | −1 day |
| Saturday | 1 | 2025 | −2 days |

Six moved rows landed on a Thursday that already existed. Those pairs were merged column by column, AKShare first. There was one real conflict: for the week of 24 Apr 2025, the composite keeps AKShare's 2,265 over the crawl's 2,157.

### Final target series: `wci_master.csv`

555 weeks, **10 Mar 2016 to 3 Dec 2026**, every date a unique Thursday.

| Series | AKShare | First-attempt text | Missing |
|---|---|---|---|
| Shanghai→Rotterdam | 540 | 10 | 5 |
| Composite | 510 | 17 | 28 |

Six Thursdays are absent: Christmas and New Year weeks (2019, 2021–2024, 1 Jan 2026), when Drewry doesn't publish.

---

## 3. News: GDELT Global Knowledge Graph

**Source:** GDELT's Global Knowledge Graph (GKG) monitors news worldwide and logs each article. The table used is `gdelt-bq.gdeltv2.gkg_partitioned` on BigQuery, partitioned by day. Each row has the article URL, the site, a **UTC timestamp of when GDELT saw it**, tone, themes and the page title. It has **no article text**.

### Step 3.1: Building the tool (commit `a0745b1`)

`gdelt-news` is a command-line tool with these commands:

| Command | What it does |
|---|---|
| `doctor` | Checks the BigQuery login and dry-runs one day (free) |
| `budget` | Shows this month's BigQuery usage |
| `discover` | Counts articles per site name for a date range, to find the names GDELT uses |
| `extract` | Downloads month by month to Parquet, skipping saved months |
| `doc-fetch` | Free fallback through the GDELT DOC API (titles and URLs, no tone) |
| `fulltext` | Fetches article text for the downloaded URLs |
| `weeks` | Adds `week_release` to a news file |
| `gdacs` | Disaster events (added in step 3.7) |

Cost control is described in [Method 2](#method-2-keeping-bigquery-free).

### Step 3.2: Fixing `doctor` (commit `92028ee`)

`doctor` failed with `400 … maximum_bytes_billed … "None"`. Dry runs passed an empty spending cap, which the BigQuery library sent as the text `"None"`. The cap is now set only when there is one. After the fix, one day of data came to 0.08 GiB.

### Step 3.3: Finding site names

`discover` for the week of 15–22 Jan 2024 cost 2.4 GiB and saved article counts per site to `data/raw/news/discover_2024-01-15_2024-01-22.csv`. The site names were **not** checked against an older year.

### Step 3.4: Excluding paywalled sites (commit `99519b4`)

New setting `[paywalled] exclude = true` in `config.toml`. Paywalled sites and their subdomains are removed from the site list when the config loads, so their rows are never downloaded; their article text couldn't be fetched anyway. Excluded: joc.com, tradewindsnews.com, bloomberg.com, ft.com, wsj.com. That leaves **15 sites**:

- **Trade press:** splash247.com, gcaptain.com, theloadstar.com, freightwaves.com, container-news.com, seatrade-maritime.com, hellenicshippingnews.com, shippingwatch.com, maritime-executive.com, porttechnology.org, supplychaindive.com, ajot.com, marinelink.com
- **Major outlets:** reuters.com, scmp.com

This saves disk space, not BigQuery budget (see Method 2).

### Step 3.5: Exact week boundaries (commit `fafc4c7`)

The week rule was made exact. An article stamped exactly at the release time now goes to the following week. See [Method 1](#method-1-the-weekly-time-window).

### Step 3.6: Pricing and running the 2016–2026 download

All 132 months were dry-run (free) for each column set:

| Column set | Columns | Estimated scan | Months of free tier |
|---|---|---|---|
| **lean (chosen)** | timestamp, site, URL, tone | **342 GiB** | 1 |
| titles | lean + page title | 885 GiB | 2 |
| full | lean + title + themes | 2,507 GiB | about 4 |

Lean costs about 53 GiB for 2016, falling to about 21 GiB for 2026 (GDELT logs fewer articles per day in later years).

**Run status:**
- 36 months (Jan 2016 to Dec 2018) are saved, 179 MB in total. BigQuery usage so far is about 140 GiB this month.
- The first run **stalled** on January 2019. The query finished on BigQuery in 6 seconds, but downloading its results hung for almost 4 hours. The download uses BigQuery's slower REST method because the Storage library isn't installed, and that call has no timeout. The run was stopped and restarted; it resumes from January 2019.
- About 2.8 GiB billed for the stalled January 2019 query was never written to the local ledger, so the ledger slightly undercounts. That's well inside the safety margin.

**Output:** `data/raw/news/gkg/gkg_lean_<start>_<end>.parquet`, one file per month (end date exclusive). One row per article, all sites mixed:

| Column | Meaning |
|---|---|
| `gkg_ts` | When GDELT saw the article, UTC, as `YYYYMMDDHHMMSS` |
| `domain` | News site |
| `url` | Article address (join key for full text) |
| `tone` | GDELT tone scores (comma-separated) |

### Step 3.7: Disaster events from GDACS (commit `cb5f626`)

A user-supplied GDACS script was turned into the `gdelt-news gdacs` command:

1. **Download** earthquakes, tropical cyclones, floods and volcanoes from 2016 onward, at all alert levels (green, orange, red). GDACS returns at most 100 events per request, so a full window is split in half until each half fits. Results are saved per hazard and year; a re-run reuses past years and refetches the current year and any failures.
2. **Deduplicate:** one row per event, keeping the highest alert, the widest date span and the latest episode.
3. **Cyclone tracks:** the event list gives one point per storm, so each cyclone's track geometry is fetched once (1,085 storms).
4. **Match to route zones** (see [Method 3](#method-3-matching-disasters-to-the-route)).
5. **Weekly features** for each zone and for each route:

| Feature | Meaning |
|---|---|
| `<zone>_active` | Events active at some point during the week |
| `<zone>_max_alert` | Highest alert among them: 0 none, 1 green, 2 orange, 3 red |
| `<zone>_new_orange_red` | Orange or red events that started during the week |
| `main_route_*`, `diversion_route_*` | The same per route, counting each event once |

**Changes from the original script:**
- Weeks use the exact Thursday 12:00 UK cutoff instead of whole calendar days.
- Cyclones are matched on their real track. The script assumed each event came with a bounding box of its whole track, but GDACS gives only a point.
- A missing bounding box no longer matches every zone.
- Failed requests are reported and retried instead of silently skipped.
- Requests identify themselves with the project's user agent instead of a placeholder email.

**Run:** the first run had 2 failed requests (earthquakes, May 2017 and 25–28 Jan 2018). A re-run fetched both.

**Result:**
- **Events:** 63,019 worldwide, 4,317 touching the route.
- **Weeks:** 570, 7 Jan 2016 to 3 Dec 2026.
- **Route activity:** on average 7.8 active events per week on the main route and 1.8 on the diversion; 91 weeks have a red alert on the main route.

**Outputs** (`data/raw/news/gdacs/`):

| File | Contents |
|---|---|
| `raw/<HZ>_<year>.parquet` | Download cache, 44 files |
| `tc_tracks.parquet` | Zones each cyclone track passes through |
| `events.parquet` | Every event, one row each |
| `route_events.parquet` | Events in a route zone |
| `weekly.parquet` | One row per `week_release`, 49 columns |

### Step 3.8: Article text (not run yet)

`fulltext` reads the URLs from the news files. For each page it:
1. downloads the page and extracts the article body with `trafilatura`;
2. if that fails, uses the closest Wayback Machine copy;
3. skips paywalled sites.

It runs 16 downloads in parallel but sends at most one request per second to any one site. Output goes to `data/raw/news/fulltext/part-NNNN.parquet` (500 URLs per file) with columns `url, domain, status, text, sha256, fetched_at`. `status` is `ok`, `ok_wayback`, `failed` or `skipped_paywall`. The text is for analysis only, not redistribution.

---

## 4. Methods

### Method 1: The weekly time window

Every source is aligned to the WCI release, Thursday 12:00 UK time.

> Release Thursday *t* covers everything seen in **[Thursday *t*−7 12:00 UK, Thursday *t* 12:00 UK)**: from the previous release, up to but **not including** this one.

- GDELT and GDACS timestamps are UTC. 12:00 UK is **12:00 UTC in winter** (GMT) and **11:00 UTC in summer** (BST); the `Europe/London` time zone handles the switch.
- An article seen at exactly 12:00:00 goes to the **next** week, since it could already quote the new index. This matters because GKG timestamps fall on 15-minute steps.
- Purpose: news and events counted for week *t* happened before the value they help predict, so there's no leakage from the release into the features.
- Tested at the boundaries in winter and summer: 10:59 vs 13:00 UTC, the exact release time, and the start of the window.

### Method 2: Keeping BigQuery free

BigQuery charges by **bytes read per column**. Filtering rows (for example by news site) doesn't reduce the cost; only the date range and the choice of columns do. Three layers of protection:

1. **Sandbox project with no billing account.** Queries past the free tier fail instead of charging. This is the only layer that makes a charge impossible.
2. **A spending cap on every query** (`maximum_bytes_billed`): the smaller of 150 GiB and what's left of the 800 GiB monthly budget. BigQuery itself refuses a query that would read more.
3. **A local ledger** (`data/raw/news/ledger.json`). Every query is dry-run first (dry runs are free), then refused if it would pass either cap. Each real query's billed bytes are recorded.

Also:
- Every GKG query must filter on the day partition (`_PARTITIONTIME`); this is checked in code and tested.
- Dates are written directly into the SQL so BigQuery reads only the days needed.
- Downloads go month by month and stop cleanly when the month's budget is used up; a re-run resumes.

### Method 3: Matching disasters to the route

- The route is covered by **14 rough latitude/longitude boxes**:
  - **12 on the main Suez route:** Shanghai/Ningbo, South China coast, South China Sea, Singapore/Malacca, Sri Lanka, Arabian Sea, Gulf of Aden/Bab-el-Mandeb, Red Sea, Suez/East Med, Central/West Med, Iberia/Biscay, Channel/North Sea.
  - **2 on the Cape of Good Hope diversion:** Cape of Good Hope, West Africa/Atlantic.

  The boxes are the main modelling choice.
- **Earthquakes, floods, volcanoes:** matched when their point is inside a box.
- **Cyclones:** matched when **any vertex** of their track geometry (track line, positions, wind areas) is inside a box. A single box around the whole track was tried first and failed for storms crossing the date line: HONE-24 got a box from −180 to 180 and matched 9 zones it never reached.

### Method 4: Resumability and data safety

- Every downloader saves finished pieces (a month of news, a hazard-year, a batch of 500 texts, a cyclone track) and skips them on a re-run.
- Files are written to a temporary file and then renamed, so an interrupted run never leaves a half-written file that looks finished.
- Failed requests are reported and never saved as empty results.

### Method 5: Testing

26 offline tests (`uv run pytest`) cover:
- the budget guard and the partition-filter check;
- week boundaries in winter, summer and across the clock change;
- DOC API window splitting;
- paywall exclusion;
- GDACS zone matching, date-line tracks, week boundaries, page splitting and deduplication.

BigQuery itself isn't tested offline; `gdelt-news doctor` is the live check.

---

## 5. Version control

All work is on GitHub (`ayoub377/scrapers_for_shipping`) and merged into `main`:

| Pull request | Contents |
|---|---|
| #1 | `1b0c24e` WCI dates to Thursdays |
| #2 | `92028ee` dry-run cap fix, `99519b4` paywall exclusion, `fafc4c7` week boundary |
| #3 | `cb5f626` GDACS command |
| #4 | `49ae751` restructure into `scrapers/`, `data/` and `analysis/` |

Downloaded news and disaster data (`data/raw/news/`) is deliberately not in git.

---

## 6. Known issues and caveats

1. **GDACS alert levels can see the future.** GDACS keeps an event's latest alert level, not the level known at the time. `_max_alert` and `_new_orange_red` can carry information from after the release date; `_active` is safer.
2. **Stale AKShare values.** 19 Shanghai→Rotterdam weeks equal the previous week, and some are probably stale (for example, 4,436 three weeks running in Oct–Nov 2022, while crawled values changed).
3. **News site names were only checked against 2024.** GDELT may have stored some sites under other names in earlier years, which would silently drop older articles.
4. **Two days with 100+ earthquakes** (17 Apr 2022, 30 Jul 2025) may be missing some events, because GDACS returns at most 100 per request.
5. **Some GDACS records are mislabelled** (for example, a "Flood in Panama" whose point is in northern Spain). Matching uses the coordinates.
6. **News downloads can hang.** Without the BigQuery Storage library, result downloads use the slower REST method, which has no timeout. Installing `google-cloud-bigquery-storage` would make them faster and more reliable.
7. **Lean news has no titles.** The headline is usually readable from the URL, and the article text comes from `fulltext`.
8. **Reproducibility of the target:** the OCR script and the step that built `wci_weekly_final.csv` aren't in the repository, and the `scrapers/wci` README is empty.

---

## 7. Next steps

1. Let the news download finish (months 37–132).
2. Run `gdelt-news weeks` on the news files to add `week_release`.
3. Run `fulltext` as a 50-URL trial, then the full run overnight.
4. Join the three parts on the release Thursday: `wci_master.csv` (`date`), news (`week_release`, after aggregating per week) and `data/raw/news/gdacs/weekly.parquet` (`week_release`).

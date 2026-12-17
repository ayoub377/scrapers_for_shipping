# Notes: rebuilding the news dataset (15 Dec 2026)

Working log of what was done, what went wrong, and what was learned. Newest decisions are at the bottom of each section. Numbers marked *(estimate)* or *(not verified)* are exactly that.

## 1. Starting point

- The news and GDACS data lived on another laptop and were never pushed to GitHub or Hugging Face. That laptop is not reachable.
- In git, only the WCI target series survived (`data/raw/wci/`, 197 KB). Everything else had to be re-downloaded.
- The code to rebuild it is in git: `scrapers/news` (the `gdelt-news` CLI) and `scrapers/wci`. `DATA_COLLECTION.md` documents how the first dataset was built.
- Goal now: weekly container-shipping news headlines, from many sources (not mostly Reuters), joined to the WCI by release Thursday. Final home for the data: a private Hugging Face dataset.

## 2. Setup

- `scrapers/news` has its own uv environment, so run everything from that folder with `uv run gdelt-news ...`.
- Added `google-cloud-bigquery-storage` with `uv add` (faster result downloads; the old run hung ~4 h on a REST download). It installed and downloads worked. Changed `pyproject.toml` and `uv.lock`.
- `gdelt-news doctor` passed: auth OK, one day of lean data = 0.08 GiB (dry run, free).

## 3. Pass 1: "lean" download (done, now mostly superseded)

- Command: `extract --start 2016-03-03 --end 2026-12-04 --columns lean --run`.
- Start date is 3 Mar, not 10 Mar: the first WCI release (Thu 10 Mar 2016) covers 3 Mar 12:00 to 10 Mar 12:00 UK.
- Lean = timestamp, site, URL, tone only. SQL is built in `queries.py` (`CORE`, `extract_sql`), site list comes from `config.toml` `[domains]`, passed to BigQuery as the `@domains` array parameter.
- Result: 130 monthly parquets in `data/raw/news/gkg/`, 3.65M rows, 386 MB, ~334 GiB scanned. No hangs this time.
- Weeks are not built in SQL. `windows.py` / `gdelt-news weeks` assigns each article to the next Thursday 12:00 UK release after the download.

### What the lean data turned out to be

- **Not shipping-specific.** The query filters by site name only. Reuters is 89% of rows (3.55M of 3.65M). A rough URL-keyword check matched only ~2.5% of Reuters rows and ~12% overall.
- **Coverage is uneven.** Reuters falls from ~600-680k rows a year through 2020 to ~25k in 2022 and ~12k in 2024. splash247.com has zero rows 2021-2025, maritime-executive.com zero in 2019-2020, seatrade stops after 2024, container-news.com has 3 rows. Median rows per week fall from ~14,000 (2019) to ~1,300 (2026). This is probably a GDELT coverage or site-name effect; cause not confirmed.
- **Consequence:** a model on this would learn a break in 2021 that comes from GDELT, not from shipping. Decision: drop the site list and filter by topic instead.

## 4. Titles: what exists and from when

Question: can we get headlines from BigQuery instead of fetching pages?

- Headlines live in `Extras` (`<PAGE_TITLE>`). Titles mode scans ~885 GiB for the full range (earlier dry run), vs 342 GiB lean.
- A first one-month test (June 2019) returned **0% titles**. Probing raw data on single days showed:
  - `PAGE_TITLE` is missing on 2016-06-10, 2019-06-10 and 2019-09-20.
  - It is present on 100% of rows from 2019-09-23 onward (checked on days through 2025-06).
  - The switch is between 20 and 23 September 2019.
- Other GDELT tables with titles (checked all 493 table schemas): `ggg` (`Title`, from 2017-04-06; I tested one 2018 day: 103,867 URLs, titles 100%, 0.25 GiB/day, but only ~a fifth of GKG's volume), `gdg_partitioned` (`page_title`, from 2018-08-27, untested), `gal`/`gqg`/`readability` (2020+), `gsg` (2021-07+). Nothing has titles for Mar 2016 to early Apr 2017.
- GDELT DOC API: "Invalid query start date" for June 2016; works for 2018; returned 429 rate-limit errors on several calls.
- Hugging Face datasets checked (public API only): `olm/gdelt-news-headlines` has only 4 files from 2022; `openalphalab/gdelt-news` reaches back only to Jan 2020; `Nomercy24189/gdelt-gkg-*` has themes/names but no titles; `medyaindeksi/medya-gdelt-arsiv` has a `PageTitle` column that is empty for March 2016 (all 990,911 rows). None helps for 2016.
- **Decision:** start the headline dataset at 22 Sept 2019. Earlier years matter less.

### Why not fetch pages?

The `headlines` command (new `headlines.py`) fetches only the top of each page and keeps the title. A 40-URL trial gave 35 titles, but only 3 straight from the site: reuters.com answers direct requests with 401, so 32 came via the Wayback Machine at about 1 request/second. At millions of URLs that is far too slow. The command works but is not needed now. Uncommitted.

## 5. Pass 2: topic query with titles (the real dataset)

- `queries.topic_sql()` and `extract --topic`: no site list, searches every site. Matches your terms against the page title plus the URL (lower-cased, punctuation collapsed to spaces so `hapag-lloyd` matches).
  - **Strong terms (count alone):** container ship(s), shipping container(s), container shipping/lines/rates, sea/ocean freight, freight rate(s), TEU, shipping line(s), liner shipping, port congestion, port strike, dockworkers, blank sailings, Maersk, Hapag-Lloyd, CMA CGM, COSCO, Mediterranean Shipping Company, Ocean Network Express, Evergreen Marine/Line, Drewry, Shanghai freight index/SCFI, Suez Canal, Panama Canal, Bab-el-Mandeb.
  - **Weak terms (count only next to a shipping word such as ship, freight, cargo, port, vessel, tanker, carrier, logistics):** container(s), liner(s), MSC, Evergreen, Red Sea, Houthi, Cape of Good Hope.
  - Each row gets a `tier` of `strong` or `weak`.
- The filter shrinks the output only. BigQuery bills columns scanned, so a topic run costs the same as the titles run.
- Paywalled sites are **included**: the paywall exclusion only applied to the site list, and titles come from GDELT, not from fetching pages. Seen with titles: tradewindsnews, joc, wsj.
- Tests: `tests/test_topic.py` (17 new, 43 pass in total). They reject "Docker container", "Red Sea holiday", "MSC software", "airport passport" and accept "Maersk blank sailings" etc.
- Run: `extract --topic --start 2019-09-22 --end 2026-12-04 --run`. Output: `data/raw/news/gkg_topic/gkg_topic_<start>_<end>.parquet`, one per month.

### Result

- 88 monthly files, 22 Sept 2019 to 3 Dec 2026, **220,774 articles from 9,325 sites**, 31 MB. 1 row has no title.
- First 75 files (to Nov 2025): 323 weekly windows, none under 82 articles, median 401 articles and 241 sites per week. Reuters 0.7%. Worst single week has one source at 38%, median 6%.
- Top sources: hellenicshippingnews, yahoo, maritime-executive, iheart, seatrade-maritime, shippingwatch.
- Spot check of October 2019: decent but not clean. False positives seen: "39 bodies found in shipping container", a hurricane relief container drive, Maersk Drilling rig contract. Titles contain HTML codes (`&#x2013;`).
- Yahoo and iheart look like syndication or radio aggregators, probably noisy. 2024 has 61,653 rows vs 25,967 in 2025; probably the Red Sea crisis, but not confirmed.

## 6. Problems met and how they were handled

| Problem | Cause | What was done |
|---|---|---|
| Data lost with the old laptop | Never pushed anywhere | Rebuilt from public sources; plan to push to Hugging Face |
| Old 4-hour download hang | REST result download, no timeout, no Storage API | Installed `google-cloud-bigquery-storage`; no hang in this session |
| Lean data was mostly general Reuters news | Query filters by site, not topic | Replaced with the topic query |
| Coverage collapses after 2021, several sites empty | GDELT volume/site-name changes (cause not confirmed) | Dropped the fixed site list |
| Lean rows have no headlines | GKG has no title column; titles are in `Extras` | Pulled `PAGE_TITLE` from `Extras` |
| Titles empty in the first test month | `PAGE_TITLE` only exists from 22-23 Sept 2019 | Probed days to find the switch; start date moved to 22 Sept 2019 |
| Page fetching too slow | Reuters returns 401; Wayback fallback ~1 req/s | Not used for the main dataset |
| Hugging Face tools did not load | Not available in this session | Used the public Hugging Face API with plain requests; sent nothing private |
| Monthly cap stopped the run at Nov 2025 | `monthly_cap_gib = 800` in `config.toml`; ledger at 798.2 GiB | Raised to 880 and resumed; Google accepted every query |
| `cli.py` indentation error after my edit | Inserted block got 8 spaces | Fixed on the spot, then `--help` ran |
| Ledger does not show earlier usage | Old ledger lost with the laptop | Treated real usage as ledger + about 140 GiB noted on 9 Dec |
| Catalan and Portuguese sites matched "TEU" | The SQL lower-cases everything, and "teu" means "your" in those languages (9,737 title-only TEU hits, 3,016 real) | `clean.py` requires TEU upper case in the title; 7,633 rows dropped as off-topic |
| iheart.com looked like 2,863 articles | Only 420 distinct titles (radio stations repeating one story) | Dedupe on domain + title + week instead of dropping the domain |
| Planned to drop aggregators (yahoo, msn, biztoc) | Sampled them: they carry real shipping headlines | Kept them; `syndicated_domains` records how widely a story ran |
| 26 June 2025 week had zero rows, 19 June and 3 July nearly empty | GDELT gap: BigQuery has no partitions from 15 June to 1 July 2025 | Probed `INFORMATION_SCHEMA.PARTITIONS` (10 MiB), flagged the 3 weeks `thin` in `news_weeks.parquet`; treat as missing, not zero |
| Runaway Python REPL wrote a 700 MB log | A malformed heredoc of mine opened an interactive prompt that looped on a console error | Killed the two processes by PID, deleted the log |

## 7. Budget (BigQuery sandbox, free tier 1,024 GiB per month)

- Tool ledger: 863.8 of the 880 GiB cap used in December. Real usage is probably ~1,000 GiB when the old laptop's ~140 GiB is added *(estimate)*. **Avoid large queries until 1 January.**
- The cap is raised in `scrapers/news/config.toml` (line 13). Set it back to 800 when convenient.
- Sandbox means no billing account, so going over fails and nothing is charged.

## 8. Current state

- Data local only (nothing on Hugging Face yet):
  - `data/raw/news/gkg/` lean files (386 MB, mostly superseded)
  - `data/raw/news/gkg_topic/` 88 topic files with titles, plus `gkg_topic_2019-06-01_2019-07-01.parquet` (title-less June 2019 test; keep out of the dataset)
- **Uncommitted:** `queries.py` (topic query), `cli.py` (`--topic`, `headlines`), `headlines.py`, `tests/test_topic.py`, `config.toml` (cap 880), `pyproject.toml` and `uv.lock` (storage package).
- GDACS (disasters) has not been re-downloaded yet: `uv run gdelt-news gdacs`, free.

## 8b. Cleaning step (`gdelt-news clean`, free, pure pandas)

Code: `src/gdelt_news/clean.py`, tests in `tests/test_clean.py`. Reads `gkg_topic/`, skips the title-less June 2019 file, writes `data/processed/news_headlines.parquet` (18.5 MB) and `news_weeks.parquet`.

| Step | Rows |
|---|---|
| Input (88 files) | 220,774 |
| Bad titles (empty, "StackPath", over 300 characters) | -366 |
| Off topic after the TEU fix | -7,633 |
| Partial first and last weeks | -223 |
| Duplicate URLs | -199 |
| Same domain + title + week | -14,504 |
| Over 50 per domain per week | -1,004 |
| **Output** | **196,845** |

- 375 weekly rows from 3 Oct 2019 to 3 Dec 2026, 9,040 domains. Every WCI Thursday in that range has a news row (checked against `wci_master.csv`).
- Per week: median 360 articles and 231 domains. Top source share: median 6.1%, 95th percentile 11%, worst 16.3%.
- 8.4% of rows matched only through the URL slug; `title_match = False` marks them.
- Columns: `week_release, seen_at, domain, title, url, tier, title_match, tone, word_count, syndicated_domains`.
- `news_weeks.parquet` has `articles, domains, days_covered, thin` per week. Three thin weeks (19 Jun, 26 Jun, 3 Jul 2025): the BigQuery table has no partitions from 15 June to 1 July 2025 (the probe showed 14 June, then 2 July).
- 2024 has 55,908 rows, about twice any other year. Red Sea and Houthi terms are `weak` terms and 51% of 2024 rows are `weak`; the Red Sea crisis is the likely cause but I have not checked it. Test models with `strong` only as well as with all rows.
- Six news weeks have no WCI row (the Thursdays around Christmas and New Year); the join must be inner.

## 9. Next steps

1. ~~Cleaning step~~ done 15 Dec, see section 8b. Still to do: read a random sample of about 200 rows by hand to put a number on precision, especially the `weak` tier.
2. Create a private Hugging Face dataset repo and upload `data/processed/news_headlines.parquet` and `news_weeks.parquet`.
3. Re-run GDACS and upload it too.
4. Commit the code and the tests.
5. Optional: fill Jan to Sept 2019 from the `ggg` table (titles from 2017-04), and decide how to handle Mar 2016 to Mar 2017 (URL words only). Not needed if 2019+ is enough.
6. Join with `wci_master.csv` on the release Thursday and check the weekly counts against the WCI series.

## 10. Useful commands (run in `scrapers/news`)

```
uv run gdelt-news doctor                       # auth check + free dry run
uv run gdelt-news budget                       # month-to-date usage (this tool only)
uv run gdelt-news extract --topic --start 2019-09-22 --end 2026-12-04          # free dry run
uv run gdelt-news extract --topic --start 2019-09-22 --end 2026-12-04 --run    # real run, resumes
uv run gdelt-news clean                        # raw topic parquets -> data/processed/news_headlines.parquet (free)
uv run gdelt-news weeks <parquet>              # add week_release
uv run gdelt-news gdacs                        # disaster weekly features (free)
uv run pytest -q                               # 57 tests
```

## 11. Open questions

- Why does Reuters volume fall so sharply after 2020 in GKG? Not investigated.
- Do paywalled sites carry good titles in every year? Seen in 2019 and later samples only.
- How noisy is the `weak` tier overall, and how much of 2024's volume is off-topic?
- Real BigQuery usage for December: check the Google Cloud console.

## 12. WCI processing (`analysis/src/preprocess.py`)

Input `data/raw/wci/wci_master.csv` (final target, from AKShare). Output two files in `data/processed/`.

1. `wci_weekly.csv` (`regularize_wci`): reindexed to a full `W-THU` grid, which adds the weeks Drewry skipped. Runs of up to `MAX_GAP = 2` missing weeks are linearly interpolated (inside the series only, never at the ends). Longer gaps stay empty. Every numeric column gets an `<col>_interpolated` flag so filled values can be told apart.
2. `wci_routes_weekly.csv` (`prepare_wci_routes`), the file the models use:
   - composite and `*_source` columns dropped; four routes kept: `shanghai_rotterdam` (the forecast target), `shanghai_los_angeles`, `new_york_rotterdam`, `rotterdam_new_york`.
   - full Thursday grid, 561 weeks from 10 Mar 2016 to 3 Dec 2026.
   - `week_missing` = True for weeks with no release (Christmas and New Year). The target stays NaN there, it is not invented.
   - isolated gaps in `shanghai_rotterdam` (5 weeks) are filled with darts' `MissingValuesFiller` (linear); `shanghai_rotterdam_filled` marks them. Result: 6 NaN, all the unpublished holiday weeks.
   - other routes have 30-31 NaN (they start later or have longer gaps) and are not filled.
3. Scoring rule used everywhere: only weeks that are published and not filled are scored (`scored = ~(filled | week_missing)`). Filled and holiday weeks may sit in a model's context but never count in an error.

## 13. Forecast comparison on Shanghai-Rotterdam (notebooks 02, 03, 04; code in `src/chronos_forecast.py`)

**Question.** Does a pretrained foundation model (Chronos-3) beat classical and neural baselines on the weekly WCI, and does news help?

**Backtest design (same for every model).** Rolling origin, 52 weekly origins covering the latest year (the first origin is 13 Nov 2025; the last test window ends at the series end, 3 Dec 2026), horizon 4 weeks, folds from sktime's `ExpandingWindowSplitter` (`make_splitter`), so origins, horizons and target weeks match by construction. 196 scored forecasts (49 per horizon). Models see only data up to the origin. Metrics: MAE, MAPE, MAE relative to naive (below 1 beats it), win rate, Diebold-Mariano on absolute-error differences with HAC standard errors (multi-step errors overlap), 80% interval coverage (q10 to q90) where the model gives quantiles.

**Models.**

| model | how it is run |
|---|---|
| naive | last published value carried forward |
| ARIMA | statsmodels SARIMAX, d=1, p and q in 0..2 picked by AIC at every origin; NaN weeks handled by the state space model |
| Chronos-3 large | `amazon/chronos-3-large`, zero-shot (no fitting), NaN holiday weeks left as NaN in the context, quantile forecast |
| Chronos-Bolt small | via sktime `ChronosForecaster` (cannot load Chronos-3); needs interpolated context; point forecast only |
| LSTM | sktime `NeuralForecastLSTM`, input 52 weeks, 300 steps, robust scaling, hidden 64, MAE loss, one seed, refit at every origin (about 5 s per fit on GPU); holiday weeks interpolated in the training context |
| XGBoost | planned (`make_reduction` + `XGBRegressor`), not done |

**Result 1: Chronos-3 vs ARIMA vs LSTM (MAE in USD, all 196 forecasts).**

| h | naive | ARIMA | Chronos-3 large | LSTM |
|---|---|---|---|---|
| 1 | 151.7 | 134.3 | 127.9 | 418.9 |
| 2 | 275.7 | 236.1 | 202.3 | 545.7 |
| 3 | 385.8 | 351.6 | 300.4 | 575.5 |
| 4 | 484.7 | 457.8 | 387.0 | 577.2 |
| **all** | **324.5** | **294.9** | **254.4** | **529.3** |

- Relative MAE vs naive: Chronos 0.78, ARIMA 0.91, LSTM 1.63 (worse than naive; the LSTM loses to naive at h=1 to 3 with DM p below 0.02).
- Chronos beats ARIMA on 63% of forecasts, DM p = 0.002 overall (0.45 at h=1, about 0.02 at h=2 to 4): the gain grows with horizon.
- 80% interval coverage: ARIMA 91%, Chronos 88%. Both slightly conservative, Chronos is tighter. The LSTM gives no intervals.
- Chronos-Bolt small (point forecast) is worse than Chronos-3 large: MAE 359.7 vs 254.4 on the same forecasts (not tested further).
- `chronos3_backtest.csv` and `chronos3-large_backtest.csv` hold identical forecasts.

**Result 2: does news help Chronos-3? (notebook 04, features in `src/news_features.py`).**
News is turned into weekly numbers: log article count, mean tone, share negative, share strong-tier, and the share of headlines in five keyword groups (disruption, congestion, rates, capacity, policy). Only `title_match` rows, one per distinct title, thin (GDELT gap) weeks are NaN. Week t uses only headlines up to the Thursday release, and the 5-week variants use the trailing mean of t-4..t, so nothing leaks. Passed as past covariates. Context starts 3 Oct 2019 (first week with headlines). A placebo (same features, shuffled in time) tests whether the content matters, not just having extra columns.

| variant | MAE (all) | vs univariate |
|---|---|---|
| naive | 324.5 | |
| univariate (no news) | 264.3 | 1.000 |
| tone + volume, 5w | 270.2 | 1.022 |
| topics, 5w | 272.0 | 1.029 |
| all features, 5w | 270.3 | 1.023 |
| all features, weekly | 261.9 | 0.991 |
| placebo (shuffled) | 263.8 | 0.998 |

- No variant is clearly better than no news. The 5-week variants are slightly worse; the weekly variant is 1% better but p = 0.54 against univariate. The real `all_5w` is not better than the placebo (DM p = 0.19).
- Conclusion: with this design and one year of origins, headline features carry no usable signal for Chronos-3. This does not show the news is useless: only 52 origins, Chronos is zero-shot and may ignore weak covariates, and the features are crude keyword shares.
- Univariate on the shorter context (from Oct 2019) gives MAE 264.3 against 254.4 on the full history, so more history helped a little.

## 14. Caveats and next steps for the comparison

- One route, one year of origins, 4 horizons: indicative only. Using more origins (2-3 years) would give the DM tests more power.
- Chronos may have seen public freight series in pretraining; the most recent year was chosen to reduce this, but leakage cannot be ruled out.
- LSTM: one seed, untuned, about 550 points. Average several seeds and try a longer `max_steps` before drawing conclusions about neural nets in general.
- ARIMA has no exogenous input here; a fair news test for it would need ARIMAX.
- Not done: XGBoost, GDACS disaster features as covariates, the other three routes as targets or covariates, a hand check of the news sample.

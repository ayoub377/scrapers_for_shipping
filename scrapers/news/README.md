# gdelt-news-scraper

Collects shipping/trade news metadata from GDELT via BigQuery, with guards so it cannot spend money.
Also includes a BigQuery-free fallback (GDELT DOC 2.0 API) and a full-text fetcher.

GDELT gives URL, domain, timestamp, tone, themes (and a title in `Extras`). It does **not** give article text; `fulltext` fetches that from the URLs.

## Staying at zero cost

BigQuery bills by bytes scanned (per column; `WHERE` on normal columns doesn't reduce it). Free tier: 1 TiB of scanning per month. Three layers, strongest first:

1. **Use the BigQuery sandbox: never link a billing account to the project.** Without billing, a query past the free limit fails instead of charging. This is the only layer that makes a charge impossible. Sandbox tables expire after 60 days, which is why this tool downloads straight to local Parquet and creates no BigQuery tables.
2. **Server-side cap:** every real query is sent with `maximum_bytes_billed` (the smaller of the per-query cap and what's left of this month's budget).
3. **Local ledger (`data/raw/news/ledger.json`):** every query is dry-run first (dry runs are free) and refused if it would pass `monthly_cap_gib` (default 800 of 1024) or `per_query_cap_gib` (default 150). It only counts queries made through this tool, hence the margin.

If you ever do link billing: also lower the project's BigQuery "Query usage per day" quota in the GCP console (IAM & Admin → Quotas). Budget alerts only email you; they don't stop spending.

Every GKG query must carry a `_PARTITIONTIME` filter (enforced in code and tested), and dates are validated and inlined so partition pruning is certain.

### Will the whole 2016-2026 pull fit in the free tier?

Unknown until you dry-run it, and it may not fit in one month. `V2Themes` and `Extras` are the heavy columns, so the default is `--columns lean` (no themes, no title). `extract` works month by month, skips months already on disk, and **stops cleanly when the month's budget is used up**. Run it again next month and it resumes. If the totals look too big, use `doc-fetch` instead (free, no tone/themes).

## Setup (PowerShell)

```powershell
cd scrapers/news
uv sync

# one-time Google setup
gcloud auth application-default login
# create a project in the console WITHOUT billing, then:
$env:GCP_PROJECT = "your-sandbox-project-id"     # or edit config.toml
```

## Workflow

```powershell
uv run gdelt-news doctor                     # auth check + free dry run of one day
uv run gdelt-news discover --start 2024-01-15 --end 2024-01-22          # dry run: shows GiB
uv run gdelt-news discover --start 2024-01-15 --end 2024-01-22 --run   # saves ../../data/raw/news/discover_*.csv
uv run gdelt-news discover --start 2017-01-16 --end 2017-01-23 --run   # domains differ by year
# edit config.toml [domains] with the exact strings you saw

uv run gdelt-news extract                    # DRY RUN of every month: per-month GiB + total
uv run gdelt-news extract --run              # real run, stops when the monthly budget is hit
uv run gdelt-news budget                     # month-to-date usage

uv run gdelt-news weeks ../../data/raw/news/gkg/<file>.parquet    # adds week_release (Thu 12:00 UK windows)
uv run gdelt-news fulltext "../../data/raw/news/gkg/*.parquet" --limit 50   # trial run first
```

Free fallback (no BigQuery, resumable, ~5 s per call so run it overnight):

```powershell
uv run gdelt-news doc-fetch --start 2017-01-01
```

## Disaster events (GDACS)

Free, no key, no BigQuery. Earthquakes, tropical cyclones, floods and volcanoes (all alert levels) on the Shanghai-Rotterdam route, turned into weekly features:

```powershell
uv run gdelt-news gdacs                                   # 2016-01-01 -> today (~30-60 min first time)
uv run gdelt-news gdacs --hazards EQ,TC,FL,VO,DR,WF       # add droughts, wildfires
```

Writes to `data/raw/news/gdacs/`: `raw/<HZ>_<year>.parquet` (download cache; past years are reused, the current year is refetched), `tc_tracks.parquet` (zones each cyclone track crosses), `events.parquet` (one row per event, worldwide), `route_events.parquet` (events in a route zone), `weekly.parquet` (one row per `week_release`, same Thursday rule as the news, so it joins on `week_release`).

- Zones are rough lon/lat boxes in `src/gdelt_news/gdacs.py` (`ZONES`), tagged `main` (Suez route) or `diversion` (Cape route). They are the main modelling choice.
- Earthquakes, floods, volcanoes match on their point. Cyclones match if any vertex of their track geometry is in a zone (the event list gives only one point per storm).
- Per zone and per route: `_active` (events active during the week), `_max_alert` (0 none, 1 green, 2 orange, 3 red), `_new_orange_red` (orange/red events starting in the week).
- **Look-ahead:** `alertlevel` is the event's latest level, not the level known at the time. Treat `_max_alert` and `_new_orange_red` with care in a forecasting model.
- Some GDACS records are mislabelled (e.g. a "Flood in Panama" with a point in northern Spain); matching uses the coordinates.

## Timestamp discipline

Origin Thursday *t* news window = [Thursday *t-7* 12:00 UK, Thursday *t* 12:00 UK): an article counts for *t* only if GDELT saw it strictly before Drewry's 12:00 UK release on *t*; one seen exactly at 12:00 goes to the next week. GKG's `DATE` is a UTC timestamp, so the cutoff is precise: 12:00 UTC in winter (GMT), 11:00 UTC in summer (BST). `weeks` assigns each article's `week_release` date using this rule. Articles in the window that cite the just-released index value are the leakage set; flag them in your analysis.

## Notes

- Paywalled domains (`config.toml [paywalled]`) are skipped by `fulltext`; keep their title and tone only.
- Don't redistribute raw article text.
- Outputs live in `data/raw/news/` at the repository root (gitignored).
- `uv run pytest` runs the offline tests (budget guard, query safety, week boundaries, DOC API splitting). BigQuery itself is not exercised by tests; `doctor` is the live check.

# freight-forecasting

| Folder | Contents |
|---|---|
| `scrapers/news/` | GDELT news and GDACS disasters (`gdelt-news`) |
| `scrapers/wci/` | Drewry World Container Index |
| `data/raw/` | Scraper output. Only the WCI files are in git |
| `data/processed/` | Cleaned and merged data (not in git) |
| `analysis/` | Notebooks and reusable code |

Each of `scrapers/news`, `scrapers/wci` and `analysis` has its own environment: run `uv sync` inside it.

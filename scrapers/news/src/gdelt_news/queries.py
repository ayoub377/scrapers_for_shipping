"""SQL builders. Every query is partition-filtered and selects the fewest columns it can.

BigQuery bills per column scanned and WHERE filters on ordinary columns do not reduce the
scan, so the only cost levers are: the `_PARTITIONTIME` range, and which columns you select.
Dates are validated and inlined as literals (not parameters) so partition pruning is certain.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

# columns mode -> extra SELECT expressions beyond the always-on core
CORE = [
    "g.DATE AS gkg_ts",
    "g.SourceCommonName AS domain",
    "g.DocumentIdentifier AS url",
    "g.V2Tone AS tone",
]
THEMES = "g.V2Themes AS themes"
TITLE = "REGEXP_EXTRACT(g.Extras, r'<PAGE_TITLE>(.*?)</PAGE_TITLE>') AS title"
COLUMN_MODES = {
    "lean": CORE,  # cheapest: URL slug usually contains the headline
    "themes": CORE + [THEMES],
    "titles": CORE + [TITLE],  # Extras is a heavy column
    "full": CORE + [THEMES, TITLE],
}

_THEME_RE = re.compile(r"^[A-Z0-9_]+$")
_TABLE_RE = re.compile(r"^[\w.-]+$")


def _day(value: date | str) -> str:
    return (value if isinstance(value, date) else date.fromisoformat(value)).isoformat()


def partition_filter(start: date | str, end: date | str) -> str:
    """Half-open [start, end) filter on the ingestion-time partition."""
    return f"_PARTITIONTIME >= TIMESTAMP('{_day(start)}') AND _PARTITIONTIME < TIMESTAMP('{_day(end)}')"


def assert_partition_filtered(sql: str) -> None:
    if "_PARTITIONTIME" not in sql:
        raise ValueError("refusing to run a GKG query without a _PARTITIONTIME filter")


def _table(table: str) -> str:
    if not _TABLE_RE.match(table):
        raise ValueError(f"suspicious table name: {table!r}")
    return table


def discover_sql(table: str, start, end, theme: str = "MARITIME", limit: int = 300) -> str:
    if not _THEME_RE.match(theme):
        raise ValueError(f"theme must match [A-Z0-9_]+, got {theme!r}")
    sql = f"""
SELECT SourceCommonName AS domain, COUNT(*) AS n
FROM `{_table(table)}`
WHERE {partition_filter(start, end)}
  AND V2Themes LIKE '%{theme}%'
GROUP BY 1 ORDER BY n DESC LIMIT {int(limit)}
""".strip()
    assert_partition_filtered(sql)
    return sql


def extract_sql(table: str, start, end, columns: str = "lean") -> str:
    if columns not in COLUMN_MODES:
        raise ValueError(f"columns must be one of {sorted(COLUMN_MODES)}")
    select = ",\n  ".join(COLUMN_MODES[columns])
    sql = f"""
SELECT
  {select}
FROM `{_table(table)}` g
WHERE {partition_filter(start, end)}
  AND g.SourceCommonName IN UNNEST(@domains)
""".strip()
    assert_partition_filtered(sql)
    return sql


def month_chunks(start: date, end: date) -> list[tuple[date, date]]:
    """Calendar-month [s, e) chunks covering [start, end). First/last may be partial."""
    out, cur = [], start
    while cur < end:
        nxt = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        out.append((cur, min(nxt, end)))
        cur = nxt
    return out


def year_chunks(start: date, end: date) -> list[tuple[date, date]]:
    out, cur = [], start
    while cur < end:
        nxt = date(cur.year + 1, 1, 1)
        out.append((cur, min(nxt, end)))
        cur = nxt
    return out


def chunks(start: date, end: date, size: str = "month") -> list[tuple[date, date]]:
    return {"month": month_chunks, "year": year_chunks}[size](start, end)


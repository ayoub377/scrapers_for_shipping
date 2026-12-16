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


# --- topic filter: container-shipping news from ANY site -------------------------------------
# Matched against the page title plus the URL, lower-cased, with every run of non-alphanumerics
# collapsed to one space (so "hapag-lloyd" and "Hapag Lloyd" both become "hapag lloyd" and \b
# works on URL slugs). STRONG terms count alone. WEAK terms are ambiguous (container = docker,
# red sea = holidays, MSC = software) and only count next to a shipping-context word.
TOPIC_STRONG = [
    r"containerships?", r"container ships?", r"shipping containers?", r"container shipping",
    r"container lines?", r"container rates?", r"sea freight", r"ocean freight", r"freight rates?",
    r"teus?", r"shipping lines?", r"liner shipping", r"port congestion", r"port strikes?",
    r"dock ?workers?", r"blank sailings?", r"maersk", r"hapag lloyd", r"cma cgm", r"cosco",
    r"mediterranean shipping company", r"ocean network express", r"evergreen (marine|line)",
    r"drewry", r"shanghai (containerized )?freight index", r"scfi", r"suez canal", r"panama canal",
    r"bab el mandeb",
]
TOPIC_WEAK = [r"containers?", r"liners?", r"msc", r"evergreen", r"red sea", r"houthis?",
              r"cape of good hope"]
TOPIC_CONTEXT = [r"ships?", r"shipping", r"freight", r"cargo", r"ports?", r"vessels?", r"maritime",
                 r"tankers?", r"carriers?", r"logistics", r"supply chain", r"rates?", r"teus?"]


def _alt(terms: list[str]) -> str:
    return r"\b(" + "|".join(terms) + r")\b"


def topic_regexes() -> tuple[str, str, str]:
    return _alt(TOPIC_STRONG), _alt(TOPIC_WEAK), _alt(TOPIC_CONTEXT)


def topic_sql(table: str, start, end) -> str:
    """Container-shipping articles from every site (no domain list). Returns CORE + title + tier.

    The filter only shrinks the OUTPUT; the scan cost is the same as `titles` mode, because
    BigQuery bills the columns read, not the rows kept.
    """
    strong, weak, ctx = topic_regexes()
    sql = f"""
WITH g AS (
  SELECT
    {(','+chr(10)+'    ').join(CORE)},
    {TITLE}
  FROM `{_table(table)}` g
  WHERE {partition_filter(start, end)}
), n AS (
  SELECT *, REGEXP_REPLACE(LOWER(CONCAT(IFNULL(title, ''), ' ', url)), r'[^a-z0-9]+', ' ') AS txt
  FROM g
)
SELECT gkg_ts, domain, url, tone, title,
  IF(REGEXP_CONTAINS(txt, r'{strong}'), 'strong', 'weak') AS tier
FROM n
WHERE REGEXP_CONTAINS(txt, r'{strong}')
   OR (REGEXP_CONTAINS(txt, r'{weak}') AND REGEXP_CONTAINS(txt, r'{ctx}'))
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


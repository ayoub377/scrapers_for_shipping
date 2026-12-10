from datetime import date, datetime, timezone

import pytest

from gdelt_news import queries
from gdelt_news.budget import GIB, Ledger, MonthlyBudgetExceeded, QueryTooLarge

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)


def ledger(tmp_path, monthly=100, per_query=40):
    return Ledger(tmp_path / "l.json", monthly * GIB, per_query * GIB)


def test_per_query_cap(tmp_path):
    with pytest.raises(QueryTooLarge):
        ledger(tmp_path).check(41 * GIB, NOW)


def test_monthly_cap_accumulates(tmp_path):
    led = ledger(tmp_path)
    led.record("a", 35 * GIB, NOW)
    led.record("b", 35 * GIB, NOW)
    led.check(30 * GIB, NOW)  # 100 exactly: allowed
    with pytest.raises(MonthlyBudgetExceeded):
        led.check(31 * GIB, NOW)


def test_new_month_resets(tmp_path):
    led = ledger(tmp_path)
    led.record("a", 90 * GIB, NOW)
    led.check(40 * GIB, datetime(2027, 1, 1, tzinfo=timezone.utc))


def test_every_builder_has_partition_filter():
    for sql in (
        queries.discover_sql("gdelt-bq.gdeltv2.gkg_partitioned", "2024-01-15", "2024-01-22"),
        *(queries.extract_sql("gdelt-bq.gdeltv2.gkg_partitioned", "2024-01-01", "2024-02-01", m)
          for m in queries.COLUMN_MODES),
    ):
        assert "_PARTITIONTIME >=" in sql and "_PARTITIONTIME <" in sql


def test_lean_skips_heavy_columns():
    sql = queries.extract_sql("t", "2024-01-01", "2024-02-01", "lean")
    assert "V2Themes" not in sql and "Extras" not in sql
    assert "Extras" in queries.extract_sql("t", "2024-01-01", "2024-02-01", "titles")


@pytest.mark.parametrize("bad", ["2024-01-01'; DROP TABLE x;--", "not-a-date"])
def test_bad_dates_rejected(bad):
    with pytest.raises(ValueError):
        queries.extract_sql("t", bad, "2024-02-01")


def test_bad_theme_and_table_rejected():
    with pytest.raises(ValueError):
        queries.discover_sql("t", "2024-01-01", "2024-01-08", "X' OR '1'='1")
    with pytest.raises(ValueError):
        queries.extract_sql("t`; DROP", "2024-01-01", "2024-02-01")


def test_month_chunks_cover_range_exactly():
    ch = queries.month_chunks(date(2016, 1, 1), date(2017, 1, 1))
    assert len(ch) == 12 and ch[0] == (date(2016, 1, 1), date(2016, 2, 1))
    assert ch[-1] == (date(2016, 12, 1), date(2017, 1, 1))
    partial = queries.month_chunks(date(2026, 11, 15), date(2026, 12, 8))
    assert partial == [(date(2026, 11, 15), date(2026, 12, 1)), (date(2026, 12, 1), date(2026, 12, 8))]


def test_paywalled_domains_excluded_from_extract(tmp_path):
    from gdelt_news import config

    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[domains]\ntrade_press = ["gcaptain.com", "joc.com", "news.ft.com"]\nmajors = ["reuters.com"]\n'
        '[paywalled]\ndomains = ["joc.com", "ft.com"]\n',
        encoding="utf-8",
    )
    s = config.load(cfg)
    assert s.domains == ("gcaptain.com", "reuters.com")
    assert s.excluded == ("joc.com", "news.ft.com")

    cfg.write_text(cfg.read_text(encoding="utf-8").replace("[paywalled]\n", "[paywalled]\nexclude = false\n"), encoding="utf-8")
    s = config.load(cfg)
    assert s.domains == ("gcaptain.com", "joc.com", "news.ft.com", "reuters.com")
    assert s.excluded == ()

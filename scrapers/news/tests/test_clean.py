from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from gdelt_news import clean


def _row(ts, domain, title, url=None, tier="strong", tone="-1.5,1,2,3,20,0,300"):
    return {"gkg_ts": ts, "domain": domain, "url": url or f"https://{domain}/{abs(hash((ts, title)))}",
            "tone": tone, "title": title, "tier": tier}


COVER = (datetime(2019, 12, 1, tzinfo=timezone.utc), datetime(2020, 2, 1, tzinfo=timezone.utc))


# --- topic re-check -------------------------------------------------------------------------
def test_lowercase_teu_is_not_the_container_unit():
    assert clean.topic_tier("Trucs per conservar el teu bany", "https://x.cat/a") is None
    assert clean.topic_tier("A tus amigos, os teus", "https://x.pt/a") is None


def test_uppercase_teu_counts_even_glued_to_digits():
    assert clean.topic_tier("Hapag ships 14,000 TEU", "https://x.com/a") == "strong"
    assert clean.topic_tier("HMM 24000TEU vessels", "https://x.com/a") == "strong"
    assert clean.topic_tier("2만4000TEU급 12척", "https://x.com/a") == "strong"


def test_strong_weak_and_none():
    assert clean.topic_tier("Maersk cuts capacity", "https://x.com/a") == "strong"
    assert clean.topic_tier("Houthi attack hits cargo ship", "https://x.com/a") == "weak"
    assert clean.topic_tier("Houthi leader gives speech", "https://x.com/a") is None


# --- titles ---------------------------------------------------------------------------------
def test_normalise_decodes_entities_and_whitespace():
    assert clean.normalise_title("Rates&#x2013;up  &amp;\n down ") == "Rates–up & down"
    assert clean.normalise_title(None) == ""


def test_unusable_titles():
    assert not clean.title_is_usable("")
    assert not clean.title_is_usable("StackPath")
    assert not clean.title_is_usable("Just a moment...")
    assert not clean.title_is_usable("x" * 301)
    assert clean.title_is_usable("Panama Canal")


def test_parse_tone():
    assert clean.parse_tone("-2.5,1,3,4,20,0,668") == (-2.5, 668)
    assert clean.parse_tone("") == (None, None)
    assert clean.parse_tone("abc") == (None, None)


# --- files ----------------------------------------------------------------------------------
def test_select_files_skips_title_less_and_unnamed():
    names = ["gkg_topic_2019-06-01_2019-07-01.parquet", "gkg_topic_2019-09-22_2019-10-01.parquet",
             "gkg_topic_2019-10-01_2019-11-01.parquet", "notes.parquet"]
    kept, skipped = clean.select_files([Path(n) for n in names])
    assert [p.name for p in kept] == names[1:3]
    assert {p.name for p in skipped} == {names[0], names[3]}


def test_coverage_from_names():
    c0, c1 = clean.coverage_of([Path("gkg_topic_2019-09-22_2019-10-01.parquet"),
                                Path("gkg_topic_2019-10-01_2019-11-01.parquet")])
    assert c0 == datetime(2019, 9, 22, tzinfo=timezone.utc)
    assert c1 == datetime(2019, 11, 1, tzinfo=timezone.utc)


# --- whole pipeline on a small frame ----------------------------------------------------------
def test_clean_frame_rules_and_report():
    rows = [
        _row(20200103100000, "a.com", "Maersk cuts capacity"),
        _row(20200103110000, "a.com", "Maersk cuts capacity"),                     # same domain+title+week
        _row(20200104100000, "b.com", "Maersk Cuts Capacity!"),                    # syndicated copy
        _row(20200103120000, "c.com", "Maersk cuts capacity", url="https://c.com/1"),
        _row(20200103130000, "c.com", "Maersk cuts capacity again", url="https://c.com/1"),  # dup URL
        _row(20200103100000, "d.com", ""),                                         # empty title
        _row(20200103100000, "d.com", "StackPath"),                                # bot wall
        _row(20200103100000, "e.cat", "El teu gos Hapag"),                         # lowercase teu, no topic
        _row(20191202100000, "f.com", "Hapag-Lloyd orders ships"),                 # partial week at the start
    ]
    out, rep = clean.clean_frame(pd.DataFrame(rows), coverage=COVER, max_per_domain_week=0)
    assert rep["input"] == 9
    assert rep["bad_title"] == 2
    assert rep["partial_week"] == 1
    assert rep["dup_url"] == 1
    assert rep["dup_domain_title_week"] == 1
    assert set(out["domain"]) == {"a.com", "b.com", "c.com"}
    assert (out["week_release"] == date(2020, 1, 9)).all()
    maersk = out[out["title"].str.lower().str.startswith("maersk cuts capacity")]
    assert (maersk["syndicated_domains"] == 3).all()
    assert out["tone"].iloc[0] == -1.5 and int(out["word_count"].iloc[0]) == 300
    assert out["seen_at"].dt.tz is not None


def test_noon_boundary_goes_to_next_week():
    rows = [_row(20200109115959, "a.com", "Maersk news one"), _row(20200109120000, "a.com", "Maersk news two")]
    out, _ = clean.clean_frame(pd.DataFrame(rows), coverage=COVER, max_per_domain_week=0)
    got = dict(zip(out["title"], out["week_release"]))
    assert got["Maersk news one"] == date(2020, 1, 9)
    assert got["Maersk news two"] == date(2020, 1, 16)


def test_cap_per_domain_week_keeps_strong_first():
    rows = [
        _row(20200103100000, "a.com", "Houthi attack hits cargo ship", tier="weak"),
        _row(20200103100100, "a.com", "Maersk cuts capacity"),
        _row(20200103100200, "a.com", "Hapag-Lloyd orders ships"),
        _row(20200103100300, "b.com", "Houthi strike on cargo vessel", tier="weak"),
    ]
    out, rep = clean.clean_frame(pd.DataFrame(rows), coverage=COVER, max_per_domain_week=2)
    assert rep["capped"] == 1
    a = out[out["domain"] == "a.com"]
    assert len(a) == 2 and (a["tier"] == "strong").all()
    assert (out["domain"] == "b.com").sum() == 1


def test_tier_is_recomputed_not_trusted():
    rows = [_row(20200103100000, "a.com", "Houthi attack hits cargo ship", tier="strong")]
    out, _ = clean.clean_frame(pd.DataFrame(rows), coverage=COVER, max_per_domain_week=0)
    assert out["tier"].iloc[0] == "weak"


def test_week_coverage_flags_gap_weeks():
    rows = [_row(20200103100000 + i * 1000000, "a.com", f"Maersk story {i}") for i in range(6)]   # Jan 3..8, week of Jan 9
    rows += [_row(20200124100000, "a.com", "Maersk late story")]                                   # Fri after the Jan 23 release: week of Jan 30, 1 day only
    out, _ = clean.clean_frame(pd.DataFrame(rows), coverage=COVER, max_per_domain_week=0)
    cov = clean.week_coverage(out).set_index("week_release")
    assert list(cov.index) == [date(2020, 1, 9), date(2020, 1, 16), date(2020, 1, 23), date(2020, 1, 30)]
    assert cov.loc[date(2020, 1, 16), "articles"] == 0 and cov.loc[date(2020, 1, 16), "thin"]
    assert not cov.loc[date(2020, 1, 9), "thin"]
    assert cov.loc[date(2020, 1, 30), "days_covered"] == 1


def test_title_match_flags_url_only_rows():
    rows = [_row(20200103100000, "a.com", "Quarterly profit jumps", url="https://a.com/maersk-profit-jumps"),
            _row(20200103100100, "a.com", "Maersk profit jumps", url="https://a.com/x")]
    out, _ = clean.clean_frame(pd.DataFrame(rows), coverage=COVER, max_per_domain_week=0)
    got = dict(zip(out["title"], out["title_match"]))
    assert got == {"Quarterly profit jumps": False, "Maersk profit jumps": True}

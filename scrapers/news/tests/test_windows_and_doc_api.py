from datetime import date, datetime, timedelta, timezone

import pandas as pd

from gdelt_news import doc_api
from gdelt_news.windows import UK, add_week_column, release_for, window_for_release


def utc(y, m, d, h=0, mi=0, s=0):
    return datetime(y, m, d, h, mi, s, tzinfo=timezone.utc)


def test_winter_release_day_split():
    # Thu 2024-01-18 12:00 UK (GMT) == 12:00 UTC
    assert release_for(utc(2024, 1, 18, 10, 59)).date() == date(2024, 1, 18)
    assert release_for(utc(2024, 1, 18, 11, 59, 59)).date() == date(2024, 1, 18)
    assert release_for(utc(2024, 1, 18, 12, 0, 0)).date() == date(2024, 1, 25)  # at release: next week
    assert release_for(utc(2024, 1, 18, 13, 0)).date() == date(2024, 1, 25)


def test_summer_release_day_split():
    # Thu 2024-07-04 12:00 BST == 11:00 UTC
    assert release_for(utc(2024, 7, 4, 10, 59)).date() == date(2024, 7, 4)
    assert release_for(utc(2024, 7, 4, 10, 59, 59)).date() == date(2024, 7, 4)
    assert release_for(utc(2024, 7, 4, 11, 0, 0)).date() == date(2024, 7, 11)  # at release: next week
    assert release_for(utc(2024, 7, 4, 11, 30)).date() == date(2024, 7, 11)  # 11:30 UTC = 12:30 BST
    assert release_for(utc(2024, 7, 4, 13, 0)).date() == date(2024, 7, 11)


def test_window_start_is_previous_release():
    # Just after the previous Thursday's release belongs to this week
    assert release_for(utc(2024, 1, 11, 12, 0, 0)).date() == date(2024, 1, 18)
    assert release_for(utc(2024, 1, 11, 11, 59, 59)).date() == date(2024, 1, 11)


def test_boundary_rows_in_a_dataframe():
    df = pd.DataFrame({"gkg_ts": [20240118105900, 20240118130000, 20240704105900, 20240704130000]})
    got = add_week_column(df)["week_release"].tolist()
    assert got == [date(2024, 1, 18), date(2024, 1, 25), date(2024, 7, 4), date(2024, 7, 11)]


def test_window_is_seven_days_even_across_dst():
    start, end = window_for_release(release_for(utc(2024, 4, 2)))  # week containing the March 31 change
    assert start.hour == end.hour == 12 and start.tzinfo is not None
    assert end.date() - start.date() == timedelta(days=7)


def test_vectorised_matches_scalar():
    stamps = [utc(2024, 1, 18, 11, 59, 59), utc(2024, 1, 18, 12), utc(2024, 1, 18, 12, 0, 1),
              utc(2024, 7, 4, 10, 59, 59), utc(2024, 7, 4, 11), utc(2024, 7, 4, 11, 0, 1), utc(2024, 3, 31, 0, 30), utc(2024, 10, 27, 1, 30)]
    df = pd.DataFrame({"gkg_ts": [int(t.strftime("%Y%m%d%H%M%S")) for t in stamps]})
    got = add_week_column(df)["week_release"].tolist()
    assert got == [release_for(t).astimezone(UK).date() for t in stamps]


class FakeSession:
    """Returns 250 articles for any window longer than 1 day, else 3."""

    def __init__(self):
        self.headers, self.calls = {}, 0

    def get(self, url, params, timeout):
        self.calls += 1
        fmt = "%Y%m%d%H%M%S"
        span = datetime.strptime(params["enddatetime"], fmt) - datetime.strptime(params["startdatetime"], fmt)
        n = 250 if span > timedelta(days=1) else 3

        class R:
            status_code, text = 200, "{}"

            def json(self_inner):
                return {"articles": [{"url": f"u{self.calls}-{i}"} for i in range(n)]}

        return R()


def test_cap_hit_splits_window():
    sess = FakeSession()
    client = doc_api.DocApiClient(session=sess, delay=0, sleep=lambda s: None)
    arts = client.window("x.com", utc(2024, 1, 1), utc(2024, 1, 8))
    assert sess.calls > 1 and len(arts) < 250 * sess.calls
    assert all(not a["url"].startswith("u1-") for a in arts)  # the capped parent result was discarded

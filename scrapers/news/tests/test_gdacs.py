from datetime import date
from types import SimpleNamespace

import pandas as pd

from gdelt_news import gdacs

NAN = float("nan")


def ev(eventtype="EQ", lon=NAN, lat=NAN, track_zones=None):
    return SimpleNamespace(eventtype=eventtype, lon=lon, lat=lat, track_zones=track_zones)


def test_point_inside_zone():
    assert gdacs.zones_for(ev(lon=4.5, lat=52.0)) == ["channel_north_sea"]  # Rotterdam
    assert gdacs.zones_for(ev(lon=-128.5, lat=20.6)) == []  # east Pacific
    assert gdacs.zones_for(ev()) == []  # no coordinates


def test_track_counts_only_for_cyclones():
    assert gdacs.zones_for(ev("TC", lon=140.0, lat=30.0, track_zones="south_china_sea")) == ["south_china_sea"]
    assert gdacs.zones_for(ev("FL", lon=140.0, lat=30.0, track_zones="south_china_sea")) == []
    assert gdacs.zones_for(ev("TC", lon=140.0, lat=30.0, track_zones=NAN)) == []  # track not fetched


def test_track_crossing_date_line_matches_nothing_on_route():
    # HONE-24 (2024): Hawaii westward across 180. A min/max box spans -180..180 and hit 9 zones.
    hone = [(-155.0, 18.0), (-170.0, 20.0), (179.3, 26.3), (175.0, 28.0)]
    assert gdacs.track_zones(hone) == []


def test_track_vertices_pick_zones():
    gaemi = [(130.0, 20.0), (121.5, 24.5), (119.0, 26.0), (118.0, 27.0)]  # Taiwan into Fujian
    assert gdacs.track_zones(gaemi) == ["south_china_coast"]


def route(*events):
    df = pd.DataFrame(events, columns=["fromdate", "todate", "alertscore", "zones"])
    for c in ("fromdate", "todate"):
        df[c] = pd.to_datetime(df[c], utc=True)
    return df


def test_week_boundary_winter_and_summer():
    # Thu 2024-01-18 release = 12:00 UTC; Thu 2024-07-04 release = 11:00 UTC (BST)
    r = route(
        ("2024-01-18 11:59", "2024-01-18 11:59", 3, ["red_sea"]),
        ("2024-01-18 12:00", "2024-01-18 12:00", 2, ["red_sea"]),
        ("2024-07-04 10:59", "2024-07-04 10:59", 2, ["red_sea"]),
        ("2024-07-04 11:00", "2024-07-04 11:00", 3, ["red_sea"]),
    )
    wk = gdacs.weekly_features(r, date(2024, 1, 1), date(2024, 7, 31)).set_index("week_release")
    assert wk.loc[date(2024, 1, 18), "red_sea_new_orange_red"] == 1
    assert wk.loc[date(2024, 1, 18), "red_sea_max_alert"] == 3
    assert wk.loc[date(2024, 1, 25), "red_sea_new_orange_red"] == 1
    assert wk.loc[date(2024, 1, 25), "red_sea_max_alert"] == 2
    assert wk.loc[date(2024, 7, 4), "red_sea_max_alert"] == 2
    assert wk.loc[date(2024, 7, 11), "red_sea_max_alert"] == 3
    assert wk.loc[date(2024, 7, 11), "main_route_active"] == 1
    assert wk.loc[date(2024, 7, 11), "diversion_route_active"] == 0


def test_long_event_active_in_every_week_it_spans():
    r = route(("2024-01-10", "2024-01-30", 1, ["red_sea", "suez_east_med"]))
    wk = gdacs.weekly_features(r, date(2024, 1, 1), date(2024, 2, 15)).set_index("week_release")
    assert wk["red_sea_active"].tolist() == [0, 1, 1, 1, 1, 0, 0]  # Jan 4, 11, 18, 25, Feb 1, 8, 15
    assert wk["main_route_active"].max() == 1  # two zones, counted once on the route


def test_release_thursdays():
    assert gdacs.release_thursdays(date(2024, 1, 1), date(2024, 1, 18)) == [
        date(2024, 1, 4), date(2024, 1, 11), date(2024, 1, 18)]


class FakeResp:
    def __init__(self, n):
        self.status_code, self.text, self._n = 200, "x", n

    def raise_for_status(self):
        pass

    def json(self):
        return {"features": [{"properties": {}}] * self._n}


class FakeSession:
    """Returns 100 (a full page) for windows longer than 3 days, else 5."""

    def __init__(self):
        self.headers, self.calls = {}, []

    def get(self, url, params, timeout):
        d0, d1 = date.fromisoformat(params["fromdate"]), date.fromisoformat(params["todate"])
        self.calls.append((d0, d1))
        return FakeResp(100 if (d1 - d0).days > 3 else 5)


def test_full_page_is_split_without_gaps_or_overlap():
    s = FakeSession()
    c = gdacs.GdacsClient("test", delay=0, session=s, sleep=lambda _: None)
    feats = c.events("EQ", date(2024, 1, 1), date(2024, 1, 31))
    leaves = sorted(w for w in s.calls if (w[1] - w[0]).days <= 3)
    assert leaves[0][0] == date(2024, 1, 1) and leaves[-1][1] == date(2024, 1, 31)
    assert all((b[0] - a[1]).days == 1 for a, b in zip(leaves, leaves[1:]))
    assert len(feats) == 5 * len(leaves)


def test_dedupe_keeps_max_alert_and_widest_span():
    raw = pd.DataFrame([
        {"eventtype": "TC", "eventid": 1, "episodeid": 3, "alertlevel": "Green", "alertscore": 1,
         "fromdate": "2024-01-01T00:00:00", "todate": "2024-01-05T00:00:00"},
        {"eventtype": "TC", "eventid": 1, "episodeid": 9, "alertlevel": "Red", "alertscore": 3,
         "fromdate": "2024-01-02T00:00:00", "todate": "2024-01-09T00:00:00"},
    ])
    out = gdacs.dedupe(raw)
    assert len(out) == 1
    row = out.iloc[0]
    assert row.alertscore == 3 and row.last_episode == 9
    assert row.fromdate == pd.Timestamp("2024-01-01", tz="UTC") and row.todate == pd.Timestamp("2024-01-09", tz="UTC")

"""GDACS disaster events along the Shanghai-Rotterdam route, as weekly features.

GDACS (Global Disaster Alert and Coordination System) has a free public API, no key.
`gdelt-news gdacs`:
  1. downloads every event of the chosen hazards (earthquakes, tropical cyclones,
     floods, volcanoes, ...) at all alert levels, cached per hazard-year so a rerun
     only refetches the current year,
  2. for tropical cyclones, fetches the storm's track geometry: the event list only
     gives one point per event (its bbox is that point), so without it a storm
     crossing a zone is missed,
  3. keeps events whose point, or any point of a cyclone's track, is in a route zone,
  4. builds one row per release Thursday with features per zone and per route.

Weeks use the same rule as the news (windows.py): release Thursday t covers
[Thu t-7 12:00 UK, Thu t 12:00 UK). GDACS dates are UTC.

Look-ahead caveat: an event's `alertlevel` is its latest value, not the value known
at the time. A storm that turned red later counts as red in every week it was active.
`new_orange_red` keys on the start date and has the same issue.

Outputs (data/gdacs/):
    raw/<HZ>_<year>.parquet   events as downloaded, one file per hazard-year
    tc_tracks.parquet         zones each cyclone track passes through, one row per episode
    events.parquet            every event worldwide, one row per event
    route_events.parquet      events touching a route zone (`zones` is ';'-joined)
    weekly.parquet            one row per release Thursday (`week_release`)

The zones are rough boxes (lon_min, lat_min, lon_max, lat_max), the main modelling choice.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from .windows import UK, THURSDAY, window_for_release

API = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
GEOMETRY_API = "https://www.gdacs.org/gdacsapi/api/polygons/getgeometry"
PAGE_CAP = 100  # GDACS returns at most this many events per request

# main = normal Suez route; diversion = Cape of Good Hope route used when the Red Sea is avoided
ZONES = {
    "shanghai_ningbo":      ((119.5, 28.0, 123.5, 32.5), "main"),
    "south_china_coast":    ((112.0, 20.0, 122.0, 26.5), "main"),   # Taiwan Strait, Yantian, HK
    "south_china_sea":      ((105.0, 3.0, 120.0, 20.0), "main"),
    "singapore_malacca":    ((95.0, -2.0, 105.0, 7.0), "main"),
    "sri_lanka_indian_oc":  ((75.0, 2.0, 90.0, 12.0), "main"),
    "arabian_sea":          ((52.0, 8.0, 75.0, 18.0), "main"),
    "gulf_aden_bab_mandeb": ((42.0, 10.0, 52.0, 15.5), "main"),
    "red_sea":              ((32.0, 12.0, 44.0, 30.0), "main"),
    "suez_east_med":        ((24.0, 29.0, 36.0, 37.0), "main"),
    "central_west_med":     ((-6.0, 34.0, 24.0, 39.0), "main"),     # to Gibraltar
    "iberia_biscay":        ((-12.0, 36.0, -1.0, 48.0), "main"),
    "channel_north_sea":    ((-6.0, 48.0, 9.0, 55.0), "main"),      # incl. Rotterdam
    "cape_good_hope":       ((10.0, -38.0, 35.0, -25.0), "diversion"),
    "west_africa_atlantic": ((-25.0, -25.0, 15.0, 30.0), "diversion"),
}
ALERT_SCORE = {"Green": 1, "Orange": 2, "Red": 3}
# Hazards whose track geometry counts; others need their point inside a zone. Zones are
# tested per track vertex, not with one box: a box around a storm crossing the date line
# spans -180..180 and would match every zone.
TRACK_HAZARDS = ("TC",)


class GdacsClient:
    def __init__(self, user_agent: str, delay: float = 1.0, session=None, sleep=time.sleep):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        self.delay = delay
        self.sleep = sleep
        self.failed: list[str] = []

    def _get(self, url: str, params: dict, what: str):
        """Parsed JSON, {} for an empty answer, or None after 4 failed attempts."""
        for attempt in range(4):
            try:
                self.sleep(self.delay)
                r = self.session.get(url, params=params, timeout=60)
                if r.status_code in (204, 404) or not r.text.strip():
                    return {}
                r.raise_for_status()
                return r.json()
            except Exception as e:  # network errors, 5xx, bad JSON
                print(f"   {what}: {e.__class__.__name__}, retry {attempt + 1}")
                self.sleep(5 * (attempt + 1))
        self.failed.append(what)
        print(f"   {what}: FAILED")
        return None

    def events(self, hazard: str, d0: date, d1: date) -> list[dict]:
        """Events of one hazard between two dates (inclusive). A full page is split in half
        until each half fits."""
        params = {"eventlist": hazard, "fromdate": d0.isoformat(), "todate": d1.isoformat(),
                  "alertlevel": "green;orange;red"}  # without green, GDACS hides green events
        data = self._get(API, params, f"{hazard} {d0}..{d1}")
        feats = (data or {}).get("features", [])
        if len(feats) >= PAGE_CAP and d1 > d0:
            mid = d0 + (d1 - d0) // 2
            return self.events(hazard, d0, mid) + self.events(hazard, mid + timedelta(days=1), d1)
        if len(feats) >= PAGE_CAP:
            print(f"   {hazard} {d0}: {PAGE_CAP}+ events in one day, some may be missing")
        return feats

    def track_points(self, eventtype: str, eventid: int, episodeid: int) -> list[tuple[float, float]]:
        """Every (lon, lat) vertex in one episode's geometry: track line, positions, wind buffers."""
        data = self._get(GEOMETRY_API, {"eventtype": eventtype, "eventid": eventid, "episodeid": episodeid},
                         f"geometry {eventtype} {eventid}/{episodeid}")
        pts: list[tuple[float, float]] = []

        def walk(c):
            if c and isinstance(c[0], (int, float)):
                pts.append((c[0], c[1]))
            else:
                for e in c or []:
                    walk(e)

        for f in (data or {}).get("features", []):
            walk((f.get("geometry") or {}).get("coordinates"))
        return pts


def to_row(f: dict) -> dict:
    p = f.get("properties") or {}
    coords = (f.get("geometry") or {}).get("coordinates") or [None, None]
    sev = p.get("severitydata") or {}
    return {
        "eventtype": p.get("eventtype"), "eventid": p.get("eventid"), "episodeid": p.get("episodeid"),
        "name": p.get("eventname") or p.get("name"),
        "alertlevel": p.get("alertlevel"), "alertscore": ALERT_SCORE.get(p.get("alertlevel"), 0),
        "fromdate": p.get("fromdate"), "todate": p.get("todate"),
        "country": p.get("country"), "iso3": p.get("iso3"),
        "severity": sev.get("severity"), "severity_unit": sev.get("severityunit"),
        "severity_text": sev.get("severitytext"),
        "lon": coords[0], "lat": coords[1],
        "report_url": (p.get("url") or {}).get("report"),
    }


def year_windows(start: date, end: date):
    """(year, [(month_start, month_end), ...]) with inclusive month bounds, clipped to [start, end]."""
    for y in range(start.year, end.year + 1):
        months, d = [], max(start, date(y, 1, 1))
        while d <= min(end, date(y, 12, 31)):
            nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
            months.append((d, min(nxt - timedelta(days=1), end)))
            d = nxt
        yield y, months


def download(client: GdacsClient, hazards, start: date, end: date, raw_dir: Path, refresh: bool = False) -> pd.DataFrame:
    """Raw events, cached per hazard-year. Past years are reused; the current year is refetched."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    this_year = datetime.now(timezone.utc).year
    frames = []
    for hz in hazards:
        for y, months in year_windows(start, end):
            path = raw_dir / f"{hz}_{y}.parquet"
            if path.exists() and not refresh and y < this_year:
                frames.append(pd.read_parquet(path))
                continue
            n_failed = len(client.failed)
            rows = [to_row(f) for d0, d1 in months for f in client.events(hz, d0, d1)]
            df = pd.DataFrame(rows, columns=list(to_row({}).keys()))
            if len(client.failed) == n_failed:  # only cache complete years
                df.to_parquet(path, index=False)
            frames.append(df)
            print(f"  {hz} {y}: {len(df)} records")
    return pd.concat(frames, ignore_index=True)


def dedupe(raw: pd.DataFrame) -> pd.DataFrame:
    """One row per event: the highest-alert record, the widest date span and the latest episode.
    An event shows up in every monthly window it overlaps."""
    ev = raw.copy()
    ev["fromdate"] = pd.to_datetime(ev["fromdate"], utc=True, errors="coerce")
    ev["todate"] = pd.to_datetime(ev["todate"], utc=True, errors="coerce").fillna(ev["fromdate"])
    span = ev.groupby(["eventtype", "eventid"]).agg(
        fromdate=("fromdate", "min"), todate=("todate", "max"), last_episode=("episodeid", "max"))
    return (ev.sort_values("alertscore", ascending=False, kind="stable")
              .drop_duplicates(["eventtype", "eventid"])
              .drop(columns=["fromdate", "todate"])
              .merge(span.reset_index(), on=["eventtype", "eventid"])
              .sort_values("fromdate", ignore_index=True))


def point_zones(lon, lat) -> list[str]:
    if pd.isna(lon) or pd.isna(lat):
        return []
    return [z for z, ((x0, y0, x1, y1), _) in ZONES.items() if x0 <= lon <= x1 and y0 <= lat <= y1]


def track_zones(points) -> list[str]:
    """Zones that any track vertex falls in, in ZONES order."""
    hit = {z for lon, lat in points for z in point_zones(lon, lat)}
    return [z for z in ZONES if z in hit]


def add_tc_tracks(client: GdacsClient, ev: pd.DataFrame, cache: Path) -> pd.DataFrame:
    """Adds `track_zones` (';'-joined, cached per cyclone episode) and `track_points`."""
    tc = ev.loc[ev.eventtype.isin(TRACK_HAZARDS), ["eventtype", "eventid", "last_episode"]]
    empty = pd.DataFrame({"eventtype": pd.Series(dtype="object"), "eventid": pd.Series(dtype="int64"),
                          "last_episode": pd.Series(dtype="int64"), "track_zones": pd.Series(dtype="object"),
                          "track_points": pd.Series(dtype="int64")})
    have = pd.read_parquet(cache) if cache.exists() else empty
    done = set(zip(have.eventtype, have.eventid, have.last_episode))
    todo = [k for k in zip(tc.eventtype, tc.eventid, tc.last_episode) if k not in done]
    if todo:
        print(f"  fetching {len(todo)} cyclone tracks (~{len(todo) * client.delay / 60:.0f} min)")
    new = []
    for i, (t, e, ep) in enumerate(todo, 1):
        n_failed = len(client.failed)
        pts = client.track_points(t, e, ep)
        if len(client.failed) == n_failed:  # don't cache a failure as "no track"
            new.append({"eventtype": t, "eventid": e, "last_episode": ep,
                        "track_zones": ";".join(track_zones(pts)), "track_points": len(pts)})
        if i % 50 == 0 or i == len(todo):
            have = pd.concat([have, pd.DataFrame(new)], ignore_index=True) if new else have
            new = []
            have.to_parquet(cache, index=False)
            print(f"    {i}/{len(todo)}")
    have = have.astype({"eventid": "int64", "last_episode": "int64"})
    return ev.merge(have, on=["eventtype", "eventid", "last_episode"], how="left")


def zones_for(row) -> list[str]:
    """Zones containing the event's point, plus (cyclones) any zone its track passes through."""
    hits = set(point_zones(row.lon, row.lat))
    if row.eventtype in TRACK_HAZARDS and isinstance(row.track_zones, str) and row.track_zones:
        hits.update(row.track_zones.split(";"))
    return [z for z in ZONES if z in hits]


def release_thursdays(start: date, end: date) -> list[date]:
    first = start + timedelta(days=(THURSDAY - start.weekday()) % 7)
    return [first + timedelta(days=7 * i) for i in range((end - first).days // 7 + 1)] if first <= end else []


def _window_utc(thu: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    w0, w1 = window_for_release(datetime(thu.year, thu.month, thu.day, 12, tzinfo=UK))
    return pd.Timestamp(w0).tz_convert("UTC"), pd.Timestamp(w1).tz_convert("UTC")


def _features(e: pd.DataFrame, windows) -> tuple[list, list, list]:
    active, max_alert, new_strong = [], [], []
    for w0, w1 in windows:
        on = e[(e.fromdate < w1) & (e.todate >= w0)]  # active at some point in [w0, w1)
        active.append(len(on))
        max_alert.append(int(on.alertscore.max()) if len(on) else 0)
        new_strong.append(int(((e.fromdate >= w0) & (e.fromdate < w1) & (e.alertscore >= 2)).sum()))
    return active, max_alert, new_strong


def weekly_features(route: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    """One row per release Thursday; window [Thu t-7 12:00 UK, Thu t 12:00 UK)."""
    thursdays = release_thursdays(start, end)
    windows = [_window_utc(t) for t in thursdays]
    out = {"week_release": thursdays}
    for z in ZONES:
        e = route[route.zones.map(lambda zs: z in zs)]
        out[f"{z}_active"], out[f"{z}_max_alert"], out[f"{z}_new_orange_red"] = _features(e, windows)
    for group in ("main", "diversion"):  # each event counted once even if it touches several zones
        zs = {z for z, (_, g) in ZONES.items() if g == group}
        e = route[route.zones.map(lambda l: bool(zs & set(l)))]
        (out[f"{group}_route_active"], out[f"{group}_route_max_alert"],
         out[f"{group}_route_new_orange_red"]) = _features(e, windows)
    return pd.DataFrame(out)


def run(client: GdacsClient, hazards, start: date, end: date, out_dir: Path, refresh: bool = False) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = download(client, hazards, start, end, out_dir / "raw", refresh)
    if raw.empty:
        raise SystemExit("No events downloaded: check the connection to gdacs.org")
    ev = add_tc_tracks(client, dedupe(raw), out_dir / "tc_tracks.parquet")
    ev.to_parquet(out_dir / "events.parquet", index=False)

    ev["zones"] = [zones_for(r) for r in ev.itertuples()]
    route = ev[ev.zones.map(len) > 0].copy()
    route.assign(zones=route.zones.map(";".join)).to_parquet(out_dir / "route_events.parquet", index=False)

    # only weeks whose release has passed: the current week's window is still open
    now = pd.Timestamp.now(tz="UTC")
    wk = weekly_features(route, start, end)
    wk = wk[[_window_utc(t)[1] <= now for t in wk.week_release]]
    wk.to_parquet(out_dir / "weekly.parquet", index=False)

    print(f"\nevents: {len(ev)}, touching the route: {len(route)}")
    print(route.groupby("eventtype").size().to_string())
    print(f"weeks: {len(wk)} ({wk.week_release.min()} -> {wk.week_release.max()})")
    print(f"wrote {out_dir}/events.parquet, route_events.parquet, weekly.parquet")
    if client.failed:
        print(f"\nWARNING: {len(client.failed)} requests failed (not cached; rerun to retry):")
        for w in client.failed[:20]:
            print(f"  {w}")

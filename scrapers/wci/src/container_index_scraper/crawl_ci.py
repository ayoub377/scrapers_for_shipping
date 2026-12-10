"""
Crawl Drewry World Container Index (WCI) weekly reports republished on
Hellenic Shipping News and build a weekly Shanghai-Rotterdam series.

Usage:
    pip install requests beautifulsoup4 python-dateutil lxml
    python crawl_wci.py                 # discover + scrape, writes wci_weekly.csv
    python crawl_wci.py --start 2015    # keep only weeks from 2015

Steps:
  1. Discover every article URL, trying three sources in order:
       a) WordPress REST API (fastest, gives dates + text directly)
       b) the site's XML sitemaps
       c) the Wayback Machine CDX index (also finds old/removed articles)
  2. Fetch each article (live site, falling back to the Wayback copy).
  3. Extract: assessment date, composite WCI, Shanghai-Rotterdam rate,
     and the table image URLs (for OCR later, on weeks where the text has
     no Rotterdam figure).
  4. Keep one row per week, write CSV, and list the missing weeks.
"""

import argparse
import csv
import json
import re
import time
from datetime import date, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from dateutil import parser as dparser

DATA_DIR = Path(__file__).resolve().parents[4] / "data" / "raw" / "wci"

SITE = "https://www.hellenicshippingnews.com"
HEADERS = {"User-Agent": "Mozilla/5.0 (research crawler; contact: your-email@example.com)"}
DELAY = 1.5  # seconds between requests: be polite
# loose on purpose: real slugs include "drewrys-composite-world-container-index",
# "world-container-index-25-aug" and typos like "drwery-", "drery-", "drewru-"
SLUG_RE = re.compile(r"world-container-index|-wci-", re.I)

session = requests.Session()
session.headers.update(HEADERS)


def get(url, timeout=30, **kw):
    time.sleep(DELAY)
    try:
        r = session.get(url, timeout=timeout, **kw)
        return r if r.status_code == 200 else None
    except requests.RequestException:
        return None


def normalize(url):
    """One form per article: https, www, no query, no /amp, trailing slash."""
    u = url.split("?")[0].split("#")[0].replace("http://", "https://")
    u = re.sub(r"https://(?!www\.)", "https://www.", u)
    u = re.sub(r"/amp/?$", "/", u)
    return u if u.endswith("/") else u + "/"


def cdx(params, timeout=180):
    """Wayback CDX query with paging and retries; prints why it fails."""
    rows, resume = [], None
    while True:
        p = dict(params, output="json", showResumeKey="true", limit=2000)
        if resume:
            p["resumeKey"] = resume
        data = None
        for attempt in range(4):
            time.sleep(DELAY * (attempt + 1) * 2)
            try:
                r = session.get("https://web.archive.org/cdx/search/cdx",
                                params=p, timeout=timeout)
                if r.status_code == 200:
                    data = r.json() if r.text.strip() else []
                    break
                print(f"   CDX HTTP {r.status_code} (attempt {attempt + 1}): {r.text[:120]!r}")
                if r.status_code in (429, 503):
                    time.sleep(60)  # rate limited: wait a minute
            except (requests.RequestException, ValueError) as e:
                print(f"   CDX error (attempt {attempt + 1}): {e.__class__.__name__}: {e}")
        if data is None:
            print("   CDX gave up for", params.get("url"))
            break
        body, resume = data[1:], None
        if len(body) >= 2 and body[-2] == []:
            resume = body[-1][0]
            body = body[:-2]
        rows.extend(body)
        if not resume:
            break
    return rows

# ---------------------------------------------------------------- discovery

def discover_wp_api():
    """WordPress REST API: returns list of dicts with url/date/html, or [].
    Searches several terms, because older posts were titled differently."""
    posts = {}
    for term in ("World Container Index", "Drewry container index", "WCI Drewry"):
        page = 1
        while True:
            r = get(f"{SITE}/wp-json/wp/v2/posts", params={
                "search": term, "per_page": 100, "page": page,
                "_fields": "date,link,title,content"})
            if r is None:
                break
            try:
                batch = r.json()
            except ValueError:
                break
            if not isinstance(batch, list) or not batch:
                break
            for p in batch:
                title = BeautifulSoup(p["title"]["rendered"], "lxml").get_text()
                if re.search(r"Container Index|\bWCI\b", title, re.I):
                    posts[normalize(p["link"])] = {
                        "url": normalize(p["link"]), "pub_date": p["date"][:10],
                        "html": p["content"]["rendered"]}
            print(f"  API '{term}' page {page}: {len(batch)} posts, {len(posts)} kept")
            page += 1
    return list(posts.values())


def discover_sitemaps():
    """Walk sitemap index -> child sitemaps, keep WCI article URLs."""
    urls = set()
    for idx in ("/sitemap_index.xml", "/sitemap.xml", "/wp-sitemap.xml"):
        r = get(SITE + idx)
        if r is None:
            continue
        children = re.findall(r"<loc>(.*?)</loc>", r.text)
        for child in children:
            if not child.endswith(".xml"):
                if SLUG_RE.search(child):
                    urls.add(child)
                continue
            if "post" not in child and "sitemap" not in child:
                continue
            cr = get(child)
            if cr is None:
                continue
            for loc in re.findall(r"<loc>(.*?)</loc>", cr.text):
                if SLUG_RE.search(loc):
                    urls.add(loc)
            print(f"  {child}: {len(urls)} WCI urls so far")
        if urls:
            break
    return sorted(urls)


def discover_wayback():
    """Wayback CDX: every archived Hellenic Shipping News URL whose slug
    contains 'world-container-index' (any prefix, typos included)."""
    rows = cdx({"url": "hellenicshippingnews.com/", "matchType": "prefix",
                "fl": "original", "collapse": "urlkey",
                "filter": ["statuscode:200", "original:.*world-container-index.*"]})
    urls = {normalize(row[0]) for row in rows if row}
    return sorted(u for u in urls if SLUG_RE.search(u))


# Drewry's own WCI page: one weekly assessment per snapshot. This is the
# source for the years Hellenic Shipping News does not cover (2011 onwards).
DREWRY_PAGES = [
    "drewry.co.uk/supply-chain-advisors/supply-chain-expertise/world-container-index-assessed-by-drewry",
    "drewry.co.uk/supply-chain-advisors/world-container-index-weekly-update",
    "drewry.co.uk/WCI",
    "worldcontainerindex.com",
]


def discover_drewry_snapshots():
    """Wayback snapshots of Drewry's WCI pages: the latest one in each week."""
    snaps = []
    for page in DREWRY_PAGES:
        rows = cdx({"url": page, "matchType": "prefix", "fl": "timestamp,original",
                    "collapse": "digest", "filter": "statuscode:200"})
        latest = {}  # week -> latest snapshot in that Thursday-to-Wednesday window
        for ts, orig in rows:
            d = date(int(ts[:4]), int(ts[4:6]), int(ts[6:8]))
            wk = previous_thursday(d)
            if wk not in latest or ts > latest[wk][0]:
                latest[wk] = (ts, orig)
        for ts, orig in latest.values():
            snaps.append({"url": f"http://web.archive.org/web/{ts}id_/{orig}",
                          "pub_date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}", "html": None})
        print(f"   {page}: {len(rows)} snapshots, {len(latest)} weeks")
    return snaps

# --------------------------------------------------------------- extraction

DATE_RE = re.compile(
    r"assessment for\s+\w+day,?\s+(\d{1,2}\s+[A-Za-z]+\.?\s+\d{4})", re.I)
COMPOSITE_RE = re.compile(
    r"(?:World Container Index|WCI).{0,200}?\$\s?([\d,]+(?:\.\d+)?)\s*per\s*40", re.I | re.S)
ROTTERDAM_RE = re.compile(
    r"Shanghai\s*(?:to|[-–—])\s*Rotterdam\b(.{0,160}?)\b(?:to|at)\s+\$\s?([\d,]+(?:\.\d+)?)",
    re.I | re.S)


def to_number(s):
    return float(s.replace(",", ""))


def previous_thursday(d):
    return d - timedelta(days=(d.weekday() - 3) % 7)


def extract(html, url, pub_date=None):
    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text(" ", strip=True)

    # date: prefer the "detailed assessment for Thursday, ..." line
    m = DATE_RE.search(text)
    assess, date_source = None, None
    if m:
        try:
            assess = dparser.parse(m.group(1)).date()
            date_source = "text"
        except (ValueError, OverflowError):
            pass
    if assess is None:
        meta = soup.find("meta", property="article:published_time")
        raw = meta["content"][:10] if meta else pub_date
        if raw:
            assess = previous_thursday(dparser.parse(raw).date())
            date_source = "published_shifted"

    comp = COMPOSITE_RE.search(text)
    rot = ROTTERDAM_RE.search(text)
    rot_val, rot_flag = None, ""
    if rot:
        rot_val = to_number(rot.group(2))
        # sentence mentions another route between "Rotterdam" and the number:
        # the value may belong to that route, so flag for a manual check
        if re.search(r"Genoa|Los Angeles|New York|and\s+Shanghai", rot.group(1), re.I):
            rot_flag = "check"

    imgs = [i.get("src") for i in soup.find_all("img")
            if i.get("src") and "/wp-content/uploads/" in i.get("src")
            and re.search(r"\.(jpe?g|png)$", i.get("src"), re.I)]

    return {
        "assessment_date": assess.isoformat() if assess else "",
        "date_source": date_source or "",
        "composite_usd_40ft": to_number(comp.group(1)) if comp else "",
        "shanghai_rotterdam_usd_40ft": rot_val if rot_val is not None else "",
        "rotterdam_flag": rot_flag,
        "table_images": " ".join(imgs),
        "url": url,
    }


def fetch_article(url):
    r = get(url, timeout=60)
    if r is None and "web.archive.org" not in url:  # live failed: latest Wayback copy
        r = get(f"http://web.archive.org/web/2026id_/{url}", timeout=60)
    return r.text if r is not None else None


# ---------------------------------------------------------------------- main

def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=2011, help="first year to keep")
    ap.add_argument("--out", default=DATA_DIR / "wci_weekly.csv")
    ap.add_argument("--sources", default="api,sitemap,wayback,drewry",
                    help="comma list of: api, sitemap, wayback, drewry")
    args = ap.parse_args()
    sources = set(args.sources.split(","))

    # every source adds to one pool; each source finds articles the others miss
    pool = {}

    def add(items, name):
        before = len(pool)
        for p in items:
            key = p["url"] if "web.archive.org" in p["url"] else normalize(p["url"])
            if key not in pool or (pool[key]["html"] is None and p.get("html")):
                pool[key] = dict(p, url=key)
        print(f"   {name}: {len(items)} found, {len(pool) - before} new")

    print("1/3 Discovering articles...")
    if "api" in sources:
        add(discover_wp_api(), "WordPress API")
    if "sitemap" in sources:
        add([{"url": u, "pub_date": None, "html": None} for u in discover_sitemaps()],
            "sitemaps")
    if "wayback" in sources:
        add([{"url": u, "pub_date": None, "html": None} for u in discover_wayback()],
            "Wayback (Hellenic)")
    if "drewry" in sources:
        add(discover_drewry_snapshots(), "Wayback (Drewry page)")
    posts = list(pool.values())
    print(f"   {len(posts)} candidate pages in total")
    json.dump([p["url"] for p in posts], open(DATA_DIR / "wci_urls.json", "w"), indent=1)

    print("2/3 Fetching and extracting...")
    rows = []
    for i, p in enumerate(posts, 1):
        html = p["html"] or fetch_article(p["url"])
        if not html:
            print(f"   [{i}] failed: {p['url']}")
            continue
        row = extract(html, p["url"], p["pub_date"])
        rows.append(row)
        print(f"   [{i}/{len(posts)}] {row['assessment_date']} "
              f"comp={row['composite_usd_40ft']} rtm={row['shanghai_rotterdam_usd_40ft']}")

    # one row per week: prefer rows that have a Rotterdam value, then a composite
    best = {}
    for r in rows:
        d = r["assessment_date"]
        if not d or int(d[:4]) < args.start:
            continue
        score = (r["shanghai_rotterdam_usd_40ft"] != "", r["composite_usd_40ft"] != "",
                 r["date_source"] == "text")
        if d not in best or score > best[d][0]:
            best[d] = (score, r)
    final = [best[d][1] for d in sorted(best)]

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(final[0].keys()) if final else ["assessment_date"])
        w.writeheader()
        w.writerows(final)

    # report gaps against a full Thursday calendar
    print("3/3 Coverage report")
    if final:
        have = {r["assessment_date"] for r in final}
        d = previous_thursday(dparser.parse(final[0]["assessment_date"]).date())
        end = date.today()
        missing = []
        while d <= end:
            if d.isoformat() not in have:
                missing.append(d.isoformat())
            d += timedelta(days=7)
        with_rtm = sum(1 for r in final if r["shanghai_rotterdam_usd_40ft"] != "")
        print(f"   weeks found: {len(final)}, with Rotterdam in text: {with_rtm}, "
              f"missing weeks: {len(missing)}")
        open(DATA_DIR / "missing_weeks.txt", "w").write("\n".join(missing))
        print(f"   wrote {args.out}, wci_urls.json, missing_weeks.txt")


if __name__ == "__main__":
    main()
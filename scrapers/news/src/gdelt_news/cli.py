from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from . import config, doc_api, fulltext, queries
from .budget import GIB, BudgetError, Ledger, MonthlyBudgetExceeded, QueryTooLarge


def _ledger(s: config.Settings) -> Ledger:
    return Ledger(s.ledger_path, s.monthly_cap_bytes, s.per_query_cap_bytes)


def _bq(s: config.Settings):
    from .bq import Bq

    return Bq(s.project, _ledger(s))


def _d(text: str) -> date:
    return date.fromisoformat(text)


def _today() -> date:
    return datetime.now(timezone.utc).date()


def cmd_budget(s, args) -> None:
    led = _ledger(s)
    print(f"month-to-date (this tool only): {led.used_bytes() / GIB:.1f} GiB of {s.monthly_cap_gib:.0f} GiB cap")
    print(f"per-query cap: {s.per_query_cap_gib:.0f} GiB   ledger: {s.ledger_path}")


def cmd_doctor(s, args) -> None:
    print(f"project: {s.project or '(NOT SET)'}   table: {s.table}")
    cmd_budget(s, args)
    bq = _bq(s)
    sql = queries.extract_sql(s.table, "2024-01-15", "2024-01-16", "lean")
    est = bq.dry_run(sql, s.domains)
    print(f"auth OK. dry-run of one day (lean) = {est / GIB:.2f} GiB. Dry runs are free.")
    if est == 0:
        print("WARNING: 0 bytes estimated. The partition filter may not be pruning, or the table moved.")


def cmd_discover(s, args) -> None:
    sql = queries.discover_sql(s.table, args.start, args.end, args.theme, args.limit)
    bq = _bq(s)
    est = bq.dry_run(sql)
    print(f"would scan {est / GIB:.2f} GiB")
    if not args.run:
        print("dry run only. Add --run to execute.")
        return
    df, res = bq.run_to_dataframe(sql, label=f"discover {args.start}..{args.end}")
    out = s.data_dir / f"discover_{args.start}_{args.end}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(df.head(60).to_string(index=False))
    print(f"\nbilled {res.billed_bytes / GIB:.2f} GiB; saved {out}")


def cmd_extract(s, args) -> None:
    bq = _bq(s)
    led = _ledger(s)
    start, end = args.start, min(args.end, _today())  # today's partition is still filling
    topic = args.topic
    out_dir = s.data_dir / ("gkg_topic" if topic else "gkg")
    plan = queries.chunks(start, end, args.chunk)
    what = "topic filter, all sites, with titles" if topic else f"columns={args.columns}, {len(s.domains)} domains"
    print(f"{len(plan)} {args.chunk} chunks, {what}, {'RUNNING' if args.run else 'DRY RUN'}")
    domains = None if topic else s.domains
    if s.excluded and not topic:
        print(f"excluding paywalled: {', '.join(s.excluded)}")
    total_new = 0
    stopped = False
    for cs, ce in plan:
        name = f"gkg_{'topic' if topic else args.columns}_{cs.isoformat()}_{ce.isoformat()}.parquet"
        path = out_dir / name
        if path.exists() and not args.force:
            print(f"  {cs}..{ce}  done")
            continue
        sql = queries.topic_sql(s.table, cs, ce) if topic else queries.extract_sql(s.table, cs, ce, args.columns)
        est = bq.dry_run(sql, domains)
        total_new += est
        try:
            led.check(est)
            verdict = "fits"
        except QueryTooLarge as e:
            print(f"  {cs}..{ce}  {est / GIB:7.1f} GiB  SKIP: {e}. Try --columns lean or --chunk month.")
            continue
        except MonthlyBudgetExceeded as e:
            print(f"  {cs}..{ce}  {est / GIB:7.1f} GiB  STOP: {e}")
            print("Resume next month: finished chunks are skipped automatically.")
            stopped = True
            break
        if not args.run:
            print(f"  {cs}..{ce}  {est / GIB:7.1f} GiB  {verdict}")
            continue
        res = bq.run_to_parquet(sql, path, domains, label=f"gkg {cs}..{ce} {'topic' if topic else args.columns}")
        print(f"  {cs}..{ce}  {res.rows:>7} rows  billed {res.billed_bytes / GIB:6.1f} GiB")
    print(f"\nestimated scan for remaining chunks: {total_new / GIB:.1f} GiB "
          f"(free tier is 1024 GiB/month; used this month by this tool: {led.used_bytes() / GIB:.1f})")
    if not args.run and not stopped:
        print("dry run only. Add --run to execute.")


def cmd_doc_fetch(s, args) -> None:
    client = doc_api.DocApiClient(delay=args.delay, user_agent=s.user_agent)
    start = datetime.combine(args.start, datetime.min.time(), tzinfo=timezone.utc)
    end = datetime.combine(min(args.end, _today()), datetime.min.time(), tzinfo=timezone.utc)
    domains = args.domain or s.domains
    if s.excluded and not args.domain:
        print(f"excluding paywalled: {', '.join(s.excluded)}")
    out = doc_api.collect(client, domains, start, end, s.data_dir / "doc_api")
    print(f"wrote {out}")


def cmd_fulltext(s, args) -> None:
    files = sorted(Path().glob(args.input)) if not Path(args.input).is_file() else [Path(args.input)]
    if not files:
        raise SystemExit(f"no files match {args.input}")
    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    if args.limit:
        df = df.head(args.limit)
    fulltext.run(
        df, s.data_dir / "fulltext", paywalled=s.paywalled, ua=s.user_agent,
        workers=args.workers, domain_delay=args.domain_delay,
    )



def cmd_weeks(s, args) -> None:
    from .windows import add_week_column

    df = pd.read_parquet(args.input)
    out = add_week_column(df)
    dest = Path(args.input).with_name(Path(args.input).stem + "_weeks.parquet")
    out.to_parquet(dest, index=False)
    print(f"wrote {dest}\n{out['week_release'].value_counts().sort_index().tail(5)}")


def cmd_clean(s, args) -> None:
    from . import clean

    src = Path(args.input) if args.input else s.data_dir / "gkg_topic"
    out = Path(args.out) if args.out else s.data_dir.parents[1] / "processed" / "news_headlines.parquet"
    paths = sorted(src.glob("gkg_topic_*.parquet"))
    df, rep, skipped = clean.clean_files(paths, max_per_domain_week=args.max_per_domain_week)
    for p in skipped:
        print(f"skipped (before {clean.TITLES_START}, no titles): {p.name}")
    print(f"{rep['files']} files, coverage {rep['coverage'][0]} to {rep['coverage'][1]} (end exclusive)")
    for k in ("input", "bad_title", "off_topic", "partial_week", "dup_url", "dup_domain_title_week", "capped", "output"):
        print(f"  {k:<22}{rep[k]:>9,}")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    tmp.replace(out)
    cov = clean.week_coverage(df)
    cov_path = out.with_name("news_weeks.parquet")
    cov.to_parquet(cov_path, index=False)
    print(f"wrote {out}: {len(df):,} rows, {len(cov)} weeks, {df['domain'].nunique():,} domains")
    print(f"wrote {cov_path}")
    thin = cov[cov["thin"]]
    if len(thin):
        print(f"{len(thin)} thin weeks (<{clean.MIN_DAYS_COVERED} days of data, probably a GDELT outage): treat as missing")
        for r in thin.itertuples():
            print(f"  {r.week_release}  articles={r.articles}  days={r.days_covered}")


def cmd_gdacs(s, args) -> None:
    from . import gdacs

    client = gdacs.GdacsClient(s.user_agent, delay=args.delay)
    hazards = [h.strip().upper() for h in args.hazards.split(",") if h.strip()]
    gdacs.run(client, hazards, args.start, min(args.end, _today()), s.data_dir / "gdacs", refresh=args.refresh)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gdelt-news", description=__doc__)
    p.add_argument("--config", default=None, help="path to config.toml (default ./config.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("budget", help="show month-to-date usage").set_defaults(fn=cmd_budget)
    sub.add_parser("doctor", help="check auth + dry-run one day (free)").set_defaults(fn=cmd_doctor)

    d = sub.add_parser("discover", help="find the domain strings GDELT uses (dry run unless --run)")
    d.add_argument("--start", type=_d, required=True)
    d.add_argument("--end", type=_d, required=True, help="exclusive")
    d.add_argument("--theme", default="MARITIME")
    d.add_argument("--limit", type=int, default=300)
    d.add_argument("--run", action="store_true")
    d.set_defaults(fn=cmd_discover)

    e = sub.add_parser("extract", help="per-chunk GKG extract to local Parquet (dry run unless --run)")
    e.add_argument("--start", type=_d, default=date(2016, 1, 1))
    e.add_argument("--end", type=_d, default=_today(), help="exclusive; clamped to today")
    e.add_argument("--chunk", choices=["month", "year"], default="month")
    e.add_argument("--columns", choices=sorted(queries.COLUMN_MODES), default="lean")
    e.add_argument("--topic", action="store_true",
                   help="container-shipping keyword filter on title+URL across ALL sites (ignores --columns)")
    e.add_argument("--run", action="store_true")
    e.add_argument("--force", action="store_true", help="re-run chunks that already exist")
    e.set_defaults(fn=cmd_extract)

    f = sub.add_parser("doc-fetch", help="FREE fallback: DOC 2.0 API, no BigQuery")
    f.add_argument("--start", type=_d, default=date(2017, 1, 1))
    f.add_argument("--end", type=_d, default=_today())
    f.add_argument("--domain", action="append", help="repeat to limit domains (default: config list)")
    f.add_argument("--delay", type=float, default=5.0)
    f.set_defaults(fn=cmd_doc_fetch)

    t = sub.add_parser("fulltext", help="fetch article text for URLs in a Parquet file/glob")
    t.add_argument("input", help="parquet file or glob, needs a `url` column")
    t.add_argument("--workers", type=int, default=16)
    t.add_argument("--domain-delay", type=float, default=1.0)
    t.add_argument("--limit", type=int, default=0, help="only the first N urls (for a trial run)")
    t.set_defaults(fn=cmd_fulltext)

    h = sub.add_parser("headlines", help="fetch page titles only (no article text) for URLs in lean parquet(s)")
    h.add_argument("input", help="lean parquet file or glob, needs a `url` column")
    h.add_argument("--out", default=None, help="output folder (default: <data_dir>/headlines)")
    h.add_argument("--workers", type=int, default=16)
    h.add_argument("--domain-delay", type=float, default=1.0)
    h.add_argument("--no-wayback", action="store_true", help="skip the Wayback fallback (faster, fewer hits)")
    h.add_argument("--limit", type=int, default=0, help="only the first N urls of each file (trial run)")

    w = sub.add_parser("weeks", help="add week_release (Thu 12:00 UK window) to a parquet with gkg_ts")
    w.add_argument("input")
    w.set_defaults(fn=cmd_weeks)
    c = sub.add_parser("clean", help="FREE: raw topic parquets -> one clean headline table (data/processed)")
    c.add_argument("--input", default=None, help="folder with gkg_topic_*.parquet (default: <data_dir>/gkg_topic)")
    c.add_argument("--out", default=None, help="output parquet (default: data/processed/news_headlines.parquet)")
    c.add_argument("--max-per-domain-week", type=int, default=50, help="cap per domain per week, 0 = no cap")
    c.set_defaults(fn=cmd_clean)
    g = sub.add_parser("gdacs", help="FREE: GDACS disaster events on the Shanghai-Rotterdam route, weekly features")
    g.add_argument("--start", type=_d, default=date(2016, 1, 1))
    g.add_argument("--end", type=_d, default=_today(), help="inclusive; clamped to today")
    g.add_argument("--hazards", default="EQ,TC,FL,VO", help="comma list, e.g. EQ,TC,FL,VO,DR,WF")
    g.add_argument("--delay", type=float, default=1.0, help="seconds between requests")
    g.add_argument("--refresh", action="store_true", help="refetch past years instead of using the cache")
    g.set_defaults(fn=cmd_gdacs)
    return p


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    s = config.load(args.config)
    try:
        args.fn(s, args)
    except BudgetError as e:
        sys.exit(f"budget guard: {e}")


if __name__ == "__main__":
    main()

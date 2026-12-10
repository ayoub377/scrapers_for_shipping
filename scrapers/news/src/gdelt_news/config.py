from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

GIB = 1024**3


@dataclass(frozen=True)
class Settings:
    project: str
    table: str
    monthly_cap_gib: float
    per_query_cap_gib: float
    domains: tuple[str, ...]
    paywalled: tuple[str, ...]
    excluded: tuple[str, ...]  # paywalled domains dropped from `domains`
    user_agent: str
    data_dir: Path

    @property
    def monthly_cap_bytes(self) -> int:
        return int(self.monthly_cap_gib * GIB)

    @property
    def per_query_cap_bytes(self) -> int:
        return int(self.per_query_cap_gib * GIB)

    @property
    def ledger_path(self) -> Path:
        return self.data_dir / "ledger.json"


def is_paywalled(domain: str, paywalled: tuple[str, ...]) -> bool:
    """True for a listed domain or any of its subdomains."""
    return any(domain == p or domain.endswith("." + p) for p in paywalled)


def load(path: str | Path | None = None) -> Settings:
    """Load config.toml from `path`, $GDELT_NEWS_CONFIG, or ./config.toml."""
    cfg_path = Path(path or os.environ.get("GDELT_NEWS_CONFIG") or "config.toml")
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    bq = raw.get("bigquery", {})
    budget = raw.get("budget", {})
    doms = raw.get("domains", {})
    domains = tuple(dict.fromkeys([*doms.get("trade_press", []), *doms.get("majors", [])]))
    pw = raw.get("paywalled", {})
    paywalled = tuple(pw.get("domains", []))
    excluded = ()
    if pw.get("exclude", True):  # don't download rows we can't get text for
        excluded = tuple(d for d in domains if is_paywalled(d, paywalled))
        domains = tuple(d for d in domains if d not in excluded)
    # $GDELT_NEWS_DATA wins; [paths] data_dir is relative to the config file, not the shell's folder
    data_dir = Path(
        os.environ.get("GDELT_NEWS_DATA")
        or (cfg_path.parent / raw.get("paths", {}).get("data_dir", "data")).resolve()
    )
    return Settings(
        project=os.environ.get("GCP_PROJECT") or bq.get("project", ""),
        table=bq.get("table", "gdelt-bq.gdeltv2.gkg_partitioned"),
        monthly_cap_gib=float(budget.get("monthly_cap_gib", 800)),
        per_query_cap_gib=float(budget.get("per_query_cap_gib", 150)),
        domains=domains,
        paywalled=paywalled,
        excluded=excluded,
        user_agent=raw.get("http", {}).get("user_agent", "gdelt-news-scraper/0.1 (research)"),
        data_dir=data_dir,
    )

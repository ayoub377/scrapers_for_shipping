"""BigQuery wrapper: every real query is dry-run first, checked against the ledger,
and sent with a server-side `maximum_bytes_billed` ceiling."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from google.cloud import bigquery

from .budget import Ledger
from .queries import assert_partition_filtered


@dataclass
class RunResult:
    rows: int
    estimated_bytes: int
    billed_bytes: int


class Bq:
    def __init__(self, project: str, ledger: Ledger, client: bigquery.Client | None = None):
        if not project and client is None:
            raise SystemExit("No GCP project set: put it in config.toml [bigquery].project or $GCP_PROJECT")
        self.ledger = ledger
        self.client = client or bigquery.Client(project=project)

    def _config(self, domains, *, dry_run: bool, max_bytes: int | None = None):
        params = []
        if domains is not None:
            params.append(bigquery.ArrayQueryParameter("domains", "STRING", list(domains)))
        config = bigquery.QueryJobConfig(query_parameters=params, dry_run=dry_run)
        # Only set when given: passing None is serialized as the string "None" and
        # BigQuery rejects the job with 400 "Invalid value ... maximum_bytes_billed".
        if max_bytes is not None:
            config.maximum_bytes_billed = int(max_bytes)
        return config

    def dry_run(self, sql: str, domains=None) -> int:
        """Bytes the query would scan. Dry runs are free and don't touch the quota."""
        assert_partition_filtered(sql)
        job = self.client.query(sql, job_config=self._config(domains, dry_run=True))
        return int(job.total_bytes_processed or 0)

    def run_to_dataframe(self, sql: str, domains=None, label: str = "query") -> tuple[pd.DataFrame, RunResult]:
        estimate = self.dry_run(sql, domains)
        self.ledger.check(estimate)  # raises QueryTooLarge / MonthlyBudgetExceeded
        ceiling = min(self.ledger.per_query_cap_bytes, self.ledger.remaining_bytes())
        job = self.client.query(sql, job_config=self._config(domains, dry_run=False, max_bytes=ceiling))
        df = job.result().to_dataframe()
        billed = int(job.total_bytes_billed or 0)  # 0 on a cache hit
        self.ledger.record(label, billed)
        return df, RunResult(rows=len(df), estimated_bytes=estimate, billed_bytes=billed)

    def run_to_parquet(self, sql: str, out_path: Path, domains=None, label: str = "query") -> RunResult:
        df, result = self.run_to_dataframe(sql, domains, label)
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=out_path.parent, suffix=".tmp")
        os.close(fd)
        df.to_parquet(tmp, index=False)
        os.replace(tmp, out_path)  # a half-written chunk never looks "done"
        return result

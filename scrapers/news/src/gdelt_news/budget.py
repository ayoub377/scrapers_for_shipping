"""Local ledger of BigQuery bytes billed, with hard refusal before a query would overspend.

This is a second line of defence. The first is BigQuery's own `maximum_bytes_billed`
(server-side) and, ideally, a project-level custom quota (see README). The ledger only
knows about queries made through this tool, so keep the cap below the real free tier.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

GIB = 1024**3


class BudgetError(RuntimeError):
    pass


class QueryTooLarge(BudgetError):
    """A single query would scan more than the per-query cap."""


class MonthlyBudgetExceeded(BudgetError):
    """The month's cap would be crossed. Wait for next month or raise the cap deliberately."""


def _month(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m")


class Ledger:
    def __init__(self, path: Path, monthly_cap_bytes: int, per_query_cap_bytes: int):
        self.path = Path(path)
        self.monthly_cap_bytes = monthly_cap_bytes
        self.per_query_cap_bytes = per_query_cap_bytes

    def _read(self) -> dict:
        if not self.path.exists():
            return {"entries": []}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def used_bytes(self, now: datetime | None = None) -> int:
        month = _month(now or datetime.now(timezone.utc))
        return sum(e["billed_bytes"] for e in self._read()["entries"] if e["month"] == month)

    def remaining_bytes(self, now: datetime | None = None) -> int:
        return max(0, self.monthly_cap_bytes - self.used_bytes(now))

    def check(self, estimated_bytes: int, now: datetime | None = None) -> None:
        if estimated_bytes > self.per_query_cap_bytes:
            raise QueryTooLarge(
                f"query would scan {estimated_bytes / GIB:.1f} GiB, "
                f"per-query cap is {self.per_query_cap_bytes / GIB:.0f} GiB"
            )
        used = self.used_bytes(now)
        if used + estimated_bytes > self.monthly_cap_bytes:
            raise MonthlyBudgetExceeded(
                f"query needs {estimated_bytes / GIB:.1f} GiB, but this month has used "
                f"{used / GIB:.1f} of {self.monthly_cap_bytes / GIB:.0f} GiB"
            )

    def record(self, label: str, billed_bytes: int, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        data = self._read()
        data["entries"].append(
            {
                "ts": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
                "month": _month(now),
                "label": label,
                "billed_bytes": int(billed_bytes),
            }
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, self.path)

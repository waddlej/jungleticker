import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def append_record(path: str, record: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, separators=(",", ":")) + "\n")


def load_records(
    path: str,
    historical_date: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    target = Path(path)
    if not target.exists():
        return []

    records: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as fh:
        for line_num, raw in enumerate(fh, start=1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                record = json.loads(raw)
            except json.JSONDecodeError as exc:
                logger.warning(
                    "Skipping invalid JSONL line %d in %s: %s", line_num, path, exc
                )
                continue
            if historical_date and record.get("historical_date") != historical_date:
                continue
            records.append(record)

    if limit is not None and limit > 0:
        return records[-limit:]
    return records

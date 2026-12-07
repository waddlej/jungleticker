import threading
from collections import deque
from typing import Any


class HealthStore:
    """Thread-safe ring buffer of /healthz poll results across all services."""

    def __init__(self, target_names: list[str], max_log_entries: int = 300) -> None:
        self._lock = threading.Lock()
        self._target_names = list(target_names)
        self._latest: dict[str, dict[str, Any]] = {}
        self._logs: deque[dict[str, Any]] = deque(maxlen=max_log_entries)

    def record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self._latest[entry["service"]] = entry
            self._logs.appendleft(entry)

    def snapshot(
        self,
        service: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            latest = {name: self._latest.get(name) for name in self._target_names}
            logs = list(self._logs)

        if service and service != "all":
            logs = [item for item in logs if item["service"] == service]
        if limit is not None:
            logs = logs[: max(0, limit)]

        healthy_count = sum(
            1 for entry in latest.values() if entry is not None and entry.get("ok")
        )
        return {
            "target_names": list(self._target_names),
            "healthy_count": healthy_count,
            "total_count": len(self._target_names),
            "latest": latest,
            "logs": logs,
        }

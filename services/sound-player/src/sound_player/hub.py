import asyncio
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sound_player.mixer import compute_blend_weights, select_sound_profile

AUDIO_EXTENSIONS = {".ogg", ".mp3", ".wav", ".m4a", ".flac"}


class EventHub:
    """Thread-safe state store and async SSE broadcast hub."""

    def __init__(
        self,
        max_signal_history: int,
        max_trigger_history: int,
        default_cooldown_seconds: float,
        sounds_dir: str,
        hysteresis: float = 0.05,
    ) -> None:
        self._lock = threading.Lock()
        self._signal_history: deque[dict[str, Any]] = deque(maxlen=max_signal_history)
        self._trigger_history: deque[dict[str, Any]] = deque(maxlen=max_trigger_history)
        self._current_signal: dict[str, Any] | None = None
        self._current_profile: dict[str, Any] | None = None
        self._last_session_key: tuple[Any, Any, Any] | None = None
        self._blend_weights: dict[str, float] = compute_blend_weights(None)
        self._last_trigger_monotonic: dict[str, float] = {}
        self._default_cooldown = default_cooldown_seconds
        self._sounds_dir = Path(sounds_dir)
        self._hysteresis = hysteresis
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()

    def list_sounds(self) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {"loops": {}, "triggers": {}}
        for category in ("loops", "triggers"):
            folder = self._sounds_dir / category
            if not folder.is_dir():
                continue
            for file_path in sorted(folder.iterdir()):
                if file_path.is_file() and file_path.suffix.lower() in AUDIO_EXTENSIONS:
                    result[category][file_path.stem] = (
                        f"/sounds/{category}/{file_path.name}"
                    )
        return result

    def record_signal(self, payload: dict[str, Any]) -> dict[str, Any]:
        smoothed = payload.get("smoothed_signal")
        raw = payload.get("raw_signal")
        timestamp = payload.get("updated_at") or datetime.now(UTC).isoformat()
        data_mode = payload.get("data_mode")
        data_date = payload.get("data_date")
        simulated_time = payload.get("simulated_time")
        replay_cycle = payload.get("replay_cycle")
        time_scale = payload.get("time_scale")
        blend = compute_blend_weights(smoothed)

        with self._lock:
            session_key = (data_mode, data_date, replay_cycle)
            if (
                self._last_session_key is not None
                and session_key != self._last_session_key
                and data_mode is not None
            ):
                self._signal_history.clear()
                self._current_profile = None
            if data_mode is not None:
                self._last_session_key = session_key

            sound_profile = select_sound_profile(
                smoothed,
                current_profile=self._current_profile,
                hysteresis=self._hysteresis,
            )
            self._current_profile = sound_profile

            point = {
                "timestamp": timestamp,
                "simulated_time": simulated_time,
                "replay_cycle": replay_cycle,
                "time_scale": time_scale,
                "raw_signal": raw,
                "smoothed_signal": smoothed,
                "sound_profile": sound_profile,
                "components": payload.get("components") or {},
                "data_mode": data_mode,
                "data_date": data_date,
                "blend_weights": blend,
            }

            self._current_signal = point
            self._blend_weights = blend
            if (smoothed is not None or raw is not None) and (
                not self._signal_history
                or self._signal_history[-1]["timestamp"] != timestamp
            ):
                self._signal_history.append(point)

        return point

    def record_trigger(
        self,
        sound_id: str,
        reason: str,
        symbol: str | None = None,
        volume: float = 1.0,
        cooldown_seconds: float | None = None,
        timestamp: str | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        now_mono = time.monotonic()
        effective_cooldown = (
            self._default_cooldown
            if cooldown_seconds is None
            else max(0.0, cooldown_seconds)
        )
        event_ts = timestamp or datetime.now(UTC).isoformat()

        with self._lock:
            last_mono = self._last_trigger_monotonic.get(sound_id)
            if (
                last_mono is not None
                and effective_cooldown > 0
                and (now_mono - last_mono) < effective_cooldown
            ):
                remaining = round(effective_cooldown - (now_mono - last_mono), 2)
                return False, {
                    "suppressed": True,
                    "sound_id": sound_id,
                    "cooldown_remaining_seconds": remaining,
                }

            self._last_trigger_monotonic[sound_id] = now_mono
            current_score = (
                self._current_signal.get("smoothed_signal")
                if self._current_signal
                else None
            )
            event = {
                "timestamp": event_ts,
                "sound_id": sound_id,
                "symbol": symbol,
                "reason": reason,
                "volume": max(0.0, min(1.0, float(volume))),
                "signal_at_trigger": current_score,
            }
            self._trigger_history.appendleft(event)

        return True, event

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "current_signal": self._current_signal,
                "blend_weights": dict(self._blend_weights),
                "signal_history": list(self._signal_history),
                "trigger_history": list(self._trigger_history),
                "sounds": self.list_sounds(),
            }

    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=64)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[tuple[str, dict[str, Any]]]) -> None:
        self._subscribers.discard(queue)

    def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        stale: list[asyncio.Queue[tuple[str, dict[str, Any]]]] = []
        for queue in list(self._subscribers):
            try:
                queue.put_nowait((event_type, data))
            except asyncio.QueueFull:
                stale.append(queue)
        for queue in stale:
            self._subscribers.discard(queue)

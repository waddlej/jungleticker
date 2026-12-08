import asyncio
import random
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
        self._last_category_play_monotonic: dict[str, float] = {}
        self._default_cooldown = default_cooldown_seconds
        self._sounds_dir = Path(sounds_dir)
        self._hysteresis = hysteresis
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()
        self._sounds: dict[str, Any] = {"loops": {}, "triggers": {}}
        self._polarity_triggers: dict[str, list[str]] = {
            "positive": [],
            "negative": [],
        }
        self._scan_sounds()

    def _scan_sounds(self) -> None:
        result: dict[str, Any] = {"loops": {}, "triggers": {}}
        pools: dict[str, list[str]] = {"positive": [], "negative": []}

        loops_dir = self._sounds_dir / "loops"
        if loops_dir.is_dir():
            for file_path in sorted(loops_dir.iterdir()):
                if file_path.is_file() and file_path.suffix.lower() in AUDIO_EXTENSIONS:
                    result["loops"][file_path.stem] = f"/sounds/loops/{file_path.name}"

        triggers_dir = self._sounds_dir / "triggers"
        if triggers_dir.is_dir():
            for file_path in sorted(triggers_dir.iterdir()):
                if file_path.is_file() and file_path.suffix.lower() in AUDIO_EXTENSIONS:
                    result["triggers"][file_path.stem] = (
                        f"/sounds/triggers/{file_path.name}"
                    )
            for polarity in ("positive", "negative"):
                sub_dir = triggers_dir / polarity
                if not sub_dir.is_dir():
                    continue
                for file_path in sorted(sub_dir.iterdir()):
                    if (
                        file_path.is_file()
                        and file_path.suffix.lower() in AUDIO_EXTENSIONS
                    ):
                        key = f"{polarity}/{file_path.stem}"
                        result["triggers"][key] = (
                            f"/sounds/triggers/{polarity}/{file_path.name}"
                        )
                        pools[polarity].append(key)

        result["trigger_pools"] = pools
        self._sounds = result
        self._polarity_triggers = pools

    def list_sounds(self) -> dict[str, Any]:
        return {
            "loops": dict(self._sounds["loops"]),
            "triggers": dict(self._sounds["triggers"]),
            "trigger_pools": {k: list(v) for k, v in self._polarity_triggers.items()},
        }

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
                self._trigger_history.clear()
                self._last_trigger_monotonic.clear()
                self._last_category_play_monotonic.clear()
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
        reason: str,
        sound_id: str | None = None,
        polarity: str | None = None,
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

        category = (
            polarity
            if polarity in self._polarity_triggers
            else (
                "positive"
                if (sound_id or "").startswith("positive/")
                else "negative"
                if (sound_id or "").startswith("negative/")
                else (sound_id or "trigger")
            )
        )

        cooldown_key = f"{symbol}:{category}" if symbol else category

        with self._lock:
            last_mono = self._last_trigger_monotonic.get(cooldown_key)
            if (
                last_mono is not None
                and effective_cooldown > 0
                and (now_mono - last_mono) < effective_cooldown
            ):
                remaining = round(effective_cooldown - (now_mono - last_mono), 2)
                return False, {
                    "suppressed": True,
                    "sound_id": sound_id or category,
                    "polarity": polarity,
                    "symbol": symbol,
                    "cooldown_remaining_seconds": remaining,
                }

            self._last_trigger_monotonic[cooldown_key] = now_mono

            last_cat_mono = self._last_category_play_monotonic.get(category)
            category_busy = (
                last_cat_mono is not None
                and effective_cooldown > 0
                and (now_mono - last_cat_mono) < effective_cooldown
            )

            if category_busy:
                resolved_sound_id = f"{category} (already playing)"
                should_play = False
            else:
                self._last_category_play_monotonic[category] = now_mono
                resolved_sound_id = sound_id
                if not resolved_sound_id and polarity in self._polarity_triggers:
                    pool = self._polarity_triggers[polarity]
                    resolved_sound_id = (
                        random.choice(pool) if pool else f"{polarity}_trigger"
                    )
                if not resolved_sound_id:
                    resolved_sound_id = "trigger"
                should_play = True

            current_score = (
                self._current_signal.get("smoothed_signal")
                if self._current_signal
                else None
            )
            event = {
                "timestamp": event_ts,
                "sound_id": resolved_sound_id,
                "polarity": polarity,
                "symbol": symbol,
                "reason": reason,
                "volume": max(0.0, min(1.0, float(volume))),
                "signal_at_trigger": current_score,
                "play_audio": should_play,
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

import logging
import threading
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from time_service.config import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("time_service")


def _parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM, got {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid HH:MM time: {value!r}")
    return hour, minute


def _day_bounds(
    target_date: str,
    start_hhmm: str,
    end_hhmm: str,
    tz_name: str = "UTC",
) -> tuple[datetime, datetime]:
    day = date.fromisoformat(target_date)
    sh, sm = _parse_hhmm(start_hhmm)
    eh, em = _parse_hhmm(end_hhmm)
    tz = UTC if tz_name.upper() == "UTC" else ZoneInfo(tz_name)
    start_dt = datetime(day.year, day.month, day.day, sh, sm, tzinfo=tz).astimezone(UTC)
    end_dt = datetime(day.year, day.month, day.day, eh, em, tzinfo=tz).astimezone(UTC)
    if end_dt <= start_dt:
        raise ValueError("day_end must be after day_start")
    return start_dt, end_dt


class ModePayload(BaseModel):
    mode: Literal["live", "replay"]
    historical_date: str | None = Field(
        default=None,
        description="Target date (YYYY-MM-DD) for replay mode.",
    )
    replay_interval_seconds: float | None = Field(default=None, ge=0.1, le=300.0)
    step_seconds: float | None = Field(default=None, ge=1.0, le=86400.0)
    day_start_utc: str | None = None
    day_end_utc: str | None = None
    replay_loop: bool | None = None
    paused: bool | None = None


class SimulationClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.mode: Literal["live", "replay"] = (
            "replay" if (settings.replay_mode or settings.historical_date) else "live"
        )
        self.historical_date: str | None = settings.historical_date or (
            datetime.now(UTC).date().isoformat() if self.mode == "replay" else None
        )
        self.day_start_tz: str = (
            "UTC"
            if (settings.day_start_utc or settings.day_end_utc)
            else settings.market_timezone
        )
        self.day_start_hhmm: str = settings.day_start_utc or settings.day_start_local
        self.day_end_hhmm: str = settings.day_end_utc or settings.day_end_local
        self.step_seconds: float = settings.step_seconds
        self.replay_interval_seconds: float = settings.replay_interval_seconds
        self.replay_loop: bool = settings.replay_loop
        self.paused: bool = False
        self.replay_cycle: int = 1 if self.mode == "replay" else 0
        self._anchor_mono: float = time.monotonic()
        self._anchor_sim: datetime | None = None
        if self.mode == "replay" and self.historical_date:
            start_dt, _ = _day_bounds(
                self.historical_date,
                self.day_start_hhmm,
                self.day_end_hhmm,
                self.day_start_tz,
            )
            self._anchor_sim = start_dt

    def _time_scale_unlocked(self) -> float:
        if self.mode != "replay" or self.replay_interval_seconds <= 0:
            return 1.0
        return round(self.step_seconds / self.replay_interval_seconds, 4)

    def _advance_unlocked(self, now_mono: float) -> datetime:
        if self.mode != "replay" or not self.historical_date:
            return datetime.now(UTC)

        start_dt, end_dt = _day_bounds(
            self.historical_date,
            self.day_start_hhmm,
            self.day_end_hhmm,
            self.day_start_tz,
        )
        if self._anchor_sim is None:
            self._anchor_sim = start_dt
            self._anchor_mono = now_mono

        if self.paused:
            self._anchor_mono = now_mono
            return self._anchor_sim

        elapsed_wall = max(0.0, now_mono - self._anchor_mono)
        scale = self._time_scale_unlocked()
        sim_dt = self._anchor_sim + timedelta(seconds=elapsed_wall * scale)

        if sim_dt > end_dt:
            if self.replay_loop:
                day_span = (end_dt - start_dt).total_seconds()
                overshoot = (sim_dt - start_dt).total_seconds()
                cycles_added = int(overshoot // day_span)
                remainder = overshoot % day_span
                self.replay_cycle += cycles_added
                sim_dt = start_dt + timedelta(seconds=remainder)
            else:
                sim_dt = end_dt

        self._anchor_sim = sim_dt
        self._anchor_mono = now_mono
        return sim_dt

    def snapshot(self, now_mono: float | None = None) -> dict[str, Any]:
        mono = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            sim_dt = self._advance_unlocked(mono)
            day_start: str | None = None
            day_end: str | None = None
            if self.mode == "replay" and self.historical_date:
                s_dt, e_dt = _day_bounds(
                    self.historical_date,
                    self.day_start_hhmm,
                    self.day_end_hhmm,
                    self.day_start_tz,
                )
                day_start = s_dt.isoformat()
                day_end = e_dt.isoformat()

            return {
                "mode": self.mode,
                "historical_date": self.historical_date,
                "simulated_time": sim_dt.isoformat(),
                "day_start": day_start,
                "day_end": day_end,
                "step_seconds": self.step_seconds,
                "replay_interval_seconds": (
                    self.replay_interval_seconds if self.mode == "replay" else None
                ),
                "time_scale": 0.0 if self.paused else self._time_scale_unlocked(),
                "replay_cycle": self.replay_cycle if self.mode == "replay" else 0,
                "replay_loop": self.replay_loop,
                "paused": self.paused,
                "server_time": datetime.now(UTC).isoformat(),
            }

    def set_mode(
        self, payload: ModePayload, now_mono: float | None = None
    ) -> dict[str, Any]:
        mono = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            if payload.day_start_utc or payload.day_end_utc:
                new_tz = "UTC"
                new_start_hhmm = payload.day_start_utc or (
                    self.day_start_hhmm if self.day_start_tz == "UTC" else "13:30"
                )
                new_end_hhmm = payload.day_end_utc or (
                    self.day_end_hhmm if self.day_start_tz == "UTC" else "21:05"
                )
            else:
                new_tz = settings.market_timezone
                new_start_hhmm = settings.day_start_local
                new_end_hhmm = settings.day_end_local

            if payload.mode == "replay":
                target_date = (
                    payload.historical_date
                    or self.historical_date
                    or datetime.now(UTC).date().isoformat()
                )
                start_dt, _ = _day_bounds(
                    target_date, new_start_hhmm, new_end_hhmm, new_tz
                )
            else:
                target_date = None
                start_dt = None

            # Preserve current simulated position if only tweaking speed/pause on same day
            same_replay_day = (
                self.mode == "replay"
                and payload.mode == "replay"
                and target_date == self.historical_date
                and new_start_hhmm == self.day_start_hhmm
                and new_end_hhmm == self.day_end_hhmm
                and new_tz == self.day_start_tz
            )
            if same_replay_day:
                self._advance_unlocked(mono)

            self.mode = payload.mode
            self.historical_date = target_date
            self.day_start_tz = new_tz
            self.day_start_hhmm = new_start_hhmm
            self.day_end_hhmm = new_end_hhmm
            if payload.replay_interval_seconds is not None:
                self.replay_interval_seconds = payload.replay_interval_seconds
            if payload.step_seconds is not None:
                self.step_seconds = payload.step_seconds
            if payload.replay_loop is not None:
                self.replay_loop = payload.replay_loop
            if payload.paused is not None:
                self.paused = payload.paused
            elif payload.mode == "live":
                self.paused = False

            if payload.mode == "live":
                self.replay_cycle = 0
                self._anchor_sim = None
                self._anchor_mono = mono
            elif not same_replay_day:
                self.replay_cycle += 1
                self._anchor_sim = start_dt
                self._anchor_mono = mono

        logger.info(
            "Clock updated -> mode=%s date=%s interval=%.1fs step=%.0fs scale=%.2fx paused=%s",
            self.mode,
            self.historical_date,
            self.replay_interval_seconds,
            self.step_seconds,
            self._time_scale_unlocked(),
            self.paused,
        )
        return self.snapshot(mono)

    def set_paused(self, paused: bool, now_mono: float | None = None) -> dict[str, Any]:
        mono = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            self._advance_unlocked(mono)
            self.paused = paused
            self._anchor_mono = mono
        return self.snapshot(mono)


clock = SimulationClock()
app = FastAPI(title="JungleTicker Time Service")


@app.get("/healthz")
def health() -> dict[str, Any]:
    snap = clock.snapshot()
    return {"status": "ok", **snap}


@app.get("/time")
def get_time() -> dict[str, Any]:
    return clock.snapshot()


@app.get("/mode")
def get_mode() -> dict[str, Any]:
    return clock.snapshot()


@app.post("/mode")
def set_mode(payload: ModePayload) -> dict[str, Any]:
    try:
        return clock.set_mode(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/pause")
def pause_clock() -> dict[str, Any]:
    return clock.set_paused(True)


@app.post("/resume")
def resume_clock() -> dict[str, Any]:
    return clock.set_paused(False)

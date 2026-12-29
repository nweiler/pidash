"""Thread-safe background refresh store for weather and calendar data."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, tzinfo

from .config import AppConfig
from .ical import fetch_calendars, make_demo_calendar
from .models import CalendarSnapshot, WeatherSnapshot
from .weather import fetch_weather, make_demo_weather


@dataclass(frozen=True)
class DashboardState:
    weather: WeatherSnapshot | None
    calendar: CalendarSnapshot | None
    weather_error: str | None
    calendar_error: str | None
    refreshing_weather: bool
    refreshing_calendar: bool


class DashboardStore:
    """Manages non-blocking periodic refreshes of weather and iCalendar feeds."""

    def __init__(self, config: AppConfig, tz: tzinfo, demo: bool = False) -> None:
        self._config = config
        self._tz = tz
        self._demo = demo
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        self._weather: WeatherSnapshot | None = None
        self._calendar: CalendarSnapshot | None = None
        self._weather_error: str | None = None
        self._calendar_error: str | None = None
        self._refreshing_weather = False
        self._refreshing_calendar = False
        self._last_weather_mono = 0.0
        self._last_calendar_mono = 0.0
        self._force_refresh = True

        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Load initial demo state or start the background poller thread."""
        if self._demo:
            with self._lock:
                self._weather = make_demo_weather(
                    self._tz,
                    units=self._config.weather.units,
                    location_name=self._config.weather.location_name,
                )
                self._calendar = make_demo_calendar(self._tz)
            return

        self._thread = threading.Thread(target=self._run_loop, name="pidash-fetcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Signal the background worker thread to exit cleanly."""
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def trigger_refresh(self) -> None:
        """Request an immediate refresh of all enabled data sources."""
        if self._demo:
            with self._lock:
                self._weather = make_demo_weather(
                    self._tz,
                    units=self._config.weather.units,
                    location_name=self._config.weather.location_name,
                )
                self._calendar = make_demo_calendar(self._tz)
            return
        with self._lock:
            self._force_refresh = True
        self._wake_event.set()

    def snapshot(self) -> DashboardState:
        with self._lock:
            return DashboardState(
                weather=self._weather,
                calendar=self._calendar,
                weather_error=self._weather_error,
                calendar_error=self._calendar_error,
                refreshing_weather=self._refreshing_weather,
                refreshing_calendar=self._refreshing_calendar,
            )

    def _run_loop(self) -> None:
        weather_interval = self._config.weather.refresh_minutes * 60.0
        cal_interval = self._config.calendar.refresh_minutes * 60.0

        while not self._stop_event.is_set():
            now_mono = time.monotonic()
            with self._lock:
                force = self._force_refresh
                self._force_refresh = False

            cal_enabled = self._config.calendar.enabled and self._config.display.layout != "bedroom"
            need_weather = self._config.weather.enabled and (
                force or self._last_weather_mono == 0.0 or (now_mono - self._last_weather_mono) >= weather_interval
            )
            need_cal = cal_enabled and (
                force or self._last_calendar_mono == 0.0 or (now_mono - self._last_calendar_mono) >= cal_interval
            )

            if need_weather and not self._stop_event.is_set():
                self._refresh_weather_once()
            if need_cal and not self._stop_event.is_set():
                self._refresh_calendar_once()

            # Compute time until next scheduled refresh (capped to 30s wake checks)
            now_mono = time.monotonic()
            waits = [30.0]
            if self._config.weather.enabled and self._last_weather_mono > 0:
                waits.append(max(1.0, weather_interval - (now_mono - self._last_weather_mono)))
            if self._config.calendar.enabled and self._last_calendar_mono > 0:
                waits.append(max(1.0, cal_interval - (now_mono - self._last_calendar_mono)))

            self._wake_event.wait(timeout=min(waits))
            self._wake_event.clear()

    def _refresh_weather_once(self) -> None:
        with self._lock:
            self._refreshing_weather = True
        try:
            snap = fetch_weather(self._config.weather, self._tz, self._config.cache_dir)
            with self._lock:
                self._weather = snap
                self._weather_error = snap.error
        except Exception as exc:
            with self._lock:
                self._weather_error = f"Weather error: {exc}"
        finally:
            with self._lock:
                self._refreshing_weather = False
                self._last_weather_mono = time.monotonic()

    def _refresh_calendar_once(self) -> None:
        with self._lock:
            self._refreshing_calendar = True
        try:
            if not self._config.calendar.feeds:
                snap = CalendarSnapshot(
                    fetched_at=datetime.now(self._tz),
                    events=(),
                    feed_names=(),
                    stale=False,
                    errors=(),
                )
            else:
                snap = fetch_calendars(self._config.calendar, self._tz, self._config.cache_dir)
            with self._lock:
                self._calendar = snap
                self._calendar_error = "; ".join(snap.errors) if snap.errors else None
        except Exception as exc:
            with self._lock:
                self._calendar_error = f"Calendar error: {exc}"
        finally:
            with self._lock:
                self._refreshing_calendar = False
                self._last_calendar_mono = time.monotonic()

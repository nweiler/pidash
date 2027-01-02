"""Shared data models and timezone helpers for pidash."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def resolve_timezone(tz_name: str) -> ZoneInfo | timezone:
    """Resolve an IANA timezone name or 'local' to a tzinfo instance."""
    if not tz_name or tz_name.lower() == "local":
        local_tz = datetime.now().astimezone().tzinfo
        return local_tz if local_tz is not None else timezone.utc
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        local_tz = datetime.now().astimezone().tzinfo
        return local_tz if local_tz is not None else timezone.utc


@dataclass(frozen=True)
class CurrentWeather:
    temperature: float
    apparent_temperature: float
    humidity: int
    wind_speed: float
    weather_code: int
    is_day: bool
    temp_unit: str = "°F"
    wind_unit: str = "mph"


@dataclass(frozen=True)
class HourlyForecast:
    time: datetime
    temperature: float
    weather_code: int
    precip_probability: int


@dataclass(frozen=True)
class DailyForecast:
    day: date
    weather_code: int
    temp_max: float
    temp_min: float
    precip_probability: int
    sunrise: str = ""
    sunset: str = ""


@dataclass(frozen=True)
class WeatherSnapshot:
    location_name: str
    fetched_at: datetime
    current: CurrentWeather
    daily: tuple[DailyForecast, ...] = field(default_factory=tuple)
    hourly: tuple[HourlyForecast, ...] = field(default_factory=tuple)
    stale: bool = False
    error: str | None = None


@dataclass(frozen=True)
class CalendarEvent:
    uid: str
    summary: str
    start: datetime
    end: datetime
    all_day: bool
    calendar_name: str
    color: str = "cyan"
    location: str = ""


@dataclass(frozen=True)
class CalendarSnapshot:
    fetched_at: datetime
    events: tuple[CalendarEvent, ...] = field(default_factory=tuple)
    feed_names: tuple[tuple[str, str], ...] = field(default_factory=tuple)  # (name, color)
    stale: bool = False
    errors: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class TodoistTask:
    id: str
    content: str
    priority: int = 1  # 4 = highest (P1), 3 = P2, 2 = P3, 1 = normal (P4)
    due_date: date | None = None
    due_label: str = ""
    is_overdue: bool = False


@dataclass(frozen=True)
class TodoistSnapshot:
    fetched_at: datetime
    tasks: tuple[TodoistTask, ...] = field(default_factory=tuple)
    stale: bool = False
    error: str | None = None

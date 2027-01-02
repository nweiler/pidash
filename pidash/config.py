"""Configuration loading and validation for pidash."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


VALID_COLORS = ("cyan", "green", "yellow", "magenta", "blue", "red", "white")
VALID_THEMES = ("default", "amber", "phosphor", "crimson", "mono")
VALID_LAYOUTS = ("dashboard", "bedroom")
VALID_RENDERERS = ("auto", "fb", "window", "curses")
VALID_AMBIENT_MODES = ("weather", "off")
VALID_CALENDAR_VIEWS = ("agenda", "grid")
VALID_WEEK_STARTS = ("sunday", "monday")
VALID_CLOCK_STYLES = ("sleek", "block", "compact")
VALID_BORDER_STYLES = ("minimal", "rounded", "box")


@dataclass(frozen=True)
class DisplayConfig:
    clock_24h: bool = False
    show_seconds: bool = False
    date_format: str = "%A, %B %-d, %Y"
    theme: str = "default"
    layout: str = "dashboard"
    renderer: str = "auto"  # "auto" (fb on Pi tty, window on Windows/macOS, curses on SSH), "fb", "window", or "curses"
    ambient: str = "weather"  # "weather" (subtle weather-reactive backdrop motion) or "off"
    ambient_fps: float = 6.0  # Gentle low-CPU animation frame rate for framebuffer / window modes
    fb_device: str = "/dev/fb0"
    font_regular: str = ""
    font_bold: str = ""
    font_scale: float = 1.0  # Global text scale multiplier (0.75 to 1.6) for distance readability
    clock_style: str = "sleek"
    border_style: str = "minimal"
    ascii_only: bool = False
    show_status_bar: bool = True
    kiosk_mode: bool = False
    dim_start_hour: int | None = None  # e.g. 22 (10 PM)
    dim_end_hour: int | None = None  # e.g. 6 (6 AM)
    refresh_ui_seconds: float = 1.0


@dataclass(frozen=True)
class WeatherConfig:
    enabled: bool = True
    location_name: str = "Seattle, WA"
    latitude: float | None = 47.6062
    longitude: float | None = -122.3321
    units: str = "imperial"  # "imperial" (°F, mph) or "metric" (°C, km/h)
    forecast_days: int = 5
    refresh_minutes: int = 15


@dataclass(frozen=True)
class CalendarFeedConfig:
    name: str
    url: str
    color: str = "cyan"


@dataclass(frozen=True)
class CalendarConfig:
    enabled: bool = True
    view: str = "agenda"  # "agenda" (day-grouped list) or "grid" (7-column weekly blocks)
    grid_weeks: int = 3  # Number of week rows in grid view (2..5)
    week_start: str = "sunday"  # "sunday" or "monday"
    days_ahead: int = 10
    max_events: int = 80
    refresh_minutes: int = 10
    feeds: tuple[CalendarFeedConfig, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class TodoistConfig:
    enabled: bool = True
    api_token: str = ""  # Personal API token (or set TODOIST_API_TOKEN env var)
    filter: str = "today | overdue"  # Todoist filter query (or "" for all active tasks)
    title: str = "Tasks"
    max_tasks: int = 12
    refresh_minutes: int = 5


@dataclass(frozen=True)
class AppConfig:
    timezone: str = "local"  # "local" or IANA tz name e.g. "America/Los_Angeles"
    cache_dir: Path = field(default_factory=lambda: Path.home() / ".cache" / "pidash")
    display: DisplayConfig = field(default_factory=DisplayConfig)
    weather: WeatherConfig = field(default_factory=WeatherConfig)
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    todoist: TodoistConfig = field(default_factory=TodoistConfig)


def default_config_paths() -> list[Path]:
    """Return standard config search paths in priority order."""
    paths: list[Path] = []
    env_path = os.environ.get("PIDASH_CONFIG")
    if env_path:
        paths.append(Path(env_path).expanduser())
    paths.append(Path.cwd() / "config.toml")
    appdata = os.environ.get("APPDATA")
    if appdata:
        paths.append(Path(appdata) / "pidash" / "config.toml")
    paths.extend(
        [
            Path.home() / ".config" / "pidash" / "config.toml",
            Path("/etc/pidash/config.toml"),
        ]
    )
    return paths


def find_config_file(explicit_path: str | Path | None = None) -> Path | None:
    """Locate the active configuration file, or None if none exists."""
    if explicit_path is not None:
        p = Path(explicit_path).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"Config file not found: {p}")
        return p
    for candidate in default_config_paths():
        if candidate.is_file():
            return candidate
    return None


def _parse_raw_file(path: Path) -> dict[str, Any]:
    raw_bytes = path.read_bytes()
    text = raw_bytes.decode("utf-8-sig")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("JSON config root must be an object")
        return data
    if tomllib is None:
        raise RuntimeError(
            "TOML support requires Python 3.11+ (tomllib). "
            "Use Python 3.11+ or provide a .json config file."
        )
    return tomllib.loads(text)


def load_config(explicit_path: str | Path | None = None) -> tuple[AppConfig, Path | None]:
    """Load AppConfig from TOML/JSON file, falling back to defaults if no file found."""
    found = find_config_file(explicit_path)
    if found is None:
        return AppConfig(), None
    raw = _parse_raw_file(found)
    return parse_config_dict(raw), found


def parse_config_dict(raw: dict[str, Any]) -> AppConfig:
    """Build a validated AppConfig from a parsed dictionary."""
    general = raw.get("general", {}) if isinstance(raw.get("general"), dict) else {}
    timezone = str(general.get("timezone", raw.get("timezone", "local")))
    cache_raw = general.get("cache_dir", raw.get("cache_dir"))
    cache_dir = (
        Path(str(cache_raw)).expanduser()
        if cache_raw
        else Path.home() / ".cache" / "pidash"
    )

    disp_raw = raw.get("display", {}) if isinstance(raw.get("display"), dict) else {}
    theme = str(disp_raw.get("theme", "default")).lower()
    if theme not in VALID_THEMES:
        theme = "default"
    layout = str(disp_raw.get("layout", "dashboard")).lower()
    if layout not in VALID_LAYOUTS:
        layout = "dashboard"
    renderer = str(disp_raw.get("renderer", "auto")).lower()
    if renderer not in VALID_RENDERERS:
        renderer = "auto"
    ambient = str(disp_raw.get("ambient", "weather")).lower()
    if ambient not in VALID_AMBIENT_MODES:
        ambient = "weather"
    ambient_fps = max(1.0, min(15.0, float(disp_raw.get("ambient_fps", 6.0))))
    font_scale = max(0.75, min(1.6, float(disp_raw.get("font_scale", 1.0))))
    clock_style = str(disp_raw.get("clock_style", "sleek")).lower()
    if clock_style not in VALID_CLOCK_STYLES:
        clock_style = "sleek"
    border_style = str(disp_raw.get("border_style", "minimal")).lower()
    if border_style not in VALID_BORDER_STYLES:
        border_style = "minimal"
    default_status = layout != "bedroom"
    dim_start = disp_raw.get("dim_start_hour")
    dim_end = disp_raw.get("dim_end_hour")
    display = DisplayConfig(
        clock_24h=bool(disp_raw.get("clock_24h", False)),
        show_seconds=bool(disp_raw.get("show_seconds", False)),
        date_format=str(disp_raw.get("date_format", "%A, %B %-d, %Y")),
        theme=theme,
        layout=layout,
        renderer=renderer,
        ambient=ambient,
        ambient_fps=ambient_fps,
        fb_device=str(disp_raw.get("fb_device", "/dev/fb0")),
        font_regular=str(disp_raw.get("font_regular", "")),
        font_bold=str(disp_raw.get("font_bold", "")),
        font_scale=font_scale,
        clock_style=clock_style,
        border_style=border_style,
        ascii_only=bool(disp_raw.get("ascii_only", False)),
        show_status_bar=bool(disp_raw.get("show_status_bar", default_status)),
        kiosk_mode=bool(disp_raw.get("kiosk_mode", False)),
        dim_start_hour=int(dim_start) % 24 if dim_start is not None else None,
        dim_end_hour=int(dim_end) % 24 if dim_end is not None else None,
        refresh_ui_seconds=max(0.5, float(disp_raw.get("refresh_ui_seconds", 1.0))),
    )

    wx_raw = raw.get("weather", {}) if isinstance(raw.get("weather"), dict) else {}
    units = str(wx_raw.get("units", "imperial")).lower()
    if units not in ("imperial", "metric"):
        units = "imperial"
    lat = wx_raw.get("latitude")
    lon = wx_raw.get("longitude")
    weather = WeatherConfig(
        enabled=bool(wx_raw.get("enabled", True)),
        location_name=str(wx_raw.get("location_name", "Seattle, WA")),
        latitude=float(lat) if lat is not None else None,
        longitude=float(lon) if lon is not None else None,
        units=units,
        forecast_days=max(1, min(7, int(wx_raw.get("forecast_days", 5)))),
        refresh_minutes=max(1, int(wx_raw.get("refresh_minutes", 15))),
    )

    cal_raw = raw.get("calendar", {}) if isinstance(raw.get("calendar"), dict) else {}
    cal_view = str(cal_raw.get("view", "agenda")).lower()
    if cal_view not in VALID_CALENDAR_VIEWS:
        cal_view = "agenda"
    grid_weeks = max(2, min(5, int(cal_raw.get("grid_weeks", 3))))
    week_start = str(cal_raw.get("week_start", "sunday")).lower()
    if week_start not in VALID_WEEK_STARTS:
        week_start = "sunday"
    feeds_raw = cal_raw.get("feeds", [])
    feeds: list[CalendarFeedConfig] = []
    if isinstance(feeds_raw, list):
        for idx, item in enumerate(feeds_raw):
            if not isinstance(item, dict) or not item.get("url"):
                continue
            color = str(item.get("color", VALID_COLORS[idx % len(VALID_COLORS)])).lower()
            if color not in VALID_COLORS:
                color = VALID_COLORS[idx % len(VALID_COLORS)]
            feeds.append(
                CalendarFeedConfig(
                    name=str(item.get("name", f"Calendar {idx + 1}")),
                    url=str(item["url"]).strip(),
                    color=color,
                )
            )
    calendar = CalendarConfig(
        enabled=bool(cal_raw.get("enabled", True)),
        view=cal_view,
        grid_weeks=grid_weeks,
        week_start=week_start,
        days_ahead=max(1, min(60, int(cal_raw.get("days_ahead", 10)))),
        max_events=max(5, min(300, int(cal_raw.get("max_events", 80)))),
        refresh_minutes=max(1, int(cal_raw.get("refresh_minutes", 10))),
        feeds=tuple(feeds),
    )

    td_raw = raw.get("todoist", {}) if isinstance(raw.get("todoist"), dict) else {}
    td_token = str(td_raw.get("api_token", "")).strip() or os.environ.get("TODOIST_API_TOKEN", "").strip()
    todoist = TodoistConfig(
        enabled=bool(td_raw.get("enabled", True)),
        api_token=td_token,
        filter=str(td_raw.get("filter", "today | overdue")).strip(),
        title=str(td_raw.get("title", "Tasks")).strip() or "Tasks",
        max_tasks=max(1, min(40, int(td_raw.get("max_tasks", 12)))),
        refresh_minutes=max(1, int(td_raw.get("refresh_minutes", 5))),
    )

    return AppConfig(
        timezone=timezone,
        cache_dir=cache_dir,
        display=display,
        weather=weather,
        calendar=calendar,
        todoist=todoist,
    )

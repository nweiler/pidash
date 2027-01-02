"""Curses dashboard UI and headless text-buffer renderer for pidash."""

from __future__ import annotations

import signal
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Protocol

try:
    import curses

    HAS_CURSES = True
except ImportError:  # pragma: no cover
    curses = None  # type: ignore[assignment]
    HAS_CURSES = False

from .art import (
    BoxChars,
    get_box_chars,
    get_colored_weather_icon,
    get_large_colored_weather_icon,
    render_big_clock,
    render_huge_clock,
    render_large_temp,
    render_medium_temp,
)
from .config import (
    VALID_BORDER_STYLES,
    VALID_CALENDAR_VIEWS,
    VALID_CLOCK_STYLES,
    VALID_LAYOUTS,
    VALID_THEMES,
    AppConfig,
)
from .models import CalendarEvent, CalendarSnapshot, WeatherSnapshot
from .state import DashboardState, DashboardStore
from .weather import describe_wmo, wmo_icon_kind


class Canvas(Protocol):
    """Abstract drawing surface implemented by both CursesCanvas and TextBufferCanvas."""

    @property
    def height(self) -> int: ...

    @property
    def width(self) -> int: ...

    def put(self, y: int, x: int, text: str, style: str = "normal") -> None: ...


class TextBufferCanvas:
    """In-memory 2D character grid for --render-once previews and unit tests."""

    def __init__(self, height: int, width: int) -> None:
        self._height = max(1, height)
        self._width = max(1, width)
        self._grid: list[list[str]] = [[" "] * self._width for _ in range(self._height)]

    @property
    def height(self) -> int:
        return self._height

    @property
    def width(self) -> int:
        return self._width

    def put(self, y: int, x: int, text: str, style: str = "normal") -> None:
        if y < 0 or y >= self._height or not text:
            return
        row = self._grid[y]
        for idx, ch in enumerate(text):
            col = x + idx
            if 0 <= col < self._width:
                row[col] = ch

    def to_string(self) -> str:
        return "\n".join("".join(row) for row in self._grid)


class CursesCanvas:
    """Thin, crash-safe curses drawing adapter with 16-color TTY themes and night-dim."""

    def __init__(self, stdscr: curses.window, theme: str = "default", dimmed: bool = False) -> None:
        self._stdscr = stdscr
        self._height, self._width = stdscr.getmaxyx()
        self._theme = theme
        self._dimmed = dimmed
        self._attrs: dict[str, int] = {}
        self._init_styles()

    @property
    def height(self) -> int:
        return self._height

    @property
    def width(self) -> int:
        return self._width

    def _init_styles(self) -> None:
        has_colors = curses.has_colors()
        dim_flag = curses.A_DIM if self._dimmed else 0
        bold_flag = 0 if self._dimmed else curses.A_BOLD

        if not has_colors or self._theme == "mono":
            mono = {
                "normal": dim_flag,
                "bold": bold_flag | dim_flag,
                "dim": curses.A_DIM,
                "past": curses.A_DIM,
                "border": curses.A_DIM,
                "day_rule": curses.A_DIM,
                "accent": bold_flag | dim_flag,
                "title": bold_flag | dim_flag,
                "clock": bold_flag | dim_flag,
                "hero_temp": bold_flag | dim_flag,
                "temp": bold_flag | dim_flag,
                "sun": bold_flag | dim_flag,
                "cloud": dim_flag,
                "rain": bold_flag | dim_flag,
                "now_badge": bold_flag | dim_flag,
                "now_rail": bold_flag | dim_flag,
                "today_rail": curses.A_DIM,
                "warn": bold_flag | dim_flag,
                "error": curses.A_REVERSE,
                "status": curses.A_DIM,
            }
            for color_name in ("cyan", "green", "yellow", "magenta", "blue", "red", "white"):
                mono[f"cal_{color_name}"] = bold_flag | dim_flag
                mono[f"allday_{color_name}"] = dim_flag
            self._attrs = mono
            return

        bg = -1
        try:
            curses.use_default_colors()
        except curses.error:
            bg = curses.COLOR_BLACK

        pair_defs = {
            1: (curses.COLOR_WHITE, bg),
            2: (curses.COLOR_CYAN, bg),
            3: (curses.COLOR_GREEN, bg),
            4: (curses.COLOR_YELLOW, bg),
            5: (curses.COLOR_MAGENTA, bg),
            6: (curses.COLOR_BLUE, bg),
            7: (curses.COLOR_RED, bg),
        }
        for pair_id, (fg, pbg) in pair_defs.items():
            try:
                curses.init_pair(pair_id, fg, pbg)
            except curses.error:
                pass

        p_white = curses.color_pair(1)
        p_cyan = curses.color_pair(2)
        p_green = curses.color_pair(3)
        p_yellow = curses.color_pair(4)
        p_magenta = curses.color_pair(5)
        p_blue = curses.color_pair(6)
        p_red = curses.color_pair(7)

        if self._theme == "amber":
            self._attrs = {
                "normal": p_yellow | dim_flag,
                "bold": p_yellow | bold_flag | dim_flag,
                "dim": p_yellow | curses.A_DIM,
                "past": p_yellow | curses.A_DIM,
                "border": p_yellow | curses.A_DIM,
                "day_rule": p_yellow | curses.A_DIM,
                "accent": p_yellow | bold_flag | dim_flag,
                "title": p_yellow | bold_flag | dim_flag,
                "clock": p_yellow | bold_flag | dim_flag,
                "hero_temp": p_yellow | bold_flag | dim_flag,
                "temp": p_yellow | bold_flag | dim_flag,
                "sun": p_yellow | bold_flag | dim_flag,
                "cloud": p_white | curses.A_DIM,
                "rain": p_yellow | dim_flag,
                "now_badge": p_yellow | bold_flag | dim_flag,
                "now_rail": p_yellow | bold_flag | dim_flag,
                "today_rail": p_yellow | curses.A_DIM,
                "warn": p_red | bold_flag | dim_flag,
                "error": p_red | bold_flag,
                "status": p_yellow | curses.A_DIM,
                "cal_cyan": p_yellow | bold_flag | dim_flag,
                "cal_green": p_yellow | dim_flag,
                "cal_yellow": p_yellow | bold_flag | dim_flag,
                "cal_magenta": p_white | dim_flag,
                "cal_blue": p_yellow | dim_flag,
                "cal_red": p_red | bold_flag | dim_flag,
                "cal_white": p_white | dim_flag,
                "allday_cyan": p_yellow | dim_flag,
                "allday_green": p_yellow | curses.A_DIM,
                "allday_yellow": p_yellow | dim_flag,
                "allday_magenta": p_white | curses.A_DIM,
                "allday_blue": p_yellow | curses.A_DIM,
                "allday_red": p_red | dim_flag,
                "allday_white": p_white | curses.A_DIM,
            }
        elif self._theme == "phosphor":
            self._attrs = {
                "normal": p_green | dim_flag,
                "bold": p_green | bold_flag | dim_flag,
                "dim": p_green | curses.A_DIM,
                "past": p_green | curses.A_DIM,
                "border": p_green | curses.A_DIM,
                "day_rule": p_green | curses.A_DIM,
                "accent": p_green | bold_flag | dim_flag,
                "title": p_green | bold_flag | dim_flag,
                "clock": p_green | bold_flag | dim_flag,
                "hero_temp": p_green | bold_flag | dim_flag,
                "temp": p_green | bold_flag | dim_flag,
                "sun": p_yellow | dim_flag,
                "cloud": p_white | curses.A_DIM,
                "rain": p_green | bold_flag | dim_flag,
                "now_badge": p_green | bold_flag | dim_flag,
                "now_rail": p_green | bold_flag | dim_flag,
                "today_rail": p_green | curses.A_DIM,
                "warn": p_yellow | bold_flag | dim_flag,
                "error": p_red | bold_flag,
                "status": p_green | curses.A_DIM,
                "cal_cyan": p_green | bold_flag | dim_flag,
                "cal_green": p_green | dim_flag,
                "cal_yellow": p_yellow | dim_flag,
                "cal_magenta": p_white | dim_flag,
                "cal_blue": p_green | dim_flag,
                "cal_red": p_red | bold_flag | dim_flag,
                "cal_white": p_white | dim_flag,
                "allday_cyan": p_green | dim_flag,
                "allday_green": p_green | curses.A_DIM,
                "allday_yellow": p_yellow | curses.A_DIM,
                "allday_magenta": p_white | curses.A_DIM,
                "allday_blue": p_green | curses.A_DIM,
                "allday_red": p_red | dim_flag,
                "allday_white": p_white | curses.A_DIM,
            }
        elif self._theme == "crimson":
            # Sleep-friendly deep red palette preserving night vision (zero blue light)
            self._attrs = {
                "normal": p_red | dim_flag,
                "bold": p_red | bold_flag | dim_flag,
                "dim": p_red | curses.A_DIM,
                "past": p_red | curses.A_DIM,
                "border": p_red | curses.A_DIM,
                "day_rule": p_red | curses.A_DIM,
                "accent": p_red | bold_flag | dim_flag,
                "title": p_red | bold_flag | dim_flag,
                "clock": p_red | bold_flag | dim_flag,
                "hero_temp": p_red | bold_flag | dim_flag,
                "temp": p_red | bold_flag | dim_flag,
                "sun": p_red | bold_flag | dim_flag,
                "cloud": p_red | curses.A_DIM,
                "rain": p_red | dim_flag,
                "now_badge": p_red | bold_flag | dim_flag,
                "now_rail": p_red | bold_flag | dim_flag,
                "today_rail": p_red | curses.A_DIM,
                "warn": p_yellow | dim_flag,
                "error": p_red | bold_flag,
                "status": p_red | curses.A_DIM,
                "cal_cyan": p_red | bold_flag | dim_flag,
                "cal_green": p_red | dim_flag,
                "cal_yellow": p_yellow | curses.A_DIM,
                "cal_magenta": p_red | dim_flag,
                "cal_blue": p_red | curses.A_DIM,
                "cal_red": p_red | bold_flag | dim_flag,
                "cal_white": p_red | dim_flag,
                "allday_cyan": p_red | curses.A_DIM,
                "allday_green": p_red | curses.A_DIM,
                "allday_yellow": p_red | curses.A_DIM,
                "allday_magenta": p_red | curses.A_DIM,
                "allday_blue": p_red | curses.A_DIM,
                "allday_red": p_red | dim_flag,
                "allday_white": p_red | curses.A_DIM,
            }
        else:
            # Calm, structured dark wall-display palette
            self._attrs = {
                "normal": p_white | dim_flag,
                "bold": p_white | bold_flag | dim_flag,
                "dim": p_white | curses.A_DIM,
                "past": p_white | curses.A_DIM,
                "border": p_white | curses.A_DIM,
                "day_rule": p_white | curses.A_DIM,
                "accent": p_cyan | bold_flag | dim_flag,
                "title": p_cyan | bold_flag | dim_flag,
                "clock": p_white | bold_flag | dim_flag,
                "hero_temp": p_yellow | bold_flag | dim_flag,
                "temp": p_yellow | bold_flag | dim_flag,
                "sun": p_yellow | bold_flag | dim_flag,
                "cloud": p_white | dim_flag,
                "rain": p_cyan | dim_flag,
                "now_badge": p_cyan | bold_flag | dim_flag,
                "now_rail": p_cyan | bold_flag | dim_flag,
                "today_rail": p_white | curses.A_DIM,
                "warn": p_yellow | bold_flag | dim_flag,
                "error": p_red | bold_flag,
                "status": p_white | curses.A_DIM,
                "cal_cyan": p_cyan | dim_flag,
                "cal_green": p_green | dim_flag,
                "cal_yellow": p_yellow | dim_flag,
                "cal_magenta": p_magenta | dim_flag,
                "cal_blue": p_blue | dim_flag,
                "cal_red": p_red | dim_flag,
                "cal_white": p_white | dim_flag,
                "allday_cyan": p_cyan | curses.A_DIM if self._dimmed else p_cyan,
                "allday_green": p_green | curses.A_DIM if self._dimmed else p_green,
                "allday_yellow": p_yellow | curses.A_DIM if self._dimmed else p_yellow,
                "allday_magenta": p_magenta | curses.A_DIM if self._dimmed else p_magenta,
                "allday_blue": p_blue | curses.A_DIM if self._dimmed else p_blue,
                "allday_red": p_red | curses.A_DIM if self._dimmed else p_red,
                "allday_white": p_white | curses.A_DIM,
            }

    def put(self, y: int, x: int, text: str, style: str = "normal") -> None:
        if y < 0 or y >= self._height or x >= self._width or not text:
            return
        if x < 0:
            text = text[-x:]
            x = 0
        max_len = self._width - x
        if max_len <= 0:
            return
        snippet = text[:max_len]
        if y == self._height - 1 and x + len(snippet) >= self._width:
            snippet = snippet[:-1]
            if not snippet:
                return
        attr = self._attrs.get(style, self._attrs.get("normal", 0))
        try:
            self._stdscr.addstr(y, x, snippet, attr)
        except curses.error:
            pass


@dataclass
class UIRuntimeState:
    theme: str = "default"
    layout: str = "dashboard"
    calendar_view: str = "agenda"
    ambient: str = "weather"
    clock_style: str = "sleek"
    border_style: str = "minimal"
    dim_override: bool | None = None
    show_help: bool = False
    show_status_bar: bool = True
    cal_scroll: int = 0
    demo: bool = False
    config_path: Path | None = None


def is_in_dim_window(now: datetime, start_hour: int | None, end_hour: int | None) -> bool:
    """Return True if current local hour falls within [start_hour, end_hour)."""
    if start_hour is None or end_hour is None or start_hour == end_hour:
        return False
    hr = now.hour
    if start_hour < end_hour:
        return start_hour <= hr < end_hour
    return hr >= start_hour or hr < end_hour


def _safe_strftime(dt: datetime, fmt: str) -> str:
    try:
        return dt.strftime(fmt)
    except ValueError:
        try:
            # Windows MSVC uses %#d / %#I instead of glibc %-d / %-I
            return dt.strftime(fmt.replace("%-", "%#"))
        except ValueError:
            return dt.strftime(fmt.replace("%-", "%"))


def _truncate_ascii_safe(text: str, width: int, ascii_only: bool) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    ellipsis = ".." if ascii_only else "…"
    return text[: width - len(ellipsis)] + ellipsis


def _format_time_short(dt: datetime, clock_24h: bool) -> str:
    if clock_24h:
        return dt.strftime("%H:%M")
    hour = dt.hour % 12 or 12
    suffix = "a" if dt.hour < 12 else "p"
    return f"{hour}:{dt.minute:02d}{suffix}"


def _format_age(then: datetime | None, now: datetime) -> str:
    if then is None:
        return "never"
    secs = max(0, int((now - then).total_seconds()))
    if secs < 60:
        return "just now"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m ago"
    hrs = mins // 60
    return f"{hrs}h ago"


def _format_duration_short(delta: timedelta) -> str:
    total_mins = max(1, int(delta.total_seconds() // 60))
    if total_mins < 60:
        return f"{total_mins}m"
    hrs, mins = divmod(total_mins, 60)
    if hrs < 24:
        return f"{hrs}h {mins}m" if mins else f"{hrs}h"
    days = hrs // 24
    return f"{days}d"


def _format_countdown(delta: timedelta) -> str:
    return f"in {_format_duration_short(delta)}"


def _draw_section_rule(
    canvas: Canvas,
    y: int,
    x0: int,
    width: int,
    label: str,
    label_style: str,
    box: BoxChars,
    ascii_only: bool,
) -> None:
    """Draw a section or day heading followed by a subtle trailing hairline."""
    clipped = _truncate_ascii_safe(label, width, ascii_only)
    canvas.put(y, x0, clipped, label_style)
    rule_x = x0 + len(clipped) + 1
    rule_w = width - len(clipped) - 1
    if rule_w >= 2:
        canvas.put(y, rule_x, box.h * rule_w, "day_rule")


def _find_up_next(events: tuple[CalendarEvent, ...], now: datetime) -> tuple[str, CalendarEvent] | None:
    """Return ('NOW', event) for an active timed event, or ('NEXT', event) for the next upcoming one."""
    for ev in events:
        if not ev.all_day and ev.start <= now < ev.end:
            return ("NOW", ev)
    for ev in events:
        if not ev.all_day and ev.start > now:
            return ("NEXT", ev)
    today = now.date()
    for ev in events:
        if ev.all_day and ev.end.date() > today:
            return ("TODAY" if ev.start.date() <= today else "NEXT", ev)
    return None


def _group_events_by_day(
    events: tuple[CalendarEvent, ...],
    today: date,
    days_ahead: int,
) -> list[tuple[date, list[CalendarEvent]]]:
    """Group events by local calendar date, expanding multi-day all-day events across days."""
    buckets: dict[date, list[CalendarEvent]] = {}
    last_day = today + timedelta(days=days_ahead - 1)

    for ev in events:
        if ev.all_day:
            cur_d = max(today, ev.start.date())
            end_d = min(last_day, (ev.end - timedelta(seconds=1)).date())
            while cur_d <= end_d:
                buckets.setdefault(cur_d, []).append(ev)
                cur_d += timedelta(days=1)
        else:
            d = ev.start.date()
            if today <= d <= last_day:
                buckets.setdefault(d, []).append(ev)

    result: list[tuple[date, list[CalendarEvent]]] = []
    for d in sorted(buckets.keys()):
        day_events = sorted(buckets[d], key=lambda e: (not e.all_day, e.start, e.summary.lower()))
        result.append((d, day_events))
    return result


def build_calendar_grid(
    events: tuple[CalendarEvent, ...],
    today: date,
    weeks: int = 3,
    week_start: str = "sunday",
) -> list[list[tuple[date, list[CalendarEvent]]]]:
    """Build a rolling `weeks` x 7 calendar grid starting from the beginning of `today`'s week."""
    weeks = max(1, min(6, weeks))
    offset = (today.weekday() + 1) % 7 if week_start == "sunday" else today.weekday()
    grid_start = today - timedelta(days=offset)
    grid_end = grid_start + timedelta(days=weeks * 7 - 1)

    buckets: dict[date, list[CalendarEvent]] = {}
    for ev in events:
        if ev.all_day:
            cur_d = max(grid_start, ev.start.date())
            end_d = min(grid_end, (ev.end - timedelta(seconds=1)).date())
            while cur_d <= end_d:
                buckets.setdefault(cur_d, []).append(ev)
                cur_d += timedelta(days=1)
        else:
            d = ev.start.date()
            if grid_start <= d <= grid_end:
                buckets.setdefault(d, []).append(ev)

    rows: list[list[tuple[date, list[CalendarEvent]]]] = []
    for w_idx in range(weeks):
        week_row: list[tuple[date, list[CalendarEvent]]] = []
        for d_idx in range(7):
            cell_date = grid_start + timedelta(days=w_idx * 7 + d_idx)
            evs = sorted(
                buckets.get(cell_date, ()),
                key=lambda e: (not e.all_day, e.start, e.summary.lower()),
            )
            week_row.append((cell_date, evs))
        rows.append(week_row)
    return rows


def _day_heading(d: date, today: date, ascii_only: bool) -> str:
    sep = " - " if ascii_only else " · "
    label = _safe_strftime(datetime.combine(d, datetime.min.time()), "%a, %b %-d")
    if d == today:
        return f"TODAY{sep}{label}"
    if d == today + timedelta(days=1):
        return f"TOMORROW{sep}{label}"
    day_name = _safe_strftime(datetime.combine(d, datetime.min.time()), "%A").upper()
    md = _safe_strftime(datetime.combine(d, datetime.min.time()), "%b %-d")
    return f"{day_name}{sep}{md}"


def _render_bedroom(
    canvas: Canvas,
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    ui_state: UIRuntimeState,
    box: BoxChars,
) -> None:
    """Render serene bedside layout: huge clock + huge weather, no calendar, minimal chrome."""
    h = canvas.height
    w = canvas.width
    ascii_only = config.display.ascii_only
    clock_style = ui_state.clock_style or config.display.clock_style
    border_style = ui_state.border_style or config.display.border_style
    show_status = ui_state.show_status_bar and h >= 18

    # Optional subtle outer frame only if user explicitly selected rounded/box
    if border_style != "minimal":
        canvas.put(0, 0, box.tl + (box.h * (w - 2)) + box.tr, "border")
        for y in range(1, h - 1):
            canvas.put(y, 0, box.v, "border")
            canvas.put(y, w - 1, box.v, "border")
        canvas.put(h - 1, 0, box.bl + (box.h * (w - 2)) + box.br, "border")

    avail_h = h - (2 if show_status else 0) - (2 if border_style != "minimal" else 0)
    top_bound = 1 if border_style != "minimal" else 0

    if config.display.clock_24h:
        time_str = now.strftime("%H:%M:%S" if config.display.show_seconds else "%H:%M")
        ampm = ""
    else:
        hour_12 = now.hour % 12 or 12
        sec_part = f":{now.second:02d}" if config.display.show_seconds else ""
        time_str = f"{hour_12:02d}:{now.minute:02d}{sec_part}"
        ampm = "AM" if now.hour < 12 else "PM"

    # Choose scale: Huge 9-row clock + 6-row weather icon + 5-row temp when room allows
    use_huge = (avail_h >= 24) and (w >= 86) and not config.display.show_seconds and clock_style != "block"
    if use_huge:
        clock_lines = render_huge_clock(time_str, ascii_only=ascii_only)
    else:
        use_compact = (avail_h < 18) or (w < 58) or (clock_style == "compact")
        clock_lines = render_big_clock(time_str, compact=use_compact, ascii_only=ascii_only, style=clock_style)

    clock_h = len(clock_lines)
    clock_text_w = max(len(line) for line in clock_lines)
    total_clock_w = clock_text_w + (4 if ampm else 0)

    has_weather = config.weather.enabled
    weather_h = (6 if use_huge else 4) if has_weather else 0

    # Total vertical composition height: clock + gap + date + gap + divider + gap + weather
    gap_after_clock = 2 if avail_h >= 28 else 1
    gap_around_div = 2 if avail_h >= 30 else 1
    if has_weather:
        block_h = clock_h + gap_after_clock + 1 + gap_around_div + 1 + gap_around_div + weather_h
    else:
        block_h = clock_h + gap_after_clock + 1

    start_y = top_bound + max(1, (avail_h - block_h) // 2)

    # --- 1. Huge Centered Clock ---
    clock_x = max(2, (w - total_clock_w) // 2)
    for idx, line in enumerate(clock_lines):
        canvas.put(start_y + idx, clock_x, line, "clock")
    if ampm:
        canvas.put(start_y + clock_h - 1, clock_x + clock_text_w + 2, ampm, "dim")

    # --- 2. Quiet Centered Date (omit year for calmer bedside feel if default format) ---
    date_y = start_y + clock_h + gap_after_clock
    date_fmt = "%A, %B %-d" if config.display.date_format == "%A, %B %-d, %Y" else config.display.date_format
    date_str = _safe_strftime(now, date_fmt)
    if len(date_str) > w - 6:
        date_str = _safe_strftime(now, "%a, %b %-d")
    canvas.put(date_y, max(2, (w - len(date_str)) // 2), date_str, "dim")

    # --- 3. Subtle Floating Hairline + Huge Centered Weather ---
    if has_weather:
        div_y = date_y + 1 + gap_around_div
        div_w = min(w - 12, max(40, int(w * 0.66)))
        if div_w > 10:
            canvas.put(div_y, max(2, (w - div_w) // 2), box.h * div_w, "border")

        wx_y = div_y + 1 + gap_around_div
        weather = state.weather
        if weather is None:
            msg = "Updating weather..." if state.refreshing_weather else (state.weather_error or "Weather unavailable")
            canvas.put(wx_y + 1, max(2, (w - len(msg)) // 2), msg, "dim")
        else:
            cur = weather.current
            deg_unit = "F" if cur.temp_unit.endswith("F") else "C"
            ds = box.deg if not ascii_only else ""
            sep = " - " if ascii_only else " · "
            cond = describe_wmo(cur.weather_code)
            icon_kind = wmo_icon_kind(cur.weather_code, cur.is_day)

            if use_huge:
                icon_rows = get_large_colored_weather_icon(icon_kind)
                icon_w = 17
                temp_lines = render_large_temp(round(cur.temperature), ascii_only=ascii_only, style=clock_style)
                temp_w = max(len(l) for l in temp_lines) + 1  # + unit
                meta_lines: list[tuple[str, str]] = [(cond, "bold")]
                if weather.daily:
                    d0 = weather.daily[0]
                    meta_lines.append((f"H {round(d0.temp_max)}{ds}  L {round(d0.temp_min)}{ds}{sep}Feels {round(cur.apparent_temperature)}{ds}", "normal"))
                    rain_pct = d0.precip_probability
                    meta_lines.append((f"Rain {rain_pct}%{sep}Wind {round(cur.wind_speed)} {cur.wind_unit}", "accent" if rain_pct >= 50 else "dim"))
                    sun_part = f"{sep}Sun {d0.sunrise}–{d0.sunset}" if (d0.sunrise and d0.sunset and not ascii_only) else ""
                    loc_line = "Offline cache" if weather.stale else f"{weather.location_name}{sun_part}"
                    meta_lines.append((loc_line, "warn" if weather.stale else "dim"))
                else:
                    meta_lines.append((f"Feels {round(cur.apparent_temperature)}{ds}{sep}Wind {round(cur.wind_speed)} {cur.wind_unit}", "dim"))
                    meta_lines.append((weather.location_name, "dim"))

                meta_w = max(len(t) for t, _ in meta_lines)
                gap1 = 4
                gap2 = 5
                total_wx_w = icon_w + gap1 + temp_w + gap2 + meta_w
                if total_wx_w > w - 6:
                    gap1 = 2
                    gap2 = 3
                    meta_w = max(14, (w - 6) - icon_w - gap1 - temp_w - gap2)
                    total_wx_w = icon_w + gap1 + temp_w + gap2 + meta_w

                wx_x = max(2, (w - total_wx_w) // 2)
                # Large 6-row multi-color icon
                for r_idx, segments in enumerate(icon_rows):
                    cx = wx_x
                    for seg_text, seg_style in segments:
                        canvas.put(wx_y + r_idx, cx, seg_text, seg_style)
                        cx += len(seg_text)

                # Huge 5-row temperature vertically centered against 6-row icon
                tx = wx_x + icon_w + gap1
                for i, line in enumerate(temp_lines):
                    canvas.put(wx_y + i, tx, line, "hero_temp")
                canvas.put(wx_y + 4, tx + max(len(l) for l in temp_lines), deg_unit, "dim")

                # Calm 4-line metadata block aligned nicely with the 5-row temperature
                mx = tx + temp_w + gap2
                row_offsets = (0, 1, 2, 4)
                for (m_text, m_style), r_off in zip(meta_lines, row_offsets):
                    canvas.put(wx_y + r_off, mx, _truncate_ascii_safe(m_text, meta_w, ascii_only), m_style)
            else:
                # Compact bedroom fallback (e.g. 80x24)
                icon_rows = get_colored_weather_icon(icon_kind)
                icon_w = 11
                temp_lines = render_medium_temp(round(cur.temperature), ascii_only=ascii_only)
                temp_w = max(len(l) for l in temp_lines) + 2
                meta_lines = [(cond, "bold")]
                if weather.daily:
                    d0 = weather.daily[0]
                    meta_lines.append((f"H {round(d0.temp_max)}{ds}  L {round(d0.temp_min)}{ds}{sep}Feels {round(cur.apparent_temperature)}{ds}", "normal"))
                    meta_lines.append((f"{weather.location_name}{sep}Rain {d0.precip_probability}%", "dim"))
                else:
                    meta_lines.append((weather.location_name, "dim"))
                meta_w = max(len(t) for t, _ in meta_lines)
                total_wx_w = icon_w + 3 + temp_w + 3 + meta_w
                wx_x = max(2, (w - min(w - 4, total_wx_w)) // 2)
                for r_idx, segments in enumerate(icon_rows):
                    cx = wx_x
                    for seg_text, seg_style in segments:
                        canvas.put(wx_y + r_idx, cx, seg_text, seg_style)
                        cx += len(seg_text)
                tx = wx_x + icon_w + 3
                for i, line in enumerate(temp_lines):
                    canvas.put(wx_y + i, tx, line, "hero_temp")
                canvas.put(wx_y + 2, tx + max(len(l) for l in temp_lines), deg_unit, "dim")
                mx = tx + temp_w + 3
                rem_w = max(8, w - mx - 2)
                for idx, (m_text, m_style) in enumerate(meta_lines):
                    canvas.put(wx_y + idx, mx, _truncate_ascii_safe(m_text, rem_w, ascii_only), m_style)

    # Optional status bar (hidden by default in bedroom mode; toggle with 's')
    if show_status:
        status_y = h - 2 if border_style != "minimal" else h - 1
        _render_status_bar(
            canvas=canvas,
            y=status_y,
            x0=2,
            width=max(0, w - 4),
            state=state,
            config=config,
            now=now,
            ui_state=ui_state,
            box=box,
        )

    if ui_state.show_help:
        _render_help_overlay(canvas, config, state, ui_state, box)


def render_dashboard(
    canvas: Canvas,
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    ui_state: UIRuntimeState,
) -> None:
    """Render either the full Structured Scan dashboard or the serene Bedroom layout."""
    h = canvas.height
    w = canvas.width
    ascii_only = config.display.ascii_only
    border_style = ui_state.border_style or config.display.border_style
    clock_style = ui_state.clock_style or config.display.clock_style
    layout = ui_state.layout or config.display.layout
    box = get_box_chars(ascii_only, border_style=border_style)

    if h < 12 or w < 44:
        msg = f"pidash needs >= 44x12 (now {w}x{h})"
        canvas.put(h // 2, max(0, (w - len(msg)) // 2), msg, "warn")
        return

    if layout == "bedroom":
        _render_bedroom(canvas, state, config, now, ui_state, box)
        return

    minimal = border_style == "minimal"
    compact_header = (h < 23) or (w < 92) or (clock_style == "compact")
    header_rows = 3 if compact_header else 5

    top_pad = 1 if (minimal and h >= 26) else (0 if minimal else 1)
    header_y0 = top_pad
    header_div_y = header_y0 + header_rows + (1 if (minimal and h >= 26) else 0)

    show_status = ui_state.show_status_bar and h >= 16
    if minimal:
        status_y = h - 1
        status_div_y = h - 2 if show_status else h
        body_top_y = header_div_y + (2 if h >= 28 else 1)
        body_bottom_y = (status_div_y - 1) if show_status else (h - 1)
        outer_pad = 2
    else:
        status_y = h - 2
        status_div_y = h - 3 if show_status else h - 1
        body_top_y = header_div_y + 1
        body_bottom_y = status_div_y - 1
        outer_pad = 2

    if config.weather.enabled and config.calendar.enabled:
        split_x = max(36, min(w - 32 if w >= 100 else w - 28, int(w * 0.67)))
    elif config.calendar.enabled:
        split_x = w - 1
    else:
        split_x = 0

    # --- 1. Draw subtle chrome (minimal floating hairlines vs rounded/sharp frame) ---
    if minimal:
        line_w = max(0, w - outer_pad * 2)
        canvas.put(header_div_y, outer_pad, box.h * line_w, "border")
        if 0 < split_x < w - outer_pad:
            for y in range(body_top_y, body_bottom_y):
                canvas.put(y, split_x, box.v, "border")
        if show_status:
            canvas.put(status_div_y, outer_pad, box.h * line_w, "border")
    else:
        canvas.put(0, 0, box.tl + (box.h * (w - 2)) + box.tr, "border")
        for y in range(1, h - 1):
            canvas.put(y, 0, box.v, "border")
            canvas.put(y, w - 1, box.v, "border")
        canvas.put(h - 1, 0, box.bl + (box.h * (w - 2)) + box.br, "border")

        canvas.put(header_div_y, 0, box.t_right + (box.h * (w - 2)) + box.t_left, "border")

        if 0 < split_x < w - 1:
            canvas.put(0, split_x, box.t_down, "border")
            for y in range(1, header_div_y):
                canvas.put(y, split_x, box.v, "border")
            canvas.put(header_div_y, split_x, box.cross, "border")
            for y in range(body_top_y, status_div_y):
                canvas.put(y, split_x, box.v, "border")
            canvas.put(status_div_y, split_x, box.t_up, "border")

        if show_status:
            canvas.put(status_div_y, 0, box.t_right + (box.h * (w - 2)) + box.t_left, "border")
            if 0 < split_x < w - 1:
                canvas.put(status_div_y, split_x, box.t_up, "border")

    # --- 2. Header Left: Clock + Date + Rail-Anchored NOW/Next Block ---
    left_hdr_end = split_x if split_x > 0 else w - outer_pad
    _render_header_clock_and_date(
        canvas=canvas,
        x0=outer_pad,
        y0=header_y0,
        width=max(0, left_hdr_end - outer_pad - 2),
        height=header_rows,
        compact=compact_header,
        clock_style=clock_style,
        config=config,
        now=now,
        calendar=state.calendar,
        box=box,
    )

    # --- 3. Header Right: Hero Current Weather (Multi-Color Icon + 3-Row Temp) ---
    if config.weather.enabled and split_x < w - outer_pad - 2:
        right_x0 = split_x + 3 if minimal else split_x + 2
        right_w = max(0, (w - outer_pad) - right_x0)
        _render_header_weather(
            canvas=canvas,
            x0=right_x0,
            y0=header_y0,
            width=right_w,
            height=header_rows,
            weather=state.weather,
            weather_error=state.weather_error,
            refreshing=state.refreshing_weather,
            box=box,
            ascii_only=ascii_only,
        )

    # --- 4. Body Left: Structured Calendar Agenda or 7-Column Weekly Grid ---
    if config.calendar.enabled and split_x > 4 and body_bottom_y >= body_top_y:
        cal_w = max(0, split_x - outer_pad - 2)
        _render_calendar_pane(
            canvas=canvas,
            x0=outer_pad,
            y0=body_top_y,
            width=cal_w,
            height=(body_bottom_y - body_top_y + 1),
            calendar=state.calendar,
            calendar_error=state.calendar_error,
            refreshing=state.refreshing_calendar,
            config=config,
            now=now,
            scroll_offset=ui_state.cal_scroll,
            demo=ui_state.demo,
            box=box,
            calendar_view=ui_state.calendar_view or config.calendar.view,
        )

    # --- 5. Body Right: 5-Day Forecast -> Next Hours -> Conditions ---
    if config.weather.enabled and split_x < w - 4 and body_bottom_y >= body_top_y:
        wx_x0 = split_x + 3 if minimal else split_x + 2
        wx_w = max(0, (w - outer_pad) - wx_x0)
        _render_weather_pane(
            canvas=canvas,
            x0=wx_x0,
            y0=body_top_y,
            width=wx_w,
            height=(body_bottom_y - body_top_y + 1),
            weather=state.weather,
            weather_error=state.weather_error,
            refreshing=state.refreshing_weather,
            config=config,
            box=box,
        )

    # --- 6. Status Bar ---
    if show_status:
        _render_status_bar(
            canvas=canvas,
            y=status_y,
            x0=outer_pad,
            width=max(0, w - outer_pad * 2),
            state=state,
            config=config,
            now=now,
            ui_state=ui_state,
            box=box,
        )

    # --- 7. Help Modal Overlay ---
    if ui_state.show_help:
        _render_help_overlay(canvas, config, state, ui_state, box)


def _render_header_clock_and_date(
    canvas: Canvas,
    x0: int,
    y0: int,
    width: int,
    height: int,
    compact: bool,
    clock_style: str,
    config: AppConfig,
    now: datetime,
    calendar: CalendarSnapshot | None,
    box: BoxChars,
) -> None:
    ascii_only = config.display.ascii_only
    if config.display.clock_24h:
        time_str = now.strftime("%H:%M:%S" if config.display.show_seconds else "%H:%M")
        ampm = ""
    else:
        hour_12 = now.hour % 12 or 12
        sec_part = f":{now.second:02d}" if config.display.show_seconds else ""
        time_str = f"{hour_12:02d}:{now.minute:02d}{sec_part}"
        ampm = "AM" if now.hour < 12 else "PM"

    use_compact = compact
    clock_lines = render_big_clock(time_str, compact=use_compact, ascii_only=ascii_only, style=clock_style)
    clock_w = max(len(line) for line in clock_lines) + (3 if ampm else 0)
    if not use_compact and (clock_w + 22 > width):
        use_compact = True
        clock_lines = render_big_clock(time_str, compact=True, ascii_only=ascii_only, style=clock_style)
        clock_w = max(len(line) for line in clock_lines) + (3 if ampm else 0)

    clock_y = y0 + max(0, (height - len(clock_lines)) // 2)
    for idx, line in enumerate(clock_lines):
        canvas.put(clock_y + idx, x0, line[:width], "clock")
    if ampm and (clock_w <= width):
        ampm_x = x0 + max(len(line) for line in clock_lines) + 1
        canvas.put(clock_y + len(clock_lines) - 1, ampm_x, ampm, "dim")

    info_x = x0 + clock_w + 3
    info_w = width - (clock_w + 3)
    if info_w < 14:
        return

    date_str = _safe_strftime(now, config.display.date_format)
    if len(date_str) > info_w:
        date_str = _safe_strftime(now, "%a, %b %-d, %Y")
    canvas.put(y0, info_x, _truncate_ascii_safe(date_str, info_w, ascii_only), "bold")

    next_y = y0 + 2 if height >= 4 else y0 + 1
    sep = " - " if ascii_only else " · "

    if calendar and calendar.events:
        up_next = _find_up_next(calendar.events, now)
        if up_next is not None:
            tag, ev = up_next
            if tag == "NOW":
                end_str = _format_time_short(ev.end, config.display.clock_24h)
                rem_str = f"{_format_duration_short(ev.end - now)} left"
                if height >= 5 and info_w >= 24:
                    # Rail-anchored 3-row NOW block with live progress bar
                    for ry in range(next_y, min(y0 + height, next_y + 3)):
                        canvas.put(ry, info_x, box.rail_bold, "now_rail")
                    canvas.put(next_y, info_x + 2, "NOW", "now_badge")
                    canvas.put(
                        next_y,
                        info_x + 7,
                        _truncate_ascii_safe(ev.summary, info_w - 7, ascii_only),
                        "bold",
                    )
                    # Elapsed progress bar (10 cols)
                    total_s = max(1.0, (ev.end - ev.start).total_seconds())
                    frac = max(0.0, min(1.0, (now - ev.start).total_seconds() / total_s))
                    bar_w = 10
                    filled = max(1, min(bar_w, int(round(frac * bar_w))))
                    if filled > 0:
                        canvas.put(next_y + 1, info_x + 2, box.bar_full * filled, "accent")
                    if bar_w - filled > 0:
                        canvas.put(next_y + 1, info_x + 2 + filled, box.bar_empty * (bar_w - filled), "border")
                    canvas.put(
                        next_y + 1,
                        info_x + 2 + bar_w + 2,
                        _truncate_ascii_safe(rem_str, info_w - bar_w - 4, ascii_only),
                        "normal",
                    )
                    sub = f"Until {end_str}" + (f"{sep}{ev.location}" if ev.location else "")
                    canvas.put(next_y + 2, info_x + 2, _truncate_ascii_safe(sub, info_w - 2, ascii_only), "dim")
                else:
                    canvas.put(next_y, info_x, box.rail_bold, "now_rail")
                    canvas.put(next_y, info_x + 2, "NOW", "now_badge")
                    detail = f" {ev.summary} ({rem_str})"
                    canvas.put(
                        next_y,
                        info_x + 5,
                        _truncate_ascii_safe(detail, info_w - 5, ascii_only),
                        "bold",
                    )
            elif tag == "TODAY":
                canvas.put(next_y, info_x, box.allday_mark, "accent")
                canvas.put(
                    next_y,
                    info_x + 2,
                    _truncate_ascii_safe(ev.summary, info_w - 2, ascii_only),
                    "normal",
                )
            else:
                cd = _format_countdown(ev.start - now)
                t_str = _format_time_short(ev.start, config.display.clock_24h)
                if height >= 5:
                    canvas.put(next_y, info_x, box.rail_thin, "today_rail")
                    canvas.put(next_y + 1, info_x, box.rail_thin, "today_rail")
                    canvas.put(next_y, info_x + 2, "Next", "accent")
                    detail = f"  {ev.summary} ({cd})"
                    canvas.put(
                        next_y,
                        info_x + 6,
                        _truncate_ascii_safe(detail, info_w - 6, ascii_only),
                        "normal",
                    )
                    sub = f"Starts {t_str}" + (f"{sep}{ev.location}" if ev.location else "")
                    canvas.put(next_y + 1, info_x + 2, _truncate_ascii_safe(sub, info_w - 2, ascii_only), "dim")
                else:
                    lbl = f"{box.now_mark} Next"
                    canvas.put(next_y, info_x, lbl, "accent")
                    detail = f" {ev.summary} ({cd})"
                    canvas.put(
                        next_y,
                        info_x + len(lbl),
                        _truncate_ascii_safe(detail, info_w - len(lbl), ascii_only),
                        "normal",
                    )
    elif height >= 4:
        canvas.put(next_y, info_x, _truncate_ascii_safe("No upcoming events", info_w, ascii_only), "dim")


def _render_header_weather(
    canvas: Canvas,
    x0: int,
    y0: int,
    width: int,
    height: int,
    weather: WeatherSnapshot | None,
    weather_error: str | None,
    refreshing: bool,
    box: BoxChars,
    ascii_only: bool,
) -> None:
    if width < 14:
        return
    if weather is None:
        msg = "Fetching weather..." if refreshing else (weather_error or "Weather unavailable")
        canvas.put(y0, x0, "WEATHER", "title")
        canvas.put(y0 + 1, x0, _truncate_ascii_safe(msg, width, ascii_only), "dim")
        return

    cur = weather.current
    deg_unit = "F" if cur.temp_unit.endswith("F") else "C"
    ds = box.deg if not ascii_only else ""
    cond = describe_wmo(cur.weather_code)

    # Full Hero Weather layout (multi-color ASCII icon + 3-row sleek temp + compact Hi/Lo/Feels/Rain)
    if height >= 5 and width >= 34:
        loc_max = max(6, width - len(cond) - 2)
        canvas.put(y0, x0, _truncate_ascii_safe(weather.location_name, loc_max, ascii_only), "title")
        canvas.put(y0, x0 + width - len(cond), _truncate_ascii_safe(cond, width - loc_max - 1, ascii_only), "bold")

        # Multi-color 4-row ASCII icon on rows y0+1 .. y0+4
        icon_kind = wmo_icon_kind(cur.weather_code, cur.is_day)
        icon_rows = get_colored_weather_icon(icon_kind)
        for r_idx, segments in enumerate(icon_rows):
            if y0 + 1 + r_idx >= y0 + height:
                break
            cx = x0
            for seg_text, seg_style in segments:
                canvas.put(y0 + 1 + r_idx, cx, seg_text, seg_style)
                cx += len(seg_text)

        # Sleek 3-row hero temp beside the icon
        temp_x = x0 + 13
        temp_lines = render_medium_temp(round(cur.temperature), ascii_only=ascii_only)
        temp_w = max(len(l) for l in temp_lines)
        for i, line in enumerate(temp_lines):
            canvas.put(y0 + 1 + i, temp_x, line, "hero_temp")
        unit_x = temp_x + temp_w
        if unit_x < x0 + width:
            canvas.put(y0 + 3, unit_x, deg_unit, "dim")

        # Compact stacked stats right of hero temp
        meta_x = unit_x + 3
        meta_w = (x0 + width) - meta_x
        if meta_w >= 8:
            if weather.daily:
                d0 = weather.daily[0]
                hilo = f"H {round(d0.temp_max)}{ds}  L {round(d0.temp_min)}{ds}"
                canvas.put(y0 + 1, meta_x, _truncate_ascii_safe(hilo, meta_w, ascii_only), "normal")
            feels = f"Feels {round(cur.apparent_temperature)}{ds}"
            canvas.put(y0 + 2, meta_x, _truncate_ascii_safe(feels, meta_w, ascii_only), "dim")
            if weather.stale:
                canvas.put(y0 + 3, meta_x, _truncate_ascii_safe("Offline cache", meta_w, ascii_only), "warn")
            elif weather.daily:
                rain_pct = weather.daily[0].precip_probability
                canvas.put(
                    y0 + 3,
                    meta_x,
                    _truncate_ascii_safe(f"Rain {rain_pct}%", meta_w, ascii_only),
                    "accent" if rain_pct >= 50 else "dim",
                )
        return

    # Compact header fallback for narrow/short terminals (e.g. 80x24)
    temp_str = f"{round(cur.temperature)}{ds}{deg_unit}"
    loc_max = max(4, width - len(temp_str) - 1)
    canvas.put(y0, x0, _truncate_ascii_safe(weather.location_name, loc_max, ascii_only), "title")
    canvas.put(y0, x0 + width - len(temp_str), temp_str, "temp")

    feels = f"Feels {round(cur.apparent_temperature)}{ds}"
    if len(cond) + len(feels) + 2 <= width:
        canvas.put(y0 + 1, x0, cond, "bold")
        canvas.put(y0 + 1, x0 + width - len(feels), feels, "dim")
    else:
        canvas.put(y0 + 1, x0, _truncate_ascii_safe(cond, width, ascii_only), "bold")

    if height >= 3:
        hi_lo = ""
        if weather.daily:
            d0 = weather.daily[0]
            hi_lo = f"H {round(d0.temp_max)}{ds} L {round(d0.temp_min)}{ds}"
        wind = f"Wind {round(cur.wind_speed)} {cur.wind_unit}"
        if hi_lo and len(hi_lo) + len(wind) + 2 <= width:
            canvas.put(y0 + 2, x0, hi_lo, "normal")
            canvas.put(y0 + 2, x0 + width - len(wind), wind, "dim")
        else:
            canvas.put(y0 + 2, x0, _truncate_ascii_safe(hi_lo or wind, width, ascii_only), "normal")


def _render_calendar_pane(
    canvas: Canvas,
    x0: int,
    y0: int,
    width: int,
    height: int,
    calendar: CalendarSnapshot | None,
    calendar_error: str | None,
    refreshing: bool,
    config: AppConfig,
    now: datetime,
    scroll_offset: int,
    demo: bool,
    box: BoxChars,
    calendar_view: str = "agenda",
) -> None:
    ascii_only = config.display.ascii_only
    header = "CALENDAR" if calendar_view == "grid" else "UPCOMING CALENDAR"
    canvas.put(y0, x0, header, "title")

    # Dot-prefixed calendar legend on the right
    if calendar and calendar.feed_names:
        cur_right = x0 + width
        for name, color in reversed(calendar.feed_names):
            chip_len = len(name) + 2
            if cur_right - chip_len - 2 > x0 + len(header) + 2:
                cur_right -= chip_len
                canvas.put(y0, cur_right, box.bullet, f"cal_{color}")
                canvas.put(y0, cur_right + 2, name, "dim")
                cur_right -= 2

    content_y = y0 + 2
    avail_rows = height - 2
    if avail_rows <= 0:
        return

    if calendar is None:
        msg = "Loading calendar feeds..." if refreshing else (calendar_error or "Waiting for calendar...")
        canvas.put(content_y, x0, _truncate_ascii_safe(msg, width, ascii_only), "dim")
        return

    if not config.calendar.feeds and not demo:
        hints = [
            "No iCalendar feeds configured yet.",
            "",
            "Add one or more [[calendar.feeds]] entries to config.toml:",
            '  name = "Personal"',
            '  url  = "https://calendar.google.com/calendar/ical/.../basic.ics"',
            '  color = "cyan"',
            "",
            "Tip: run `python3 -m pidash --demo` to preview with sample events.",
        ]
        for idx, line in enumerate(hints[:avail_rows]):
            style = "accent" if idx == 0 else "dim"
            canvas.put(content_y + idx, x0, _truncate_ascii_safe(line, width, ascii_only), style)
        return

    if calendar_view == "grid" and width >= 56 and avail_rows >= 8:
        _render_calendar_grid_curses(
            canvas=canvas,
            x0=x0,
            y0=content_y,
            width=width,
            height=avail_rows,
            calendar=calendar,
            config=config,
            now=now,
            box=box,
        )
        return

    grouped = _group_events_by_day(calendar.events, now.date(), config.calendar.days_ahead)
    if not grouped:
        canvas.put(
            content_y,
            x0,
            _truncate_ascii_safe(f"No events in the next {config.calendar.days_ahead} days.", width, ascii_only),
            "dim",
        )
        return

    # Identify first upcoming timed event today for subtle inline countdown cue
    today = now.date()
    first_upcoming_today_uid: str | None = None
    for day_date, day_events in grouped:
        if day_date == today:
            for ev in day_events:
                if not ev.all_day and ev.start > now:
                    first_upcoming_today_uid = ev.uid
                    break
            break

    rows: list[tuple[str, object]] = []
    for group_idx, (day_date, day_events) in enumerate(grouped):
        if group_idx > 0:
            rows.append(("blank", None))
        rows.append(("day", (day_date, _day_heading(day_date, today, ascii_only))))
        for ev in day_events:
            rows.append(("event", (day_date, ev)))

    max_scroll = max(0, len(rows) - avail_rows)
    start_idx = max(0, min(scroll_offset, max_scroll))
    visible = rows[start_idx : start_idx + avail_rows]

    multi_feed = len(calendar.feed_names) > 1
    time_col_w = 13 if config.display.clock_24h else 15
    loc_sep = " - " if ascii_only else " · "

    for row_i, (kind, payload) in enumerate(visible):
        ry = content_y + row_i
        if kind == "blank":
            continue
        if kind == "day":
            day_date, heading = payload  # type: ignore[misc]
            style = "accent" if day_date == today else "bold"
            _draw_section_rule(canvas, ry, x0, width, heading, style, box, ascii_only)
            continue

        day_date, ev = payload  # type: ignore[misc]
        is_today = day_date == today
        cal_style = f"cal_{ev.color}"
        allday_style = f"allday_{ev.color}"
        tag_str = ev.calendar_name if (multi_feed and width >= 54) else ""

        # Flush all-day banner right under the day header (no repeated "All Day" column noise)
        if ev.all_day:
            canvas.put(ry, x0 + 1, box.allday_mark, allday_style)
            sum_x = x0 + 3
            sum_max = width - 3 - (len(tag_str) + 2 if tag_str else 0)
            if sum_max > 2:
                canvas.put(ry, sum_x, _truncate_ascii_safe(ev.summary, sum_max, ascii_only), allday_style)
            if tag_str:
                canvas.put(ry, x0 + width - len(tag_str), tag_str, allday_style)
            continue

        is_now = ev.start <= now < ev.end
        is_past = is_today and (ev.end <= now)

        # Left marker: continuous TODAY vertical rail vs future-day colored dot
        if is_today:
            if is_now:
                canvas.put(ry, x0 + 1, box.rail_bold, "now_rail")
            elif is_past:
                canvas.put(ry, x0 + 1, box.rail_thin, "past")
            else:
                canvas.put(ry, x0 + 1, box.rail_thin, "today_rail")
        else:
            canvas.put(ry, x0 + 1, box.bullet, cal_style)

        # Time range column
        s_t = _format_time_short(ev.start, config.display.clock_24h)
        e_t = _format_time_short(ev.end, config.display.clock_24h)
        sep = "-" if ascii_only else "–"
        time_label = f"{s_t}{sep}{e_t}".ljust(time_col_w)
        if is_now:
            time_style = "bold"
        elif is_past:
            time_style = "past"
        elif is_today:
            time_style = "normal"
        else:
            time_style = "dim"

        tx = x0 + 3
        canvas.put(ry, tx, time_label[: max(0, width - 3)], time_style)

        # Summary + optional location + optional quiet countdown hint for next today event
        summary_x = tx + time_col_w + 1
        summary_max = width - (summary_x - x0) - (len(tag_str) + 2 if tag_str else 0)
        if summary_max > 3:
            text = ev.summary
            if ev.location and summary_max - len(text) >= 12:
                text = f"{text}{loc_sep}{ev.location}"
            sum_style = "bold" if is_now else ("past" if is_past else "normal")
            clipped = _truncate_ascii_safe(text, summary_max, ascii_only)
            canvas.put(ry, summary_x, clipped, sum_style)

            if ev.uid == first_upcoming_today_uid and not is_past and not is_now:
                hint = _format_countdown(ev.start - now)
                if len(clipped) + 2 + len(hint) <= summary_max:
                    canvas.put(ry, summary_x + len(clipped) + 2, hint, "dim")

        if tag_str:
            canvas.put(ry, x0 + width - len(tag_str), tag_str, "past" if is_past else cal_style)

    if max_scroll > 0:
        ind = f"{start_idx + 1}–{min(len(rows), start_idx + avail_rows)}/{len(rows)}"
        if x0 + width - len(ind) > x0 + len(header) + 1:
            canvas.put(y0 + 1, x0 + width - len(ind), ind, "dim")


def _render_weather_pane(
    canvas: Canvas,
    x0: int,
    y0: int,
    width: int,
    height: int,
    weather: WeatherSnapshot | None,
    weather_error: str | None,
    refreshing: bool,
    config: AppConfig,
    box: BoxChars,
) -> None:
    ascii_only = config.display.ascii_only
    if width < 18 or height < 4:
        return

    if weather is None:
        _draw_section_rule(canvas, y0, x0, width, "5-DAY FORECAST", "title", box, ascii_only)
        msg = "Updating..." if refreshing else (weather_error or "No weather data")
        canvas.put(y0 + 2, x0, _truncate_ascii_safe(msg, width, ascii_only), "dim")
        return

    ds = box.deg if not ascii_only else ""
    cur_y = y0

    # --- 1. 5-Day Forecast (Structured Scan: week at a glance first!) ---
    fc_title = f"{len(weather.daily)}-DAY FORECAST" if len(weather.daily) > 1 else "FORECAST"
    _draw_section_rule(canvas, cur_y, x0, width, fc_title, "title", box, ascii_only)
    cur_y += 2

    show_bar = width >= 35
    bar_w = 6 if width >= 39 else 5

    for idx, day_fc in enumerate(weather.daily):
        if cur_y >= y0 + height:
            break
        day_label = "Today" if idx == 0 else _safe_strftime(datetime.combine(day_fc.day, datetime.min.time()), "%a %-d")
        day_col = day_label.ljust(6)[:6]
        hi_tok = f"{round(day_fc.temp_max)}{ds}"
        lo_tok = f"{round(day_fc.temp_min)}{ds}"
        hi_lo = f"{hi_tok:>4}/{lo_tok:<4}"
        rain_str = f"{day_fc.precip_probability:>3}%"

        right_w = len(hi_lo) + 1 + len(rain_str) + (1 + bar_w if show_bar else 0)
        cond_w = max(0, width - len(day_col) - right_w - 2)
        cond_txt = _truncate_ascii_safe(describe_wmo(day_fc.weather_code), cond_w, ascii_only).ljust(cond_w)

        canvas.put(cur_y, x0, day_col, "bold" if idx == 0 else "normal")
        if cond_w > 0:
            canvas.put(cur_y, x0 + 7, cond_txt, "dim")

        rx = x0 + width - right_w
        canvas.put(cur_y, rx, hi_lo, "temp" if idx == 0 else "normal")
        high_rain = day_fc.precip_probability >= 50
        canvas.put(cur_y, rx + len(hi_lo) + 1, rain_str, "accent" if high_rain else "dim")

        if show_bar:
            filled = int(round((max(0, min(100, day_fc.precip_probability)) / 100.0) * bar_w))
            bar_x = rx + len(hi_lo) + 1 + len(rain_str) + 1
            if filled > 0:
                canvas.put(cur_y, bar_x, box.bar_full * filled, "accent" if high_rain else "dim")
            if bar_w - filled > 0:
                canvas.put(cur_y, bar_x + filled, box.bar_empty * (bar_w - filled), "day_rule")
        cur_y += 1

    # --- 2. Next Hours strip ---
    remaining = (y0 + height) - cur_y
    if weather.hourly and remaining >= 6:
        cur_y += 2 if remaining >= 8 else 1
        _draw_section_rule(canvas, cur_y, x0, width, "NEXT HOURS", "title", box, ascii_only)
        cur_y += 2
        slot_w = 7
        max_slots = max(1, min(6, width // slot_w))
        step = 3 if len(weather.hourly) >= max_slots * 3 else 1
        slots = [weather.hourly[i] for i in range(0, len(weather.hourly), step)][:max_slots]

        for s_idx, hf in enumerate(slots):
            sx = x0 + s_idx * slot_w
            hr_lbl = hf.time.strftime("%H:%M") if config.display.clock_24h else f"{hf.time.hour % 12 or 12}{'a' if hf.time.hour < 12 else 'p'}"
            t_lbl = f"{round(hf.temperature)}{ds}"
            p_lbl = f"{hf.precip_probability}%"
            canvas.put(cur_y, sx, hr_lbl.ljust(slot_w)[:slot_w], "dim")
            if cur_y + 1 < y0 + height:
                canvas.put(cur_y + 1, sx, t_lbl.ljust(slot_w)[:slot_w], "bold" if s_idx == 0 else "normal")
            if cur_y + 2 < y0 + height:
                canvas.put(
                    cur_y + 2,
                    sx,
                    p_lbl.ljust(slot_w)[:slot_w],
                    "accent" if hf.precip_probability >= 50 else "dim",
                )
        cur_y += 3

    # --- 3. Conditions footer (Wind / Humidity / Sunrise / Sunset — zero header duplication) ---
    remaining = (y0 + height) - cur_y
    if remaining >= 5 and width >= 26:
        cur_y += 2 if remaining >= 6 else 1
        _draw_section_rule(canvas, cur_y, x0, width, "CONDITIONS", "dim", box, ascii_only)
        cur_y += 2
        cur = weather.current
        mid_x = x0 + (width // 2)
        val_off = 10

        if cur_y < y0 + height:
            canvas.put(cur_y, x0, "Wind", "dim")
            canvas.put(cur_y, x0 + val_off, f"{round(cur.wind_speed)} {cur.wind_unit}", "normal")
            if mid_x + val_off + 4 <= x0 + width:
                canvas.put(cur_y, mid_x, "Humidity", "dim")
                canvas.put(cur_y, mid_x + val_off, f"{cur.humidity}%", "normal")
        if cur_y + 1 < y0 + height and weather.daily and (weather.daily[0].sunrise or weather.daily[0].sunset):
            sr = weather.daily[0].sunrise or "--:--"
            ss = weather.daily[0].sunset or "--:--"
            canvas.put(cur_y + 1, x0, "Sunrise", "dim")
            canvas.put(cur_y + 1, x0 + val_off, sr, "normal")
            if mid_x + val_off + 5 <= x0 + width:
                canvas.put(cur_y + 1, mid_x, "Sunset", "dim")
                canvas.put(cur_y + 1, mid_x + val_off, ss, "normal")


def _render_status_bar(
    canvas: Canvas,
    y: int,
    x0: int,
    width: int,
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    ui_state: UIRuntimeState,
    box: BoxChars,
) -> None:
    ascii_only = config.display.ascii_only
    if ui_state.demo:
        status_word = "Demo"
        status_style = "accent"
    elif state.refreshing_weather or state.refreshing_calendar:
        status_word = "Syncing..."
        status_style = "accent"
    elif (state.weather and state.weather.stale) or (state.calendar and state.calendar.stale) or state.weather_error or state.calendar_error:
        status_word = "Offline"
        status_style = "warn"
    else:
        status_word = "Online"
        status_style = "cal_green"

    wx_age = _format_age(state.weather.fetched_at if state.weather else None, now)
    cal_age = _format_age(state.calendar.fetched_at if state.calendar else None, now)

    sep = " | " if ascii_only else " · "
    left_prefix = f"{box.bullet} {status_word}"
    if (ui_state.layout or config.display.layout) == "bedroom":
        left_meta = f"{sep}Wx {wx_age}"
    else:
        left_meta = f"{sep}Wx {wx_age}{sep}Cal {cal_age}"
    if ui_state.dim_override or is_in_dim_window(now, config.display.dim_start_hour, config.display.dim_end_hour):
        left_meta += f"{sep}Dim"

    keys = "r Refresh  t Theme  l Layout  v View  d Dim  ? Help"
    if not config.display.kiosk_mode:
        keys += "  q Quit"

    show_keys = width >= len(keys) + len(left_prefix) + 4
    canvas.put(y, x0, left_prefix, status_style)
    meta_max = max(0, width - len(left_prefix) - (len(keys) + 2 if show_keys else 0))
    if meta_max > 6:
        canvas.put(y, x0 + len(left_prefix), _truncate_ascii_safe(left_meta, meta_max, ascii_only), "status")
    if show_keys:
        canvas.put(y, x0 + width - len(keys), keys, "status")


def _render_help_overlay(
    canvas: Canvas,
    config: AppConfig,
    state: DashboardState,
    ui_state: UIRuntimeState,
    box: BoxChars,
) -> None:
    lines = [
        "pidash — Keyboard Controls",
        "",
        "  r          Refresh weather & calendars now",
        "  t          Cycle theme (default / amber / phosphor / crimson / mono)",
        "  l          Toggle layout (dashboard / bedroom)",
        "  v          Toggle calendar view (agenda / grid)",
        "  c          Cycle clock style (sleek / block / compact)",
        "  b          Cycle border style (minimal / rounded / box)",
        "  d          Toggle night-dim mode",
        "  s          Toggle bottom status bar",
        "  Up/Down    Scroll calendar events (j / k)",
        "  Home / 0   Reset calendar scroll to top",
        "  ? / h      Close this help window",
        "  q          Quit" + (" (disabled in --kiosk)" if config.display.kiosk_mode else ""),
        "",
        f"  Config: {ui_state.config_path or 'built-in defaults'}",
        f"  Style : layout={ui_state.layout}, cal={ui_state.calendar_view}, theme={ui_state.theme}",
    ]
    if state.weather_error:
        lines.append(f"  Wx err: {state.weather_error}")
    if state.calendar_error:
        lines.append(f"  Cal err:{state.calendar_error}")

    box_w = min(canvas.width - 4, max(len(l) for l in lines) + 4)
    box_h = min(canvas.height - 2, len(lines) + 2)
    y0 = max(1, (canvas.height - box_h) // 2)
    x0 = max(2, (canvas.width - box_w) // 2)

    canvas.put(y0, x0, box.tl + (box.h * (box_w - 2)) + box.tr, "accent")
    for idx in range(box_h - 2):
        text = lines[idx] if idx < len(lines) else ""
        inner = (" " + text).ljust(box_w - 2)[: box_w - 2]
        canvas.put(y0 + 1 + idx, x0, box.v, "accent")
        canvas.put(y0 + 1 + idx, x0 + 1, inner, "title" if idx == 0 else "normal")
        canvas.put(y0 + 1 + idx, x0 + box_w - 1, box.v, "accent")
    canvas.put(y0 + box_h - 1, x0, box.bl + (box.h * (box_w - 2)) + box.br, "accent")


def _render_calendar_grid_curses(
    canvas: Canvas,
    x0: int,
    y0: int,
    width: int,
    height: int,
    calendar: CalendarSnapshot,
    config: AppConfig,
    now: datetime,
    box: BoxChars,
) -> None:
    """Render a compact 7-column weekly block grid in curses mode."""
    ascii_only = config.display.ascii_only
    today = now.date()
    day_names = (
        ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
        if config.calendar.week_start == "sunday"
        else ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
    )
    col_w = width // 7
    grid_w = col_w * 7
    weeks = max(2, min(config.calendar.grid_weeks, max(2, (height - 2) // 4)))
    row_h = max(3, (height - 1) // weeks)

    # Weekday header bar
    for c_idx, name in enumerate(day_names):
        cx = x0 + c_idx * col_w
        canvas.put(y0, cx + max(0, (col_w - len(name)) // 2), name, "dim")

    grid = build_calendar_grid(calendar.events, today, weeks=weeks, week_start=config.calendar.week_start)
    for w_idx, week_row in enumerate(grid):
        ry = y0 + 1 + w_idx * row_h
        if ry >= y0 + height:
            break
        canvas.put(ry, x0, box.h * grid_w, "day_rule")
        for c_idx, (cell_date, cell_events) in enumerate(week_row):
            cx = x0 + c_idx * col_w
            inner_w = max(2, col_w - 2)
            if c_idx > 0:
                for sub_y in range(ry + 1, min(y0 + height, ry + row_h)):
                    canvas.put(sub_y, cx, box.v, "day_rule")
            if ry + 1 >= y0 + height:
                continue
            is_today = cell_date == today
            is_past = cell_date < today
            if cell_date.day == 1 or (w_idx == 0 and c_idx == 0):
                day_lbl = _safe_strftime(datetime.combine(cell_date, datetime.min.time()), "%b %-d")
            else:
                day_lbl = str(cell_date.day)
            if is_today:
                day_lbl = f"*{day_lbl}*" if ascii_only else f"▸{day_lbl}"
            day_style = "accent" if is_today else ("past" if is_past else "bold")
            canvas.put(ry + 1, cx + 1, _truncate_ascii_safe(day_lbl, inner_w, ascii_only), day_style)

            max_ev_lines = max(0, min(y0 + height, ry + row_h) - (ry + 2))
            if max_ev_lines <= 0:
                continue
            show_overflow = len(cell_events) > max_ev_lines
            display_count = (max_ev_lines - 1) if show_overflow else len(cell_events)
            for e_idx in range(display_count):
                ev = cell_events[e_idx]
                ev_y = ry + 2 + e_idx
                ev_style = "past" if is_past else (f"allday_{ev.color}" if ev.all_day else f"cal_{ev.color}")
                prefix = box.allday_mark if ev.all_day else box.bullet
                canvas.put(ev_y, cx + 1, prefix, ev_style)
                canvas.put(
                    ev_y,
                    cx + 2,
                    _truncate_ascii_safe(ev.summary, max(1, inner_w - 1), ascii_only),
                    "past" if is_past else ("bold" if is_today else "normal"),
                )
            if show_overflow:
                rem = len(cell_events) - display_count
                canvas.put(ry + 2 + display_count, cx + 1, _truncate_ascii_safe(f"+{rem} more", inner_w, ascii_only), "dim")


class DashboardRunner:
    """Interactive curses event loop with clean SIGTERM/SIGINT shutdown."""

    def __init__(
        self,
        config: AppConfig,
        tz: tzinfo,
        demo: bool = False,
        config_path: Path | None = None,
    ) -> None:
        self._config = config
        self._tz = tz
        self._store = DashboardStore(config=config, tz=tz, demo=demo)
        self._ui_state = UIRuntimeState(
            theme=config.display.theme,
            layout=config.display.layout,
            calendar_view=config.calendar.view,
            ambient=config.display.ambient,
            clock_style=config.display.clock_style,
            border_style=config.display.border_style,
            show_status_bar=config.display.show_status_bar,
            demo=demo,
            config_path=config_path,
        )
        self._should_exit = False

    def run(self) -> None:
        if not HAS_CURSES:
            raise RuntimeError(
                "curses renderer is not available on this platform. "
                "Use '--renderer window' (requires Pillow) or install windows-curses."
            )
        prev_sigterm = signal.getsignal(signal.SIGTERM)
        prev_sigint = signal.getsignal(signal.SIGINT)

        def _request_stop(_signum: int, _frame: object) -> None:
            self._should_exit = True

        signal.signal(signal.SIGTERM, _request_stop)
        signal.signal(signal.SIGINT, _request_stop)

        self._store.start()
        try:
            curses.wrapper(self._curses_main)
        finally:
            self._store.stop()
            signal.signal(signal.SIGTERM, prev_sigterm)
            signal.signal(signal.SIGINT, prev_sigint)

    def _curses_main(self, stdscr: curses.window) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.nodelay(False)
        timeout_ms = max(250, min(1000, int(self._config.display.refresh_ui_seconds * 1000)))
        stdscr.timeout(timeout_ms)
        stdscr.keypad(True)

        while not self._should_exit:
            now = datetime.now(self._tz)
            state = self._store.snapshot()
            dimmed = (
                self._ui_state.dim_override
                if self._ui_state.dim_override is not None
                else is_in_dim_window(now, self._config.display.dim_start_hour, self._config.display.dim_end_hour)
            )

            stdscr.erase()
            canvas = CursesCanvas(stdscr, theme=self._ui_state.theme, dimmed=dimmed)
            render_dashboard(canvas, state, self._config, now, self._ui_state)
            stdscr.refresh()

            try:
                key = stdscr.getch()
            except KeyboardInterrupt:
                break
            except curses.error:
                time.sleep(0.2)
                continue

            if key == -1:
                continue
            self._handle_key(key)

    def _handle_key(self, key: int) -> None:
        if key in (ord("q"), ord("Q")):
            if not self._config.display.kiosk_mode:
                self._should_exit = True
        elif key in (ord("?"), ord("h"), ord("H")):
            self._ui_state.show_help = not self._ui_state.show_help
        elif key == 27:
            self._ui_state.show_help = False
        elif key in (ord("r"), ord("R")):
            self._store.trigger_refresh()
        elif key in (ord("t"), ord("T")):
            idx = VALID_THEMES.index(self._ui_state.theme) if self._ui_state.theme in VALID_THEMES else 0
            self._ui_state.theme = VALID_THEMES[(idx + 1) % len(VALID_THEMES)]
        elif key in (ord("l"), ord("L")):
            idx = VALID_LAYOUTS.index(self._ui_state.layout) if self._ui_state.layout in VALID_LAYOUTS else 0
            next_layout = VALID_LAYOUTS[(idx + 1) % len(VALID_LAYOUTS)]
            self._ui_state.layout = next_layout
            self._ui_state.show_status_bar = next_layout != "bedroom"
        elif key in (ord("v"), ord("V")):
            idx = VALID_CALENDAR_VIEWS.index(self._ui_state.calendar_view) if self._ui_state.calendar_view in VALID_CALENDAR_VIEWS else 0
            self._ui_state.calendar_view = VALID_CALENDAR_VIEWS[(idx + 1) % len(VALID_CALENDAR_VIEWS)]
        elif key in (ord("c"), ord("C")):
            idx = VALID_CLOCK_STYLES.index(self._ui_state.clock_style) if self._ui_state.clock_style in VALID_CLOCK_STYLES else 0
            self._ui_state.clock_style = VALID_CLOCK_STYLES[(idx + 1) % len(VALID_CLOCK_STYLES)]
        elif key in (ord("b"), ord("B")):
            idx = VALID_BORDER_STYLES.index(self._ui_state.border_style) if self._ui_state.border_style in VALID_BORDER_STYLES else 0
            self._ui_state.border_style = VALID_BORDER_STYLES[(idx + 1) % len(VALID_BORDER_STYLES)]
        elif key in (ord("d"), ord("D")):
            if self._ui_state.dim_override is None:
                self._ui_state.dim_override = True
            else:
                self._ui_state.dim_override = not self._ui_state.dim_override
        elif key in (ord("s"), ord("S")):
            self._ui_state.show_status_bar = not self._ui_state.show_status_bar
        elif key in (curses.KEY_DOWN, ord("j")):
            self._ui_state.cal_scroll += 1
        elif key in (curses.KEY_UP, ord("k")):
            self._ui_state.cal_scroll = max(0, self._ui_state.cal_scroll - 1)
        elif key in (curses.KEY_HOME, ord("0")):
            self._ui_state.cal_scroll = 0
        elif key == curses.KEY_RESIZE:
            pass

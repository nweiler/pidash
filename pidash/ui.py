"""Curses dashboard UI and headless text-buffer renderer for pidash."""

from __future__ import annotations

import curses
import signal
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Protocol

from .art import BoxChars, format_precip_bar, get_box_chars, get_weather_icon, render_big_clock
from .config import VALID_BORDER_STYLES, VALID_CLOCK_STYLES, VALID_THEMES, AppConfig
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
            self._attrs = {
                "normal": dim_flag,
                "bold": bold_flag | dim_flag,
                "dim": curses.A_DIM,
                "border": curses.A_DIM,
                "accent": bold_flag | dim_flag,
                "title": bold_flag | dim_flag,
                "clock": bold_flag | dim_flag,
                "temp": bold_flag | dim_flag,
                "now_badge": bold_flag | dim_flag,
                "warn": bold_flag | dim_flag,
                "error": curses.A_REVERSE,
                "status": curses.A_DIM,
                "cal_cyan": bold_flag | dim_flag,
                "cal_green": bold_flag | dim_flag,
                "cal_yellow": bold_flag | dim_flag,
                "cal_magenta": bold_flag | dim_flag,
                "cal_blue": bold_flag | dim_flag,
                "cal_red": bold_flag | dim_flag,
                "cal_white": bold_flag | dim_flag,
            }
            return

        bg = -1
        try:
            curses.use_default_colors()
        except curses.error:
            bg = curses.COLOR_BLACK

        # Pair allocations (safe within standard 8-color Linux TTY)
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
                "border": p_yellow | curses.A_DIM,
                "accent": p_yellow | bold_flag | dim_flag,
                "title": p_yellow | bold_flag | dim_flag,
                "clock": p_yellow | bold_flag | dim_flag,
                "temp": p_yellow | bold_flag | dim_flag,
                "now_badge": p_yellow | bold_flag | dim_flag,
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
            }
        elif self._theme == "phosphor":
            self._attrs = {
                "normal": p_green | dim_flag,
                "bold": p_green | bold_flag | dim_flag,
                "dim": p_green | curses.A_DIM,
                "border": p_green | curses.A_DIM,
                "accent": p_green | bold_flag | dim_flag,
                "title": p_green | bold_flag | dim_flag,
                "clock": p_green | bold_flag | dim_flag,
                "temp": p_green | bold_flag | dim_flag,
                "now_badge": p_green | bold_flag | dim_flag,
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
            }
        else:
            # Soft, eye-friendly dark wall-display palette
            self._attrs = {
                "normal": p_white | dim_flag,
                "bold": p_white | bold_flag | dim_flag,
                "dim": p_white | curses.A_DIM,
                "border": p_white | curses.A_DIM,
                "accent": p_cyan | bold_flag | dim_flag,
                "title": p_cyan | bold_flag | dim_flag,
                "clock": p_white | bold_flag | dim_flag,
                "temp": p_yellow | bold_flag | dim_flag,
                "now_badge": p_cyan | bold_flag | dim_flag,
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
        # Avoid writing to the bottom-right cell which raises curses.error on some terminals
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
    # Overnight wrap (e.g. 22 -> 6)
    return hr >= start_hour or hr < end_hour


def _safe_strftime(dt: datetime, fmt: str) -> str:
    try:
        return dt.strftime(fmt)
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


def _format_countdown(delta: timedelta) -> str:
    total_mins = max(1, int(delta.total_seconds() // 60))
    if total_mins < 60:
        return f"in {total_mins}m"
    hrs, mins = divmod(total_mins, 60)
    if hrs < 24:
        return f"in {hrs}h {mins}m" if mins else f"in {hrs}h"
    days = hrs // 24
    return f"in {days}d"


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


def _day_heading(d: date, today: date, ascii_only: bool) -> str:
    dash = "--" if ascii_only else "—"
    label = _safe_strftime(datetime.combine(d, datetime.min.time()), "%a, %b %-d")
    if d == today:
        return f"TODAY {dash} {label}"
    if d == today + timedelta(days=1):
        return f"TOMORROW {dash} {label}"
    return _safe_strftime(datetime.combine(d, datetime.min.time()), "%A, %b %-d").upper()


def render_dashboard(
    canvas: Canvas,
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    ui_state: UIRuntimeState,
) -> None:
    """Render the full landscape dashboard onto `canvas`."""
    h = canvas.height
    w = canvas.width
    ascii_only = config.display.ascii_only
    border_style = ui_state.border_style or config.display.border_style
    clock_style = ui_state.clock_style or config.display.clock_style
    box = get_box_chars(ascii_only, border_style=border_style)

    if h < 12 or w < 44:
        msg = f"pidash needs >= 44x12 (now {w}x{h})"
        canvas.put(h // 2, max(0, (w - len(msg)) // 2), msg, "warn")
        return

    minimal = border_style == "minimal"
    compact_header = (h < 23) or (w < 92) or (clock_style == "compact")
    header_rows = 3 if compact_header else 5

    # In minimal mode, add a clean 1-row top breathing margin when tall enough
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

    # Split point between Calendar (left) and Weather Forecast (right)
    if config.weather.enabled and config.calendar.enabled:
        split_x = max(36, min(w - 28, int(w * 0.62)))
    elif config.calendar.enabled:
        split_x = w - 1
    else:
        split_x = 0

    # --- 1. Draw subtle chrome (minimal floating hairlines vs rounded/sharp frame) ---
    if minimal:
        line_w = max(0, w - outer_pad * 2)
        canvas.put(header_div_y, outer_pad, box.h * line_w, "border")
        if 0 < split_x < w - outer_pad:
            # Floating vertical hairline separating Calendar and Forecast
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

    # --- 2. Header Left: Clock + Date + Up Next ---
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

    # --- 3. Header Right: Current Weather Summary ---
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

    # --- 4. Body Left: Calendar ---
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
        )

    # --- 5. Body Right: Weather Icon, Hourly Strip & 5-Day Forecast ---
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
        ampm = "am" if now.hour < 12 else "pm"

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
        canvas.put(clock_y + len(clock_lines) - 1, ampm_x, ampm.upper(), "dim")

    # Date & Up Next column to the right of the clock
    info_x = x0 + clock_w + 3
    info_w = width - (clock_w + 3)
    if info_w < 14:
        return

    date_str = _safe_strftime(now, config.display.date_format)
    if len(date_str) > info_w:
        date_str = _safe_strftime(now, "%a, %b %-d, %Y")
    canvas.put(y0, info_x, _truncate_ascii_safe(date_str, info_w, ascii_only), "bold")

    if height >= 4:
        next_y = y0 + 2
    else:
        next_y = y0 + 1

    # Up Next event banner (gentle accent marker instead of glaring inverted brick)
    if calendar and calendar.events:
        up_next = _find_up_next(calendar.events, now)
        if up_next is not None:
            tag, ev = up_next
            if tag == "NOW":
                end_str = _format_time_short(ev.end, config.display.clock_24h)
                badge = f"{box.now_mark} NOW"
                canvas.put(next_y, info_x, badge, "now_badge")
                detail = f"  {ev.summary}"
                canvas.put(next_y, info_x + len(badge), _truncate_ascii_safe(detail, info_w - len(badge), ascii_only), "bold")
                if height >= 5 and next_y + 1 < y0 + height:
                    sub = f"  Until {end_str}" + (f" · {ev.location}" if ev.location else "")
                    canvas.put(next_y + 1, info_x, _truncate_ascii_safe(sub, info_w, ascii_only), "dim")
            elif tag == "TODAY":
                canvas.put(next_y, info_x, "Today", "accent")
                canvas.put(
                    next_y,
                    info_x + 7,
                    _truncate_ascii_safe(ev.summary, info_w - 7, ascii_only),
                    "normal",
                )
            else:
                cd = _format_countdown(ev.start - now)
                t_str = _format_time_short(ev.start, config.display.clock_24h)
                label = f"{box.now_mark} Next"
                canvas.put(next_y, info_x, label, "accent")
                detail = f"  {ev.summary} ({cd})"
                canvas.put(next_y, info_x + len(label), _truncate_ascii_safe(detail, info_w - len(label), ascii_only), "normal")
                if height >= 5 and next_y + 1 < y0 + height:
                    sep = " - " if ascii_only else " · "
                    sub = f"  {t_str}" + (f"{sep}{ev.location}" if ev.location else "")
                    canvas.put(next_y + 1, info_x, _truncate_ascii_safe(sub, info_w, ascii_only), "dim")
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
    deg = "F" if cur.temp_unit.endswith("F") else "C"
    deg_str = f"{box.deg}{deg}" if not ascii_only else f" {deg}"
    temp_str = f"{round(cur.temperature)}{deg_str}"

    # Row 0: Location on left, current temp on right
    loc_label = weather.location_name
    loc_max = max(4, width - len(temp_str) - 1)
    canvas.put(y0, x0, _truncate_ascii_safe(loc_label, loc_max, ascii_only), "title")
    canvas.put(y0, x0 + width - len(temp_str), temp_str, "temp")

    # Row 1: Condition + Feels Like
    cond = describe_wmo(cur.weather_code)
    feels = f"Feels {round(cur.apparent_temperature)}{box.deg if not ascii_only else ''}"
    if len(cond) + len(feels) + 2 <= width:
        canvas.put(y0 + 1, x0, cond, "bold")
        canvas.put(y0 + 1, x0 + width - len(feels), feels, "dim")
    else:
        canvas.put(y0 + 1, x0, _truncate_ascii_safe(cond, width, ascii_only), "bold")

    # Row 2: Hi/Lo + Wind
    if height >= 3:
        hi_lo = ""
        if weather.daily:
            d0 = weather.daily[0]
            ds = box.deg if not ascii_only else ""
            hi_lo = f"H {round(d0.temp_max)}{ds}  L {round(d0.temp_min)}{ds}"
        wind = f"Wind {round(cur.wind_speed)} {cur.wind_unit}"
        if hi_lo and len(hi_lo) + len(wind) + 2 <= width:
            canvas.put(y0 + 2, x0, hi_lo, "normal")
            canvas.put(y0 + 2, x0 + width - len(wind), wind, "dim")
        else:
            canvas.put(y0 + 2, x0, _truncate_ascii_safe(hi_lo or wind, width, ascii_only), "normal")

    # Row 3: Humidity + Sunrise/Sunset
    if height >= 4:
        hum = f"Humidity {cur.humidity}%"
        sun = ""
        if weather.daily and weather.daily[0].sunrise and weather.daily[0].sunset:
            sun = f"Sun {weather.daily[0].sunrise}–{weather.daily[0].sunset}" if not ascii_only else f"Sun {weather.daily[0].sunrise}-{weather.daily[0].sunset}"
        if sun and len(hum) + len(sun) + 2 <= width:
            canvas.put(y0 + 3, x0, hum, "dim")
            canvas.put(y0 + 3, x0 + width - len(sun), sun, "dim")
        else:
            canvas.put(y0 + 3, x0, _truncate_ascii_safe(hum, width, ascii_only), "dim")

    # Row 4: Rain chance today or stale notice
    if height >= 5:
        if weather.stale:
            canvas.put(y0 + 4, x0, _truncate_ascii_safe("Cached weather (offline)", width, ascii_only), "warn")
        elif weather.daily:
            rain_pct = weather.daily[0].precip_probability
            canvas.put(
                y0 + 4,
                x0,
                _truncate_ascii_safe(f"Precip chance today: {rain_pct}%", width, ascii_only),
                "dim",
            )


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
) -> None:
    ascii_only = config.display.ascii_only
    header = "UPCOMING CALENDAR"
    canvas.put(y0, x0, header, "title")

    # Clean dot-prefixed calendar legend on the right (no heavy square brackets)
    if calendar and calendar.feed_names:
        cur_right = x0 + width
        for name, color in reversed(calendar.feed_names):
            chip_len = len(name) + 2  # "• Name"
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

    grouped = _group_events_by_day(calendar.events, now.date(), config.calendar.days_ahead)
    if not grouped:
        canvas.put(
            content_y,
            x0,
            _truncate_ascii_safe(f"No events in the next {config.calendar.days_ahead} days.", width, ascii_only),
            "dim",
        )
        return

    rows: list[tuple[str, object]] = []
    today = now.date()
    for group_idx, (day_date, day_events) in enumerate(grouped):
        if group_idx > 0:
            rows.append(("blank", None))
        rows.append(("day", (day_date, _day_heading(day_date, today, ascii_only))))
        for ev in day_events:
            rows.append(("event", ev))

    max_scroll = max(0, len(rows) - avail_rows)
    start_idx = max(0, min(scroll_offset, max_scroll))
    visible = rows[start_idx : start_idx + avail_rows]

    multi_feed = len(calendar.feed_names) > 1
    time_col_w = 13 if config.display.clock_24h else 15

    for row_i, (kind, payload) in enumerate(visible):
        ry = content_y + row_i
        if kind == "blank":
            continue
        if kind == "day":
            day_date, heading = payload  # type: ignore[misc]
            style = "accent" if day_date == today else "bold"
            canvas.put(ry, x0, _truncate_ascii_safe(heading, width, ascii_only), style)
            continue

        ev: CalendarEvent = payload  # type: ignore[assignment]
        is_now = (not ev.all_day) and (ev.start <= now < ev.end)
        cal_style = f"cal_{ev.color}"

        # Marker: subtle chevron for active event, soft dot otherwise
        canvas.put(ry, x0 + 1, box.now_mark if is_now else box.bullet, "now_badge" if is_now else cal_style)

        # Time column
        if ev.all_day:
            time_label = "All Day".ljust(time_col_w)
            time_style = "dim"
        else:
            s_t = _format_time_short(ev.start, config.display.clock_24h)
            e_t = _format_time_short(ev.end, config.display.clock_24h)
            sep = "-" if ascii_only else "–"
            time_label = f"{s_t}{sep}{e_t}".ljust(time_col_w)
            time_style = "bold" if is_now else "dim"

        tx = x0 + 3
        canvas.put(ry, tx, time_label[: max(0, width - 3)], time_style)

        # Subtle bracket-free right-aligned calendar label
        tag_str = ev.calendar_name if (multi_feed and width >= 54) else ""
        summary_x = tx + time_col_w + 1
        summary_max = width - (summary_x - x0) - (len(tag_str) + 2 if tag_str else 0)

        if summary_max > 3:
            text = ev.summary
            loc_sep = " - " if ascii_only else " · "
            if ev.location and summary_max - len(text) >= 12:
                text = f"{text}{loc_sep}{ev.location}"
            canvas.put(
                ry,
                summary_x,
                _truncate_ascii_safe(text, summary_max, ascii_only),
                "bold" if is_now else "normal",
            )

        if tag_str:
            canvas.put(ry, x0 + width - len(tag_str), tag_str, cal_style)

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

    canvas.put(y0, x0, "FORECAST", "title")
    if weather is None:
        msg = "Updating..." if refreshing else (weather_error or "No weather data")
        canvas.put(y0 + 2, x0, _truncate_ascii_safe(msg, width, ascii_only), "dim")
        return

    cur_y = y0 + 2

    # 1. Light ASCII weather icon + current condition summary
    if height >= 14 and width >= 26:
        icon_kind = wmo_icon_kind(weather.current.weather_code, weather.current.is_day)
        icon_lines = get_weather_icon(icon_kind)
        for idx, line in enumerate(icon_lines):
            canvas.put(cur_y + idx, x0, line[:width], "temp" if "clear" in icon_kind else "accent")

        info_x = x0 + 13
        info_w = width - 13
        if info_w >= 10:
            cur = weather.current
            ds = box.deg if not ascii_only else ""
            canvas.put(cur_y, info_x, _truncate_ascii_safe(describe_wmo(cur.weather_code), info_w, ascii_only), "bold")
            canvas.put(
                cur_y + 1,
                info_x,
                _truncate_ascii_safe(f"Now {round(cur.temperature)}{ds}  Feels {round(cur.apparent_temperature)}{ds}", info_w, ascii_only),
                "normal",
            )
            canvas.put(
                cur_y + 2,
                info_x,
                _truncate_ascii_safe(f"Wind {round(cur.wind_speed)} {cur.wind_unit}", info_w, ascii_only),
                "dim",
            )
            canvas.put(
                cur_y + 3,
                info_x,
                _truncate_ascii_safe(f"Humidity {cur.humidity}%", info_w, ascii_only),
                "dim",
            )
        cur_y += 5

    # 2. Multi-day forecast list with sleek thin precip bars
    ds = box.deg if not ascii_only else ""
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

        if show_bar:
            bar = format_precip_bar(day_fc.precip_probability, bar_w, box)
            right_part = f" {hi_lo} {rain_str} {bar}"
        else:
            right_part = f" {hi_lo} {rain_str}"

        cond_w = max(0, width - len(day_col) - len(right_part) - 1)
        cond_txt = _truncate_ascii_safe(describe_wmo(day_fc.weather_code), cond_w, ascii_only).ljust(cond_w)

        canvas.put(cur_y, x0, day_col, "bold" if idx == 0 else "normal")
        if cond_w > 0:
            canvas.put(cur_y, x0 + 7, cond_txt, "dim")
        rx = x0 + width - len(right_part)
        canvas.put(cur_y, rx + 1, hi_lo, "temp" if idx == 0 else "normal")
        canvas.put(cur_y, rx + 1 + len(hi_lo) + 1, rain_str, "accent" if day_fc.precip_probability >= 50 else "dim")
        if show_bar:
            canvas.put(
                cur_y,
                rx + 1 + len(hi_lo) + 1 + len(rain_str) + 1,
                bar,
                "accent" if day_fc.precip_probability >= 50 else "dim",
            )
        cur_y += 1

    # 3. Hourly strip at bottom of forecast pane
    remaining = (y0 + height) - cur_y
    if weather.hourly and remaining >= 4:
        cur_y += 1
        canvas.put(cur_y, x0, "NEXT HOURS", "title")
        cur_y += 1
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
                canvas.put(cur_y + 1, sx, t_lbl.ljust(slot_w)[:slot_w], "bold")
            if cur_y + 2 < y0 + height:
                canvas.put(
                    cur_y + 2,
                    sx,
                    p_lbl.ljust(slot_w)[:slot_w],
                    "accent" if hf.precip_probability >= 50 else "dim",
                )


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
    left_meta = f"{sep}Wx {wx_age}{sep}Cal {cal_age}"
    if ui_state.dim_override or is_in_dim_window(now, config.display.dim_start_hour, config.display.dim_end_hour):
        left_meta += f"{sep}Dim"

    keys = "r Refresh  t Theme  c Clock  d Dim  ? Help"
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
        "  t          Cycle theme (default / amber / phosphor / mono)",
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
        f"  Style : theme={ui_state.theme}, clock={ui_state.clock_style}, border={ui_state.border_style}",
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
            clock_style=config.display.clock_style,
            border_style=config.display.border_style,
            show_status_bar=config.display.show_status_bar,
            demo=demo,
            config_path=config_path,
        )
        self._should_exit = False

    def run(self) -> None:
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
        elif key == 27:  # Escape closes help
            self._ui_state.show_help = False
        elif key in (ord("r"), ord("R")):
            self._store.trigger_refresh()
        elif key in (ord("t"), ord("T")):
            idx = VALID_THEMES.index(self._ui_state.theme) if self._ui_state.theme in VALID_THEMES else 0
            self._ui_state.theme = VALID_THEMES[(idx + 1) % len(VALID_THEMES)]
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

#!/usr/bin/env python3
"""Generate authentic PNG screenshots for README.md directly from pidash.ui.render_dashboard."""

from __future__ import annotations

import dataclasses
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from pidash.config import AppConfig, DisplayConfig, WeatherConfig
from pidash.models import (
    CalendarEvent,
    CalendarSnapshot,
    CurrentWeather,
    DailyForecast,
    HourlyForecast,
    WeatherSnapshot,
)
from pidash.state import DashboardState
from pidash.ui import UIRuntimeState, render_dashboard

FONT_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"

OUT_DIR = REPO_ROOT / "docs" / "screenshots"
TZ = ZoneInfo("America/Los_Angeles")


class StyledBufferCanvas:
    """Canvas capturing exact (char, style) pairs emitted by render_dashboard."""

    def __init__(self, height: int, width: int) -> None:
        self._height = height
        self._width = width
        self.cells: list[list[tuple[str, str]]] = [
            [(" ", "normal") for _ in range(width)] for _ in range(height)
        ]

    @property
    def height(self) -> int:
        return self._height

    @property
    def width(self) -> int:
        return self._width

    def put(self, y: int, x: int, text: str, style: str = "normal") -> None:
        if y < 0 or y >= self._height or not text:
            return
        for idx, ch in enumerate(text):
            col = x + idx
            if 0 <= col < self._width:
                self.cells[y][col] = (ch, style)


def _palette(theme: str, dimmed: bool) -> tuple[tuple[int, int, int], dict[str, tuple[tuple[int, int, int], tuple[int, int, int] | None, bool]]]:
    """Return (bg_rgb, style -> (fg_rgb, bg_override_rgb, is_bold))."""
    bg = (11, 14, 20)

    def scale(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
        return (
            max(0, min(255, int(rgb[0] * factor))),
            max(0, min(255, int(rgb[1] * factor))),
            max(0, min(255, int(rgb[2] * factor))),
        )

    dim_mul = 0.56 if dimmed else 1.0
    bold_ok = not dimmed

    if theme == "amber":
        bright = scale((255, 191, 64), dim_mul)
        mid = scale((224, 158, 42), dim_mul)
        muted = scale((145, 102, 28), dim_mul)
        soft_white = scale((255, 224, 160), dim_mul)
        red = scale((255, 107, 92), dim_mul)
        styles = {
            "normal": (mid, None, False),
            "bold": (bright, None, bold_ok),
            "dim": (muted, None, False),
            "border": (muted, None, False),
            "accent": (bright, None, bold_ok),
            "title": (bright, None, bold_ok),
            "clock": (bright, None, bold_ok),
            "temp": (bright, None, bold_ok),
            "now_badge": (bg, bright, bold_ok),
            "warn": (red, None, bold_ok),
            "error": (red, None, True),
            "status": (muted, None, False),
            "cal_cyan": (bright, None, bold_ok),
            "cal_green": (mid, None, False),
            "cal_yellow": (bright, None, bold_ok),
            "cal_magenta": (soft_white, None, False),
            "cal_blue": (mid, None, False),
            "cal_red": (red, None, bold_ok),
            "cal_white": (soft_white, None, False),
        }
        return bg, styles

    if theme == "phosphor":
        bright = scale((88, 245, 132), dim_mul)
        mid = scale((56, 204, 102), dim_mul)
        muted = scale((36, 125, 64), dim_mul)
        yellow = scale((212, 232, 92), dim_mul)
        soft_white = scale((185, 245, 205), dim_mul)
        red = scale((255, 107, 92), dim_mul)
        styles = {
            "normal": (mid, None, False),
            "bold": (bright, None, bold_ok),
            "dim": (muted, None, False),
            "border": (muted, None, False),
            "accent": (bright, None, bold_ok),
            "title": (bright, None, bold_ok),
            "clock": (bright, None, bold_ok),
            "temp": (bright, None, bold_ok),
            "now_badge": (bg, bright, bold_ok),
            "warn": (yellow, None, bold_ok),
            "error": (red, None, True),
            "status": (muted, None, False),
            "cal_cyan": (bright, None, bold_ok),
            "cal_green": (mid, None, False),
            "cal_yellow": (yellow, None, False),
            "cal_magenta": (soft_white, None, False),
            "cal_blue": (mid, None, False),
            "cal_red": (red, None, bold_ok),
            "cal_white": (soft_white, None, False),
        }
        return bg, styles

    # Default modern dark TTY palette
    white = scale((234, 240, 248), dim_mul)
    norm = scale((205, 214, 228), dim_mul)
    muted = scale((118, 131, 152), dim_mul)
    border = scale((74, 114, 184) if not dimmed else (92, 102, 118), dim_mul)
    cyan = scale((78, 212, 240), dim_mul)
    green = scale((92, 224, 138), dim_mul)
    yellow = scale((250, 206, 86), dim_mul)
    magenta = scale((214, 134, 248), dim_mul)
    blue = scale((106, 162, 255), dim_mul)
    red = scale((252, 108, 108), dim_mul)

    styles = {
        "normal": (norm, None, False),
        "bold": (white, None, bold_ok),
        "dim": (muted, None, False),
        "border": (border, None, False),
        "accent": (cyan, None, bold_ok),
        "title": (cyan, None, bold_ok),
        "clock": (white, None, bold_ok),
        "temp": (yellow, None, bold_ok),
        "now_badge": (bg, cyan, bold_ok),
        "warn": (yellow, None, bold_ok),
        "error": (red, None, True),
        "status": (muted, None, False),
        "cal_cyan": (cyan, None, bold_ok),
        "cal_green": (green, None, bold_ok),
        "cal_yellow": (yellow, None, bold_ok),
        "cal_magenta": (magenta, None, bold_ok),
        "cal_blue": (blue, None, bold_ok),
        "cal_red": (red, None, bold_ok),
        "cal_white": (white, None, bold_ok),
    }
    return bg, styles


def _draw_box_char(
    draw: ImageDraw.ImageDraw,
    ch: str,
    x0: int,
    y0: int,
    cw: int,
    ch_h: int,
    fg: tuple[int, int, int],
) -> bool:
    """Draw pixel-perfect vector box-drawing and block glyphs so lines connect with zero gaps."""
    cx = x0 + cw // 2
    cy = y0 + ch_h // 2
    lw = 2

    if ch == "█":
        draw.rectangle([x0, y0, x0 + cw - 1, y0 + ch_h - 1], fill=fg)
        return True
    if ch == "▓":
        draw.rectangle([x0 + 1, y0 + 4, x0 + cw - 2, y0 + ch_h - 4], fill=fg)
        return True
    if ch == "░":
        dim_fg = (max(25, fg[0] // 3), max(28, fg[1] // 3), max(34, fg[2] // 3))
        draw.rectangle([x0 + 1, y0 + 4, x0 + cw - 2, y0 + ch_h - 4], fill=dim_fg)
        return True

    if ch == "─":
        draw.line([(x0, cy), (x0 + cw, cy)], fill=fg, width=lw)
        return True
    if ch == "│":
        draw.line([(cx, y0), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "┌":
        draw.line([(cx, cy), (x0 + cw, cy)], fill=fg, width=lw)
        draw.line([(cx, cy), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "┐":
        draw.line([(x0, cy), (cx, cy)], fill=fg, width=lw)
        draw.line([(cx, cy), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "└":
        draw.line([(cx, y0), (cx, cy)], fill=fg, width=lw)
        draw.line([(cx, cy), (x0 + cw, cy)], fill=fg, width=lw)
        return True
    if ch == "┘":
        draw.line([(cx, y0), (cx, cy)], fill=fg, width=lw)
        draw.line([(x0, cy), (cx, cy)], fill=fg, width=lw)
        return True
    if ch == "├":
        draw.line([(cx, y0), (cx, y0 + ch_h)], fill=fg, width=lw)
        draw.line([(cx, cy), (x0 + cw, cy)], fill=fg, width=lw)
        return True
    if ch == "┤":
        draw.line([(cx, y0), (cx, y0 + ch_h)], fill=fg, width=lw)
        draw.line([(x0, cy), (cx, cy)], fill=fg, width=lw)
        return True
    if ch == "┬":
        draw.line([(x0, cy), (x0 + cw, cy)], fill=fg, width=lw)
        draw.line([(cx, cy), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "┴":
        draw.line([(x0, cy), (x0 + cw, cy)], fill=fg, width=lw)
        draw.line([(cx, y0), (cx, cy)], fill=fg, width=lw)
        return True
    if ch == "┼":
        draw.line([(x0, cy), (x0 + cw, cy)], fill=fg, width=lw)
        draw.line([(cx, y0), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    return False


def render_canvas_to_png(
    canvas: StyledBufferCanvas,
    out_path: Path,
    theme: str,
    dimmed: bool,
    caption: str,
) -> None:
    font_size = 18
    font_reg = ImageFont.truetype(FONT_REGULAR, font_size)
    font_bold = ImageFont.truetype(FONT_BOLD, font_size)
    font_cap = ImageFont.truetype(FONT_REGULAR, 13)

    cw = int(round(font_reg.getlength("M")))
    ch_h = 22
    pad_x = 22
    pad_y = 18
    titlebar_h = 30

    img_w = canvas.width * cw + pad_x * 2
    img_h = canvas.height * ch_h + pad_y * 2 + titlebar_h

    bg_rgb, styles = _palette(theme, dimmed)
    outer_bg = (18, 22, 30)
    bar_bg = (24, 29, 39)
    frame_border = (46, 54, 70)

    img = Image.new("RGB", (img_w, img_h), outer_bg)
    draw = ImageDraw.Draw(img)

    # Outer terminal card & top TTY header bar
    draw.rounded_rectangle([0, 0, img_w - 1, img_h - 1], radius=10, fill=bg_rgb, outline=frame_border, width=1)
    draw.rounded_rectangle([1, 1, img_w - 2, titlebar_h], radius=10, fill=bar_bg)
    draw.rectangle([1, titlebar_h - 10, img_w - 2, titlebar_h], fill=bar_bg)
    draw.line([(1, titlebar_h), (img_w - 2, titlebar_h)], fill=frame_border, width=1)

    # Subtle status indicator dot + TTY caption (authentic Linux console vibe)
    dot_color = (92, 224, 138) if theme != "amber" else (255, 191, 64)
    if dimmed:
        dot_color = (96, 110, 134)
    draw.ellipse([14, 10, 24, 20], fill=dot_color)
    draw.text((34, 8), caption, fill=(154, 166, 186), font=font_cap)

    origin_x = pad_x
    origin_y = titlebar_h + pad_y

    for r in range(canvas.height):
        y0 = origin_y + r * ch_h
        for c in range(canvas.width):
            ch, style = canvas.cells[r][c]
            fg, bg_override, is_bold = styles.get(style, styles["normal"])
            x0 = origin_x + c * cw

            if bg_override is not None:
                draw.rectangle([x0, y0, x0 + cw, y0 + ch_h], fill=bg_override)
            if ch == " ":
                continue
            if _draw_box_char(draw, ch, x0, y0, cw, ch_h, fg):
                continue

            font = font_bold if is_bold else font_reg
            draw.text((x0, y0 + 1), ch, fill=fg, font=font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG", optimize=True)


def _sample_calendar(now: datetime) -> CalendarSnapshot:
    today = now.date()

    def dt(day_offset: int, hour: int, minute: int = 0) -> datetime:
        return datetime.combine(today + timedelta(days=day_offset), time(hour, minute), tzinfo=TZ)

    events = (
        CalendarEvent(
            uid="ev-1",
            summary="Winter Break",
            start=datetime.combine(today, time.min, tzinfo=TZ),
            end=datetime.combine(today + timedelta(days=2), time.min, tzinfo=TZ),
            all_day=True,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="ev-2",
            summary="Coffee & Planning",
            start=dt(0, 9, 30),
            end=dt(0, 10, 15),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
            location="Kitchen",
        ),
        CalendarEvent(
            uid="ev-3",
            summary="Farmers Market",
            start=dt(0, 11, 0),
            end=dt(0, 12, 30),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
            location="Ballard Ave",
        ),
        CalendarEvent(
            uid="ev-4",
            summary="Family Dinner",
            start=dt(0, 18, 30),
            end=dt(0, 20, 30),
            all_day=False,
            calendar_name="Family",
            color="green",
            location="Mom's House",
        ),
        CalendarEvent(
            uid="ev-5",
            summary="Dentist Appointment",
            start=dt(1, 10, 0),
            end=dt(1, 10, 45),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
            location="Downtown Dental",
        ),
        CalendarEvent(
            uid="ev-6",
            summary="Sprint Review",
            start=dt(1, 13, 0),
            end=dt(1, 14, 0),
            all_day=False,
            calendar_name="Work",
            color="yellow",
        ),
        CalendarEvent(
            uid="ev-7",
            summary="Soccer Practice",
            start=dt(1, 16, 30),
            end=dt(1, 18, 0),
            all_day=False,
            calendar_name="Family",
            color="green",
            location="Woodland Park",
        ),
        CalendarEvent(
            uid="ev-8",
            summary="Trash & Recycling Pickup",
            start=datetime.combine(today + timedelta(days=2), time.min, tzinfo=TZ),
            end=datetime.combine(today + timedelta(days=3), time.min, tzinfo=TZ),
            all_day=True,
            calendar_name="Home",
            color="magenta",
        ),
        CalendarEvent(
            uid="ev-9",
            summary="Gym — Upper Body",
            start=dt(2, 17, 30),
            end=dt(2, 18, 30),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
        ),
        CalendarEvent(
            uid="ev-10",
            summary="Flight to Portland (AS 2140)",
            start=dt(3, 8, 15),
            end=dt(3, 9, 25),
            all_day=False,
            calendar_name="Family",
            color="green",
            location="SEA Terminal N",
        ),
    )
    return CalendarSnapshot(
        fetched_at=now - timedelta(minutes=1),
        events=events,
        feed_names=(("Personal", "cyan"), ("Family", "green"), ("Work", "yellow"), ("Home", "magenta")),
        stale=False,
        errors=(),
    )


def _sample_weather(
    now: datetime,
    location: str,
    code: int,
    temp: float,
    feels: float,
    humidity: int,
    wind: float,
    is_day: bool,
    units: str = "imperial",
) -> WeatherSnapshot:
    today = now.date()
    is_imp = units == "imperial"
    tu = "°F" if is_imp else "°C"
    wu = "mph" if is_imp else "km/h"

    def conv(f: float) -> float:
        return f if is_imp else round((f - 32.0) * 5.0 / 9.0, 1)

    current = CurrentWeather(
        temperature=conv(temp),
        apparent_temperature=conv(feels),
        humidity=humidity,
        wind_speed=wind if is_imp else round(wind * 1.609, 1),
        weather_code=code,
        is_day=is_day,
        temp_unit=tu,
        wind_unit=wu,
    )
    days_spec = [
        (0, code, 54.0, 41.0, 15 if code <= 3 else 75, "07:56", "16:25"),
        (1, 61, 49.0, 40.0, 80, "07:56", "16:26"),
        (2, 80, 47.0, 39.0, 65, "07:57", "16:27"),
        (3, 3, 50.0, 38.0, 20, "07:57", "16:28"),
        (4, 0, 53.0, 37.0, 5, "07:57", "16:29"),
    ]
    daily = tuple(
        DailyForecast(
            day=today + timedelta(days=off),
            weather_code=c,
            temp_max=conv(hi),
            temp_min=conv(lo),
            precip_probability=p,
            sunrise=sr,
            sunset=ss,
        )
        for off, c, hi, lo, p, sr, ss in days_spec
    )
    base_h = now.replace(minute=0, second=0, microsecond=0)
    hourly_spec = [
        (0, temp, code, 10 if code <= 3 else 70),
        (3, temp - 2, 2, 15),
        (6, temp - 5, 3, 30),
        (9, temp - 8, 61, 65),
        (12, temp - 9, 61, 75),
        (15, temp - 6, 80, 55),
    ]
    hourly = tuple(
        HourlyForecast(
            time=base_h + timedelta(hours=h_off),
            temperature=conv(t_val),
            weather_code=h_code,
            precip_probability=hp,
        )
        for h_off, t_val, h_code, hp in hourly_spec
    )
    return WeatherSnapshot(
        location_name=location,
        fetched_at=now - timedelta(minutes=2),
        current=current,
        daily=daily,
        hourly=hourly,
        stale=False,
        error=None,
    )


def generate_all() -> None:
    specs = [
        # 1. Hero default theme (morning, active NOW badge + sunny/partly cloudy)
        {
            "filename": "dashboard-default.png",
            "now": datetime(2026, 12, 27, 9, 42, tzinfo=TZ),
            "theme": "default",
            "clock_24h": False,
            "dimmed": False,
            "units": "imperial",
            "location": "Seattle, WA",
            "code": 2,
            "temp": 52.0,
            "feels": 49.0,
            "humidity": 64,
            "wind": 7.0,
            "is_day": True,
            "caption": "tty1  •  pidash (default theme)  •  Raspberry Pi OS Lite  •  multi-user.target  •  120×33",
        },
        # 2. Retro Amber theme (24-hour clock, evening active event, clear sky)
        {
            "filename": "theme-amber.png",
            "now": datetime(2026, 12, 27, 19, 15, tzinfo=TZ),
            "theme": "amber",
            "clock_24h": True,
            "dimmed": False,
            "units": "imperial",
            "location": "Portland, OR",
            "code": 0,
            "temp": 48.0,
            "feels": 45.0,
            "humidity": 58,
            "wind": 5.0,
            "is_day": True,
            "caption": "tty1  •  pidash --theme amber (24h clock)  •  120×33",
        },
        # 3. Classic Green Phosphor theme (rainy afternoon, metric units)
        {
            "filename": "theme-phosphor.png",
            "now": datetime(2026, 12, 27, 14, 25, tzinfo=TZ),
            "theme": "phosphor",
            "clock_24h": False,
            "dimmed": False,
            "units": "metric",
            "location": "Vancouver, BC",
            "code": 61,
            "temp": 46.0,
            "feels": 43.0,
            "humidity": 84,
            "wind": 11.0,
            "is_day": True,
            "caption": "tty1  •  pidash --theme phosphor (metric)  •  120×33",
        },
        # 4. Night-Dim mode (clear night moon icon + dimmed palette)
        {
            "filename": "night-dim.png",
            "now": datetime(2026, 12, 27, 23, 10, tzinfo=TZ),
            "theme": "default",
            "clock_24h": False,
            "dimmed": True,
            "units": "imperial",
            "location": "Seattle, WA",
            "code": 0,
            "temp": 41.0,
            "feels": 38.0,
            "humidity": 72,
            "wind": 4.0,
            "is_day": False,
            "caption": "tty1  •  pidash (scheduled night-dim 22:00–06:00)  •  120×33",
        },
    ]

    for spec in specs:
        now = spec["now"]
        cfg = AppConfig(
            timezone="America/Los_Angeles",
            display=DisplayConfig(
                clock_24h=spec["clock_24h"],
                theme=spec["theme"],
                dim_start_hour=22 if spec["dimmed"] else None,
                dim_end_hour=6 if spec["dimmed"] else None,
            ),
            weather=WeatherConfig(
                location_name=spec["location"],
                units=spec["units"],
            ),
        )
        state = DashboardState(
            weather=_sample_weather(
                now=now,
                location=spec["location"],
                code=spec["code"],
                temp=spec["temp"],
                feels=spec["feels"],
                humidity=spec["humidity"],
                wind=spec["wind"],
                is_day=spec["is_day"],
                units=spec["units"],
            ),
            calendar=_sample_calendar(now),
            weather_error=None,
            calendar_error=None,
            refreshing_weather=False,
            refreshing_calendar=False,
        )
        ui_state = UIRuntimeState(
            theme=spec["theme"],
            dim_override=True if spec["dimmed"] else None,
            show_status_bar=True,
            demo=False,
        )
        # Ensure calendar pane renders events even with feeds=() by setting demo=False -> wait:
        # _render_calendar_pane checks `if not config.calendar.feeds and not demo:`!
        # Let's include dummy feed definitions in cfg so status shows Online (not DEMO) and events render!
        from pidash.config import CalendarConfig, CalendarFeedConfig

        cfg = dataclasses.replace(
            cfg,
            calendar=CalendarConfig(
                enabled=True,
                days_ahead=10,
                feeds=(
                    CalendarFeedConfig("Personal", "https://example.com/personal.ics", "cyan"),
                    CalendarFeedConfig("Family", "https://example.com/family.ics", "green"),
                    CalendarFeedConfig("Work", "https://example.com/work.ics", "yellow"),
                    CalendarFeedConfig("Home", "https://example.com/home.ics", "magenta"),
                ),
            ),
        )

        canvas = StyledBufferCanvas(height=33, width=120)
        render_dashboard(canvas, state, cfg, now, ui_state)
        out_path = OUT_DIR / spec["filename"]
        render_canvas_to_png(canvas, out_path, theme=spec["theme"], dimmed=spec["dimmed"], caption=spec["caption"])
        print(f"Wrote {out_path.relative_to(REPO_ROOT)} ({out_path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    generate_all()

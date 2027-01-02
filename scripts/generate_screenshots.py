#!/usr/bin/env python3
"""Generate authentic PNG screenshots for README.md directly from pidash.ui.render_dashboard."""

from __future__ import annotations

import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from pidash.config import AppConfig, CalendarConfig, CalendarFeedConfig, DisplayConfig, WeatherConfig
from pidash.fb import render_framebuffer_image
from pidash.models import (
    CalendarEvent,
    CalendarSnapshot,
    CurrentWeather,
    DailyForecast,
    HourlyForecast,
    WeatherSnapshot,
)
from pidash.state import DashboardState
from pidash.todoist import make_demo_todoist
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
    bg = (13, 16, 23)

    def scale(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
        return (
            max(0, min(255, int(rgb[0] * factor))),
            max(0, min(255, int(rgb[1] * factor))),
            max(0, min(255, int(rgb[2] * factor))),
        )

    dim_mul = 0.56 if dimmed else 1.0
    bold_ok = not dimmed

    if theme == "amber":
        bright = scale((248, 192, 86), dim_mul)
        mid = scale((214, 158, 62), dim_mul)
        muted = scale((130, 96, 38), dim_mul)
        past = scale((88, 66, 30), dim_mul)
        border = scale((78, 58, 26), dim_mul)
        day_rule = scale((62, 46, 22), dim_mul)
        soft_white = scale((250, 224, 174), dim_mul)
        red = scale((245, 114, 98), dim_mul)
        styles = {
            "normal": (mid, None, False),
            "bold": (bright, None, bold_ok),
            "dim": (muted, None, False),
            "past": (past, None, False),
            "border": (border, None, False),
            "day_rule": (day_rule, None, False),
            "accent": (bright, None, bold_ok),
            "title": (bright, None, bold_ok),
            "clock": (bright, None, False),
            "hero_temp": (bright, None, False),
            "temp": (bright, None, bold_ok),
            "sun": (bright, None, False),
            "cloud": (soft_white, None, False),
            "rain": (mid, None, False),
            "now_badge": (bright, None, bold_ok),
            "now_rail": (bright, None, False),
            "today_rail": (border, None, False),
            "warn": (red, None, bold_ok),
            "error": (red, None, True),
            "status": (muted, None, False),
            "cal_cyan": (bright, None, False),
            "cal_green": (mid, None, False),
            "cal_yellow": (bright, None, False),
            "cal_magenta": (soft_white, None, False),
            "cal_blue": (mid, None, False),
            "cal_red": (red, None, False),
            "cal_white": (soft_white, None, False),
            "allday_cyan": (mid, None, False),
            "allday_green": (muted, None, False),
            "allday_yellow": (mid, None, False),
            "allday_magenta": (scale(soft_white, 0.78), None, False),
            "allday_blue": (muted, None, False),
            "allday_red": (red, None, False),
            "allday_white": (muted, None, False),
        }
        return bg, styles

    if theme == "phosphor":
        bright = scale((98, 232, 146), dim_mul)
        mid = scale((68, 196, 114), dim_mul)
        muted = scale((44, 122, 74), dim_mul)
        past = scale((34, 86, 54), dim_mul)
        border = scale((30, 74, 48), dim_mul)
        day_rule = scale((26, 62, 42), dim_mul)
        yellow = scale((206, 226, 108), dim_mul)
        soft_white = scale((188, 240, 206), dim_mul)
        red = scale((245, 114, 98), dim_mul)
        styles = {
            "normal": (mid, None, False),
            "bold": (bright, None, bold_ok),
            "dim": (muted, None, False),
            "past": (past, None, False),
            "border": (border, None, False),
            "day_rule": (day_rule, None, False),
            "accent": (bright, None, bold_ok),
            "title": (bright, None, bold_ok),
            "clock": (bright, None, False),
            "hero_temp": (bright, None, False),
            "temp": (bright, None, bold_ok),
            "sun": (yellow, None, False),
            "cloud": (soft_white, None, False),
            "rain": (bright, None, False),
            "now_badge": (bright, None, bold_ok),
            "now_rail": (bright, None, False),
            "today_rail": (border, None, False),
            "warn": (yellow, None, bold_ok),
            "error": (red, None, True),
            "status": (muted, None, False),
            "cal_cyan": (bright, None, False),
            "cal_green": (mid, None, False),
            "cal_yellow": (yellow, None, False),
            "cal_magenta": (soft_white, None, False),
            "cal_blue": (mid, None, False),
            "cal_red": (red, None, False),
            "cal_white": (soft_white, None, False),
            "allday_cyan": (mid, None, False),
            "allday_green": (muted, None, False),
            "allday_yellow": (scale(yellow, 0.78), None, False),
            "allday_magenta": (scale(soft_white, 0.75), None, False),
            "allday_blue": (muted, None, False),
            "allday_red": (red, None, False),
            "allday_white": (muted, None, False),
        }
        return bg, styles

    if theme == "crimson":
        # Deep warm crimson for bedroom night-vision / melatonin preservation
        bright = scale((226, 78, 72), dim_mul)
        mid = scale((184, 58, 54), dim_mul)
        muted = scale((124, 42, 40), dim_mul)
        past = scale((88, 30, 30), dim_mul)
        border = scale((64, 24, 24), dim_mul)
        day_rule = scale((54, 20, 20), dim_mul)
        warm = scale((236, 114, 88), dim_mul)
        styles = {
            "normal": (mid, None, False),
            "bold": (bright, None, bold_ok),
            "dim": (muted, None, False),
            "past": (past, None, False),
            "border": (border, None, False),
            "day_rule": (day_rule, None, False),
            "accent": (bright, None, bold_ok),
            "title": (bright, None, bold_ok),
            "clock": (bright, None, False),
            "hero_temp": (warm, None, False),
            "temp": (warm, None, bold_ok),
            "sun": (warm, None, False),
            "cloud": (muted, None, False),
            "rain": (mid, None, False),
            "now_badge": (bright, None, bold_ok),
            "now_rail": (bright, None, False),
            "today_rail": (border, None, False),
            "warn": (warm, None, bold_ok),
            "error": (bright, None, True),
            "status": (muted, None, False),
            "cal_cyan": (bright, None, False),
            "cal_green": (mid, None, False),
            "cal_yellow": (warm, None, False),
            "cal_magenta": (mid, None, False),
            "cal_blue": (muted, None, False),
            "cal_red": (bright, None, False),
            "cal_white": (mid, None, False),
            "allday_cyan": (muted, None, False),
            "allday_green": (muted, None, False),
            "allday_yellow": (muted, None, False),
            "allday_magenta": (muted, None, False),
            "allday_blue": (muted, None, False),
            "allday_red": (mid, None, False),
            "allday_white": (muted, None, False),
        }
        return bg, styles

    # Calm, low-glare modern dark palette
    white = scale((232, 238, 248), dim_mul)
    norm = scale((198, 208, 222), dim_mul)
    muted = scale((118, 130, 150), dim_mul)
    past = scale((74, 84, 102), dim_mul)
    border = scale((46, 56, 72), dim_mul)
    day_rule = scale((38, 48, 64), dim_mul)
    clock_fg = scale((222, 232, 246), dim_mul)
    cyan = scale((102, 208, 235), dim_mul)
    green = scale((112, 214, 150), dim_mul)
    yellow = scale((244, 204, 104), dim_mul)
    magenta = scale((204, 148, 238), dim_mul)
    blue = scale((120, 168, 244), dim_mul)
    red = scale((244, 118, 118), dim_mul)
    cloud = scale((188, 206, 226), dim_mul)
    today_rail = scale((58, 76, 98), dim_mul)

    styles = {
        "normal": (norm, None, False),
        "bold": (white, None, bold_ok),
        "dim": (muted, None, False),
        "past": (past, None, False),
        "border": (border, None, False),
        "day_rule": (day_rule, None, False),
        "accent": (cyan, None, bold_ok),
        "title": (cyan, None, bold_ok),
        "clock": (clock_fg, None, False),
        "hero_temp": (yellow, None, False),
        "temp": (yellow, None, bold_ok),
        "sun": (yellow, None, False),
        "cloud": (cloud, None, False),
        "rain": (cyan, None, False),
        "now_badge": (cyan, None, bold_ok),
        "now_rail": (cyan, None, False),
        "today_rail": (today_rail, None, False),
        "warn": (yellow, None, bold_ok),
        "error": (red, None, True),
        "status": (muted, None, False),
        "cal_cyan": (cyan, None, False),
        "cal_green": (green, None, False),
        "cal_yellow": (yellow, None, False),
        "cal_magenta": (magenta, None, False),
        "cal_blue": (blue, None, False),
        "cal_red": (red, None, False),
        "cal_white": (white, None, False),
        "allday_cyan": (scale(cyan, 0.82), None, False),
        "allday_green": (scale(green, 0.82), None, False),
        "allday_yellow": (scale(yellow, 0.82), None, False),
        "allday_magenta": (scale(magenta, 0.82), None, False),
        "allday_blue": (scale(blue, 0.82), None, False),
        "allday_red": (scale(red, 0.82), None, False),
        "allday_white": (muted, None, False),
    }
    return bg, styles


def _draw_vector_glyph(
    draw: ImageDraw.ImageDraw,
    ch: str,
    style: str,
    x0: int,
    y0: int,
    cw: int,
    ch_h: int,
    fg: tuple[int, int, int],
) -> bool:
    """Draw smooth pixel-connected glyphs for clock curves, rails, hairlines, and bars."""
    cx = x0 + cw // 2
    cy = y0 + ch_h // 2
    is_hero = style in ("clock", "hero_temp")
    lw = 3 if is_hero else (1 if style in ("border", "day_rule") else 2)

    if ch == "█":
        draw.rectangle([x0, y0, x0 + cw - 1, y0 + ch_h - 1], fill=fg)
        return True
    if ch == "┃":
        draw.line([(cx, y0), (cx, y0 + ch_h)], fill=fg, width=4)
        return True
    if ch == "━":
        draw.line([(x0, cy), (x0 + cw, cy)], fill=fg, width=4)
        return True
    if ch == "─":
        draw.line([(x0, cy), (x0 + cw, cy)], fill=fg, width=lw)
        return True
    if ch == "│":
        draw.line([(cx, y0), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "╷":
        draw.line([(cx, cy), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "╵":
        draw.line([(cx, y0), (cx, cy)], fill=fg, width=lw)
        return True
    if ch == "╱":
        draw.line([(x0, y0 + ch_h), (x0 + cw, y0)], fill=fg, width=lw)
        return True

    rx = cw - (cx - x0)
    ry = ch_h // 2
    r = min(rx, ry)
    if ch == "╭":
        draw.arc([cx, cy, cx + 2 * r, cy + 2 * r], start=180, end=270, fill=fg, width=lw)
        if cx + r < x0 + cw:
            draw.line([(cx + r, cy), (x0 + cw, cy)], fill=fg, width=lw)
        if cy + r < y0 + ch_h:
            draw.line([(cx, cy + r), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "╮":
        draw.arc([cx - 2 * r, cy, cx, cy + 2 * r], start=270, end=360, fill=fg, width=lw)
        if cx - r > x0:
            draw.line([(x0, cy), (cx - r, cy)], fill=fg, width=lw)
        if cy + r < y0 + ch_h:
            draw.line([(cx, cy + r), (cx, y0 + ch_h)], fill=fg, width=lw)
        return True
    if ch == "╰":
        draw.arc([cx, cy - 2 * r, cx + 2 * r, cy], start=90, end=180, fill=fg, width=lw)
        if cx + r < x0 + cw:
            draw.line([(cx + r, cy), (x0 + cw, cy)], fill=fg, width=lw)
        if cy - r > y0:
            draw.line([(cx, y0), (cx, cy - r)], fill=fg, width=lw)
        return True
    if ch == "╯":
        draw.arc([cx - 2 * r, cy - 2 * r, cx, cy], start=0, end=90, fill=fg, width=lw)
        if cx - r > x0:
            draw.line([(x0, cy), (cx - r, cy)], fill=fg, width=lw)
        if cy - r > y0:
            draw.line([(cx, y0), (cx, cy - r)], fill=fg, width=lw)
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
    scale = 2
    font_size = 18 * scale
    font_reg = ImageFont.truetype(FONT_REGULAR, font_size)
    font_bold = ImageFont.truetype(FONT_BOLD, font_size)
    font_cap = ImageFont.truetype(FONT_REGULAR, 13 * scale)

    cw = int(round(font_reg.getlength("M")))
    ch_h = 23 * scale
    pad_x = 24 * scale
    pad_y = 18 * scale
    titlebar_h = 30 * scale

    img_w = canvas.width * cw + pad_x * 2
    img_h = canvas.height * ch_h + pad_y * 2 + titlebar_h

    bg_rgb, styles = _palette(theme, dimmed)
    outer_bg = (16, 20, 28)
    bar_bg = (21, 26, 36)
    frame_border = (40, 48, 64)

    img = Image.new("RGB", (img_w, img_h), outer_bg)
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [0, 0, img_w - 1, img_h - 1],
        radius=12 * scale,
        fill=bg_rgb,
        outline=frame_border,
        width=scale,
    )
    draw.rounded_rectangle([scale, scale, img_w - 2 * scale, titlebar_h], radius=12 * scale, fill=bar_bg)
    draw.rectangle([scale, titlebar_h - 12 * scale, img_w - 2 * scale, titlebar_h], fill=bar_bg)
    draw.line([(scale, titlebar_h), (img_w - 2 * scale, titlebar_h)], fill=frame_border, width=scale)

    dot_color = (112, 214, 150)
    if theme == "amber":
        dot_color = (248, 192, 86)
    elif theme == "crimson":
        dot_color = (210, 72, 66)
    if dimmed:
        dot_color = (90, 104, 128) if theme != "crimson" else (126, 44, 42)
    draw.ellipse([14 * scale, 10 * scale, 24 * scale, 20 * scale], fill=dot_color)
    draw.text((34 * scale, 8 * scale), caption, fill=(144, 156, 178), font=font_cap)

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
            if _draw_vector_glyph(draw, ch, style, x0, y0, cw, ch_h, fg):
                continue

            font = font_bold if is_bold else font_reg
            draw.text((x0, y0 + scale), ch, fill=fg, font=font)

    final_img = img.resize((img_w // scale, img_h // scale), Image.Resampling.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(out_path, format="PNG", optimize=True)


def _sample_calendar(now: datetime) -> CalendarSnapshot:
    today = now.date()

    def dt(day_offset: int, hour: int, minute: int = 0) -> datetime:
        return datetime.combine(today + timedelta(days=day_offset), time(hour, minute), tzinfo=TZ)

    events = (
        CalendarEvent(
            uid="ev-0",
            summary="Sunday Brunch",
            start=dt(-1, 10, 30),
            end=dt(-1, 12, 0),
            all_day=False,
            calendar_name="Family",
            color="green",
        ),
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
        CalendarEvent(
            uid="ev-11",
            summary="Book Club",
            start=dt(4, 19, 0),
            end=dt(4, 20, 30),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
        ),
        CalendarEvent(
            uid="ev-12",
            summary="Team Offsite",
            start=datetime.combine(today + timedelta(days=6), time.min, tzinfo=TZ),
            end=datetime.combine(today + timedelta(days=8), time.min, tzinfo=TZ),
            all_day=True,
            calendar_name="Work",
            color="yellow",
        ),
        CalendarEvent(
            uid="ev-13",
            summary="Piano Lesson",
            start=dt(6, 15, 30),
            end=dt(6, 16, 30),
            all_day=False,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="ev-14",
            summary="Pediatrician",
            start=dt(8, 9, 0),
            end=dt(8, 10, 0),
            all_day=False,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="ev-15",
            summary="Trash & Recycling",
            start=datetime.combine(today + timedelta(days=9), time.min, tzinfo=TZ),
            end=datetime.combine(today + timedelta(days=10), time.min, tzinfo=TZ),
            all_day=True,
            calendar_name="Home",
            color="magenta",
        ),
        CalendarEvent(
            uid="ev-16",
            summary="Date Night",
            start=dt(10, 19, 0),
            end=dt(10, 21, 30),
            all_day=False,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="ev-17",
            summary="Q1 Planning",
            start=dt(13, 10, 0),
            end=dt(13, 11, 30),
            all_day=False,
            calendar_name="Work",
            color="yellow",
        ),
        CalendarEvent(
            uid="ev-18",
            summary="Gym",
            start=dt(14, 17, 30),
            end=dt(14, 18, 30),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
        ),
        CalendarEvent(
            uid="ev-19",
            summary="Alex's Birthday",
            start=datetime.combine(today + timedelta(days=16), time.min, tzinfo=TZ),
            end=datetime.combine(today + timedelta(days=17), time.min, tzinfo=TZ),
            all_day=True,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="ev-20",
            summary="Dinner w/ Sam",
            start=dt(17, 18, 30),
            end=dt(17, 20, 0),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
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
    d0_hi = max(temp + 3.0, 54.0 if temp >= 40.0 else temp + 4.0)
    d0_lo = min(temp - 4.0, 41.0 if temp >= 40.0 else temp - 5.0)
    days_spec = [
        (0, code, d0_hi, d0_lo, 15 if code <= 3 else 75, "07:56", "16:25"),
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
        (3, temp + 2, 2, 15),
        (6, temp - 3, 3, 30),
        (9, temp - 7, 61, 65),
        (12, temp - 9, 61, 75),
        (15, temp - 10, 80, 55),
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
        # 1. Hero default theme — 11:42 AM shows past, active NOW progress rail, and upcoming countdown
        {
            "filename": "dashboard-default.png",
            "now": datetime(2026, 12, 27, 11, 42, tzinfo=TZ),
            "theme": "default",
            "clock_style": "sleek",
            "border_style": "minimal",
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
            "caption": "tty1  •  pidash (default theme · sleek clock · minimal chrome)  •  Raspberry Pi OS Lite  •  120×33",
        },
        # 2. Retro Amber theme — 24h clock + rounded frame option + active evening event
        {
            "filename": "theme-amber.png",
            "now": datetime(2026, 12, 27, 19, 15, tzinfo=TZ),
            "theme": "amber",
            "clock_style": "sleek",
            "border_style": "rounded",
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
            "caption": "tty1  •  pidash --theme amber --border-style rounded (24h)  •  120×33",
        },
        # 3. Classic Green Phosphor theme — rainy afternoon, metric units, minimal chrome
        {
            "filename": "theme-phosphor.png",
            "now": datetime(2026, 12, 27, 14, 25, tzinfo=TZ),
            "theme": "phosphor",
            "clock_style": "sleek",
            "border_style": "minimal",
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
        # 4. Scheduled Night-Dim mode — clear night moon icon + dimmed minimal layout
        {
            "filename": "night-dim.png",
            "now": datetime(2026, 12, 27, 23, 10, tzinfo=TZ),
            "theme": "default",
            "layout": "dashboard",
            "clock_style": "sleek",
            "border_style": "minimal",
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
        # 5. Bedroom mode (default theme, serene morning — huge 9-row clock + huge weather, no calendar)
        {
            "filename": "bedroom-default.png",
            "now": datetime(2026, 12, 29, 6, 42, tzinfo=TZ),
            "theme": "default",
            "layout": "bedroom",
            "clock_style": "sleek",
            "border_style": "minimal",
            "clock_24h": False,
            "dimmed": False,
            "units": "imperial",
            "location": "Seattle, WA",
            "code": 2,
            "temp": 47.0,
            "feels": 44.0,
            "humidity": 71,
            "wind": 5.0,
            "is_day": True,
            "caption": "tty1  •  pidash --bedroom (huge clock + huge weather, no calendar)  •  120×33",
        },
        # 6. Bedroom mode (crimson night-vision theme + night-dim, late night moon)
        {
            "filename": "bedroom-crimson.png",
            "now": datetime(2026, 12, 29, 23, 18, tzinfo=TZ),
            "theme": "crimson",
            "layout": "bedroom",
            "clock_style": "sleek",
            "border_style": "minimal",
            "clock_24h": False,
            "dimmed": False,
            "units": "imperial",
            "location": "Seattle, WA",
            "code": 0,
            "temp": 41.0,
            "feels": 38.0,
            "humidity": 74,
            "wind": 4.0,
            "is_day": False,
            "caption": "tty1  •  pidash --bedroom --theme crimson (night-vision bedside mode)  •  120×33",
        },
    ]

    for spec in specs:
        now = spec["now"]
        layout = spec.get("layout", "dashboard")
        show_status = layout != "bedroom"
        cfg = AppConfig(
            timezone="America/Los_Angeles",
            display=DisplayConfig(
                clock_24h=spec["clock_24h"],
                theme=spec["theme"],
                layout=layout,
                clock_style=spec["clock_style"],
                border_style=spec["border_style"],
                show_status_bar=show_status,
                dim_start_hour=22 if spec["dimmed"] else None,
                dim_end_hour=6 if spec["dimmed"] else None,
            ),
            weather=WeatherConfig(
                location_name=spec["location"],
                units=spec["units"],
            ),
            calendar=CalendarConfig(
                enabled=layout != "bedroom",
                days_ahead=10,
                feeds=(
                    CalendarFeedConfig("Personal", "https://example.com/personal.ics", "cyan"),
                    CalendarFeedConfig("Family", "https://example.com/family.ics", "green"),
                    CalendarFeedConfig("Work", "https://example.com/work.ics", "yellow"),
                    CalendarFeedConfig("Home", "https://example.com/home.ics", "magenta"),
                ),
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
            calendar=_sample_calendar(now) if layout != "bedroom" else None,
            weather_error=None,
            calendar_error=None,
            refreshing_weather=False,
            refreshing_calendar=False,
        )
        ui_state = UIRuntimeState(
            theme=spec["theme"],
            layout=layout,
            clock_style=spec["clock_style"],
            border_style=spec["border_style"],
            dim_override=True if spec["dimmed"] else None,
            show_status_bar=show_status,
            demo=False,
        )

        canvas = StyledBufferCanvas(height=33, width=120)
        render_dashboard(canvas, state, cfg, now, ui_state)
        out_path = OUT_DIR / spec["filename"]
        render_canvas_to_png(canvas, out_path, theme=spec["theme"], dimmed=spec["dimmed"], caption=spec["caption"])
        print(f"Wrote {out_path.relative_to(REPO_ROOT)} ({out_path.stat().st_size // 1024} KB)")

    # TrueType 1920x1080 Linux Framebuffer (/dev/fb0) showcase screenshots
    fb_specs = [
        {
            "filename": "fb-dashboard-default.png",
            "now": datetime(2026, 12, 27, 11, 42, tzinfo=TZ),
            "theme": "default",
            "layout": "dashboard",
            "calendar_view": "agenda",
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
        },
        {
            "filename": "fb-dashboard-grid.png",
            "now": datetime(2026, 12, 29, 11, 42, tzinfo=TZ),
            "theme": "default",
            "layout": "dashboard",
            "calendar_view": "grid",
            "grid_weeks": 3,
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
        },
        {
            "filename": "fb-dashboard-amber.png",
            "now": datetime(2026, 12, 27, 19, 15, tzinfo=TZ),
            "theme": "amber",
            "layout": "dashboard",
            "calendar_view": "agenda",
            "clock_24h": False,
            "dimmed": False,
            "units": "imperial",
            "location": "Portland, OR",
            "code": 0,
            "temp": 48.0,
            "feels": 45.0,
            "humidity": 58,
            "wind": 5.0,
            "is_day": True,
        },
        {
            "filename": "fb-bedroom-default.png",
            "now": datetime(2026, 12, 29, 6, 42, tzinfo=TZ),
            "theme": "default",
            "layout": "bedroom",
            "clock_24h": False,
            "dimmed": False,
            "units": "imperial",
            "location": "Seattle, WA",
            "code": 71,
            "temp": 33.0,
            "feels": 29.0,
            "humidity": 82,
            "wind": 5.0,
            "is_day": True,
        },
        {
            "filename": "fb-bedroom-crimson.png",
            "now": datetime(2026, 12, 29, 23, 18, tzinfo=TZ),
            "theme": "crimson",
            "layout": "bedroom",
            "clock_24h": False,
            "dimmed": False,
            "units": "imperial",
            "location": "Seattle, WA",
            "code": 0,
            "temp": 41.0,
            "feels": 38.0,
            "humidity": 74,
            "wind": 4.0,
            "is_day": False,
        },
    ]

    for spec in fb_specs:
        now = spec["now"]
        layout = spec["layout"]
        cal_view = spec.get("calendar_view", "agenda")
        grid_weeks = spec.get("grid_weeks", 3)
        cfg = AppConfig(
            timezone="America/Los_Angeles",
            display=DisplayConfig(
                clock_24h=spec["clock_24h"],
                theme=spec["theme"],
                layout=layout,
                renderer="fb",
                ambient="weather",
            ),
            weather=WeatherConfig(
                location_name=spec["location"],
                units=spec["units"],
            ),
            calendar=CalendarConfig(
                enabled=layout != "bedroom",
                days_ahead=10,
                view=cal_view,
                grid_weeks=grid_weeks,
                feeds=(
                    CalendarFeedConfig("Personal", "https://example.com/personal.ics", "cyan"),
                    CalendarFeedConfig("Family", "https://example.com/family.ics", "green"),
                    CalendarFeedConfig("Work", "https://example.com/work.ics", "yellow"),
                    CalendarFeedConfig("Home", "https://example.com/home.ics", "magenta"),
                ),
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
            calendar=_sample_calendar(now) if layout != "bedroom" else None,
            weather_error=None,
            calendar_error=None,
            refreshing_weather=False,
            refreshing_calendar=False,
            todoist=make_demo_todoist(TZ, now=now) if layout != "bedroom" else None,
        )
        ui_state = UIRuntimeState(
            theme=spec["theme"],
            layout=layout,
            calendar_view=cal_view,
            ambient="weather",
            dim_override=True if spec["dimmed"] else None,
            show_status_bar=False,
            demo=False,
        )
        img = render_framebuffer_image(1920, 1080, state, cfg, now, ui_state, t_seconds=12.65)
        # Save clean 1440x810 preview for crisp GitHub README rendering and compact file size
        preview = img.resize((1440, 810), Image.Resampling.LANCZOS)
        out_path = OUT_DIR / spec["filename"]
        preview.save(out_path, format="PNG", optimize=True)
        print(f"Wrote {out_path.relative_to(REPO_ROOT)} ({out_path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    generate_all()

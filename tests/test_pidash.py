"""Unit and integration tests for pidash."""

from __future__ import annotations

import os
import pty
import select
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pidash.cache import load_json_cache, save_json_cache
from pidash.cli import main as cli_main
from pidash.config import AppConfig, CalendarConfig, CalendarFeedConfig, load_config, parse_config_dict
from pidash.ical import fetch_calendars, make_demo_calendar, parse_ics_events
from pidash.state import DashboardState
from pidash.ui import TextBufferCanvas, UIRuntimeState, is_in_dim_window, render_dashboard
from pidash.weather import make_demo_weather, parse_open_meteo_response


TZ_LA = ZoneInfo("America/Los_Angeles")


def test_config_toml_loading(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
[general]
timezone = "America/Los_Angeles"
cache_dir = "/tmp/pidash-test-cache"

[display]
clock_24h = true
theme = "amber"
dim_start_hour = 22
dim_end_hour = 6
kiosk_mode = true

[weather]
location_name = "Portland, OR"
latitude = 45.5152
longitude = -122.6784
units = "metric"
forecast_days = 7

[calendar]
days_ahead = 14
[[calendar.feeds]]
name = "Home"
url = "/tmp/home.ics"
color = "green"
""",
        encoding="utf-8",
    )
    cfg, found = load_config(cfg_file)
    assert found == cfg_file
    assert cfg.timezone == "America/Los_Angeles"
    assert cfg.display.clock_24h is True
    assert cfg.display.theme == "amber"
    assert cfg.display.dim_start_hour == 22
    assert cfg.display.dim_end_hour == 6
    assert cfg.display.kiosk_mode is True
    assert cfg.weather.units == "metric"
    assert cfg.weather.forecast_days == 7
    assert len(cfg.calendar.feeds) == 1
    assert cfg.calendar.feeds[0].name == "Home"
    assert cfg.calendar.feeds[0].color == "green"


def test_config_utf8_bom_loading(tmp_path: Path) -> None:
    """Configs written with a UTF-8 BOM (Windows PowerShell 5.1 / Notepad) must parse cleanly."""
    bom_toml = tmp_path / "bom.toml"
    bom_toml.write_bytes(b"\xef\xbb\xbf# comment on line 1\n[calendar]\nview = \"grid\"\n")
    cfg, found = load_config(bom_toml)
    assert found == bom_toml
    assert cfg.calendar.view == "grid"

    bom_json = tmp_path / "bom.json"
    bom_json.write_bytes(b'\xef\xbb\xbf{"calendar": {"view": "grid"}}')
    cfg2, found2 = load_config(bom_json)
    assert found2 == bom_json
    assert cfg2.calendar.view == "grid"


def test_config_invalid_values_fallback_safely() -> None:
    cfg = parse_config_dict(
        {
            "display": {"theme": "unknown_theme"},
            "weather": {"units": "kelvin", "forecast_days": 99},
            "calendar": {"feeds": [{"name": "Test", "url": "https://example.com/a.ics", "color": "chartreuse"}]},
        }
    )
    assert cfg.display.theme == "default"
    assert cfg.weather.units == "imperial"
    assert cfg.weather.forecast_days == 7
    assert cfg.calendar.feeds[0].color == "cyan"


def test_atomic_cache_roundtrip(tmp_path: Path) -> None:
    save_json_cache(tmp_path, "sample.json", {"temp": 52, "city": "Seattle"})
    loaded = load_json_cache(tmp_path, "sample.json")
    assert loaded == {"temp": 52, "city": "Seattle"}
    assert load_json_cache(tmp_path, "missing.json") is None


def test_open_meteo_parser() -> None:
    payload = {
        "current": {
            "temperature_2m": 51.4,
            "apparent_temperature": 48.2,
            "relative_humidity_2m": 67,
            "wind_speed_10m": 8.6,
            "weather_code": 61,
            "is_day": 1,
        },
        "daily": {
            "time": ["2026-12-26", "2026-12-27"],
            "weather_code": [61, 0],
            "temperature_2m_max": [54.0, 50.0],
            "temperature_2m_min": [41.0, 36.0],
            "precipitation_probability_max": [80, 10],
            "sunrise": ["2026-12-26T07:56", "2026-12-27T07:56"],
            "sunset": ["2026-12-26T16:25", "2026-12-27T16:26"],
        },
        "hourly": {
            "time": ["2026-12-26T15:00", "2026-12-26T18:00"],
            "temperature_2m": [51.0, 47.0],
            "weather_code": [61, 3],
            "precipitation_probability": [75, 30],
        },
    }
    now = datetime(2026, 12, 26, 14, 0, tzinfo=TZ_LA)
    snap = parse_open_meteo_response(payload, "Seattle, WA", "imperial", 5, TZ_LA, fetched_at=now)
    assert snap.current.temperature == pytest.approx(51.4)
    assert snap.current.temp_unit == "°F"
    assert len(snap.daily) == 2
    assert snap.daily[0].sunrise == "07:56"
    assert snap.daily[0].sunset == "16:25"
    assert len(snap.hourly) == 2


def test_ical_parser_folding_tz_rrule_exdate_and_override() -> None:
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            # Folded summary, Windows timezone, weekly recurrence with EXDATE
            "BEGIN:VEVENT",
            "UID:standup-1",
            "DTSTART;TZID=\"Pacific Standard Time\":20261221T090000",
            "DURATION:PT30M",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR",
            "EXDATE;TZID=America/Los_Angeles:20261228T090000",
            "SUMMARY:Team Stand",
            " up\\, Daily",
            "LOCATION:Room 1\\nFloor 2",
            "END:VEVENT",
            # Override Wednesday Dec 30 occurrence to 10:00 AM
            "BEGIN:VEVENT",
            "UID:standup-1",
            "RECURRENCE-ID;TZID=America/Los_Angeles:20261230T090000",
            "DTSTART;TZID=America/Los_Angeles:20261230T100000",
            "DTEND;TZID=America/Los_Angeles:20261230T103000",
            "SUMMARY:Team Standup (Moved)",
            "END:VEVENT",
            # Yearly birthday starting decades ago (tests fast-forward!)
            "BEGIN:VEVENT",
            "UID:bday-1990",
            "DTSTART;VALUE=DATE:19901229",
            "RRULE:FREQ=YEARLY",
            "SUMMARY:Alex's Birthday",
            "END:VEVENT",
            # Monthly 1st Monday
            "BEGIN:VEVENT",
            "UID:monthly-1",
            "DTSTART;TZID=America/Los_Angeles:20260105T180000",
            "DTEND;TZID=America/Los_Angeles:20260105T190000",
            "RRULE:FREQ=MONTHLY;BYDAY=1MO",
            "SUMMARY:HOA Meeting",
            "END:VEVENT",
            # Cancelled event should be excluded
            "BEGIN:VEVENT",
            "UID:cancelled-1",
            "DTSTART:20261227T120000Z",
            "DTEND:20261227T130000Z",
            "STATUS:CANCELLED",
            "SUMMARY:Cancelled Lunch",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    win_start = datetime(2026, 12, 26, 0, 0, tzinfo=TZ_LA)
    win_end = win_start + timedelta(days=12)  # Dec 26 -> Jan 7

    events = parse_ics_events(ics, "Work", "yellow", win_start, win_end, TZ_LA)
    summaries_by_date = [(ev.start.strftime("%Y-%m-%d %H:%M"), ev.summary, ev.all_day) for ev in events]

    # Dec 28 standup was EXDATE'd; Dec 30 standup was moved to 10:00; Jan 1/4/6 remain at 09:00
    assert ("2026-12-28 09:00", "Team Standup, Daily", False) not in summaries_by_date
    assert ("2026-12-30 09:00", "Team Standup, Daily", False) not in summaries_by_date
    assert ("2026-12-30 10:00", "Team Standup (Moved)", False) in summaries_by_date
    assert ("2027-01-01 09:00", "Team Standup, Daily", False) in summaries_by_date
    # Yearly birthday fast-forwarded from 1990 -> Dec 29, 2026
    assert ("2026-12-29 00:00", "Alex's Birthday", True) in summaries_by_date
    # Monthly 1st Monday of Jan 2027 -> Jan 4, 2027
    assert ("2027-01-04 18:00", "HOA Meeting", False) in summaries_by_date
    # Cancelled event excluded
    assert all("Cancelled" not in ev.summary for ev in events)


def test_fetch_local_ics_file(tmp_path: Path) -> None:
    ics_path = tmp_path / "local.ics"
    ics_path.write_text(
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:local-1\nDTSTART;VALUE=DATE:20261227\nSUMMARY:Local Event\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    cal_cfg = CalendarConfig(
        enabled=True,
        days_ahead=7,
        feeds=(CalendarFeedConfig(name="Local", url=str(ics_path), color="cyan"),),
    )
    snap = fetch_calendars(cal_cfg, TZ_LA, tmp_path / "cache", now=datetime(2026, 12, 26, 12, 0, tzinfo=TZ_LA))
    assert not snap.stale
    assert len(snap.events) == 1
    assert snap.events[0].summary == "Local Event"


def test_dim_window_logic() -> None:
    # Overnight wrap 22:00 -> 06:00
    assert is_in_dim_window(datetime(2026, 12, 26, 23, 0, tzinfo=TZ_LA), 22, 6) is True
    assert is_in_dim_window(datetime(2026, 12, 26, 3, 0, tzinfo=TZ_LA), 22, 6) is True
    assert is_in_dim_window(datetime(2026, 12, 26, 12, 0, tzinfo=TZ_LA), 22, 6) is False
    assert is_in_dim_window(datetime(2026, 12, 26, 6, 0, tzinfo=TZ_LA), 22, 6) is False
    # Daytime window 9 -> 17
    assert is_in_dim_window(datetime(2026, 12, 26, 10, 0, tzinfo=TZ_LA), 9, 17) is True
    assert is_in_dim_window(datetime(2026, 12, 26, 20, 0, tzinfo=TZ_LA), 9, 17) is False


@pytest.mark.parametrize("cols,rows", [(40, 10), (44, 12), (80, 24), (120, 33), (160, 48)])
def test_render_dashboard_across_terminal_sizes(cols: int, rows: int) -> None:
    cfg = AppConfig()
    now = datetime(2026, 12, 26, 14, 30, tzinfo=TZ_LA)
    state = DashboardState(
        weather=make_demo_weather(TZ_LA),
        calendar=make_demo_calendar(TZ_LA),
        weather_error=None,
        calendar_error=None,
        refreshing_weather=False,
        refreshing_calendar=False,
    )
    canvas = TextBufferCanvas(height=rows, width=cols)
    ui_state = UIRuntimeState(demo=True)
    render_dashboard(canvas, state, cfg, now, ui_state)
    rendered = canvas.to_string()
    lines = rendered.splitlines()
    assert len(lines) == rows
    assert all(len(line) == cols for line in lines)
    if cols >= 80 and rows >= 24:
        assert "UPCOMING CALENDAR" in rendered
        assert "FORECAST" in rendered
        assert "Seattle, WA" in rendered


@pytest.mark.parametrize("clock_style", ["sleek", "block", "compact"])
@pytest.mark.parametrize("border_style", ["minimal", "rounded", "box"])
def test_render_clock_and_border_styles(clock_style: str, border_style: str) -> None:
    cfg = AppConfig()
    now = datetime(2026, 12, 26, 14, 30, tzinfo=TZ_LA)
    state = DashboardState(
        weather=make_demo_weather(TZ_LA),
        calendar=make_demo_calendar(TZ_LA),
        weather_error=None,
        calendar_error=None,
        refreshing_weather=False,
        refreshing_calendar=False,
    )
    canvas = TextBufferCanvas(height=33, width=120)
    ui_state = UIRuntimeState(demo=True, clock_style=clock_style, border_style=border_style)
    render_dashboard(canvas, state, cfg, now, ui_state)
    rendered = canvas.to_string()
    assert len(rendered.splitlines()) == 33
    assert "UPCOMING CALENDAR" in rendered


def test_structured_scan_hero_temp_icons_and_calendar_hierarchy() -> None:
    from pidash.art import get_colored_weather_icon, render_medium_temp
    from pidash.models import CalendarEvent, CalendarSnapshot

    # Hero 3-row temperature handles positive, single-digit, negative, and ASCII
    assert len(render_medium_temp(52)) == 3
    assert len(render_medium_temp(-4, ascii_only=True)) == 3
    assert len(render_medium_temp(103)) == 3

    # Multi-color weather icons emit 4 rows of (text, style) segments
    for kind in ("clear", "clear_night", "partly_cloudy", "rain", "storm", "snow"):
        rows = get_colored_weather_icon(kind)
        assert len(rows) == 4
        assert all(isinstance(seg, tuple) and len(seg) == 2 for row in rows for seg in row)

    # Render with past, active NOW, upcoming, and all-day events
    now = datetime(2026, 12, 27, 11, 42, tzinfo=TZ_LA)
    today = now.date()
    cal = CalendarSnapshot(
        fetched_at=now,
        events=(
            CalendarEvent("a1", "Winter Break", datetime(2026, 12, 27, 0, 0, tzinfo=TZ_LA), datetime(2026, 12, 28, 0, 0, tzinfo=TZ_LA), True, "Family", "green"),
            CalendarEvent("p1", "Morning Coffee", datetime(2026, 12, 27, 9, 0, tzinfo=TZ_LA), datetime(2026, 12, 27, 10, 0, tzinfo=TZ_LA), False, "Personal", "cyan"),
            CalendarEvent("n1", "Farmers Market", datetime(2026, 12, 27, 11, 0, tzinfo=TZ_LA), datetime(2026, 12, 27, 12, 30, tzinfo=TZ_LA), False, "Personal", "cyan", "Ballard Ave"),
            CalendarEvent("u1", "Family Dinner", datetime(2026, 12, 27, 18, 30, tzinfo=TZ_LA), datetime(2026, 12, 27, 20, 30, tzinfo=TZ_LA), False, "Family", "green"),
        ),
        feed_names=(("Personal", "cyan"), ("Family", "green")),
    )
    state = DashboardState(make_demo_weather(TZ_LA), cal, None, None, False, False)
    canvas = TextBufferCanvas(height=33, width=120)
    render_dashboard(canvas, state, AppConfig(), now, UIRuntimeState(demo=True))
    rendered = canvas.to_string()
    assert "48m left" in rendered
    assert "Until 12:30p" in rendered
    assert "◆ Winter Break" in rendered
    assert "in 6h 48m" in rendered
    assert "CONDITIONS" in rendered
    assert "5-DAY FORECAST" in rendered


def test_bedroom_layout_rendering_and_cli(capsys: pytest.CaptureFixture[str]) -> None:
    from pidash.art import get_large_colored_weather_icon, render_huge_clock, render_large_temp

    assert len(render_huge_clock("06:42")) == 9
    assert len(render_huge_clock("23:18", ascii_only=True)) == 9
    assert len(render_large_temp(47)) == 5
    assert len(render_large_temp(-5, ascii_only=True)) == 5
    for kind in ("clear", "clear_night", "partly_cloudy", "rain", "storm", "snow"):
        assert len(get_large_colored_weather_icon(kind)) == 6

    # Even if calendar events are present in state, bedroom layout must NEVER display them
    now = datetime(2026, 12, 29, 6, 42, tzinfo=TZ_LA)
    state = DashboardState(make_demo_weather(TZ_LA), make_demo_calendar(TZ_LA), None, None, False, False)
    for cols, rows in ((80, 24), (120, 33), (160, 48)):
        canvas = TextBufferCanvas(height=rows, width=cols)
        ui_state = UIRuntimeState(layout="bedroom", theme="crimson", show_status_bar=False)
        render_dashboard(canvas, state, AppConfig(), now, ui_state)
        rendered = canvas.to_string()
        assert len(rendered.splitlines()) == rows
        assert "UPCOMING CALENDAR" not in rendered
        assert "Farmers Market" not in rendered
        assert "Tuesday, December 29" in rendered
        assert "Partly Cloudy" in rendered

    # CLI --bedroom --theme crimson --render-once works cleanly
    rc = cli_main(["--demo", "--bedroom", "--theme", "crimson", "--render-once", "--cols", "120", "--rows", "33"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "UPCOMING CALENDAR" not in out
    assert "Seattle, WA" in out

    # Config defaults show_status_bar=False for bedroom layout
    cfg = parse_config_dict({"display": {"layout": "bedroom", "theme": "crimson"}})
    assert cfg.display.layout == "bedroom"
    assert cfg.display.theme == "crimson"
    assert cfg.display.show_status_bar is False


def test_framebuffer_encoding_and_rendering(tmp_path: Path) -> None:
    pytest.importorskip("PIL")
    from pidash.fb import FramebufferInfo, encode_image_for_fb, render_framebuffer_image

    now = datetime(2026, 12, 27, 11, 42, tzinfo=TZ_LA)
    state = DashboardState(make_demo_weather(TZ_LA), make_demo_calendar(TZ_LA), None, None, False, False)

    # Render both dashboard and bedroom across multiple resolutions & themes
    for layout, theme, dims in (
        ("dashboard", "default", (1920, 1080)),
        ("dashboard", "amber", (1280, 720)),
        ("bedroom", "crimson", (1920, 1080)),
        ("bedroom", "default", (800, 480)),
    ):
        ui_state = UIRuntimeState(layout=layout, theme=theme, show_status_bar=False)
        img = render_framebuffer_image(dims[0], dims[1], state, AppConfig(), now, ui_state)
        assert img.size == dims
        assert img.mode == "RGB"

    # Test 32-bit BGRX, 32-bit RGBX with stride padding, 24-bit BGR, and 16-bit RGB565 encoders
    small = render_framebuffer_image(32, 16, state, AppConfig(), now, UIRuntimeState(layout="bedroom"))
    raw_bgra = encode_image_for_fb(small, FramebufferInfo(32, 16, 32, 32 * 4, red_offset=16, green_offset=8, blue_offset=0))
    assert len(raw_bgra) == 32 * 16 * 4

    raw_padded = encode_image_for_fb(small, FramebufferInfo(32, 16, 32, 36 * 4, red_offset=0, green_offset=8, blue_offset=16))
    assert len(raw_padded) == 36 * 4 * 16

    raw_24 = encode_image_for_fb(small, FramebufferInfo(32, 16, 24, 32 * 3, red_offset=16, green_offset=8, blue_offset=0))
    assert len(raw_24) == 32 * 16 * 3

    raw_565 = encode_image_for_fb(small, FramebufferInfo(32, 16, 16, 32 * 2, red_offset=11, green_offset=5, blue_offset=0))
    assert len(raw_565) == 32 * 16 * 2

    # End-to-end CLI --output-png (both ambient on & off)
    out_png = tmp_path / "preview.png"
    rc = cli_main(["--demo", "--bedroom", "--theme", "crimson", "--ambient", "weather", "--output-png", str(out_png), "--fb-size", "1280x720"])
    assert rc == 0
    assert out_png.is_file()
    assert out_png.stat().st_size > 1024

    # Verify WeatherAmbientEngine animates cleanly across every weather condition
    from pidash.ambient import WeatherAmbientEngine
    from pidash.fb import compose_framebuffer_frame, render_ui_overlay_rgba

    eng = WeatherAmbientEngine()
    overlay, pal, dimmed = render_ui_overlay_rgba(320, 180, state, AppConfig(), now, UIRuntimeState(layout="bedroom"))
    for kind in ("clear", "clear_night", "partly_cloudy", "cloudy", "fog", "drizzle", "rain", "snow", "storm"):
        f0 = compose_framebuffer_frame(overlay, pal, kind, eng, 0.0, dimmed, True)
        f1 = compose_framebuffer_frame(overlay, pal, kind, eng, 1.5, dimmed, True)
        assert f0.size == (320, 180)
        assert f0.tobytes() != f1.tobytes()


def test_ambient_config_parsing() -> None:
    cfg = parse_config_dict({"display": {"ambient": "off", "ambient_fps": 4.0}})
    assert cfg.display.ambient == "off"
    assert cfg.display.ambient_fps == pytest.approx(4.0)
    cfg_clamped = parse_config_dict({"display": {"ambient": "bogus", "ambient_fps": 999}})
    assert cfg_clamped.display.ambient == "weather"
    assert cfg_clamped.display.ambient_fps == pytest.approx(15.0)


def test_calendar_grid_config_builder_and_curses(capsys: pytest.CaptureFixture[str]) -> None:
    from datetime import date

    from pidash.models import CalendarEvent
    from pidash.ui import build_calendar_grid

    # Config parsing + clamping for view, grid_weeks, week_start
    cfg = parse_config_dict({"calendar": {"view": "grid", "grid_weeks": 4, "week_start": "monday"}})
    assert cfg.calendar.view == "grid"
    assert cfg.calendar.grid_weeks == 4
    assert cfg.calendar.week_start == "monday"

    cfg_bad = parse_config_dict({"calendar": {"view": "weird", "grid_weeks": 99, "week_start": "tuesday"}})
    assert cfg_bad.calendar.view == "agenda"
    assert cfg_bad.calendar.grid_weeks == 5
    assert cfg_bad.calendar.week_start == "sunday"

    # Grid builder: Sunday vs Monday start & multi-day all-day spanning
    today = date(2026, 12, 29)  # Tuesday
    evs = [
        CalendarEvent(
            uid="span-1",
            summary="Winter Break",
            start=datetime(2026, 12, 29, 0, 0, tzinfo=TZ_LA),
            end=datetime(2026, 12, 31, 0, 0, tzinfo=TZ_LA),
            all_day=True,
            calendar_name="Family",
            color="green",
        ),
        CalendarEvent(
            uid="t-1",
            summary="New Year Brunch",
            start=datetime(2027, 1, 1, 10, 0, tzinfo=TZ_LA),
            end=datetime(2027, 1, 1, 11, 30, tzinfo=TZ_LA),
            all_day=False,
            calendar_name="Personal",
            color="cyan",
        ),
    ]
    sun_grid = build_calendar_grid(evs, today, weeks=3, week_start="sunday")
    assert len(sun_grid) == 3
    assert all(len(row) == 7 for row in sun_grid)
    assert sun_grid[0][0][0] == date(2026, 12, 27)  # Sunday
    assert sun_grid[0][2][0] == date(2026, 12, 29)  # Tuesday
    # Multi-day all-day event spans Tue Dec 29 and Wed Dec 30 (not Thu Dec 31)
    assert [e.summary for e in sun_grid[0][2][1]] == ["Winter Break"]
    assert [e.summary for e in sun_grid[0][3][1]] == ["Winter Break"]
    assert sun_grid[0][4][1] == []
    assert [e.summary for e in sun_grid[0][5][1]] == ["New Year Brunch"]

    mon_grid = build_calendar_grid(evs, today, weeks=2, week_start="monday")
    assert len(mon_grid) == 2
    assert mon_grid[0][0][0] == date(2026, 12, 28)  # Monday

    # Curses CLI --calendar-view grid --render-once
    rc = cli_main(["--demo", "--calendar-view", "grid", "--grid-weeks", "3", "--render-once", "--cols", "120", "--rows", "33"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "SUN" in out and "SAT" in out
    assert "v View" in out


def test_framebuffer_calendar_grid_rendering(tmp_path: Path) -> None:
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw
    from pidash.fb import _make_font, _wrap_text_px, find_font_pair, render_framebuffer_image

    # Word wrapping respects distinct line-0 vs continuation pixel widths and max_lines cap
    probe = Image.new("RGB", (400, 100))
    draw = ImageDraw.Draw(probe)
    reg_path, _ = find_font_pair()
    font = _make_font(reg_path, 16)
    wrapped = _wrap_text_px(draw, "Flight to Portland (Alaska Airlines AS 2140)", font, 140, 210, max_lines=3)
    assert len(wrapped) >= 2
    assert "Flight" in wrapped[0]
    assert "2140)" in wrapped[-1]
    capped = _wrap_text_px(draw, "One two three four five six seven eight nine ten eleven twelve", font, 100, 100, max_lines=2)
    assert len(capped) == 2
    assert capped[-1].endswith("…")

    now = datetime(2026, 12, 29, 11, 42, tzinfo=TZ_LA)
    state = DashboardState(make_demo_weather(TZ_LA), make_demo_calendar(TZ_LA), None, None, False, False)
    for weeks in (2, 3, 4, 5):
        for week_start in ("sunday", "monday"):
            cfg = AppConfig(calendar=CalendarConfig(view="grid", grid_weeks=weeks, week_start=week_start))
            img = render_framebuffer_image(1920, 1080, state, cfg, now, UIRuntimeState(calendar_view="grid"))
            assert img.size == (1920, 1080)

    out_png = tmp_path / "grid.png"
    rc = cli_main(
        [
            "--demo",
            "--calendar-view",
            "grid",
            "--grid-weeks",
            "3",
            "--output-png",
            str(out_png),
            "--fb-size",
            "1280x720",
        ]
    )
    assert rc == 0
    assert out_png.is_file()
    assert out_png.stat().st_size > 1024


def test_window_renderer_and_windows_support(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from pidash import cli as cli_mod
    from pidash.config import default_config_paths
    from pidash.fb import _platform_font_candidates
    from pidash.window import WindowRunner

    # 1. Config parses renderer="window" and checks %APPDATA%\pidash\config.toml
    cfg = parse_config_dict({"display": {"renderer": "window"}})
    assert cfg.display.renderer == "window"

    fake_appdata = tmp_path / "AppData" / "Roaming"
    monkeypatch.setenv("APPDATA", str(fake_appdata))
    paths = default_config_paths()
    assert (fake_appdata / "pidash" / "config.toml") in paths

    # 2. Windows font candidates prioritize Segoe UI from %WINDIR%\Fonts
    fake_win = tmp_path / "Windows"
    monkeypatch.setenv("WINDIR", str(fake_win))
    reg_cands = _platform_font_candidates(bold=False)
    bold_cands = _platform_font_candidates(bold=True)
    assert reg_cands[0].endswith("segoeui.ttf")
    assert bold_cands[0].endswith("segoeuib.ttf")

    # 3. Auto-renderer selects "window" on Windows when window backend is available
    monkeypatch.setattr(cli_mod, "can_use_framebuffer", lambda *_a, **_kw: False)
    monkeypatch.setattr(cli_mod, "can_use_window", lambda: True)
    assert cli_mod._resolve_renderer("auto", "/dev/fb0", platform="win32") == "window"
    assert cli_mod._resolve_renderer("auto", "/dev/fb0", platform="darwin") == "window"

    # 4. WindowRunner keyboard controls & kiosk mode behavior (no display required)
    runner = WindowRunner(AppConfig(), TZ_LA, demo=True, fullscreen=True)
    assert runner._handle_key("v", "v") == "redraw"
    assert runner._ui_state.calendar_view == "grid"
    assert runner._handle_key("v", "v") == "redraw"
    assert runner._ui_state.calendar_view == "agenda"
    assert runner._handle_key("t", "t") == "redraw"
    assert runner._ui_state.theme == "amber"
    assert runner._handle_key("l", "l") == "redraw"
    assert runner._ui_state.layout == "bedroom"
    assert runner._handle_key("a", "a") == "redraw"
    assert runner._ui_state.ambient == "off"
    assert runner._handle_key("d", "d") == "redraw"
    assert runner._ui_state.dim_override is True
    assert runner._handle_key("F11", "") == "toggle_fullscreen"
    assert runner._fullscreen is False
    assert runner._handle_key("F11", "") == "toggle_fullscreen"
    assert runner._fullscreen is True
    # Escape exits fullscreen first, then quits when windowed
    assert runner._handle_key("Escape", "") == "toggle_fullscreen"
    assert runner._fullscreen is False
    assert runner._handle_key("Escape", "") == "quit"
    assert runner._should_exit is True

    # Kiosk mode ignores q and Escape
    kiosk_cfg = parse_config_dict({"display": {"kiosk_mode": True}})
    kiosk_runner = WindowRunner(kiosk_cfg, TZ_LA, demo=True, fullscreen=True)
    assert kiosk_runner._handle_key("q", "q") is None
    assert kiosk_runner._handle_key("Escape", "") is None
    assert kiosk_runner._should_exit is False


def test_todoist_parsing_fetching_and_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from datetime import date

    from pidash import todoist as td_mod
    from pidash.config import TodoistConfig

    # 1. Config parsing + TODOIST_API_TOKEN env fallback + display.font_scale clamping
    monkeypatch.setenv("TODOIST_API_TOKEN", "env-secret-token")
    cfg = parse_config_dict(
        {
            "display": {"font_scale": 1.25},
            "todoist": {"filter": "#Kitchen", "title": "Kitchen", "max_tasks": 8, "refresh_minutes": 3},
        }
    )
    assert cfg.display.font_scale == pytest.approx(1.25)
    assert cfg.todoist.api_token == "env-secret-token"
    assert cfg.todoist.filter == "#Kitchen"
    assert cfg.todoist.title == "Kitchen"
    assert cfg.todoist.max_tasks == 8

    cfg_clamp = parse_config_dict({"display": {"font_scale": 9.9}})
    assert cfg_clamp.display.font_scale == pytest.approx(1.6)

    # 2. Task sorting: overdue first, then due date ascending, then priority 4->1; skips completed
    today = date(2027, 1, 2)
    raw_items = [
        {"id": "1", "content": "Tomorrow low", "priority": 1, "due": {"date": "2027-01-03"}},
        {"id": "2", "content": "Today normal", "priority": 1, "due": {"date": "2027-01-02"}},
        {"id": "3", "content": "Today urgent", "priority": 4, "due": {"date": "2027-01-02"}},
        {"id": "4", "content": "Overdue bill", "priority": 2, "due": {"date": "2027-01-01"}},
        {"id": "5", "content": "Already done", "priority": 4, "checked": True, "due": {"date": "2027-01-02"}},
    ]
    tasks = td_mod.parse_todoist_tasks(raw_items, today=today, max_tasks=10)
    assert [t.content for t in tasks] == ["Overdue bill", "Today urgent", "Today normal", "Tomorrow low"]
    assert tasks[0].is_overdue is True and tasks[0].due_label == "Overdue"
    assert tasks[1].due_label == "Today" and tasks[1].priority == 4
    assert tasks[3].due_label == "Tomorrow"

    # 3. API v1 paginated fetch + offline cache fallback on failure
    pages = [
        ([{"id": "a", "content": "YNAB", "priority": 3, "due": {"date": "2027-01-02"}}], "cursor-2"),
        ([{"id": "b", "content": "Dog bath", "priority": 1, "due": {"date": "2027-01-02"}}], None),
    ]
    seen_urls: list[str] = []

    def fake_fetch(url: str, token: str, timeout: float = 12.0):
        seen_urls.append(url)
        assert token == "tok-123"
        return pages.pop(0)

    monkeypatch.setattr(td_mod, "_fetch_api_page", fake_fetch)
    td_cfg = TodoistConfig(enabled=True, api_token="tok-123", filter="today | overdue", max_tasks=10)
    now = datetime(2027, 1, 2, 7, 19, tzinfo=TZ_LA)
    snap = td_mod.fetch_todoist_tasks(td_cfg, TZ_LA, tmp_path / "cache", now=now)
    assert not snap.stale and snap.error is None
    assert [t.content for t in snap.tasks] == ["YNAB", "Dog bath"]
    assert "/api/v1/tasks/filter?" in seen_urls[0]
    assert "cursor=cursor-2" in seen_urls[1]

    # Simulate network failure -> serves stale tasks from disk cache
    def fail_fetch(url: str, token: str, timeout: float = 12.0):
        raise OSError("offline")

    monkeypatch.setattr(td_mod, "_fetch_api_page", fail_fetch)
    stale_snap = td_mod.fetch_todoist_tasks(td_cfg, TZ_LA, tmp_path / "cache", now=now)
    assert stale_snap.stale is True
    assert stale_snap.error is not None
    assert [t.content for t in stale_snap.tasks] == ["YNAB", "Dog bath"]


def test_cli_check_config_and_render_once(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["--check-config"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "pidash" in out

    rc2 = cli_main(["--demo", "--render-once", "--cols", "100", "--rows", "28"])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "UPCOMING CALENDAR" in out2


def test_live_curses_pty_under_term_linux() -> None:
    """Spawn the real curses UI inside a PTY with TERM=linux (like Pi tty1), interact, and exit cleanly."""
    master_fd, slave_fd = pty.openpty()
    env = os.environ.copy()
    env["TERM"] = "linux"
    env["COLUMNS"] = "120"
    env["LINES"] = "33"
    proc = subprocess.Popen(
        [sys.executable, "-m", "pidash", "--demo"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=env,
        close_fds=True,
    )
    os.close(slave_fd)
    collected = bytearray()
    try:
        # Let curses draw its initial frame
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master_fd], [], [], 0.1)
            if ready:
                chunk = os.read(master_fd, 4096)
                if chunk:
                    collected.extend(chunk)
                if b"UPCOMING CALENDAR" in collected:
                    break
        assert b"UPCOMING CALENDAR" in collected
        # Cycle theme ('t'), toggle grid view ('v'), bedroom ('l'), clock ('c'), border ('b'), dim ('d'), help ('?'), quit ('q')
        os.write(master_fd, b"tvlcbd?q")
        wait_deadline = time.monotonic() + 4.0
        while proc.poll() is None and time.monotonic() < wait_deadline:
            ready, _, _ = select.select([master_fd], [], [], 0.05)
            if ready:
                try:
                    os.read(master_fd, 8192)
                except OSError:
                    break
        rc = proc.wait(timeout=1.0)
        assert rc == 0
    finally:
        os.close(master_fd)
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=3.0)


def test_live_curses_kiosk_sigterm() -> None:
    """Verify --kiosk ignores 'q' and shuts down cleanly on SIGTERM (systemd stop)."""
    master_fd, slave_fd = pty.openpty()
    env = os.environ.copy()
    env["TERM"] = "linux"
    env["COLUMNS"] = "120"
    env["LINES"] = "33"
    proc = subprocess.Popen(
        [sys.executable, "-m", "pidash", "--demo", "--kiosk"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=env,
        close_fds=True,
    )
    os.close(slave_fd)
    try:
        time.sleep(0.4)
        os.write(master_fd, b"q")
        time.sleep(0.3)
        # Must still be running despite 'q'
        assert proc.poll() is None
        # SIGTERM must exit cleanly with code 0
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=4.0)
        assert rc == 0
    finally:
        os.close(master_fd)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)


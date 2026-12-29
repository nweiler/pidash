"""Command-line interface for pidash."""

from __future__ import annotations

import argparse
import dataclasses
import sys
from datetime import datetime

from . import __version__
from .config import VALID_BORDER_STYLES, VALID_CLOCK_STYLES, VALID_LAYOUTS, VALID_THEMES, load_config
from .ical import fetch_calendars, make_demo_calendar
from .models import resolve_timezone
from .state import DashboardState
from .ui import DashboardRunner, TextBufferCanvas, UIRuntimeState, render_dashboard
from .weather import fetch_weather, make_demo_weather


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pidash",
        description="Lightweight curses wall dashboard for Raspberry Pi OS Lite (multi-user.target).",
    )
    parser.add_argument("-c", "--config", metavar="PATH", help="Path to TOML or JSON configuration file")
    parser.add_argument("--demo", action="store_true", help="Run with built-in sample weather and calendar data")
    parser.add_argument("--kiosk", action="store_true", help="Kiosk mode: disable 'q' exit key (use SIGTERM/Ctrl+C)")
    parser.add_argument("--ascii", action="store_true", help="Use pure ASCII characters instead of Unicode box drawing")
    parser.add_argument("--theme", choices=VALID_THEMES, help="Override color theme")
    parser.add_argument("--layout", choices=VALID_LAYOUTS, help="Layout mode: 'dashboard' or 'bedroom' (clock + weather only)")
    parser.add_argument("--bedroom", action="store_true", help="Shortcut for --layout bedroom (huge clock + huge weather, no calendar)")
    parser.add_argument("--clock-style", choices=VALID_CLOCK_STYLES, help="Override clock digit style (sleek/block/compact)")
    parser.add_argument("--border-style", choices=VALID_BORDER_STYLES, help="Override layout frame style (minimal/rounded/box)")
    parser.add_argument("--check-config", action="store_true", help="Validate config and print summary, then exit")
    parser.add_argument(
        "--render-once",
        action="store_true",
        help="Render a single non-interactive frame to stdout (useful for SSH previews or testing)",
    )
    parser.add_argument("--cols", type=int, default=120, help="Width in columns for --render-once (default: 120)")
    parser.add_argument("--rows", type=int, default=33, help="Height in rows for --render-once (default: 33)")
    parser.add_argument("--version", action="version", version=f"pidash {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config, config_path = load_config(args.config)
    except Exception as exc:
        print(f"pidash: failed to load config: {exc}", file=sys.stderr)
        return 2

    chosen_layout = "bedroom" if args.bedroom else (args.layout if args.layout else config.display.layout)
    switched_to_bedroom = chosen_layout == "bedroom" and config.display.layout != "bedroom"
    show_status_bar = False if switched_to_bedroom else config.display.show_status_bar

    display = dataclasses.replace(
        config.display,
        layout=chosen_layout,
        show_status_bar=show_status_bar,
        kiosk_mode=True if args.kiosk else config.display.kiosk_mode,
        ascii_only=True if args.ascii else config.display.ascii_only,
        theme=args.theme if args.theme else config.display.theme,
        clock_style=args.clock_style if args.clock_style else config.display.clock_style,
        border_style=args.border_style if args.border_style else config.display.border_style,
    )
    config = dataclasses.replace(config, display=display)
    tz = resolve_timezone(config.timezone)

    if args.check_config:
        print(f"pidash {__version__}")
        print(f"Config file : {config_path or '(none — using defaults)'}")
        print(f"Timezone    : {config.timezone} -> {tz}")
        print(
            f"Display     : layout={config.display.layout}, theme={config.display.theme}, "
            f"clock={config.display.clock_style}, border={config.display.border_style}, "
            f"ascii_only={config.display.ascii_only}, kiosk={config.display.kiosk_mode}"
        )
        print(
            f"Weather     : enabled={config.weather.enabled}, location={config.weather.location_name!r}, "
            f"coords=({config.weather.latitude}, {config.weather.longitude}), units={config.weather.units}"
        )
        print(
            f"Calendars   : enabled={config.calendar.enabled and config.display.layout != 'bedroom'}, "
            f"feeds={len(config.calendar.feeds)}, days_ahead={config.calendar.days_ahead}"
        )
        for feed in config.calendar.feeds:
            print(f"  - {feed.name} ({feed.color}): {feed.url}")
        return 0

    if args.render_once:
        now = datetime.now(tz)
        want_cal = config.calendar.enabled and config.display.layout != "bedroom"
        if args.demo:
            wx = make_demo_weather(tz, units=config.weather.units, location_name=config.weather.location_name)
            cal = make_demo_calendar(tz) if want_cal else None
            wx_err, cal_err = None, None
        else:
            wx, wx_err = None, None
            cal, cal_err = None, None
            if config.weather.enabled:
                try:
                    wx = fetch_weather(config.weather, tz, config.cache_dir)
                    wx_err = wx.error
                except Exception as exc:
                    wx_err = str(exc)
            if want_cal and config.calendar.feeds:
                try:
                    cal = fetch_calendars(config.calendar, tz, config.cache_dir, now=now)
                    cal_err = "; ".join(cal.errors) if cal.errors else None
                except Exception as exc:
                    cal_err = str(exc)
        state = DashboardState(
            weather=wx,
            calendar=cal,
            weather_error=wx_err,
            calendar_error=cal_err,
            refreshing_weather=False,
            refreshing_calendar=False,
        )
        ui_state = UIRuntimeState(
            theme=config.display.theme,
            layout=config.display.layout,
            clock_style=config.display.clock_style,
            border_style=config.display.border_style,
            show_status_bar=config.display.show_status_bar,
            demo=args.demo,
            config_path=config_path,
        )
        canvas = TextBufferCanvas(height=args.rows, width=args.cols)
        render_dashboard(canvas, state, config, now, ui_state)
        print(canvas.to_string())
        return 0

    runner = DashboardRunner(config=config, tz=tz, demo=args.demo, config_path=config_path)
    runner.run()
    return 0

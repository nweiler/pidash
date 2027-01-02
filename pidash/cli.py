"""Command-line interface for pidash."""

from __future__ import annotations

import argparse
import dataclasses
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .config import (
    VALID_AMBIENT_MODES,
    VALID_BORDER_STYLES,
    VALID_CALENDAR_VIEWS,
    VALID_CLOCK_STYLES,
    VALID_LAYOUTS,
    VALID_RENDERERS,
    VALID_THEMES,
    load_config,
)
from .fb import (
    HAS_PIL,
    FramebufferRunner,
    can_use_framebuffer,
    render_framebuffer_image,
)
from .ical import fetch_calendars, make_demo_calendar
from .models import resolve_timezone
from .state import DashboardState
from .todoist import fetch_todoist_tasks, make_demo_todoist
from .ui import HAS_CURSES, DashboardRunner, TextBufferCanvas, UIRuntimeState, render_dashboard
from .weather import fetch_weather, make_demo_weather
from .window import HAS_IMAGETK, HAS_TK, WindowRunner, can_use_window


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pidash",
        description="Lightweight wall & bedroom dashboard for Raspberry Pi (framebuffer/curses) and Windows/Desktop.",
    )
    parser.add_argument("-c", "--config", metavar="PATH", help="Path to TOML or JSON configuration file")
    parser.add_argument("--demo", action="store_true", help="Run with built-in sample weather, calendar, and Todoist data")
    parser.add_argument("--kiosk", action="store_true", help="Kiosk mode: disable 'q' exit key (use SIGTERM/Ctrl+C)")
    parser.add_argument("--ascii", action="store_true", help="Use pure ASCII characters in curses mode")
    parser.add_argument("--theme", choices=VALID_THEMES, help="Override color theme")
    parser.add_argument("--layout", choices=VALID_LAYOUTS, help="Layout mode: 'dashboard' or 'bedroom' (clock + weather only)")
    parser.add_argument("--bedroom", action="store_true", help="Shortcut for --layout bedroom (huge clock + huge weather, no calendar)")
    parser.add_argument("--calendar-view", choices=VALID_CALENDAR_VIEWS, help="Calendar view: 'agenda' (list) or 'grid' (7-day weekly blocks)")
    parser.add_argument("--grid-weeks", type=int, choices=(2, 3, 4, 5), help="Number of weeks to display in calendar grid view (default: 3)")
    parser.add_argument(
        "--font-scale",
        type=float,
        metavar="MULT",
        help="Scale UI typography for distance readability (e.g. 1.15 for larger text, range 0.75..1.6)",
    )
    parser.add_argument(
        "--renderer",
        choices=VALID_RENDERERS,
        help="Display backend: 'auto' (/dev/fb0 on Pi tty, native window on Windows/macOS, curses on SSH), 'fb', 'window', or 'curses'",
    )
    parser.add_argument(
        "--windowed",
        action="store_true",
        help="Start the native desktop window renderer in a resizable window instead of borderless fullscreen",
    )
    parser.add_argument("--ambient", choices=VALID_AMBIENT_MODES, help="Ambient background motion: 'weather' or 'off'")
    parser.add_argument("--fb-device", metavar="PATH", help="Linux framebuffer device path (default: /dev/fb0)")
    parser.add_argument("--clock-style", choices=VALID_CLOCK_STYLES, help="Override curses clock digit style (sleek/block/compact)")
    parser.add_argument("--border-style", choices=VALID_BORDER_STYLES, help="Override curses frame style (minimal/rounded/box)")
    parser.add_argument("--check-config", action="store_true", help="Validate config and print summary, then exit")
    parser.add_argument(
        "--render-once",
        action="store_true",
        help="Render a single non-interactive curses frame to stdout (useful for SSH previews or testing)",
    )
    parser.add_argument(
        "--output-png",
        metavar="PATH",
        help="Render a single TrueType framebuffer frame to a PNG file and exit",
    )
    parser.add_argument("--fb-size", default="1920x1080", help="Resolution WxH for --output-png or --windowed (default: 1920x1080)")
    parser.add_argument("--cols", type=int, default=120, help="Width in columns for --render-once (default: 120)")
    parser.add_argument("--rows", type=int, default=33, help="Height in rows for --render-once (default: 33)")
    parser.add_argument("--version", action="version", version=f"pidash {__version__}")
    return parser


def _parse_fb_size(spec: str) -> tuple[int, int]:
    try:
        w_s, h_s = spec.lower().split("x", 1)
        w, h = int(w_s), int(h_s)
        if w >= 320 and h >= 200:
            return w, h
    except ValueError:
        pass
    raise ValueError(f"Invalid --fb-size {spec!r}; expected WxH like 1920x1080")


def _load_snapshot_once(config, tz, demo: bool, now: datetime) -> DashboardState:
    want_cal = config.calendar.enabled and config.display.layout != "bedroom"
    want_todo = config.todoist.enabled and config.display.layout != "bedroom"
    if demo:
        wx = make_demo_weather(tz, units=config.weather.units, location_name=config.weather.location_name)
        cal = make_demo_calendar(tz) if want_cal else None
        todo = make_demo_todoist(tz, now=now) if want_todo else None
        return DashboardState(wx, cal, None, None, False, False, todoist=todo)

    wx, wx_err = None, None
    cal, cal_err = None, None
    todo, todo_err = None, None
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
    if want_todo and config.todoist.api_token.strip():
        try:
            todo = fetch_todoist_tasks(config.todoist, tz, config.cache_dir, now=now)
            todo_err = todo.error
        except Exception as exc:
            todo_err = str(exc)
    return DashboardState(wx, cal, wx_err, cal_err, False, False, todoist=todo, todoist_error=todo_err)


def _resolve_renderer(requested: str, fb_device: str, platform: str | None = None) -> str:
    plat = platform or sys.platform
    if requested == "curses":
        if not HAS_CURSES:
            raise RuntimeError("curses renderer is not available on this platform; use '--renderer window' instead")
        return "curses"
    if requested == "fb":
        if not HAS_PIL:
            raise RuntimeError("Framebuffer renderer requires Pillow (install via: sudo apt-get install python3-pil)")
        return "fb"
    if requested == "window":
        if not (HAS_PIL and HAS_IMAGETK):
            raise RuntimeError("Window renderer requires Pillow (install via: pip install pillow)")
        if not HAS_TK:
            raise RuntimeError("Window renderer requires Python tkinter")
        return "window"

    # Auto-detection: Linux console /dev/fb0 -> native desktop window on Windows/macOS -> curses fallback
    if can_use_framebuffer(fb_device, require_linux_console=True):
        return "fb"
    if plat in ("win32", "darwin"):
        if can_use_window():
            return "window"
        if not HAS_PIL:
            raise RuntimeError(
                "Desktop window renderer requires Pillow. Install with: pip install pillow tzdata"
            )
        if not HAS_TK:
            raise RuntimeError("Desktop window renderer requires Python tkinter")
    if HAS_CURSES:
        return "curses"
    if can_use_window():
        return "window"
    raise RuntimeError("No display backend available (install Pillow for '--renderer window')")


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
    requested_renderer = "window" if (args.windowed and not args.renderer) else (args.renderer if args.renderer else config.display.renderer)
    chosen_font_scale = (
        max(0.75, min(1.6, args.font_scale)) if args.font_scale is not None else config.display.font_scale
    )

    display = dataclasses.replace(
        config.display,
        layout=chosen_layout,
        renderer=requested_renderer,
        ambient=args.ambient if args.ambient else config.display.ambient,
        fb_device=args.fb_device if args.fb_device else config.display.fb_device,
        font_scale=chosen_font_scale,
        show_status_bar=show_status_bar,
        kiosk_mode=True if args.kiosk else config.display.kiosk_mode,
        ascii_only=True if args.ascii else config.display.ascii_only,
        theme=args.theme if args.theme else config.display.theme,
        clock_style=args.clock_style if args.clock_style else config.display.clock_style,
        border_style=args.border_style if args.border_style else config.display.border_style,
    )
    calendar_cfg = dataclasses.replace(
        config.calendar,
        view=args.calendar_view if args.calendar_view else config.calendar.view,
        grid_weeks=args.grid_weeks if args.grid_weeks else config.calendar.grid_weeks,
    )
    config = dataclasses.replace(config, display=display, calendar=calendar_cfg)
    tz = resolve_timezone(config.timezone)

    if args.check_config:
        fb_ready = can_use_framebuffer(config.display.fb_device, require_linux_console=False)
        win_ready = can_use_window()
        print(f"pidash {__version__}")
        print(f"Config file : {config_path or '(none — using defaults)'}")
        print(f"Timezone    : {config.timezone} -> {tz}")
        print(
            f"Display     : layout={config.display.layout}, renderer={config.display.renderer} "
            f"(pil={HAS_PIL}, fb_writable={fb_ready}, window_ready={win_ready}), "
            f"font_scale={config.display.font_scale:g}, "
            f"ambient={config.display.ambient}@{config.display.ambient_fps:g}fps, "
            f"theme={config.display.theme}, kiosk={config.display.kiosk_mode}"
        )
        print(
            f"Weather     : enabled={config.weather.enabled}, location={config.weather.location_name!r}, "
            f"coords=({config.weather.latitude}, {config.weather.longitude}), units={config.weather.units}"
        )
        print(
            f"Calendars   : enabled={config.calendar.enabled and config.display.layout != 'bedroom'}, "
            f"view={config.calendar.view} (grid_weeks={config.calendar.grid_weeks}, week_start={config.calendar.week_start}), "
            f"feeds={len(config.calendar.feeds)}, days_ahead={config.calendar.days_ahead}"
        )
        for feed in config.calendar.feeds:
            print(f"  - {feed.name} ({feed.color}): {feed.url}")
        token_status = "configured" if config.todoist.api_token.strip() else "not set"
        print(
            f"Todoist     : enabled={config.todoist.enabled and config.display.layout != 'bedroom'}, "
            f"token={token_status}, filter={config.todoist.filter!r}, max_tasks={config.todoist.max_tasks}"
        )
        return 0

    if args.output_png:
        try:
            fb_w, fb_h = _parse_fb_size(args.fb_size)
        except ValueError as exc:
            print(f"pidash: {exc}", file=sys.stderr)
            return 2
        now = datetime.now(tz)
        state = _load_snapshot_once(config, tz, demo=args.demo, now=now)
        ui_state = UIRuntimeState(
            theme=config.display.theme,
            layout=config.display.layout,
            calendar_view=config.calendar.view,
            ambient=config.display.ambient,
            clock_style=config.display.clock_style,
            border_style=config.display.border_style,
            show_status_bar=False,
            demo=args.demo,
            config_path=config_path,
        )
        img = render_framebuffer_image(fb_w, fb_h, state, config, now, ui_state)
        out_path = Path(args.output_png).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_path, format="PNG", optimize=True)
        print(f"Rendered {fb_w}x{fb_h} framebuffer preview to {out_path}")
        return 0

    if args.render_once:
        now = datetime.now(tz)
        state = _load_snapshot_once(config, tz, demo=args.demo, now=now)
        ui_state = UIRuntimeState(
            theme=config.display.theme,
            layout=config.display.layout,
            calendar_view=config.calendar.view,
            ambient=config.display.ambient,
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

    try:
        active_renderer = _resolve_renderer(config.display.renderer, config.display.fb_device)
    except RuntimeError as exc:
        print(f"pidash: {exc}", file=sys.stderr)
        return 2

    if active_renderer == "fb":
        runner = FramebufferRunner(config=config, tz=tz, demo=args.demo, config_path=config_path)
    elif active_renderer == "window":
        win_size = (1280, 720)
        if args.windowed and args.fb_size != "1920x1080":
            try:
                win_size = _parse_fb_size(args.fb_size)
            except ValueError as exc:
                print(f"pidash: {exc}", file=sys.stderr)
                return 2
        runner = WindowRunner(
            config=config,
            tz=tz,
            demo=args.demo,
            config_path=config_path,
            fullscreen=not args.windowed,
            window_size=win_size,
        )
    else:
        runner = DashboardRunner(config=config, tz=tz, demo=args.demo, config_path=config_path)
    runner.run()
    return 0

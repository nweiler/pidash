"""Cross-platform native fullscreen window renderer (Windows / macOS / Desktop Linux) for pidash.

Uses Python's built-in tkinter + Pillow (ImageTk) to render the exact same
anti-aliased TrueType dashboard and 6 FPS weather-reactive ambient backdrop
as the Linux /dev/fb0 framebuffer backend — with zero browser overhead.
"""

from __future__ import annotations

import ctypes
import os
import signal
import sys
import time
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from .ambient import WeatherAmbientEngine
from .config import (
    VALID_AMBIENT_MODES,
    VALID_CALENDAR_VIEWS,
    VALID_LAYOUTS,
    VALID_THEMES,
    AppConfig,
)
from .fb import (
    HAS_PIL,
    FBPalette,
    _current_weather_kind,
    compose_framebuffer_frame,
    render_ui_overlay_rgba,
)
from .state import DashboardStore
from .ui import UIRuntimeState, is_in_dim_window

try:
    import tkinter as tk

    HAS_TK = True
except ImportError:  # pragma: no cover
    tk = None  # type: ignore[assignment]
    HAS_TK = False

try:
    from PIL import Image, ImageTk

    HAS_IMAGETK = True
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageTk = None  # type: ignore[assignment]
    HAS_IMAGETK = False


# Win32 SetThreadExecutionState flags to keep kitchen monitor awake while running
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002


def can_use_window() -> bool:
    """Return True if tkinter + Pillow ImageTk are available and a desktop display exists."""
    if not (HAS_PIL and HAS_TK and HAS_IMAGETK):
        return False
    if sys.platform in ("win32", "darwin"):
        return True
    # Linux / BSD desktop: require an active display server and avoid SSH sessions
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _enable_windows_dpi_awareness() -> None:
    """Opt into native 1:1 physical pixels on Windows high-DPI displays (avoids blurry scaling)."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _set_windows_keep_awake(enable: bool) -> None:
    """Prevent Windows display sleep while pidash is open; restore normal power policy on exit."""
    if sys.platform != "win32":
        return
    try:
        flags = (_ES_CONTINUOUS | _ES_DISPLAY_REQUIRED | _ES_SYSTEM_REQUIRED) if enable else _ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


class WindowRunner:
    """Native fullscreen desktop renderer sharing the exact TrueType pipeline from pidash.fb."""

    def __init__(
        self,
        config: AppConfig,
        tz: tzinfo,
        demo: bool = False,
        config_path: Path | None = None,
        fullscreen: bool = True,
        window_size: tuple[int, int] = (1280, 720),
    ) -> None:
        self._config = config
        self._tz = tz
        self._store = DashboardStore(config=config, tz=tz, demo=demo)
        self._ambient = WeatherAmbientEngine()
        self._ui_state = UIRuntimeState(
            theme=config.display.theme,
            layout=config.display.layout,
            calendar_view=config.calendar.view,
            ambient=config.display.ambient,
            clock_style=config.display.clock_style,
            border_style=config.display.border_style,
            show_status_bar=False,
            demo=demo,
            config_path=config_path,
        )
        self._fullscreen = fullscreen
        self._window_size = (max(640, window_size[0]), max(360, window_size[1]))
        self._cur_size = self._window_size
        self._should_exit = False

        # Runtime Tk state (populated in run())
        self._root: Any = None
        self._label: Any = None
        self._photo: Any = None
        self._photo_size: tuple[int, int] | None = None
        self._cursor_after_id: str | None = None
        self._last_ui_sig: tuple[object, ...] | None = None
        self._cached_overlay: Any = None
        self._cached_pal: FBPalette | None = None
        self._cached_dimmed = False
        self._need_static_blit = True
        self._t0 = 0.0

    def _handle_key(self, keysym: str, char: str = "") -> str | None:
        """Process a keypress and return an action hint ('quit', 'toggle_fullscreen', 'redraw', or None)."""
        ks = keysym.lower()
        low = (char or keysym).lower()

        if ks == "f11":
            self._fullscreen = not self._fullscreen
            return "toggle_fullscreen"
        if ks == "escape":
            if self._fullscreen and not self._config.display.kiosk_mode:
                self._fullscreen = False
                return "toggle_fullscreen"
            if not self._fullscreen and not self._config.display.kiosk_mode:
                self._should_exit = True
                return "quit"
            return None

        if low == "q" and not self._config.display.kiosk_mode:
            self._should_exit = True
            return "quit"
        if low == "r":
            self._store.trigger_refresh()
            return "redraw"
        if low == "t":
            idx = VALID_THEMES.index(self._ui_state.theme) if self._ui_state.theme in VALID_THEMES else 0
            self._ui_state.theme = VALID_THEMES[(idx + 1) % len(VALID_THEMES)]
            return "redraw"
        if low == "l":
            idx = VALID_LAYOUTS.index(self._ui_state.layout) if self._ui_state.layout in VALID_LAYOUTS else 0
            self._ui_state.layout = VALID_LAYOUTS[(idx + 1) % len(VALID_LAYOUTS)]
            return "redraw"
        if low == "v":
            idx = (
                VALID_CALENDAR_VIEWS.index(self._ui_state.calendar_view)
                if self._ui_state.calendar_view in VALID_CALENDAR_VIEWS
                else 0
            )
            self._ui_state.calendar_view = VALID_CALENDAR_VIEWS[(idx + 1) % len(VALID_CALENDAR_VIEWS)]
            return "redraw"
        if low == "a":
            idx = (
                VALID_AMBIENT_MODES.index(self._ui_state.ambient)
                if self._ui_state.ambient in VALID_AMBIENT_MODES
                else 0
            )
            self._ui_state.ambient = VALID_AMBIENT_MODES[(idx + 1) % len(VALID_AMBIENT_MODES)]
            return "redraw"
        if low == "d":
            self._ui_state.dim_override = True if self._ui_state.dim_override is None else (not self._ui_state.dim_override)
            return "redraw"
        return None

    def run(self) -> None:
        if not HAS_PIL or not HAS_IMAGETK:
            raise RuntimeError("Window renderer requires Pillow (install via: pip install pillow)")
        if not HAS_TK:
            raise RuntimeError("Window renderer requires Python tkinter (included in standard Windows/macOS Python)")

        _enable_windows_dpi_awareness()
        _set_windows_keep_awake(True)

        prev_sigint = signal.getsignal(signal.SIGINT)
        prev_sigterm = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None

        def _request_stop(_signum: int, _frame: object) -> None:
            self._should_exit = True

        signal.signal(signal.SIGINT, _request_stop)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _request_stop)

        root = tk.Tk()
        self._root = root
        root.title("pidash")
        root.configure(bg="#0d1017")

        if self._fullscreen:
            sw = max(640, root.winfo_screenwidth())
            sh = max(360, root.winfo_screenheight())
            self._cur_size = (sw, sh)
            root.attributes("-fullscreen", True)
            root.configure(cursor="none")
        else:
            w, h = self._window_size
            self._cur_size = (w, h)
            root.geometry(f"{w}x{h}")

        label = tk.Label(root, bd=0, highlightthickness=0, bg="#0d1017")
        label.pack(fill="both", expand=True)
        self._label = label

        def _on_key(event: Any) -> None:
            action = self._handle_key(getattr(event, "keysym", ""), getattr(event, "char", ""))
            if action == "quit":
                self._close()
            elif action == "toggle_fullscreen":
                self._apply_fullscreen_state()
                self._invalidate_ui()
            elif action == "redraw":
                self._invalidate_ui()

        def _on_configure(event: Any) -> None:
            if event.widget is not root:
                return
            nw, nh = int(event.width), int(event.height)
            if nw >= 320 and nh >= 200 and (nw, nh) != self._cur_size:
                self._cur_size = (nw, nh)
                self._invalidate_ui()

        def _on_motion(_event: Any) -> None:
            if self._root is None:
                return
            self._root.configure(cursor="")
            if self._cursor_after_id is not None:
                try:
                    self._root.after_cancel(self._cursor_after_id)
                except Exception:
                    pass
            self._cursor_after_id = self._root.after(2500, self._hide_cursor)

        root.bind("<Key>", _on_key)
        root.bind("<Configure>", _on_configure)
        root.bind("<Motion>", _on_motion)
        root.protocol("WM_DELETE_WINDOW", self._close)

        self._store.start()
        self._t0 = time.monotonic()

        try:
            root.after(10, self._tick)
            root.mainloop()
        finally:
            self._store.stop()
            _set_windows_keep_awake(False)
            signal.signal(signal.SIGINT, prev_sigint)
            if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_sigterm)

    def _hide_cursor(self) -> None:
        self._cursor_after_id = None
        if self._root is not None and self._fullscreen:
            try:
                self._root.configure(cursor="none")
            except Exception:
                pass

    def _apply_fullscreen_state(self) -> None:
        if self._root is None:
            return
        self._root.attributes("-fullscreen", self._fullscreen)
        if self._fullscreen:
            self._root.configure(cursor="none")
            sw = max(640, self._root.winfo_screenwidth())
            sh = max(360, self._root.winfo_screenheight())
            self._cur_size = (sw, sh)
        else:
            self._root.configure(cursor="")
            w, h = self._window_size
            self._root.geometry(f"{w}x{h}")
            self._cur_size = (w, h)

    def _invalidate_ui(self) -> None:
        self._last_ui_sig = None
        self._need_static_blit = True

    def _close(self) -> None:
        self._should_exit = True
        if self._root is not None:
            try:
                self._root.quit()
                self._root.destroy()
            except Exception:
                pass
            self._root = None

    def _tick(self) -> None:
        if self._should_exit or self._root is None:
            self._close()
            return

        frame_start = time.monotonic()
        now = datetime.now(self._tz)
        state = self._store.snapshot()
        w, h = self._cur_size
        dimmed = (
            self._ui_state.dim_override
            if self._ui_state.dim_override is not None
            else is_in_dim_window(now, self._config.display.dim_start_hour, self._config.display.dim_end_hour)
        )
        time_bucket = now.strftime("%Y%m%d%H%M%S" if self._config.display.show_seconds else "%Y%m%d%H%M")
        ui_sig = (
            w,
            h,
            time_bucket,
            self._ui_state.theme,
            self._ui_state.layout,
            self._ui_state.calendar_view,
            dimmed,
            state.weather.fetched_at if state.weather else None,
            state.calendar.fetched_at if state.calendar else None,
            state.todoist.fetched_at if state.todoist else None,
            state.weather_error,
            state.calendar_error,
            state.todoist_error,
        )

        if ui_sig != self._last_ui_sig or self._cached_overlay is None or self._cached_pal is None:
            self._cached_overlay, self._cached_pal, self._cached_dimmed = render_ui_overlay_rgba(
                w, h, state, self._config, now, self._ui_state
            )
            self._last_ui_sig = ui_sig
            self._need_static_blit = True

        ambient_on = self._ui_state.ambient == "weather"
        if ambient_on or self._need_static_blit:
            weather_kind = _current_weather_kind(state, now)
            img = compose_framebuffer_frame(
                ui_overlay=self._cached_overlay,
                pal=self._cached_pal,
                weather_kind=weather_kind,
                ambient_engine=self._ambient,
                t_seconds=frame_start - self._t0,
                dimmed=self._cached_dimmed,
                ambient_enabled=ambient_on,
            )
            if self._photo is None or self._photo_size != img.size:
                self._photo = ImageTk.PhotoImage(img)
                self._photo_size = img.size
                self._label.configure(image=self._photo)
            else:
                self._photo.paste(img)
            self._need_static_blit = False

        if ambient_on:
            target_dt = 1.0 / max(1.0, self._config.display.ambient_fps)
            elapsed = time.monotonic() - frame_start
            delay_ms = max(20, int(round(max(0.02, target_dt - elapsed) * 1000)))
        else:
            delay_ms = max(250, min(1000, int(round(self._config.display.refresh_ui_seconds * 1000))))

        if self._root is not None and not self._should_exit:
            self._root.after(delay_ms, self._tick)

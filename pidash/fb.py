"""TrueType Linux framebuffer (/dev/fb0) renderer for pidash.

Renders a modern, anti-aliased home display (both Full Wall Dashboard and
Bedroom Bedside modes) directly to /dev/fb0 inside multi-user.target — no
X11, no Wayland, and no browser required.
"""

from __future__ import annotations

import array
import mmap
import os
import select
import signal
import struct
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path

try:
    import fcntl
    import termios
    import tty
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

from .ambient import WeatherAmbientEngine
from .config import VALID_AMBIENT_MODES, VALID_CALENDAR_VIEWS, VALID_LAYOUTS, VALID_THEMES, AppConfig
from .models import CalendarEvent, CalendarSnapshot, WeatherSnapshot
from .state import DashboardState, DashboardStore
from .ui import (
    UIRuntimeState,
    _find_up_next,
    _format_countdown,
    _format_duration_short,
    _format_time_short,
    _group_events_by_day,
    _safe_strftime,
    build_calendar_grid,
    is_in_dim_window,
)
from .weather import describe_wmo, wmo_icon_kind

try:
    from PIL import Image, ImageDraw, ImageFont

    HAS_PIL = True
except ImportError:  # pragma: no cover
    HAS_PIL = False
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]


FBIOGET_VSCREENINFO = 0x4600
FBIOGET_FSCREENINFO = 0x4602


@dataclass(frozen=True)
class FramebufferInfo:
    width: int
    height: int
    bpp: int
    stride: int
    red_offset: int = 16
    green_offset: int = 8
    blue_offset: int = 0


def probe_framebuffer(fb_device: str = "/dev/fb0") -> FramebufferInfo:
    """Inspect Linux framebuffer resolution, bit depth, stride, and channel offsets."""
    fb_name = Path(fb_device).name
    width, height, bpp, stride = 0, 0, 32, 0
    red_off, green_off, blue_off = 16, 8, 0

    if fcntl is not None:
        try:
            with open(fb_device, "rb") as fh:
                vinfo = bytearray(160)
                fcntl.ioctl(fh.fileno(), FBIOGET_VSCREENINFO, vinfo)
                # struct fb_var_screeninfo: xres, yres, xres_virt, yres_virt, xoff, yoff, bpp
                xres, yres, _xv, _yv, _xo, _yo, bits = struct.unpack_from("7I", vinfo, 0)
                # fb_bitfield red (offset 32), green (44), blue (56) — each is 3x uint32 (offset, length, msb_right)
                r_off, _r_len, _r_msb = struct.unpack_from("3I", vinfo, 32)
                g_off, _g_len, _g_msb = struct.unpack_from("3I", vinfo, 44)
                b_off, _b_len, _b_msb = struct.unpack_from("3I", vinfo, 56)
                width, height, bpp = int(xres), int(yres), int(bits)
                red_off, green_off, blue_off = int(r_off), int(g_off), int(b_off)

                finfo = bytearray(80)
                fcntl.ioctl(fh.fileno(), FBIOGET_FSCREENINFO, finfo)
                # struct fb_fix_screeninfo: id[16], smem_start(L), smem_len(I), type(I), type_aux(I), visual(I),
                # xpanstep(H), ypanstep(H), ywrapstep(H), pad(2), line_length(I)
                long_sz = struct.calcsize("L")
                line_len_off = 16 + long_sz + 16 + 8  # 64-bit: 48; 32-bit: 44
                # Align to 4 bytes after 3x uint16 (6 bytes) -> +2 padding on 64-bit and 32-bit
                (line_len,) = struct.unpack_from("I", finfo, line_len_off)
                stride = int(line_len)
        except OSError:
            # Fallback to sysfs if ioctl is unavailable
            sys_dir = Path("/sys/class/graphics") / fb_name
            try:
                vs = (sys_dir / "virtual_size").read_text().strip()
                w_s, h_s = vs.split(",", 1)
                width, height = int(w_s), int(h_s)
            except OSError:
                width, height = 1920, 1080
            try:
                bpp = int((sys_dir / "bits_per_pixel").read_text().strip())
            except OSError:
                bpp = 32
            try:
                stride = int((sys_dir / "stride").read_text().strip())
            except OSError:
                stride = width * (bpp // 8)

    if width <= 0 or height <= 0:
        width, height = 1920, 1080
    if bpp not in (16, 24, 32):
        bpp = 32
    min_stride = width * (bpp // 8)
    if stride < min_stride:
        stride = min_stride
    return FramebufferInfo(
        width=width,
        height=height,
        bpp=bpp,
        stride=stride,
        red_offset=red_off,
        green_offset=green_off,
        blue_offset=blue_off,
    )


def can_use_framebuffer(fb_device: str = "/dev/fb0", require_linux_console: bool = True) -> bool:
    """Return True if Pillow is available and fb_device can be opened for writing."""
    if not HAS_PIL or fcntl is None:
        return False
    if not Path(fb_device).exists() or not os.access(fb_device, os.W_OK):
        return False
    if require_linux_console:
        if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
            return False
        term = os.environ.get("TERM", "")
        try:
            tty_name = os.ttyname(sys.stdout.fileno())
        except (OSError, AttributeError):
            tty_name = ""
        if not (tty_name.startswith("/dev/tty") and not tty_name.startswith("/dev/ttyS")) and term != "linux":
            return False
    return True


def encode_image_for_fb(img: "Image.Image", info: FramebufferInfo) -> bytes:
    """Convert an RGB PIL Image into raw bytes matching the framebuffer pixel format & stride."""
    if img.size != (info.width, info.height):
        img = img.resize((info.width, info.height), Image.Resampling.LANCZOS)
    if img.mode != "RGB":
        img = img.convert("RGB")

    bytes_per_pixel = info.bpp // 8
    row_bytes = info.width * bytes_per_pixel

    if info.bpp == 32:
        mode = "RGBX" if info.red_offset == 0 else "BGRX"
        raw = img.tobytes("raw", mode)
    elif info.bpp == 24:
        mode = "RGB" if info.red_offset == 0 else "BGR"
        raw = img.tobytes("raw", mode)
    elif info.bpp == 16:
        # Pack RGB888 -> little-endian RGB565
        rgb = img.tobytes()
        pixels = array.array("H")
        pixels.fromlist(
            [
                ((rgb[i] & 0xF8) << 8) | ((rgb[i + 1] & 0xFC) << 3) | (rgb[i + 2] >> 3)
                for i in range(0, len(rgb), 3)
            ]
        )
        if sys.byteorder != "little":  # pragma: no cover
            pixels.byteswap()
        raw = pixels.tobytes()
    else:  # pragma: no cover
        raise ValueError(f"Unsupported framebuffer bpp: {info.bpp}")

    if info.stride == row_bytes:
        return raw

    pad = b"\x00" * (info.stride - row_bytes)
    out = bytearray(info.stride * info.height)
    mv = memoryview(raw)
    for y in range(info.height):
        src_start = y * row_bytes
        dst_start = y * info.stride
        out[dst_start : dst_start + row_bytes] = mv[src_start : src_start + row_bytes]
        if pad:
            out[dst_start + row_bytes : dst_start + info.stride] = pad
    return bytes(out)


def write_frame_to_fb(fb_device: str, raw_bytes: bytes) -> None:
    """Blit raw encoded bytes directly into /dev/fb0 via mmap (with pwrite fallback)."""
    fd = os.open(fb_device, os.O_RDWR)
    try:
        try:
            with mmap.mmap(fd, len(raw_bytes), mmap.MAP_SHARED, mmap.PROT_WRITE) as mm:
                mm.seek(0)
                mm.write(raw_bytes)
        except OSError:
            os.pwrite(fd, raw_bytes, 0)
    finally:
        os.close(fd)


# --- Font Discovery ---

_REGULAR_FONT_CANDIDATES = (
    # Linux
    "/usr/share/fonts/truetype/inter/Inter-Regular.ttf",
    "/usr/share/fonts/opentype/inter/Inter-Regular.otf",
    "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Regular.ttf",
    "/usr/share/fonts/truetype/roboto/Roboto-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    # macOS
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
)

_BOLD_FONT_CANDIDATES = (
    # Linux
    "/usr/share/fonts/truetype/inter/Inter-SemiBold.ttf",
    "/usr/share/fonts/truetype/inter/Inter-Bold.ttf",
    "/usr/share/fonts/opentype/inter/Inter-Bold.otf",
    "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Bold.ttf",
    "/usr/share/fonts/truetype/roboto/Roboto-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    # macOS
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
)


def _platform_font_candidates(bold: bool) -> list[str]:
    """Return ordered TrueType font paths including Windows system fonts when applicable."""
    candidates: list[str] = []
    if sys.platform == "win32" or os.environ.get("WINDIR"):
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if bold:
            names = ("segoeuib.ttf", "seguisb.ttf", "arialbd.ttf", "calibrib.ttf", "verdanab.ttf")
        else:
            names = ("segoeui.ttf", "arial.ttf", "calibri.ttf", "verdana.ttf")
        candidates.extend(str(win_fonts / name) for name in names)
    candidates.extend(_BOLD_FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES)
    return candidates


def find_font_pair(custom_regular: str = "", custom_bold: str = "") -> tuple[str | None, str | None]:
    """Locate the cleanest available sans-serif Regular & Bold TrueType fonts."""
    reg: str | None = None
    bold: str | None = None
    if custom_regular and Path(custom_regular).expanduser().is_file():
        reg = str(Path(custom_regular).expanduser())
    else:
        for cand in _platform_font_candidates(bold=False):
            if Path(cand).is_file():
                reg = cand
                break
    if custom_bold and Path(custom_bold).expanduser().is_file():
        bold = str(Path(custom_bold).expanduser())
    else:
        for cand in _platform_font_candidates(bold=True):
            if Path(cand).is_file():
                bold = cand
                break
    return reg, bold or reg


def _make_font(path: str | None, size: int) -> "ImageFont.FreeTypeFont | ImageFont.ImageFont":
    if path:
        try:
            return ImageFont.truetype(path, max(8, size))
        except OSError:
            pass
    return ImageFont.load_default()


# --- Color Palettes (Warm, Home-Friendly, Low-Glare) ---

@dataclass(frozen=True)
class FBPalette:
    bg: tuple[int, int, int]
    card: tuple[int, int, int]
    card_border: tuple[int, int, int]
    row_highlight: tuple[int, int, int]
    divider: tuple[int, int, int]
    text_primary: tuple[int, int, int]
    text_secondary: tuple[int, int, int]
    text_muted: tuple[int, int, int]
    text_past: tuple[int, int, int]
    accent: tuple[int, int, int]
    temp: tuple[int, int, int]
    sun: tuple[int, int, int]
    sun_glow: tuple[int, int, int]
    cloud: tuple[int, int, int]
    cloud_shadow: tuple[int, int, int]
    rain: tuple[int, int, int]
    bar_track: tuple[int, int, int]
    bar_cool: tuple[int, int, int]
    bar_warm: tuple[int, int, int]
    warn: tuple[int, int, int]
    cal_colors: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]]  # color -> (fg, pill_bg)


def _scale_rgb(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(round(rgb[0] * factor)))),
        max(0, min(255, int(round(rgb[1] * factor)))),
        max(0, min(255, int(round(rgb[2] * factor)))),
    )


def _blend_rgb(
    a: tuple[int, int, int],
    b: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(a[0] * (1.0 - t) + b[0] * t)),
        int(round(a[1] * (1.0 - t) + b[1] * t)),
        int(round(a[2] * (1.0 - t) + b[2] * t)),
    )


def get_fb_palette(theme: str, dimmed: bool) -> FBPalette:
    f = 0.56 if dimmed else 1.0

    if theme == "crimson":
        # Pure deep obsidian + warm sleep-safe crimson (zero blue light)
        return FBPalette(
            bg=(9, 5, 6),
            card=(18, 9, 11),
            card_border=(46, 20, 23),
            row_highlight=(32, 13, 16),
            divider=(44, 19, 22),
            text_primary=_scale_rgb((228, 78, 72), f),
            text_secondary=_scale_rgb((184, 62, 58), f),
            text_muted=_scale_rgb((128, 46, 44), f),
            text_past=_scale_rgb((82, 30, 30), f),
            accent=_scale_rgb((238, 96, 82), f),
            temp=_scale_rgb((238, 108, 86), f),
            sun=_scale_rgb((236, 104, 78), f),
            sun_glow=_scale_rgb((92, 32, 28), f),
            cloud=_scale_rgb((168, 58, 56), f),
            cloud_shadow=_scale_rgb((118, 40, 40), f),
            rain=_scale_rgb((204, 74, 70), f),
            bar_track=(38, 17, 19),
            bar_cool=_scale_rgb((176, 56, 54), f),
            bar_warm=_scale_rgb((236, 108, 82), f),
            warn=_scale_rgb((242, 132, 86), f),
            cal_colors={
                "cyan": (_scale_rgb((228, 86, 78), f), (38, 16, 18)),
                "green": (_scale_rgb((206, 74, 68), f), (34, 15, 17)),
                "yellow": (_scale_rgb((238, 114, 84), f), (42, 20, 18)),
                "magenta": (_scale_rgb((214, 72, 82), f), (36, 15, 20)),
                "blue": (_scale_rgb((184, 64, 64), f), (32, 14, 16)),
                "red": (_scale_rgb((242, 82, 74), f), (44, 16, 18)),
                "white": (_scale_rgb((216, 82, 78), f), (36, 16, 18)),
            },
        )

    if theme == "amber":
        # Warm candlelight espresso — cozy living room / bedside aesthetic
        return FBPalette(
            bg=(15, 12, 9),
            card=(25, 20, 15),
            card_border=(52, 41, 30),
            row_highlight=(40, 31, 22),
            divider=(50, 39, 28),
            text_primary=_scale_rgb((248, 224, 182), f),
            text_secondary=_scale_rgb((218, 178, 122), f),
            text_muted=_scale_rgb((148, 116, 76), f),
            text_past=_scale_rgb((96, 76, 52), f),
            accent=_scale_rgb((248, 188, 78), f),
            temp=_scale_rgb((252, 198, 88), f),
            sun=_scale_rgb((252, 196, 76), f),
            sun_glow=_scale_rgb((96, 70, 28), f),
            cloud=_scale_rgb((224, 198, 160), f),
            cloud_shadow=_scale_rgb((168, 144, 112), f),
            rain=_scale_rgb((224, 164, 88), f),
            bar_track=(44, 35, 25),
            bar_cool=_scale_rgb((196, 142, 74), f),
            bar_warm=_scale_rgb((252, 192, 78), f),
            warn=_scale_rgb((246, 122, 92), f),
            cal_colors={
                "cyan": (_scale_rgb((248, 196, 98), f), (48, 36, 22)),
                "green": (_scale_rgb((206, 188, 112), f), (42, 36, 22)),
                "yellow": (_scale_rgb((252, 204, 88), f), (50, 38, 20)),
                "magenta": (_scale_rgb((238, 168, 134), f), (46, 32, 24)),
                "blue": (_scale_rgb((216, 174, 116), f), (42, 34, 24)),
                "red": (_scale_rgb((246, 124, 98), f), (50, 28, 24)),
                "white": (_scale_rgb((244, 222, 186), f), (44, 36, 28)),
            },
        )

    if theme == "phosphor":
        return FBPalette(
            bg=(10, 15, 12),
            card=(17, 25, 20),
            card_border=(36, 56, 44),
            row_highlight=(24, 40, 30),
            divider=(34, 52, 40),
            text_primary=_scale_rgb((216, 246, 224), f),
            text_secondary=_scale_rgb((134, 214, 160), f),
            text_muted=_scale_rgb((78, 136, 98), f),
            text_past=_scale_rgb((52, 92, 68), f),
            accent=_scale_rgb((98, 232, 146), f),
            temp=_scale_rgb((164, 238, 132), f),
            sun=_scale_rgb((214, 236, 114), f),
            sun_glow=_scale_rgb((58, 78, 38), f),
            cloud=_scale_rgb((186, 226, 200), f),
            cloud_shadow=_scale_rgb((128, 168, 144), f),
            rain=_scale_rgb((98, 228, 156), f),
            bar_track=(28, 44, 34),
            bar_cool=_scale_rgb((76, 184, 118), f),
            bar_warm=_scale_rgb((176, 238, 122), f),
            warn=_scale_rgb((232, 206, 96), f),
            cal_colors={
                "cyan": (_scale_rgb((108, 232, 164), f), (24, 48, 34)),
                "green": (_scale_rgb((142, 224, 134), f), (26, 46, 28)),
                "yellow": (_scale_rgb((212, 230, 114), f), (42, 46, 24)),
                "magenta": (_scale_rgb((186, 238, 210), f), (30, 46, 38)),
                "blue": (_scale_rgb((112, 210, 178), f), (24, 44, 38)),
                "red": (_scale_rgb((238, 124, 112), f), (46, 26, 26)),
                "white": (_scale_rgb((214, 244, 224), f), (30, 44, 34)),
            },
        )

    if theme == "mono":
        return FBPalette(
            bg=(12, 13, 15),
            card=(22, 24, 28),
            card_border=(44, 48, 54),
            row_highlight=(34, 37, 44),
            divider=(42, 46, 52),
            text_primary=_scale_rgb((242, 244, 248), f),
            text_secondary=_scale_rgb((196, 200, 208), f),
            text_muted=_scale_rgb((128, 134, 144), f),
            text_past=_scale_rgb((80, 84, 92), f),
            accent=_scale_rgb((242, 244, 248), f),
            temp=_scale_rgb((242, 244, 248), f),
            sun=_scale_rgb((236, 238, 242), f),
            sun_glow=_scale_rgb((66, 70, 78), f),
            cloud=_scale_rgb((206, 210, 218), f),
            cloud_shadow=_scale_rgb((148, 154, 164), f),
            rain=_scale_rgb((184, 190, 200), f),
            bar_track=(38, 41, 48),
            bar_cool=_scale_rgb((156, 162, 172), f),
            bar_warm=_scale_rgb((232, 236, 242), f),
            warn=_scale_rgb((232, 232, 232), f),
            cal_colors={
                k: (_scale_rgb((214, 218, 224), f), (36, 39, 46))
                for k in ("cyan", "green", "yellow", "magenta", "blue", "red", "white")
            },
        )

    # Default: Warm Midnight Slate (modern Nest Hub / Apple StandBy / DAKboard feel)
    return FBPalette(
        bg=(13, 16, 23),
        card=(21, 26, 36),
        card_border=(36, 44, 60),
        row_highlight=(28, 39, 56),
        divider=(35, 43, 58),
        text_primary=_scale_rgb((244, 247, 252), f),
        text_secondary=_scale_rgb((196, 206, 222), f),
        text_muted=_scale_rgb((128, 141, 164), f),
        text_past=_scale_rgb((82, 92, 112), f),
        accent=_scale_rgb((98, 202, 242), f),
        temp=_scale_rgb((248, 210, 116), f),
        sun=_scale_rgb((252, 202, 84), f),
        sun_glow=_scale_rgb((86, 68, 32), f),
        cloud=_scale_rgb((226, 234, 246), f),
        cloud_shadow=_scale_rgb((164, 178, 198), f),
        rain=_scale_rgb((98, 196, 244), f),
        bar_track=(33, 41, 56),
        bar_cool=_scale_rgb((94, 186, 238), f),
        bar_warm=_scale_rgb((248, 192, 92), f),
        warn=_scale_rgb((248, 186, 86), f),
        cal_colors={
            "cyan": (_scale_rgb((108, 212, 244), f), (22, 46, 58)),
            "green": (_scale_rgb((118, 218, 156), f), (22, 48, 36)),
            "yellow": (_scale_rgb((248, 204, 102), f), (52, 42, 22)),
            "magenta": (_scale_rgb((208, 154, 244), f), (44, 30, 56)),
            "blue": (_scale_rgb((126, 176, 248), f), (26, 38, 60)),
            "red": (_scale_rgb((246, 128, 128), f), (54, 26, 30)),
            "white": (_scale_rgb((224, 230, 240), f), (36, 42, 54)),
        },
    )


# --- Smooth Anti-Aliased Vector Weather Icons ---

def _draw_cloud_shape(
    d: "ImageDraw.ImageDraw",
    cx: float,
    cy: float,
    scale: float,
    color: tuple[int, int, int, int],
) -> None:
    """Draw a smooth, puffy rounded cloud centered around (cx, cy)."""
    # Base capsule
    w = 72 * scale
    h = 26 * scale
    x0 = cx - w / 2
    y0 = cy + 2 * scale
    d.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=h / 2, fill=color)
    # Three smooth upper puffs
    puffs = [
        (cx - 18 * scale, cy + 4 * scale, 18 * scale),
        (cx + 2 * scale, cy - 6 * scale, 23 * scale),
        (cx + 22 * scale, cy + 6 * scale, 15 * scale),
    ]
    for px, py, r in puffs:
        d.ellipse([px - r, py - r, px + r, py + r], fill=color)


def _draw_sun_shape(
    d: "ImageDraw.ImageDraw",
    cx: float,
    cy: float,
    r: float,
    sun_rgba: tuple[int, int, int, int],
    glow_rgba: tuple[int, int, int, int],
    rays: bool = True,
) -> None:
    import math

    # Soft halo ring
    gr = r * 1.32
    d.ellipse([cx - gr, cy - gr, cx + gr, cy + gr], fill=glow_rgba)
    if rays:
        ray_in = r * 1.28
        ray_out = r * 1.72
        rw = max(2, int(round(r * 0.22)))
        for idx in range(8):
            ang = idx * (math.pi / 4.0)
            x1 = cx + math.cos(ang) * ray_in
            y1 = cy + math.sin(ang) * ray_in
            x2 = cx + math.cos(ang) * ray_out
            y2 = cy + math.sin(ang) * ray_out
            d.line([(x1, y1), (x2, y2)], fill=sun_rgba, width=rw)
            cap = rw / 2
            d.ellipse([x1 - cap, y1 - cap, x1 + cap, y1 + cap], fill=sun_rgba)
            d.ellipse([x2 - cap, y2 - cap, x2 + cap, y2 + cap], fill=sun_rgba)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=sun_rgba)


def render_weather_icon_rgba(kind: str, size: int, pal: FBPalette) -> "Image.Image":
    """Render a smooth 2x-supersampled anti-aliased RGBA weather icon."""
    ss = 2
    s = max(16, size) * ss
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    sun = (*pal.sun, 255)
    glow = (*pal.sun_glow, 130)
    cloud = (*pal.cloud, 255)
    cloud_back = (*pal.cloud_shadow, 235)
    rain = (*pal.rain, 255)
    star = (*pal.text_primary, 220)

    cx = s / 2.0
    cy = s / 2.0
    u = s / 100.0  # unit scale (100x100 virtual canvas)

    if kind == "clear":
        _draw_sun_shape(d, cx, cy, 20 * u, sun, glow, rays=True)

    elif kind == "clear_night":
        # Sculpted smooth crescent moon via alpha mask
        moon_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        md = ImageDraw.Draw(moon_layer)
        r = 26 * u
        mx, my = cx - 4 * u, cy + 2 * u
        md.ellipse([mx - r, my - r, mx + r, my + r], fill=sun)
        # Carve out inner circle with transparent RGBA
        cut_r = 22 * u
        cut_x, cut_y = mx + 12 * u, my - 9 * u
        md.ellipse([cut_x - cut_r, cut_y - cut_r, cut_x + cut_r, cut_y + cut_r], fill=(0, 0, 0, 0))
        im.alpha_composite(moon_layer)
        # Delicate 4-point star sparkles
        for sx, sy, sr in ((cx + 22 * u, cy - 22 * u, 5.5 * u), (cx + 28 * u, cy + 6 * u, 3.5 * u), (cx + 12 * u, cy - 8 * u, 2.5 * u)):
            d.polygon(
                [(sx, sy - sr), (sx + sr * 0.32, sy - sr * 0.32), (sx + sr, sy), (sx + sr * 0.32, sy + sr * 0.32),
                 (sx, sy + sr), (sx - sr * 0.32, sy + sr * 0.32), (sx - sr, sy), (sx - sr * 0.32, sy - sr * 0.32)],
                fill=star,
            )

    elif kind == "partly_cloudy":
        _draw_sun_shape(d, cx - 14 * u, cy - 12 * u, 16 * u, sun, glow, rays=True)
        _draw_cloud_shape(d, cx + 6 * u, cy + 12 * u, u * 0.92, cloud)

    elif kind == "cloudy":
        _draw_cloud_shape(d, cx - 10 * u, cy - 8 * u, u * 0.72, cloud_back)
        _draw_cloud_shape(d, cx + 5 * u, cy + 8 * u, u * 0.95, cloud)

    elif kind == "fog":
        _draw_cloud_shape(d, cx, cy - 10 * u, u * 0.82, cloud_back)
        bar_h = max(3, int(round(5 * u)))
        for row_i, (x1, x2, yy) in enumerate(((16, 78, 66), (24, 86, 78), (18, 72, 90))):
            col = (*pal.cloud_shadow, 220 if row_i != 1 else 170)
            d.rounded_rectangle([x1 * u, yy * u, x2 * u, yy * u + bar_h], radius=bar_h / 2, fill=col)

    elif kind in ("drizzle", "rain"):
        _draw_cloud_shape(d, cx, cy - 12 * u, u * 0.92, cloud)
        drops = (28, 46, 64) if kind == "drizzle" else (24, 41, 58, 73)
        lw = max(3, int(round(4.5 * u)))
        length = 12 * u if kind == "drizzle" else 18 * u
        for dx in drops:
            x1, y1 = dx * u, 64 * u
            x2, y2 = (dx - 5) * u, (64 * u) + length
            d.line([(x1, y1), (x2, y2)], fill=rain, width=lw)
            cap = lw / 2
            d.ellipse([x1 - cap, y1 - cap, x1 + cap, y1 + cap], fill=rain)
            d.ellipse([x2 - cap, y2 - cap, x2 + cap, y2 + cap], fill=rain)

    elif kind == "snow":
        _draw_cloud_shape(d, cx, cy - 12 * u, u * 0.92, cloud)
        for sx, sy, sr in ((30, 70, 4.2), (50, 76, 4.5), (70, 70, 4.2), (40, 86, 3.2), (60, 86, 3.2)):
            d.ellipse([(sx - sr) * u, (sy - sr) * u, (sx + sr) * u, (sy + sr) * u], fill=star)

    elif kind == "storm":
        _draw_cloud_shape(d, cx, cy - 14 * u, u * 0.92, cloud_back)
        # Crisp golden lightning bolt
        bolt = [
            (52 * u, 54 * u),
            (40 * u, 74 * u),
            (50 * u, 74 * u),
            (44 * u, 92 * u),
            (63 * u, 68 * u),
            (52 * u, 68 * u),
        ]
        d.polygon(bolt, fill=sun)
        lw = max(3, int(round(4 * u)))
        for dx in (26, 72):
            d.line([(dx * u, 66 * u), ((dx - 4) * u, 80 * u)], fill=rain, width=lw)

    else:
        _draw_cloud_shape(d, cx, cy, u * 0.92, cloud)

    return im.resize((size, size), Image.Resampling.LANCZOS)


# --- Text Measurement & Truncation Helpers ---

def _text_size(draw: "ImageDraw.ImageDraw", text: str, font: "ImageFont.FreeTypeFont | ImageFont.ImageFont") -> tuple[int, int]:
    if not text:
        return 0, 0
    box = draw.textbbox((0, 0), text, font=font)
    return int(box[2] - box[0]), int(box[3] - box[1])


def _truncate_px(
    draw: "ImageDraw.ImageDraw",
    text: str,
    font: "ImageFont.FreeTypeFont | ImageFont.ImageFont",
    max_width: int,
) -> str:
    if max_width <= 0 or not text:
        return ""
    w, _ = _text_size(draw, text, font)
    if w <= max_width:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        tw, _ = _text_size(draw, text[:mid].rstrip() + ell, font)
        if tw <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + ell) if lo > 0 else ell


def _wrap_text_px(
    draw: "ImageDraw.ImageDraw",
    text: str,
    font: "ImageFont.FreeTypeFont | ImageFont.ImageFont",
    first_line_max_w: int,
    next_line_max_w: int,
    max_lines: int = 2,
) -> list[str]:
    """Word-wrap text into up to max_lines lines within pixel widths, ellipsizing only if needed."""
    cleaned = " ".join(text.split())
    if not cleaned or max_lines <= 0 or first_line_max_w <= 0:
        return []
    if max_lines == 1:
        return [_truncate_px(draw, cleaned, font, first_line_max_w)]
    if _text_size(draw, cleaned, font)[0] <= first_line_max_w:
        return [cleaned]

    words = cleaned.split(" ")
    lines: list[str] = []
    idx = 0
    while idx < len(words) and len(lines) < max_lines:
        cur_max = first_line_max_w if len(lines) == 0 else next_line_max_w
        if len(lines) == max_lines - 1:
            rem = " ".join(words[idx:])
            lines.append(_truncate_px(draw, rem, font, cur_max))
            break

        line = words[idx]
        if _text_size(draw, line, font)[0] > cur_max:
            lines.append(_truncate_px(draw, line, font, cur_max))
            idx += 1
            continue

        idx += 1
        while idx < len(words):
            cand = f"{line} {words[idx]}"
            if _text_size(draw, cand, font)[0] <= cur_max:
                line = cand
                idx += 1
            else:
                break
        lines.append(line)

    return lines


def _draw_text_aligned(
    draw: "ImageDraw.ImageDraw",
    x: int,
    y: int,
    text: str,
    font: "ImageFont.FreeTypeFont | ImageFont.ImageFont",
    fill: tuple[int, int, int],
    align: str = "left",
) -> int:
    """Draw text and return its rendered pixel width."""
    if not text:
        return 0
    w, _ = _text_size(draw, text, font)
    if align == "right":
        draw.text((x - w, y), text, font=font, fill=fill)
    elif align == "center":
        draw.text((x - w // 2, y), text, font=font, fill=fill)
    else:
        draw.text((x, y), text, font=font, fill=fill)
    return w


def _format_human_time(dt: datetime, clock_24h: bool) -> str:
    if clock_24h:
        return dt.strftime("%H:%M")
    hr = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{hr}:{dt.minute:02d} {ampm}"


def _format_grid_time(dt: datetime, clock_24h: bool) -> str:
    """Ultra-compact time label for calendar day boxes (e.g. '10a', '6:30p', or '18:30')."""
    if clock_24h:
        return dt.strftime("%H:%M")
    hr = dt.hour % 12 or 12
    suffix = "a" if dt.hour < 12 else "p"
    if dt.minute == 0:
        return f"{hr}{suffix}"
    return f"{hr}:{dt.minute:02d}{suffix}"


def _format_sun_time(hhmm: str, clock_24h: bool) -> str:
    if not hhmm or ":" not in hhmm:
        return hhmm
    if clock_24h:
        return hhmm
    try:
        h_s, m_s = hhmm.split(":", 1)
        hr = int(h_s)
        ampm = "AM" if hr < 12 else "PM"
        hr12 = hr % 12 or 12
        return f"{hr12}:{m_s} {ampm}"
    except ValueError:
        return hhmm


# --- Main Frame Renderers (Bedroom & Full Dashboard) ---

def _current_weather_kind(state: DashboardState, now: datetime) -> str:
    """Resolve current weather icon kind for ambient backdrop (falls back to day/night sky)."""
    if state.weather is not None:
        return wmo_icon_kind(state.weather.current.weather_code, state.weather.current.is_day)
    return "clear" if 6 <= now.hour < 19 else "clear_night"


def render_ui_overlay_rgba(
    width: int,
    height: int,
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    ui_state: UIRuntimeState,
) -> tuple["Image.Image", FBPalette, bool]:
    """Render the static UI foreground onto a transparent RGBA image for per-minute caching."""
    if not HAS_PIL:  # pragma: no cover
        raise RuntimeError("Framebuffer renderer requires Pillow (sudo apt-get install python3-pil)")

    theme = ui_state.theme or config.display.theme
    layout = ui_state.layout or config.display.layout
    calendar_view = ui_state.calendar_view or config.calendar.view
    dimmed = (
        ui_state.dim_override
        if ui_state.dim_override is not None
        else is_in_dim_window(now, config.display.dim_start_hour, config.display.dim_end_hour)
    )
    pal = get_fb_palette(theme, dimmed=dimmed)
    font_reg_path, font_bold_path = find_font_pair(config.display.font_regular, config.display.font_bold)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if layout == "bedroom":
        _render_fb_bedroom(overlay, state, config, now, pal, font_reg_path, font_bold_path)
    else:
        _render_fb_dashboard(
            overlay,
            state,
            config,
            now,
            pal,
            font_reg_path,
            font_bold_path,
            calendar_view=calendar_view,
        )
    return overlay, pal, dimmed


def compose_framebuffer_frame(
    ui_overlay: "Image.Image",
    pal: FBPalette,
    weather_kind: str,
    ambient_engine: WeatherAmbientEngine | None,
    t_seconds: float,
    dimmed: bool,
    ambient_enabled: bool,
) -> "Image.Image":
    """Composite the cached RGBA UI overlay over the live weather-reactive RGB backdrop."""
    w, h = ui_overlay.size
    frame = Image.new("RGB", (w, h), pal.bg)
    if ambient_enabled and ambient_engine is not None:
        ambient_engine.draw_backdrop(frame, ImageDraw.Draw(frame), weather_kind, pal, t_seconds, dimmed=dimmed)
    frame.paste(ui_overlay, (0, 0), ui_overlay)
    return frame


def render_framebuffer_image(
    width: int,
    height: int,
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    ui_state: UIRuntimeState,
    t_seconds: float = 12.6,
    ambient_engine: WeatherAmbientEngine | None = None,
) -> "Image.Image":
    """Render a complete RGB PIL Image at (width, height) for the active layout, theme, and ambient mode."""
    overlay, pal, dimmed = render_ui_overlay_rgba(width, height, state, config, now, ui_state)
    ambient_mode = ui_state.ambient or config.display.ambient
    ambient_enabled = ambient_mode == "weather"
    engine = ambient_engine if ambient_engine is not None else (WeatherAmbientEngine() if ambient_enabled else None)
    weather_kind = _current_weather_kind(state, now)
    return compose_framebuffer_frame(overlay, pal, weather_kind, engine, t_seconds, dimmed, ambient_enabled)


def _render_fb_bedroom(
    img: "Image.Image",
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    pal: FBPalette,
    font_reg_path: str | None,
    font_bold_path: str | None,
) -> None:
    """Serene, Apple StandBy / Nest Hub-inspired bedside clock + huge weather, zero calendar."""
    w, h = img.size
    sc = min(w / 1920.0, h / 1080.0)
    draw = ImageDraw.Draw(img)

    f_clock = _make_font(font_bold_path, int(round(300 * sc)))
    f_ampm = _make_font(font_reg_path, int(round(68 * sc)))
    f_date = _make_font(font_reg_path, int(round(44 * sc)))
    f_temp = _make_font(font_bold_path, int(round(168 * sc)))
    f_unit = _make_font(font_reg_path, int(round(52 * sc)))
    f_cond = _make_font(font_bold_path, int(round(44 * sc)))
    f_meta = _make_font(font_reg_path, int(round(32 * sc)))
    f_sub = _make_font(font_reg_path, int(round(27 * sc)))

    if config.display.clock_24h:
        time_str = now.strftime("%H:%M:%S" if config.display.show_seconds else "%H:%M")
        ampm = ""
    else:
        hr12 = now.hour % 12 or 12
        sec_part = f":{now.second:02d}" if config.display.show_seconds else ""
        time_str = f"{hr12}:{now.minute:02d}{sec_part}"
        ampm = "AM" if now.hour < 12 else "PM"

    # Measure top time block accurately using bounding boxes so vertical centering is dead-on
    clock_bbox = draw.textbbox((0, 0), time_str, font=f_clock)
    clock_w = clock_bbox[2] - clock_bbox[0]
    clock_h = clock_bbox[3] - clock_bbox[1]
    ampm_w = (_text_size(draw, ampm, f_ampm)[0] + int(22 * sc)) if ampm else 0
    total_clock_w = clock_w + ampm_w

    # Upper half composition: Clock + Date
    has_weather = config.weather.enabled
    clock_top_y = int(round(h * (0.14 if has_weather else 0.30)))
    clock_x = (w - total_clock_w) // 2
    draw.text((clock_x - clock_bbox[0], clock_top_y - clock_bbox[1]), time_str, font=f_clock, fill=pal.text_primary)

    if ampm:
        ampm_bbox = draw.textbbox((0, 0), ampm, font=f_ampm)
        ampm_h = ampm_bbox[3] - ampm_bbox[1]
        # Align AM/PM cleanly with the bottom baseline of the giant clock
        ampm_y = clock_top_y + clock_h - ampm_h - int(4 * sc)
        draw.text(
            (clock_x + clock_w + int(22 * sc) - ampm_bbox[0], ampm_y - ampm_bbox[1]),
            ampm,
            font=f_ampm,
            fill=pal.text_muted,
        )

    # Quiet centered Date
    date_fmt = "%A, %B %-d" if config.display.date_format == "%A, %B %-d, %Y" else config.display.date_format
    date_str = _safe_strftime(now, date_fmt)
    date_y = clock_top_y + clock_h + int(44 * sc)
    _draw_text_aligned(draw, w // 2, date_y, date_str, f_date, pal.text_muted, align="center")

    if not has_weather:
        return

    # Subtle inset horizontal hairline separating time and weather
    div_y = date_y + int(98 * sc)
    div_w = int(w * 0.56)
    div_x0 = (w - div_w) // 2
    draw.line([(div_x0, div_y), (div_x0 + div_w, div_y)], fill=pal.divider, width=max(1, int(round(2 * sc))))

    # Lower half composition: Huge Vector Weather Icon + Huge Bold Temp + Calm 3-line Summary
    wx_top_y = div_y + int(82 * sc)
    weather = state.weather
    if weather is None:
        msg = "Updating weather…" if state.refreshing_weather else (state.weather_error or "Weather unavailable")
        _draw_text_aligned(draw, w // 2, wx_top_y + int(40 * sc), msg, f_meta, pal.text_muted, align="center")
        return

    cur = weather.current
    deg_unit = "F" if cur.temp_unit.endswith("F") else "C"
    temp_str = f"{round(cur.temperature)}°"
    cond_str = describe_wmo(cur.weather_code)

    icon_sz = int(round(176 * sc))
    icon_kind = wmo_icon_kind(cur.weather_code, cur.is_day)
    icon_im = render_weather_icon_rgba(icon_kind, icon_sz, pal)

    temp_bbox = draw.textbbox((0, 0), temp_str, font=f_temp)
    temp_w = temp_bbox[2] - temp_bbox[0]
    temp_h = temp_bbox[3] - temp_bbox[1]
    unit_w, _ = _text_size(draw, deg_unit, f_unit)

    meta_1 = ""
    meta_2 = weather.location_name
    if weather.daily:
        d0 = weather.daily[0]
        meta_1 = f"High {round(d0.temp_max)}°  ·  Low {round(d0.temp_min)}°  ·  Feels {round(cur.apparent_temperature)}°"
        precip_lbl = "Snow" if icon_kind == "snow" else "Rain"
        rain_str = f"{precip_lbl} {d0.precip_probability}%  ·  " if d0.precip_probability >= 20 else ""
        sr = _format_sun_time(d0.sunrise, config.display.clock_24h)
        ss = _format_sun_time(d0.sunset, config.display.clock_24h)
        sun_str = (
            f"  ·  Sunrise {sr}"
            if (now.hour < 12 or now.hour >= 18) and sr
            else (f"  ·  Sunset {ss}" if ss else "")
        )
        meta_2 = f"{rain_str}{weather.location_name}{sun_str}"
    else:
        meta_1 = f"Feels like {round(cur.apparent_temperature)}°  ·  Wind {round(cur.wind_speed)} {cur.wind_unit}"

    if weather.stale:
        meta_2 = f"{weather.location_name}  ·  Offline cache"

    w_cond = _text_size(draw, cond_str, f_cond)[0]
    w_m1 = _text_size(draw, meta_1, f_meta)[0]
    w_m2 = _text_size(draw, meta_2, f_sub)[0]
    meta_block_w = max(w_cond, w_m1, w_m2)

    gap1 = int(46 * sc)
    gap2 = int(64 * sc)
    total_wx_w = icon_sz + gap1 + temp_w + unit_w + int(6 * sc) + gap2 + meta_block_w
    wx_x = max(int(48 * sc), (w - total_wx_w) // 2)

    # Composite smooth vector weather icon cleanly onto RGBA overlay
    img.alpha_composite(icon_im, dest=(wx_x, wx_top_y))

    # Huge bold temperature aligned vertically with icon center
    tx = wx_x + icon_sz + gap1
    ty = wx_top_y + (icon_sz - temp_h) // 2
    draw.text((tx - temp_bbox[0], ty - temp_bbox[1]), temp_str, font=f_temp, fill=pal.temp)
    unit_bbox = draw.textbbox((0, 0), deg_unit, font=f_unit)
    draw.text(
        (tx + temp_w + int(4 * sc) - unit_bbox[0], ty + temp_h - (unit_bbox[3] - unit_bbox[1]) - int(8 * sc) - unit_bbox[1]),
        deg_unit,
        font=f_unit,
        fill=pal.text_muted,
    )

    # Calm 3-line summary aligned cleanly to the icon/temp band
    mx = tx + temp_w + unit_w + int(6 * sc) + gap2
    max_meta_w = max(120, w - mx - int(48 * sc))
    draw.text((mx, wx_top_y + int(18 * sc)), _truncate_px(draw, cond_str, f_cond, max_meta_w), font=f_cond, fill=pal.text_primary)
    draw.text((mx, wx_top_y + int(78 * sc)), _truncate_px(draw, meta_1, f_meta, max_meta_w), font=f_meta, fill=pal.text_secondary)
    draw.text(
        (mx, wx_top_y + int(126 * sc)),
        _truncate_px(draw, meta_2, f_sub, max_meta_w),
        font=f_sub,
        fill=pal.warn if weather.stale else pal.text_muted,
    )


def _render_fb_dashboard(
    img: "Image.Image",
    state: DashboardState,
    config: AppConfig,
    now: datetime,
    pal: FBPalette,
    font_reg_path: str | None,
    font_bold_path: str | None,
    calendar_view: str = "agenda",
) -> None:
    """Full-height 2-column wall dashboard: Left Sidebar (Clock + Weather + Todoist) + Right Full-Height Calendar."""
    w, h = img.size
    sc = min(w / 1920.0, h / 1080.0)
    fs = max(0.75, min(1.6, config.display.font_scale))
    draw = ImageDraw.Draw(img)

    pad = int(round(26 * sc))
    gutter = int(round(20 * sc))
    radius = int(round(24 * sc))
    card_pad = int(round(24 * sc))
    full_h = h - pad * 2
    avail_w = w - pad * 2 - gutter

    if config.calendar.enabled:
        sidebar_w = int(round(avail_w * 0.255))
        cal_w = avail_w - sidebar_w
        cal_x = pad + sidebar_w + gutter
    else:
        sidebar_w = int(round(avail_w * 0.34))
        cal_w = avail_w - sidebar_w
        cal_x = pad + sidebar_w + gutter

    def draw_card(x0: int, y0: int, cw: int, ch: int) -> None:
        card_fill = (*pal.card, 226) if img.mode == "RGBA" else pal.card
        draw.rounded_rectangle(
            [x0, y0, x0 + cw, y0 + ch],
            radius=radius,
            fill=card_fill,
            outline=pal.card_border,
            width=max(1, int(round(1.5 * sc))),
        )

    # Sidebar fonts (scaled gently with font_scale for distance readability)
    f_clock = _make_font(font_bold_path, int(round(104 * sc)))
    f_ampm = _make_font(font_reg_path, int(round(26 * sc)))
    f_date = _make_font(font_bold_path, int(round(24 * sc * min(1.18, fs))))
    f_now_lbl = _make_font(font_bold_path, int(round(16 * sc * min(1.15, fs))))
    f_now_title = _make_font(font_bold_path, int(round(18 * sc * min(1.15, fs))))

    f_wx_city = _make_font(font_bold_path, int(round(22 * sc * min(1.15, fs))))
    f_wx_cond = _make_font(font_reg_path, int(round(20 * sc * min(1.15, fs))))
    f_wx_temp = _make_font(font_bold_path, int(round(76 * sc)))
    f_wx_unit = _make_font(font_reg_path, int(round(24 * sc)))
    f_wx_meta = _make_font(font_reg_path, int(round(18 * sc * min(1.15, fs))))
    f_mini_day = _make_font(font_reg_path, int(round(18 * sc * min(1.15, fs))))
    f_mini_day_b = _make_font(font_bold_path, int(round(18 * sc * min(1.15, fs))))
    f_mini_hi = _make_font(font_bold_path, int(round(21 * sc * min(1.15, fs))))
    f_mini_lo = _make_font(font_reg_path, int(round(17 * sc * min(1.15, fs))))
    f_mini_rain = _make_font(font_bold_path, int(round(15 * sc * min(1.15, fs))))

    f_sec = _make_font(font_bold_path, int(round(27 * sc * min(1.15, fs))))
    f_legend = _make_font(font_reg_path, int(round(20 * sc * min(1.15, fs))))
    f_task = _make_font(font_reg_path, int(round(21 * sc * fs)))
    f_task_b = _make_font(font_bold_path, int(round(21 * sc * fs)))
    f_task_due = _make_font(font_bold_path, int(round(15 * sc * min(1.2, fs))))
    f_task_sub = _make_font(font_reg_path, int(round(17 * sc * min(1.15, fs))))

    # Agenda / weather-only fonts
    f_day_hdr = _make_font(font_bold_path, int(round(24 * sc * fs)))
    f_ev_time = _make_font(font_reg_path, int(round(23 * sc * fs)))
    f_ev_time_b = _make_font(font_bold_path, int(round(23 * sc * fs)))
    f_ev_title = _make_font(font_reg_path, int(round(26 * sc * fs)))
    f_ev_title_b = _make_font(font_bold_path, int(round(26 * sc * fs)))
    f_ev_tag = _make_font(font_reg_path, int(round(20 * sc * min(1.2, fs))))
    f_pill = _make_font(font_bold_path, int(round(22 * sc * fs)))

    f_fc_day = _make_font(font_reg_path, int(round(23 * sc)))
    f_fc_day_b = _make_font(font_bold_path, int(round(23 * sc)))
    f_fc_num = _make_font(font_reg_path, int(round(22 * sc)))
    f_fc_num_b = _make_font(font_bold_path, int(round(22 * sc)))
    f_fc_rain = _make_font(font_bold_path, int(round(19 * sc)))
    f_hr_lbl = _make_font(font_reg_path, int(round(20 * sc)))
    f_hr_temp = _make_font(font_bold_path, int(round(25 * sc)))

    # =========================================================================
    # 1. FULL-HEIGHT LEFT SIDEBAR: Clock + Date + Weather/4-Day + Todoist Tasks
    # =========================================================================
    draw_card(pad, pad, sidebar_w, full_h)
    sx0 = pad + card_pad
    sx_end = pad + sidebar_w - card_pad
    sw_in = sx_end - sx0
    scx_mid = sx0 + sw_in // 2
    cur_y = pad + int(22 * sc)

    # --- 1A. Centered Clock & Quiet Date ---
    if config.display.clock_24h:
        time_str = now.strftime("%H:%M:%S" if config.display.show_seconds else "%H:%M")
        ampm = ""
    else:
        hr12 = now.hour % 12 or 12
        sec_part = f":{now.second:02d}" if config.display.show_seconds else ""
        time_str = f"{hr12}:{now.minute:02d}{sec_part}"
        ampm = "AM" if now.hour < 12 else "PM"

    cb = draw.textbbox((0, 0), time_str, font=f_clock)
    cw_px, ch_px = cb[2] - cb[0], cb[3] - cb[1]
    ampm_gap = int(8 * sc) if ampm else 0
    ab = draw.textbbox((0, 0), ampm, font=f_ampm) if ampm else (0, 0, 0, 0)
    ampm_w = (ab[2] - ab[0]) if ampm else 0
    ampm_h = (ab[3] - ab[1]) if ampm else 0
    total_clk_w = cw_px + ampm_gap + ampm_w
    clk_x = scx_mid - total_clk_w // 2
    draw.text((clk_x - cb[0], cur_y - cb[1]), time_str, font=f_clock, fill=pal.text_primary)
    if ampm:
        draw.text(
            (clk_x + cw_px + ampm_gap - ab[0], cur_y + ch_px - ampm_h - int(2 * sc) - ab[1]),
            ampm,
            font=f_ampm,
            fill=pal.text_muted,
        )
    cur_y += ch_px + int(16 * sc)

    date_fmt = "%A, %B %-d" if config.display.date_format == "%A, %B %-d, %Y" else config.display.date_format
    date_str = _safe_strftime(now, date_fmt)
    _draw_text_aligned(draw, scx_mid, cur_y, _truncate_px(draw, date_str, f_date, sw_in), f_date, pal.text_secondary, align="center")
    cur_y += _text_size(draw, date_str, f_date)[1] + int(16 * sc)

    # Compact live NOW bar right below date when an event is currently underway
    up_next = _find_up_next(state.calendar.events, now) if (state.calendar and state.calendar.events) else None
    if up_next is not None and up_next[0] == "NOW":
        ev = up_next[1]
        pill_h = int(round(44 * sc))
        draw.rounded_rectangle(
            [sx0, cur_y, sx_end, cur_y + pill_h],
            radius=int(round(12 * sc)),
            fill=pal.row_highlight,
        )
        rem_str = f"{_format_duration_short(ev.end - now)} left"
        rem_w = _draw_text_aligned(draw, sx_end - int(12 * sc), cur_y + int(10 * sc), rem_str, f_now_lbl, pal.text_secondary, align="right")
        nw_px = _draw_text_aligned(draw, sx0 + int(12 * sc), cur_y + int(10 * sc), "NOW", f_now_lbl, pal.accent)
        title_x = sx0 + int(12 * sc) + nw_px + int(10 * sc)
        title_max = (sx_end - int(12 * sc) - rem_w - int(10 * sc)) - title_x
        if title_max > 24:
            draw.text((title_x, cur_y + int(8 * sc)), _truncate_px(draw, ev.summary, f_now_title, title_max), font=f_now_title, fill=pal.text_primary)
        # Slim progress underline inside NOW pill
        total_s = max(1.0, (ev.end - ev.start).total_seconds())
        frac = max(0.05, min(1.0, (now - ev.start).total_seconds() / total_s))
        bar_y = cur_y + pill_h - int(6 * sc)
        bar_w = sw_in - int(24 * sc)
        bar_h = max(3, int(round(4 * sc)))
        draw.rounded_rectangle([sx0 + int(12 * sc), bar_y, sx0 + int(12 * sc) + bar_w, bar_y + bar_h], radius=bar_h // 2, fill=pal.bar_track)
        draw.rounded_rectangle([sx0 + int(12 * sc), bar_y, sx0 + int(12 * sc) + max(bar_h, int(round(bar_w * frac))), bar_y + bar_h], radius=bar_h // 2, fill=pal.accent)
        cur_y += pill_h + int(16 * sc)

    # --- 1B. Current Weather + Compact 4-Day Mini Forecast ---
    if config.weather.enabled:
        draw.line([(sx0, cur_y), (sx_end, cur_y)], fill=pal.divider, width=max(1, int(round(1.5 * sc))))
        cur_y += int(16 * sc)
        wx = state.weather
        if wx is None:
            msg = "Updating weather…" if state.refreshing_weather else (state.weather_error or "Weather unavailable")
            draw.text((sx0, cur_y + int(8 * sc)), _truncate_px(draw, msg, f_wx_meta, sw_in), font=f_wx_meta, fill=pal.text_muted)
            cur_y += int(48 * sc)
        else:
            cur = wx.current
            deg_unit = "F" if cur.temp_unit.endswith("F") else "C"
            cond = describe_wmo(cur.weather_code)

            draw.text((sx0, cur_y), _truncate_px(draw, wx.location_name, f_wx_city, int(sw_in * 0.50)), font=f_wx_city, fill=pal.accent)
            _draw_text_aligned(draw, sx_end, cur_y + int(1 * sc), _truncate_px(draw, cond, f_wx_cond, int(sw_in * 0.52)), f_wx_cond, pal.text_primary, align="right")
            cur_y += int(34 * sc)

            icon_sz = int(round(82 * sc))
            icon_im = render_weather_icon_rgba(wmo_icon_kind(cur.weather_code, cur.is_day), icon_sz, pal)
            img.alpha_composite(icon_im, dest=(sx0, cur_y))

            temp_str = f"{round(cur.temperature)}°"
            tb = draw.textbbox((0, 0), temp_str, font=f_wx_temp)
            tw_px, th_px = tb[2] - tb[0], tb[3] - tb[1]
            tx = sx0 + icon_sz + int(10 * sc)
            ty = cur_y + (icon_sz - th_px) // 2 - int(2 * sc)
            draw.text((tx - tb[0], ty - tb[1]), temp_str, font=f_wx_temp, fill=pal.temp)
            ub = draw.textbbox((0, 0), deg_unit, font=f_wx_unit)
            draw.text(
                (tx + tw_px + int(2 * sc) - ub[0], ty + th_px - (ub[3] - ub[1]) - int(2 * sc) - ub[1]),
                deg_unit,
                font=f_wx_unit,
                fill=pal.text_muted,
            )

            if wx.daily:
                d0 = wx.daily[0]
                _draw_text_aligned(draw, sx_end, cur_y + int(6 * sc), f"H {round(d0.temp_max)}° · L {round(d0.temp_min)}°", f_wx_meta, pal.text_secondary, align="right")
                _draw_text_aligned(draw, sx_end, cur_y + int(32 * sc), f"Feels {round(cur.apparent_temperature)}°", f_wx_meta, pal.text_muted, align="right")
                if wx.stale:
                    _draw_text_aligned(draw, sx_end, cur_y + int(58 * sc), "Offline cache", f_wx_meta, pal.warn, align="right")
                else:
                    r_pct = d0.precip_probability
                    _draw_text_aligned(draw, sx_end, cur_y + int(58 * sc), f"Rain {r_pct}%", f_wx_meta, pal.accent if r_pct >= 50 else pal.text_muted, align="right")
            else:
                _draw_text_aligned(draw, sx_end, cur_y + int(28 * sc), f"Feels {round(cur.apparent_temperature)}°", f_wx_meta, pal.text_muted, align="right")

            cur_y += icon_sz + int(16 * sc)

            # Compact 4-day mini forecast strip (Today + next 3 days)
            if wx.daily:
                days_4 = wx.daily[:4]
                col_w = sw_in / max(1, len(days_4))
                m_sz = int(round(42 * sc))
                for d_idx, d_fc in enumerate(days_4):
                    dcx = int(round(sx0 + (d_idx + 0.5) * col_w))
                    dlbl = "Today" if d_idx == 0 else _safe_strftime(datetime.combine(d_fc.day, datetime.min.time()), "%a")
                    _draw_text_aligned(draw, dcx, cur_y, dlbl, f_mini_day_b if d_idx == 0 else f_mini_day, pal.text_primary if d_idx == 0 else pal.text_muted, align="center")
                    m_im = render_weather_icon_rgba(wmo_icon_kind(d_fc.weather_code, True), m_sz, pal)
                    img.alpha_composite(m_im, dest=(dcx - m_sz // 2, cur_y + int(24 * sc)))
                    _draw_text_aligned(draw, dcx, cur_y + int(72 * sc), f"{round(d_fc.temp_max)}°", f_mini_hi, pal.temp if d_idx == 0 else pal.text_primary, align="center")
                    _draw_text_aligned(draw, dcx, cur_y + int(98 * sc), f"{round(d_fc.temp_min)}°", f_mini_lo, pal.text_muted, align="center")
                    if d_fc.precip_probability >= 20:
                        _draw_text_aligned(draw, dcx, cur_y + int(121 * sc), f"{d_fc.precip_probability}%", f_mini_rain, pal.accent if d_fc.precip_probability >= 50 else pal.text_muted, align="center")
                cur_y += int(146 * sc)

    # --- 1C. Todoist Tasks Pane (fills bottom of left sidebar cleanly) ---
    sidebar_max_y = pad + full_h - int(18 * sc)
    if cur_y + int(70 * sc) <= sidebar_max_y:
        draw.line([(sx0, cur_y), (sx_end, cur_y)], fill=pal.divider, width=max(1, int(round(1.5 * sc))))
        cur_y += int(16 * sc)

        if config.todoist.enabled:
            td = state.todoist
            hdr_w = _draw_text_aligned(draw, sx0, cur_y, config.todoist.title, f_sec, pal.text_primary)
            if td and td.tasks:
                cnt_txt = str(len(td.tasks))
                cw_b, ch_b = _text_size(draw, cnt_txt, f_task_due)
                bh = max(ch_b + int(8 * sc), int(round(24 * sc)))
                bw = max(bh, cw_b + int(14 * sc))
                bx = sx0 + hdr_w + int(12 * sc)
                by = cur_y + int(4 * sc)
                draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=bh // 2, fill=pal.row_highlight)
                nb = draw.textbbox((0, 0), cnt_txt, font=f_task_due)
                draw.text((bx + (bw - (nb[2] - nb[0])) // 2 - nb[0], by + (bh - (nb[3] - nb[1])) // 2 - nb[1]), cnt_txt, font=f_task_due, fill=pal.accent)

            right_tag = "Offline" if (td and td.stale) else "Todoist"
            _draw_text_aligned(draw, sx_end, cur_y + int(7 * sc), right_tag, f_task_sub, pal.warn if (td and td.stale) else pal.text_muted, align="right")
            cur_y += int(46 * sc)

            has_token = bool(config.todoist.api_token.strip())
            if td is None:
                if state.refreshing_todoist:
                    draw.text((sx0, cur_y), "Loading tasks…", font=f_task_sub, fill=pal.text_muted)
                elif state.todoist_error:
                    for ln in _wrap_text_px(draw, state.todoist_error, f_task_sub, sw_in, sw_in, max_lines=3):
                        draw.text((sx0, cur_y), ln, font=f_task_sub, fill=pal.warn)
                        cur_y += int(24 * sc)
                elif not has_token:
                    for msg_line in (
                        "Add your Todoist API token in",
                        "config.toml under [todoist] to",
                        "show tasks here.",
                        "",
                        "Todoist → Settings →",
                        "Integrations → Developer",
                    ):
                        if msg_line:
                            draw.text((sx0, cur_y), msg_line, font=f_task_sub, fill=pal.text_muted)
                        cur_y += int(24 * sc)
            elif not td.tasks:
                if td.error:
                    for ln in _wrap_text_px(draw, td.error, f_task_sub, sw_in, sw_in, max_lines=3):
                        draw.text((sx0, cur_y), ln, font=f_task_sub, fill=pal.warn)
                        cur_y += int(24 * sc)
                else:
                    draw.text((sx0, cur_y + int(6 * sc)), "All caught up!", font=f_task, fill=pal.text_muted)
            else:
                cb_sz = max(14, int(round(18 * sc * min(1.2, fs))))
                t_ref = draw.textbbox((0, 0), "Ag", font=f_task)
                t_ref_h = t_ref[3] - t_ref[1]
                t_line_h = max(int(round(26 * sc * fs)), t_ref_h + int(6 * sc))
                task_gap = max(8, int(round(11 * sc)))

                p_colors = {
                    4: pal.cal_colors.get("red", (pal.warn, pal.row_highlight))[0],
                    3: pal.temp,
                    2: pal.accent,
                    1: pal.text_muted,
                }
                red_fg, red_bg = pal.cal_colors.get("red", (pal.warn, pal.row_highlight))
                acc_fg, acc_bg = pal.cal_colors.get("cyan", (pal.accent, pal.row_highlight))

                shown = 0
                for task in td.tasks:
                    due_pill_w = 0
                    due_txt = task.due_label
                    if due_txt:
                        dw, _ = _text_size(draw, due_txt, f_task_due)
                        due_pill_w = dw + int(18 * sc)

                    text_x = sx0 + cb_sz + int(12 * sc)
                    first_w = (sx_end - due_pill_w - (int(10 * sc) if due_pill_w else 0)) - text_x
                    next_w = sx_end - text_x
                    if first_w < int(80 * sc):
                        first_w = next_w
                        due_pill_w = 0
                        due_txt = ""

                    t_font = f_task_b if (task.priority >= 4 or task.is_overdue) else f_task
                    lines = _wrap_text_px(draw, task.content, t_font, first_w, next_w, max_lines=2)
                    item_h = max(cb_sz, len(lines) * t_line_h)

                    # Reserve space for "+N more" if more tasks remain
                    rem_after = len(td.tasks) - shown - 1
                    reserve = int(28 * sc) if rem_after > 0 else 0
                    if cur_y + item_h + reserve > sidebar_max_y:
                        left_cnt = len(td.tasks) - shown
                        draw.text((sx0 + int(4 * sc), cur_y), f"+{left_cnt} more tasks", font=f_task_sub, fill=pal.text_muted)
                        break

                    # Crisp rounded checkbox
                    box_y = cur_y + (t_line_h - cb_sz) // 2
                    p_col = p_colors.get(task.priority, pal.text_muted)
                    draw.rounded_rectangle(
                        [sx0, box_y, sx0 + cb_sz, box_y + cb_sz],
                        radius=max(4, int(round(5 * sc))),
                        outline=p_col,
                        width=max(2, int(round(2 * sc))),
                    )

                    # Task text (word-wrapped)
                    for l_idx, l_txt in enumerate(lines):
                        ly = cur_y + l_idx * t_line_h + (t_line_h - t_ref_h) // 2 - t_ref[1]
                        draw.text((text_x, ly), l_txt, font=t_font, fill=pal.text_primary)

                    # Subtle due badge on line 0 right
                    if due_txt and due_pill_w > 0:
                        db = draw.textbbox((0, 0), due_txt, font=f_task_due)
                        dw_px, dh_px = db[2] - db[0], db[3] - db[1]
                        ph = max(dh_px + int(8 * sc), int(round(22 * sc)))
                        px1 = sx_end - due_pill_w
                        py1 = cur_y + (t_line_h - ph) // 2
                        if task.is_overdue:
                            p_bg, p_fg = red_bg, red_fg
                        elif due_txt == "Today":
                            p_bg, p_fg = acc_bg, acc_fg
                        else:
                            p_bg, p_fg = pal.row_highlight, pal.text_muted
                        draw.rounded_rectangle([px1, py1, sx_end, py1 + ph], radius=ph // 2, fill=p_bg)
                        draw.text((px1 + (due_pill_w - dw_px) // 2 - db[0], py1 + (ph - dh_px) // 2 - db[1]), due_txt, font=f_task_due, fill=p_fg)

                    cur_y += item_h + task_gap
                    shown += 1
        elif state.calendar and state.calendar.events:
            # Todoist disabled: show quiet "Up Next" upcoming events list in lower sidebar
            draw.text((sx0, cur_y), "Up Next", font=f_sec, fill=pal.text_primary)
            cur_y += int(44 * sc)
            upcoming = [e for e in state.calendar.events if not e.all_day and e.end > now][:8]
            if not upcoming:
                draw.text((sx0, cur_y), "Clear schedule ahead", font=f_task_sub, fill=pal.text_muted)
            else:
                for ev in upcoming:
                    if cur_y + int(46 * sc) > sidebar_max_y:
                        break
                    fg_c, _ = pal.cal_colors.get(ev.color, pal.cal_colors["cyan"])
                    t_lbl = _format_human_time(ev.start, config.display.clock_24h)
                    draw.text((sx0, cur_y), t_lbl, font=f_task_due, fill=fg_c)
                    draw.text((sx0, cur_y + int(20 * sc)), _truncate_px(draw, ev.summary, f_task, sw_in), font=f_task, fill=pal.text_primary)
                    cur_y += int(52 * sc)

    # =========================================================================
    # 2. FULL-HEIGHT RIGHT CARD: Spacious Calendar (Grid or Agenda)
    # =========================================================================
    if config.calendar.enabled:
        draw_card(cal_x, pad, cal_w, full_h)
        cx0 = cal_x + card_pad
        cx_end = cal_x + cal_w - card_pad
        cw_in = cx_end - cx0
        cur_y = pad + int(20 * sc)

        title_w = _draw_text_aligned(draw, cx0, cur_y, "Calendar", f_sec, pal.text_primary)
        cal = state.calendar

        if calendar_view == "grid":
            grid_preview = build_calendar_grid(
                cal.events if cal else [],
                now.date(),
                weeks=config.calendar.grid_weeks,
                week_start=config.calendar.week_start,
            )
            first_d = grid_preview[0][0][0]
            last_d = grid_preview[-1][-1][0]
            if first_d.year == last_d.year and first_d.month == last_d.month:
                range_lbl = _safe_strftime(datetime.combine(first_d, datetime.min.time()), "%B %Y")
            elif first_d.year == last_d.year:
                m1 = _safe_strftime(datetime.combine(first_d, datetime.min.time()), "%b")
                m2 = _safe_strftime(datetime.combine(last_d, datetime.min.time()), "%b %Y")
                range_lbl = f"{m1} – {m2}"
            else:
                m1 = _safe_strftime(datetime.combine(first_d, datetime.min.time()), "%b %Y")
                m2 = _safe_strftime(datetime.combine(last_d, datetime.min.time()), "%b %Y")
                range_lbl = f"{m1} – {m2}"
            draw.text((cx0 + title_w + int(16 * sc), cur_y + int(6 * sc)), range_lbl, font=f_legend, fill=pal.text_muted)

        # Subtle dot-prefixed feed legend on right
        if cal and cal.feed_names:
            lx = cx_end
            dot_r = max(4, int(round(5 * sc)))
            for name, color in reversed(cal.feed_names):
                fg_c, _ = pal.cal_colors.get(color, pal.cal_colors["cyan"])
                nw, nh = _text_size(draw, name, f_legend)
                lx -= nw
                draw.text((lx, cur_y + int(6 * sc)), name, font=f_legend, fill=pal.text_muted)
                lx -= int(10 * sc) + dot_r * 2
                cy_dot = cur_y + int(6 * sc) + nh // 2 + int(2 * sc)
                draw.ellipse([lx, cy_dot - dot_r, lx + dot_r * 2, cy_dot + dot_r], fill=fg_c)
                lx -= int(20 * sc)

        cur_y += int(46 * sc)
        max_y = pad + full_h - int(20 * sc)

        if cal is None:
            msg = "Loading calendars…" if state.refreshing_calendar else (state.calendar_error or "No calendar configured")
            draw.text((cx0, cur_y + int(12 * sc)), msg, font=f_ev_title, fill=pal.text_muted)
        elif calendar_view == "grid":
            _render_fb_calendar_grid(
                img=img,
                draw=draw,
                x0=cx0,
                y0=cur_y - int(4 * sc),
                width=cw_in,
                height=max_y - (cur_y - int(4 * sc)),
                calendar=cal,
                config=config,
                now=now,
                pal=pal,
                font_reg_path=font_reg_path,
                font_bold_path=font_bold_path,
                sc=sc,
            )
        elif not cal.events:
            draw.text((cx0, cur_y + int(12 * sc)), f"No upcoming events in the next {config.calendar.days_ahead} days.", font=f_ev_title, fill=pal.text_muted)
        else:
            grouped = _group_events_by_day(cal.events, now.date(), config.calendar.days_ahead)
            today = now.date()

            first_next_uid: str | None = None
            for d_date, d_evs in grouped:
                if d_date == today:
                    for ev in d_evs:
                        if not ev.all_day and ev.start > now:
                            first_next_uid = ev.uid
                            break
                    break

            time_col_w = int(round((168 if config.display.clock_24h else 210) * sc * min(1.25, fs)))
            row_h = int(round(48 * sc * fs))
            pill_row_h = int(round(44 * sc * fs))
            day_hdr_h = int(round(38 * sc * fs))

            for g_idx, (d_date, d_evs) in enumerate(grouped):
                if cur_y + day_hdr_h > max_y:
                    break
                if g_idx > 0:
                    cur_y += int(14 * sc)
                is_today = d_date == today
                if is_today:
                    day_lbl = f"Today  ·  {_safe_strftime(datetime.combine(d_date, datetime.min.time()), '%a, %b %-d')}"
                elif d_date == today + timedelta(days=1):
                    day_lbl = f"Tomorrow  ·  {_safe_strftime(datetime.combine(d_date, datetime.min.time()), '%a, %b %-d')}"
                else:
                    day_lbl = _safe_strftime(datetime.combine(d_date, datetime.min.time()), "%A, %b %-d")

                lw_d = _draw_text_aligned(draw, cx0, cur_y, day_lbl, f_day_hdr, pal.accent if is_today else pal.text_secondary)
                line_y = cur_y + int(16 * sc * fs)
                draw.line([(cx0 + lw_d + int(18 * sc), line_y), (cx_end, line_y)], fill=pal.divider, width=max(1, int(round(1.5 * sc))))
                cur_y += day_hdr_h

                all_days = [e for e in d_evs if e.all_day]
                timed = [e for e in d_evs if not e.all_day]

                if all_days and cur_y + pill_row_h <= max_y:
                    px = cx0
                    pill_h = int(round(36 * sc * fs))
                    for ev in all_days:
                        fg_c, bg_c = pal.cal_colors.get(ev.color, pal.cal_colors["green"])
                        lbl = f"{ev.summary}"
                        tw_p, th_p = _text_size(draw, lbl, f_pill)
                        pw = min(cw_in - (px - cx0), tw_p + int(32 * sc))
                        if pw < int(80 * sc):
                            break
                        draw.rounded_rectangle([px, cur_y + int(2 * sc), px + pw, cur_y + int(2 * sc) + pill_h], radius=pill_h // 2, fill=bg_c)
                        draw.text((px + int(16 * sc), cur_y + int(2 * sc) + (pill_h - th_p) // 2 - int(2 * sc)), _truncate_px(draw, lbl, f_pill, pw - int(32 * sc)), font=f_pill, fill=fg_c)
                        px += pw + int(12 * sc)
                    cur_y += pill_row_h

                for ev in timed:
                    if cur_y + row_h > max_y:
                        break
                    is_now = ev.start <= now < ev.end
                    is_past = is_today and (ev.end <= now)
                    fg_c, bg_c = pal.cal_colors.get(ev.color, pal.cal_colors["cyan"])

                    if is_now:
                        draw.rounded_rectangle(
                            [cx0 - int(10 * sc), cur_y, cx_end + int(10 * sc), cur_y + row_h - int(4 * sc)],
                            radius=int(12 * sc),
                            fill=pal.row_highlight,
                        )
                        bar_w = max(4, int(round(5 * sc)))
                        draw.rounded_rectangle(
                            [cx0 - int(2 * sc), cur_y + int(6 * sc), cx0 - int(2 * sc) + bar_w, cur_y + row_h - int(10 * sc)],
                            radius=bar_w // 2,
                            fill=pal.accent,
                        )
                    else:
                        dot_r = max(4, int(round(5 * sc)))
                        dot_y = cur_y + (row_h - int(4 * sc)) // 2
                        draw.ellipse([cx0, dot_y - dot_r, cx0 + dot_r * 2, dot_y + dot_r], fill=pal.text_past if is_past else fg_c)

                    t_str = f"{_format_time_short(ev.start, config.display.clock_24h)} – {_format_time_short(ev.end, config.display.clock_24h)}"
                    t_font = f_ev_time_b if is_now else f_ev_time
                    t_fill = pal.text_primary if is_now else (pal.text_past if is_past else (pal.text_secondary if is_today else pal.text_muted))
                    tx = cx0 + int(22 * sc)
                    text_y = cur_y + int(8 * sc)
                    draw.text((tx, text_y), t_str, font=t_font, fill=t_fill)

                    tag_w = _draw_text_aligned(
                        draw,
                        cx_end,
                        text_y + int(2 * sc),
                        ev.calendar_name,
                        f_ev_tag,
                        pal.text_past if is_past else fg_c,
                        align="right",
                    )

                    hint_w = 0
                    hint_txt = ""
                    if ev.uid == first_next_uid and not is_past and not is_now:
                        hint_txt = _format_countdown(ev.start - now)
                        hint_w = _text_size(draw, hint_txt, f_ev_tag)[0] + int(26 * sc)

                    sum_x = tx + time_col_w
                    sum_max = (cx_end - tag_w - int(22 * sc) - hint_w) - sum_x
                    s_font = f_ev_title_b if is_now else f_ev_title
                    s_fill = pal.text_primary if is_now else (pal.text_past if is_past else pal.text_primary)
                    sum_txt = ev.summary
                    if ev.location:
                        cand = f"{ev.summary}  ·  {ev.location}"
                        if _text_size(draw, cand, s_font)[0] <= sum_max:
                            sum_txt = cand
                    drawn_sum = _truncate_px(draw, sum_txt, s_font, sum_max)
                    draw.text((sum_x, text_y - int(1 * sc)), drawn_sum, font=s_font, fill=s_fill)

                    if hint_txt and sum_max > 0:
                        _draw_text_aligned(draw, cx_end - tag_w - int(22 * sc), text_y + int(2 * sc), hint_txt, f_ev_tag, pal.text_muted, align="right")

                    cur_y += row_h

    # =========================================================================
    # 3. WEATHER-ONLY FALLBACK RIGHT CARD (only if calendar.enabled == false)
    # =========================================================================
    elif config.weather.enabled:
        draw_card(cal_x, pad, cal_w, full_h)
        fx0 = cal_x + card_pad
        fx_end = cal_x + cal_w - card_pad
        fw_in = fx_end - fx0
        cur_y = pad + int(24 * sc)

        wx = state.weather
        draw.text((fx0, cur_y), "Forecast", font=f_sec, fill=pal.text_primary)
        cur_y += int(52 * sc)

        if wx is None:
            msg = "Updating forecast…" if state.refreshing_weather else (state.weather_error or "Unavailable")
            draw.text((fx0, cur_y + int(10 * sc)), msg, font=f_fc_day, fill=pal.text_muted)
        else:
            if wx.daily:
                week_lo = min(d.temp_min for d in wx.daily)
                week_hi = max(d.temp_max for d in wx.daily)
                span = max(1.0, week_hi - week_lo)
                fc_row_h = int(round(62 * sc))
                mini_icon_sz = int(round(44 * sc))
                bar_w = int(round(320 * sc))
                bar_h = max(8, int(round(11 * sc)))
                hi_x = fx_end
                bar_x = hi_x - int(72 * sc) - bar_w
                lo_x = bar_x - int(22 * sc)
                rain_x = lo_x - int(80 * sc)
                icon_x = fx0 + int(160 * sc)

                for idx, d_fc in enumerate(wx.daily):
                    day_lbl = "Today" if idx == 0 else _safe_strftime(datetime.combine(d_fc.day, datetime.min.time()), "%A, %b %-d")
                    draw.text((fx0, cur_y + int(10 * sc)), day_lbl, font=f_fc_day_b if idx == 0 else f_fc_day, fill=pal.text_primary if idx == 0 else pal.text_secondary)
                    m_im = render_weather_icon_rgba(wmo_icon_kind(d_fc.weather_code, True), mini_icon_sz, pal)
                    img.alpha_composite(m_im, dest=(icon_x, cur_y + int(4 * sc)))
                    if d_fc.precip_probability >= 20:
                        _draw_text_aligned(draw, rain_x, cur_y + int(13 * sc), f"{d_fc.precip_probability}%", f_fc_rain, pal.accent if d_fc.precip_probability >= 50 else pal.text_muted, align="right")
                    _draw_text_aligned(draw, lo_x, cur_y + int(11 * sc), f"{round(d_fc.temp_min)}°", f_fc_num, pal.text_muted, align="right")
                    by = cur_y + int(20 * sc)
                    draw.rounded_rectangle([bar_x, by, bar_x + bar_w, by + bar_h], radius=bar_h // 2, fill=pal.bar_track)
                    start_f = (d_fc.temp_min - week_lo) / span
                    end_f = (d_fc.temp_max - week_lo) / span
                    bx1 = bar_x + int(round(start_f * bar_w))
                    bx2 = max(bx1 + bar_h, bar_x + int(round(end_f * bar_w)))
                    mid_f = (start_f + end_f) / 2.0
                    pill_col = tuple(int(round(pal.bar_cool[i] * (1 - mid_f) + pal.bar_warm[i] * mid_f)) for i in range(3))
                    draw.rounded_rectangle([bx1, by, bx2, by + bar_h], radius=bar_h // 2, fill=pill_col)
                    _draw_text_aligned(draw, hi_x, cur_y + int(11 * sc), f"{round(d_fc.temp_max)}°", f_fc_num_b if idx == 0 else f_fc_num, pal.temp if idx == 0 else pal.text_primary, align="right")
                    cur_y += fc_row_h

            cur_y += int(24 * sc)
            draw.line([(fx0, cur_y), (fx_end, cur_y)], fill=pal.divider, width=max(1, int(round(1.5 * sc))))
            cur_y += int(24 * sc)
            draw.text((fx0, cur_y), "Next Hours", font=f_day_hdr, fill=pal.text_secondary)
            cur_y += int(42 * sc)

            if wx.hourly:
                n_slots = 6
                step = 3 if len(wx.hourly) >= n_slots * 3 else 1
                slots = [wx.hourly[i] for i in range(0, len(wx.hourly), step)][:n_slots]
                col_w = fw_in // max(1, len(slots))
                h_icon_sz = int(round(48 * sc))
                for s_idx, hf in enumerate(slots):
                    scx = fx0 + s_idx * col_w + col_w // 2
                    hr_lbl = hf.time.strftime("%H:%M") if config.display.clock_24h else f"{hf.time.hour % 12 or 12} {'AM' if hf.time.hour < 12 else 'PM'}"
                    _draw_text_aligned(draw, scx, cur_y, hr_lbl, f_hr_lbl, pal.text_muted, align="center")
                    is_hr_day = 6 <= hf.time.hour < 19
                    h_im = render_weather_icon_rgba(wmo_icon_kind(hf.weather_code, is_hr_day), h_icon_sz, pal)
                    img.alpha_composite(h_im, dest=(scx - h_icon_sz // 2, cur_y + int(30 * sc)))
                    _draw_text_aligned(draw, scx, cur_y + int(86 * sc), f"{round(hf.temperature)}°", f_hr_temp, pal.text_primary if s_idx == 0 else pal.text_secondary, align="center")
                    if hf.precip_probability >= 20:
                        _draw_text_aligned(draw, scx, cur_y + int(122 * sc), f"{hf.precip_probability}%", f_fc_rain, pal.accent if hf.precip_probability >= 50 else pal.text_muted, align="center")


def _render_fb_calendar_grid(
    img: "Image.Image",
    draw: "ImageDraw.ImageDraw",
    x0: int,
    y0: int,
    width: int,
    height: int,
    calendar: CalendarSnapshot,
    config: AppConfig,
    now: datetime,
    pal: FBPalette,
    font_reg_path: str | None,
    font_bold_path: str | None,
    sc: float,
) -> None:
    """Render a modern 7-column x N-week visual block calendar inside the Calendar card."""
    today = now.date()
    weeks = max(2, min(5, config.calendar.grid_weeks))
    week_start = config.calendar.week_start
    fs = max(0.75, min(1.6, config.display.font_scale))
    day_names = (
        ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
        if week_start == "sunday"
        else ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
    )
    today_col = (today.weekday() + 1) % 7 if week_start == "sunday" else today.weekday()

    # Large distance-readable typography sized for the full-height calendar pane
    if weeks <= 2:
        day_num_pt, ev_pt, time_pt, tag_pt = 24 * fs, 20 * fs, 17 * fs, 15 * fs
        slot_gap = max(4, int(round(6 * sc)))
        hdr_band_h = max(36, int(round(44 * sc * min(1.25, fs))))
    elif weeks == 3:
        day_num_pt, ev_pt, time_pt, tag_pt = 22 * fs, 19 * fs, 16 * fs, 14 * fs
        slot_gap = max(3, int(round(5 * sc)))
        hdr_band_h = max(34, int(round(40 * sc * min(1.25, fs))))
    elif weeks == 4:
        day_num_pt, ev_pt, time_pt, tag_pt = 20 * fs, 17 * fs, 15 * fs, 13 * fs
        slot_gap = max(2, int(round(4 * sc)))
        hdr_band_h = max(30, int(round(36 * sc * min(1.2, fs))))
    else:
        day_num_pt, ev_pt, time_pt, tag_pt = 18 * fs, 15 * fs, 13 * fs, 12 * fs
        slot_gap = max(1, int(round(3 * sc)))
        hdr_band_h = max(26, int(round(32 * sc * min(1.15, fs))))

    f_wkday = _make_font(font_bold_path, int(round(16 * sc * min(1.2, fs))))
    f_day = _make_font(font_bold_path, int(round(day_num_pt * sc)))
    f_today_lbl = _make_font(font_bold_path, int(round(tag_pt * sc)))
    f_allday = _make_font(font_bold_path, int(round(max(11.0, ev_pt - 1.0) * sc)))
    f_ev_time = _make_font(font_bold_path, int(round(time_pt * sc)))
    f_ev_title = _make_font(font_reg_path, int(round(ev_pt * sc)))
    f_ev_title_b = _make_font(font_bold_path, int(round(ev_pt * sc)))
    f_more = _make_font(font_reg_path, int(round(tag_pt * sc)))

    gap_x = max(4, int(round(8 * sc)))
    gap_y = max(4, int(round(8 * sc)))
    cell_radius = max(6, int(round(12 * sc)))
    cell_pad_x = max(6, int(round(9 * sc)))
    cell_pad_t = max(5, int(round(7 * sc)))
    cell_pad_b = max(5, int(round(7 * sc)))
    wkday_h = max(18, int(round(26 * sc)))
    is_rgba = img.mode == "RGBA"

    # Weekday header bar
    for c_idx, dname in enumerate(day_names):
        col_x1 = x0 + round(c_idx * (width + gap_x) / 7.0)
        col_x2 = x0 + round((c_idx + 1) * (width + gap_x) / 7.0) - gap_x
        col_cx = (col_x1 + col_x2) // 2
        _draw_text_aligned(
            draw,
            col_cx,
            y0 + int(2 * sc),
            dname,
            f_wkday,
            pal.accent if c_idx == today_col else pal.text_muted,
            align="center",
        )

    grid_y0 = y0 + wkday_h
    grid_h = max(80, height - wkday_h)
    grid = build_calendar_grid(calendar.events, today, weeks=weeks, week_start=week_start)

    past_rgb = _scale_rgb(pal.card, 0.72)
    upcoming_rgb = _blend_rgb(pal.card, pal.card_border, 0.24)
    past_border = _scale_rgb(pal.divider, 0.90)
    past_pill_rgb = _scale_rgb(pal.card, 0.92)
    now_pill_rgb = _blend_rgb(pal.row_highlight, pal.accent, 0.16)

    for w_idx, week_row in enumerate(grid):
        ry1 = grid_y0 + round(w_idx * (grid_h + gap_y) / weeks)
        ry2 = grid_y0 + round((w_idx + 1) * (grid_h + gap_y) / weeks) - gap_y
        if ry2 <= ry1 + 20:
            continue

        for c_idx, (cell_date, cell_events) in enumerate(week_row):
            rx1 = x0 + round(c_idx * (width + gap_x) / 7.0)
            rx2 = x0 + round((c_idx + 1) * (width + gap_x) / 7.0) - gap_x
            cell_w = rx2 - rx1
            if cell_w < 24:
                continue

            is_today = cell_date == today
            is_past = cell_date < today

            if is_today:
                box_fill = (*pal.row_highlight, 242) if is_rgba else pal.row_highlight
                box_outline = pal.accent
                box_bw = max(2, int(round(2 * sc)))
            elif is_past:
                box_fill = (*past_rgb, 204) if is_rgba else past_rgb
                box_outline = past_border
                box_bw = max(1, int(round(1 * sc)))
            else:
                box_fill = (*upcoming_rgb, 228) if is_rgba else upcoming_rgb
                box_outline = pal.card_border
                box_bw = max(1, int(round(1 * sc)))

            draw.rounded_rectangle(
                [rx1, ry1, rx2, ry2],
                radius=cell_radius,
                fill=box_fill,
                outline=box_outline,
                width=box_bw,
            )

            in_x = rx1 + cell_pad_x
            in_w = max(12, cell_w - cell_pad_x * 2)
            show_month = (cell_date.day == 1) or (w_idx == 0 and c_idx == 0)
            day_txt = (
                _safe_strftime(datetime.combine(cell_date, datetime.min.time()), "%b %-d")
                if show_month
                else str(cell_date.day)
            )

            if is_today:
                num_txt = str(cell_date.day)
                nb = draw.textbbox((0, 0), num_txt, font=f_day)
                nw, nh = nb[2] - nb[0], nb[3] - nb[1]
                badge_h = max(nh + int(8 * sc), int(round(24 * sc)))
                badge_w = max(badge_h, nw + int(14 * sc))
                bx1 = in_x
                by1 = ry1 + cell_pad_t - int(1 * sc)
                draw.rounded_rectangle(
                    [bx1, by1, bx1 + badge_w, by1 + badge_h],
                    radius=badge_h // 2,
                    fill=pal.accent,
                )
                draw.text(
                    (bx1 + (badge_w - nw) // 2 - nb[0], by1 + (badge_h - nh) // 2 - nb[1]),
                    num_txt,
                    font=f_day,
                    fill=pal.bg,
                )
                # Quiet "Today" tag right-aligned inside today's box header
                if in_w - badge_w >= int(48 * sc):
                    _draw_text_aligned(
                        draw,
                        rx2 - cell_pad_x,
                        by1 + (badge_h - _text_size(draw, "Today", f_today_lbl)[1]) // 2 - int(1 * sc),
                        "Today",
                        f_today_lbl,
                        pal.accent,
                        align="right",
                    )
            else:
                day_color = pal.text_past if is_past else pal.text_primary
                if show_month and not is_past and cell_date.day == 1:
                    # Subtle month accent prefix on the 1st of a new month
                    mon_str = _safe_strftime(datetime.combine(cell_date, datetime.min.time()), "%b ")
                    mw = _draw_text_aligned(draw, in_x, ry1 + cell_pad_t, mon_str, f_day, pal.text_secondary)
                    draw.text((in_x + mw, ry1 + cell_pad_t), str(cell_date.day), font=f_day, fill=pal.text_primary)
                else:
                    draw.text((in_x, ry1 + cell_pad_t), day_txt, font=f_day, fill=day_color)

            # Event items inside the day box (adaptive word wrapping!)
            ev_y = ry1 + hdr_band_h
            avail_h = (ry2 - cell_pad_b) - ev_y
            if avail_h < int(18 * sc) or not cell_events:
                continue

            bar_w = max(3, int(round(3 * sc)))
            line_h = max(14, int(round((ev_pt + 4) * sc)))
            pad_v = max(2, int(round(4 * sc)))
            more_h = max(14, int(round((tag_pt + 4) * sc)))

            # Stable typographic vertical centering offsets (avoids per-line ascender bounce)
            allday_ref = draw.textbbox((0, 0), "Ag", font=f_allday)
            allday_ref_h = allday_ref[3] - allday_ref[1]
            title_ref = draw.textbbox((0, 0), "Ag", font=f_ev_title)
            title_ref_h = title_ref[3] - title_ref[1]
            title_b_ref = draw.textbbox((0, 0), "Ag", font=f_ev_title_b)
            title_b_ref_h = title_b_ref[3] - title_b_ref[1]
            time_ref = draw.textbbox((0, 0), "8:30p", font=f_ev_time)
            time_ref_h = time_ref[3] - time_ref[1]

            def _plan_cell(max_l: int) -> tuple[list[tuple[CalendarEvent, list[str], int, bool, bool, str]], int]:
                measured: list[tuple[CalendarEvent, list[str], int, bool, bool, str]] = []
                for ev in cell_events:
                    is_now = (not ev.all_day) and (ev.start <= now < ev.end)
                    is_ev_past = is_past or (is_today and (not ev.all_day) and ev.end <= now)
                    if ev.all_day:
                        w_lim = max(16, in_w - int(12 * sc))
                        lines = _wrap_text_px(draw, ev.summary, f_allday, w_lim, w_lim, max_lines=max_l)
                        t_str = ""
                    else:
                        t_str = _format_grid_time(ev.start, config.display.clock_24h)
                        tw_px = _text_size(draw, t_str, f_ev_time)[0]
                        bar_off = (int(3 * sc) if is_now else 0) + bar_w + int(5 * sc)
                        right_pad = int(4 * sc) if is_now else 0
                        first_w = (in_w - right_pad) - (bar_off + tw_px + int(5 * sc))
                        next_w = (in_w - right_pad) - bar_off
                        s_font = f_ev_title_b if is_now else f_ev_title
                        if first_w >= int(24 * sc):
                            lines = _wrap_text_px(draw, ev.summary, s_font, first_w, next_w, max_lines=max_l)
                        elif next_w >= int(24 * sc):
                            lines = _wrap_text_px(draw, ev.summary, s_font, max(16, first_w), next_w, max_lines=max_l)
                        else:
                            lines = []
                    n_lines = max(1, len(lines))
                    item_h = pad_v * 2 + n_lines * line_h
                    measured.append((ev, lines, item_h, is_now, is_ev_past, t_str))

                total_h = sum(m[2] for m in measured) + slot_gap * max(0, len(measured) - 1)
                if total_h <= avail_h:
                    return measured, 0

                budget = avail_h - more_h - slot_gap
                fitted: list[tuple[CalendarEvent, list[str], int, bool, bool, str]] = []
                used = 0
                for item in measured:
                    needed = item[2] + (slot_gap if fitted else 0)
                    if used + needed <= budget:
                        fitted.append(item)
                        used += needed
                    else:
                        break
                return fitted, len(measured) - len(fitted)

            # Pick the most generous wrap depth that fits all events (or shows the most events on busy days)
            candidates = (3, 2, 1) if (len(cell_events) <= 2 and weeks <= 3) else (2, 1)
            chosen_items: list[tuple[CalendarEvent, list[str], int, bool, bool, str]] = []
            chosen_hidden = len(cell_events)
            for max_l in candidates:
                cand_items, cand_hidden = _plan_cell(max_l)
                if cand_hidden == 0:
                    chosen_items, chosen_hidden = cand_items, 0
                    break
                if len(cand_items) > len(chosen_items):
                    chosen_items, chosen_hidden = cand_items, cand_hidden

            ey = ev_y
            for ev, lines, item_h, is_now, is_ev_past, t_str in chosen_items:
                fg_c, bg_c = pal.cal_colors.get(ev.color, pal.cal_colors["cyan"])

                if ev.all_day:
                    p_fill = past_pill_rgb if is_ev_past else bg_c
                    p_fg = pal.text_past if is_ev_past else fg_c
                    draw.rounded_rectangle(
                        [in_x, ey, in_x + in_w, ey + item_h],
                        radius=max(4, int(round(6 * sc))),
                        fill=p_fill,
                    )
                    for l_idx, l_txt in enumerate(lines):
                        ly = ey + pad_v + l_idx * line_h + (line_h - allday_ref_h) // 2 - allday_ref[1]
                        draw.text((in_x + int(6 * sc), ly), l_txt, font=f_allday, fill=p_fg)
                else:
                    if is_now:
                        draw.rounded_rectangle(
                            [in_x, ey, in_x + in_w, ey + item_h],
                            radius=max(4, int(round(6 * sc))),
                            fill=now_pill_rgb,
                        )

                    bar_x = in_x + (int(3 * sc) if is_now else 0)
                    bar_color = pal.accent if is_now else (pal.text_past if is_ev_past else fg_c)
                    draw.rounded_rectangle(
                        [bar_x, ey + int(3 * sc), bar_x + bar_w, ey + item_h - int(3 * sc)],
                        radius=bar_w // 2,
                        fill=bar_color,
                    )

                    tx = bar_x + bar_w + int(5 * sc)
                    t_color = pal.accent if is_now else (pal.text_past if is_ev_past else fg_c)
                    tw_px = _text_size(draw, t_str, f_ev_time)[0]
                    time_y = ey + pad_v + (line_h - time_ref_h) // 2 - time_ref[1]
                    draw.text((tx, time_y), t_str, font=f_ev_time, fill=t_color)

                    s_font = f_ev_title_b if is_now else f_ev_title
                    s_ref = title_b_ref if is_now else title_ref
                    s_ref_h = title_b_ref_h if is_now else title_ref_h
                    s_color = pal.text_primary if not is_ev_past else pal.text_past
                    sum_x0 = tx + tw_px + int(5 * sc)
                    for l_idx, l_txt in enumerate(lines):
                        lx = sum_x0 if l_idx == 0 else tx
                        ly = ey + pad_v + l_idx * line_h + (line_h - s_ref_h) // 2 - s_ref[1]
                        draw.text((lx, ly), l_txt, font=s_font, fill=s_color)

                ey += item_h + slot_gap

            if chosen_hidden > 0:
                draw.text(
                    (in_x + int(4 * sc), ey),
                    f"+{chosen_hidden} more",
                    font=f_more,
                    fill=pal.text_muted,
                )


# --- Live Framebuffer Event Loop ---

class FramebufferRunner:
    """Runs pidash directly on /dev/fb0 inside multi-user.target with cached UI + ambient motion."""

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
        self._should_exit = False

    def run(self) -> None:
        if not HAS_PIL:
            raise RuntimeError("Framebuffer mode requires Pillow: sudo apt-get install python3-pil")
        if fcntl is None or termios is None or tty is None:
            raise RuntimeError("Linux framebuffer (/dev/fb0) mode is only available on Linux; use '--renderer window' on Windows/macOS.")

        info = probe_framebuffer(self._config.display.fb_device)
        prev_sigterm = signal.getsignal(signal.SIGTERM)
        prev_sigint = signal.getsignal(signal.SIGINT)

        def _request_stop(_signum: int, _frame: object) -> None:
            self._should_exit = True

        signal.signal(signal.SIGTERM, _request_stop)
        signal.signal(signal.SIGINT, _request_stop)

        stdin_fd: int | None = None
        old_termios = None
        try:
            if sys.stdin.isatty():
                stdin_fd = sys.stdin.fileno()
                old_termios = termios.tcgetattr(stdin_fd)
                tty.setcbreak(stdin_fd)
            if sys.stdout.isatty():
                sys.stdout.write("\x1b[?25l\x1b[2J\x1b[H")
                sys.stdout.flush()
        except OSError:
            stdin_fd = None

        self._store.start()
        t0 = time.monotonic()
        last_ui_sig: tuple[object, ...] | None = None
        cached_overlay: Image.Image | None = None
        cached_pal: FBPalette | None = None
        cached_dimmed = False
        need_static_blit = True

        try:
            while not self._should_exit:
                frame_start = time.monotonic()
                now = datetime.now(self._tz)
                state = self._store.snapshot()
                dimmed = (
                    self._ui_state.dim_override
                    if self._ui_state.dim_override is not None
                    else is_in_dim_window(now, self._config.display.dim_start_hour, self._config.display.dim_end_hour)
                )
                time_bucket = now.strftime("%Y%m%d%H%M%S" if self._config.display.show_seconds else "%Y%m%d%H%M")
                ui_sig = (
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

                if ui_sig != last_ui_sig or cached_overlay is None or cached_pal is None:
                    cached_overlay, cached_pal, cached_dimmed = render_ui_overlay_rgba(
                        info.width, info.height, state, self._config, now, self._ui_state
                    )
                    last_ui_sig = ui_sig
                    need_static_blit = True

                ambient_on = self._ui_state.ambient == "weather"
                if ambient_on or need_static_blit:
                    weather_kind = _current_weather_kind(state, now)
                    img = compose_framebuffer_frame(
                        ui_overlay=cached_overlay,
                        pal=cached_pal,
                        weather_kind=weather_kind,
                        ambient_engine=self._ambient,
                        t_seconds=frame_start - t0,
                        dimmed=cached_dimmed,
                        ambient_enabled=ambient_on,
                    )
                    raw = encode_image_for_fb(img, info)
                    write_frame_to_fb(self._config.display.fb_device, raw)
                    need_static_blit = False

                if ambient_on:
                    target_dt = 1.0 / max(1.0, self._config.display.ambient_fps)
                    elapsed = time.monotonic() - frame_start
                    wait_s = max(0.02, target_dt - elapsed)
                else:
                    wait_s = max(0.25, min(1.0, self._config.display.refresh_ui_seconds))

                if stdin_fd is not None:
                    ready, _, _ = select.select([stdin_fd], [], [], wait_s)
                    if ready:
                        ch = os.read(stdin_fd, 1).decode("utf-8", errors="ignore")
                        if ch:
                            self._handle_key(ch)
                            last_ui_sig = None
                            need_static_blit = True
                else:
                    time.sleep(wait_s)
        finally:
            self._store.stop()
            if stdin_fd is not None and old_termios is not None:
                try:
                    termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_termios)
                except OSError:
                    pass
            try:
                if sys.stdout.isatty():
                    sys.stdout.write("\x1b[?25h")
                    sys.stdout.flush()
            except OSError:
                pass
            signal.signal(signal.SIGTERM, prev_sigterm)
            signal.signal(signal.SIGINT, prev_sigint)

    def _handle_key(self, ch: str) -> None:
        low = ch.lower()
        if low == "q" and not self._config.display.kiosk_mode:
            self._should_exit = True
        elif low == "r":
            self._store.trigger_refresh()
        elif low == "t":
            idx = VALID_THEMES.index(self._ui_state.theme) if self._ui_state.theme in VALID_THEMES else 0
            self._ui_state.theme = VALID_THEMES[(idx + 1) % len(VALID_THEMES)]
        elif low == "l":
            idx = VALID_LAYOUTS.index(self._ui_state.layout) if self._ui_state.layout in VALID_LAYOUTS else 0
            self._ui_state.layout = VALID_LAYOUTS[(idx + 1) % len(VALID_LAYOUTS)]
        elif low == "v":
            idx = VALID_CALENDAR_VIEWS.index(self._ui_state.calendar_view) if self._ui_state.calendar_view in VALID_CALENDAR_VIEWS else 0
            self._ui_state.calendar_view = VALID_CALENDAR_VIEWS[(idx + 1) % len(VALID_CALENDAR_VIEWS)]
        elif low == "a":
            idx = VALID_AMBIENT_MODES.index(self._ui_state.ambient) if self._ui_state.ambient in VALID_AMBIENT_MODES else 0
            self._ui_state.ambient = VALID_AMBIENT_MODES[(idx + 1) % len(VALID_AMBIENT_MODES)]
        elif low == "d":
            self._ui_state.dim_override = True if self._ui_state.dim_override is None else (not self._ui_state.dim_override)

"""TTY-safe big clock digits, ASCII weather icons, and box-drawing glyphs.

Designed specifically for Raspberry Pi OS Lite bare Linux virtual consoles (tty1)
where PSF fonts (e.g. Uni2-Terminus, Lat15) support box drawing and full blocks
reliably, while emojis and exotic Unicode often render as missing-glyph boxes.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BoxChars:
    tl: str
    tr: str
    bl: str
    br: str
    h: str
    v: str
    t_down: str
    t_up: str
    t_right: str
    t_left: str
    cross: str
    bullet: str
    bar_full: str
    bar_empty: str
    block: str
    deg: str


UNICODE_BOX = BoxChars(
    tl="┌",
    tr="┐",
    bl="└",
    br="┘",
    h="─",
    v="│",
    t_down="┬",
    t_up="┴",
    t_right="├",
    t_left="┤",
    cross="┼",
    bullet="●",
    bar_full="▓",
    bar_empty="░",
    block="█",
    deg="°",
)

ASCII_BOX = BoxChars(
    tl="+",
    tr="+",
    bl="+",
    br="+",
    h="-",
    v="|",
    t_down="+",
    t_up="+",
    t_right="+",
    t_left="+",
    cross="+",
    bullet="*",
    bar_full="#",
    bar_empty=".",
    block="#",
    deg=" ",
)


def get_box_chars(ascii_only: bool) -> BoxChars:
    return ASCII_BOX if ascii_only else UNICODE_BOX


# 5-row x 5-col bold digits (using '#' as placeholder replaced with box.block)
_DIGITS_5X5: dict[str, tuple[str, ...]] = {
    "0": (
        " ### ",
        "#   #",
        "#   #",
        "#   #",
        " ### ",
    ),
    "1": (
        "  #  ",
        " ##  ",
        "  #  ",
        "  #  ",
        " ### ",
    ),
    "2": (
        " ### ",
        "#   #",
        "  ## ",
        " #   ",
        "#####",
    ),
    "3": (
        "#### ",
        "    #",
        " ### ",
        "    #",
        "#### ",
    ),
    "4": (
        "#   #",
        "#   #",
        "#####",
        "    #",
        "    #",
    ),
    "5": (
        "#####",
        "#    ",
        "#### ",
        "    #",
        "#### ",
    ),
    "6": (
        " ### ",
        "#    ",
        "#### ",
        "#   #",
        " ### ",
    ),
    "7": (
        "#####",
        "   # ",
        "  #  ",
        " #   ",
        " #   ",
    ),
    "8": (
        " ### ",
        "#   #",
        " ### ",
        "#   #",
        " ### ",
    ),
    "9": (
        " ### ",
        "#   #",
        " ####",
        "    #",
        " ### ",
    ),
    ":": (
        "   ",
        " # ",
        "   ",
        " # ",
        "   ",
    ),
    " ": (
        "   ",
        "   ",
        "   ",
        "   ",
        "   ",
    ),
}

# Compact 3-row x 3-col digits for smaller screens (< 24 rows or narrow width)
_DIGITS_3X3: dict[str, tuple[str, ...]] = {
    "0": ("###", "# #", "###"),
    "1": (" # ", " # ", "###"),
    "2": ("###", " ##", "###"),
    "3": ("###", " ##", "###"),
    "4": ("# #", "###", "  #"),
    "5": ("###", "## ", "###"),
    "6": ("#  ", "###", "###"),
    "7": ("###", "  #", "  #"),
    "8": ("###", "###", "###"),
    "9": ("###", "###", "  #"),
    ":": (" ", "#", "#"),
    " ": ("  ", "  ", "  "),
}

# Actually make compact 3-row digits cleanly distinct using box lines:
_DIGITS_3_LINE: dict[str, tuple[str, ...]] = {
    "0": ("┌─┐", "│ │", "└─┘"),
    "1": (" ┐ ", " │ ", " ┴ "),
    "2": ("──┐", "┌─┘", "└──"),
    "3": ("──┐", " ─┤", "──┘"),
    "4": ("┐ ┐", "└─┤", "  ┘"),
    "5": ("┌──", "└─┐", "──┘"),
    "6": ("┌──", "├─┐", "└─┘"),
    "7": ("──┐", "  │", "  ╵"),
    "8": ("┌─┐", "├─┤", "└─┘"),
    "9": ("┌─┐", "└─┤", "──┘"),
    ":": (" ", "•", "•"),
    " ": (" ", " ", " "),
}

_DIGITS_3_ASCII: dict[str, tuple[str, ...]] = {
    "0": ("+-+", "| |", "+-+"),
    "1": (" | ", " | ", " | "),
    "2": ("--+", "+-+", "+--"),
    "3": ("--+", " -+", "--+"),
    "4": ("| |", "+-+", "  |"),
    "5": ("+--", "+-+", "--+"),
    "6": ("+--", "+-+", "+-+"),
    "7": ("--+", "  |", "  |"),
    "8": ("+-+", "+-+", "+-+"),
    "9": ("+-+", "+-+", "--+"),
    ":": (" ", ":", ":"),
    " ": (" ", " ", " "),
}


def render_big_clock(text: str, compact: bool = False, ascii_only: bool = False) -> list[str]:
    """Render a time string like '02:45' into 5-row (or 3-row compact) lines."""
    if compact:
        glyphs = _DIGITS_3_ASCII if ascii_only else _DIGITS_3_LINE
        rows = 3
        sep = " "
        lines = []
        for r in range(rows):
            parts = [glyphs.get(ch, glyphs[" "])[r] for ch in text]
            lines.append(sep.join(parts))
        return lines

    block = "#" if ascii_only else "█"
    rows = 5
    lines = []
    for r in range(rows):
        parts = [_DIGITS_5X5.get(ch, _DIGITS_5X5[" "])[r].replace("#", block) for ch in text]
        lines.append(" ".join(parts))
    return lines


# 4-row x 11-col pure-ASCII weather icons (100% safe on bare Linux TTY)
WEATHER_ICONS: dict[str, tuple[str, str, str, str]] = {
    "clear": (
        r"   \  |  / ",
        r"  -- ( ) --",
        r"   /  |  \ ",
        r"           ",
    ),
    "clear_night": (
        r"    _.._   ",
        r"  .'  .'  *",
        r"  '.  '.   ",
        r"    `--` * ",
    ),
    "partly_cloudy": (
        r"  \  /     ",
        r" _ () .-.  ",
        r"  / .(   ).",
        r"   (__.__) ",
    ),
    "cloudy": (
        r"     .--.  ",
        r"  .-(    ).",
        r" (___.___.)",
        r"           ",
    ),
    "fog": (
        r"  _ - _ - _",
        r"   - _ - _ ",
        r"  _ - _ - _",
        r"   - _ - _ ",
    ),
    "drizzle": (
        r"    .--.   ",
        r" .-(    ). ",
        r"(___.___.) ",
        r"  '  '  '  ",
    ),
    "rain": (
        r"    .--.   ",
        r" .-(    ). ",
        r"(___.___.) ",
        r" / / / / / ",
    ),
    "snow": (
        r"    .--.   ",
        r" .-(    ). ",
        r"(___.___.) ",
        r"  *  *  *  ",
    ),
    "storm": (
        r"    .--.   ",
        r" .-(    ). ",
        r"(___.___.) ",
        r"  / _/_ /  ",
    ),
}


def get_weather_icon(kind: str) -> tuple[str, str, str, str]:
    """Return a 4-line pure-ASCII weather icon for the given condition kind."""
    return WEATHER_ICONS.get(kind, WEATHER_ICONS["cloudy"])


def format_precip_bar(percent: int, width: int, box: BoxChars) -> str:
    """Render a compact visual precipitation bar of exact `width` characters."""
    clamped = max(0, min(100, percent))
    filled = int(round((clamped / 100.0) * width))
    return (box.bar_full * filled) + (box.bar_empty * (width - filled))

"""TTY-safe clock digits, ASCII weather icons, and box-drawing glyphs.

Designed for Raspberry Pi OS Lite bare Linux virtual consoles (tty1) and
modern terminals, supporting sleek thin-line rounded digits, classic solid
block digits, and pure-ASCII fallbacks.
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
    now_mark: str
    bar_full: str
    bar_empty: str
    block: str
    deg: str


ROUNDED_BOX = BoxChars(
    tl="╭",
    tr="╮",
    bl="╰",
    br="╯",
    h="─",
    v="│",
    t_down="┬",
    t_up="┴",
    t_right="├",
    t_left="┤",
    cross="┼",
    bullet="•",
    now_mark="▸",
    bar_full="━",
    bar_empty="─",
    block="█",
    deg="°",
)

SHARP_BOX = BoxChars(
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
    bullet="•",
    now_mark=">",
    bar_full="━",
    bar_empty="─",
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
    now_mark=">",
    bar_full="=",
    bar_empty="-",
    block="#",
    deg=" ",
)


def get_box_chars(ascii_only: bool, border_style: str = "minimal") -> BoxChars:
    if ascii_only:
        return ASCII_BOX
    if border_style == "box":
        return SHARP_BOX
    return ROUNDED_BOX


# Sleek 5-row x 5-col thin rounded-line digits — airy and easy on the eyes
_DIGITS_5_SLEEK: dict[str, tuple[str, ...]] = {
    "0": (
        "╭───╮",
        "│   │",
        "│   │",
        "│   │",
        "╰───╯",
    ),
    "1": (
        " ──╮ ",
        "   │ ",
        "   │ ",
        "   │ ",
        " ──┴─",
    ),
    "2": (
        "╭───╮",
        "    │",
        "╭───╯",
        "│    ",
        "╰────",
    ),
    "3": (
        "╭───╮",
        "    │",
        " ───┤",
        "    │",
        "╰───╯",
    ),
    "4": (
        "╷   ╷",
        "│   │",
        "╰───┤",
        "    │",
        "    ╵",
    ),
    "5": (
        "╭────",
        "│    ",
        "╰───╮",
        "    │",
        "╰───╯",
    ),
    "6": (
        "╭───╮",
        "│    ",
        "├───╮",
        "│   │",
        "╰───╯",
    ),
    "7": (
        "────╮",
        "    │",
        "   ╱ ",
        "  │  ",
        "  ╵  ",
    ),
    "8": (
        "╭───╮",
        "│   │",
        "├───┤",
        "│   │",
        "╰───╯",
    ),
    "9": (
        "╭───╮",
        "│   │",
        "╰───┤",
        "    │",
        "╰───╯",
    ),
    ":": (
        "   ",
        " • ",
        "   ",
        " • ",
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

# Pure-ASCII sleek 5-row digits (used when ascii_only=True and clock_style='sleek')
_DIGITS_5_SLEEK_ASCII: dict[str, tuple[str, ...]] = {
    "0": (".---.", "|   |", "|   |", "|   |", "'---'"),
    "1": ("  /| ", "   | ", "   | ", "   | ", " --+-"),
    "2": (".---.", "    |", ".---'", "|    ", "'----"),
    "3": (".---.", "    |", " ---|", "    |", "'---'"),
    "4": ("|   |", "|   |", "'---|", "    |", "    |"),
    "5": (".----", "|    ", "'---.", "    |", "'---'"),
    "6": (".---.", "|    ", "+---.", "|   |", "'---'"),
    "7": ("----.", "    |", "   / ", "  |  ", "  |  "),
    "8": (".---.", "|   |", "+---+", "|   |", "'---'"),
    "9": (".---.", "|   |", "'---|", "    |", "'---'"),
    ":": ("   ", " o ", "   ", " o ", "   "),
    " ": ("   ", "   ", "   ", "   ", "   "),
}

# Classic 5-row x 5-col bold block digits (optional via clock_style='block')
_DIGITS_5_BLOCK: dict[str, tuple[str, ...]] = {
    "0": (" ### ", "#   #", "#   #", "#   #", " ### "),
    "1": ("  #  ", " ##  ", "  #  ", "  #  ", " ### "),
    "2": (" ### ", "#   #", "  ## ", " #   ", "#####"),
    "3": ("#### ", "    #", " ### ", "    #", "#### "),
    "4": ("#   #", "#   #", "#####", "    #", "    #"),
    "5": ("#####", "#    ", "#### ", "    #", "#### "),
    "6": (" ### ", "#    ", "#### ", "#   #", " ### "),
    "7": ("#####", "   # ", "  #  ", " #   ", " #   "),
    "8": (" ### ", "#   #", " ### ", "#   #", " ### "),
    "9": (" ### ", "#   #", " ####", "    #", " ### "),
    ":": ("   ", " # ", "   ", " # ", "   "),
    " ": ("   ", "   ", "   ", "   ", "   "),
}

# Compact 3-row rounded-line digits for smaller screens (< 23 rows or narrow width)
_DIGITS_3_LINE: dict[str, tuple[str, ...]] = {
    "0": ("╭─╮", "│ │", "╰─╯"),
    "1": (" ╱│", "  │", " ─┴"),
    "2": ("──╮", "╭─╯", "╰──"),
    "3": ("──╮", " ─┤", "──╯"),
    "4": ("│ │", "╰─┤", "  │"),
    "5": ("╭──", "╰─╮", "──╯"),
    "6": ("╭──", "├─╮", "╰─╯"),
    "7": ("──╮", " ╱ ", " │ "),
    "8": ("╭─╮", "├─┤", "╰─╯"),
    "9": ("╭─╮", "╰─┤", "──╯"),
    ":": (" ", "•", "•"),
    " ": (" ", " ", " "),
}

_DIGITS_3_ASCII: dict[str, tuple[str, ...]] = {
    "0": (".-.", "| |", "'-'"),
    "1": (" /|", "  |", " -+"),
    "2": ("--.", ".-'", "'--"),
    "3": ("--.", " -|", "--'"),
    "4": ("| |", "'-|", "  |"),
    "5": (".--", "'-.", "--'"),
    "6": (".--", "+-.", "'-'"),
    "7": ("--.", " / ", " | "),
    "8": (".-.", "+-+", "'-'"),
    "9": (".-.", "'-|", "--'"),
    ":": (" ", ":", ":"),
    " ": (" ", " ", " "),
}


def render_big_clock(
    text: str,
    compact: bool = False,
    ascii_only: bool = False,
    style: str = "sleek",
) -> list[str]:
    """Render a time string like '09:42' into 5-row (or 3-row compact) lines."""
    if compact or style == "compact":
        glyphs = _DIGITS_3_ASCII if ascii_only else _DIGITS_3_LINE
        return [" ".join(glyphs.get(ch, glyphs[" "])[r] for ch in text) for r in range(3)]

    if style == "block":
        block = "#" if ascii_only else "█"
        return [
            " ".join(_DIGITS_5_BLOCK.get(ch, _DIGITS_5_BLOCK[" "])[r].replace("#", block) for ch in text)
            for r in range(5)
        ]

    # Default: sleek thin-line rounded digits
    glyphs = _DIGITS_5_SLEEK_ASCII if ascii_only else _DIGITS_5_SLEEK
    return [" ".join(glyphs.get(ch, glyphs[" "])[r] for ch in text) for r in range(5)]


# 4-row x 11-col light pure-ASCII weather icons (100% safe on bare Linux TTY)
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
    """Render a sleek horizontal precipitation bar of exact `width` characters."""
    clamped = max(0, min(100, percent))
    filled = int(round((clamped / 100.0) * width))
    return (box.bar_full * filled) + (box.bar_empty * (width - filled))

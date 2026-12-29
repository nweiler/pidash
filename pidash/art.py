"""TTY-safe clock digits, 3-row hero temperature, multi-color ASCII weather icons, and glyphs.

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
    rail_bold: str
    rail_thin: str
    allday_mark: str
    past_mark: str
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
    rail_bold="┃",
    rail_thin="│",
    allday_mark="◆",
    past_mark="○",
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
    rail_bold="┃",
    rail_thin="│",
    allday_mark="◆",
    past_mark="○",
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
    rail_bold="|",
    rail_thin="|",
    allday_mark="+",
    past_mark="o",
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


# Sleek 5-row x 5-col thin rounded-line digits — baseline-aligned & easy on the eyes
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
    "1": (" --. ", "   | ", "   | ", "   | ", " --+-"),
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

# Compact 3-row baseline-aligned rounded digits (shared by compact clock & 3-row hero temp)
_DIGITS_3_LINE: dict[str, tuple[str, ...]] = {
    "0": ("╭─╮", "│ │", "╰─╯"),
    "1": (" ─╮", "  │", " ─┴"),
    "2": ("──╮", "╭─╯", "╰──"),
    "3": ("──╮", " ─┤", "──╯"),
    "4": ("╷ ╷", "╰─┤", "  ╵"),
    "5": ("╭──", "╰─╮", "──╯"),
    "6": ("╭──", "├─╮", "╰─╯"),
    "7": ("──╮", " ╱ ", " ╵ "),
    "8": ("╭─╮", "├─┤", "╰─╯"),
    "9": ("╭─╮", "╰─┤", "──╯"),
    "-": ("   ", "───", "   "),
    ":": (" ", "•", "•"),
    "°": ("°", " ", " "),
    " ": (" ", " ", " "),
}

_DIGITS_3_ASCII: dict[str, tuple[str, ...]] = {
    "0": (".-.", "| |", "'-'"),
    "1": (" -.", "  |", " -+"),
    "2": ("--.", ".-'", "'--"),
    "3": ("--.", " -|", "--'"),
    "4": ("| |", "'-|", "  |"),
    "5": (".--", "'-.", "--'"),
    "6": (".--", "+-.", "'-'"),
    "7": ("--.", " / ", " | "),
    "8": (".-.", "+-+", "'-'"),
    "9": (".-.", "'-|", "--'"),
    "-": ("   ", "---", "   "),
    ":": (" ", ":", ":"),
    "°": ("o", " ", " "),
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

    glyphs = _DIGITS_5_SLEEK_ASCII if ascii_only else _DIGITS_5_SLEEK
    return [" ".join(glyphs.get(ch, glyphs[" "])[r] for ch in text) for r in range(5)]


def render_medium_temp(temp_int: int, ascii_only: bool = False) -> list[str]:
    """Render an integer temperature like 52 or -4 into a crisp 3-row hero string with degree mark."""
    glyphs = _DIGITS_3_ASCII if ascii_only else _DIGITS_3_LINE
    digits = str(temp_int)
    deg_glyph = glyphs["°"]
    rows: list[str] = []
    for r in range(3):
        body = " ".join(glyphs.get(ch, glyphs[" "])[r] for ch in digits)
        rows.append(body + deg_glyph[r])
    return rows


# 4-row x 11-col multi-color pure-ASCII weather icons: list of rows, each row is [(text, style), ...]
COLORED_WEATHER_ICONS: dict[str, tuple[tuple[tuple[str, str], ...], ...]] = {
    "clear": (
        ((r"   \  |  / ", "sun"),),
        ((r"  -- ( ) --", "sun"),),
        ((r"   /  |  \ ", "sun"),),
        ((r"           ", "sun"),),
    ),
    "clear_night": (
        ((r"    _.._   ", "sun"),),
        ((r"  .'  .'  ", "sun"), ("*", "bold")),
        ((r"  '.  '.   ", "sun"),),
        ((r"    `--` ", "sun"), ("* ", "bold")),
    ),
    "partly_cloudy": (
        ((r"  \  /     ", "sun"),),
        ((r" _ () ", "sun"), (r".-.  ", "cloud")),
        ((r"  / ", "sun"), (r".(   ).", "cloud")),
        ((r"   (__.__) ", "cloud"),),
    ),
    "cloudy": (
        ((r"     .--.  ", "cloud"),),
        ((r"  .-(    ).", "cloud"),),
        ((r" (___.___.)", "cloud"),),
        ((r"           ", "cloud"),),
    ),
    "fog": (
        ((r"  _ - _ - _", "dim"),),
        ((r"   - _ - _ ", "cloud"),),
        ((r"  _ - _ - _", "dim"),),
        ((r"   - _ - _ ", "cloud"),),
    ),
    "drizzle": (
        ((r"    .--.   ", "cloud"),),
        ((r" .-(    ). ", "cloud"),),
        ((r"(___.___.) ", "cloud"),),
        ((r"  '  '  '  ", "rain"),),
    ),
    "rain": (
        ((r"    .--.   ", "cloud"),),
        ((r" .-(    ). ", "cloud"),),
        ((r"(___.___.) ", "cloud"),),
        ((r" / / / / / ", "rain"),),
    ),
    "snow": (
        ((r"    .--.   ", "cloud"),),
        ((r" .-(    ). ", "cloud"),),
        ((r"(___.___.) ", "cloud"),),
        ((r"  *  *  *  ", "bold"),),
    ),
    "storm": (
        ((r"    .--.   ", "cloud"),),
        ((r" .-(    ). ", "cloud"),),
        ((r"(___.___.) ", "cloud"),),
        ((r"  / ", "rain"), (r"_/_", "sun"), (r" /  ", "rain")),
    ),
}


def get_colored_weather_icon(kind: str) -> tuple[tuple[tuple[str, str], ...], ...]:
    """Return a 4-line multi-color pure-ASCII weather icon as (text, style) segments."""
    return COLORED_WEATHER_ICONS.get(kind, COLORED_WEATHER_ICONS["cloudy"])


def get_weather_icon(kind: str) -> tuple[str, str, str, str]:
    """Return plain-text 4-line ASCII weather icon (backwards-compatible helper)."""
    rows = get_colored_weather_icon(kind)
    return tuple("".join(seg for seg, _ in row) for row in rows)  # type: ignore[return-value]


# Huge 9-row x 9-col sleek thin-line rounded digits for bedroom mode
_DIGITS_9_SLEEK: dict[str, tuple[str, ...]] = {
    "0": (
        "╭───────╮",
        "│       │",
        "│       │",
        "│       │",
        "│       │",
        "│       │",
        "│       │",
        "│       │",
        "╰───────╯",
    ),
    "1": (
        "    ──╮  ",
        "      │  ",
        "      │  ",
        "      │  ",
        "      │  ",
        "      │  ",
        "      │  ",
        "      │  ",
        "   ───┴──",
    ),
    "2": (
        "╭───────╮",
        "        │",
        "        │",
        "        │",
        "╭───────╯",
        "│        ",
        "│        ",
        "│        ",
        "╰────────",
    ),
    "3": (
        "╭───────╮",
        "        │",
        "        │",
        "        │",
        "  ──────┤",
        "        │",
        "        │",
        "        │",
        "╰───────╯",
    ),
    "4": (
        "╷       ╷",
        "│       │",
        "│       │",
        "│       │",
        "╰───────┤",
        "        │",
        "        │",
        "        │",
        "        ╵",
    ),
    "5": (
        "╭────────",
        "│        ",
        "│        ",
        "│        ",
        "╰───────╮",
        "        │",
        "        │",
        "        │",
        "╰───────╯",
    ),
    "6": (
        "╭───────╮",
        "│        ",
        "│        ",
        "│        ",
        "├───────╮",
        "│       │",
        "│       │",
        "│       │",
        "╰───────╯",
    ),
    "7": (
        "────────╮",
        "        │",
        "       ╱ ",
        "      ╱  ",
        "     ╱   ",
        "    │    ",
        "    │    ",
        "    │    ",
        "    ╵    ",
    ),
    "8": (
        "╭───────╮",
        "│       │",
        "│       │",
        "│       │",
        "├───────┤",
        "│       │",
        "│       │",
        "│       │",
        "╰───────╯",
    ),
    "9": (
        "╭───────╮",
        "│       │",
        "│       │",
        "│       │",
        "╰───────┤",
        "        │",
        "        │",
        "        │",
        "╰───────╯",
    ),
    ":": (
        "     ",
        "     ",
        "  •  ",
        "     ",
        "     ",
        "     ",
        "  •  ",
        "     ",
        "     ",
    ),
    " ": (
        "     ",
        "     ",
        "     ",
        "     ",
        "     ",
        "     ",
        "     ",
        "     ",
        "     ",
    ),
}

_DIGITS_9_ASCII: dict[str, tuple[str, ...]] = {
    k: tuple(
        row.replace("╭", ".")
        .replace("╮", ".")
        .replace("╰", "'")
        .replace("╯", "'")
        .replace("─", "-")
        .replace("│", "|")
        .replace("╷", "|")
        .replace("╵", "|")
        .replace("├", "+")
        .replace("┤", "+")
        .replace("┴", "+")
        .replace("╱", "/")
        .replace("•", "o")
        for row in rows
    )
    for k, rows in _DIGITS_9_SLEEK.items()
}


def render_huge_clock(text: str, ascii_only: bool = False) -> list[str]:
    """Render a time string like '06:42' into 9-row huge sleek rounded lines for bedroom mode."""
    glyphs = _DIGITS_9_ASCII if ascii_only else _DIGITS_9_SLEEK
    return ["  ".join(glyphs.get(ch, glyphs[" "])[r] for ch in text) for r in range(9)]


# 5-row huge temperature (reuses 5-row sleek digits + subtle degree mark)
def render_large_temp(temp_int: int, ascii_only: bool = False, style: str = "sleek") -> list[str]:
    """Render an integer temperature like 52 or -4 into a 5-row large bedroom hero."""
    glyphs = _DIGITS_5_SLEEK_ASCII if ascii_only else _DIGITS_5_SLEEK
    minus_glyph = ("     ", "     ", "─────" if not ascii_only else "-----", "     ", "     ")
    deg_col = (" °" if not ascii_only else " o", "  ", "  ", "  ", "  ")
    digits = str(temp_int)
    rows: list[str] = []
    for r in range(5):
        if style == "block":
            block = "#" if ascii_only else "█"
            parts = [
                ("#####" if ch == "-" else _DIGITS_5_BLOCK.get(ch, _DIGITS_5_BLOCK[" "])[r]).replace("#", block)
                for ch in digits
            ]
        else:
            parts = [minus_glyph[r] if ch == "-" else glyphs.get(ch, glyphs[" "])[r] for ch in digits]
        rows.append(" ".join(parts) + deg_col[r])
    return rows


# 6-row x 17-col large multi-color pure-ASCII weather icons for bedroom mode
LARGE_COLORED_WEATHER_ICONS: dict[str, tuple[tuple[tuple[str, str], ...], ...]] = {
    "clear": (
        ((r"     \   |   /   ", "sun"),),
        ((r"       .---.     ", "sun"),),
        ((r"  --- (     ) ---", "sun"),),
        ((r"       '---'     ", "sun"),),
        ((r"     /   |   \   ", "sun"),),
        ((r"                 ", "sun"),),
    ),
    "clear_night": (
        ((r"      _..._      ", "sun"),),
        ((r"    .'   .'    ", "sun"), ("* ", "bold")),
        ((r"   /    /        ", "sun"),),
        ((r"   \    \     ", "sun"), ("·  ", "dim")),
        ((r"    '.   '.   ", "sun"), ("*  ", "bold")),
        ((r"      `---`      ", "sun"),),
    ),
    "partly_cloudy": (
        ((r"    \   |   /    ", "sun"),),
        ((r"   -- (   ) ", "sun"), (r".--. ", "cloud")),
        ((r"    /  '-", "sun"), (r".-(    ).", "cloud")),
        ((r"      .(       ).", "cloud"),),
        ((r"     (_____.____)", "cloud"),),
        ((r"                 ", "cloud"),),
    ),
    "cloudy": (
        ((r"                 ", "cloud"),),
        ((r"       .----.    ", "cloud"),),
        ((r"    .-(      ).  ", "cloud"),),
        ((r"  .(            )", "cloud"),),
        ((r" (______._______)", "cloud"),),
        ((r"                 ", "cloud"),),
    ),
    "fog": (
        ((r"                 ", "dim"),),
        ((r"  _ - _ - _ - _  ", "dim"),),
        ((r"   - _ - _ - _ - ", "cloud"),),
        ((r"  _ - _ - _ - _  ", "dim"),),
        ((r"   - _ - _ - _ - ", "cloud"),),
        ((r"                 ", "dim"),),
    ),
    "drizzle": (
        ((r"      .----.     ", "cloud"),),
        ((r"   .-(      ).   ", "cloud"),),
        ((r"  (_____._____)  ", "cloud"),),
        ((r"    '   '   '    ", "rain"),),
        ((r"   '   '   '     ", "rain"),),
        ((r"                 ", "rain"),),
    ),
    "rain": (
        ((r"      .----.     ", "cloud"),),
        ((r"   .-(      ).   ", "cloud"),),
        ((r"  (_____._____)  ", "cloud"),),
        ((r"   /  /  /  /  / ", "rain"),),
        ((r"  /  /  /  /  /  ", "rain"),),
        ((r"                 ", "rain"),),
    ),
    "snow": (
        ((r"      .----.     ", "cloud"),),
        ((r"   .-(      ).   ", "cloud"),),
        ((r"  (_____._____)  ", "cloud"),),
        ((r"   *   *   *   * ", "bold"),),
        ((r"     *   *   *   ", "dim"),),
        ((r"                 ", "bold"),),
    ),
    "storm": (
        ((r"      .----.     ", "cloud"),),
        ((r"   .-(      ).   ", "cloud"),),
        ((r"  (_____._____)  ", "cloud"),),
        ((r"   /  ", "rain"), (r"_/_", "sun"), (r"  /  /  ", "rain")),
        ((r"  /  ", "rain"), (r" / ", "sun"), (r"  /  /   ", "rain")),
        ((r"                 ", "rain"),),
    ),
}


def get_large_colored_weather_icon(kind: str) -> tuple[tuple[tuple[str, str], ...], ...]:
    """Return a 6-line large multi-color pure-ASCII weather icon for bedroom mode."""
    return LARGE_COLORED_WEATHER_ICONS.get(kind, LARGE_COLORED_WEATHER_ICONS["cloudy"])


def format_precip_bar(percent: int, width: int, box: BoxChars) -> str:
    """Render a sleek horizontal precipitation bar of exact `width` characters."""
    clamped = max(0, min(100, percent))
    filled = int(round((clamped / 100.0) * width))
    return (box.bar_full * filled) + (box.bar_empty * (width - filled))

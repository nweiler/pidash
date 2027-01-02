# pidash

A lightweight, self-hosted **DAKboard replacement** for **Raspberry Pi OS Lite** running in **`multi-user.target`** (formerly SysVinit `/etc/inittab` runlevel 3 — **no X11, no Wayland, no Chromium browser**).

On a Raspberry Pi HDMI display, `pidash` renders crisp, anti-aliased **TrueType graphics directly to `/dev/fb0`** (~25 MB RAM, instant boot) so it looks like a normal modern home display—while keeping a zero-dependency **`curses` TUI** automatically for SSH sessions or headless terminals.

![pidash TrueType framebuffer wall dashboard (1920x1080)](docs/screenshots/fb-dashboard-default.png)

## Features

- **Modern TrueType Display (Pi `/dev/fb0` & Windows Fullscreen)**: Anti-aliased sans-serif typography, smooth 2×-supersampled vector weather icons, subtle frosted rounded cards, tinted all-day event pills, and adjustable `--font-scale` for crisp distance readability—all without X11, Wayland, or a browser.
- **Full-Height Calendar (7-Column Grid or Agenda) + Left Sidebar**: Gives the Calendar the entire screen height with pixel-aware **word wrapping**, Sunday/Monday start, 2–5 rolling weeks (`--grid-weeks 2` for huge kitchen text), and live `v` key toggle—paired with a compact left sidebar holding your clock, live `NOW` progress pill, weather + 4-day mini forecast, and Todoist tasks.
- **Built-in Todoist Tasks Pane (API v1)**: Pure-Python Todoist client with priority-colored checkboxes, `Overdue` / `Today` / `Tomorrow` pills, custom filter queries (`today | overdue`), and offline disk caching—zero third-party libraries.
- **Subtle Weather-Reactive Ambient Motion**: Gentle, low-CPU (~6 FPS) background motion matched to live weather—softly swaying snowflakes, delicate diagonal rain streaks, twinkling clear-night stars with a rare shooting star, warm sunlit dust motes, or drifting mist wisps (automatically softens during Night-Dim; toggle anytime with `a` or `--ambient off`).
- **Bedroom Bedside Mode (`--bedroom`)**: A zero-stress bedside layout with a **massive bold clock**, quiet date, and **huge weather**—no calendar, no tasks, no looming events, plus a sleep-safe **`crimson`** night-vision theme (zero blue light).
- **Live `NOW` Progress & Multi-Feed iCal**: Pure-Python RFC 5545 `.ics` parser (Google Calendar, Apple iCloud `webcal://`, Outlook/M365 with Windows timezones, local files, full `RRULE`/`EXDATE`/`RECURRENCE-ID`) that dims completed events today and highlights what's happening `NOW`.
- **Free Weather with No API Key**: Powered by [Open-Meteo](https://open-meteo.com/) (optional automatic city geocoding, imperial/metric, current + forecast).
- **Automatic `curses` Fallback**: Over SSH (or with `--renderer curses`), seamlessly drops to a zero-dependency stdlib `curses` TUI.
- **Built for Unattended Displays**: Non-blocking background refreshes, atomic disk cache for offline resilience, 5 themes (`default`, `amber`, `phosphor`, `crimson`, `mono`), scheduled Night-Dim mode, `--kiosk` mode, a Windows PowerShell installer, and a Raspberry Pi `systemd` unit for `tty1`.

## 7-Column Visual Block Calendar & Todoist Sidebar (`--calendar-view grid`)

Full-height 7-column wall calendar with word-wrapped event titles alongside Clock, Weather + 4-day forecast, and Todoist tasks. Set `view = "grid"` and `grid_weeks = 2` (or `3`) under `[calendar]`, or press `v` anytime to switch live:

![pidash 7-column visual block calendar dashboard](docs/screenshots/fb-dashboard-grid.png)

## Bedroom Mode (`--bedroom`)

Optimized for a bedside Raspberry Pi with zero calendar clutter or status-bar noise—just a huge clock, quiet date, huge weather, and gentle weather-reactive sky/snow backdrop:

| Snowy Morning (`--bedroom`) | Starry Night-Vision Crimson (`--bedroom --theme crimson`) |
| :---: | :---: |
| ![pidash bedroom snowy morning mode](docs/screenshots/fb-bedroom-default.png) | ![pidash bedroom crimson night-vision mode](docs/screenshots/fb-bedroom-crimson.png) |

## Warm Amber Theme & SSH `curses` Mode

| Warm Amber Dashboard (`--theme amber`) | SSH / Zero-Dep `curses` Fallback (`--renderer curses`) |
| :---: | :---: |
| ![pidash amber framebuffer theme](docs/screenshots/fb-dashboard-amber.png) | ![pidash curses fallback](docs/screenshots/dashboard-default.png) |

## Quick Try (Demo Mode)

Run immediately with sample weather, calendar events, and Todoist tasks — no config or network needed:

```bash
# Auto-selects TrueType /dev/fb0 on Pi tty1, native window on Windows, or curses in SSH
python3 -m pidash --demo

# 7-column weekly block calendar (2 weeks for largest kitchen text, or 3–5 via --grid-weeks)
python3 -m pidash --demo --calendar-view grid --grid-weeks 2 --font-scale 1.1

# Bedroom bedside mode (huge clock + huge weather, no calendar)
python3 -m pidash --demo --bedroom
python3 -m pidash --demo --bedroom --theme crimson

# Render a 1920x1080 TrueType preview PNG anywhere (no /dev/fb0 needed)
python3 -m pidash --demo --calendar-view grid --output-png /tmp/preview-grid.png
python3 -m pidash --demo --bedroom --theme crimson --output-png /tmp/bedroom.png
```

## Keyboard Controls

| Key | Action |
| --- | --- |
| `r` | Refresh weather, calendars & Todoist now |
| `t` | Cycle color theme (`default` / `amber` / `phosphor` / `crimson` / `mono`) |
| `l` | Toggle layout (`dashboard` / `bedroom`) |
| `v` | Toggle calendar view (`agenda` / `grid`) |
| `a` | *(framebuffer & window modes)* Toggle weather-reactive ambient motion (`weather` / `off`) |
| `d` | Toggle night-dim mode |
| `F11` / `Esc` | *(window mode)* Toggle borderless fullscreen / exit fullscreen |
| `c` / `b` / `s` | *(curses mode)* Cycle clock style, border style, or toggle status bar |
| `↑` / `↓` or `j` / `k` | *(curses mode)* Scroll calendar agenda |
| `?` / `h` | *(curses mode)* Toggle help & diagnostics overlay |
| `q` | Quit (disabled in `--kiosk` mode; `Ctrl+C` or `SIGTERM` always exits cleanly) |

## Configuration

Copy [`config.example.toml`](config.example.toml) to `/etc/pidash/config.toml` (Pi systemd service), `~/.config/pidash/config.toml` (Linux/macOS), or `%APPDATA%\pidash\config.toml` (Windows) and edit:

```toml
[general]
timezone = "local"

[display]
layout = "dashboard"   # or "bedroom"
renderer = "auto"      # "auto" (/dev/fb0 on Pi tty, native window on Windows/macOS, curses on SSH), "fb", "window", or "curses"
font_scale = 1.0       # Bump to 1.15 or 1.25 for even larger distance-readable text
ambient = "weather"    # "weather" (subtle weather-reactive motion) or "off"
ambient_fps = 6.0      # Gentle low-CPU frame rate for framebuffer / window modes
theme = "default"      # "default", "amber", "phosphor", "crimson", or "mono"
# dim_start_hour = 22
# dim_end_hour = 6

[weather]
enabled = true
location_name = "Seattle, WA"
latitude = 47.6062
longitude = -122.3321
units = "imperial"     # or "metric"

[calendar]
enabled = true
view = "grid"          # "agenda" or "grid" (7-column weekly blocks)
grid_weeks = 2         # 2 to 5 weekly rows in grid view (2 gives the largest text)
week_start = "sunday"  # or "monday"
days_ahead = 10

[[calendar.feeds]]
name = "Personal"
url = "https://calendar.google.com/calendar/ical/.../basic.ics"
color = "cyan"

[[calendar.feeds]]
name = "Family"
url = "webcal://p01-caldav.icloud.com/published/2/..."
color = "green"

[todoist]
enabled = true
api_token = ""         # Todoist -> Settings -> Integrations -> Developer -> API token (or env TODOIST_API_TOKEN)
filter = "today | overdue"
title = "Tasks"
max_tasks = 12
```

Validate your configuration at any time:

```bash
python3 -m pidash --check-config --config /etc/pidash/config.toml
```

### Where to get your iCal URLs
- **Google Calendar**: Settings → choose a calendar → *Integrate calendar* → copy **Secret address in iCal format** (`.../basic.ics`).
- **Apple iCloud**: Share calendar → enable *Public Calendar* → copy the `webcal://` URL (`pidash` automatically converts `webcal://` to `https://`).
- **Outlook / Microsoft 365**: Settings → Calendar → *Shared calendars* → *Publish a calendar* → copy the ICS link.

## Running on Windows (Kitchen PC / Desktop)

`pidash` includes a native **borderless fullscreen window renderer** (`--renderer window`, auto-selected on Windows) built on Python's stdlib `tkinter` + Pillow. It renders the exact same TrueType UI (`Segoe UI`) and weather-reactive motion as the Pi—with zero browser overhead, crisp high-DPI scaling, auto-hiding mouse cursor, and automatic monitor keep-awake while open.

1. Install **Python 3.11+** from [python.org](https://www.python.org/downloads/) (check *Add Python to PATH*).
2. Clone the repo and run the PowerShell installer (add `-AutoStart` to launch silently on login, and `-GridView` for the 7-column block calendar):

```powershell
git clone https://github.com/nweiler/pidash.git
cd pidash
.\deploy\install-windows.ps1 -AutoStart -GridView
```

Or run manually anytime:

```powershell
pip install pillow tzdata
python -m pidash --demo --calendar-view grid          # fullscreen demo
python -m pidash --demo --calendar-view grid --windowed  # resizable window
```

Edit your config at `%APPDATA%\pidash\config.toml`. To update later on Windows:

```powershell
cd pidash; git pull
```

## Deploying on Raspberry Pi OS Lite (`multi-user.target` on `tty1`)

1. Clone this repository onto your Raspberry Pi (Raspberry Pi OS Lite Bookworm or newer, Python 3.11+):

```bash
git clone https://github.com/nweiler/pidash.git
cd pidash
sudo ./deploy/install-pi.sh
```

What [`deploy/install-pi.sh`](deploy/install-pi.sh) does:
- Creates a dedicated non-root `pidash` user in the `tty` and `video` groups (so it can write to `/dev/fb0` and `/dev/tty1`).
- Installs `python3-pil` and `fonts-liberation` via `apt-get` for crisp TrueType framebuffer rendering (still works in pure `curses` mode without them).
- Installs the app to `/opt/pidash`, config to `/etc/pidash/config.toml`, and cache to `/var/cache/pidash`.
- Sets the boot target to **`multi-user.target`** (no desktop environment).
- Disables `getty@tty1.service` and enables `pidash.service` on `/dev/tty1` (`tty2`–`tty6` via `Ctrl+Alt+F2` and SSH stay available).

### Preventing Console Screen Blanking

Append `consoleblank=0` to the single line in `/boot/firmware/cmdline.txt` (or `/boot/cmdline.txt` on older releases), then reboot.

### Updating a Running Pi & Managing the Service

```bash
# Pull latest changes from GitHub and reload on the Pi
cd ~/pidash && git pull && sudo ./deploy/install-pi.sh && sudo systemctl restart pidash

# Check status or view logs
sudo systemctl status pidash
journalctl -u pidash -f
```

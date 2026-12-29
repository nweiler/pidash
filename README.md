# pidash

A lightweight, zero-dependency Python `curses` wall dashboard designed as a self-hosted **DAKboard replacement** for **Raspberry Pi OS Lite** running in **`multi-user.target`** (formerly SysVinit `/etc/inittab` runlevel 3 — pure text console on `tty1`, no X11/Wayland or Chromium browser needed).

![pidash default dark theme on tty1 (120×33)](docs/screenshots/dashboard-default.png)

## Features

- **Sleek Thin-Line Clock & Live `NOW` Progress Rail**: Airy 5-row rounded-line clock (with optional `block` retro style and automatic 3-row `compact` fallback), 12h/24h toggle, and a rail-anchored `NOW` header block with a live elapsed progress bar and remaining-time readout.
- **Hero Current Weather & Zero-Redundancy Forecast**: Multi-color pure-ASCII weather icon (warm sun, silver cloud, cool rain—never broken emoji boxes on Linux `tty1`) paired with a glanceable **3-row temperature hero** in the header, freeing the right column for a clean **5-Day Forecast → Next Hours → Conditions** flow powered by [Open-Meteo](https://open-meteo.com/) (free, no API key required).
- **Structured Calendar Time Hierarchy**: Pure-Python RFC 5545 `.ics` parser (Google Calendar, Apple iCloud `webcal://`, Outlook/M365 with Windows timezones, local files, full `RRULE`/`EXDATE`/`RECURRENCE-ID`) with trailing day-header hairlines, flush `◆` all-day banners, a continuous `TODAY` vertical rail that automatically fades completed events, and an inline countdown on your next event today.
- **Bedroom Mode (`--bedroom`)**: A zero-stress bedside layout with a **huge 9-row clock**, a **huge 5-row temperature + 6-row weather icon**, no calendar or looming events, hidden status bar by default, and a deep-red **`crimson`** night-vision theme.
- **Built for Unattended Pi Displays**:
  - **Zero third-party dependencies** — uses only Python 3.11+ standard library (`curses`, `tomllib`, `zoneinfo`, `urllib`).
  - **Non-blocking background refreshes** + atomic disk cache so offline boots or Wi-Fi drops keep displaying the last known data instead of crashing.
  - **5 built-in themes** (`default`, `amber`, `phosphor`, `crimson`, `mono`), frameless `minimal` / `rounded` / `box` chrome, and scheduled or manual **Night Dim mode**.
  - **Kiosk mode** (`--kiosk`) + ready-to-use `systemd` unit for `tty1` under `multi-user.target`.

## Bedroom Mode (`--bedroom`)

Optimized for a bedside Raspberry Pi with zero calendar clutter or status-bar noise—just a huge clock, quiet date, and huge weather:

| Morning (`--bedroom`) | Night-Vision Crimson (`--bedroom --theme crimson`) |
| :---: | :---: |
| ![pidash bedroom mode](docs/screenshots/bedroom-default.png) | ![pidash bedroom crimson night-vision mode](docs/screenshots/bedroom-crimson.png) |

## Themes & Night-Dim Gallery

Cycle themes (`t`), layouts (`l`), clock styles (`c`), and border styles (`b`) live, or set them in `config.toml`:

| Retro Amber (`--theme amber --border-style rounded`, 24h) | Classic Green Phosphor (`--theme phosphor`, metric) |
| :---: | :---: |
| ![pidash amber theme](docs/screenshots/theme-amber.png) | ![pidash phosphor theme](docs/screenshots/theme-phosphor.png) |

### Scheduled Night-Dim Mode

Toggle manually with `d` or schedule `dim_start_hour` / `dim_end_hour` in `config.toml` so a bedroom or hallway Pi display stays gentle on the eyes overnight:

![pidash night-dim mode with clear-night ASCII moon](docs/screenshots/night-dim.png)

## Quick Try (Demo Mode)

Run immediately with realistic sample weather and calendar events — no config or network needed:

```bash
# Full wall dashboard (clock + calendar + weather)
python3 -m pidash --demo

# Bedroom bedside mode (huge clock + huge weather, no calendar)
python3 -m pidash --demo --bedroom
python3 -m pidash --demo --bedroom --theme crimson
```

Preview a single frame in plain text (great over SSH or for testing dimensions):

```bash
python3 -m pidash --demo --render-once --cols 120 --rows 33
```

## Keyboard Controls

| Key | Action |
| --- | --- |
| `r` | Refresh weather & calendar feeds now |
| `t` | Cycle color theme (`default` / `amber` / `phosphor` / `crimson` / `mono`) |
| `l` | Toggle layout (`dashboard` / `bedroom`) |
| `c` | Cycle clock style (`sleek` / `block` / `compact`) |
| `b` | Cycle border style (`minimal` / `rounded` / `box`) |
| `d` | Toggle night-dim mode |
| `s` | Toggle bottom status bar |
| `↑` / `↓` or `j` / `k` | Scroll calendar agenda |
| `Home` / `0` | Jump calendar back to top |
| `?` / `h` | Toggle help & diagnostics overlay |
| `q` | Quit (disabled in `--kiosk` mode; `Ctrl+C` or `SIGTERM` always exits cleanly) |

## Configuration

Copy [`config.example.toml`](config.example.toml) to `~/.config/pidash/config.toml` (or `/etc/pidash/config.toml` for the `systemd` service) and edit:

```toml
[general]
timezone = "local"

[weather]
enabled = true
location_name = "Seattle, WA"
latitude = 47.6062
longitude = -122.3321
units = "imperial"   # or "metric"

[calendar]
enabled = true
days_ahead = 10

[[calendar.feeds]]
name = "Personal"
url = "https://calendar.google.com/calendar/ical/.../basic.ics"
color = "cyan"

[[calendar.feeds]]
name = "Family"
url = "webcal://p01-caldav.icloud.com/published/2/..."
color = "green"
```

Validate your configuration at any time:

```bash
python3 -m pidash --check-config --config /etc/pidash/config.toml
```

### Where to get your iCal URLs
- **Google Calendar**: Settings → choose a calendar → *Integrate calendar* → copy **Secret address in iCal format** (`.../basic.ics`).
- **Apple iCloud**: Share calendar → enable *Public Calendar* → copy the `webcal://` URL (`pidash` automatically converts `webcal://` to `https://`).
- **Outlook / Microsoft 365**: Settings → Calendar → *Shared calendars* → *Publish a calendar* → copy the ICS link.

## Deploying on Raspberry Pi OS Lite (`multi-user.target` on `tty1`)

1. Copy the `pidash` directory onto your Raspberry Pi (running Raspberry Pi OS Lite Bookworm or newer, which ships Python 3.11+).
2. Run the automated installer:

```bash
chmod +x deploy/install-pi.sh
sudo ./deploy/install-pi.sh
```

What the installer does:
- Creates a dedicated non-root `pidash` user in the `tty` group.
- Installs the app to `/opt/pidash`, config to `/etc/pidash/config.toml`, and cache to `/var/cache/pidash`.
- Sets the system boot target to **`multi-user.target`** (no desktop environment).
- Disables `getty@tty1.service` and enables `pidash.service` on `/dev/tty1` (while `tty2`–`tty6` via `Ctrl+Alt+F2` and SSH stay available).

### Making It Look Great on a 1080p Wall Display

A bare Linux console defaults to a tiny 8×16 font (~240×67 characters on 1080p). Making the console font larger turns `tty1` into a crisp, wall-readable display:

```bash
sudo dpkg-reconfigure console-setup
```

Recommended selections:
- Encoding: **UTF-8**
- Character set: **Guess optimal character set**
- Font: **Terminus**
- Font size:
  - **16×32** → ~`120×33` grid on 1080p (**best across-the-room readability!**)
  - **12×24** → ~`160×45` grid on 1080p (shows more upcoming calendar days)

If your console font ever renders missing glyphs, set `ascii_only = true` in `config.toml` (or pass `--ascii`).

### Preventing Console Screen Blanking

The `systemd` unit runs `setterm --blank 0 --powerdown 0 --cursor off`, and for maximum reliability across Pi kernels, also append `consoleblank=0` to the single line in `/boot/firmware/cmdline.txt` (on older Pi OS releases: `/boot/cmdline.txt`), then reboot.

### Managing the Service

```bash
sudo systemctl status pidash
sudo systemctl restart pidash
journalctl -u pidash -f
```

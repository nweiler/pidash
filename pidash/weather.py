"""Open-Meteo weather client (no API key required) with disk caching."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from .cache import load_json_cache, save_json_cache
from .config import WeatherConfig
from .models import CurrentWeather, DailyForecast, HourlyForecast, WeatherSnapshot

USER_AGENT = "pidash/0.1 (+https://raspberrypi.com)"

# WMO Weather interpretation codes (Open-Meteo standard)
WMO_DESCRIPTIONS: dict[int, tuple[str, str]] = {
    0: ("Clear Sky", "clear"),
    1: ("Mainly Clear", "clear"),
    2: ("Partly Cloudy", "partly_cloudy"),
    3: ("Overcast", "cloudy"),
    45: ("Foggy", "fog"),
    48: ("Rime Fog", "fog"),
    51: ("Light Drizzle", "drizzle"),
    53: ("Drizzle", "drizzle"),
    55: ("Heavy Drizzle", "drizzle"),
    56: ("Freezing Drizzle", "drizzle"),
    57: ("Heavy Frz Drzl", "drizzle"),
    61: ("Light Rain", "rain"),
    63: ("Moderate Rain", "rain"),
    65: ("Heavy Rain", "rain"),
    66: ("Freezing Rain", "rain"),
    67: ("Heavy Frz Rain", "rain"),
    71: ("Light Snow", "snow"),
    73: ("Snow", "snow"),
    75: ("Heavy Snow", "snow"),
    77: ("Snow Grains", "snow"),
    80: ("Rain Showers", "rain"),
    81: ("Mod Showers", "rain"),
    82: ("Heavy Showers", "rain"),
    85: ("Snow Showers", "snow"),
    86: ("Heavy Snow Shwr", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("T-Storm & Hail", "storm"),
    99: ("Heavy T-Storm", "storm"),
}


def describe_wmo(code: int) -> str:
    """Return a concise human-readable weather description for a WMO code."""
    return WMO_DESCRIPTIONS.get(code, (f"Code {code}", "cloudy"))[0]


def wmo_icon_kind(code: int, is_day: bool = True) -> str:
    """Return icon category key for a WMO code."""
    kind = WMO_DESCRIPTIONS.get(code, ("Unknown", "cloudy"))[1]
    if kind == "clear" and not is_day:
        return "clear_night"
    return kind


def _http_get_json(url: str, timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Unexpected non-object JSON response")
    return data


def geocode_location(location_name: str, timeout: float = 10.0) -> tuple[float, float, str]:
    """Resolve a city/place name to (latitude, longitude, display_name) via Open-Meteo."""
    query = urllib.parse.urlencode({"name": location_name, "count": 1, "language": "en", "format": "json"})
    url = f"https://geocoding-api.open-meteo.com/v1/search?{query}"
    data = _http_get_json(url, timeout=timeout)
    results = data.get("results")
    if not results or not isinstance(results, list):
        raise ValueError(f"Could not geocode location: {location_name!r}")
    top = results[0]
    lat = float(top["latitude"])
    lon = float(top["longitude"])
    name = str(top.get("name", location_name))
    admin = top.get("admin1")
    country_code = top.get("country_code")
    parts = [name]
    if admin and admin != name:
        parts.append(str(admin))
    elif country_code:
        parts.append(str(country_code))
    return lat, lon, ", ".join(parts)


def parse_open_meteo_response(
    payload: dict[str, Any],
    location_name: str,
    units: str,
    forecast_days: int,
    tz: tzinfo,
    fetched_at: datetime | None = None,
    stale: bool = False,
    error: str | None = None,
) -> WeatherSnapshot:
    """Parse an Open-Meteo JSON payload into a WeatherSnapshot."""
    now = fetched_at or datetime.now(tz)
    temp_unit = "°F" if units == "imperial" else "°C"
    wind_unit = "mph" if units == "imperial" else "km/h"

    cur_raw = payload.get("current", {})
    current = CurrentWeather(
        temperature=float(cur_raw.get("temperature_2m", 0.0)),
        apparent_temperature=float(cur_raw.get("apparent_temperature", cur_raw.get("temperature_2m", 0.0))),
        humidity=int(round(float(cur_raw.get("relative_humidity_2m", 0)))),
        wind_speed=float(cur_raw.get("wind_speed_10m", 0.0)),
        weather_code=int(cur_raw.get("weather_code", 0)),
        is_day=bool(cur_raw.get("is_day", 1)),
        temp_unit=temp_unit,
        wind_unit=wind_unit,
    )

    daily_raw = payload.get("daily", {})
    times = daily_raw.get("time", []) or []
    codes = daily_raw.get("weather_code", []) or []
    highs = daily_raw.get("temperature_2m_max", []) or []
    lows = daily_raw.get("temperature_2m_min", []) or []
    precips = daily_raw.get("precipitation_probability_max", []) or []
    sunrises = daily_raw.get("sunrise", []) or []
    sunsets = daily_raw.get("sunset", []) or []

    daily_items: list[DailyForecast] = []
    for idx in range(min(forecast_days, len(times))):
        try:
            d = date.fromisoformat(str(times[idx]))
        except ValueError:
            continue
        sr = _extract_hhmm(sunrises[idx]) if idx < len(sunrises) else ""
        ss = _extract_hhmm(sunsets[idx]) if idx < len(sunsets) else ""
        precip_val = precips[idx] if idx < len(precips) and precips[idx] is not None else 0
        daily_items.append(
            DailyForecast(
                day=d,
                weather_code=int(codes[idx]) if idx < len(codes) and codes[idx] is not None else 0,
                temp_max=float(highs[idx]) if idx < len(highs) and highs[idx] is not None else 0.0,
                temp_min=float(lows[idx]) if idx < len(lows) and lows[idx] is not None else 0.0,
                precip_probability=int(round(float(precip_val))),
                sunrise=sr,
                sunset=ss,
            )
        )

    hourly_raw = payload.get("hourly", {})
    h_times = hourly_raw.get("time", []) or []
    h_temps = hourly_raw.get("temperature_2m", []) or []
    h_codes = hourly_raw.get("weather_code", []) or []
    h_precips = hourly_raw.get("precipitation_probability", []) or []

    hourly_items: list[HourlyForecast] = []
    cutoff_start = now - timedelta(minutes=30)
    for idx in range(len(h_times)):
        try:
            dt = datetime.fromisoformat(str(h_times[idx])).replace(tzinfo=tz)
        except ValueError:
            continue
        if dt < cutoff_start:
            continue
        hp = h_precips[idx] if idx < len(h_precips) and h_precips[idx] is not None else 0
        hourly_items.append(
            HourlyForecast(
                time=dt,
                temperature=float(h_temps[idx]) if idx < len(h_temps) and h_temps[idx] is not None else 0.0,
                weather_code=int(h_codes[idx]) if idx < len(h_codes) and h_codes[idx] is not None else 0,
                precip_probability=int(round(float(hp))),
            )
        )
        if len(hourly_items) >= 24:
            break

    return WeatherSnapshot(
        location_name=location_name,
        fetched_at=now,
        current=current,
        daily=tuple(daily_items),
        hourly=tuple(hourly_items),
        stale=stale,
        error=error,
    )


def _extract_hhmm(iso_ts: Any) -> str:
    if not iso_ts:
        return ""
    text = str(iso_ts)
    if "T" in text:
        return text.split("T", 1)[1][:5]
    return text[:5]


def fetch_weather(
    cfg: WeatherConfig,
    tz: tzinfo,
    cache_dir: Path,
    timeout: float = 10.0,
) -> WeatherSnapshot:
    """Fetch fresh weather from Open-Meteo, falling back to disk cache on error."""
    lat = cfg.latitude
    lon = cfg.longitude
    loc_name = cfg.location_name

    try:
        if lat is None or lon is None:
            lat, lon, resolved_name = geocode_location(cfg.location_name, timeout=timeout)
            if not loc_name:
                loc_name = resolved_name

        params = {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "current": ",".join(
                [
                    "temperature_2m",
                    "relative_humidity_2m",
                    "apparent_temperature",
                    "is_day",
                    "weather_code",
                    "wind_speed_10m",
                ]
            ),
            "hourly": "temperature_2m,precipitation_probability,weather_code",
            "daily": ",".join(
                [
                    "weather_code",
                    "temperature_2m_max",
                    "temperature_2m_min",
                    "sunrise",
                    "sunset",
                    "precipitation_probability_max",
                ]
            ),
            "temperature_unit": "fahrenheit" if cfg.units == "imperial" else "celsius",
            "wind_speed_unit": "mph" if cfg.units == "imperial" else "kmh",
            "forecast_days": str(max(1, min(7, cfg.forecast_days))),
            "timezone": "auto",
        }
        url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
        payload = _http_get_json(url, timeout=timeout)
        fetched_at = datetime.now(tz)
        save_json_cache(
            cache_dir,
            "weather.json",
            {
                "fetched_at": fetched_at.isoformat(),
                "location_name": loc_name,
                "units": cfg.units,
                "payload": payload,
            },
        )
        return parse_open_meteo_response(
            payload=payload,
            location_name=loc_name,
            units=cfg.units,
            forecast_days=cfg.forecast_days,
            tz=tz,
            fetched_at=fetched_at,
            stale=False,
        )
    except Exception as exc:
        cached = load_json_cache(cache_dir, "weather.json")
        if cached and isinstance(cached.get("payload"), dict):
            try:
                cached_ts = datetime.fromisoformat(str(cached["fetched_at"]))
                if cached_ts.tzinfo is None:
                    cached_ts = cached_ts.replace(tzinfo=tz)
            except ValueError:
                cached_ts = datetime.now(tz)
            return parse_open_meteo_response(
                payload=cached["payload"],
                location_name=str(cached.get("location_name", loc_name)),
                units=str(cached.get("units", cfg.units)),
                forecast_days=cfg.forecast_days,
                tz=tz,
                fetched_at=cached_ts,
                stale=True,
                error=f"Offline ({exc.__class__.__name__})",
            )
        raise


def make_demo_weather(tz: tzinfo, units: str = "imperial", location_name: str = "Seattle, WA") -> WeatherSnapshot:
    """Create realistic sample weather data for --demo mode without network calls."""
    now = datetime.now(tz)
    today = now.date()
    is_imp = units == "imperial"
    temp_unit = "°F" if is_imp else "°C"
    wind_unit = "mph" if is_imp else "km/h"

    def t(f_val: float) -> float:
        return f_val if is_imp else round((f_val - 32.0) * 5.0 / 9.0, 1)

    current = CurrentWeather(
        temperature=t(52.0),
        apparent_temperature=t(49.0),
        humidity=64,
        wind_speed=7.0 if is_imp else 11.3,
        weather_code=2,
        is_day=6 <= now.hour < 19,
        temp_unit=temp_unit,
        wind_unit=wind_unit,
    )
    sample_days = [
        (0, 2, 54.0, 41.0, 15, "07:56", "16:25"),
        (1, 61, 49.0, 40.0, 75, "07:56", "16:26"),
        (2, 80, 47.0, 39.0, 65, "07:57", "16:27"),
        (3, 3, 50.0, 38.0, 20, "07:57", "16:28"),
        (4, 0, 53.0, 37.0, 5, "07:57", "16:29"),
    ]
    daily = tuple(
        DailyForecast(
            day=today + timedelta(days=offset),
            weather_code=code,
            temp_max=t(hi),
            temp_min=t(lo),
            precip_probability=precip,
            sunrise=sr,
            sunset=ss,
        )
        for offset, code, hi, lo, precip, sr, ss in sample_days
    )
    base_hour = now.replace(minute=0, second=0, microsecond=0)
    hourly_pattern = [
        (0, 52, 2, 10),
        (3, 50, 2, 15),
        (6, 46, 3, 25),
        (9, 43, 61, 60),
        (12, 42, 61, 70),
        (15, 45, 80, 55),
        (18, 48, 3, 25),
        (21, 46, 2, 15),
    ]
    hourly = tuple(
        HourlyForecast(
            time=base_hour + timedelta(hours=h_off),
            temperature=t(float(temp_f)),
            weather_code=code,
            precip_probability=precip,
        )
        for h_off, temp_f, code, precip in hourly_pattern
    )
    return WeatherSnapshot(
        location_name=location_name,
        fetched_at=now,
        current=current,
        daily=daily,
        hourly=hourly,
        stale=False,
        error=None,
    )

"""Lightweight, subtle weather-reactive ambient background motion for framebuffer mode.

All particles are drawn directly in blended RGB onto the dark canvas before the
cached UI overlay is composited on top — keeping per-frame CPU minimal on a
Raspberry Pi while keeping typography razor-sharp and sleep-friendly.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from PIL import Image, ImageDraw

    from .fb import FBPalette


def _lerp_rgb(
    bg: tuple[int, int, int],
    fg: tuple[int, int, int],
    alpha: float,
) -> tuple[int, int, int]:
    a = max(0.0, min(1.0, alpha))
    inv = 1.0 - a
    return (
        int(round(bg[0] * inv + fg[0] * a)),
        int(round(bg[1] * inv + fg[1] * a)),
        int(round(bg[2] * inv + fg[2] * a)),
    )


@dataclass(frozen=True)
class _ParticleSpec:
    x0: float  # normalized [0, 1)
    y0: float  # normalized [0, 1)
    depth: float  # [0.3, 1.0] — controls size, speed, and subtlety
    phase: float  # radians
    freq: float  # twinkle / sway speed
    tint_mix: float  # [0, 1] blend between primary & secondary weather color
    sparkle: bool  # optional delicate 4-point star


class WeatherAmbientEngine:
    """Stateless-time parametric particle engine (smooth at any FPS, deterministic for previews)."""

    def __init__(self, seed: int = 4219, max_particles: int = 72) -> None:
        rng = random.Random(seed)
        self._specs: tuple[_ParticleSpec, ...] = tuple(
            _ParticleSpec(
                x0=rng.random(),
                y0=rng.random(),
                depth=0.32 + 0.68 * (rng.random() ** 1.15),
                phase=rng.uniform(0.0, math.tau),
                freq=rng.uniform(0.45, 1.35),
                tint_mix=rng.random(),
                sparkle=(i < 8),
            )
            for i in range(max_particles)
        )

    def draw_backdrop(
        self,
        img: "Image.Image",
        draw: "ImageDraw.ImageDraw",
        weather_kind: str,
        pal: "FBPalette",
        t_seconds: float,
        dimmed: bool = False,
    ) -> None:
        """Draw subtle weather-matched ambient motion directly onto `img`."""
        w, h = img.size
        sc = min(w / 1920.0, h / 1080.0)
        # Keep motion extra calm & whisper-quiet during Night-Dim hours
        t = t_seconds * (0.55 if dimmed else 1.0)
        intensity = 0.58 if dimmed else 1.0

        if weather_kind == "clear_night":
            self._draw_night_stars(draw, w, h, sc, pal, t, intensity)
        elif weather_kind == "clear":
            self._draw_sunny_motes(draw, w, h, sc, pal, t, intensity)
        elif weather_kind in ("partly_cloudy", "cloudy"):
            self._draw_cloudy_wisps(draw, w, h, sc, pal, t, intensity, sunny_hint=(weather_kind == "partly_cloudy"))
        elif weather_kind == "fog":
            self._draw_fog_ribbons(draw, w, h, sc, pal, t, intensity)
        elif weather_kind in ("drizzle", "rain"):
            count = 36 if weather_kind == "drizzle" else 60
            self._draw_rain(draw, w, h, sc, pal, t, intensity, count=count)
        elif weather_kind == "snow":
            self._draw_snow(draw, w, h, sc, pal, t, intensity)
        elif weather_kind == "storm":
            self._draw_storm(draw, w, h, sc, pal, t, intensity)
        else:
            self._draw_cloudy_wisps(draw, w, h, sc, pal, t, intensity, sunny_hint=False)

    def _draw_night_stars(
        self,
        draw: "ImageDraw.ImageDraw",
        w: int,
        h: int,
        sc: float,
        pal: "FBPalette",
        t: float,
        intensity: float,
    ) -> None:
        for spec in self._specs[:54]:
            # Very slow celestial drift
            x = ((spec.x0 + t * 0.0008 * spec.depth) % 1.0) * w
            y = ((spec.y0 + t * 0.0003 * spec.depth) % 1.0) * h
            twinkle = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * spec.freq + spec.phase))
            alpha = (0.10 + 0.34 * spec.depth) * twinkle * intensity
            star_tint = _lerp_rgb(pal.text_primary, pal.sun, 0.35 * spec.tint_mix)
            col = _lerp_rgb(pal.bg, star_tint, alpha)
            r = max(1.0, (1.1 + 2.2 * spec.depth) * sc)

            if spec.sparkle and spec.depth > 0.68:
                sr = r * 2.1
                draw.line([(x - sr, y), (x + sr, y)], fill=col, width=max(1, int(round(1.3 * sc))))
                draw.line([(x, y - sr), (x, y + sr)], fill=col, width=max(1, int(round(1.3 * sc))))
                core_col = _lerp_rgb(pal.bg, star_tint, min(0.60, alpha * 1.35))
                draw.ellipse([x - r * 0.7, y - r * 0.7, x + r * 0.7, y + r * 0.7], fill=core_col)
            else:
                draw.ellipse([x - r, y - r, x + r, y + r], fill=col)

        # Rare, calm shooting star gliding smoothly every ~36 seconds (1.5s duration)
        cycle = 36.0
        phase = t % cycle
        if 12.0 <= phase <= 13.5:
            p = (phase - 12.0) / 1.5
            env = math.sin(p * math.pi)
            sx = (0.18 + 0.34 * p) * w
            sy = (0.08 + 0.16 * p) * h
            tail_len = 120.0 * sc * env
            tx = sx - tail_len
            ty = sy - tail_len * 0.45
            steps = 5
            for k in range(steps):
                f0 = k / steps
                f1 = (k + 1) / steps
                px0 = tx + (sx - tx) * f0
                py0 = ty + (sy - ty) * f0
                px1 = tx + (sx - tx) * f1
                py1 = ty + (sy - ty) * f1
                seg_col = _lerp_rgb(pal.bg, pal.text_primary, 0.38 * env * f1 * intensity)
                draw.line([(px0, py0), (px1, py1)], fill=seg_col, width=max(1, int(round((1.0 + 1.5 * f1) * sc))))

    def _draw_sunny_motes(
        self,
        draw: "ImageDraw.ImageDraw",
        w: int,
        h: int,
        sc: float,
        pal: "FBPalette",
        t: float,
        intensity: float,
    ) -> None:
        # Warm, lazy sunlit floating dust motes / soft bokeh orbs
        for spec in self._specs[:28]:
            drift_y = (spec.y0 - t * 0.008 * spec.depth) % 1.0
            sway_x = math.sin(t * 0.35 * spec.freq + spec.phase) * 0.025 * spec.depth
            x = ((spec.x0 + sway_x + t * 0.003 * spec.depth) % 1.0) * w
            y = drift_y * h
            pulse = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 0.55 * spec.freq + spec.phase))
            base_col = _lerp_rgb(pal.sun, pal.temp, spec.tint_mix)
            r = max(1.5, (2.2 + 5.0 * spec.depth) * sc)

            # Soft outer halo + gentle inner core
            halo_col = _lerp_rgb(pal.bg, base_col, (0.05 + 0.09 * spec.depth) * pulse * intensity)
            core_col = _lerp_rgb(pal.bg, base_col, (0.12 + 0.18 * spec.depth) * pulse * intensity)
            hr = r * 1.9
            draw.ellipse([x - hr, y - hr, x + hr, y + hr], fill=halo_col)
            draw.ellipse([x - r, y - r, x + r, y + r], fill=core_col)

    def _draw_cloudy_wisps(
        self,
        draw: "ImageDraw.ImageDraw",
        w: int,
        h: int,
        sc: float,
        pal: "FBPalette",
        t: float,
        intensity: float,
        sunny_hint: bool = False,
    ) -> None:
        # Ultra-soft slow-drifting elongated atmospheric cloud wisps
        for spec in self._specs[:14]:
            speed = 0.005 + 0.007 * spec.depth
            cx = (((spec.x0 + t * speed) % 1.28) - 0.14) * w
            cy = (0.06 + 0.88 * spec.y0) * h
            wisp_w = (190 + 230 * spec.depth) * sc
            wisp_h = (16 + 22 * spec.depth) * sc
            tint = _lerp_rgb(pal.cloud_shadow, pal.sun, 0.22 if sunny_hint else 0.0)
            col = _lerp_rgb(pal.bg, tint, (0.04 + 0.06 * spec.depth) * intensity)
            draw.rounded_rectangle(
                [cx - wisp_w / 2, cy - wisp_h / 2, cx + wisp_w / 2, cy + wisp_h / 2],
                radius=wisp_h / 2,
                fill=col,
            )

        # Plus a handful of very soft ambient motes
        for spec in self._specs[14:30]:
            x = ((spec.x0 + t * 0.004 * spec.depth) % 1.0) * w
            y = ((spec.y0 + math.sin(t * 0.3 + spec.phase) * 0.015) % 1.0) * h
            pulse = 0.4 + 0.6 * (0.5 + 0.5 * math.sin(t * 0.5 * spec.freq + spec.phase))
            tint = pal.sun if (sunny_hint and spec.tint_mix > 0.55) else pal.cloud
            col = _lerp_rgb(pal.bg, tint, (0.07 + 0.11 * spec.depth) * pulse * intensity)
            r = max(1.2, (1.5 + 2.5 * spec.depth) * sc)
            draw.ellipse([x - r, y - r, x + r, y + r], fill=col)

    def _draw_fog_ribbons(
        self,
        draw: "ImageDraw.ImageDraw",
        w: int,
        h: int,
        sc: float,
        pal: "FBPalette",
        t: float,
        intensity: float,
    ) -> None:
        for idx, spec in enumerate(self._specs[:12]):
            direction = 1.0 if idx % 2 == 0 else -1.0
            cx = (((spec.x0 + direction * t * (0.004 + 0.004 * spec.depth)) % 1.35) - 0.175) * w
            cy = (0.08 + 0.84 * spec.y0) * h
            rw = (280 + 320 * spec.depth) * sc
            rh = (22 + 24 * spec.depth) * sc
            col = _lerp_rgb(pal.bg, pal.cloud_shadow, (0.05 + 0.07 * spec.depth) * intensity)
            draw.rounded_rectangle(
                [cx - rw / 2, cy - rh / 2, cx + rw / 2, cy + rh / 2],
                radius=rh / 2,
                fill=col,
            )

    def _draw_rain(
        self,
        draw: "ImageDraw.ImageDraw",
        w: int,
        h: int,
        sc: float,
        pal: "FBPalette",
        t: float,
        intensity: float,
        count: int = 56,
    ) -> None:
        # Delicate wind-angled diagonal rain streaks at 2 depth speeds
        for spec in self._specs[:count]:
            vy = 0.24 + 0.34 * spec.depth
            vx = -0.055 - 0.075 * spec.depth
            x1 = ((spec.x0 + t * vx) % 1.0) * w
            y1 = ((spec.y0 + t * vy) % 1.0) * h
            length = (22 + 34 * spec.depth) * sc
            dx = -length * 0.23
            dy = length
            alpha = (0.12 + 0.22 * spec.depth) * intensity
            col = _lerp_rgb(pal.bg, pal.rain, alpha)
            lw = max(1, int(round((1.2 + 1.4 * spec.depth) * sc)))
            draw.line([(x1, y1), (x1 + dx, y1 + dy)], fill=col, width=lw)

    def _draw_snow(
        self,
        draw: "ImageDraw.ImageDraw",
        w: int,
        h: int,
        sc: float,
        pal: "FBPalette",
        t: float,
        intensity: float,
    ) -> None:
        # Soft, lazily swaying snowflakes
        for spec in self._specs[:48]:
            vy = 0.022 + 0.038 * spec.depth
            sway = math.sin(t * 0.75 * spec.freq + spec.phase) * 0.022 * spec.depth
            x = ((spec.x0 + sway + t * 0.004) % 1.0) * w
            y = ((spec.y0 + t * vy) % 1.0) * h
            r = max(1.3, (1.8 + 3.8 * spec.depth) * sc)
            flake_tint = _lerp_rgb(pal.cloud, pal.text_primary, 0.5)
            alpha = (0.14 + 0.26 * spec.depth) * intensity
            col = _lerp_rgb(pal.bg, flake_tint, alpha)
            if spec.depth > 0.72:
                hr = r * 1.65
                halo = _lerp_rgb(pal.bg, flake_tint, alpha * 0.35)
                draw.ellipse([x - hr, y - hr, x + hr, y + hr], fill=halo)
            draw.ellipse([x - r, y - r, x + r, y + r], fill=col)

    def _draw_storm(
        self,
        draw: "ImageDraw.ImageDraw",
        w: int,
        h: int,
        sc: float,
        pal: "FBPalette",
        t: float,
        intensity: float,
    ) -> None:
        # Rare, ultra-soft distant upper-horizon sheet glow (never a harsh strobe)
        cycle = 22.0
        phase = t % cycle
        if 7.0 <= phase <= 7.8:
            p = (phase - 7.0) / 0.8
            glow = math.sin(p * math.pi) * 0.12 * intensity
            tint = _lerp_rgb(pal.bg, pal.cloud, glow)
            draw.ellipse([-w * 0.1, -h * 0.35, w * 1.1, h * 0.45], fill=tint)
        self._draw_rain(draw, w, h, sc, pal, t, intensity, count=64)

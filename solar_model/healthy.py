"""What a HEALTHY plant converts, from the sunlight model alone: no other plant is used, so a sick neighbour cannot lower it.

Per hour, the panel's output is the sunlight on the roof (rear gain included) times kWp times a performance ratio built from physics:
  - cell temperature: ambient plus (NOCT - 20) / 800 of the sunlight, power falling GAMMA per degree above 25 C;
  - reflection at the glass, which grows as the sun gets low over the panel (so a flat roof loses most in the morning and evening);
  - wiring and mismatch, the inverter, and early-ageing losses, each a typical figure for a sound, clean, unshaded array.
Soiling, shade and faults are NOT in it: those are exactly what a plant is measured against this for.

Without the glass-reflection term the clearest days of the best plants reached only 85 to 89% of it (26 Nov to 5 Dec 2026 and earlier), so a
plant that was fine could never read 100%. With it, a sound plant can reach about 100% on its best days; what is left is satellite error.

Pure functions: no data, no network.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from solar_model.geometry import optical_factor

GAMMA = -0.0030                  # power change per degree C of cell temperature (modern bifacial modules: about -0.29 to -0.35 %/C)
NOCT = 45.0                      # cell temperature rise: (NOCT - 20) / 800 degrees C per W/m2
WIRING_MISMATCH = 0.03
INVERTER = 0.03
AGEING = 0.01
DEFAULT_AMBIENT_C = 28.0         # when an hour carries no temperature
HOURS = range(6, 19)


def hour_pr(ambient_c: float | None, sunlight_wm2: float) -> float:
    """Performance ratio of a healthy plant in one hour (a fraction, about 0.80 to 0.90 in warm sun)."""
    ambient = DEFAULT_AMBIENT_C if ambient_c is None else ambient_c
    cell = ambient + (NOCT - 20.0) / 800.0 * max(0.0, sunlight_wm2)
    return max(0.0, 1.0 + GAMMA * (cell - 25.0)) * (1.0 - WIRING_MISMATCH) * (1.0 - INVERTER) * (1.0 - AGEING)


def healthy_pr(weather: dict[str, Any] | None, lat: float | None = None, lon: float | None = None,
               tilt_deg: float | None = None, facing_deg: float | None = None) -> float | None:
    """Sunlight-weighted healthy performance ratio over the hours of the weather window, or None without sunlight on the roof.
    With the roof's place and angle, the glass-reflection loss of each hour is included."""
    rows = [h for h in (weather or {}).get("hours", []) if h.get("hour") in HOURS and (h.get("gtiWm2") or 0) > 0]
    total = sum(h["gtiWm2"] for h in rows)
    if total <= 0:
        return None

    def one(h: dict[str, Any]) -> float:
        pr = hour_pr(h.get("tempC"), h["gtiWm2"])
        if None in (lat, lon, tilt_deg, facing_deg) or h.get("ghiWm2") is None or not h.get("date"):
            return pr
        y, m, d = (int(x) for x in str(h["date"])[:10].split("-"))
        return pr * optical_factor(h["ghiWm2"], lat, lon, date(y, m, d), h["hour"], tilt_deg, facing_deg)

    return round(sum(h["gtiWm2"] * one(h) for h in rows) / total, 4)

"""Bifacial panels: the extra sunlight picked up on the rear, which depends on how the panels are mounted and what is under them.

A bifacial panel collects light on its back too: sunlight bounced up from the roof surface (and a little sky behind it). How much reaches
the rear depends on the structure. On a raised frame there is a gap and the roof surface is in view, so the rear sees plenty; laid flush on
the roof there is almost no gap, the panel's own body shades the roof beneath it, and the rear gets very little. Flat on the roof is the
worst case. The brighter the surface (white against dark), the more is bounced up.

The shape is first-principles (view factor to the ground x surface reflectance x how much of that ground the rear can see). The SIZE is an
ASSUMED TYPICAL VALUE (a raised frame adds about 5%), not measured on these plants. It was tested against the data (6 Dec 2026) and the
data could not confirm or reject it: a plant's fitted efficiency already includes any steady rear gain, so a constant gain and a higher
efficiency look the same; comparing one plant with another mixes the gain with soiling, shade and orientation error; and this model
predicts almost no change in the gain through the day (5.1 to 6.1%), far less than the hour-by-hour differences between model and plant
(about 5 to 10%, identical on Pugal and Thirumalai, so they come from the sunlight model, not the rear side). A plant measured with and
without its rear side, or a flush plant with many clear days beside a raised one, would settle it. Frame height: the stated heights
(Pugal 6 to 5 ft, Thirumalai 4 to 3 ft, about 1.7 m and 1.1 m) gave the same energy per unit of sunlight to within 1 to 2%, as expected
once clearance is about a metre or more, so height is not in the model.

The roof surface reflectance is also an assumption (white 0.5, grey 0.28, dark 0.12, 0.30 when unset) and the page says so.
The plant's fitted efficiency absorbs whatever the estimate gets wrong.

Pure functions: no data, no network.
"""

from __future__ import annotations

import math
from typing import Any

BIFACIALITY = 0.75        # rear side efficiency relative to the front (modern 610 W bifacial modules are about 0.7 to 0.8)
ROOF_ALBEDO = {"white": 0.50, "grey": 0.28, "dark": 0.12}
DEFAULT_ALBEDO = 0.30     # used when the roof surface is not set
# How much of the bounced light the rear can use: a frame leaves a gap and a view of the roof, flush on the roof leaves almost none.
REAR_ACCESS = {"frame": 0.25, "flush": 0.05}   # frame: assumed typical value (see above); flush is the physical near-zero
MAX_GAIN = 0.20


def resolve_mounting(mounting: str | None, slope_preset: str | None) -> str | None:
    """'frame' or 'flush' as set by the owner; a flat (0 degree) roof is flush by definition. None when it is not known."""
    if mounting in REAR_ACCESS:
        return mounting
    if slope_preset == "flat":
        return "flush"
    return None


def albedo_of(roof_surface: str | None) -> tuple[float, bool]:
    """(reflectance of the roof surface, whether it is an assumption)."""
    if roof_surface in ROOF_ALBEDO:
        return ROOF_ALBEDO[roof_surface], False
    return DEFAULT_ALBEDO, True


def rear_gain(ghi_wm2: float | None, front_wm2: float | None, tilt_deg: float | None, mounting: str | None, albedo: float) -> float:
    """Extra output as a fraction of the front-side sunlight (0.06 means 6% more), for one hour."""
    if mounting not in REAR_ACCESS or ghi_wm2 is None or front_wm2 is None or tilt_deg is None or front_wm2 < 20 or ghi_wm2 <= 0:
        return 0.0
    ground_view = (1.0 + math.cos(math.radians(tilt_deg))) / 2.0     # the rear faces down: it sees the ground, the front sees the sky
    rear_wm2 = ghi_wm2 * albedo * ground_view * REAR_ACCESS[mounting]
    return min(MAX_GAIN, BIFACIALITY * rear_wm2 / front_wm2)


def with_rear_gain(weather: dict[str, Any] | None, tilt_deg: float | None, mounting: str | None, albedo: float) -> dict[str, Any] | None:
    """A copy of the plant's weather whose tilted-plane sunlight (gtiWm2) includes the rear gain, so every expectation downstream
    (expected output, the fitted efficiency, the model's day totals) is for the panel actually installed. The front-side figure is
    kept as gtiFrontWm2. Unchanged when the mounting is not known or the weather has no tilted plane."""
    if not weather or not weather.get("tiltedPlane") or mounting not in REAR_ACCESS:
        return weather

    def lift(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for row in rows:
            gti = row.get("gtiWm2")
            gain = rear_gain(row.get("ghiWm2"), gti, tilt_deg, mounting, albedo)
            out.append({**row, "gtiFrontWm2": gti, "gtiWm2": gti * (1.0 + gain), "rearGain": round(gain, 4)} if gti is not None else row)
        return out

    return {**weather, "hours": lift(weather.get("hours") or []), "minutely15": lift(weather.get("minutely15") or [])}


def mean_gain(weather: dict[str, Any] | None) -> float | None:
    """Energy-weighted gain over the hours that carry one, as a fraction (for the page's one-line note)."""
    rows = [r for r in (weather or {}).get("hours", []) if r.get("gtiFrontWm2")]
    front = sum(r["gtiFrontWm2"] for r in rows)
    return sum(r["gtiFrontWm2"] * r.get("rearGain", 0.0) for r in rows) / front if front > 0 else None

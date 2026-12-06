"""Bifacial panels: the extra sunlight a bright roof surface sends to the rear, taken from MEASUREMENT, not from an assumption.

A bifacial panel also collects light bounced up from what is under it. No size for this is assumed here. The only number in this module is
one that was measured on these plants (6 Dec 2026):

  Govinda Raj (white tiles, panels on a frame) against Pugal and Thirumalai (panels on a frame, roof surface not set), about 1 km apart,
  same size (3.66 kWp, six 610 W panels), same satellite sunlight, and the same sunlight on the roof once tilt and direction are counted
  (front-side ratio 1.00). Over 46 finished days without outages Govinda Raj made 7.9% more than Pugal (middle half of the days 4.8 to 11%)
  and 10.0% more than Thirumalai; on the 32 clear days 9.6% and 10.7%. The DC power off the panels showed the same gap as the AC output and
  the inverter efficiencies were 97.6 to 98.3%, so it is the panels' output, not the inverter. The gap was about 4 to 11% through the
  day and grew from 5.5% in September to 10% in October, as the sun got lower.

So a white roof under a frame-mounted bifacial panel is worth WHITE_FRAME_UPLIFT (8%, the lowest of the measured medians) over a frame roof
without a bright surface. That is a DIFFERENCE between plants: every plant here is bifacial, so a plant's own rear gain with an ordinary roof is
already inside its fitted efficiency and is not added to the model. It rests on ONE white roof; more plants on white (or a flush white roof)
would firm it up. Nothing is applied for any other combination, because nothing was measured for it.

Pure functions: no data, no network.
"""

from __future__ import annotations

from typing import Any

# Measured on Govinda Raj against Pugal and Thirumalai (see above). Applied only where it was measured: panels on a frame, white roof surface.
WHITE_FRAME_UPLIFT = 0.08
MEASURED_ON = "Govinda Raj (white roof, frame) against Pugal and Thirumalai, 46 finished days, 6 Dec 2026"


def resolve_mounting(mounting: str | None, slope_preset: str | None) -> str | None:
    """'frame' or 'flush' as set by the owner; a flat (0 degree) roof is flush by definition. None when it is not known."""
    if mounting in ("frame", "flush"):
        return mounting
    if slope_preset == "flat":
        return "flush"
    return None


def measured_uplift(mounting: str | None, roof_surface: str | None) -> float:
    """The measured extra from a bright roof, as a fraction (0.08 is 8% more); 0 where nothing was measured."""
    return WHITE_FRAME_UPLIFT if mounting == "frame" and roof_surface == "white" else 0.0


def with_measured_uplift(weather: dict[str, Any] | None, mounting: str | None, roof_surface: str | None) -> dict[str, Any] | None:
    """A copy of the plant's weather whose tilted-plane sunlight (gtiWm2) carries the measured white-roof uplift, so every expectation
    downstream is for the panel as installed. The front-side figure is kept as gtiFrontWm2. Unchanged when no uplift was measured for this
    roof, or the weather has no tilted plane."""
    gain = measured_uplift(mounting, roof_surface)
    if not weather or not weather.get("tiltedPlane") or gain <= 0:
        return weather

    def lift(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for row in rows:
            gti = row.get("gtiWm2")
            out.append({**row, "gtiFrontWm2": gti, "gtiWm2": gti * (1.0 + gain), "rearGain": round(gain, 4)} if gti is not None else row)
        return out

    return {**weather, "hours": lift(weather.get("hours") or []), "minutely15": lift(weather.get("minutely15") or [])}


def mean_gain(weather: dict[str, Any] | None) -> float | None:
    """Energy-weighted gain over the hours that carry one, as a fraction (for the page's one-line note)."""
    rows = [r for r in (weather or {}).get("hours", []) if r.get("gtiFrontWm2")]
    front = sum(r["gtiFrontWm2"] for r in rows)
    return sum(r["gtiFrontWm2"] * r.get("rearGain", 0.0) for r in rows) / front if front > 0 else None

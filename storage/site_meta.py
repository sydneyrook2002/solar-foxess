"""A plant's site and panel-layout details: cleaning up what a person typed and writing it back as text."""

from __future__ import annotations

import json
from typing import Any


_SLOPE_DEGREES: dict[str, float] = {
    "flat": 0.0,
    "low": 6.0,
    "medium": 15.0,
    "steep": 25.0,
}


_CARDINAL_DEGREES: dict[str, float] = {
    "N": 0.0,
    "NE": 45.0,
    "E": 90.0,
    "SE": 135.0,
    "S": 180.0,
    "SW": 225.0,
    "W": 270.0,
    "NW": 315.0,
}


def _compass_cardinal(deg: float) -> str:
    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    return dirs[int(((deg % 360) + 22.5) // 45) % 8]


def normalize_site_meta(raw: Any) -> dict[str, Any] | None:
    """Sanitize and normalize optional site/array metadata dict or JSON string."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None

    clean: dict[str, Any] = {}
    lat, lon = raw.get("latitude"), raw.get("longitude")
    try:
        if lat is not None and lat != "" and lon is not None and lon != "":
            lat_f, lon_f = float(lat), float(lon)
            if -90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0:
                clean["latitude"] = round(lat_f, 6)
                clean["longitude"] = round(lon_f, 6)
    except (ValueError, TypeError):
        pass

    loc_label = str(raw.get("locationLabel") or "").strip()
    if loc_label:
        clean["locationLabel"] = loc_label[:120]

    try:
        cnt = int(raw["panelCount"]) if raw.get("panelCount") not in (None, "") else None
        watts = float(raw["panelWatts"]) if raw.get("panelWatts") not in (None, "") else None
        if cnt is not None and 1 <= cnt <= 500:
            clean["panelCount"] = cnt
        if watts is not None and 50 <= watts <= 1500:
            clean["panelWatts"] = round(watts, 1)
    except (ValueError, TypeError):
        pass

    cardinal = str(raw.get("facingCardinal") or "").strip().upper()
    if cardinal in _CARDINAL_DEGREES:
        clean["facingCardinal"] = cardinal

    try:
        if raw.get("facingDeg") not in (None, ""):
            deg = float(raw["facingDeg"]) % 360.0
            clean["facingDeg"] = round(deg, 1)
            if "facingCardinal" not in clean:
                clean["facingCardinal"] = _compass_cardinal(deg)
    except (ValueError, TypeError):
        pass

    if "facingCardinal" in clean and "facingDeg" not in clean:
        clean["facingDeg"] = _CARDINAL_DEGREES[clean["facingCardinal"]]

    preset = str(raw.get("slopePreset") or "").strip().lower()
    if preset in _SLOPE_DEGREES:
        clean["slopePreset"] = preset

    try:
        if raw.get("tiltDeg") not in (None, ""):
            tilt = float(raw["tiltDeg"])
            if 0.0 <= tilt <= 90.0:
                clean["tiltDeg"] = round(tilt, 1)
    except (ValueError, TypeError):
        pass

    if "slopePreset" in clean and "tiltDeg" not in clean:
        clean["tiltDeg"] = _SLOPE_DEGREES[clean["slopePreset"]]

    # 'flush': laid on the roof sheets, so it follows the roof's own (low) slope; 'frame': on a structure with its own angle.
    mounting = str(raw.get("mounting") or "").strip().lower()
    if mounting in ("flush", "frame"):
        clean["mounting"] = mounting

    # What is under the panels: sets how much light bounces up to the rear of a bifacial panel.
    surface = str(raw.get("roofSurface") or "").strip().lower()
    if surface in ("white", "grey", "dark"):
        clean["roofSurface"] = surface

    # Owner's statement that nothing tall shades this roof: the shade tracker uses such plants as its clean reference.
    if raw.get("openRoof") is True:
        clean["openRoof"] = True

    raw_inputs = raw.get("mappedInputs")
    if isinstance(raw_inputs, list):
        valid_inputs = sorted(
            {
                f"PV{int(str(item).upper().replace('PV', '').strip())}"
                for item in raw_inputs
                if str(item).upper().replace("PV", "").strip().isdigit()
            },
            key=lambda s: int(s[2:]),
        )
        if valid_inputs:
            clean["mappedInputs"] = valid_inputs

    note = str(raw.get("note") or "").strip()
    if note:
        clean["note"] = note[:160]

    return clean or None


def format_array_spec(site_meta: dict[str, Any] | None) -> str | None:
    """Build a concise human-readable array summary string from site metadata."""
    if not site_meta:
        return None
    parts: list[str] = []
    cnt, watts = site_meta.get("panelCount"), site_meta.get("panelWatts")
    if cnt and watts:
        w_str = str(int(watts)) if float(watts).is_integer() else str(watts)
        parts.append(f"{cnt}x{w_str}W")

    card = site_meta.get("facingCardinal")
    deg = site_meta.get("facingDeg")
    if card and deg is not None:
        deg_str = str(int(round(deg)))
        parts.append(f"{card} {deg_str}°")
    elif card:
        parts.append(card)

    preset = site_meta.get("slopePreset")
    tilt = site_meta.get("tiltDeg")
    if preset == "flat":
        parts.append("Flat")
    elif preset and tilt is not None:
        parts.append(f"{preset.title()} (~{int(round(tilt))}°)")
    elif tilt is not None:
        parts.append(f"{int(round(tilt))}° tilt")

    summary = " ".join(parts)
    inputs = site_meta.get("mappedInputs") or []
    if inputs:
        summary = f"{summary} - {'/'.join(inputs)}" if summary else "/".join(inputs)
    return summary or None

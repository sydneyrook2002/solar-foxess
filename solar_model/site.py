"""What we know about a site: location, tilt and facing, read from the pinned place and the array text."""

from __future__ import annotations

import re
from typing import Any


_CARDINAL_NAMES: dict[str, str] = {
    "N": "North",
    "NE": "North-East",
    "E": "East",
    "SE": "South-East",
    "S": "South",
    "SW": "South-West",
    "W": "West",
    "NW": "North-West",
}


_SLOPE_PRESET_DEGREES: dict[str, float] = {
    "flat": 0.0,
    "low": 6.0,
    "medium": 15.0,
    "steep": 25.0,
}


_ORIENTATION_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(?:south[-\s]?east|se)\b", "South-East"),
    (r"\b(?:south[-\s]?west|sw)\b", "South-West"),
    (r"\b(?:north[-\s]?east|ne)\b", "North-East"),
    (r"\b(?:north[-\s]?west|nw)\b", "North-West"),
    (r"\beast(?:[-\s]?facing)?\b", "East"),
    (r"\bwest(?:[-\s]?facing)?\b", "West"),
    (r"\bsouth(?:[-\s]?facing)?\b", "South"),
    (r"\bnorth(?:[-\s]?facing)?\b", "North"),
    (r"\bflat\b", "Flat"),
)


def parse_array_spec(raw: str | None) -> dict[str, Any]:
    """Extract structured panel count/wattage, orientation, tilt, and PV inputs from freeform arraySpec."""
    text = str(raw or "").strip()
    if not text:
        return {}
    parsed: dict[str, Any] = {"raw": text}

    panel_m = re.search(r"(\d+)\s*[x×*]\s*(\d+(?:\.\d+)?)\s*w?\b", text, re.I)
    if panel_m:
        cnt = int(panel_m.group(1))
        watts = float(panel_m.group(2))
        if 1 <= cnt <= 200 and 50 <= watts <= 1500:
            parsed["panelCount"] = cnt
            parsed["panelWatts"] = watts
            parsed["specCapacityKwp"] = round((cnt * watts) / 1000.0, 2)

    for pat, label in _ORIENTATION_PATTERNS:
        if re.search(pat, text, re.I):
            parsed["orientation"] = label
            break

    tilt_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:°|deg\b)", text, re.I)
    if tilt_m:
        deg = float(tilt_m.group(1))
        if 0 <= deg <= 90:
            parsed["tiltDeg"] = deg

    inputs = sorted({f"PV{m}" for m in re.findall(r"\bpv\s*(\d+)\b", text, re.I)}, key=lambda s: int(s[2:]))
    if inputs:
        parsed["mappedInputs"] = inputs

    return parsed


def resolve_site_profile(site_meta: dict[str, Any] | None, array_spec: str | None) -> dict[str, Any]:
    """Merge structured site metadata with legacy arraySpec fallback into one canonical profile."""
    parsed = parse_array_spec(array_spec)
    meta = site_meta if isinstance(site_meta, dict) else {}

    panel_cnt = meta.get("panelCount") or parsed.get("panelCount")
    panel_watts = meta.get("panelWatts") or parsed.get("panelWatts")
    spec_kwp = (
        round((int(panel_cnt) * float(panel_watts)) / 1000.0, 2)
        if panel_cnt and panel_watts
        else parsed.get("specCapacityKwp")
    )

    facing_cardinal = str(meta.get("facingCardinal") or "").strip().upper() or None
    facing_deg = float(meta["facingDeg"]) if meta.get("facingDeg") is not None else None
    orientation = _CARDINAL_NAMES.get(facing_cardinal or "", parsed.get("orientation"))

    slope_preset = str(meta.get("slopePreset") or "").strip().lower() or None
    tilt_deg = float(meta["tiltDeg"]) if meta.get("tiltDeg") is not None else parsed.get("tiltDeg")
    if tilt_deg is None and slope_preset in _SLOPE_PRESET_DEGREES:
        tilt_deg = _SLOPE_PRESET_DEGREES[slope_preset]

    mapped_inputs = meta.get("mappedInputs") or parsed.get("mappedInputs")
    lat = float(meta["latitude"]) if meta.get("latitude") is not None else None
    lon = float(meta["longitude"]) if meta.get("longitude") is not None else None
    loc_label = str(meta.get("locationLabel") or "").strip() or None
    note = str(meta.get("note") or "").strip() or None

    facing_parts: list[str] = []
    if facing_cardinal and facing_deg is not None:
        facing_parts.append(f"Faces {facing_cardinal} {int(round(facing_deg))}°")
    elif orientation:
        facing_parts.append(f"Faces {orientation}")
    if slope_preset == "flat":
        facing_parts.append("Flat (0°)")
    elif slope_preset and tilt_deg is not None:
        facing_parts.append(f"{slope_preset.title()} (~{int(round(tilt_deg))}°)")
    elif tilt_deg is not None:
        facing_parts.append(f"~{int(round(tilt_deg))}° slope")

    return {
        "mounting": str(meta.get("mounting") or "").strip().lower() or None,
        "roofSurface": str(meta.get("roofSurface") or "").strip().lower() or None,
        "panelCount": panel_cnt,
        "panelWatts": panel_watts,
        "specCapacityKwp": spec_kwp,
        "mappedInputs": mapped_inputs,
        "facingCardinal": facing_cardinal,
        "facingDeg": facing_deg,
        "orientation": orientation,
        "slopePreset": slope_preset,
        "tiltDeg": tilt_deg,
        "facingLabel": " · ".join(facing_parts) if facing_parts else None,
        "latitude": lat,
        "longitude": lon,
        "locationLabel": loc_label,
        "note": note,
        "raw": array_spec,
    }

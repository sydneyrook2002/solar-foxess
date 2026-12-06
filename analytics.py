"""Engineering diagnostics and statistical analysis for multi-plant FoxESS telemetry."""

from __future__ import annotations

import csv
import io
import math
import re
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any

SOLAR_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
BUCKET_MS = 5 * 60 * 1000
EXPECTED_PR_FACTOR = 0.78
# Real output trails the sunlight model. Checked on the clearest days of Oct-Nov 2026 for three plants (two on one street, one
# 100 km away): the best fit was a 20 minute delay for all three, cutting the hourly error by about 40%. Overcast days are
# dominated by cloud error and show no clear preference, so the shift is judged on clear days only.
MODEL_LAG_MS = 1_200_000


def _fit_reference_pr(ratios: list[float]) -> tuple[float, int] | None:
    usable = [value for value in ratios if .35 <= value <= 1.15]
    if len(usable) < 5:
        return None
    middle = median(usable)
    typical = [value for value in usable if abs(value - middle) <= middle * .25]
    return (round(median(typical), 4), len(typical)) if len(typical) >= 5 else None


def clean_from(wash_date: str, wash_time: str = "evening") -> str:
    """First day the panels were clean. A wash after sunset (the default) leaves the wash day as dirty output;
    a morning wash makes the wash day itself the first clean day."""
    if wash_time == "morning":
        return wash_date
    return (datetime.strptime(wash_date, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()


def _anchored_baseline(history: list[tuple[str, float]], wash_dates: list[Any], day: str) -> tuple[float, int] | None:
    """Clean-panel efficiency a plant is judged against.

    A rolling window would follow the plant's own decline as dust builds, so the baseline is pinned instead:
    the first 14 days after the latest wash on or before `day`; with no wash logged, the better half of all
    earlier days (dirt only ever lowers the ratio). Returns (ratio, days) or None when there is too little data.
    """
    earlier = [(d, r) for d, r in history if d < day]
    starts = [clean_from(*(w if isinstance(w, tuple) else (w,))) for w in wash_dates]
    starts = [c for c in starts if c <= day]
    if starts:
        start = max(starts)
        end = (datetime.strptime(start, "%Y-%m-%d").date() + timedelta(days=14)).isoformat()
        return _fit_reference_pr([r for d, r in earlier if start <= d < end])
    usable = [r for _, r in earlier if .35 <= r <= 1.15]
    if len(usable) < 5:
        return None
    mid = median(usable)
    return _fit_reference_pr([r for r in usable if r >= mid])


def assess_plant_pr(weather: dict[str, Any], generation: dict[str, float], capacity: float) -> tuple[tuple[float, int] | None, dict[str, Any]]:
    """Fit completed days and report which input limited calibration."""
    days: dict[str, dict[int, float]] = {}
    for row in weather.get("hours", []):
        day, hour, value = row.get("date"), row.get("hour"), row.get("gtiWm2")
        if row.get("tilted") is not False and isinstance(hour, int) and 5 <= hour <= 19 and isinstance(value, (int, float)) and math.isfinite(value):
            days.setdefault(day, {})[hour] = max(0, value)
    irradiation = {day: sum(hours.values()) / 1000 for day, hours in days.items() if len(hours) == 15}
    paired = {day: energy for day, energy in generation.items() if day in irradiation and irradiation[day] >= 1.8}
    fit = _fit_reference_pr([energy / (capacity * irradiation[day]) for day, energy in paired.items()]) if capacity > 0 else None
    return fit, {
        "generationDays": len(generation),
        "completeIrradianceDays": len(irradiation),
        "pairedDays": len(paired),
        "status": "fitted" if fit else "insufficient-paired-data" if len(paired) < 5 else "inconsistent-days",
    }


def estimate_plant_pr(weather: dict[str, Any], generation: dict[str, float], capacity: float) -> tuple[float, int] | None:
    return assess_plant_pr(weather, generation, capacity)[0]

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

DIAGNOSTIC_VARIABLES = [
    "pvPower",
    "pv1Power",
    "pv1Volt",
    "pv1Current",
    "generationPower",
    "RVolt",
    "RCurrent",
    "RFreq",
    "invTemperation",
    "boostTemperation",
    "ambientTemperation",
    "runningState",
]

EVIDENCE_VARIABLES = {
    **{f"pv{index}{metric}": (unit, f"PV{index} {label}")
       for index in range(1, 25) for metric, unit, label in
       [("Volt", "V", "voltage"), ("Current", "A", "current"), ("Power", "kW", "power")]},
    **{f"{phase}{metric}": (unit, f"Phase {phase} {label}")
       for phase in "RST" for metric, unit, label in
       [("Volt", "V", "voltage"), ("Current", "A", "current"), ("Freq", "Hz", "frequency"), ("Power", "kW", "power")]},
}


def diagnostic_variables(metrics: dict[str, Any]) -> list[str]:
    optional = [
        key for key in EVIDENCE_VARIABLES
        if key in metrics and isinstance(metrics[key].get("value"), (int, float))
        and metrics[key]["value"] != 0
    ]
    # Ask for all three electrical readings on a string confirmed by any one channel.
    strings = {key[:next(index for index, char in enumerate(key[2:], 2) if not char.isdigit())]
               for key in optional if key.startswith("pv")}
    phases = {key[0] for key in optional if key[0] in "RST"}
    channels = [key for key in EVIDENCE_VARIABLES
                if key[0] in phases or any(key == string + suffix for string in strings for suffix in ("Volt", "Current", "Power"))]
    return list(dict.fromkeys([*DIAGNOSTIC_VARIABLES, *optional, *channels]))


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


def _build_wx_interp_points(weather_data: dict[str, Any] | None, use_tilted: bool) -> list[tuple[int, float]]:
    """Build sorted (epoch_ms, irradiance_Wm2) midpoints from 15m (or 1h fallback) Open-Meteo data."""
    if not weather_data:
        return []
    m15 = weather_data.get("minutely15") or []
    rows = m15 if m15 else (weather_data.get("hours") or [])
    # Open-Meteo values are means of the preceding interval, so their midpoint is half an interval before the label. On clear
    # days the plant's real output peaks about 25 minutes later than that (Pugal and Thirumalai, 30+ clear days: the
    # output-to-sunlight ratio is flattest with the model moved 15 to 35 minutes later), so the model is moved later by that much.
    shift_ms = (450_000 if m15 else 1_800_000) - MODEL_LAG_MS
    pts: list[tuple[int, float]] = []
    for item in rows:
        raw_t = item.get("isoTime") or item.get("isoHour")
        if not raw_t or len(str(raw_t)) < 16:
            continue
        val = item.get("gtiWm2") if use_tilted else item.get("ghiWm2")
        if val is None:
            val = item.get("ghiWm2")
        if val is None:
            continue
        try:
            dt = datetime.fromisoformat(f"{str(raw_t)[:16].replace(' ', 'T')}:00").replace(tzinfo=SOLAR_TIMEZONE)
        except ValueError:
            continue
        pts.append((int(dt.timestamp() * 1000) - shift_ms, max(0.0, float(val))))
    pts.sort(key=lambda x: x[0])
    return pts


def _interp_irrad_at(wx_pts: list[tuple[int, float]], ts_ms: int) -> float | None:
    if len(wx_pts) < 2 or ts_ms < wx_pts[0][0] or ts_ms > wx_pts[-1][0]:
        return None
    lo, hi = 0, len(wx_pts) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if wx_pts[mid][0] <= ts_ms:
            lo = mid
        else:
            hi = mid
    t0, v0 = wx_pts[lo]
    t1, v1 = wx_pts[hi]
    if t1 <= t0:
        return v0
    frac = (ts_ms - t0) / (t1 - t0)
    return v0 + frac * (v1 - v0)


def _compute_time_of_day_alignment(
    weather_data: dict[str, Any] | None,
    pts_ms_kw: list[tuple[int, float]],
    dc_capacity_kwp: float | None,
    use_tilted: bool,
    expected_pr: float = EXPECTED_PR_FACTOR,
) -> dict[str, Any]:
    """Interpolate Open-Meteo irradiance onto exact FoxESS 5-min buckets and compute Morning/Midday/Afternoon averages."""
    wx_pts = _build_wx_interp_points(weather_data, use_tilted)
    if not wx_pts or not pts_ms_kw or not dc_capacity_kwp or dc_capacity_kwp <= 0:
        return {"timeOfDay": [], "alignedSamples": 0, "bucketPearsonR": None}

    segments = [
        ("morning", "Morning", "06:00–10:30", 360, 630),
        ("midday", "Midday", "10:30–14:30", 630, 870),
        ("afternoon", "Afternoon / Eve", "14:30–18:30", 870, 1110),
    ]
    buckets: dict[str, dict[str, list[float]]] = {
        key: {"actual": [], "expected": []} for key, *_ in segments
    }
    xs: list[float] = []
    ys: list[float] = []
    for ts_ms, actual_kw in pts_ms_kw:
        irrad = _interp_irrad_at(wx_pts, ts_ms)
        if irrad is None:
            continue
        dt_local = datetime.fromtimestamp(ts_ms / 1000.0, tz=SOLAR_TIMEZONE)
        mins = dt_local.hour * 60 + dt_local.minute
        if irrad >= 20:
            xs.append(irrad)
            ys.append(float(actual_kw))
        exp_kw = dc_capacity_kwp * (irrad / 1000.0) * expected_pr
        for key, _, _, lo_m, hi_m in segments:
            if lo_m <= mins < hi_m and (irrad >= 30 or actual_kw >= 0.03):
                buckets[key]["actual"].append(float(actual_kw))
                buckets[key]["expected"].append(exp_kw)
                break

    tod_rows: list[dict[str, Any]] = []
    for key, label, window_lbl, _, _ in segments:
        acts = buckets[key]["actual"]
        exps = buckets[key]["expected"]
        if not acts or not exps:
            continue
        act_avg = sum(acts) / len(acts)
        exp_avg = sum(exps) / len(exps)
        tod_rows.append({
            "key": key,
            "label": label,
            "window": window_lbl,
            "samples": len(acts),
            "actualAvgKw": round(act_avg, 2),
            "expectedAvgKw": round(exp_avg, 2),
            "vsExpectedPct": round((act_avg / exp_avg) * 100.0, 1) if exp_avg >= 0.08 else None,
        })

    return {
        "timeOfDay": tod_rows,
        "alignedSamples": len(xs),
        "bucketPearsonR": pearson_corr(xs, ys) if len(xs) >= 6 else None,
    }


MIN_SUN_FOR_RATIO_KWH_M2 = 1.0


def _evaluate_irradiance_fit(
    wx_by_iso_hr: dict[str, dict[str, Any]],
    hourly_actual_for_plant: dict[str, list[float]],
    ac_kwh: float | None,
    dc_capacity_kwp: float | None,
    daytime_irrad_kwh_m2: float,
    use_tilted: bool,
    expected_pr: float = EXPECTED_PR_FACTOR,
) -> dict[str, Any]:
    """Shared weather correlation, clear-vs-cloudy means, and Expected AC (~78% PR) calculation."""
    xs_irrad: list[float] = []
    ys_kw: list[float] = []
    clear_kws: list[float] = []
    cloudy_kws: list[float] = []
    for iso_hr, wx_h in wx_by_iso_hr.items():
        val = wx_h.get("gtiWm2") if use_tilted else wx_h.get("ghiWm2")
        if val is None:
            val = wx_h.get("ghiWm2")
        c = wx_h.get("cloudPct")
        vals = hourly_actual_for_plant.get(iso_hr)
        if not vals or val is None or val < 20:
            continue
        mean_kw = sum(vals) / len(vals)
        xs_irrad.append(val)
        ys_kw.append(mean_kw)
        if c is not None:
            if c < 45:
                clear_kws.append(mean_kw)
            elif c >= 65:
                cloudy_kws.append(mean_kw)

    expected_ac = (
        round(dc_capacity_kwp * daytime_irrad_kwh_m2 * expected_pr, 2)
        if dc_capacity_kwp and dc_capacity_kwp > 0 and daytime_irrad_kwh_m2 > 0
        else None
    )
    pr_pct = (
        round((ac_kwh / (dc_capacity_kwp * daytime_irrad_kwh_m2)) * 100.0, 1)
        if ac_kwh is not None and dc_capacity_kwp and dc_capacity_kwp > 0 and daytime_irrad_kwh_m2 > 0
        else None
    )
    # Under 1 kWh/m² of sunlight (the first hours of a day) the ratio swings wildly: dawn readings gave 160%. Say nothing instead.
    too_little_sun = daytime_irrad_kwh_m2 < MIN_SUN_FOR_RATIO_KWH_M2
    actual_vs_expected_pct = (
        round((ac_kwh / expected_ac) * 100.0, 1)
        if ac_kwh is not None and expected_ac and expected_ac > 0 and not too_little_sun
        else None
    )
    return {
        "tooLittleSun": too_little_sun,
        "ghiPearsonR": pearson_corr(xs_irrad, ys_kw),
        "solarSamples": len(xs_irrad),
        "performanceRatioPct": pr_pct,
        "irradKwhM2": round(daytime_irrad_kwh_m2, 2),
        "expectedAcKwh": expected_ac,
        "actualVsExpectedPct": actual_vs_expected_pct,
        "tilted": use_tilted,
        "clearMeanKw": round(sum(clear_kws) / len(clear_kws), 2) if clear_kws else None,
        "cloudyMeanKw": round(sum(cloudy_kws) / len(cloudy_kws), 2) if cloudy_kws else None,
    }


def _correlate_weather(
    daytime_rows: list[dict[str, Any]],
    hourly_profile: list[dict[str, Any]],
    plant_names: list[str],
    plant_stats: dict[str, dict[str, Any]],
    reference_plant: str,
    weather_data: dict[str, Any] | None,
    plant_weather_map: dict[str, dict[str, Any]] | None = None,
    matched_by_hour: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    """Correlate plant hourly output against local outdoor GHI/GTI, cloud cover, and expected AC."""
    base_wx = weather_data or next(iter((plant_weather_map or {}).values()), None)
    if not base_wx or not base_wx.get("hours"):
        return None

    wx_hours = [h for h in base_wx["hours"] if 6 <= h.get("hour", -1) <= 18]
    if not wx_hours:
        return None

    wx_by_iso_hr = {h["isoHour"]: h for h in wx_hours}

    profile_ghi: dict[int, list[float]] = {}
    profile_cloud: dict[int, list[float]] = {}
    for h in wx_hours:
        hr = h["hour"]
        val = h.get("gtiWm2") if base_wx.get("tiltedPlane") else h.get("ghiWm2")
        if val is not None:
            profile_ghi.setdefault(hr, []).append(val)
        if h.get("cloudPct") is not None:
            profile_cloud.setdefault(hr, []).append(h["cloudPct"])

    for entry in hourly_profile:
        hr = entry["hour"]
        if profile_ghi.get(hr):
            entry["ghiWm2"] = round(sum(profile_ghi[hr]) / len(profile_ghi[hr]), 1)
        if profile_cloud.get(hr):
            entry["cloudPct"] = round(sum(profile_cloud[hr]) / len(profile_cloud[hr]), 0)

    hourly_actual: dict[str, dict[str, list[float]]] = {p: {} for p in plant_names}
    observed_iso_hours: set[str] = set()
    for row in daytime_rows:
        iso_hr = f"{row['isoTime'][:13]}:00"
        observed_iso_hours.add(iso_hr)
        for p in plant_names:
            pd = row["plants"].get(p, {})
            pwr = pd.get("totalPvPower")
            if pwr is None:
                pwr = pd.get("generationPower")
            if pwr is not None:
                hourly_actual[p].setdefault(iso_hr, []).append(pwr)

    max_obs_hr = max(observed_iso_hours) if observed_iso_hours else None
    active_hours = [h for h in wx_hours if max_obs_hr is None or h["isoHour"] <= max_obs_hr]
    if not active_hours:
        active_hours = wx_hours

    daytime_irrad_kwh_m2 = round(sum(max(0.0, h["ghiWm2"]) / 1000.0 for h in active_hours if h.get("ghiWm2") is not None), 2)
    ghi_vals = [h["ghiWm2"] for h in active_hours if h.get("ghiWm2") is not None]
    cloud_vals = [h["cloudPct"] for h in active_hours if h.get("cloudPct") is not None]
    temp_vals = [h["tempC"] for h in active_hours if h.get("tempC") is not None]
    am_ghi = [h["ghiWm2"] for h in active_hours if 6 <= h["hour"] < 10 and h.get("ghiWm2") is not None]
    mid_ghi = [h["ghiWm2"] for h in active_hours if 10 <= h["hour"] < 14 and h.get("ghiWm2") is not None]
    pm_ghi = [h["ghiWm2"] for h in active_hours if 14 <= h["hour"] <= 18 and h.get("ghiWm2") is not None]
    am_cloud = [h["cloudPct"] for h in active_hours if 6 <= h["hour"] < 10 and h.get("cloudPct") is not None]
    pm_cloud = [h["cloudPct"] for h in active_hours if 14 <= h["hour"] <= 18 and h.get("cloudPct") is not None]

    plant_wx: dict[str, dict[str, Any]] = {}
    tilted_notes: list[str] = []
    for p in plant_names:
        own_wx = (plant_weather_map or {}).get(p)
        p_wx = own_wx or base_wx
        p_hours = [h for h in p_wx.get("hours", []) if 6 <= h.get("hour", -1) <= 18 and (max_obs_hr is None or h["isoHour"] <= max_obs_hr)]
        if not p_hours:
            p_hours = active_hours
        p_by_hr = {h["isoHour"]: h for h in p_hours}
        use_tilted = bool(p_wx.get("tiltedPlane"))
        # The plant's matched energy covers only intervals when every plant reported, so the sunlight it is judged
        # against must cover the same intervals (12 five-minute intervals make an hour).
        def _hour_irrad(h: dict[str, Any]) -> float:
            v = max(0.0, (h.get("gtiWm2") if use_tilted else h.get("ghiWm2")) or 0.0) / 1000.0
            if matched_by_hour is None:
                return v
            return v * min(1.0, matched_by_hour.get(h["isoHour"], 0) / 12.0)

        p_irrad = round(sum(_hour_irrad(h) for h in p_hours), 2)
        ps = plant_stats.get(p, {})
        site_prof = resolve_site_profile(ps.get("siteMeta"), ps.get("arraySpec"))
        fit = _evaluate_irradiance_fit(
            wx_by_iso_hr=p_by_hr,
            hourly_actual_for_plant=hourly_actual.get(p, {}),
            ac_kwh=ps.get("matchedAcKwh"),
            dc_capacity_kwp=ps.get("dcCapacityKwp"),
            daytime_irrad_kwh_m2=p_irrad,
            use_tilted=use_tilted,
        )
        p_pts_5m = [
            (row["ts"], float(row["plants"][p]["generationPower"]))
            for row in daytime_rows
            if row["plants"].get(p, {}).get("generationPower") is not None
        ]
        align_5m = _compute_time_of_day_alignment(p_wx, p_pts_5m, ps.get("dcCapacityKwp"), use_tilted)
        fit["timeOfDay"] = align_5m["timeOfDay"]
        fit["alignedSamples"] = align_5m["alignedSamples"]
        if align_5m["bucketPearsonR"] is not None:
            fit["ghiPearsonR"] = align_5m["bucketPearsonR"]
        fit["facingLabel"] = site_prof.get("facingLabel")
        fit["weatherOwn"] = bool(own_wx)
        plant_wx[p] = fit
        if use_tilted and site_prof.get("facingLabel"):
            tilted_notes.append(f"{p} ({site_prof['facingLabel']})")

    ref_r = plant_wx.get(reference_plant, {}).get("ghiPearsonR")
    mean_am_g = round(sum(am_ghi) / len(am_ghi)) if am_ghi else None
    mean_pm_g = round(sum(pm_ghi) / len(pm_ghi)) if pm_ghi else None
    mean_am_c = round(sum(am_cloud) / len(am_cloud)) if am_cloud else None
    mean_pm_c = round(sum(pm_cloud) / len(pm_cloud)) if pm_cloud else None

    loc = base_wx["location"]
    loc_label = ", ".join(part for part in (loc.get("name"), loc.get("admin1")) if part)
    note_parts = [
        f"Local Open-Meteo sunlight in {loc_label} totaled {daytime_irrad_kwh_m2} kWh/m²"
        + (f" (AM avg {mean_am_g} W/m² / {mean_am_c}% cloud vs PM avg {mean_pm_g} W/m² / {mean_pm_c}% cloud)." if mean_am_g is not None and mean_pm_g is not None else ".")
    ]
    if tilted_notes:
        note_parts.append(f"Panel-tilted irradiance applied for {', '.join(tilted_notes)}.")
    if ref_r is not None:
        note_parts.append(f"{reference_plant} tracked outdoor sun at r = {ref_r}.")

    return {
        "source": base_wx.get("source", "Open-Meteo"),
        "location": loc,
        "locationLabel": loc_label,
        "daytimeIrradiationKwhM2": daytime_irrad_kwh_m2,
        "peakGhiWm2": round(max(ghi_vals)) if ghi_vals else None,
        "meanCloudPct": round(sum(cloud_vals) / len(cloud_vals)) if cloud_vals else None,
        "meanTempC": round(sum(temp_vals) / len(temp_vals), 1) if temp_vals else None,
        "morningGhiWm2": mean_am_g,
        "middayGhiWm2": round(sum(mid_ghi) / len(mid_ghi)) if mid_ghi else None,
        "afternoonGhiWm2": mean_pm_g,
        "morningCloudPct": mean_am_c,
        "afternoonCloudPct": mean_pm_c,
        "expectedPrFactor": EXPECTED_PR_FACTOR,
        "note": " ".join(note_parts),
        "plants": plant_wx,
    }


def summarize_single_plant_weather(
    history_series: list[dict[str, Any]],
    weather_data: dict[str, Any] | None,
    dc_capacity_kwp: float | None,
    site_meta: dict[str, Any] | None = None,
    array_spec: str | None = None,
    *,
    begin_ms: int | None = None,
    end_ms: int | None = None,
    today_generation_kwh: float | None = None,
    calibration: tuple[float, int] | None = None,
) -> dict[str, Any] | None:
    """Summarize Open-Meteo sunlight, Expected AC vs Actual AC, PR, and hourly irradiance for Overview."""
    profile = resolve_site_profile(site_meta, array_spec)
    eff_cap = dc_capacity_kwp or profile.get("specCapacityKwp")
    expected_pr, calibration_days = calibration or (EXPECTED_PR_FACTOR, 0)

    # Parse single-plant AC & PV series in window first so client fallback still gets actual kWh & hourly kW
    ac_pts: list[tuple[int, float, str]] = []
    hourly_actual: dict[str, list[float]] = {}
    for var_obj in history_series or []:
        var_name = var_obj.get("variable")
        if var_name != "generationPower":
            continue
        for pt in var_obj.get("data", []) or []:
            val = pt.get("value")
            dt = parse_foxess_time(str(pt.get("time", "")))
            if val is None or dt is None:
                continue
            ts_ms = int(dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
            if begin_ms is not None and ts_ms < begin_ms:
                continue
            if end_ms is not None and ts_ms > end_ms:
                continue
            try:
                fval = float(val)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(fval) or fval < 0:
                continue
            iso_hr = f"{dt.strftime('%Y-%m-%d %H')}:00"
            ac_pts.append((ts_ms, fval, iso_hr))
            if 6 <= dt.hour <= 18:
                hourly_actual.setdefault(iso_hr, []).append(fval)

    # Integrate single-plant AC energy over continuous <=15-min intervals
    ac_pts.sort(key=lambda x: x[0])
    integrated_ac_kwh: float | None = None
    actual_intervals = [
        (t0, t1, (p0 + p1) * 0.5 * (t1 - t0) / 3_600_000)
        for (t0, p0, _), (t1, p1, _) in zip(ac_pts, ac_pts[1:])
        if 0 < t1 - t0 <= 900_000
    ]
    if actual_intervals:
        integrated_ac_kwh = round(sum(energy for _, _, energy in actual_intervals), 2)

    actual_ac_kwh = integrated_ac_kwh if integrated_ac_kwh is not None else today_generation_kwh
    hourly_actual_kw = {
        hr: round(sum(vals) / len(vals), 3)
        for hr, vals in sorted(hourly_actual.items())
        if vals
    }

    if not weather_data or not weather_data.get("hours"):
        return {
            "available": False,
            "siteProfile": profile,
            "dcCapacityKwp": eff_cap,
            "actualAcKwh": actual_ac_kwh,
            "hourlyActualKw": hourly_actual_kw,
        }
    wx_hours = [h for h in weather_data["hours"] if 6 <= h.get("hour", -1) <= 18]
    if not wx_hours:
        return None

    use_tilted = bool(weather_data.get("tiltedPlane"))
    now_ist = datetime.now(SOLAR_TIMEZONE).replace(tzinfo=None)
    end_ref = datetime.fromtimestamp(end_ms / 1000.0, tz=SOLAR_TIMEZONE).replace(tzinfo=None) if end_ms else now_ist
    end_iso_hr = f"{end_ref.strftime('%Y-%m-%d %H')}:00"

    start_iso_hr = datetime.fromtimestamp(begin_ms / 1000.0, tz=SOLAR_TIMEZONE).strftime("%Y-%m-%d %H:00") if begin_ms is not None else ""
    so_far_hours = [h for h in wx_hours if start_iso_hr < h["isoHour"] <= end_iso_hr]

    def _irrad_val(h: dict[str, Any]) -> float | None:
        value = h.get("gtiWm2" if use_tilted else "ghiWm2")
        return max(0.0, float(value)) if value is not None else None

    so_far_irrad = round(sum(_irrad_val(h) or 0 for h in so_far_hours) / 1000.0, 2)
    full_day_irrad = round(sum(_irrad_val(h) or 0 for h in wx_hours) / 1000.0, 2)
    horiz_irrad = round(sum(max(0.0, float(h.get("ghiWm2") or 0.0)) for h in so_far_hours) / 1000.0, 2)

    irrad_by_end = {}
    for hour in wx_hours:
        dt = datetime.fromisoformat(hour["isoHour"])
        value = _irrad_val(hour)
        if dt is not None and value is not None:
            irrad_by_end[int(dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)] = value
    paired_energy = paired_irradiation = 0.0
    paired_count = 0
    for t0, t1, energy in actual_intervals:
        # Radiation is a backward-looking mean. IST hour boundaries are
        # offset by 30 minutes from UTC boundaries.
        offset = 1_800_000
        boundary = ((t0 + offset) // 3_600_000 + 1) * 3_600_000 - offset
        parts = [(boundary, min(t1, boundary) - t0)]
        if t1 > boundary:
            parts.append((boundary + 3_600_000, t1 - boundary))
        if all(end in irrad_by_end for end, _ in parts):
            paired_irradiation += sum(irrad_by_end[end] * duration / 3_600_000_000 for end, duration in parts)
            paired_energy += energy
            paired_count += 1

    fit = _evaluate_irradiance_fit(
        wx_by_iso_hr={h["isoHour"]: h for h in so_far_hours},
        hourly_actual_for_plant=hourly_actual,
        ac_kwh=paired_energy if paired_count else None,
        dc_capacity_kwp=eff_cap,
        daytime_irrad_kwh_m2=paired_irradiation,
        use_tilted=use_tilted,
        expected_pr=expected_pr,
    )
    align_5m = _compute_time_of_day_alignment(
        weather_data,
        [(ts, kw) for ts, kw, _ in ac_pts],
        eff_cap,
        use_tilted,
        expected_pr,
    )
    if align_5m["bucketPearsonR"] is not None:
        fit["ghiPearsonR"] = align_5m["bucketPearsonR"]

    cloud_vals = [h["cloudPct"] for h in so_far_hours if h.get("cloudPct") is not None]
    temp_vals = [h["tempC"] for h in so_far_hours if h.get("tempC") is not None]
    irrad_vals = [value for h in so_far_hours if (value := _irrad_val(h)) is not None]
    loc = weather_data.get("location") or {}
    loc_label = ", ".join(part for part in (loc.get("name"), loc.get("admin1")) if part) or "Pinned site"

    expected_full_day = (
        round(eff_cap * full_day_irrad * expected_pr, 2)
        if eff_cap and eff_cap > 0 and full_day_irrad > 0
        else None
    )

    hourly_out = []
    for h in wx_hours:
        irrad_v = _irrad_val(h)
        hourly_out.append({
            "isoHour": h["isoHour"],
            "date": h["date"],
            "hour": h["hour"],
            "ghiWm2": round(h["ghiWm2"]) if h.get("ghiWm2") is not None else None,
            "gtiWm2": round(h["gtiWm2"]) if h.get("gtiWm2") is not None else None,
            "irradianceWm2": round(irrad_v) if irrad_v is not None else None,
            "expectedKw": round(eff_cap * (irrad_v / 1000.0) * expected_pr, 3) if eff_cap and irrad_v is not None else None,
            "cloudPct": round(h["cloudPct"]) if h.get("cloudPct") is not None else None,
            "tempC": round(h["tempC"], 1) if h.get("tempC") is not None else None,
        })

    m15_list = [m for m in (weather_data.get("minutely15") or []) if 5 <= m.get("hour", -1) <= 19]
    expected_series = [
        {
            "isoTime": m["isoTime"],
            "irradianceWm2": round(value) if value is not None else None,
            "expectedKw": round(eff_cap * (value / 1000.0) * expected_pr, 3) if eff_cap and value is not None else None,
            "resolution": "15m",
        }
        for m in m15_list
        for value in [_irrad_val(m)]
    ] or [
        {
            "isoTime": item["isoHour"],
            "irradianceWm2": item["irradianceWm2"],
            "expectedKw": item["expectedKw"],
            "resolution": "1h",
        }
        for item in hourly_out
    ]

    return {
        "available": True,
        "source": weather_data.get("source", "Open-Meteo"),
        "location": loc,
        "locationLabel": loc_label,
        "elevationM": weather_data.get("elevationM"),
        "tiltedPlane": use_tilted,
        "tiltDeg": weather_data.get("tiltDeg"),
        "compassFacingDeg": weather_data.get("compassFacingDeg"),
        "siteProfile": profile,
        "dcCapacityKwp": eff_cap,
        "expectedPrFactor": expected_pr,
        "calibrationDays": calibration_days,
        "daytimeIrradiationKwhM2": so_far_irrad,
        "fullDayIrradiationKwhM2": full_day_irrad,
        "horizontalIrradiationKwhM2": horiz_irrad,
        "peakWm2": round(max(irrad_vals)) if irrad_vals else None,
        "meanCloudPct": round(sum(cloud_vals) / len(cloud_vals)) if cloud_vals else None,
        "meanTempC": round(sum(temp_vals) / len(temp_vals), 1) if temp_vals else None,
        "actualAcKwh": round(paired_energy, 2) if paired_count else actual_ac_kwh,
        "weatherMatchedIntervals": paired_count,
        "expectedAcKwh": fit["expectedAcKwh"],
        "expectedFullDayAcKwh": expected_full_day,
        "actualVsExpectedPct": fit["actualVsExpectedPct"],
        "performanceRatioPct": fit["performanceRatioPct"],
        "solarCorrelationR": fit["ghiPearsonR"],
        "alignedSamples": align_5m["alignedSamples"],
        "timeOfDay": align_5m["timeOfDay"],
        "prBasisNote": (
            f"Plant baseline fitted at {expected_pr:.0%} PR over {calibration_days} prior complete days."
            if calibration_days else "Generic weather estimate uses an assumed 78% performance ratio. This plant has insufficient calibration data."
        ),
        "clearMeanKw": fit["clearMeanKw"],
        "cloudyMeanKw": fit["cloudyMeanKw"],
        "hourly": hourly_out,
        "expectedSeries": expected_series,
    }


@lru_cache(maxsize=16)
def _tz_from_offset(offset: str):
    # A handful of distinct offsets, parsed tens of thousands of times: parse each once.
    return datetime.strptime(offset, "%z").tzinfo


def parse_foxess_time(time_str: str) -> datetime | None:
    """Parse FoxESS timestamp like '2026-12-01 06:21:29 IST+0530' into naive local datetime."""
    if not time_str or len(time_str) < 19:
        return None
    try:
        dt = datetime.fromisoformat(time_str[:19])
        offset = time_str[-6:] if time_str[-6:-5] in ("+", "-") else time_str[-5:]
        if time_str.endswith("Z"):
            dt = dt.replace(tzinfo=timezone.utc)
        elif offset[:1] in ("+", "-"):
            dt = dt.replace(tzinfo=_tz_from_offset(offset))
        if dt.tzinfo is not None:
            return dt.astimezone(SOLAR_TIMEZONE).replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def bucket_5min(dt: datetime) -> datetime:
    """Floor datetime to the nearest 5-minute boundary."""
    minute = (dt.minute // 5) * 5
    return dt.replace(minute=minute, second=0, microsecond=0)


def _rank_array(values: list[float]) -> list[float]:
    """Compute average ranks (1-based) for Spearman correlation."""
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def pearson_corr(xs: list[float], ys: list[float]) -> float | None:
    """Compute Pearson correlation coefficient for paired samples."""
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs)
    dy = sum((y - my) ** 2 for y in ys)
    denom = math.sqrt(dx * dy)
    if denom == 0:
        return None
    return round(num / denom, 4)


def spearman_corr(xs: list[float], ys: list[float]) -> float | None:
    """Compute Spearman rank correlation coefficient for paired samples."""
    if len(xs) < 3:
        return None
    return pearson_corr(_rank_array(xs), _rank_array(ys))


def paired_correlation(
    xs: list[float | None],
    ys: list[float | None],
    total_possible: int,
) -> dict[str, Any]:
    """Compute Pearson, Spearman, sample count, and coverage over non-null pairs."""
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys) if x is not None and y is not None]
    n = len(pairs)
    px = [p[0] for p in pairs]
    py = [p[1] for p in pairs]
    coverage = round((n / total_possible) * 100.0, 1) if total_possible > 0 else 0.0
    return {
        "pearson": pearson_corr(px, py),
        "spearman": spearman_corr(px, py),
        "n": n,
        "coveragePct": coverage,
    }


def linear_regression(xs: list[float], ys: list[float]) -> dict[str, Any]:
    """Ordinary least squares y = slope * x + intercept with R^2 and RMSE."""
    n = len(xs)
    if n < 3:
        return {"n": n, "slope": None, "intercept": None, "r2": None, "rmse": None, "meanResidual": None}
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return {"n": n, "slope": None, "intercept": None, "r2": None, "rmse": None, "meanResidual": None}
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    residuals = [y - (slope * x + intercept) for x, y in zip(xs, ys)]
    ss_res = sum(r ** 2 for r in residuals)
    ss_tot = sum((y - my) ** 2 for y in ys)
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else None
    rmse = math.sqrt(ss_res / n)
    return {
        "n": n,
        "slope": round(slope, 4),
        "intercept": round(intercept, 4),
        "r2": round(r2, 4) if r2 is not None else None,
        "rmse": round(rmse, 4),
        "meanResidual": round(sum(residuals) / n, 4),
    }


def _quantiles(values: list[float]) -> dict[str, float | None]:
    """Compute min, Q1, median, Q3, max, and IQR for sorted numeric samples."""
    if not values:
        return {"min": None, "q1": None, "median": None, "q3": None, "max": None, "iqr": None}
    s = sorted(values)
    n = len(s)

    def _pct(p: float) -> float:
        idx = p * (n - 1)
        lo = int(math.floor(idx))
        hi = int(math.ceil(idx))
        if lo == hi:
            return s[lo]
        return s[lo] + (s[hi] - s[lo]) * (idx - lo)

    q1 = _pct(0.25)
    med = _pct(0.50)
    q3 = _pct(0.75)
    return {
        "min": round(s[0], 3),
        "q1": round(q1, 3),
        "median": round(med, 3),
        "q3": round(q3, 3),
        "max": round(s[-1], 3),
        "iqr": round(q3 - q1, 3),
    }


def _size_scales(plant_meta: dict[str, dict[str, Any]], reference_plant: str) -> dict[str, float]:
    """cap_ref / cap_p: multiply a raw power ratio by this to compare plants per kWp. 1.0 when a size is unknown."""
    ref = (plant_meta.get(reference_plant) or {}).get("dcCapacityKwp") or 0
    out: dict[str, float] = {}
    for p, m in plant_meta.items():
        cap = (m or {}).get("dcCapacityKwp") or 0
        out[p] = (ref / cap) if ref > 0 and cap > 0 else 1.0
    return out


def _compute_condition_bins(
    daytime_rows: list[dict[str, Any]],
    plant_names: list[str],
    reference_plant: str,
    bin_width: float = 0.5,
    exclude_disturbed: bool = False,
    period_filter: str | None = None,
    scales: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Group matched timestamps into 0.25 or 0.5 kW reference generation bins."""
    max_kw = 4.0
    bin_defs: list[tuple[float, float, str]] = []
    lo = 0.0
    while lo < max_kw - 1e-9:
        hi = round(lo + bin_width, 2)
        bin_defs.append((round(lo, 2), hi, f"{lo:.2f}-{hi:.2f} kW"))
        lo = hi
    bin_defs.append((max_kw, 10.0, f"{max_kw:.2f}+ kW"))

    results: list[dict[str, Any]] = []

    for lo, hi, label in bin_defs:
        bin_rows = []
        for r in daytime_rows:
            if period_filter == "morning" and r["period"] != "morning":
                continue
            if period_filter == "afternoon" and r["period"] not in ("afternoon", "midday"):
                continue
            if period_filter == "pm_only" and int(r["isoTime"][11:13]) < 12:
                continue
            if period_filter == "am_only" and int(r["isoTime"][11:13]) >= 12:
                continue
            rp = r["plants"].get(reference_plant, {}).get("pv1Power")
            if rp is not None and lo <= rp < hi:
                bin_rows.append(r)

        ref_count = len(bin_rows)
        if ref_count == 0:
            continue

        ref_powers = [r["plants"][reference_plant]["pv1Power"] for r in bin_rows]
        ref_med_p = _quantiles(ref_powers)["median"] or 0.0

        plants_in_bin: dict[str, Any] = {}
        for p in plant_names:
            matched_pairs = []
            for r in bin_rows:
                pd = r["plants"].get(p, {})
                ref_pd = r["plants"].get(reference_plant, {})
                pp = pd.get("pv1Power")
                rp = ref_pd.get("pv1Power")
                if pp is None or rp is None:
                    continue
                if exclude_disturbed:
                    rv = pd.get("RVolt")
                    if (rv is not None and rv >= 250.0) or (rp >= 0.30 and pp <= 0.05):
                        continue
                matched_pairs.append((pd, ref_pd))

            n = len(matched_pairs)
            cov = round((n / ref_count) * 100.0, 1) if ref_count > 0 else 0.0

            p_vals = [m[0]["pv1Power"] for m in matched_pairs if m[0].get("pv1Power") is not None]
            v_vals = [m[0]["pv1Volt"] for m in matched_pairs if m[0].get("pv1Volt") is not None]
            i_vals = [m[0]["pv1Current"] for m in matched_pairs if m[0].get("pv1Current") is not None]
            rv_vals = [m[0]["RVolt"] for m in matched_pairs if m[0].get("RVolt") is not None]
            t_vals = [m[0]["invTemperation"] for m in matched_pairs if m[0].get("invTemperation") is not None]

            sc = (scales or {}).get(p, 1.0)
            ratios = [sc * m[0]["pv1Power"] / m[1]["pv1Power"] for m in matched_pairs if m[1].get("pv1Power", 0) >= 0.15]
            dv_vals = [m[0]["pv1Volt"] - m[1]["pv1Volt"] for m in matched_pairs if m[0].get("pv1Volt") is not None and m[1].get("pv1Volt") is not None]
            di_vals = [m[0]["pv1Current"] - m[1]["pv1Current"] for m in matched_pairs if m[0].get("pv1Current") is not None and m[1].get("pv1Current") is not None]
            drv_vals = [m[0]["RVolt"] - m[1]["RVolt"] for m in matched_pairs if m[0].get("RVolt") is not None and m[1].get("RVolt") is not None]
            dt_vals = [m[0]["invTemperation"] - m[1]["invTemperation"] for m in matched_pairs if m[0].get("invTemperation") is not None and m[1].get("invTemperation") is not None]

            pq = _quantiles(p_vals)
            vq = _quantiles(v_vals)
            iq = _quantiles(i_vals)
            rvq = _quantiles(rv_vals)
            tq = _quantiles(t_vals)

            deficit_pct = (
                round(((pq["median"] - ref_med_p) / ref_med_p) * 100.0, 2)
                if pq["median"] is not None and ref_med_p > 0
                else None
            )

            plants_in_bin[p] = {
                "n": n,
                "coveragePct": cov,
                "medianVolt": vq["median"],
                "iqrVolt": vq["iqr"],
                "voltBox": [vq["min"], vq["q1"], vq["median"], vq["q3"], vq["max"]] if vq["median"] is not None else None,
                "medianCurrent": iq["median"],
                "iqrCurrent": iq["iqr"],
                "currentBox": [iq["min"], iq["q1"], iq["median"], iq["q3"], iq["max"]] if iq["median"] is not None else None,
                "medianPower": pq["median"],
                "iqrPower": pq["iqr"],
                "powerBox": [pq["min"], pq["q1"], pq["median"], pq["q3"], pq["max"]] if pq["median"] is not None else None,
                "relativeDeficitPct": deficit_pct,
                "medianRatio": _quantiles(ratios)["median"],
                "medianDeltaVolt": _quantiles(dv_vals)["median"],
                "medianDeltaCurrent": _quantiles(di_vals)["median"],
                "medianDeltaGridVolt": _quantiles(drv_vals)["median"],
                "medianDeltaTemp": _quantiles(dt_vals)["median"],
                "medianGridVolt": rvq["median"],
                "medianInvTemp": tq["median"],
            }

        results.append({
            "bin": label,
            "minKw": lo,
            "maxKw": hi,
            "refSamples": ref_count,
            "refMedianPower": ref_med_p,
            "plants": plants_in_bin,
        })

    return results


def _detect_plateau_and_nonlinearity(
    bins: list[dict[str, Any]],
    plant_names: list[str],
    reference_plant: str,
) -> dict[str, Any]:
    """Detect whether current or power plateaus / drops nonlinearly at higher reference power."""
    summary: dict[str, Any] = {}
    low_bins = [b for b in bins if b["maxKw"] <= 1.25]
    high_bins = [b for b in bins if b["minKw"] >= 1.5]

    for p in plant_names:
        low_ratios = [b["plants"][p]["medianRatio"] for b in low_bins if b["plants"].get(p, {}).get("medianRatio") is not None]
        high_ratios = [b["plants"][p]["medianRatio"] for b in high_bins if b["plants"].get(p, {}).get("medianRatio") is not None]
        high_currents = [b["plants"][p]["medianCurrent"] for b in high_bins if b["plants"].get(p, {}).get("medianCurrent") is not None]
        high_powers = [b["plants"][p]["medianPower"] for b in high_bins if b["plants"].get(p, {}).get("medianPower") is not None]

        low_r = round(sum(low_ratios) / len(low_ratios), 3) if low_ratios else None
        high_r = round(sum(high_ratios) / len(high_ratios), 3) if high_ratios else None

        pattern = "Proportional / Reference-Aligned"
        if p != reference_plant and low_r is not None and high_r is not None:
            if low_r - high_r >= 0.15:
                pattern = "High-Generation Divergence / Current Plateau"
            elif high_r - low_r >= 0.15:
                pattern = "Low-Generation Deficit / High-Power Recovery"
            elif high_r < 0.85:
                pattern = "Broad Amplitude Reduction"

        summary[p] = {
            "lowPowerMeanRatio": low_r,
            "highPowerMeanRatio": high_r,
            "maxBinMedianCurrent": max(high_currents) if high_currents else None,
            "maxBinMedianPower": max(high_powers) if high_powers else None,
            "pattern": pattern,
        }
    return summary


def _compute_weighted_regimes(
    daytime_rows: list[dict[str, Any]],
    plant_names: list[str],
    volt_threshold: float,
) -> dict[str, dict[str, Any]]:
    """Compute sample, time-weighted, and energy-weighted operating regime statistics."""
    regimes: dict[str, dict[str, Any]] = {}
    max_dt_hours = 0.25  # Cap interval weight at 15 min across missing gaps

    for p in plant_names:
        pts: list[dict[str, Any]] = []
        for idx, r in enumerate(daytime_rows):
            pd = r["plants"].get(p, {})
            v = pd.get("pv1Volt")
            i = pd.get("pv1Current")
            pw = pd.get("pv1Power")
            if v is not None and i is not None and pw is not None and pw >= 0.05:
                if idx + 1 < len(daytime_rows):
                    dt_h = min((daytime_rows[idx + 1]["ts"] - r["ts"]) / 3_600_000.0, max_dt_hours)
                else:
                    dt_h = 5.0 / 60.0
                dt_h = max(dt_h, 0.0)
                pts.append({"v": v, "i": i, "p": pw, "dtH": dt_h, "eKwh": pw * dt_h})

        total_n = len(pts)
        total_h = sum(pt["dtH"] for pt in pts)
        total_kwh = sum(pt["eKwh"] for pt in pts)

        high = [pt for pt in pts if pt["v"] >= volt_threshold]
        low = [pt for pt in pts if pt["v"] < volt_threshold]

        high_h = sum(pt["dtH"] for pt in high)
        high_kwh = sum(pt["eKwh"] for pt in high)

        regimes[p] = {
            "voltThreshold": volt_threshold,
            "totalPoints": total_n,
            "totalHours": round(total_h, 2),
            "totalEnergyKwh": round(total_kwh, 2),
            "medianVolt": _quantiles([pt["v"] for pt in pts])["median"],
            "medianCurrent": _quantiles([pt["i"] for pt in pts])["median"],
            "highVoltSharePct": round((len(high) / total_n) * 100.0, 1) if total_n else 0.0,
            "highVoltTimeWeightedPct": round((high_h / total_h) * 100.0, 1) if total_h > 0 else 0.0,
            "highVoltEnergyWeightedPct": round((high_kwh / total_kwh) * 100.0, 1) if total_kwh > 0 else 0.0,
            "highVoltMeanPower": round(sum(pt["p"] for pt in high) / len(high), 3) if high else None,
            "nominalVoltMeanPower": round(sum(pt["p"] for pt in low) / len(low), 3) if low else None,
        }
    return regimes


def _compute_voltage_drop_transitions(
    daytime_rows: list[dict[str, Any]],
    plant_names: list[str],
    reference_plant: str,
    plant_meta: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect transitions where PV voltage drops while current & power increase significantly."""
    transitions: list[dict[str, Any]] = []
    for p in plant_names:
        meta = plant_meta.get(p, {})
        for idx in range(1, len(daytime_rows)):
            prev_pd = daytime_rows[idx - 1]["plants"].get(p, {})
            curr_pd = daytime_rows[idx]["plants"].get(p, {})
            prev_ref = daytime_rows[idx - 1]["plants"].get(reference_plant, {}).get("pv1Power")
            curr_ref = daytime_rows[idx]["plants"].get(reference_plant, {}).get("pv1Power")

            v0, v1 = prev_pd.get("pv1Volt"), curr_pd.get("pv1Volt")
            i0, i1 = prev_pd.get("pv1Current"), curr_pd.get("pv1Current")
            p0, p1 = prev_pd.get("pv1Power"), curr_pd.get("pv1Power")

            if None in (v0, v1, i0, i1, p0, p1):
                continue

            dv = round(v1 - v0, 1)
            di = round(i1 - i0, 2)
            dp = round(p1 - p0, 3)

            if dv <= -15.0 and di >= 0.5 and dp >= 0.25:
                rv0, rv1 = prev_pd.get("RVolt"), curr_pd.get("RVolt")
                t0, t1 = prev_pd.get("invTemperation"), curr_pd.get("invTemperation")
                d_ref = round(curr_ref - prev_ref, 3) if (prev_ref is not None and curr_ref is not None) else None
                d_rvolt = round(rv1 - rv0, 1) if (rv0 is not None and rv1 is not None) else None
                d_temp = round(t1 - t0, 1) if (t0 is not None and t1 is not None) else None
                transitions.append({
                    "plant": p,
                    "ts": daytime_rows[idx]["ts"],
                    "time": daytime_rows[idx]["isoTime"],
                    "pv1VoltBefore": v0,
                    "pv1VoltAfter": v1,
                    "deltaVolt": dv,
                    "pv1CurrentBefore": i0,
                    "pv1CurrentAfter": i1,
                    "deltaCurrent": di,
                    "pv1PowerBefore": p0,
                    "pv1PowerAfter": p1,
                    "deltaPower": dp,
                    "deltaRefPower": d_ref,
                    "deltaGridVolt": d_rvolt,
                    "deltaInvTemp": d_temp,
                    "runningState": meta.get("runningState"),
                    "faultCount": meta.get("faultCount"),
                })
    return sorted(transitions, key=lambda x: x["ts"], reverse=True)[:50]


def _compute_period_separation(
    daytime_rows: list[dict[str, Any]],
    plant_names: list[str],
    reference_plant: str,
    scales: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Separate fault-free operating periods from shutdown/reconnection & >=250V grid periods."""
    sep: dict[str, Any] = {}
    for p in plant_names:
        sc = (scales or {}).get(p, 1.0)
        fault_free_ratios: list[float] = []
        disturbed_ratios: list[float] = []
        disturbed_count = 0
        fault_free_count = 0

        for r in daytime_rows:
            pd = r["plants"].get(p, {})
            rp = r["plants"].get(reference_plant, {}).get("pv1Power")
            pp = pd.get("pv1Power")
            rv = pd.get("RVolt")
            if pp is None:
                continue

            is_disturbed = (rv is not None and rv >= 250.0) or (
                rp is not None and rp >= 0.30 and pp <= 0.05
            )
            if is_disturbed:
                disturbed_count += 1
                if rp is not None and rp >= 0.30:
                    disturbed_ratios.append(sc * pp / rp)
            else:
                fault_free_count += 1
                if rp is not None and rp >= 0.30:
                    fault_free_ratios.append(sc * pp / rp)

        sep[p] = {
            "faultFreeSamples": fault_free_count,
            "shutdownOrOvervoltSamples": disturbed_count,
            "faultFreeMeanRatioVsRef": round(sum(fault_free_ratios) / len(fault_free_ratios), 3)
            if fault_free_ratios
            else None,
            "disturbedMeanRatioVsRef": round(sum(disturbed_ratios) / len(disturbed_ratios), 3)
            if disturbed_ratios
            else None,
        }
    return sep


def _compute_firmware_serial_comparison(plant_meta: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Compare firmware versions and serial-number prefixes generically across plants."""
    rows = []
    for p, m in plant_meta.items():
        sn = m.get("deviceSN") or ""
        sn_group = sn[:8] if len(sn) >= 8 else (sn or "Unknown")
        rows.append({
            "plant": p,
            "serialGroup": sn_group,
            "deviceSN": sn,
            "productType": m.get("productType"),
            "hardwareVersion": m.get("hardwareVersion"),
            "masterVersion": m.get("masterVersion"),
            "slaveVersion": m.get("slaveVersion"),
            "managerVersion": m.get("managerVersion"),
            "afciVersion": m.get("afciVersion"),
        })

    def _distinct(field: str) -> list[Any]:
        return sorted({str(r.get(field)) for r in rows})

    return {
        "plants": rows,
        "differences": {
            "masterVersion": len(_distinct("masterVersion")) > 1,
            "slaveVersion": len(_distinct("slaveVersion")) > 1,
            "managerVersion": len(_distinct("managerVersion")) > 1,
            "afciVersion": len(_distinct("afciVersion")) > 1,
            "hardwareVersion": len(_distinct("hardwareVersion")) > 1,
            "serialGroup": len(_distinct("serialGroup")) > 1,
        },
    }


def _evaluate_hypotheses(
    plant_stats: dict[str, Any],
    reference_plant: str,
    regression: dict[str, Any],
    regimes: dict[str, Any],
    transitions: list[dict[str, Any]],
    period_sep: dict[str, Any],
    firmware_cmp: dict[str, Any],
    events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deterministically evaluate hypotheses as Supported, Contradicted, or Unresolved."""
    hypotheses: list[dict[str, Any]] = []
    ref_s = plant_stats.get(reference_plant, {})
    other_plants = [p for p in plant_stats if p != reference_plant]

    # H1: Pure proportional amplitude scaling vs distinct MPPT operating regime
    ref_kwh = ref_s.get("integratedWindowKwh") or 0
    lagging_plants = [
        p
        for p in other_plants
        if ref_kwh > 0 and (plant_stats[p].get("integratedWindowKwh") or 0) < ref_kwh * 0.90
    ]
    focus_plants = lagging_plants or other_plants
    high_v_shares = [regimes[p]["highVoltTimeWeightedPct"] for p in focus_plants if p in regimes]
    ref_v_share = regimes.get(reference_plant, {}).get("highVoltTimeWeightedPct", 0.0)
    r2_vals = [regression[p].get("r2") for p in focus_plants if regression.get(p, {}).get("r2") is not None]

    if focus_plants and high_v_shares and max(high_v_shares) >= 30.0 and ref_v_share < 15.0:
        f_shares_str = ", ".join(f"{p}={regimes[p]['highVoltTimeWeightedPct']}%" for p in focus_plants)
        f_r2_str = ", ".join(f"{p}={regression[p].get('r2')}" for p in focus_plants)
        hypotheses.append({
            "id": "mppt-regime-divergence",
            "hypothesis": "Trailing plants operate in a distinct high-voltage / low-current MPPT region rather than simple proportional amplitude scaling.",
            "status": "Supported",
            "evidence": f"Time-weighted share >= {regimes[focus_plants[0]]['voltThreshold']}V: {f_shares_str} vs {reference_plant}={ref_v_share}%. Linear R^2 vs {reference_plant}: {f_r2_str}.",
            "caveat": "Historical V/I operating points show where the inverter operated, not controlled I-V curves; string Voc/shading checks are still required.",
        })
    elif focus_plants:
        shares_str = ", ".join(f"{p}: {regimes[p]['highVoltTimeWeightedPct']}%" for p in focus_plants if p in regimes) or "N/A"
        hypotheses.append({
            "id": "mppt-regime-divergence",
            "hypothesis": "Trailing plants operate in a distinct high-voltage / low-current MPPT region.",
            "status": "Contradicted" if r2_vals and min(r2_vals) >= 0.85 else "Unresolved",
            "evidence": f"Time-weighted >= threshold shares: {shares_str}.",
            "caveat": "Evaluated over selected window only.",
        })

    # H2: Intermittent voltage-drop / power-jump transitions independent of irradiance
    indep_jumps = [t for t in transitions if t.get("deltaRefPower") is not None and abs(t["deltaRefPower"]) < 0.25]
    if transitions:
        hypotheses.append({
            "id": "voltage-drop-recovery",
            "hypothesis": "Underperforming plants occasionally jump from high-V/low-I to lower-V/higher-I/power independently of sunlight changes.",
            "status": "Supported" if indep_jumps else "Unresolved",
            "evidence": f"Detected {len(transitions)} voltage-drop/power-jump transition(s) (dV <= -15V, dI >= +0.5A, dP >= +0.25kW); {len(indep_jumps)} occurred while reference plant power changed by < 0.25 kW.",
            "caveat": "Small cloud edges on one rooftop vs another cannot be ruled out without a local pyranometer.",
        })
    else:
        hypotheses.append({
            "id": "voltage-drop-recovery",
            "hypothesis": "Underperforming plants occasionally jump from high-V/low-I to lower-V/higher-I/power.",
            "status": "Unresolved",
            "evidence": "No transitions met dV <= -15V, dI >= +0.5A, dP >= +0.25kW in the selected window.",
            "caveat": "Try widening the date range or lowering thresholds.",
        })

    # H3: Grid overvoltage (>=250V) or shutdowns explain the entire deficit
    overvolt_plants = sorted({ev["plant"] for ev in events if ev["type"] == "grid_overvoltage"})
    ff_ratios = {
        p: period_sep[p]["faultFreeMeanRatioVsRef"]
        for p in focus_plants
        if p in period_sep and period_sep[p].get("faultFreeMeanRatioVsRef") is not None
    }
    if focus_plants:
        ov_str = ", ".join(overvolt_plants) if overvolt_plants else "None"
        ff_str = ", ".join(f"{p}: {round(v * 100)}%" for p, v in ff_ratios.items()) if ff_ratios else "N/A"
        hypotheses.append({
            "id": "grid-fault-causation",
            "hypothesis": "Grid overvoltage or inverter shutdown/reconnection events explain the generation deficit.",
            "status": "Contradicted" if (ff_ratios and min(ff_ratios.values()) < 0.85) else "Unresolved",
            "evidence": f"Plants with >=250V RVolt samples: {ov_str}. During undisturbed telemetry periods (excluding >=250 V and <=50 W samples), trailing plant mean ratio vs {reference_plant}: {ff_str}.",
            "caveat": "Positive correlation between RVolt and generation does not imply causation (both rise during midday).",
        })

    # H4: Firmware or hardware version differences across plants
    if len(plant_stats) >= 2:
        diffs = firmware_cmp.get("differences", {})
        fw_diff_fields = [k for k, v in diffs.items() if v and k != "serialGroup"]
        serial_groups = sorted({r.get("serialGroup", "Unknown") for r in firmware_cmp.get("plants", [])})
        serial_str = ", ".join(serial_groups) if serial_groups else "None"
        fw_str = ", ".join(fw_diff_fields) if fw_diff_fields else "None (all report identical master/slave/manager/AFCI versions)"
        hypotheses.append({
            "id": "firmware-difference",
            "hypothesis": "Visible inverter firmware or hardware version differences across plants explain output differences.",
            "status": "Contradicted" if not fw_diff_fields else "Unresolved",
            "evidence": f"Serial prefixes present: {serial_str}. Exposed version fields differing across plants: {fw_str}.",
            "caveat": "Internal factory calibration or undocumented hardware revisions cannot be ruled out from API metadata alone.",
        })

    # H5: DC-to-AC conversion efficiency difference
    effs = {p: plant_stats[p].get("meanEfficiencyPct") for p in plant_stats}
    valid_effs = [v for v in effs.values() if v is not None]
    eff_spread = round(max(valid_effs) - min(valid_effs), 2) if len(valid_effs) >= 2 else None
    effs_str = ", ".join(f"{p}: {v}%" for p, v in effs.items() if v is not None) or "N/A"
    hypotheses.append({
        "id": "conversion-efficiency",
        "hypothesis": "Lower DC-to-AC inverter conversion efficiency causes the underperformance.",
        "status": "Contradicted" if (eff_spread is not None and eff_spread <= 3.0) else "Unresolved",
        "evidence": f"Mean daytime DC-to-AC conversion efficiencies: {effs_str} (spread: {eff_spread if eff_spread is not None else 'N/A'}%).",
        "caveat": "Deficit is already present on the DC side (pv1Power = pv1Volt x pv1Current).",
    })

    return hypotheses


def _compute_hourly_profile(
    daytime_rows: list[dict[str, Any]],
    plant_names: list[str],
) -> list[dict[str, Any]]:
    """Average DC power, AC output, string V/A, and grid V by solar hour (06..18 IST)."""
    buckets: dict[int, dict[str, list[tuple[float, float, float, float]]]] = {}
    for row in daytime_rows:
        hr = int(row["shortTime"][6:8])
        if not (6 <= hr <= 18):
            continue
        hr_map = buckets.setdefault(hr, {})
        for p in plant_names:
            pd = row["plants"].get(p, {})
            total_dc = pd.get("pvPower")
            dc = total_dc if total_dc is not None else pd.get("pv1Power")
            ac = pd.get("generationPower")
            v = pd.get("pv1Volt")
            c = pd.get("pv1Current")
            if dc is None and ac is None:
                continue
            hr_map.setdefault(p, []).append((
                dc if dc is not None else 0.0,
                ac if ac is not None else 0.0,
                v if v is not None else 0.0,
                c if c is not None else 0.0,
            ))

    result = []
    for hr in range(6, 19):
        hr_map = buckets.get(hr)
        if not hr_map:
            continue
        entry: dict[str, Any] = {"hour": hr, "label": f"{hr:02d}:00", "plants": {}}
        for p in plant_names:
            pts = hr_map.get(p)
            if not pts:
                continue
            n = len(pts)
            entry["plants"][p] = {
                "n": n,
                "dcKw": round(sum(x[0] for x in pts) / n, 3),
                "acKw": round(sum(x[1] for x in pts) / n, 3),
                "pvVolt": round(sum(x[2] for x in pts) / n, 1),
                "pvCurrent": round(sum(x[3] for x in pts) / n, 2),
            }
        if entry["plants"]:
            result.append(entry)
    return result


def _diagnose_root_causes(
    plant_names: list[str],
    plant_stats: dict[str, dict[str, Any]],
    period_summary: dict[str, dict[str, Any]],
    daytime_rows: list[dict[str, Any]],
    reference_plant: str,
    volt_threshold: float,
    comparison_plants: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build per-plant pattern & hypothesis summary using strictly matched AC energy for gaps."""
    ref_s = plant_stats.get(reference_plant, {})
    ref_eff = ref_s.get("meanEfficiencyPct")
    # A gap is only meaningful per kWp: raw kWh would call a smaller plant "weaker".
    ref_cap = ref_s.get("dcCapacityKwp") or 0
    use_ac_spec = ref_cap > 0 and ref_s.get("matchedAcSpecificYield") is not None
    use_ac_kwh = False
    ref_spec = (ref_s.get("matchedAcSpecificYield") or 0) if use_ac_spec else 0
    yield_unit = "specific yield"
    ref_voc = None

    # Compute max idle voltage (requiring non-missing low current 0 <= I <= 0.1A while V > 100V), peak-PV1 state, and grouped interruption episodes
    extra: dict[str, dict[str, Any]] = {}
    for p in plant_names:
        vocs = []
        best_peak = None
        sunlit_zero = 0
        high_grid = 0
        grid_drop = 0
        episodes: list[dict[str, Any]] = []
        active_ep: dict[str, Any] | None = None
        for r in daytime_rows:
            pd = r["plants"].get(p, {})
            pv_v = pd.get("pv1Volt")
            pv_i = pd.get("pv1Current")
            pv_p = pd.get("pv1Power")
            ac_p = pd.get("generationPower")
            rv = pd.get("RVolt")
            ts_ms = r["ts"]
            hhmm = int(r["shortTime"][6:8]) * 60 + int(r["shortTime"][9:11])
            ref_ac = r["plants"].get(reference_plant, {}).get("generationPower") or 0.0
            in_core_solar = (450 <= hhmm <= 1020) or ref_ac >= 0.20
            if pv_v is not None and pv_v > 100 and pv_i is not None and 0.0 <= pv_i <= 0.1:
                vocs.append(pv_v)
            if pv_p is not None and (best_peak is None or pv_p > best_peak[0]):
                best_peak = (pv_p, pv_v, pv_i, r["shortTime"])
            is_sunlit_zero = in_core_solar and ac_p is not None and ac_p <= 0.02 and pv_v is not None and pv_v >= 120
            if is_sunlit_zero:
                sunlit_zero += 1
                if active_ep is not None and ts_ms - active_ep["endTs"] <= BUCKET_MS * 2:
                    active_ep["endTs"] = ts_ms
                    active_ep["end"] = r["shortTime"]
                    active_ep["intervals"] += 1
                else:
                    if active_ep is not None:
                        active_ep["minutes"] = max(5, round((active_ep["endTs"] - active_ep["startTs"]) / 60_000) + 5)
                        episodes.append(active_ep)
                    active_ep = {
                        "start": r["shortTime"],
                        "end": r["shortTime"],
                        "startTs": ts_ms,
                        "endTs": ts_ms,
                        "intervals": 1,
                        "minutes": 5,
                    }
            elif active_ep is not None:
                active_ep["minutes"] = max(5, round((active_ep["endTs"] - active_ep["startTs"]) / 60_000) + 5)
                episodes.append(active_ep)
                active_ep = None
            if rv is not None and rv >= volt_threshold:
                high_grid += 1
            if rv is not None and rv < 50:
                grid_drop += 1
        if active_ep is not None:
            active_ep["minutes"] = max(5, round((active_ep["endTs"] - active_ep["startTs"]) / 60_000) + 5)
            episodes.append(active_ep)
        primary_ep = max(episodes, key=lambda ep: (ep["minutes"], ep["endTs"]), default=None)
        extra[p] = {
            "vocMax": round(max(vocs), 1) if vocs else None,
            "vmpAtPeak": round(best_peak[1], 1) if best_peak and best_peak[1] is not None else None,
            "impAtPeak": round(best_peak[2], 1) if best_peak and best_peak[2] is not None else None,
            "peakTime": best_peak[3] if best_peak else None,
            "peakPvKw": round(best_peak[0], 2) if best_peak and best_peak[0] is not None else None,
            "sunlitZeroCount": sunlit_zero,
            "interruptionCount": len(episodes),
            "interruptionMinutes": sum(ep["minutes"] for ep in episodes),
            "interruptionEpisodes": episodes[-15:],
            "primaryInterruptionTs": primary_ep["startTs"] if primary_ep else None,
            "primaryInterruptionTime": primary_ep["start"] if primary_ep else None,
            "highGridCount": high_grid,
            "gridZeroCount": grid_drop,
        }
    ref_voc = extra.get(reference_plant, {}).get("vocMax")

    causes: dict[str, dict[str, Any]] = {}
    for p in plant_names:
        ps = plant_stats[p]
        ex = extra[p]
        cmp_p = (comparison_plants or {}).get(p, {})
        per = period_summary.get(p, {})
        am_ratio = per.get("morning", {}).get("meanRatioVsRef")
        mid_ratio = per.get("midday", {}).get("meanRatioVsRef")
        pm_ratio = per.get("afternoon", {}).get("meanRatioVsRef")
        cov_pct = cmp_p.get("coveragePct")
        period_cov = cmp_p.get("periodCoverage") or {}
        if use_ac_spec and (ps.get("dcCapacityKwp") or 0) > 0 and ps.get("matchedAcSpecificYield") is not None:
            spec = ps.get("matchedAcSpecificYield")
        else:
            spec = None
        gap_pct = round(((spec - ref_spec) / ref_spec) * 100, 1) if (spec is not None and ref_spec > 0) else None

        eff = ps.get("meanEfficiencyPct")
        if eff is None:
            inverter_status = "unknown"
        elif eff >= 92.0 or (ref_eff is not None and abs(eff - ref_eff) <= 2.5):
            inverter_status = "healthy"
        else:
            inverter_status = "low_eff"
        inverter_healthy = inverter_status == "healthy"

        reasons: list[str] = []
        actions: list[str] = []
        category = "healthy"
        headline = "Nothing unusual in its readings"
        observed_label = "Follows the reference plant"
        possible_cause_label = "No repeating shortfall"
        gap_timing = "none"

        if p == reference_plant:
            category = "leader"
            headline = "The plant the others are compared against"
            observed_label = "This is the comparison baseline"
            possible_cause_label = "Comparison baseline"
            eff_note = f"with {eff}% qualifying conversion efficiency." if eff is not None else "(conversion efficiency not verified in this window)."
            reasons.append(f"Mean PV1 current {ps.get('meanPvCurrent')} A {eff_note}")
            if ex["highGridCount"] > 5:
                reasons.append(f"Grid RVolt reached {ps.get('maxGridVolt')} V ({ex['highGridCount']} samples ≥ {int(volt_threshold)} V).")
                actions.append("Monitor midday grid voltage peaks (10:00 AM–2:00 PM IST) against fault logs near the warning voltage.")
        elif (ps.get("dcCapacityKwp") or 0) <= 0:
            category = "needs_details"
            headline = "Needs its panel size to compare fairly"
            observed_label = "Panel size not entered"
            possible_cause_label = "A fair comparison divides by plant size"
            actions.append("Enter the panel count and watts, location, tilt and direction in plant settings.")
        elif gap_pct is None:
            category = "insufficient_data"
            headline = "Not enough readings at the same time to compare"
            observed_label = f"Telemetry coverage {cov_pct if cov_pct is not None else 0}% (insufficient matched AC)"
            possible_cause_label = "Check that the inverter keeps reporting to FoxCloud"
            actions.append("Widen the date range or check FoxESS portal to recover missing daytime AC intervals.")
        elif gap_pct >= -4.0:
            category = "healthy"
            headline = "Follows the reference plant closely"
            observed_label = "Same output per kWp as the reference"
            possible_cause_label = "Within the normal few-percent difference"
            shape = [r for r in (am_ratio, pm_ratio) if r is not None]
            if len(shape) == 2 and (max(shape) >= 1.3 or min(shape) <= 0.7):
                # Same (or better) total does not mean the same day: a different roof direction or a different sky shifts the hours.
                headline = "Matches or beats the reference in total, but its day has a different shape"
                observed_label = f"Morning {round(am_ratio * 100)}% and afternoon {round(pm_ratio * 100)}% of the reference"
                possible_cause_label = "A different roof direction, or different weather if the plant is far away"
            eff_note = f"with {eff}% qualifying conversion efficiency." if eff is not None else "(conversion efficiency not verified)."
            reasons.append(f"Mean PV1 current {ps.get('meanPvCurrent')} A {eff_note}")
        elif inverter_status == "low_eff":
            category = "inverter"
            headline = "Inverter converts less of the panel power"
            observed_label = f"Conversion efficiency dropped to {eff}%"
            possible_cause_label = "Possibly the inverter running hot, or loss in the AC wiring"
            gap_timing = "daytime"
            reasons.append(f"Qualifying DC→AC conversion averaged {eff}% (vs {ref_eff}% on {reference_plant}).")
            actions.append("Check inverter cooling/airflow, AC breaker termination resistance, and FoxESS fault logs.")
        else:
            parsed_spec = resolve_site_profile(ps.get("siteMeta"), ps.get("arraySpec"))
            spec_orient = parsed_spec.get("orientation")
            if am_ratio is not None and pm_ratio is not None and am_ratio < 0.72 and pm_ratio - am_ratio >= 0.18:
                category = "morning_shade"
                headline = "Weaker than the reference most mornings"
                observed_label = "Output is lower between 6 and 10 in the morning"
                gap_timing = "morning"
                if spec_orient and "West" in spec_orient:
                    possible_cause_label = f"Configured {spec_orient} facing + possible morning shade"
                    actions.append(f"Confirmed alignment with {spec_orient} facing in Site setup (6:00–10:00 AM IST angle loss); also check East obstructions.")
                elif spec_orient == "South":
                    possible_cause_label = "Physical East-side shade (panels face South)"
                    actions.append("Panels face South — East-West tilt ruled out; inspect physical shade 6:00–10:00 AM IST.")
                else:
                    possible_cause_label = "Possible morning shade or West-facing array tilt"
                    actions.append("Check East-side obstructions (trees, parapets) 6:00–10:00 AM IST and verify facing/tilt in Settings.")
                am_cov = period_cov.get("morning")
                cov_note = f" (morning coverage {am_cov}%)" if am_cov is not None and am_cov < 80 else ""
                reasons.append(
                    f"PV1 output is {round(am_ratio * 100)}% of {reference_plant} during 6:00–10:00 AM IST ({per.get('morning', {}).get('meanCurrent')} A avg){cov_note} before rising to {round(pm_ratio * 100)}% in the afternoon."
                )
            elif pm_ratio is not None and am_ratio is not None and pm_ratio < 0.75 and am_ratio - pm_ratio >= 0.15:
                category = "afternoon_shade"
                headline = "Weaker than the reference most afternoons"
                observed_label = "Output is lower between 1:30 and 6:30 in the afternoon"
                if spec_orient and "East" in spec_orient:
                    possible_cause_label = f"Configured {spec_orient} facing + possible afternoon shade"
                    actions.append(f"Confirmed alignment with {spec_orient} facing in Site setup (1:30–6:30 PM IST angle drop); verify fault logs.")
                elif spec_orient == "South":
                    possible_cause_label = "Physical West-side shade (panels face South)"
                    actions.append("Panels face South — East-West tilt ruled out; check West shade after 1:30 PM IST & fault logs.")
                else:
                    possible_cause_label = "Possible afternoon shade (verify fault logs separately)"
                    actions.append("Check for West-side shade after 1:30 PM IST (1:30–6:30 PM window) and verify afternoon fault logs.")
                gap_timing = "afternoon"
                pm_cov = period_cov.get("afternoon")
                cov_note = f" (afternoon coverage {pm_cov}%)" if pm_cov is not None and pm_cov < 80 else ""
                reasons.append(
                    f"PV1 matches {reference_plant} in morning ({round(am_ratio * 100)}%) and drops to {round(pm_ratio * 100)}% during 1:30–6:30 PM IST{cov_note}."
                )
            else:
                category = "dc_derate"
                headline = "Lower panel current through the day"
                observed_label = "Panel current is lower between 10 and 1:30"
                possible_cause_label = "Possible dust, midday shade, a different sky at its location, or a different array"
                gap_timing = "daytime"
                eff_note = f"while conversion efficiency averaged {eff}%." if eff is not None else "while conversion efficiency could not be verified."
                reasons.append(
                    f"Mean PV1 string current is lower ({ps.get('meanPvCurrent')} A vs {ref_s.get('meanPvCurrent')} A) {eff_note}"
                )
                actions.append("Inspect glass for dust/soiling, check midday shade (10:00 AM–1:30 PM IST), and verify panel/string specs.")

            # Timing gaps only mean shade if the arrays face the same way; say so instead of guessing.
            ref_profile = resolve_site_profile(ref_s.get("siteMeta"), ref_s.get("arraySpec"))
            facing, ref_facing = parsed_spec.get("facingDeg"), ref_profile.get("facingDeg")
            if category in {"morning_shade", "afternoon_shade", "dc_derate"}:
                if facing is not None and ref_facing is not None:
                    turn = abs((facing - ref_facing + 180.0) % 360.0 - 180.0)
                    if turn >= 60.0:
                        possible_cause_label = f"Different array direction ({int(round(facing))}° vs {int(round(ref_facing))}° on {reference_plant}); not necessarily shade"
                        reasons.append(
                            f"Arrays face {int(round(turn))}° apart, so morning/afternoon differences are expected from direction alone and are not evidence of shading or soiling."
                        )
                        actions.insert(0, "Compare against a plant with the same facing, or use the weather-normalised PR in Panel cleaning, before acting on this gap.")
                else:
                    unset = [name for name, value in ((p, facing), (reference_plant, ref_facing)) if value is None]
                    reasons.append(
                        f"Array direction is not set for {' and '.join(unset)}, so timing differences cannot be separated from facing; set it in Plants."
                    )

            if parsed_spec.get("specCapacityKwp") and ps.get("dcCapacityKwp") and abs(parsed_spec["specCapacityKwp"] - ps["dcCapacityKwp"]) >= 0.15:
                reasons.append(
                    f"Array spec implies {parsed_spec['specCapacityKwp']} kWp ({parsed_spec['panelCount']}×{int(parsed_spec['panelWatts'])}W) vs {ps['dcCapacityKwp']} kWp rated."
                )
            if parsed_spec.get("mappedInputs") and set(parsed_spec["mappedInputs"]) != set(ps.get("activeStrings") or []):
                reasons.append(
                    f"Array spec lists {', '.join(parsed_spec['mappedInputs'])} while telemetry detected {', '.join(ps.get('activeStrings') or ['PV1'])}."
                )

            if ref_voc and ex["vocMax"] and ex["vocMax"] - ref_voc >= 20:
                reasons.append(
                    f"Higher max idle PV1 voltage ({ex['vocMax']} V @ ≤0.1 A vs {ref_voc} V) with lower current at peak PV1 ({ex['impAtPeak']} A vs {extra[reference_plant]['impAtPeak']} A) may indicate a different panel/string configuration."
                )
            if ex["interruptionCount"] >= 1 or ex["gridZeroCount"] >= 2:
                reasons.append(
                    f"Telemetry disturbance: {ex['interruptionCount']} sunlit zero-AC interruption(s) (~{ex['interruptionMinutes']} min total, {ex['gridZeroCount']} samples with RVolt < 50 V); check FoxESS fault logs to confirm any trips."
                )
                if ex["interruptionCount"] >= 1:
                    actions.append(f"Inspect the {ex['primaryInterruptionTime']} interruption and cross-check FoxESS fault logs.")
                else:
                    actions.append("Check FoxESS fault logs for brief grid dropouts (RVolt under 50 V) in this window.")

        peak_pv = ex.get("peakPvKw")
        cap_kwp = ps.get("dcCapacityKwp") or 0
        if peak_pv and cap_kwp > 0 and len(daytime_rows) >= 100:
            if peak_pv > cap_kwp * 1.15:
                reasons.append(
                    f"Its DC input peaked at {peak_pv} kW, above the {cap_kwp} kWp entered, so the entered size is probably too small; check the panel count and watts."
                )
            elif peak_pv < cap_kwp * 0.5:
                reasons.append(
                    f"Its DC input never passed {peak_pv} kW in this window against {cap_kwp} kWp entered, so the entered size may be too large (or panels are partly shaded/disconnected); check the panel count and watts."
                )
        capacity_verified = bool(ps.get("dcCapacityKwp")) and ps.get("dcCapacitySource") != "foxcloud"
        if use_ac_spec and p != reference_plant and (not capacity_verified or ref_s.get("dcCapacitySource") == "foxcloud"):
            unverified = [name for name in (p, reference_plant) if plant_stats.get(name, {}).get("dcCapacitySource") == "foxcloud"]
            reasons.append(
                f"Specific yield uses FoxCloud's recorded size ({ps.get('dcCapacityKwp')} kWp) for {' and '.join(unverified)}, which may not match the real panels; "
                "set the DC size in Plants before trusting the % gap."
            )

        if cov_pct is not None and cov_pct < 75.0 and p != reference_plant:
            reasons.append(f"Data coverage is {cov_pct}% in this window — inspect missing-reading timestamps before assuming shade/derate.")

        if p == reference_plant:
            summary_sentence = "Reference baseline for this matched AC comparison."
        elif gap_pct is None:
            summary_sentence = f"Insufficient matched AC data to compare against {reference_plant} in this window."
        elif gap_pct < 0:
            timing_phrase = {
                "morning": "Largest gap 6:00–10:00 AM IST.",
                "afternoon": "Largest gap 1:30–6:30 PM IST.",
                "daytime": "Lower output across daytime hours.",
            }.get(gap_timing, "")
            summary_sentence = f"{abs(gap_pct):.1f}% less {yield_unit} than {reference_plant} in the matched AC comparison. {timing_phrase}".strip()
        elif gap_pct > 0:
            summary_sentence = f"{gap_pct:.1f}% higher {yield_unit} than {reference_plant} in the matched AC comparison."
        else:
            summary_sentence = f"Matches {reference_plant} {yield_unit} in the matched AC comparison."

        causes[p] = {
            "plant": p,
            "category": category,
            "headline": headline,
            "summarySentence": summary_sentence,
            "observedLabel": observed_label,
            "possibleCauseLabel": possible_cause_label,
            "gapTiming": gap_timing,
            "coveragePct": cov_pct,
            "periodCoverage": period_cov,
            "inverterHealthy": inverter_healthy,
            "inverterStatus": inverter_status,
            "efficiencyPct": eff,
            "gapPct": gap_pct,
            "capacityVerified": capacity_verified,
            "morningRatio": am_ratio,
            "middayRatio": mid_ratio,
            "afternoonRatio": pm_ratio,
            "vocMax": ex["vocMax"],
            "vmpAtPeak": ex["vmpAtPeak"],
            "impAtPeak": ex["impAtPeak"],
            "peakTime": ex["peakTime"],
            "sunlitZeroCount": ex["sunlitZeroCount"],
            "interruptionCount": ex["interruptionCount"],
            "interruptionMinutes": ex["interruptionMinutes"],
            "interruptionEpisodes": ex["interruptionEpisodes"],
            "primaryInterruptionTs": ex["primaryInterruptionTs"],
            "primaryInterruptionTime": ex["primaryInterruptionTime"],
            "highGridCount": ex["highGridCount"],
            "gridZeroCount": ex["gridZeroCount"],
            "reasons": reasons,
            "actions": actions or ["No recurring deficit detected in telemetry; verify against FoxESS fault logs."],
        }
    return causes


def build_aligned_timeline(
    plant_histories: dict[str, list[dict[str, Any]]],
    plant_meta: dict[str, dict[str, Any]],
    begin_dt: datetime,
    end_dt: datetime,
) -> list[dict[str, Any]]:
    """Build a continuous 5-minute timeline from begin_dt to end_dt without compressing overnight gaps."""
    bucket_map: dict[int, dict[str, Any]] = {}

    for plant_name, datas in plant_histories.items():
        for series in datas:
            var_name = series.get("variable")
            if not var_name:
                continue
            for pt in series.get("data", []):
                dt = parse_foxess_time(pt.get("time", ""))
                if dt is None or dt < begin_dt or dt > end_dt:
                    continue
                b_dt = bucket_5min(dt)
                ts_ms = int(b_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
                if ts_ms not in bucket_map:
                    bucket_map[ts_ms] = {
                        "ts": ts_ms,
                        "isoTime": b_dt.strftime("%Y-%m-%d %H:%M"),
                        "shortTime": b_dt.strftime("%m-%d %H:%M"),
                        "period": _classify_period(b_dt),
                        "plants": {},
                    }
                if plant_name not in bucket_map[ts_ms]["plants"]:
                    bucket_map[ts_ms]["plants"][plant_name] = {}
                val = pt.get("value")
                bucket_map[ts_ms]["plants"][plant_name][var_name] = (
                    float(val) if isinstance(val, (int, float)) and math.isfinite(val) else None
                )

    # Also ensure continuous 5-minute grid markers exist overnight at 1-hour steps so Recharts time axis never compresses
    cursor = bucket_5min(begin_dt)
    end_b = bucket_5min(end_dt)
    while cursor <= end_b:
        ts_ms = int(cursor.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        if ts_ms not in bucket_map:
            bucket_map[ts_ms] = {
                "ts": ts_ms,
                "isoTime": cursor.strftime("%Y-%m-%d %H:%M"),
                "shortTime": cursor.strftime("%m-%d %H:%M"),
                "period": _classify_period(cursor),
                "plants": {},
            }
        cursor += timedelta(minutes=5)

    timeline = [bucket_map[k] for k in sorted(bucket_map.keys())]

    # Determine per-plant PV input source and derive totalPvPower only from pvPower or strictly PV1-only inverters
    multi_string_plants: set[str] = set()
    pv_power_plants: set[str] = set()
    for row in timeline:
        for plant_name, pdata in row["plants"].items():
            if pdata.get("pvPower") is not None:
                pv_power_plants.add(plant_name)
            if plant_name not in multi_string_plants:
                for idx in range(2, 25):
                    if any((pdata.get(f"pv{idx}{sfx}") or 0) > 0.05 for sfx in ("Power", "Current", "Volt")):
                        multi_string_plants.add(plant_name)
                        break

    for plant_name, meta in plant_meta.items():
        if plant_name in pv_power_plants:
            meta["pvSource"] = "pvPower"
        elif plant_name not in multi_string_plants:
            meta["pvSource"] = "pv1Only"
        else:
            meta["pvSource"] = "pv1Partial"

    for row in timeline:
        for plant_name, pdata in row["plants"].items():
            pv1p = pdata.get("pv1Power")
            dc = pdata.get("pvPower")
            src = plant_meta[plant_name]["pvSource"]
            total_pv = dc if dc is not None else (pv1p if src == "pv1Only" else None)
            pdata["totalPvPower"] = total_pv
            genp = pdata.get("generationPower")
            dc_kwp = plant_meta[plant_name]["dcCapacityKwp"]
            pdata["normalizedPower"] = round(total_pv / dc_kwp, 4) if total_pv is not None and dc_kwp and dc_kwp > 0 else None
            if plant_meta[plant_name].get("batteryFree") and dc is not None and dc >= 0.2 and genp is not None and 0 <= genp <= dc:
                pdata["efficiencyPct"] = round(genp / dc * 100, 2)
            else:
                pdata["efficiencyPct"] = None

    return timeline


def _classify_period(dt: datetime) -> str:
    hhmm = dt.hour * 60 + dt.minute
    if 360 <= hhmm < 600:
        return "morning"
    if 600 <= hhmm < 870:
        return "midday"
    if 870 <= hhmm <= 1110:
        return "afternoon"
    return "night"


def _matched_energy_summary(
    timeline: list[dict[str, Any]], plant_meta: dict[str, dict[str, Any]], reference: str, metric: str,
) -> dict[str, Any]:
    """Integrate only adjacent, jointly observed daytime intervals with per-plant & per-period coverage."""
    names = list(plant_meta)
    daylight = [row for row in timeline if row["period"] != "night"]
    possible_intervals = 0
    matched_intervals = 0
    matched_by_hour: dict[str, int] = {}
    energy = dict.fromkeys(names, 0.0)
    coverage = dict.fromkeys(names, 0)
    period_totals = {"morning": 0, "midday": 0, "afternoon": 0}
    period_hits: dict[str, dict[str, int]] = {p: {"morning": 0, "midday": 0, "afternoon": 0} for p in names}
    daily: dict[str, dict[str, Any]] = {}
    previous = None

    for row in daylight:
        date = row["isoTime"][:10]
        per = row["period"]
        if per in period_totals:
            period_totals[per] += 1
        day = daily.setdefault(
            date,
            {
                "daytimeBuckets": 0,
                "possibleIntervals": 0,
                "matchedIntervals": 0,
                "samples": dict.fromkeys(names, 0),
                "energyKwh": dict.fromkeys(names, 0.0),
            },
        )
        day["daytimeBuckets"] += 1
        current = {p: row["plants"].get(p, {}).get(metric) for p in names}
        for p, power in current.items():
            if power is not None:
                coverage[p] += 1
                day["samples"][p] += 1
                if per in period_hits[p]:
                    period_hits[p][per] += 1
        if previous is not None and row["ts"] - previous["ts"] == BUCKET_MS:
            possible_intervals += 1
            day["possibleIntervals"] += 1
            prior = {p: previous["plants"].get(p, {}).get(metric) for p in names}
            if names and all(current[p] is not None and prior[p] is not None for p in names):
                matched_intervals += 1
                day["matchedIntervals"] += 1
                hr_key = f"{row['isoTime'][:13]}:00"
                matched_by_hour[hr_key] = matched_by_hour.get(hr_key, 0) + 1
                for p in names:
                    step_kwh = (prior[p] + current[p]) * (5 / 120)
                    energy[p] += step_kwh
                    day["energyKwh"][p] += step_kwh
        previous = row

    baseline = energy.get(reference, 0)
    ref_cap_kwp = (plant_meta.get(reference) or {}).get("dcCapacityKwp")
    total_daylight = len(daylight)
    rows = {}
    for p in names:
        cap = plant_meta[p]["dcCapacityKwp"]
        cov_pct = round((coverage[p] / total_daylight) * 100, 1) if total_daylight else 0.0
        rows[p] = {
            "samples": coverage[p],
            "missingSamples": max(0, total_daylight - coverage[p]),
            "coveragePct": cov_pct,
            "periodCoverage": {
                per: round((period_hits[p][per] / period_totals[per]) * 100, 1) if period_totals[per] else None
                for per in ("morning", "midday", "afternoon")
            },
            "energyKwh": round(energy[p], 3) if matched_intervals else None,
            "specificYield": round(energy[p] / cap, 3) if matched_intervals and cap and cap > 0 else None,
            "deltaPct": round(100 * ((energy[p] / cap) / (baseline / ref_cap_kwp) - 1), 1) if baseline > 0 and cap and cap > 0 and ref_cap_kwp and ref_cap_kwp > 0 else None,
        }
    return {
        "daytimeBuckets": total_daylight,
        "possibleIntervals": possible_intervals,
        "matchedIntervals": matched_intervals,
        "minimumIntervalsPerUsableDay": 6,
        "usableDays": sum(1 for d in daily.values() if d["matchedIntervals"] >= 6),
        "totalDays": len(daily),
        "plants": rows,
        "matchedByHour": matched_by_hour,
        "byDate": {
            date: {
                **day,
                "energyKwh": {
                    p: round(value, 3) if day["matchedIntervals"] else None
                    for p, value in day["energyKwh"].items()
                },
            }
            for date, day in daily.items()
        },
    }


def compute_diagnostics(
    plant_histories: dict[str, list[dict[str, Any]]],
    plant_meta: dict[str, dict[str, Any]],
    reference_plant: str,
    begin_dt: datetime,
    end_dt: datetime,
    volt_threshold: float = 245.0,
    bin_width: float = 0.5,
    weather_data: dict[str, Any] | None = None,
    plant_weather_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run full waveform, correlation, MPPT, event, batch, and finding analysis."""
    plant_names = list(plant_meta.keys())
    if reference_plant not in plant_meta and plant_names:
        reference_plant = plant_names[0]
    scales = _size_scales(plant_meta, reference_plant)

    timeline = build_aligned_timeline(plant_histories, plant_meta, begin_dt, end_dt)

    # Daytime rows where at least one plant has valid pv1Power
    daytime_rows = [
        r
        for r in timeline
        if r["period"] != "night" and any(r["plants"].get(p, {}).get("pv1Power") is not None for p in plant_names)
    ]
    total_daytime = len(daytime_rows)

    # 1. Waveform, relative ratios, regression & period analysis
    waveform_series: list[dict[str, Any]] = []
    regression_summary: dict[str, Any] = {}
    period_summary: dict[str, dict[str, Any]] = {}

    for row in timeline:
        ref_p = row["plants"].get(reference_plant, {}).get("pv1Power")
        entry: dict[str, Any] = {
            "ts": row["ts"],
            "isoTime": row["isoTime"],
            "shortTime": row["shortTime"],
            "period": row["period"],
        }
        for p in plant_names:
            pd = row["plants"].get(p, {})
            pv1p = pd.get("pv1Power")
            entry[f"{p}__pv1Power"] = pv1p
            entry[f"{p}__pv1Volt"] = pd.get("pv1Volt")
            entry[f"{p}__pv1Current"] = pd.get("pv1Current")
            entry[f"{p}__generationPower"] = pd.get("generationPower")
            entry[f"{p}__pvPower"] = pd.get("pvPower")
            entry[f"{p}__runningState"] = pd.get("runningState")
            for field in EVIDENCE_VARIABLES.keys() & pd.keys():
                entry[f"{p}__{field}"] = pd[field]
            entry[f"{p}__RVolt"] = pd.get("RVolt")
            entry[f"{p}__RCurrent"] = pd.get("RCurrent")
            entry[f"{p}__RFreq"] = pd.get("RFreq")
            entry[f"{p}__invTemp"] = pd.get("invTemperation")
            entry[f"{p}__boostTemp"] = pd.get("boostTemperation")
            entry[f"{p}__ambientTemp"] = pd.get("ambientTemperation")
            entry[f"{p}__efficiencyPct"] = pd.get("efficiencyPct")
            entry[f"{p}__normalizedPower"] = pd.get("normalizedPower")
            if pv1p is not None and ref_p is not None and ref_p >= 0.30:
                entry[f"{p}__relRatio"] = round(scales.get(p, 1.0) * pv1p / ref_p, 4)
            else:
                entry[f"{p}__relRatio"] = None
        waveform_series.append(entry)

    for p in plant_names:
        xs_ref: list[float] = []
        ys_plant: list[float] = []
        for row in daytime_rows:
            rp = row["plants"].get(reference_plant, {}).get("pv1Power")
            pp = row["plants"].get(p, {}).get("pv1Power")
            if rp is not None and pp is not None and rp >= 0.10:
                xs_ref.append(rp)
                ys_plant.append(pp)
        reg = linear_regression(xs_ref, ys_plant)
        regression_summary[p] = reg

        # Period breakdown
        p_periods: dict[str, Any] = {}
        for bucket_name, cond in [
            ("morning", lambda r: r["period"] == "morning"),
            ("midday", lambda r: r["period"] == "midday"),
            ("afternoon", lambda r: r["period"] == "afternoon"),
            ("highPower", lambda r: (r["plants"].get(reference_plant, {}).get("pv1Power") or 0) >= 1.5),
            ("lowPower", lambda r: 0.10 <= (r["plants"].get(reference_plant, {}).get("pv1Power") or 0) < 1.5),
        ]:
            sub = [r for r in daytime_rows if cond(r)]
            p_vals = [r["plants"].get(p, {}).get("pv1Power") for r in sub if r["plants"].get(p, {}).get("pv1Power") is not None]
            v_vals = [r["plants"].get(p, {}).get("pv1Volt") for r in sub if r["plants"].get(p, {}).get("pv1Volt") is not None]
            i_vals = [r["plants"].get(p, {}).get("pv1Current") for r in sub if r["plants"].get(p, {}).get("pv1Current") is not None]
            ratios = [
                scales.get(p, 1.0) * r["plants"][p]["pv1Power"] / r["plants"][reference_plant]["pv1Power"]
                for r in sub
                if r["plants"].get(p, {}).get("pv1Power") is not None
                and (r["plants"].get(reference_plant, {}).get("pv1Power") or 0) >= 0.15
            ]
            p_periods[bucket_name] = {
                "n": len(p_vals),
                "meanPower": round(sum(p_vals) / len(p_vals), 3) if p_vals else None,
                "meanVolt": round(sum(v_vals) / len(v_vals), 1) if v_vals else None,
                "meanCurrent": round(sum(i_vals) / len(i_vals), 2) if i_vals else None,
                "meanRatioVsRef": round(sum(ratios) / len(ratios), 3) if ratios else None,
            }
        period_summary[p] = p_periods

    # 2. Rolling correlation (window = 12 samples ~ 1 hour, never bridging overnight/missing >20m gaps)
    rolling_corr: list[dict[str, Any]] = []
    window = 12
    for idx in range(window - 1, len(daytime_rows)):
        slice_rows = daytime_rows[idx - window + 1 : idx + 1]
        has_large_gap = any(
            (slice_rows[k]["ts"] - slice_rows[k - 1]["ts"]) != BUCKET_MS
            for k in range(1, len(slice_rows))
        )
        r_obj: dict[str, Any] = {
            "ts": daytime_rows[idx]["ts"],
            "shortTime": daytime_rows[idx]["shortTime"],
        }
        for p in plant_names:
            if has_large_gap:
                r_obj[p] = None
                continue
            if p == reference_plant:
                r_obj[p] = 1.0
                continue
            pairs = [
                (
                    sr["plants"].get(reference_plant, {}).get("pv1Power"),
                    sr["plants"].get(p, {}).get("pv1Power"),
                )
                for sr in slice_rows
            ]
            valid = [(a, b) for a, b in pairs if a is not None and b is not None]
            r_obj[p] = pearson_corr([v[0] for v in valid], [v[1] for v in valid]) if len(valid) >= 6 else None
        rolling_corr.append(r_obj)

    rolling_by_time = {row["ts"]: row for row in rolling_corr}
    rolling_corr = [rolling_by_time.get(row["ts"], {"ts": row["ts"]}) for row in timeline]

    # 3. Correlation matrices (plant vs plant raw & first-diff + intra-plant pairs)
    plant_matrix_raw: dict[str, dict[str, Any]] = {p: {} for p in plant_names}
    plant_matrix_diff: dict[str, dict[str, Any]] = {p: {} for p in plant_names}

    for p1 in plant_names:
        for p2 in plant_names:
            s1 = [r["plants"].get(p1, {}).get("pv1Power") for r in daytime_rows]
            s2 = [r["plants"].get(p2, {}).get("pv1Power") for r in daytime_rows]
            plant_matrix_raw[p1][p2] = paired_correlation(s1, s2, total_daytime)

            d1: list[float | None] = []
            d2: list[float | None] = []
            for k in range(1, len(daytime_rows)):
                a0, a1 = s1[k - 1], s1[k]
                b0, b1 = s2[k - 1], s2[k]
                if (
                    daytime_rows[k]["ts"] - daytime_rows[k - 1]["ts"] == BUCKET_MS
                    and a0 is not None and a1 is not None and b0 is not None and b1 is not None
                ):
                    d1.append(a1 - a0)
                    d2.append(b1 - b0)
            plant_matrix_diff[p1][p2] = paired_correlation(d1, d2, max(total_daytime - 1, 1))

    intra_plant_pairs = [
        ("pv1Volt", "pv1Current", "DC Voltage vs DC Current (partly coupled via MPPT & P=VI)"),
        ("pv1Volt", "pv1Power", "DC Voltage vs DC Power (partly coupled via P=VI)"),
        ("RVolt", "pv1Power", "Grid Voltage vs DC Power"),
        ("invTemperation", "pv1Power", "Inverter Temp vs DC Power"),
        ("invTemperation", "efficiencyPct", "Inverter Temp vs Conversion Efficiency"),
    ]
    intra_correlations: dict[str, list[dict[str, Any]]] = {}
    for p in plant_names:
        p_corrs: list[dict[str, Any]] = []
        for v1, v2, desc in intra_plant_pairs:
            xs = [r["plants"].get(p, {}).get(v1) for r in daytime_rows]
            ys = [r["plants"].get(p, {}).get(v2) for r in daytime_rows]
            res = paired_correlation(xs, ys, total_daytime)
            p_corrs.append({"var1": v1, "var2": v2, "label": desc, **res})
        intra_correlations[p] = p_corrs

    # 4. MPPT Operating Points & Time/Energy-Weighted Regime Analysis
    mppt_points: list[dict[str, Any]] = []
    for p in plant_names:
        for r in daytime_rows:
            pd = r["plants"].get(p, {})
            v = pd.get("pv1Volt")
            i = pd.get("pv1Current")
            pw = pd.get("pv1Power")
            if v is not None and i is not None and pw is not None and pw >= 0.05:
                mppt_points.append({
                    "plant": p,
                    "time": r["shortTime"],
                    "pv1Volt": v,
                    "pv1Current": i,
                    "pv1Power": pw,
                    "RVolt": pd.get("RVolt"),
                    "invTemp": pd.get("invTemperation"),
                })

    mppt_regimes = _compute_weighted_regimes(daytime_rows, plant_names, volt_threshold)
    condition_bins = _compute_condition_bins(daytime_rows, plant_names, reference_plant, bin_width=bin_width, exclude_disturbed=False, scales=scales)
    condition_bins_fault_free = _compute_condition_bins(daytime_rows, plant_names, reference_plant, bin_width=bin_width, exclude_disturbed=True, scales=scales)
    condition_bins_am = _compute_condition_bins(daytime_rows, plant_names, reference_plant, bin_width=bin_width, period_filter="am_only", scales=scales)
    condition_bins_pm = _compute_condition_bins(daytime_rows, plant_names, reference_plant, bin_width=bin_width, period_filter="pm_only", scales=scales)
    plateau_analysis = _detect_plateau_and_nonlinearity(condition_bins, plant_names, reference_plant)

    # Per-date breakdown
    dates_present = sorted({r["isoTime"][:10] for r in daytime_rows})
    by_date: dict[str, dict[str, Any]] = {}
    for d_str in dates_present:
        d_rows = [r for r in daytime_rows if r["isoTime"][:10] == d_str]
        d_stats: dict[str, Any] = {}
        for p in plant_names:
            pv1p = [r["plants"].get(p, {}).get("pv1Power") for r in d_rows if r["plants"].get(p, {}).get("pv1Power") is not None]
            ratios = [
                scales.get(p, 1.0) * r["plants"][p]["pv1Power"] / r["plants"][reference_plant]["pv1Power"]
                for r in d_rows
                if r["plants"].get(p, {}).get("pv1Power") is not None
                and (r["plants"].get(reference_plant, {}).get("pv1Power") or 0) >= 0.30
            ]
            d_stats[p] = {
                "samples": len(pv1p),
                "integratedKwh": round(sum(pv1p) * (5.0 / 60.0), 2) if pv1p else None,
                "meanRatioVsRef": round(sum(ratios) / len(ratios), 3) if ratios else None,
            }
        by_date[d_str] = d_stats

    voltage_drop_transitions = _compute_voltage_drop_transitions(daytime_rows, plant_names, reference_plant, plant_meta)
    period_separation = _compute_period_separation(daytime_rows, plant_names, reference_plant, scales=scales)
    firmware_comparison = _compute_firmware_serial_comparison(plant_meta)
    hourly_profile = _compute_hourly_profile(daytime_rows, plant_names)

    # 5. Anomaly & Event Detection (voltage jumps, grid overvoltage >= 250V, daytime zero drops)
    events: list[dict[str, Any]] = []
    for p in plant_names:
        for idx in range(1, len(daytime_rows) - 1):
            prev_pd = daytime_rows[idx - 1]["plants"].get(p, {})
            curr_pd = daytime_rows[idx]["plants"].get(p, {})
            next_pd = daytime_rows[idx + 1]["plants"].get(p, {})

            rv = curr_pd.get("RVolt")
            if rv is not None and rv >= 250.0:
                events.append({
                    "type": "grid_overvoltage",
                    "severity": "warning",
                    "plant": p,
                    "ts": daytime_rows[idx]["ts"],
                    "time": daytime_rows[idx]["isoTime"],
                    "summary": f"Grid RVolt reached {rv} V (>= 250 V threshold)",
                    "before": prev_pd,
                    "during": curr_pd,
                    "after": next_pd,
                })

            p_prev = prev_pd.get("pv1Power")
            p_curr = curr_pd.get("pv1Power")
            v_prev = prev_pd.get("pv1Volt")
            v_curr = curr_pd.get("pv1Volt")
            if (
                p_prev is not None
                and p_curr is not None
                and v_prev is not None
                and v_curr is not None
                and abs(v_curr - v_prev) >= 20.0
                and abs(p_curr - p_prev) >= 0.35
            ):
                direction = "jump_up" if p_curr > p_prev else "drop"
                events.append({
                    "type": f"mppt_transition_{direction}",
                    "severity": "info" if direction == "jump_up" else "warning",
                    "plant": p,
                    "ts": daytime_rows[idx]["ts"],
                    "time": daytime_rows[idx]["isoTime"],
                    "summary": f"Power {'jumped' if direction == 'jump_up' else 'dropped'} {p_prev} -> {p_curr} kW with DC volt shift {v_prev} -> {v_curr} V",
                    "before": prev_pd,
                    "during": curr_pd,
                    "after": next_pd,
                })

    # Keep up to 25 events per plant and sort newest first so no plant is starved
    per_plant_events: list[dict[str, Any]] = []
    for p in plant_names:
        p_evs = [ev for ev in events if ev["plant"] == p]
        per_plant_events.extend(p_evs[-25:])
    events = sorted(per_plant_events, key=lambda ev: ev["ts"], reverse=True)

    # 6. Batch & Plant Summary Metrics (matched daytime window)
    comparison = _matched_energy_summary(timeline, plant_meta, reference_plant, "generationPower")
    dc_comparison = _matched_energy_summary(timeline, plant_meta, reference_plant, "totalPvPower")
    plant_stats: dict[str, dict[str, Any]] = {}
    for p in plant_names:
        total_p_vals = [r["plants"].get(p, {}).get("totalPvPower") for r in daytime_rows if r["plants"].get(p, {}).get("totalPvPower") is not None]
        pv1p_vals = [r["plants"].get(p, {}).get("pv1Power") for r in daytime_rows if r["plants"].get(p, {}).get("pv1Power") is not None]
        pv1v_vals = [r["plants"].get(p, {}).get("pv1Volt") for r in daytime_rows if r["plants"].get(p, {}).get("pv1Volt") is not None]
        pv1i_vals = [r["plants"].get(p, {}).get("pv1Current") for r in daytime_rows if r["plants"].get(p, {}).get("pv1Current") is not None]
        rv_vals = [r["plants"].get(p, {}).get("RVolt") for r in daytime_rows if r["plants"].get(p, {}).get("RVolt") is not None]
        temp_vals = [r["plants"].get(p, {}).get("invTemperation") for r in daytime_rows if r["plants"].get(p, {}).get("invTemperation") is not None]
        eff_vals = [r["plants"].get(p, {}).get("efficiencyPct") for r in daytime_rows if r["plants"].get(p, {}).get("efficiencyPct") is not None]

        active_strings = [
            f"PV{idx}"
            for idx in range(1, 25)
            if any(
                (v is not None and v > 0.05)
                for r in daytime_rows
                for k in (f"pv{idx}Power", f"pv{idx}Current", f"pv{idx}Volt")
                for v in (r["plants"].get(p, {}).get(k),)
            )
        ]
        if not active_strings and (pv1p_vals or pv1v_vals):
            active_strings = ["PV1"]

        plant_stats[p] = {
            **plant_meta[p],
            "samples": len(total_p_vals),
            "activeStrings": active_strings,
            "pvSource": plant_meta[p].get("pvSource", "pvPower"),
            "peakTotalPvPower": round(max(total_p_vals), 3) if total_p_vals else None,
            "peakPvPower": round(max(pv1p_vals), 3) if pv1p_vals else None,
            "meanPvPower": round(sum(pv1p_vals) / len(pv1p_vals), 3) if pv1p_vals else None,
            "meanPvVolt": round(sum(pv1v_vals) / len(pv1v_vals), 1) if pv1v_vals else None,
            "meanPvCurrent": round(sum(pv1i_vals) / len(pv1i_vals), 2) if pv1i_vals else None,
            "meanGridVolt": round(sum(rv_vals) / len(rv_vals), 1) if rv_vals else None,
            "maxGridVolt": round(max(rv_vals), 1) if rv_vals else None,
            "meanInvTemp": round(sum(temp_vals) / len(temp_vals), 1) if temp_vals else None,
            "meanEfficiencyPct": round(sum(eff_vals) / len(eff_vals), 2) if eff_vals else None,
            "matchedAcKwh": comparison["plants"][p]["energyKwh"],
            "matchedAcSpecificYield": comparison["plants"][p]["specificYield"],
            "coveragePct": comparison["plants"][p]["coveragePct"],
            "missingSamples": comparison["plants"][p]["missingSamples"],
            "integratedWindowKwh": dc_comparison["plants"][p]["energyKwh"],
            "windowSpecificYield": dc_comparison["plants"][p]["specificYield"],
            "eventCount": sum(1 for ev in events if ev["plant"] == p),
        }

    # 7. Deterministic Evidence-Based Findings (strict matched AC for energy comparison)
    findings: list[dict[str, Any]] = []
    ref_stats = plant_stats.get(reference_plant, {})
    all_have_cap = bool(plant_names) and all((plant_stats[p].get("dcCapacityKwp") or 0) > 0 for p in plant_names)
    for p in plant_names:
        if p == reference_plant:
            continue
        ps = plant_stats[p]
        reg = regression_summary.get(p, {})
        pair_sized = (ref_stats.get("dcCapacityKwp") or 0) > 0 and (ps.get("dcCapacityKwp") or 0) > 0
        if pair_sized and ref_stats.get("matchedAcSpecificYield") and ps.get("matchedAcSpecificYield") is not None:
            deficit_pct = ((ps["matchedAcSpecificYield"] - ref_stats["matchedAcSpecificYield"]) / ref_stats["matchedAcSpecificYield"]) * 100.0
            p_en, ref_en = ps["matchedAcKwh"], ref_stats["matchedAcKwh"]
            p_yld, ref_yld = ps["matchedAcSpecificYield"], ref_stats["matchedAcSpecificYield"]
        else:
            deficit_pct = None  # without both sizes a kWh gap would only measure plant size, so no finding is made

        if deficit_pct is not None and deficit_pct <= -10.0:
            findings.append({
                "id": f"deficit-{p}",
                "plant": p,
                "title": f"{p} generated {abs(deficit_pct):.1f}% less matched AC specific yield than {reference_plant}",
                "observed": f"Matched AC: {p_en} kWh ({p_yld if p_yld is not None else '—'} kWh/kWp) vs {reference_plant}: {ref_en} kWh ({ref_yld if ref_yld is not None else '—'} kWh/kWp).",
                "supportingMetrics": f"Mean PV1: {ps['meanPvVolt']} V / {ps['meanPvCurrent']} A vs {ref_stats['meanPvVolt']} V / {ref_stats['meanPvCurrent']} A; PV1 slope vs ref: {reg.get('slope')} (R^2={reg.get('r2')}); Qualifying Conv Eff: {ps['meanEfficiencyPct'] if ps['meanEfficiencyPct'] is not None else 'N/A'}%.",
                "evidenceStrength": "High" if (reg.get("r2") or 0) >= 0.85 else "Moderate",
                "possibleExplanations": [
                    "Lower PV1 current or time-of-day dip suggests shading, panel soiling, array tilt differences, or string/module count differences (verify on site).",
                    "Cross-check FoxESS fault log timestamps to separate utility trips from recurring solar loss."
                ],
                "furtherTest": "Record panel model, module count, orientation, and string mapping per site and verify string Voc/Isc with a clamp meter at midday.",
            })

        overvolt_events = [ev for ev in events if ev["plant"] == p and ev["type"] == "grid_overvoltage"]
        if overvolt_events:
            findings.append({
                "id": f"overvolt-{p}",
                "plant": p,
                "title": f"{p} recorded {len(overvolt_events)} grid voltage sample(s) >= 250 V",
                "observed": f"Max AC grid voltage (RVolt) reached {ps['maxGridVolt']} V (mean {ps['meanGridVolt']} V).",
                "supportingMetrics": f"First occurrence: {overvolt_events[0]['time']}.",
                "evidenceStrength": "High",
                "possibleExplanations": [
                    "Elevated grid voltage can trigger inverter Volt-Watt derating or overvoltage trip/reconnection delays."
                ],
                "furtherTest": "Compare inverter grid-trip thresholds and AC cable voltage rise between inverter and distribution board.",
            })

    hypotheses = _evaluate_hypotheses(
        plant_stats=plant_stats,
        reference_plant=reference_plant,
        regression=regression_summary,
        regimes=mppt_regimes,
        transitions=voltage_drop_transitions,
        period_sep=period_separation,
        firmware_cmp=firmware_comparison,
        events=events,
    )
    root_causes = _diagnose_root_causes(
        plant_names=plant_names,
        plant_stats=plant_stats,
        period_summary=period_summary,
        daytime_rows=daytime_rows,
        reference_plant=reference_plant,
        volt_threshold=volt_threshold,
        comparison_plants=comparison["plants"],
    )
    weather_corr = _correlate_weather(
        daytime_rows=daytime_rows,
        hourly_profile=hourly_profile,
        plant_names=plant_names,
        plant_stats=plant_stats,
        reference_plant=reference_plant,
        weather_data=weather_data,
        plant_weather_map=plant_weather_map,
        matched_by_hour=comparison.get("matchedByHour"),
    )

    return {
        "referencePlant": reference_plant,
        "voltThreshold": volt_threshold,
        "binWidth": bin_width,
        "window": {
            "begin": begin_dt.strftime("%Y-%m-%d %H:%M"),
            "end": end_dt.strftime("%Y-%m-%d %H:%M"),
            "beginMs": int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000),
            "endMs": int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000),
            "totalBuckets": len(timeline),
            "daytimeBuckets": total_daytime,
        },
        "plants": plant_stats,
        "devices": {
            name: {
                **{key: meta.get(key) for key in ("id", "deviceSN", "deviceCount", "batteryFree", "dcCapacityKwp", "arraySpec", "siteMeta", "pvSource", "historyUnavailable")},
                "parsedSpec": resolve_site_profile(meta.get("siteMeta"), meta.get("arraySpec")),
                "activeStrings": plant_stats[name]["activeStrings"],
            }
            for name, meta in plant_meta.items()
        },
        "comparison": comparison,
        "dcComparison": dc_comparison,
        "weather": weather_corr,
        "waveform": waveform_series,
        "regression": regression_summary,
        "periods": period_summary,
        "hourlyProfile": hourly_profile,
        "rootCauses": root_causes,
        "conditionBins": condition_bins,
        "conditionBinsFaultFree": condition_bins_fault_free,
        "conditionBinsAm": condition_bins_am,
        "conditionBinsPm": condition_bins_pm,
        "plateauAnalysis": plateau_analysis,
        "byDate": by_date,
        "rollingCorrelation": rolling_corr,
        "correlations": {
            "plantVsPlantRaw": plant_matrix_raw,
            "plantVsPlantFirstDiff": plant_matrix_diff,
            "intraPlant": intra_correlations,
        },
        "mppt": {
            "points": mppt_points,
            "regimes": mppt_regimes,
        },
        "transitions": voltage_drop_transitions,
        "periodSeparation": period_separation,
        "firmwareComparison": firmware_comparison,
        "events": events,
        "findings": findings,
        "hypotheses": hypotheses,
        "rawHistories": plant_histories,
    }


def export_timeline_csv(diagnostics: dict[str, Any]) -> str:
    """Serialize aligned multi-plant telemetry into a clean CSV string."""
    plant_names = list(diagnostics.get("plants", {}).keys())
    output = io.StringIO()
    writer = csv.writer(output)

    headers = ["timestamp_ms", "iso_time", "period"]
    metrics = [
        "pv1Power",
        "pv1Volt",
        "pv1Current",
        "generationPower",
        "RVolt",
        "RCurrent",
        "RFreq",
        "invTemp",
        "boostTemp",
        "ambientTemp",
        "efficiencyPct",
        "normalizedPower",
        "relRatio",
    ]
    for p in plant_names:
        for m in metrics:
            headers.append(f"{p}_{m}")
    writer.writerow(headers)

    for row in diagnostics.get("waveform", []):
        line = [row["ts"], row["isoTime"], row["period"]]
        for p in plant_names:
            for m in metrics:
                val = row.get(f"{p}__{m}")
                line.append("" if val is None else val)
        writer.writerow(line)

    return output.getvalue()


def _summarize_daily_open_meteo(
    wx_data: dict[str, Any] | None,
    today_str: str,
    now_ist: datetime,
) -> dict[str, dict[str, Any]]:
    """Aggregate Open-Meteo irradiance (kWh/m²) and daytime cloud % per YYYY-MM-DD (so-far on today)."""
    if not wx_data:
        return {}
    use_tilted = bool(wx_data.get("tiltedPlane"))
    now_hm = now_ist.strftime("%Y-%m-%d %H:%M")

    def _irrad_val(row: dict[str, Any]) -> float:
        v = row.get("gtiWm2") if use_tilted else row.get("ghiWm2")
        if v is None:
            v = row.get("ghiWm2")
        return max(0.0, float(v or 0.0))

    def _has_irrad(row: dict[str, Any]) -> bool:
        return (row.get("gtiWm2") if use_tilted else row.get("ghiWm2")) is not None or row.get("ghiWm2") is not None

    daily_hours: dict[str, list[dict[str, Any]]] = {}
    for h in wx_data.get("hours") or []:
        d = h.get("date")
        hr = h.get("hour", -1)
        if not d or not (5 <= hr <= 19):
            continue
        daily_hours.setdefault(d, []).append(h)

    today_m15 = [
        m
        for m in (wx_data.get("minutely15") or [])
        if m.get("isoTime", "").startswith(today_str)
        and m.get("isoTime", "") <= now_hm
        and 5 <= m.get("hour", -1) <= 19
    ]

    out: dict[str, dict[str, Any]] = {}
    for d, hrs in daily_hours.items():
        clouds: list[float] = []
        irrad_kwh_m2 = 0.0
        if d == today_str and today_m15:
            irrad_kwh_m2 = sum(_irrad_val(m) * 0.25 for m in today_m15) / 1000.0
            for h in hrs:
                if h.get("hour", 99) <= now_ist.hour and h.get("cloudPct") is not None:
                    clouds.append(float(h["cloudPct"]))
        else:
            for h in hrs:
                hr = h.get("hour", -1)
                weight = 1.0
                if d == today_str:
                    if hr > now_ist.hour:
                        continue
                    if hr == now_ist.hour:
                        weight = max(0.0, min(1.0, now_ist.minute / 60.0))
                irrad_kwh_m2 += _irrad_val(h) * weight / 1000.0
                if h.get("cloudPct") is not None and _irrad_val(h) >= 40:
                    clouds.append(float(h["cloudPct"]))
        covered = len({h["hour"] for h in hrs if _has_irrad(h)})
        fallback = len({h["hour"] for h in hrs if use_tilted and h.get("gtiWm2") is None and h.get("ghiWm2") is not None})
        out[d] = {
            # A past day is only trustworthy when every daytime hour (05:00-19:00) has irradiance.
            "complete": covered == 15,
            "fallbackHours": fallback,
            "irradKwhM2": round(irrad_kwh_m2, 3),
            "cloudPct": round(sum(clouds) / len(clouds)) if clouds else None,
            "tiltedPlane": use_tilted,
            "tiltedHours": len({h["hour"] for h in hrs if h.get("gtiWm2") is not None}),
        }
    return out


def compute_cleaning_analytics(
    daily_by_plant: dict[str, dict[str, float]],
    plant_capacities: dict[str, float | None],
    cleaning_logs: list[dict[str, Any]],
    *,
    reference_plant: str | None = None,
    today_date: str | None = None,
    max_days: int = 45,
    plant_weather_map: dict[str, dict[str, Any] | None] | None = None,
    now_ist: datetime | None = None,
    faults_by_plant_day: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    nearby_by_plant: dict[str, set[str]] | None = None,
    sky_by_plant: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    """Compute pre/post-wash yield changes and weather-normalized soiling drift across daily generation."""
    now_local = now_ist or datetime.now(SOLAR_TIMEZONE).replace(tzinfo=None)
    today_str = today_date or now_local.date().isoformat()
    today_d = datetime.strptime(today_str, "%Y-%m-%d").date()

    plant_names = list(daily_by_plant.keys())
    if reference_plant not in plant_names:
        reference_plant = plant_names[0] if plant_names else None

    daily_wx_by_plant: dict[str, dict[str, dict[str, Any]]] = {}
    for p in plant_names:
        wx = (plant_weather_map or {}).get(p)
        daily_wx_by_plant[p] = _summarize_daily_open_meteo(wx, today_str, now_local) if wx else {}
    weather_available = any(bool(m) for m in daily_wx_by_plant.values())

    all_dates = sorted({
        d
        for p_map in daily_by_plant.values()
        for d, kwh in p_map.items()
        if d <= today_str and kwh is not None and kwh > 0.05
    })
    if max_days > 0 and len(all_dates) > max_days:
        all_dates = all_dates[-max_days:]

    logs_by_plant: dict[str, list[dict[str, Any]]] = {p: [] for p in plant_names}
    for log in cleaning_logs:
        pname = log.get("plantName")
        if pname in logs_by_plant:
            logs_by_plant[pname].append(log)
    for pname in logs_by_plant:
        logs_by_plant[pname].sort(key=lambda item: (item["cleanedDate"], item.get("createdAt") or ""))

    series: list[dict[str, Any]] = []
    prior_ratios: dict[str, list[tuple[str, float]]] = {name: [] for name in plant_names}
    for d in all_dates:
        ref_kwh = daily_by_plant.get(reference_plant or "", {}).get(d)
        ref_cap = plant_capacities.get(reference_plant or "") if reference_plant else None
        ref_yield = (
            (ref_kwh / ref_cap)
            if (ref_kwh is not None and ref_cap and ref_cap > 0)
            else ref_kwh
        )  # per kWp when the reference has a capacity, else raw kWh
        day_plants: dict[str, dict[str, Any]] = {}
        day_clouds: list[float] = []
        is_partial_today = d == today_str and now_local.hour < 17
        for p in plant_names:
            kwh = daily_by_plant[p].get(d)
            cap = plant_capacities.get(p)
            spec = round(kwh / cap, 3) if (kwh is not None and cap and cap > 0) else None
            # Compare like with like: kWh/kWp only when both plants have a capacity, raw kWh when neither does.
            ref_specific = bool(ref_cap and ref_cap > 0)
            if ref_specific:
                p_yield = spec
            else:
                p_yield = kwh
            ratio_pct = None
            # Only compute fleet ratio when reference has meaningful solar day (or live today partial >= 0.25)
            min_ref = 0.25 if d == today_str else 1.2
            if p_yield is not None and kwh and kwh > 0.05 and ref_yield is not None and ref_yield >= min_ref:
                ratio_pct = round((p_yield / ref_yield) * 100.0, 1)

            wx_day = daily_wx_by_plant.get(p, {}).get(d)
            expected_kwh = None
            weather_pr_pct = None
            day_faults = ((faults_by_plant_day or {}).get(p) or {}).get(d) or []
            calibration = _anchored_baseline(prior_ratios[p], [(lg["cleanedDate"], lg.get("washTime") or "evening") for lg in logs_by_plant[p]], d)
            expected_pr, calibration_days = calibration or (EXPECTED_PR_FACTOR, 0)
            cloud_pct = wx_day.get("cloudPct") if wx_day else None
            if cloud_pct is not None:
                day_clouds.append(float(cloud_pct))
            # Avoid noisy morning partial PR spikes (< 17:00 IST or low irradiance day)
            if (
                not is_partial_today
                and wx_day
                and cap
                and cap > 0
                and wx_day["irradKwhM2"] >= 0.9
                and (d == today_str or wx_day.get("complete"))
            ):
                irrad = wx_day["irradKwhM2"]
                expected_kwh = round(cap * irrad * expected_pr, 2)
                if kwh is not None and kwh > 0.05 and (cap * irrad) > 0:
                    raw_pr = (kwh / (cap * irrad)) * 100.0
                    weather_pr_pct = round(min(115.0, raw_pr), 1)
                    if d < today_str and not day_faults and wx_day["tiltedPlane"] and wx_day["tiltedHours"] == 15 and irrad >= 1.8:
                        prior_ratios[p].append((d, raw_pr / 100.0))

            anomaly_note = None
            if day_faults:
                codes = ", ".join(f"{f['code']}: {f['message']}" if f.get("code") else f["message"] for f in day_faults[:2])
                anomaly_note = f"Fault logged ({codes})"
            elif not is_partial_today and expected_kwh and expected_kwh >= 3.0 and kwh is not None and kwh < expected_kwh * 0.65:
                anomaly_note = "Severe drop vs sky baseline (inspect outage / shade)"

            day_plants[p] = {
                "kwh": round(kwh, 2) if kwh is not None else None,
                "expectedKwh": expected_kwh,
                "expectedPrPct": round(expected_pr * 100, 1) if expected_kwh is not None else None,
                "calibrationDays": calibration_days,
                "weatherPrPct": weather_pr_pct,
                "irradianceBasis": (
                    None if expected_kwh is None
                    else "tilted" if wx_day["tiltedPlane"] and not wx_day.get("fallbackHours")
                    else "mixed" if wx_day["tiltedPlane"]
                    else "horizontal"
                ),
                "specificYield": spec,
                "ratioVsRefPct": ratio_pct,
                "cloudPct": cloud_pct,
                "faults": day_faults,
                "anomalyNote": anomaly_note,
            }
        series.append({
            "date": d,
            "isPartialDay": is_partial_today,
            "cloudPct": round(sum(day_clouds) / len(day_clouds)) if day_clouds else None,
            "plants": day_plants,
        })

    multi_plant = len(plant_names) > 1 and reference_plant is not None

    # Fixed PR reference. A plant judged only against its own history can never look bad if it has always been bad, so each plant's
    # raw weather PR on clear-ish days (cloud <= 60%, last 45 days, no faults, complete days) is compared with the MEDIAN of the same
    # figure across the plants. Raw PR (energy / (kWp x sunlight on its own tilted roof)) is not self-calibrated, so it is comparable.
    def _clear_prs(name: str, cloud_limit: float) -> list[float]:
        vals = []
        for row in series[-45:]:
            pl = row["plants"][name]
            pr_v, cl_v = pl.get("weatherPrPct"), pl.get("cloudPct")
            if row.get("isPartialDay") or pl.get("faults") or pr_v is None or cl_v is None:
                continue
            if 20 < pr_v < 110 and cl_v <= cloud_limit:
                vals.append(pr_v)
        return vals

    # Too few clear days (monsoon): widen the cloud limit step by step until at least three plants can be scored, and compare every
    # plant at that SAME limit so the reference stays fair. The limit used is reported, with a confidence label.
    clear_by_plant: dict[str, list[float]] = {name: [] for name in plant_names}
    clear_level: dict[str, float] = {}
    ref_cloud_limit: int | None = None
    for limit in (60, 80, 100):
        cb = {name: _clear_prs(name, limit) for name in plant_names}
        lv = {name: median(vs) for name, vs in cb.items() if len(vs) >= 3}
        clear_by_plant, clear_level, ref_cloud_limit = cb, lv, limit
        if len(lv) >= 3:
            break
    # Upper-quartile anchor, not the median: if up to half of the plants share a defect the reference still sits at the healthy end.
    def _upper_quartile(vals: list[float]) -> float:
        v = sorted(vals)
        k = (len(v) - 1) * 0.75
        lo = int(k)
        hi = min(lo + 1, len(v) - 1)
        return v[lo] + (v[hi] - v[lo]) * (k - lo)

    fleet_reference_pr = _upper_quartile(list(clear_level.values())) if len(clear_level) >= 3 else None
    # Independent physical check: a sound array in good sun converts roughly 70-85% of the sunlight on its roof. A reference far below
    # that means the whole fleet (or the sunlight data) is off, so no plant is called healthy because the others are equally low.
    fleet_wide_low = bool(fleet_reference_pr is not None and fleet_reference_pr < 65.0)
    reference_confidence = (
        None if fleet_reference_pr is None
        else "high" if ref_cloud_limit == 60 and len(clear_level) >= 4
        else "medium" if ref_cloud_limit in (60, 80)
        else "low"
    )

    # Same-day comparison, any weather: plants under the same sky see the same cloud, so it cancels.
    def _vs_peers(name: str, peers: list[str]) -> tuple[float | None, int]:
        if not peers:
            return None, 0
        ratios = []
        for row in series[-30:]:
            if row.get("isPartialDay"):
                continue
            own = row["plants"][name]
            if own.get("faults") or not own.get("weatherPrPct") or own["weatherPrPct"] <= 20:
                continue
            pv = [row["plants"][q].get("weatherPrPct") for q in peers if not row["plants"][q].get("faults")]
            pv = [v for v in pv if v and v > 20]
            if pv:
                ratios.append(own["weatherPrPct"] / median(pv) * 100.0)
        return (median(ratios), len(ratios)) if len(ratios) >= 4 else (None, len(ratios))

    neighbour_cmp = {name: _vs_peers(name, sorted((nearby_by_plant or {}).get(name, set()) & set(plant_names))) for name in plant_names}

    # Measured sky. Anchors are plants with a true twin (same sky, same roof direction). Each anchor's PR divided by its own usual PR
    # is how much sunlight really reached that roof compared with what the sunlight data said: a pyranometer made of the plants.
    anchors = [n for n in plant_names if (nearby_by_plant or {}).get(n, set()) & set(plant_names)]
    anchor_typ: dict[str, float] = {}
    for n in anchors:
        prs = [
            r["plants"][n]["weatherPrPct"] for r in series[-30:]
            if not r.get("isPartialDay") and not r["plants"][n].get("faults") and (r["plants"][n].get("weatherPrPct") or 0) > 20
        ]
        if len(prs) >= 5:
            anchor_typ[n] = median(prs)
    sky_index: dict[str, float] = {}
    if len(anchor_typ) >= 2:
        for row in series[-45:]:
            if row.get("isPartialDay"):
                continue
            vals = [
                row["plants"][n]["weatherPrPct"] / anchor_typ[n] for n in anchor_typ
                if not row["plants"][n].get("faults") and (row["plants"][n].get("weatherPrPct") or 0) > 20
            ]
            if len(vals) >= 2:
                sky_index[row["date"]] = round(median(vals), 3)
    recent_idx = [sky_index[r["date"]] for r in series[-14:] if r["date"] in sky_index]
    model_trust_pct = round(100.0 * sum(1 for v in recent_idx if abs(v - 1.0) <= 0.15) / len(recent_idx)) if len(recent_idx) >= 4 else None
    anchor_cmp = {
        name: _vs_peers(name, [a for a in anchors if a != name and a in ((sky_by_plant or {}).get(name, set()) | (nearby_by_plant or {}).get(name, set()))])
        for name in plant_names
    }

    plant_summaries: dict[str, dict[str, Any]] = {}
    for p in plant_names:
        p_logs = logs_by_plant[p]
        latest = p_logs[-1] if p_logs else None
        pr_pts = [
            (row["date"], row["plants"][p]["weatherPrPct"])
            for row in series
            if row["plants"][p].get("weatherPrPct") is not None
            and row["plants"][p]["weatherPrPct"] > 0
            and not row["plants"][p].get("faults")
            and not row.get("isPartialDay")
        ]
        # The sunlight estimate is least certain under heavy cloud, so those days should not decide a soiling verdict
        # (kept only when too few other days remain).
        _clear_pr = [pt for pt in pr_pts if (next((r.get("cloudPct") for r in series if r["date"] == pt[0]), None) or 0) < 80]
        if len(_clear_pr) >= 8:
            pr_pts = _clear_pr
        ratio_pts = [
            (row["date"], row["plants"][p]["ratioVsRefPct"])
            for row in series
            if row["plants"][p].get("ratioVsRefPct") is not None
            and row["plants"][p]["ratioVsRefPct"] > 0
            and not row["plants"][p].get("faults")
            and not row.get("isPartialDay")
        ]
        kwh_pts = [
            (row["date"], row["plants"][p]["kwh"])
            for row in series
            if row["plants"][p].get("kwh") is not None
            and row["plants"][p]["kwh"] > 0
            and not row["plants"][p].get("faults")
        ]

        use_weather_pr = len(pr_pts) >= 4
        use_ratio = not use_weather_pr and multi_plant and p != reference_plant and len(ratio_pts) >= 3
        if use_weather_pr:
            metric_key = "weatherPrPct"
            usable_pts = pr_pts
            unit_label = "% PR"
            baseline_label = "Open-Meteo weather PR"
        elif use_ratio:
            metric_key = "ratioVsRefPct"
            usable_pts = ratio_pts
            unit_label = f"% vs {reference_plant}"
            baseline_label = f"vs {reference_plant}"
        else:
            metric_key = "kwh"
            usable_pts = kwh_pts
            unit_label = " kWh/day"
            baseline_label = "raw daily kWh"

        last_wash_date = latest["cleanedDate"] if latest else None
        clean_start = clean_from(last_wash_date, latest.get("washTime") or "evening") if last_wash_date else None
        days_since = (
            max(0, (today_d - datetime.strptime(last_wash_date, "%Y-%m-%d").date()).days)
            if last_wash_date
            else None
        )

        before_avg = None
        after_avg = None
        wash_gain_pct = None
        post_wash_peak = None
        recent_avg = None
        decay_pct = None
        clean_recommended = False
        rec_text = (
            f"Normalized against {baseline_label}; log a wash date to measure pre/post-wash gain and dust decay."
            if (use_weather_pr or use_ratio)
            else "Log a wash date to measure before/after yield recovery (pin roof location for weather baseline)."
        )

        def _median_val(seq: list[float]) -> float:
            s = sorted(seq)
            n = len(s)
            return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0

        def _healthy_pts(seq: list[tuple[str, float]]) -> list[tuple[str, float]]:
            if len(seq) < 5:
                return seq
            med = _median_val([v for _, v in seq])
            return [(d_s, v) for d_s, v in seq if v >= med * 0.55] if med > 0 else seq

        twins = sorted((nearby_by_plant or {}).get(p, set()) & set(plant_names))

        def _pr_on(q: str, d_s: str) -> float | None:
            row = next((r for r in series if r["date"] == d_s), None)
            v = row["plants"][q].get("weatherPrPct") if row else None
            return v if v and v > 0 else None

        def _twin_ratio(d_s: str) -> float | None:
            """This plant's PR divided by the median PR of the plants within 2 km (same sky, so weather cancels)."""
            own = _pr_on(p, d_s)
            near = [v for v in (_pr_on(q, d_s) for q in twins) if v]
            return own / _median_val(near) if own and near else None

        def _peer_relative_change(dates_base: list[str], dates_recent: list[str]) -> float | None:
            """% change of this plant's PR relative to its same-sky neighbours (recent days vs baseline days).
            None when there is no neighbour within 2 km: far-away plants have other weather and other roofs."""
            if not twins:
                return None
            base = [r for r in (_twin_ratio(d) for d in dates_base) if r]
            rec = [r for r in (_twin_ratio(d) for d in dates_recent) if r]
            if len(base) < 5 or len(rec) < 2:
                return None
            return (_median_val(rec) / _median_val(base) - 1.0) * 100.0

        def _twin_wash_evidence() -> dict[str, Any] | None:
            """A same-sky neighbour was washed and this plant was not: did the neighbour jump against this plant?
            PR ratio own/neighbour before the wash vs after it (the wash day itself is skipped for an evening wash)."""
            best = None
            for q in twins:
                q_logs = logs_by_plant.get(q) or []
                if not q_logs:
                    continue
                lg = q_logs[-1]
                start = clean_from(lg["cleanedDate"], lg.get("washTime") or "evening")
                rows = [(r["date"], _pr_on(p, r["date"]), _pr_on(q, r["date"])) for r in series if not r.get("isPartialDay") and not r["plants"][p].get("faults") and not r["plants"][q].get("faults")]
                rows = [(d, a_, b_) for d, a_, b_ in rows if a_ and b_]
                before = [a_ / b_ for d, a_, b_ in rows if d < lg["cleanedDate"]][-10:]
                after = [a_ / b_ for d, a_, b_ in rows if d >= start]
                if len(before) < 5 or len(after) < 2:
                    continue
                # What this plant normally makes against that neighbour (PR ratio over the earlier history, outside the 10 days just
                # before the wash): the clean-against-clean level, so the plant's own loss is measured against it, not against 1.0.
                earlier = [a_ / b_ for d, a_, b_ in rows if d < lg["cleanedDate"]][:-10]
                usual = _median_val(earlier) if len(earlier) >= 10 else 1.0
                bm = sum(before) / len(before)
                sdv = (sum((x - bm) ** 2 for x in before) / len(before)) ** 0.5
                am = sum(after) / len(after)
                jump = (am / bm - 1.0) * 100.0
                noise = sdv / bm * 100.0
                clear = all(x < min(before) for x in after) and abs(jump) >= max(3.0, 3.0 * noise) and jump < 0
                found = {"twin": q, "washDate": lg["cleanedDate"], "afterDays": len(after), "jumpPct": jump, "noisePct": noise,
                         "afterRatio": am, "usualRatio": usual, "clear": clear, "twinPr": _median_val([b_ for d, a_, b_ in rows if d >= start]),
                         "ownPr": _median_val([a_ for d, a_, b_ in rows if d >= start])}
                if clear and (best is None or not best["clear"] or noise < best["noisePct"]):
                    best = found
            return best

        if latest:
            healthy_all = _healthy_pts(usable_pts)
            before_vals = [val for d_str, val in healthy_all if d_str < clean_start][-7:]
            after_vals = [val for d_str, val in healthy_all if d_str >= clean_start]
            before_avg = round(sum(before_vals) / len(before_vals), 1) if before_vals else None
            after_avg = round(sum(after_vals) / len(after_vals), 1) if after_vals else None
            if before_avg and after_avg and before_avg > 0:
                wash_gain_pct = round(((after_avg - before_avg) / before_avg) * 100.0, 1)

            full_after = [val for d_str, val in healthy_all if d_str >= clean_start and d_str < today_str]
            eval_after = full_after if len(full_after) >= 4 else after_vals
            if eval_after:
                # Compare recent 3 days against clean post-wash window median (first 7 days) so single-day noise doesn't trigger false alarms
                clean_post_slice = eval_after[: min(7, len(eval_after))]
                post_wash_peak = round(_median_val(clean_post_slice), 1)
                recent_slice = eval_after[-min(3, len(eval_after)):]
                recent_avg = round(sum(recent_slice) / len(recent_slice), 1)
                if len(eval_after) >= 5 and post_wash_peak > 0:
                    decay_pct = round(((recent_avg - post_wash_peak) / post_wash_peak) * 100.0, 1)

            if decay_pct is not None and decay_pct <= -10.0:
                clean_recommended = True
                rec_text = (
                    f"Clean suggested ({baseline_label}): drifted {abs(decay_pct):.1f}% below post-wash baseline "
                    f"({recent_avg}{unit_label} vs {post_wash_peak}{unit_label}, {days_since}d since {last_wash_date})."
                )
            elif days_since is not None and days_since >= 30:
                clean_recommended = True
                rec_text = f"{days_since} days since last clean ({last_wash_date}); consider rinsing panels."
            elif wash_gain_pct is not None:
                direction = "gain" if wash_gain_pct >= 0 else "change"
                rec_text = (
                    f"Washed {last_wash_date} ({days_since}d ago): {before_avg}{unit_label} before → "
                    f"{after_avg}{unit_label} after ({'+' if wash_gain_pct > 0 else ''}{wash_gain_pct}% {direction}, {baseline_label})."
                )
            else:
                rec_text = f"Last washed {last_wash_date} ({days_since}d ago); tracking {baseline_label}."
        elif use_weather_pr or use_ratio:
            healthy = [v for _, v in _healthy_pts(usable_pts)]
            if len(healthy) >= 14:
                baseline_med = round(_median_val(healthy[:-3]), 1)
                recent_avg = round(sum(healthy[-3:]) / 3.0, 1)
                drift = round(((recent_avg - baseline_med) / baseline_med) * 100.0, 1) if baseline_med > 0 else None
                post_wash_peak = baseline_med
                decay_pct = drift
                # Dust builds slowly: every one of the last three days must sit clearly under the baseline, not just their average.
                steady = baseline_med > 0 and all(v <= baseline_med * 0.95 for v in healthy[-3:])
                hd = [d for d, _ in _healthy_pts(usable_pts)]
                vs_peers = _peer_relative_change(hd[:-3], hd[-3:]) if drift is not None and drift <= -10.0 and steady else None
                if drift is not None and drift <= -10.0 and steady and vs_peers is not None and vs_peers > -5.0:
                    rec_text = (
                        f"Weather PR is {abs(drift):.1f}% under its clean-day median, but next to the other plants its yield changed "
                        f"{vs_peers:+.1f}% (dust would make it fall behind them), so this is the sky model, not dust. No wash needed on this evidence."
                    )
                elif drift is not None and drift <= -10.0 and steady:
                    clean_recommended = True
                    rec_text = (
                        f"Dropped {abs(drift):.1f}% below clean-day median ({recent_avg}{unit_label} vs {baseline_med}{unit_label}, "
                        f"{baseline_label}); inspect for soiling or log a wash."
                    )
                else:
                    rec_text = (
                        f"Healthy ({recent_avg}{unit_label} recent vs {baseline_med}{unit_label} baseline, {baseline_label}); "
                        "log a wash date to track clean gain."
                    )

        if latest is None and use_weather_pr:
            tw = _twin_wash_evidence()
            if tw:
                # The neighbour was just washed and now out-performs this plant, so this plant is carrying the dust the neighbour lost.
                # Its own loss is what is left against the clean neighbour (PR against PR), not the whole jump.
                loss = max(0.0, (1.0 - tw["afterRatio"] / tw["usualRatio"]) * 100.0)
                per_day = f", about {round(loss / 100.0 * ((daily_by_plant.get(p) or {}).get(today_str) or 0) / max(0.01, 1 - loss / 100.0), 1)} kWh a day" if (daily_by_plant.get(p) or {}).get(today_str) else ""
                prelim = " Preliminary: only " + str(tw["afterDays"]) + " days since." if tw["afterDays"] < 3 else ""
                if loss >= 4.0:
                    clean_recommended = True
                    decay_pct = round(-loss, 1)
                    rec_text = (
                        f"Clean suggested: {tw['twin']} next door was washed on {tw['washDate']} and since then makes {abs(tw['jumpPct']):.0f}% more than before "
                        f"against this plant (it was steady within ±{tw['noisePct']:.1f}% for the days before). Against the clean neighbour this plant is about "
                        f"{loss:.0f}% down{per_day}.{prelim}"
                    )
                else:
                    rec_text = (
                        f"{tw['twin']} next door was washed on {tw['washDate']} and now out-produces this plant by {abs(tw['jumpPct']):.0f}% against what it did before, "
                        f"but against the clean neighbour this plant is only about {loss:.0f}% down: nothing to wash for yet.{prelim}"
                    )

        plant_summaries[p] = {
            "metric": metric_key,
            "baselineLabel": baseline_label,
            "lastWashDate": last_wash_date,
            "daysSinceWash": days_since,
            "washCount": len(p_logs),
            "beforeAvg": before_avg,
            "afterAvg": after_avg,
            "washGainPct": wash_gain_pct,
            "postWashPeak": post_wash_peak,
            "recentAvg": recent_avg,
            "decayFromPeakPct": decay_pct,
            "cleanRecommended": clean_recommended,
            "recommendationText": rec_text,
            "referencePrPct": round(fleet_reference_pr, 1) if fleet_reference_pr else None,
            "clearPrPct": round(clear_level[p], 1) if p in clear_level else None,
            "clearDays": len(clear_by_plant.get(p) or []),
            "vsReferencePct": round(clear_level[p] / fleet_reference_pr * 100.0, 1) if fleet_reference_pr and p in clear_level else None,
            "referenceCloudLimit": ref_cloud_limit if fleet_reference_pr else None,
            "referenceConfidence": reference_confidence,
            "fleetWideLow": fleet_wide_low,
            "vsNeighboursPct": round(neighbour_cmp[p][0], 1) if neighbour_cmp[p][0] is not None else None,
            "neighbourDays": neighbour_cmp[p][1],
            "vsAnchorsPct": round(anchor_cmp[p][0], 1) if anchor_cmp[p][0] is not None else None,
            "anchorDays": anchor_cmp[p][1],
            "anchorPlants": [a for a in anchors if a != p and a in ((sky_by_plant or {}).get(p, set()) | (nearby_by_plant or {}).get(p, set()))],
            "modelTrustPct": model_trust_pct,
            "dataPoints": len(usable_pts),
            "confidence": (
                "high" if len(usable_pts) >= 14 and metric_key != "kwh"
                else "medium" if len(usable_pts) >= 7
                else "low"
            ),
            "calibrated": bool(series and (series[-1]["plants"][p].get("calibrationDays") or 0) > 0),
        }

    return {
        "referencePlant": reference_plant,
        "multiPlant": multi_plant,
        "weatherAvailable": weather_available,
        "expectedPrPct": round(EXPECTED_PR_FACTOR * 100),
        "logs": cleaning_logs,
        "series": series,
        "plantSummaries": plant_summaries,
        "skyIndex": sky_index,
    }


# ---------------------------------------------------------------- clear-day benchmark
# A plant's own best days are the fairest yardstick for a sunny day: same panels, same roof, same shadows, so a dip against
# them is a real loss and not a modelling guess. "Best" is set by capacity utilisation factor (CUF): the day's energy over
# kWp x 24 h. In Tamil Nadu a clear day lands near 20% (a 3.66 kWp plant makes about 18 kWh), so the cut-off scales with size.
CLEAR_CUF = 0.205
CLEAR_CUF_FLOOR = 0.17  # the shorter days of winter peak lower, so never ask for more than the plant's own recent best allows
BENCH_STEP_MIN = 15


def clear_day_cutoff_kwh(kwp: float, daily_kwh: dict[str, float], today_iso: str, lookback_days: int = 45) -> float:
    full = float(kwp) * 24.0
    since = (datetime.fromisoformat(today_iso) - timedelta(days=lookback_days)).date().isoformat()
    recent = [v for d, v in daily_kwh.items() if since <= d < today_iso and v > 0]
    best = max(recent) if recent else 0.0
    cutoff = min(CLEAR_CUF * full, 0.88 * best) if best else CLEAR_CUF * full
    return round(max(CLEAR_CUF_FLOOR * full, cutoff), 2)


def pick_clear_days(daily_kwh: dict[str, float], cutoff: float, today_iso: str, exclude: set[str] | None = None, limit: int = 6) -> list[str]:
    skip = exclude or set()
    days = sorted((d for d, v in daily_kwh.items() if v >= cutoff and d < today_iso and d not in skip), reverse=True)
    return days[:limit]


def build_clear_benchmark(day_points: list[list[tuple[int, float]]], min_days: int = 3) -> list[dict[str, Any]]:
    """day_points: for each clear day, (minute of day, kW) samples. Returns one row per 15 minutes with the median output of
    those days and the spread between their quartiles."""
    rows: list[dict[str, Any]] = []
    for start in range(330, 1141, BENCH_STEP_MIN):
        per_day: list[float] = []
        for pts in day_points:
            vals = [kw for minute, kw in pts if start <= minute < start + BENCH_STEP_MIN]
            if vals:
                per_day.append(sum(vals) / len(vals))
        if len(per_day) < min_days:
            continue
        per_day.sort()
        q = lambda p: per_day[min(len(per_day) - 1, int(round(p * (len(per_day) - 1))))]
        rows.append({"minute": start + BENCH_STEP_MIN // 2, "kw": round(median(per_day), 3), "lo": round(q(0.25), 3), "hi": round(q(0.75), 3)})
    return rows

"""Measured output against modelled sunlight: time alignment, fit quality and the single-plant weather summary."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

from solar_model.geometry import MIN_CLEAR_SKY_WM2, clear_sky_ghi, sky_cover_pct, sun_position
from solar_model.reference import EXPECTED_PR_FACTOR, MODEL_LAG_MS
from solar_model.site import resolve_site_profile
from solar_model.stats import pearson_corr
from solar_model.timeutil import SOLAR_TIMEZONE, parse_foxess_time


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
        # A weather value is the mean of the hour BEFORE its label, so a 07:35 reading belongs to the 08:00 value.
        iso_hr = (datetime.fromisoformat(f"{row['isoTime'][:13]}:00") + timedelta(hours=1)).strftime("%Y-%m-%d %H:00")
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
        # Each plant is judged on its own readings: the sunlight of each hour counts only as far as this plant reported in it
        # (12 five-minute readings make an hour), so another plant going quiet changes nothing here.
        own_rows: dict[str, list[float]] = {}
        for row in daytime_rows:
            kw = row["plants"].get(p, {}).get("generationPower")
            if kw is not None:
                hr_end = (datetime.fromisoformat(f"{row['isoTime'][:13]}:00") + timedelta(hours=1)).strftime("%Y-%m-%d %H:00")
                if hr_end in p_by_hr:
                    own_rows.setdefault(hr_end, []).append(float(kw))

        def _hour_irrad(h: dict[str, Any]) -> float:
            v = max(0.0, (h.get("gtiWm2") if use_tilted else h.get("ghiWm2")) or 0.0) / 1000.0
            return v * min(1.0, len(own_rows.get(h["isoHour"], ())) / 12.0)

        p_irrad = round(sum(_hour_irrad(h) for h in p_hours), 2)
        own_kwh = round(sum(sum(v) for v in own_rows.values()) / 12.0, 3) if own_rows else None
        ps = plant_stats.get(p, {})
        site_prof = resolve_site_profile(ps.get("siteMeta"), ps.get("arraySpec"))
        fit = _evaluate_irradiance_fit(
            wx_by_iso_hr=p_by_hr,
            hourly_actual_for_plant=hourly_actual.get(p, {}),
            ac_kwh=own_kwh,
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


def _place_of(weather_data: dict[str, Any], profile: dict[str, Any]) -> tuple[float, float] | None:
    loc = weather_data.get("location") or {}
    lat = profile.get("latitude") if profile.get("latitude") is not None else loc.get("latitude")
    lon = profile.get("longitude") if profile.get("longitude") is not None else loc.get("longitude")
    return (float(lat), float(lon)) if lat is not None and lon is not None else None


def _mean_sky_cover(hours: list[dict[str, Any]], place: tuple[float, float] | None) -> int | None:
    """Share of the clear-sky sunlight that did not arrive over these hours (energy-weighted, daylight only), from measured sunlight."""
    if place is None:
        return None
    got = clear = 0.0
    for h in hours:
        if h.get("ghiWm2") is None or not h.get("date"):
            continue
        y, m, d = (int(x) for x in str(h["date"])[:10].split("-"))
        cos_z, _ = sun_position(place[0], place[1], datetime(y, m, d).date(), h["hour"] - 0.5)
        cs = clear_sky_ghi(cos_z)
        if cs >= MIN_CLEAR_SKY_WM2:
            clear += cs
            got += min(max(0.0, float(h["ghiWm2"])), cs)
    return round(100.0 * (1.0 - got / clear)) if clear > 0 else None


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
    pr_note: str | None = None,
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
        # offset by 30 minutes from UTC boundaries. Output trails the sunlight
        # (MODEL_LAG_MS), so each interval is paired with the sunlight that much
        # earlier: without it a part-finished morning, when the sun is climbing
        # fast, reads far below the model although the plant is not.
        t0, t1 = t0 - MODEL_LAG_MS, t1 - MODEL_LAG_MS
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

    place = _place_of(weather_data, profile)
    hourly_out = []
    for h in wx_hours:
        irrad_v = _irrad_val(h)
        hourly_out.append({
            "isoHour": h["isoHour"],
            "date": h["date"],
            "hour": h["hour"],
            "ghiWm2": round(h["ghiWm2"]) if h.get("ghiWm2") is not None else None,
            "gtiWm2": round(h["gtiWm2"]) if h.get("gtiWm2") is not None else None,
            "gtiFrontWm2": round(h["gtiFrontWm2"]) if h.get("gtiFrontWm2") is not None else None,   # before the bifacial rear gain, when one is counted
            "irradianceWm2": round(irrad_v) if irrad_v is not None else None,
            "expectedKw": round(eff_cap * (irrad_v / 1000.0) * expected_pr, 3) if eff_cap and irrad_v is not None else None,
            "cloudPct": round(h["cloudPct"]) if h.get("cloudPct") is not None else None,
            # Cloud seen in the measured sunlight (None at dawn and dusk); the forecast "cloudPct" above can contradict it.
            "skyCoverPct": (sky_cover_pct(h.get("ghiWm2"), place[0], place[1], datetime.strptime(str(h["date"])[:10], "%Y-%m-%d").date(), h["hour"]) if place and h.get("date") else None),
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
        "meanSkyCoverPct": _mean_sky_cover(so_far_hours, place),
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
        "prBasisNote": pr_note or (
            f"Plant baseline fitted at {expected_pr:.0%} PR over {calibration_days} prior complete days."
            if calibration_days else "Generic weather estimate uses an assumed 78% performance ratio. This plant has insufficient calibration data."
        ),
        "clearMeanKw": fit["clearMeanKw"],
        "cloudyMeanKw": fit["cloudyMeanKw"],
        "hourly": hourly_out,
        "expectedSeries": expected_series,
    }

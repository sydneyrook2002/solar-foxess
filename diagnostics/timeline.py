"""The aligned timeline of all plants, matched energy and the CSV export."""

from __future__ import annotations

import csv
import io
import math
from datetime import datetime
from datetime import timedelta
from typing import Any

from solar_model.timeutil import BUCKET_MS, SOLAR_TIMEZONE, bucket_5min, parse_foxess_time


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

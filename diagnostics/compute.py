"""compute_diagnostics: the full side-by-side diagnostics of the selected plants."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from diagnostics.conditions import _compute_condition_bins, _compute_firmware_serial_comparison, _compute_hourly_profile, _compute_period_separation, _compute_voltage_drop_transitions, _compute_weighted_regimes, _detect_plateau_and_nonlinearity, _evaluate_hypotheses, _size_scales
from diagnostics.root_causes import _diagnose_root_causes
from diagnostics.timeline import _matched_energy_summary, build_aligned_timeline
from diagnostics.variables import EVIDENCE_VARIABLES
from solar_model.irradiance import _correlate_weather
from solar_model.site import resolve_site_profile
from solar_model.stats import linear_regression, paired_correlation, pearson_corr
from solar_model.timeutil import BUCKET_MS, SOLAR_TIMEZONE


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

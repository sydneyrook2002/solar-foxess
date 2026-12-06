"""Statistics over operating conditions: bins, plateaus, regimes, voltage drops, firmware, hypotheses."""

from __future__ import annotations

from typing import Any

from solar_model.stats import _quantiles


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

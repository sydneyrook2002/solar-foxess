"""Turns the statistics into ranked likely causes."""

from __future__ import annotations

from typing import Any

from solar_model.site import resolve_site_profile
from solar_model.timeutil import BUCKET_MS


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

"""Cleaning analytics: did a wash change a plant's output once sunlight is accounted for."""

from __future__ import annotations

from datetime import datetime
from statistics import median
from typing import Any

from solar_model.reference import EXPECTED_PR_FACTOR, _anchored_baseline, clean_from
from solar_model.timeutil import SOLAR_TIMEZONE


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

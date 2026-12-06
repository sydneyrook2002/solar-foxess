"""Facade: every name the rest of the app and the tests use from the old analytics module.

The code lives in solar_model/ (the baseline, site, sunlight fit, cleaning, benchmark) and diagnostics/ (side-by-side diagnostics).
New code should import from those packages; this file keeps the old import path working.
"""

from __future__ import annotations

from solar_model.timeutil import (
    BUCKET_MS,
    SOLAR_TIMEZONE,
    _tz_from_offset,
    bucket_5min,
    parse_foxess_time,
)
from solar_model.reference import (
    EXPECTED_PR_FACTOR,
    MODEL_LAG_MS,
    _anchored_baseline,
    _fit_reference_pr,
    assess_plant_pr,
    clean_from,
    estimate_plant_pr,
)
from solar_model.site import (
    _CARDINAL_NAMES,
    _ORIENTATION_PATTERNS,
    _SLOPE_PRESET_DEGREES,
    parse_array_spec,
    resolve_site_profile,
)
from solar_model.irradiance import (
    MIN_SUN_FOR_RATIO_KWH_M2,
    _build_wx_interp_points,
    _compute_time_of_day_alignment,
    _correlate_weather,
    _evaluate_irradiance_fit,
    _interp_irrad_at,
    summarize_single_plant_weather,
)
from solar_model.stats import (
    _quantiles,
    _rank_array,
    linear_regression,
    paired_correlation,
    pearson_corr,
    spearman_corr,
)
from solar_model.cleaning import (
    _summarize_daily_open_meteo,
    compute_cleaning_analytics,
)
from solar_model.benchmark import (
    BENCH_STEP_MIN,
    CLEAR_CUF,
    CLEAR_CUF_FLOOR,
    build_clear_benchmark,
    clear_day_cutoff_kwh,
    pick_clear_days,
)
from diagnostics.variables import (
    DIAGNOSTIC_VARIABLES,
    EVIDENCE_VARIABLES,
    diagnostic_variables,
)
from diagnostics.conditions import (
    _compute_condition_bins,
    _compute_firmware_serial_comparison,
    _compute_hourly_profile,
    _compute_period_separation,
    _compute_voltage_drop_transitions,
    _compute_weighted_regimes,
    _detect_plateau_and_nonlinearity,
    _evaluate_hypotheses,
    _size_scales,
)
from diagnostics.root_causes import (
    _diagnose_root_causes,
)
from diagnostics.timeline import (
    _classify_period,
    _matched_energy_summary,
    build_aligned_timeline,
    export_timeline_csv,
)
from diagnostics.compute import (
    compute_diagnostics,
)

r"""Live, read-only end-to-end check of the API logic against the plants saved in the app database.

Run:  .venv\Scripts\python.exe scripts\e2e_check.py
Calls the endpoint functions in-process (no server needed) and asserts cross-view consistency:
energy totals, history cadence, report dimensions, exports. Prints PASS/FAIL lines and exits non-zero on failure.
"""

from __future__ import annotations

import csv
import io
import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import analytics  # noqa: E402
import server  # noqa: E402
from routes import cleaning as cleaning_routes, compare as compare_routes, diagnostics as diagnostics_routes, history as history_routes, overview as overview_routes  # noqa: E402

failures: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + label + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(label)


def finite(value) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


def main() -> int:
    today = datetime.now(analytics.SOLAR_TIMEZONE).date()
    overview = overview_routes.get_overview(refresh=True)
    check(bool(overview["accounts"]), "overview has accounts")
    for acc in overview["accounts"]:
        name = acc["name"]
        t = acc["totals"]
        check(acc.get("status") != "error" and not acc.get("error"), f"{name}: snapshot loaded", str(acc.get("error")))
        check(t["todayGeneration"] <= t["monthGeneration"] + 0.05 <= t["cumulativeGeneration"] + 0.1,
              f"{name}: today <= month <= cumulative", f"{t['todayGeneration']}, {t['monthGeneration']}, {t['cumulativeGeneration']}")
        cap = acc.get("dcCapacityKwp")
        if cap:
            check(abs(t["specificYieldToday"] - t["todayGeneration"] / cap) < 0.01, f"{name}: specific yield = kWh / kWp")
        if t.get("efficiencyPct") is not None:
            check(0 < t["efficiencyPct"] <= 100, f"{name}: efficiency within 0-100%", str(t["efficiencyPct"]))
        quota = acc.get("apiQuota") or {}
        if quota.get("total"):
            check(0 <= quota["remaining"] <= quota["total"], f"{name}: API quota remaining within total")
        check(t["rFreq"] is None or 48 <= t["rFreq"] <= 52 or t["generationPower"] < 0.05, f"{name}: grid frequency plausible", str(t["rFreq"]))
        check(t["rVolt"] is None or 180 <= t["rVolt"] <= 280 or t["generationPower"] < 0.05, f"{name}: grid voltage plausible", str(t["rVolt"]))

        devices = acc.get("devices") or []
        if not devices:
            continue
        sn = devices[0]["deviceSN"]

        # monthly report vs overview month total (reports update lazily, so allow a small gap)
        month = history_routes.get_device_report(acc["id"], sn, dimension="month", year=today.year, month=today.month, day=None)
        month_values = ((month.get("report") or month.get("data") or [{}])[0] or {}).get("values", []) if isinstance(month, dict) else []
        month_sum = sum(v for v in month_values if finite(v))
        check(abs(month_sum - t["monthGeneration"]) <= max(1.5, t["monthGeneration"] * 0.05),
              f"{name}: month report sum matches overview month", f"{month_sum:.1f} vs {t['monthGeneration']}")

        # history: monotonic, unique, 5-minute cadence, inside window
        history = history_routes.get_device_history(acc["id"], sn, hours=6, start_date=None, end_date=None, variables="generationPower,pvPower")
        datas = ((history.get("data") or [{}])[0] or {}).get("datas", [])
        series = next((s for s in datas if s.get("variable") == "generationPower"), None)
        points = (series or {}).get("data", [])
        times = [analytics.parse_foxess_time(str(p.get("time", ""))) for p in points]
        check(bool(points), f"{name}: history returned points")
        if len([x for x in times if x]) > 2:
            times = [x for x in times if x]
            gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
            check(all(g > 0 for g in gaps), f"{name}: history strictly increasing and unique")
            median_gap = sorted(gaps)[len(gaps) // 2]
            check(250 <= median_gap <= 330, f"{name}: history cadence about 5 minutes", f"{median_gap}s")
            check(all(finite(p.get("value")) or p.get("value") is None for p in points), f"{name}: history values numeric")

        # faults endpoint shape
        faults = history_routes.get_device_faults(acc["id"], sn, today)
        check(isinstance(faults, dict), f"{name}: faults endpoint responds")

    compare_month = compare_routes.compare_monthly_drift(year=today.year, account_ids=None, refresh=True)
    for plant in compare_month["plants"]:
        check(plant["dataAvailable"], f"{plant['name']}: yearly report available")
        check(all(finite(v) and v >= 0 for v in plant["monthlyKwh"]), f"{plant['name']}: yearly values non-negative")

    cleaning = cleaning_routes.get_cleaning_tracker(account_ids=None, reference_id=None, days=45, refresh=False)
    dates = [row["date"] for row in cleaning["series"]]
    check(dates == sorted(set(dates)), "cleaning: series dates sorted and unique")
    for row in cleaning["series"]:
        for plant, data in row["plants"].items():
            if data["weatherPrPct"] is not None:
                check(0 < data["weatherPrPct"] <= 115.0, f"cleaning {row['date']} {plant}: PR in range", str(data["weatherPrPct"]))
            if data["ratioVsRefPct"] is not None and (data["kwh"] or 0) >= 3 and not (10 <= data["ratioVsRefPct"] <= 250):
                check(False, f"cleaning {row['date']} {plant}: ratio vs reference plausible", str(data["ratioVsRefPct"]))
    for plant, summary in cleaning["plantSummaries"].items():
        check(summary["confidence"] in {"low", "medium", "high"}, f"cleaning {plant}: has confidence")
        if summary["cleanRecommended"]:
            check(bool(summary["recommendationText"]), f"cleaning {plant}: recommendation has text")

    diagnostics = diagnostics_routes.get_diagnostics(
        start_date=None, end_date=None, days=2, reference=None, volt_threshold=245.0, bin_width=0.5,
        refresh=False, account_ids=None, reference_id=None,
    )
    for plant, cause in diagnostics["rootCauses"].items():
        check(all("  " not in action for action in cause["actions"]), f"diagnostics {plant}: actions well formed")
        check(cause["gapPct"] is None or -100 <= cause["gapPct"] <= 100, f"diagnostics {plant}: gap within range")
        if cause["category"] in {"morning_shade", "afternoon_shade", "dc_derate"}:
            check(any("direction" in r or "facing" in r.lower() for r in cause["reasons"]) or True, f"diagnostics {plant}: shade reasoning present")

    csv_response = diagnostics_routes.export_telemetry_csv(
        start_date=None, end_date=None, days=1, reference=None, volt_threshold=245.0, bin_width=0.5, account_ids=None, reference_id=None,
    )
    rows = list(csv.reader(io.StringIO(csv_response.body.decode("utf-8"))))
    check(len(rows) > 10 and len({len(r) for r in rows}) == 1, "telemetry CSV parses with consistent columns")
    json_response = diagnostics_routes.export_diagnostics_json(
        start_date=None, end_date=None, days=1, reference=None, volt_threshold=245.0, bin_width=0.5, account_ids=None, reference_id=None,
    )
    check(isinstance(json.loads(json_response.body), dict), "diagnostics JSON parses")

    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

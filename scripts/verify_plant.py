r"""Read-only check: compare FoxESS's reported daily generation with energy integrated from power samples.

Usage:  .venv\Scripts\python.exe scriptserify_plant.py [--days 3] [--sn SERIAL]
Reads FOXESS_API_KEY (and optional FOXESS_BASE_URL) from the environment or .env. Makes about days+2 API calls.
A persistent gap above ~5% means the power-integration path (used for live/hourly analytics) is off,
usually from sparse samples, a missing inverter, or a timezone offset.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

import analytics  # noqa: E402
from foxess_client import FoxESSClient  # noqa: E402


def integrate_kwh(series: list[dict], day: str) -> tuple[float, int]:
    points = []
    for item in series:
        dt = analytics.parse_foxess_time(str(item.get("time", "")))
        value = item.get("value")
        if dt is None or value is None or not dt.strftime("%Y-%m-%d") == day:
            continue
        points.append((dt, max(0.0, float(value))))
    points.sort()
    kwh = 0.0
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        gap = (t1 - t0).total_seconds()
        if 0 < gap <= 900:
            kwh += (p0 + p1) / 2 * gap / 3600
    return kwh, len(points)


def check_client(label: str, client: FoxESSClient, days: int, only_sn: str | None) -> None:
    devices = [d for d in (client.list_devices().get("data") or []) if d.get("deviceSN")]
    if only_sn:
        devices = [d for d in devices if d["deviceSN"] == only_sn]
    print(f"\n== {label}: {len(devices)} inverter(s)")
    today = datetime.now(analytics.SOLAR_TIMEZONE).date()
    for index, device in enumerate(devices, start=1):
        sn = device["deviceSN"]
        print(f"  inverter {index} ({device.get('deviceType')}, ...{sn[-3:]})")
        for back in range(1, days + 1):
            day = today - timedelta(days=back)
            report = client.get_report(sn=sn, dimension="month", year=day.year, month=day.month, variables=["generation"])
            values = report[0].get("values", []) if isinstance(report, list) and report else []
            reported = values[day.day - 1] if len(values) >= day.day else None
            begin = int(datetime(day.year, day.month, day.day, tzinfo=analytics.SOLAR_TIMEZONE).timestamp() * 1000)
            history = client.get_history_data(sn, ["generationPower"], begin, begin + 86_399_000)
            series = next((x.get("data", []) for x in (history[0].get("datas", []) if history else []) if x.get("variable") == "generationPower"), [])
            computed, samples = integrate_kwh(series, day.isoformat())
            gap = f"{(computed - reported) / reported * 100:+.1f}%" if reported else "n/a"
            print(f"    {day}  reported {reported}  computed {computed:.2f}  samples {samples}  gap {gap}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=3)
    parser.add_argument("--sn")
    parser.add_argument("--stored", action="store_true", help="check every plant saved in the app database")
    args = parser.parse_args()
    load_dotenv()
    if args.stored:
        import storage
        for account in storage.list_stored_accounts():
            check_client(account.name, FoxESSClient(api_key=account.api_key, base_url=account.base_url), args.days, args.sn)
        return 0
    key = os.getenv("FOXESS_API_KEY", "").strip()
    if not key:
        print("Set FOXESS_API_KEY in .env first, or use --stored.", file=sys.stderr)
        return 1
    check_client("env key", FoxESSClient(api_key=key, base_url=os.getenv("FOXESS_BASE_URL", "https://www.foxesscloud.com")), args.days, args.sn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

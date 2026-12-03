"""Example script to verify FoxESS Cloud API connectivity and print live telemetry."""

from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv

from foxess_client import FoxESSClient, FoxESSError


def main() -> int:
    load_dotenv()

    api_key = os.getenv("FOXESS_API_KEY", "").strip()
    if not api_key or api_key == "your_api_key_here":
        print("Error: Set FOXESS_API_KEY in your .env file before running.", file=sys.stderr)
        return 1

    base_url = os.getenv("FOXESS_BASE_URL", "https://www.foxesscloud.com").strip()
    client = FoxESSClient(api_key=api_key, base_url=base_url)

    try:
        devices_result = client.list_devices()
    except FoxESSError as exc:
        print(f"API error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Request failed: {exc}", file=sys.stderr)
        return 1

    devices = devices_result.get("data", []) if isinstance(devices_result, dict) else []
    print(f"Found {len(devices)} device(s):")
    for dev in devices:
        print(f"  - SN: {dev.get('deviceSN')} | Type: {dev.get('deviceType')} | Status: {dev.get('status')}")

    sn = os.getenv("FOXESS_DEVICE_SN", "").strip()
    if not sn and devices:
        sn = devices[0].get("deviceSN", "")

    if not sn:
        print("No device SN available to query real-time data.")
        return 0

    print(f"\nQuerying real-time data for SN: {sn}")
    try:
        real_data = client.get_real_time_data(
            sn=sn,
            variables=["pvPower", "SoC", "generationToday", "loadsPower", "feedinPower"],
        )
        print(json.dumps(real_data, indent=2))
    except FoxESSError as exc:
        print(f"Real-time query error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

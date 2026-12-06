"""First-run data: known site defaults and plants listed in the environment."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from datetime import timezone
from typing import Any

from storage.engine import _placeholder
from storage.models import _parse_optional_float
from storage.site_meta import format_array_spec, normalize_site_meta


def _seed_known_site_defaults(cur: Any, mode: str) -> None:
    """Populate initial owner-verified coordinates and facing directions only where array info is empty."""
    ph = _placeholder(mode)
    presets = {
        "pugal": {
            "latitude": 11.672828,
            "longitude": 78.052574,
            "locationLabel": "Maramangalathupatti, Salem",
            "panelCount": 6,
            "panelWatts": 610,
            "facingDeg": 38.0,
            "facingCardinal": "NE",
            "slopePreset": "low",
            "tiltDeg": 6.0,
            "mappedInputs": ["PV1"],
        },
        "thirumalaisamy": {
            "latitude": 11.672828,
            "longitude": 78.052574,
            "locationLabel": "Maramangalathupatti, Salem",
            "panelCount": 6,
            "panelWatts": 610,
            "facingDeg": 214.0,
            "facingCardinal": "SW",
            "slopePreset": "low",
            "tiltDeg": 5.0,
            "mappedInputs": ["PV1"],
        },
    }
    try:
        cur.execute("SELECT id, name, dc_capacity_kwp, array_spec, site_meta FROM accounts WHERE workspace_id = 'owner'")
        for row in cur.fetchall():
            if row["site_meta"] or row["array_spec"]:
                continue
            low_name = str(row["name"] or "").strip().lower()
            meta = presets.get(low_name)
            if meta is None and low_name.startswith("thirumalay"):
                meta = presets["thirumalaisamy"]
            if not meta:
                continue
            clean_meta = normalize_site_meta(meta)
            spec = format_array_spec(clean_meta)
            dc_kwp = row["dc_capacity_kwp"] or round((meta["panelCount"] * meta["panelWatts"]) / 1000.0, 2)
            cur.execute(
                f"UPDATE accounts SET dc_capacity_kwp = {ph}, array_spec = {ph}, site_meta = {ph} WHERE id = {ph}",
                (dc_kwp, spec, json.dumps(clean_meta, separators=(",", ":")), row["id"]),
            )
    except Exception:
        pass


def _seed_from_env(cur: Any, mode: str) -> None:
    base_url = os.getenv("FOXESS_BASE_URL", "https://www.foxesscloud.com").strip() or "https://www.foxesscloud.com"
    now_iso = datetime.now(timezone.utc).isoformat()
    ph = _placeholder(mode)

    # 1. Optional single-env JSON snapshot (FOXESS_CONFIG_JSON) for zero-DB Render persistence
    raw_json = os.getenv("FOXESS_CONFIG_JSON", "").strip()
    if raw_json:
        try:
            snap = json.loads(raw_json)
            if isinstance(snap, dict):
                s = snap.get("settings")
                if isinstance(s, dict):
                    mapping = {
                        "currency_symbol": s.get("currencySymbol"),
                        "currency_code": s.get("currencyCode"),
                        "tariff_per_kwh": s.get("tariffPerKwh"),
                        "co2_kg_per_kwh": s.get("co2KgPerKwh"),
                    }
                    for k, v in mapping.items():
                        if v is None or v == "":
                            continue
                        if mode == "postgres":
                            cur.execute(
                                f"INSERT INTO settings (key, value) VALUES ({ph}, {ph}) ON CONFLICT (key) DO NOTHING",
                                (k, str(v)),
                            )
                        else:
                            cur.execute(
                                f"INSERT OR IGNORE INTO settings (key, value) VALUES ({ph}, {ph})",
                                (k, str(v)),
                            )
                seeded_json = 0
                for idx, item in enumerate(snap.get("accounts") or [], start=1):
                    if not isinstance(item, dict):
                        continue
                    key = str(item.get("apiKey") or item.get("api_key") or "").strip()
                    if not key:
                        continue
                    name = str(item.get("name") or f"Plant {idx}").strip() or f"Plant {idx}"
                    item_url = str(item.get("baseUrl") or item.get("base_url") or base_url).strip() or base_url
                    dc_kwp = _parse_optional_float(item.get("dcCapacityKwp") or item.get("dc_capacity_kwp"))
                    raw_site = normalize_site_meta(item.get("siteMeta") or item.get("site_meta"))
                    site_json = json.dumps(raw_site, separators=(",", ":")) if raw_site else None
                    raw_spec = item.get("arraySpec") or item.get("array_spec")
                    spec_val = (str(raw_spec).strip() if raw_spec else None) or format_array_spec(raw_site)
                    cur.execute(
                        f"""
                        INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, array_spec, site_meta)
                        VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                        """,
                        (f"account-{idx}", name, key, item_url, dc_kwp, idx, now_iso, spec_val, site_json),
                    )
                    seeded_json += 1
                if seeded_json > 0:
                    return
        except (ValueError, TypeError):
            pass

    numbered_indices: list[int] = []
    for env_key in os.environ:
        match = re.match(r"^FOXESS_ACCOUNT_(\d+)_KEY$", env_key)
        if match:
            numbered_indices.append(int(match.group(1)))

    seeded = 0
    for idx in sorted(set(numbered_indices)):
        key = os.getenv(f"FOXESS_ACCOUNT_{idx}_KEY", "").strip()
        if not key or key.startswith("your_api_key"):
            continue
        name = os.getenv(f"FOXESS_ACCOUNT_{idx}_NAME", f"Account {idx}").strip() or f"Account {idx}"
        dc_kwp = _parse_optional_float(os.getenv(f"FOXESS_ACCOUNT_{idx}_DC_KWP"))
        cur.execute(
            f"""
            INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (f"account-{idx}", name, key, base_url, dc_kwp, idx, now_iso),
        )
        seeded += 1

    if seeded == 0:
        fallback_key = os.getenv("FOXESS_API_KEY", "").strip()
        if fallback_key and not fallback_key.startswith("your_api_key"):
            dc_kwp = _parse_optional_float(
                os.getenv("FOXESS_DC_KWP") or os.getenv("FOXESS_ACCOUNT_1_DC_KWP")
            )
            name = os.getenv("FOXESS_ACCOUNT_1_NAME", "Primary Account").strip() or "Primary Account"
            cur.execute(
                f"""
                INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at)
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                """,
                ("account-1", name, fallback_key, base_url, dc_kwp, 1, now_iso),
            )

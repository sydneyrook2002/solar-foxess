"""Settings that never change while the app runs. One place to read them, one place to change them."""

from __future__ import annotations

import os

CACHE_TTL_SECONDS = 120
LIVE_CACHE_SECONDS = 240  # FoxESS gets a new reading every 5 minutes; asking more often only spends the daily allowance
DEVICE_METADATA_SECONDS = 3600
RUNNING_ON_RENDER = os.getenv("RENDER", "").lower() == "true"
SESSION_COOKIE_NAME = "solar_session"
SESSION_MAX_AGE_SECONDS = 30 * 24 * 3600

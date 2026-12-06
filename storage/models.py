"""Plain records and defaults shared by the storage modules: the stored plant, default settings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from storage.engine import OWNER_WORKSPACE


DEFAULT_SETTINGS: dict[str, str] = {
    "currency_symbol": "₹",
    "currency_code": "INR",
    "tariff_per_kwh": "8.0",
    "co2_kg_per_kwh": "0.82",
}


@dataclass
class StoredAccount:
    id: str
    name: str
    api_key: str
    base_url: str
    dc_capacity_kwp: float | None
    sort_order: int = 0
    array_spec: str | None = None
    site_meta: dict[str, Any] | None = None
    owner_workspace_id: str = OWNER_WORKSPACE
    primary_sn: str | None = None
    access_role: str = "owner"
    is_primary: bool = False
    # Where the shown details came from: 'owner', 'community' (another user), 'mine' (private to this user) or None.
    site_source: str | None = None
    dc_source: str | None = None
    # For the owner only: details other users suggested that differ from the owner's own and are not yet reviewed.
    suggestion: dict[str, Any] | None = None

    @property
    def can_edit(self) -> bool:
        return self.access_role == "owner"

    @property
    def key_preview(self) -> str:
        if not self.can_edit:
            return "Shared (read-only)"
        if len(self.api_key) <= 6:
            return "****"
        return f"{self.api_key[:4]}...{self.api_key[-4:]}"


def _parse_optional_float(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(str(raw).strip())
        return val if val > 0 else None
    except ValueError:
        return None

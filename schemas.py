"""Request bodies of the API."""

from __future__ import annotations

from typing import Any
from pydantic import BaseModel
from pydantic import Field


class AccountPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    apiKey: str | None = Field(None, min_length=6)
    foxessUsername: str | None = Field(None, min_length=2, max_length=120)
    foxessPassword: str | None = Field(None, min_length=1, max_length=200)
    createIfMissing: bool = False
    forComparison: bool = False
    baseUrl: str = Field("https://www.foxesscloud.com")
    dcCapacityKwp: float | None = Field(None, gt=0)
    arraySpec: str | None = Field(None, max_length=200)
    siteMeta: dict[str, Any] | None = None



class AccountUpdatePayload(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    apiKey: str | None = Field(None, min_length=6)
    foxessUsername: str | None = Field(None, min_length=2, max_length=120)
    foxessPassword: str | None = Field(None, min_length=1, max_length=200)
    createIfMissing: bool = False
    baseUrl: str | None = None
    dcCapacityKwp: float | None = Field(None, gt=0)
    clearDcCapacity: bool = False
    arraySpec: str | None = Field(None, max_length=200)
    clearArraySpec: bool = False
    siteMeta: dict[str, Any] | None = None
    clearSiteMeta: bool = False



class WeatherContribution(BaseModel):
    latitude: float
    longitude: float
    tiltDeg: float | None = None
    facingDeg: float | None = None
    tilted: bool = False
    satellite: bool = False
    hours: list[dict[str, Any]] = Field(default_factory=list, max_length=24 * 70)
    minutely15: list[dict[str, Any]] = Field(default_factory=list, max_length=96 * 70)



class FoxESSLoginPayload(BaseModel):
    username: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)
    baseUrl: str = Field("https://www.foxesscloud.com")
    createIfMissing: bool = False



class LocationResolvePayload(BaseModel):
    query: str = Field(..., min_length=2, max_length=500)



class AccountTestPayload(BaseModel):
    apiKey: str = Field(..., min_length=6)
    baseUrl: str = Field("https://www.foxesscloud.com")



class SettingsPayload(BaseModel):
    currencySymbol: str | None = Field(None, min_length=1, max_length=4)
    currencyCode: str | None = Field(None, min_length=1, max_length=6)
    tariffPerKwh: float | None = Field(None, ge=0)
    co2KgPerKwh: float | None = Field(None, ge=0)



class ConfigImportPayload(BaseModel):
    settings: dict[str, Any] | None = None
    accounts: list[dict[str, Any]] = Field(default_factory=list)
    replace: bool = False



class VaultRestorePayload(BaseModel):
    vault: str = Field(..., min_length=16)



class FoxessWorkspaceAuthPayload(BaseModel):
    username: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)
    remember: bool = True
    createIfMissing: bool = False



class CleaningLogPayload(BaseModel):
    accountId: str = Field(..., min_length=1, max_length=80)
    cleanedDate: str = Field(..., min_length=10, max_length=10)
    note: str | None = Field(None, max_length=160)
    washTime: str = Field("evening", pattern="^(evening|morning)$")



class SuggestionPayload(BaseModel):
    action: str = Field(pattern="^(accept|dismiss)$")


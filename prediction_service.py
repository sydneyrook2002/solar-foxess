"""The prediction log: what the app said (where a plant would finish today, why its line dipped) and, once the day is over, how that turned out.

Predictions are saved as the pages work them out. They are checked when the log is read, from finished days, which come from the
database. No routes.
"""

from __future__ import annotations

import threading
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any

from accounts_store import get_account_or_404
from solar_model.day_forecast import energy
from solar_model.prediction_check import check_finish, check_sky
from solar_model.site import resolve_site_profile
from solar_model.timeutil import SOLAR_TIMEZONE
from storage import get_predictions, log_prediction, save_outcome, workspace_id
from sun import solar_day_final
from weather_client import fetch_hourly_solar_weather
from weather_service import plant_weather_place

SKY_EARLIER_DAYS = 14
VERDICTS = ("cloud", "light", "long", "other")   # shade is a repeating pattern, not something one day can prove or disprove

_written: dict[tuple[Any, ...], Any] = {}        # what has been saved already, so a page reload writes nothing
_lock = threading.Lock()


def _save(account_id: str, day: str, kind: str, slot: int, said: dict[str, Any], replace: bool = False) -> None:
    key = (workspace_id.get(), account_id, day, kind, slot)
    with _lock:
        if key in _written and (not replace or _written[key] == said):
            return
        if log_prediction(account_id, day, kind, slot, said, replace=replace):
            _written[key] = said


def record_finish(account_id: str, sn: str, day: date, readings: list[tuple[int, float]], forecast: dict[str, Any] | None) -> None:
    """The first finish forecast of each clock hour is kept."""
    if not forecast or forecast.get("rest") is None:
        return
    made = round(energy(sorted(readings), 0, forecast["at"]), 2)
    _save(account_id, day.isoformat(), "finish", forecast["at"] // 60,
          {"sn": sn, "at": forecast["at"], "made": made, "rest": forecast["rest"], "give": forecast["give"], "days": forecast["days"],
           # what each view said on its own, so that later it can be seen which was nearer
           "usual": forecast.get("usual"), "model": forecast.get("lineKwh")})


def record_verdicts(account_id: str, sn: str, day: date, drops: list[dict[str, Any]]) -> None:
    """`drops` as solar_model.cloud judged them, in minutes. A stretch is one row, kept up to date while it lasts."""
    live = day == datetime.now(SOLAR_TIMEZONE).date()
    for d in drops:
        if d.get("cause") in VERDICTS:
            _save(account_id, day.isoformat(), "dip", d["from"],
                  {"sn": sn, "cause": d["cause"], "from": d["from"], "to": d["to"], "kw": d.get("kw"), "usual": d.get("usual"),
                   "fell": d.get("fell") or [], "live": live}, replace=True)


def _sunlight(account_id: str, day: date) -> tuple[dict[int, float], list[dict[int, float]]] | None:
    """The satellite's flat sunlight by hour for that day and for each of the days before it. None until the day is behind us (the
    satellite trails by some hours) or when only forecast sunlight is to be had: a forecast cannot say what the sky did."""
    if day >= datetime.now(SOLAR_TIMEZONE).date():
        return None
    acc = get_account_or_404(account_id)
    profile = resolve_site_profile(acc.site_meta, acc.array_spec)
    geo, lat, lon, label = plant_weather_place(profile, {})
    wx = fetch_hourly_solar_weather(geo, day - timedelta(days=SKY_EARLIER_DAYS), day, latitude=lat, longitude=lon, location_label=label,
                                    tilt_deg=profile.get("tiltDeg"), compass_facing_deg=profile.get("facingDeg"))
    if not wx or "Satellite" not in str(wx.get("source")):  # ("Satellite + Forecast" means the forecast covers only today onward)
        return None
    by_day: dict[str, dict[int, float]] = {}
    for row in wx.get("hours") or []:
        if row.get("ghiWm2") is not None:
            by_day.setdefault(row["date"], {})[row["hour"]] = row["ghiWm2"]
    return by_day.get(day.isoformat(), {}), [v for k, v in by_day.items() if k != day.isoformat()]


def _check(row: dict[str, Any], held: dict[Any, Any]) -> dict[str, Any] | None:
    from stops_service import _kw  # stops_service records into this module, so it is imported when needed

    account_id, said, day = row["account_id"], row["said"], date.fromisoformat(row["day"])
    if row["kind"] == "finish":
        key = ("kw", account_id, day)
        if key not in held:
            held[key] = _kw(get_account_or_404(account_id), said["sn"], day)
        return check_finish(said, held[key])
    key = ("sky", account_id, day)
    if key not in held:
        held[key] = _sunlight(account_id, day)
    return check_sky(said["from"], said["to"], *held[key]) if held[key] else None


def summarize(entries: list[dict[str, Any]]) -> dict[str, Any]:
    finish = [e for e in entries if e["kind"] == "finish" and e["outcome"]]
    by_hour = {}
    for hour in sorted({e["slot"] for e in finish}):
        got = [e["outcome"] for e in finish if e["slot"] == hour]
        by_hour[f"{hour:02d}:00"] = {"checked": len(got), "typicalMissKwh": round(median(abs(o["miss"]) for o in got), 2), "withinRange": sum(bool(o["within"]) for o in got)}
    sun: dict[str, dict[str, int]] = {}
    for e in entries:
        if e["kind"] == "dip" and e["outcome"]:
            counts = sun.setdefault(e["said"]["cause"], {})
            counts[e["outcome"]["sun"]] = counts.get(e["outcome"]["sun"], 0) + 1
    return {"finish": {"checked": len(finish), "withinRange": sum(bool(e["outcome"]["within"]) for e in finish), "byHour": by_hour},
            "dipsAgainstSatellite": sun, "waiting": sum(e["outcome"] is None for e in entries),
            "howToRead": "Finish: miss is predicted minus made (kWh). Dips: 'less' means the satellite also saw under 90% of a bright day's sunlight; "
                         "it misses small clouds, so 'normal' does not prove there was none."}


def predictions_data(days: int = 7) -> dict[str, Any]:
    """The last `days` days of predictions, checking any whose day has finished since they were last read."""
    since = datetime.now(SOLAR_TIMEZONE).date() - timedelta(days=days - 1)
    entries = get_predictions(since.isoformat())
    names: dict[str, str] = {}
    held: dict[Any, Any] = {}
    now = datetime.now(SOLAR_TIMEZONE).timestamp()
    for row in entries:
        if row["account_id"] not in names:
            try:
                names[row["account_id"]] = get_account_or_404(row["account_id"]).name
            except Exception:
                names[row["account_id"]] = row["account_id"]
        row["plant"] = names[row["account_id"]]
        if row["outcome"] is None and now >= solar_day_final(row["day"]):
            try:
                row["outcome"] = _check(row, held)
            except Exception:
                row["outcome"] = None  # tried again next time
            if row["outcome"] is not None:
                save_outcome(row, row["outcome"])
        row["said"].pop("sn", None)
    return {"since": since.isoformat(), "summary": summarize(entries), "predictions": entries}

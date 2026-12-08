"""What one FoxESS call asked for, and whether asking was a waste.

Only a finished day or period can be wasted: it cannot change, so once FoxESS has given it to us there is nothing to gain by asking
again. Pure functions: figures in, figures out.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from solar_model.timeutil import SOLAR_TIMEZONE


def asked_for(op: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str, str]:
    """(inverter, day or period, readings wanted) of a call; "" for what the call does not say."""
    given = dict(zip(("sn", "day_iso"), args)) if op == "get_fault_history" else dict(kwargs)
    sn = str(given.get("sn") or (args[0] if args and isinstance(args[0], str) else ""))
    period, names = "", given.get("variables")
    if op == "get_history_data" and given.get("begin_ms") is not None:
        period = datetime.fromtimestamp(given["begin_ms"] / 1000, SOLAR_TIMEZONE).date().isoformat()
    elif op == "get_report" and given.get("year"):
        parts = {"year": 1, "month": 2, "day": 3}.get(given.get("dimension"), 3)
        period = "-".join(f"{int(v or 1):02d}" for v in (given["year"], given.get("month"), given.get("day"))[:parts])
    elif op == "get_fault_history":
        period = str(given.get("day_iso") or "")
    return sn, period, ",".join(sorted(names or []))


def came_empty(op: str, result: Any) -> bool:
    """A day's readings with nothing in them: not kept for a recent day, so asking again is a retry and not a waste."""
    if op != "get_history_data" or not isinstance(result, list):
        return False
    return not any(s.get("data") for item in result for s in item.get("datas", []))


def why_again(row: dict[str, Any], earlier: list[dict[str, Any]]) -> str:
    """"" for today's readings; else new, retry (the last tries brought nothing), late (readings reached FoxESS late),
    more (readings not asked for before) or wasted. `earlier`: past-day rows of the same plant and inverter whose period
    starts with this one's (so a month also sees its days)."""
    if not row["past"]:
        return ""
    same = [e for e in earlier if e["op"] == row["op"] and e["period"] == row["period"]]
    if not same:
        return "new"
    good = [e for e in same if e["ok"] and not e["empty"]]
    if not good:
        return "retry"
    last = max(e["at"] for e in good)
    if row["note"] == "late" or any(e["note"] == "late" and e["at"] > last for e in earlier):
        return "late"
    had = {name for e in good for name in e["vars"].split(",")}
    return "more" if set(row["vars"].split(",")) - had else "wasted"

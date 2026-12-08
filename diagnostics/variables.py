"""Which inverter variables the diagnostics ask FoxESS for."""

from __future__ import annotations

from typing import Any


DIAGNOSTIC_VARIABLES = [
    "pvPower",
    "pv1Power",
    "pv1Volt",
    "pv1Current",
    "generationPower",
    "RVolt",
    "RCurrent",
    "RFreq",
    "invTemperation",
    "boostTemperation",
    "ambientTemperation",
    "runningState",
]


# Every reading any screen or check uses. When FoxESS has to be asked about a day at all, it is asked for all of these in that one call, so
# the next screen finds them already here instead of asking again.
HISTORY_VARIABLES = list(dict.fromkeys([
    *DIAGNOSTIC_VARIABLES, "generation", "RPower",
    *[f"pv{index}{metric}" for index in (1, 2, 3) for metric in ("Volt", "Current", "Power")],
]))


EVIDENCE_VARIABLES = {
    **{f"pv{index}{metric}": (unit, f"PV{index} {label}")
       for index in range(1, 25) for metric, unit, label in
       [("Volt", "V", "voltage"), ("Current", "A", "current"), ("Power", "kW", "power")]},
    **{f"{phase}{metric}": (unit, f"Phase {phase} {label}")
       for phase in "RST" for metric, unit, label in
       [("Volt", "V", "voltage"), ("Current", "A", "current"), ("Freq", "Hz", "frequency"), ("Power", "kW", "power")]},
}


def diagnostic_variables(metrics: dict[str, Any]) -> list[str]:
    optional = [
        key for key in EVIDENCE_VARIABLES
        if key in metrics and isinstance(metrics[key].get("value"), (int, float))
        and metrics[key]["value"] != 0
    ]
    # Ask for all three electrical readings on a string confirmed by any one channel.
    strings = {key[:next(index for index, char in enumerate(key[2:], 2) if not char.isdigit())]
               for key in optional if key.startswith("pv")}
    phases = {key[0] for key in optional if key[0] in "RST"}
    channels = [key for key in EVIDENCE_VARIABLES
                if key[0] in phases or any(key == string + suffix for string in strings for suffix in ("Volt", "Current", "Power"))]
    return list(dict.fromkeys([*DIAGNOSTIC_VARIABLES, *optional, *channels]))

"""Sun position, clear-sky sunlight and sunlight on a tilted roof, from first principles (no data, no network).

Used to tell how cloudy a sky really was (measured sunlight against what a clear sky would give) and to ask what roof angle would
have produced a plant's real output. Hour values from the weather service are labelled by the hour's END, so callers pass the
middle of the hour: label 11 means 10:00 to 11:00 and the middle is 10.5.
"""

from __future__ import annotations

from functools import lru_cache

import math
from datetime import date

SOLAR_CONSTANT_WM2 = 1361.0
# The clear-sky model is good to a few percent; anything within this of clear counts as clear.
CLEAR_SKY_TOLERANCE = 0.05
# Below this much clear-sky sunlight (dawn, dusk) the ratio is dominated by model error, so no cloud figure is given.
MIN_CLEAR_SKY_WM2 = 60.0
IST_MERIDIAN_DEG = 82.5


def _declination_and_eot(day: date) -> tuple[float, float]:
    """Sun's declination (radians) and the equation of time (minutes) for a date (Spencer's series)."""
    b = 2 * math.pi * (day.timetuple().tm_yday - 1) / 365.0
    decl = (0.006918 - 0.399912 * math.cos(b) + 0.070257 * math.sin(b) - 0.006758 * math.cos(2 * b)
            + 0.000907 * math.sin(2 * b) - 0.002697 * math.cos(3 * b) + 0.00148 * math.sin(3 * b))
    eot = 229.18 * (0.000075 + 0.001868 * math.cos(b) - 0.032077 * math.sin(b) - 0.014615 * math.cos(2 * b) - 0.04089 * math.sin(2 * b))
    return decl, eot


@lru_cache(maxsize=60000)  # asked for the same moments over and over: every roof angle, every screen
def sun_position(lat: float, lon: float, day: date, clock_hour_ist: float) -> tuple[float, float]:
    """(cosine of the zenith angle, sun azimuth in compass degrees: 0 north, 90 east, 180 south) at a local (IST) clock time."""
    decl, eot = _declination_and_eot(day)
    solar_hour = clock_hour_ist + (lon - IST_MERIDIAN_DEG) * 4.0 / 60.0 + eot / 60.0
    hour_angle = math.radians(15.0 * (solar_hour - 12.0))
    phi = math.radians(lat)
    cos_z = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(hour_angle)
    cos_z = max(-1.0, min(1.0, cos_z))
    sin_z = math.sqrt(max(0.0, 1.0 - cos_z * cos_z))
    if sin_z < 1e-6:
        return cos_z, 180.0
    cos_az = (math.sin(decl) - cos_z * math.sin(phi)) / (sin_z * math.cos(phi))
    az = math.degrees(math.acos(max(-1.0, min(1.0, cos_az))))
    return cos_z, (az if hour_angle <= 0 else 360.0 - az)  # morning: sun in the east half


def clear_sky_ghi(cos_zenith: float) -> float:
    """Horizontal sunlight (W/m2) under a clear sky (Haurwitz). Zero with the sun below about 3 degrees."""
    if cos_zenith <= 0.05:
        return 0.0
    return 1098.0 * cos_zenith * math.exp(-0.059 / cos_zenith)


def sky_cover_pct(ghi_wm2: float | None, lat: float, lon: float, day: date, hour_label: int) -> int | None:
    """How much of the clear-sky sunlight was missing in this hour, as a percentage (0 clear, 100 dark).

    From measured sunlight, so it agrees with the sunlight shown beside it; the forecast model's own cloud figure can say 90% cloud
    in an hour whose sunlight equals a clear sky. None when the sun is too low for the ratio to mean anything."""
    if ghi_wm2 is None:
        return None
    cos_z, _ = sun_position(lat, lon, day, hour_label - 0.5)
    clear = clear_sky_ghi(cos_z)
    if clear < MIN_CLEAR_SKY_WM2:
        return None
    index = max(0.0, ghi_wm2) / clear
    if index >= 1.0 - CLEAR_SKY_TOLERANCE:
        return 0
    return int(round(100.0 * (1.0 - index)))


def _diffuse_fraction(kt: float) -> float:
    """Share of horizontal sunlight that is scattered (Erbs), from the clearness index kt."""
    if kt <= 0.22:
        return 1.0 - 0.09 * kt
    if kt <= 0.80:
        return 0.9511 - 0.1604 * kt + 4.388 * kt ** 2 - 16.638 * kt ** 3 + 12.336 * kt ** 4
    return 0.165


def tilted_irradiance(ghi_wm2: float, lat: float, lon: float, day: date, hour_label: int, tilt_deg: float, facing_deg: float) -> float:
    """Sunlight (W/m2) on a roof tilted `tilt_deg` and facing `facing_deg` (compass, 180 = south), from horizontal sunlight alone.

    Splits the horizontal sunlight into direct and scattered with Erbs' relation, then adds the direct part by the angle to the sun,
    the scattered part evenly from the sky dome and a little reflected from the ground (isotropic sky model)."""
    cos_z, sun_az = sun_position(lat, lon, day, hour_label - 0.5)
    if ghi_wm2 <= 0 or cos_z <= 0.05:
        return 0.0
    extraterrestrial = SOLAR_CONSTANT_WM2 * (1.0 + 0.033 * math.cos(2 * math.pi * day.timetuple().tm_yday / 365.0)) * cos_z
    kt = max(0.0, min(1.2, ghi_wm2 / extraterrestrial)) if extraterrestrial > 1 else 0.0
    diffuse = ghi_wm2 * _diffuse_fraction(min(kt, 1.0))
    direct_horizontal = max(0.0, ghi_wm2 - diffuse)
    beam_normal = direct_horizontal / cos_z
    tilt = math.radians(tilt_deg)
    cos_incidence = (cos_z * math.cos(tilt)
                     + math.sqrt(max(0.0, 1.0 - cos_z * cos_z)) * math.sin(tilt) * math.cos(math.radians(sun_az - facing_deg)))
    beam = beam_normal * max(0.0, cos_incidence)
    sky = diffuse * (1.0 + math.cos(tilt)) / 2.0
    ground = ghi_wm2 * 0.2 * (1.0 - math.cos(tilt)) / 2.0
    return beam + sky + ground


IAM_B0 = 0.05          # ASHRAE incidence-angle constant for glass-fronted modules
DIFFUSE_OPTICAL = 0.96  # scattered and ground-reflected light arrives from all angles: a roughly constant small loss


def optical_factor(ghi_wm2: float, lat: float, lon: float, day: date, hour_label: int, tilt_deg: float, facing_deg: float) -> float:
    """Share of the sunlight on the roof that gets into the cells after reflection at the glass (1.0 means none lost).

    Direct light is reflected more the lower the sun is over the panel (ASHRAE: 1 - b0 (1/cos - 1)); a flat roof sees the sun at a steep
    angle for much of the day, so it loses the most in the morning and evening. The scattered part loses a roughly constant few percent."""
    cos_z, sun_az = sun_position(lat, lon, day, hour_label - 0.5)
    if ghi_wm2 <= 0 or cos_z <= 0.05:
        return 1.0
    extraterrestrial = SOLAR_CONSTANT_WM2 * (1.0 + 0.033 * math.cos(2 * math.pi * day.timetuple().tm_yday / 365.0)) * cos_z
    kt = max(0.0, min(1.2, ghi_wm2 / extraterrestrial)) if extraterrestrial > 1 else 0.0
    diffuse = ghi_wm2 * _diffuse_fraction(min(kt, 1.0))
    beam_normal = max(0.0, ghi_wm2 - diffuse) / cos_z
    tilt = math.radians(tilt_deg)
    cos_inc = (cos_z * math.cos(tilt)
               + math.sqrt(max(0.0, 1.0 - cos_z * cos_z)) * math.sin(tilt) * math.cos(math.radians(sun_az - facing_deg)))
    beam = beam_normal * max(0.0, cos_inc)
    scattered = diffuse * (1.0 + math.cos(tilt)) / 2.0 + ghi_wm2 * 0.2 * (1.0 - math.cos(tilt)) / 2.0
    total = beam + scattered
    if total <= 0:
        return 1.0
    iam = max(0.0, 1.0 - IAM_B0 * (1.0 / max(cos_inc, 0.05) - 1.0)) if cos_inc > 0 else 0.0
    return (beam * iam + scattered * DIFFUSE_OPTICAL) / total

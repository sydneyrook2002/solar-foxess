// Roof tilt from the mounting frame: how much one edge of the array is raised over the length of the array up the slope.
//   sin(tilt) = (high edge - low edge) / length up the slope
// The data cannot tell a 5 degree roof from a 15 degree one at this latitude (the energy is nearly the same), so the tilt is best
// taken from a measurement. This turns edge heights and the panel layout into a tilt, with no data needed.

const FT = 0.3048;
// A 610 W bifacial module is about 2.38 m x 1.13 m. The long side is the one that matters; the owner can override it.
export const PANEL_LONG_M = 2.38;
export const PANEL_SHORT_M = 1.13;

export const SLOPE_STEP_PRESETS = [
  { id: 'flat', max: 2 },
  { id: 'low', max: 11 },
  { id: 'medium', max: 20 },
  { id: 'steep', max: 90 },
];

/**
 * @param lowFt   height of the low edge of the frame in feet
 * @param highFt  height of the high edge in feet
 * @param rows    panels stacked up the slope (the "2" in 2 x 3)
 * @param longSideUpSlope true when each panel's long side runs up the slope (portrait)
 * @returns {{tiltDeg:number, slopeM:number, dropM:number}|null} null when the numbers cannot give a tilt
 */
export function tiltFromFrame({ lowFt, highFt, rows, longSideUpSlope = true, panelLongM = PANEL_LONG_M, panelShortM = PANEL_SHORT_M }) {
  if ([lowFt, highFt, rows].some((v) => v === '' || v == null)) return null;   // Number('') is 0: an empty box is not a measurement
  const low = Number(lowFt);
  const high = Number(highFt);
  const n = Number(rows);
  if (![low, high, n].every(Number.isFinite) || n < 1 || low < 0 || high < low) return null;
  const slopeM = n * (longSideUpSlope ? panelLongM : panelShortM);
  const dropM = (high - low) * FT;
  if (!(slopeM > 0) || dropM > slopeM) return null;
  const tiltDeg = (Math.asin(dropM / slopeM) * 180) / Math.PI;
  return { tiltDeg: Math.round(tiltDeg * 10) / 10, slopeM: Math.round(slopeM * 100) / 100, dropM: Math.round(dropM * 100) / 100 };
}

export function presetForTilt(tiltDeg) {
  const t = Number(tiltDeg);
  if (!Number.isFinite(t) || t < 0) return null;
  return SLOPE_STEP_PRESETS.find((p) => t <= p.max)?.id ?? null;
}

// How far apart entered and measured tilt must be before the page says anything (the model barely notices less).
export const TILT_HINT_GAP_DEG = 3;

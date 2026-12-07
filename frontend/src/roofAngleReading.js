// What the hour-by-hour roof check says about direction, shared by the Shade card and the findings.
// Shade can only LOWER output. Hours far ABOVE what the sunlight model gives a roof facing as entered cannot come from shade: they say the roof
// does not face (or tilt) the way Settings says. That is judged on the share of the MODEL (pctOfModel), never on medianPct, which is
// measured against the plant's own average hour and goes high simply because other hours are low.
export const ABOVE_PCT = 130;
// Rooftop frames here lean a few degrees. A "best fit" steeper than this is the curve-fit soaking up shade, not a roof anyone built.
export const MAX_BELIEVABLE_TILT = 30;

export function aboveModel(orient) {
  const hours = (orient?.hourProfile?.hours || []).filter((h) => h.pctOfModel >= ABOVE_PCT && h.kwDays >= 5);
  if (hours.length < 2) return null;
  const hs = hours.map((h) => h.hour);
  return { from: Math.min(...hs) - 1, to: Math.max(...hs), min: Math.min(...hours.map((h) => h.pctOfModel)), max: Math.max(...hours.map((h) => h.pctOfModel)) };
}

// Another roof angle worth telling the owner about: the entered one does not explain the output, the other one does, and it could really be built.
export function believableFit(orient) {
  const best = orient?.best;
  return best && orient.verdict === 'mismatch' && orient.angleFits && best.tiltDeg <= MAX_BELIEVABLE_TILT ? best : null;
}

const EIGHT = ['north', 'north-east', 'east', 'south-east', 'south', 'south-west', 'west', 'north-west'];
export const facingWords = (deg) => EIGHT[Math.round((((deg % 360) + 360) % 360) / 45) % 8];

export function directionSentence(orient) {
  const a = aboveModel(orient);
  if (!a) return null;
  const pad = (n) => String(n).padStart(2, '0');
  const fit = believableFit(orient);
  const best = fit ? ` The output fits better with the panels facing ${facingWords(fit.facingDeg)} (${Math.round(fit.facingDeg)}°), tilted ${Math.round(fit.tiltDeg)}°.` : '';
  return `From ${pad(a.from)}:00 to ${pad(a.to)}:00 it makes ${Math.round(a.min)}% to ${Math.round(a.max)}% of what the model gives a roof as entered. Shade cannot do that, so the direction or tilt in Settings may be off, and the low hours may be part of the same mismatch rather than a shadow.${best}`;
}

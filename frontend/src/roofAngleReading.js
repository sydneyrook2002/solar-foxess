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

// A big shortfall on one side of the day while the other side gets close to the model. Too few or too small panels, or a limit on the
// inverter, would hold both sides down, so this shape fits something blocking the sun on the weak side. Only on low roofs: a steep roof
// facing another way can make the same shape.
export function oneSidedShortfall(orient) {
  const hours = (orient?.hourProfile?.hours || []).filter((h) => h.realKw != null && h.modelKw > 0);
  const tilt = orient?.entered?.tiltDeg;
  if (tilt == null || tilt > 15) return null;
  const share = (list) => (list.length >= 2 ? (100 * list.reduce((t, h) => t + h.realKw, 0)) / list.reduce((t, h) => t + h.modelKw, 0) : null);
  const am = hours.filter((h) => h.hour <= 12); const pm = hours.filter((h) => h.hour >= 14);   // `hour` is the hour the reading ends at
  const morning = share(am); const afternoon = share(pm);
  if (morning == null || afternoon == null || Math.abs(morning - afternoon) < 25 || share(hours) >= 75) return null;
  const weakMorning = morning < afternoon;
  const best = (weakMorning ? pm : am).reduce((a, h) => (h.pctOfModel > a.pctOfModel ? h : a));
  if (best.pctOfModel < 85) return null;
  return { side: weakMorning ? 'morning' : 'afternoon', morning: Math.round(morning), afternoon: Math.round(afternoon), best };
}

// The two explanations left for that shape, in the words used everywhere on the page.
export function twoCauses(shade) {
  return `Two things could explain it. 1) Shade in the ${shade.side}, which the readings fit best: mornings make ${shade.morning}% of what the sun should give and afternoons ${shade.afternoon}%. 2) A roof that is not as entered, for example panels on two slopes.`;
}

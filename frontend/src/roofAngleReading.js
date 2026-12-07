// What the hour-by-hour roof check says about direction, shared by the Shade card and the findings.
// Shade can only LOWER output. Hours far ABOVE what the sunlight model gives a roof facing as entered cannot come from shade: they say the roof
// does not face (or tilt) the way Settings says, and then the low hours are most likely part of the same wrong angle, not a shadow.
export const ABOVE_PCT = 130;

export function aboveModel(orient) {
  const hours = (orient?.hourProfile?.hours || []).filter((h) => h.medianPct >= ABOVE_PCT && h.days >= 5);
  if (hours.length < 2) return null;
  const hs = hours.map((h) => h.hour);
  return { from: Math.min(...hs) - 1, to: Math.max(...hs), min: Math.min(...hours.map((h) => h.medianPct)), max: Math.max(...hours.map((h) => h.medianPct)) };
}

export function directionSentence(orient) {
  const a = aboveModel(orient);
  if (!a) return null;
  const pad = (n) => String(n).padStart(2, '0');
  const best = orient.best ? ` The output fits best with the panels facing ${Math.round(orient.best.facingDeg)}°, tilted ${Math.round(orient.best.tiltDeg)}°.` : '';
  return `From ${pad(a.from)}:00 to ${pad(a.to)}:00 it makes ${Math.round(a.min)}% to ${Math.round(a.max)}% of what the model gives a roof as entered. Shade cannot do that, so the direction or tilt in Settings may be off, and the low hours may be part of the same mismatch rather than a shadow. If the whole day is also far below the model, check the panel count and kWp first: direction alone cannot explain that.${best}`;
}

// How far to trust this plant's verdicts. It is a plain count of what the plant has: details that are verified and
// enough finished days of output set against the measured sunlight. It does NOT wait for the plant's own sunny days: a plant with
// shade or a fault never reaches them, and the sunlight model is the anchor, not the plant's own best. More days raise it on its own.
import { oneSidedShortfall } from './roofAngleReading';

const SOLID_DAYS = 10;
const DAY_FLOOR_CUF = 0.17;

export function clearDayCount(series = [], kwp) {
  const days = series.filter((r) => !r.partial && r.kwh > 0).map((r) => r.kwh);
  if (!days.length || !(kwp > 0)) return { clear: 0, days: days.length };
  const best = Math.max(...days);
  const cutoff = Math.max(DAY_FLOOR_CUF * kwp * 24, 0.88 * best);
  return { clear: days.filter((k) => k >= cutoff).length, days: days.length };
}

export function plantConfidence({ account = {}, weather, series = [], orient = null }) {
  const meta = account.siteMeta || {};
  const kwp = Number(account.dcCapacityKwp) || 0;
  const { clear, days } = clearDayCount(series, kwp);
  const fromOthers = account.siteSource === 'community' || account.dcSource === 'community';
  const hasSize = kwp > 0;
  const hasPlace = meta.latitude != null && meta.longitude != null;
  const hasAim = meta.facingDeg != null && meta.tiltDeg != null;
  const sunlight = !!weather?.available;
  const steps = [];
  if (!hasSize) steps.push('enter the panel size');
  if (!hasPlace) steps.push('pin the location');
  if (hasPlace && !hasAim) steps.push('set the direction and tilt');
  if (fromOthers) steps.push("get the owner to confirm the plant's details");
  if (hasSize && days < SOLID_DAYS) steps.push(`more finished days make the hour-by-hour checks firmer (${days} so far, ${SOLID_DAYS} make it solid)`);
  if (hasPlace && !sunlight) steps.push('sunlight data has not arrived');
  let level = 'fair';
  if (!hasSize || !hasPlace || days < 3) level = 'early';
  else if (!fromOthers && hasAim && sunlight && days >= SOLID_DAYS) level = 'solid';
  const label = { early: 'Early read', fair: 'Fair confidence', solid: 'Solid confidence' }[level];
  const basis = hasSize ? `${days} finished day${days === 1 ? '' : 's'} compared with the measured sunlight` : 'panel size not set';
  // Details from someone else AND output that does not fit the roof angle entered: the model's inputs are in doubt, so every verdict built on
  // them is provisional until the owner confirms the roof direction, tilt and panel count.
  const provisional = fromOthers && orient?.verdict === 'mismatch';
  return { level, label, basis, steps, clear, days, provisional, shade: oneSidedShortfall(orient) };
}

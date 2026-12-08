// Facts the comparison and plant pages share: logged power cuts, plants that stopped reporting, and the dates being looked at.
const IST = 19_800_000;
const MIN = 60_000;

// 'No utility' is the inverter saying the grid itself was off.
export const isPowerCut = (e) => /utility|mains|power cut/i.test(`${e?.message || ''} ${e?.code || ''}`);

// The logged cut that explains a reading at `ts`. Readings come every five minutes, so a drop shows within about six minutes of the cut,
// and the return of power can show a while later.
export function cutNear(faults, ts, { before = 6, after = 5 } = {}) {
  return (faults || []).find((e) => isPowerCut(e) && e.timestamp >= ts - before * MIN && e.timestamp <= ts + after * MIN) || null;
}

const clock = (ts) => new Date(ts + IST).toISOString().slice(11, 16);
const dayName = (ts) => new Date(ts + IST).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
export const whenWords = (ts) => `${dayName(ts)} ${clock(ts)}`;

// "7 Dec to 8 Dec, up to 09:42"
export function periodWords(window) {
  if (!window?.beginMs || !window?.endMs) return '';
  const last = window.endMs - MIN;
  const days = dayName(window.beginMs) === dayName(last) ? dayName(last) : `${dayName(window.beginMs)} to ${dayName(last)}`;
  return clock(window.endMs) >= '23:00' || clock(window.endMs) === '00:00' ? days : `${days}, up to ${clock(window.endMs)}`;
}

// Plants whose readings stop well before the others': name -> time of the last reading (null when there is none at all).
export function silentPlants(diag) {
  const names = Object.keys(diag?.plants || {});
  const last = Object.fromEntries(names.map((n) => {
    const row = [...(diag.waveform || [])].reverse().find((w) => w[`${n}__pvPower`] != null || w[`${n}__generationPower`] != null);
    return [n, row?.ts ?? null];
  }));
  const newest = Math.max(0, ...Object.values(last).filter(Boolean));
  return Object.fromEntries(names.filter((n) => newest && (last[n] == null || newest - last[n] > 120 * MIN)).map((n) => [n, last[n]]));
}

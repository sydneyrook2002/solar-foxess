import { useEffect, useState } from 'react';
import { isDaylightIST } from './solarTime';

// Which plants a refresh is about to change, so their cards can be dimmed while it is in flight.
const lastReportMs = (a) => Date.parse(`${String(a.devices?.[0]?.lastUpdateTime || '').replace(/ IST.*$/, '').replace(' ', 'T')}+05:30`);

// A forced refresh re-reads every plant. A scheduled one only re-reads plants whose next five-minute report is due.
export function plantsBeingRead(accounts, forced, now = Date.now()) {
  const due = (a) => { const age = now - lastReportMs(a); return age >= 320_000 && age < 15 * 60_000; };
  return new Set((accounts || []).filter((a) => forced || due(a)).map((a) => a.id));
}

// "Updated 2 min ago · next ~12:05", from the time of the inverter's own last report.
export function reportLine(stamp, now = Date.now()) {
  const last = lastReportMs({ devices: [{ lastUpdateTime: stamp }] });
  if (!Number.isFinite(last)) return null;
  const clock = (ms) => new Date(ms + 19_800_000).toISOString().slice(11, 16);
  const mins = Math.max(0, Math.floor((now - last) / 60_000));
  if (mins >= 60) {
    const day = new Date(last + 19_800_000).toISOString();
    const today = day.slice(0, 10) === new Date(now + 19_800_000).toISOString().slice(0, 10);
    return `Last report ${today ? '' : `${day.slice(8, 10)}/${day.slice(5, 7)} `}${clock(last)}`;
  }
  const ago = mins < 1 ? 'Updated just now' : `Updated ${mins} min ago`;
  if (mins >= 15 || !isDaylightIST()) return ago;
  const due = last + 330_000;
  return due > now ? `${ago} · next ~${clock(due)}` : `${ago} · next one due`;
}

// Redraws the "min ago" wording as time passes.
export function useNow(every = 15_000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), every); return () => clearInterval(t); }, [every]);
  return now;
}

// Long enough to be seen when the answer comes back almost at once.
export const MIN_DIM_MS = 700;

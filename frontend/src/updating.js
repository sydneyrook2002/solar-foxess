// Which plants a refresh is about to change, so their cards can be dimmed while it is in flight.
const lastReportMs = (a) => Date.parse(`${String(a.devices?.[0]?.lastUpdateTime || '').replace(/ IST.*$/, '').replace(' ', 'T')}+05:30`);

// A forced refresh re-reads every plant. A scheduled one only re-reads plants whose next five-minute report is due.
export function plantsBeingRead(accounts, forced, now = Date.now()) {
  const due = (a) => { const age = now - lastReportMs(a); return age >= 320_000 && age < 15 * 60_000; };
  return new Set((accounts || []).filter((a) => forced || due(a)).map((a) => a.id));
}

// Long enough to be seen when the answer comes back almost at once.
export const MIN_DIM_MS = 700;

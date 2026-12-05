const INDIA_OFFSET = '+05:30';
const INDIA_OFFSET_MS = 330 * 60_000;

const axisFormat = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});

export function formatSolarTime(timestamp) {
  return axisFormat.format(timestamp);
}

export function toSolarDatetimeInput(date) {
  return new Date(date.getTime() + INDIA_OFFSET_MS).toISOString().slice(0, 16);
}

const clockFormat = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit', hour12: true,
});

export function formatSolarClock(timestamp) {
  return clockFormat.format(timestamp);
}

export function solarDayWindow(now, offset = 0) {
  const localDay = toSolarDatetimeInput(new Date(now)).slice(0, 10);
  const midnight = Date.parse(localDay + 'T00:00:00' + INDIA_OFFSET);
  const day = 24 * 60 * 60_000;
  return { begin: midnight + offset * day, end: offset < 0 ? midnight + (offset + 1) * day : now };
}

export function solarDateWindow(dateStr, now = Date.now()) {
  const todayStr = toSolarDatetimeInput(new Date(now)).slice(0, 10);
  const day = /^\d{4}-\d{2}-\d{2}$/.test(dateStr || '') ? dateStr : todayStr;
  const begin = Date.parse(day + 'T00:00:00' + INDIA_OFFSET);
  const nextMidnight = begin + 24 * 60 * 60_000;
  return { begin, end: day === todayStr ? Math.min(now, nextMidnight) : nextMidnight };
}

export function shiftSolarDate(dateStr, deltaDays) {
  const base = Date.parse(dateStr + 'T12:00:00Z');
  if (!Number.isFinite(base)) return dateStr;
  return new Date(base + deltaDays * 86_400_000).toISOString().slice(0, 10);
}

export function parseSolarTimestamp(value) {
  if (typeof value !== 'string' || value.length < 19) return NaN;
  const offset = value.match(/([+-]\d{2}):?(\d{2})$/);
  const zone = offset ? `${offset[1]}:${offset[2]}` : value.endsWith('Z') ? 'Z' : INDIA_OFFSET;
  return Date.parse(value.slice(0, 19).replace(' ', 'T') + zone);
}

export function historyLine(rows, readValue) {
  return rows.flatMap((row, index) => {
    const point = [row.timestamp, readValue(row) ?? null];
    const previous = rows[index - 1];
    if (previous && row.timestamp - previous.timestamp > 10 * 60_000) {
      return [[previous.timestamp + 5 * 60_000, null], point];
    }
    return [point];
  });
}

// Between 05:00 and 20:00 IST the inverters can still be making power. Outside it the day is over and nothing changes, so
// the app should not keep re-fetching.
export function isDaylightIST(now = Date.now()) {
  const h = new Date(now + INDIA_OFFSET_MS).getUTCHours();
  return h >= 5 && h < 20;
}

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

// The working day follows the sun: from half an hour before sunrise to an hour and a half after sunset, worked out by the server
// from the plants' location and sent with the overview. Until that arrives, a safe fixed window (06:00 to 19:30 IST) is used.
let dayWindow = [6, 19.5];
export function setDayWindow(w) {
  if (w && Number.isFinite(w.startHour) && Number.isFinite(w.endHour) && w.startHour < w.endHour) dayWindow = [w.startHour, w.endHour];
}
export function isDaylightIST(now = Date.now()) {
  const d = new Date(now + INDIA_OFFSET_MS);
  const hour = d.getUTCHours() + d.getUTCMinutes() / 60;
  return hour >= dayWindow[0] && hour < dayWindow[1];
}

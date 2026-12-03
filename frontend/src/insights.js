import { toSolarDatetimeInput } from './solarTime.js';

const FIVE_MINUTES = 5 * 60_000;

export function readingNumber(value) {
  if (typeof value !== 'number' && (typeof value !== 'string' || !value.trim())) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function nearestReading(rows, timestamp, key = 'timestamp') {
  if (!rows.length || !Number.isFinite(timestamp)) return -1;
  let left = 0;
  let right = rows.length - 1;
  while (left < right) {
    const middle = (left + right) >> 1;
    if (rows[middle][key] < timestamp) left = middle + 1;
    else right = middle;
  }
  if (left > 0 && timestamp - rows[left - 1][key] < rows[left][key] - timestamp) return left - 1;
  return left;
}

export function peakReading(rows, read) {
  return rows.reduce((peak, row) => {
    const value = readingNumber(read(row));
    return value !== null && (!peak || value > peak.value) ? { row, value } : peak;
  }, null);
}

export function matchedHourlyGaps(waveform, names, peer, reference) {
  if (!peer || !reference || peer === reference) return [];
  const hours = new Map();
  let previous = null;

  for (const row of waveform) {
    if (row.period === 'night') {
      previous = null;
      continue;
    }
    const powers = names.map((name) => readingNumber(row[`${name}__generationPower`]));
    if (previous && row.ts - previous.row.ts === FIVE_MINUTES) {
      const key = toSolarDatetimeInput(new Date(previous.row.ts)).slice(0, 13);
      const hour = hours.get(key) || {
        start: previous.row.ts, end: row.ts, peerKwh: 0, referenceKwh: 0, intervals: 0, possible: 0,
        timestamps: new Set(), representativeAt: null, widestPowerGap: -1,
      };
      hour.possible++;
      if (powers.every((power) => power !== null && power >= 0) && previous.powers.every((power) => power !== null && power >= 0)) {
        const peerPower = readingNumber(row[`${peer}__generationPower`]);
        const refPower = readingNumber(row[`${reference}__generationPower`]);
        const priorPeerPower = readingNumber(previous.row[`${peer}__generationPower`]);
        const priorRefPower = readingNumber(previous.row[`${reference}__generationPower`]);
        hour.intervals++;
        hour.timestamps.add(previous.row.ts);
        hour.timestamps.add(row.ts);
        hour.peerKwh += (peerPower + priorPeerPower) * 5 / 120;
        hour.referenceKwh += (refPower + priorRefPower) * 5 / 120;
        for (const [timestamp, gap] of [
          [previous.row.ts, Math.abs(priorRefPower - priorPeerPower)],
          [row.ts, Math.abs(refPower - peerPower)],
        ]) {
          if (gap > hour.widestPowerGap) {
            hour.representativeAt = timestamp;
            hour.widestPowerGap = gap;
          }
        }
      }
      hour.end = row.ts;
      hours.set(key, hour);
    }
    previous = { row, powers };
  }
  return Array.from(hours.values(), (hour) => ({
    ...hour,
    gapKwh: hour.intervals ? hour.referenceKwh - hour.peerKwh : null,
  }));
}

export function pairedReadings(waveform, window, peer, reference, field, usable = () => true) {
  if (!window) return null;
  let count = 0;
  let peerTotal = 0;
  let referenceTotal = 0;
  for (const row of waveform) {
    if (!window.timestamps.has(row.ts)) continue;
    const first = readingNumber(row[`${peer}__${field}`]);
    const second = readingNumber(row[`${reference}__${field}`]);
    if (first === null || second === null || !usable(first, second)) continue;
    peerTotal += first;
    referenceTotal += second;
    count++;
  }
  return count ? { peer: peerTotal / count, reference: referenceTotal / count, count } : null;
}

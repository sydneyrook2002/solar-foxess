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

import { readingNumber } from './insights.js';
import { parseSolarTimestamp } from './solarTime.js';

export const sampleInterval = 5 * 60_000;
export const acPower = (row) => nonnegative(row.generationPower);
export const dcPower = (row) => nonnegative(row.pvPower);

export const CHANNELS = {
  pv: ['PV strings', [
    ['Current', 'A', /^pv\d+Current$/],
    ['Voltage', 'V', /^pv\d+Volt$/],
    ['DC power', 'kW', /^pv\d+Power$/],
  ]],
  grid: ['AC & grid', [
    ['Phase voltage', 'V', /^[RST]Volt$/],
    ['Phase current', 'A', /^[RST]Current$/],
    ['Grid frequency', 'Hz', /^[RST]Freq$/],
    ['Phase active power', 'kW', /^[RST]Power$/],
  ]],
  inverter: ['Inverter', [
    ['Temperatures', '°C', /^(inv|boost|ambient)Temperation$/],
  ]],
};

const STATE_LABELS = {
  160: 'Self-test', 161: 'Waiting', 162: 'Checking', 163: 'On grid', 164: 'Off grid',
  165: 'Fault state', 166: 'Permanent fault state', 167: 'Standby', 168: 'Updating', 169: 'Factory test',
};

export function nonnegative(value) {
  const number = readingNumber(value);
  return number !== null && number >= 0 ? number : null;
}

export function deviceChannels(device) {
  const keys = Object.keys(device?.metricMap || {});
  const activeStrings = keys.filter((key) => /^pv\d+(Volt|Current|Power)$/.test(key) && nonnegative(device.metricMap[key].value) > 0);
  const strings = new Set(activeStrings.map((key) => key.match(/^pv\d+/)[0]));
  const phaseKeys = keys.filter((key) => /^[RST](Volt|Current|Freq|Power)$/.test(key) && nonnegative(device.metricMap[key].value) > 0);
  const phases = new Set(phaseKeys.map((key) => key[0]));
  return [
    'pvPower', 'generationPower', 'runningState', 'currentFaultCount',
    'invTemperation', 'boostTemperation', 'ambientTemperation',
    ...[...new Set(['pv1', ...strings])].flatMap((string) => ['Volt', 'Current', 'Power'].map((type) => string + type)),
    ...[...new Set(['R', ...phases])].flatMap((phase) => ['Volt', 'Current', 'Freq', 'Power'].map((type) => phase + type)),
  ];
}

export function completeStringPower(row) {
  for (const key of Object.keys(row)) {
    if (!/^pv\d+Volt$/.test(key)) continue;
    const string = key.slice(0, -4);
    const voltage = nonnegative(row[key]);
    const current = nonnegative(row[string + 'Current']);
    if (nonnegative(row[string + 'Power']) === null && voltage !== null && current !== null && (voltage > 0 || current > 0)) {
      row[string + 'Power'] = voltage * current / 1000;
      row[string + 'PowerDerived'] = true;
    }
  }
  return row;
}

export function historyRows(data) {
  const byTime = new Map();
  for (const series of data?.[0]?.datas || []) {
    for (const point of series.data || []) {
      const timestamp = parseSolarTimestamp(point.time);
      if (!Number.isFinite(timestamp)) continue;
      const row = byTime.get(timestamp) || { timestamp };
      row[series.variable || series.name] = readingNumber(point.value);
      byTime.set(timestamp, row);
    }
  }
  return [...byTime.values()].sort((first, second) => first.timestamp - second.timestamp).map(completeStringPower);
}

export function runningState(value) {
  return STATE_LABELS[value] || (value == null ? 'State unavailable' : 'Unrecognized state');
}

export function conversionRatio(row, batteryFree) {
  const dc = dcPower(row);
  const ac = acPower(row);
  return batteryFree && dc !== null && dc >= .2 && ac !== null && ac <= dc ? ac / dc * 100 : null;
}

export function productionWindow(rows, end) {
  const first = rows.find((row) => acPower(row) > .02 || dcPower(row) > .02);
  if (!first) return null;
  const last = rows.findLast((row) => acPower(row) !== null || dcPower(row) !== null);
  return { begin: first.timestamp, end: last.timestamp > first.timestamp ? last.timestamp : Math.min(end, first.timestamp + sampleInterval) };
}

export function powerFinding(rows, index) {
  const row = rows[index];
  const previous = rows[index - 1];
  if (!row || !previous || row.timestamp - previous.timestamp > sampleInterval * 1.5) return 'Insufficient data to compare with the previous reading.';
  const dc = dcPower(row);
  const priorDc = dcPower(previous);
  const ac = acPower(row);
  const priorAc = acPower(previous);
  if ([dc, priorDc, ac, priorAc].includes(null)) return 'Both PV input and inverter AC are needed to locate a change.';
  const acDrop = priorAc - ac;
  const dcDrop = priorDc - dc;
  const amount = (value) => `${Number(value.toFixed(2))} kW`;
  if (acDrop < .25) return Math.abs(acDrop) < .05 ? 'AC output held steady between these readings.'
    : `AC output ${acDrop < 0 ? 'rose' : 'fell'} by ${amount(Math.abs(acDrop))} since the previous reading.`;
  if (dcDrop >= .25) return `AC fell by ${amount(acDrop)} and PV input fell by ${amount(dcDrop)}. Open the string charts to see how current and voltage changed.`;
  if (Math.abs(dcDrop) <= .15 && priorDc >= .2) return `AC fell by ${amount(acDrop)} while PV input held near ${amount(priorDc)}. Check grid readings and recorded faults at this time.`;
  return 'AC output fell while PV input also changed. These readings leave the source of the drop unresolved.';
}

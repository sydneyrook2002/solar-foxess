import { acPower, conversionRatio, dcPower, nonnegative, productionWindow, sampleInterval } from './diagnosticReadings.js';
import { peakReading, readingNumber } from './insights.js';
import { solarDayWindow, toSolarDatetimeInput } from './solarTime.js';

const DAY = 86_400_000;
const HOUR = 3_600_000;
const TEN_MINUTES = 10 * 60_000;

export function analyzePlantPeriods(rows, now) {
  const { begin } = solarDayWindow(now);
  const latest = rows.findLast((row) => row.timestamp >= begin && row.timestamp <= now && acPower(row) !== null);
  if (!latest) return null;
  // Today's readings and yesterday's, in time order. Each of today's intervals is set against the SAME clock window yesterday, with
  // yesterday's power read between its two nearest readings, so both days cover exactly the same minutes. (Pairing readings by slot
  // only overlapped the two days' intervals partly, because the loggers report at different seconds, and added up about half the energy.)
  const series = (start, stop) => rows
    .filter((row) => row.timestamp >= start && row.timestamp < stop && acPower(row) !== null)
    .map((row) => ({ time: row.timestamp, power: acPower(row) }))
    .sort((x, y) => x.time - y.time);
  const today = series(begin, latest.timestamp + 1);
  const yesterday = series(begin - DAY, latest.timestamp - DAY + 1);
  const powerAt = (list, t) => {
    let lo = 0;
    let hi = list.length - 1;
    if (!list.length || t < list[0].time || t > list[hi].time) return null;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (list[mid].time <= t) lo = mid; else hi = mid;
    }
    const a = list[lo];
    const b = list[hi];
    if (b.time - a.time > sampleInterval * 1.5) return null;
    return b.time === a.time ? a.power : a.power + (b.power - a.power) * (t - a.time) / (b.time - a.time);
  };
  let todayKwh = 0;
  let yesterdayKwh = 0;
  let intervals = 0;
  let possible = 0;
  let first = null;
  let last = null;
  const pairs = [];
  for (let i = 0; i + 1 < today.length; i++) {
    const a = today[i];
    const b = today[i + 1];
    if (b.time - a.time > sampleInterval * 1.5) continue;
    possible++;
    const q0 = powerAt(yesterday, a.time - DAY);
    const q1 = powerAt(yesterday, b.time - DAY);
    if (q0 === null || q1 === null) continue;
    const hours = (b.time - a.time) / HOUR;
    const currentEnergy = (a.power + b.power) / 2 * hours;
    const priorEnergy = (q0 + q1) / 2 * hours;
    intervals++;
    first ??= a.time;
    last = b.time;
    pairs.push({ today: [a.time, b.time], yesterday: [a.time - DAY, b.time - DAY], todayKwh: currentEnergy, yesterdayKwh: priorEnergy });
    todayKwh += currentEnergy;
    yesterdayKwh += priorEnergy;
  }
  return intervals >= 3 ? { todayKwh, yesterdayKwh, intervals, possible, first, last, pairs } : null;
}

export function compareWeatherPacing(match, todayWeather, yesterdayWeather) {
  if (!match?.pairs?.length || !todayWeather?.available || !yesterdayWeather?.available ||
    todayWeather.tiltedPlane !== yesterdayWeather.tiltedPlane) return null;

  // Open-Meteo values represent the preceding interval. Apportion each interval
  // by overlap so the model and inverter energy use the same observed windows.
  const referencePr = yesterdayWeather.expectedPrFactor ?? 0.78;
  const binsFor = (weather) => (weather.expectedSeries?.length ? weather.expectedSeries : weather.hourly || [])
    .map((row) => {
      const timestamp = new Date((row.isoTime || row.isoHour || '').replace(' ', 'T') + ':00+05:30').getTime();
      return {
        end: timestamp,
        start: timestamp - (row.resolution === '15m' ? HOUR / 4 : HOUR),
        power: row.expectedKw == null ? null : row.expectedKw * referencePr / (weather.expectedPrFactor ?? 0.78),
      };
    })
    .filter((row) => Number.isFinite(row.end) && Number.isFinite(row.power) && row.power >= 0);
  const expectedEnergy = ([start, end], bins) => {
    let covered = 0;
    let energy = 0;
    for (const bin of bins) {
      const overlap = Math.min(end, bin.end) - Math.max(start, bin.start);
      if (overlap <= 0) continue;
      covered += overlap;
      energy += bin.power * overlap / HOUR;
    }
    return covered === end - start ? energy : null;
  };
  const today = binsFor(todayWeather);
  const yesterday = binsFor(yesterdayWeather);
  const result = { todayKwh: 0, yesterdayKwh: 0, todayExpected: 0, yesterdayExpected: 0, intervals: 0 };
  for (const pair of match.pairs) {
    const todayExpected = expectedEnergy(pair.today, today);
    const yesterdayExpected = expectedEnergy(pair.yesterday, yesterday);
    if (todayExpected === null || yesterdayExpected === null) continue;
    result.todayKwh += pair.todayKwh;
    result.yesterdayKwh += pair.yesterdayKwh;
    result.todayExpected += todayExpected;
    result.yesterdayExpected += yesterdayExpected;
    result.intervals++;
  }
  return result.intervals >= 3 && result.todayExpected >= .1 && result.yesterdayExpected >= .1 ? result : null;
}

export function summarizeSeries(rows, reader) {
  let count = 0;
  let sum = 0;
  let min = Infinity;
  let max = -Infinity;
  let minRow = null;
  let maxRow = null;
  let latest = null;
  for (const row of rows) {
    const v = readingNumber(reader(row));
    if (v === null) continue;
    count++;
    sum += v;
    latest = v;
    if (v < min) {
      min = v;
      minRow = row;
    }
    if (v > max) {
      max = v;
      maxRow = row;
    }
  }
  return count ? { count, min, max, avg: sum / count, latest, minRow, maxRow } : null;
}

function readMaxPvVolt(row) {
  let best = null;
  for (const key of Object.keys(row)) {
    if (!/^pv\d+Volt$/.test(key)) continue;
    const v = nonnegative(row[key]);
    if (v !== null && (best === null || v > best)) best = v;
  }
  return best;
}

function readSumPvCurrent(row) {
  let sum = 0;
  let hasAny = false;
  for (const key of Object.keys(row)) {
    if (!/^pv\d+Current$/.test(key)) continue;
    const v = nonnegative(row[key]);
    if (v !== null) {
      sum += v;
      hasAny = true;
    }
  }
  return hasAny ? sum : null;
}

function readPrimaryPhaseVolt(row) {
  for (const phase of ['R', 'S', 'T']) {
    const v = readingNumber(row[`${phase}Volt`]);
    if (v !== null && v >= 0) return v;
  }
  return null;
}

function readPrimaryPhaseFreq(row) {
  for (const phase of ['R', 'S', 'T']) {
    const f = readingNumber(row[`${phase}Freq`]);
    if (f !== null && f >= 0) return f;
  }
  return null;
}

function classifyZeroCause({ minGridVolt, maxGridVolt, peakPvPower, peakPvVolt }) {
  if (minGridVolt !== null && minGridVolt < 50) {
    return {
      causeKey: 'no-utility',
      label: 'Grid utility blackout (AC voltage 0 V)',
      detail: 'Panels stayed sunlit, but utility AC supply dropped out so the grid-tied inverter could not export.',
    };
  }
  if (maxGridVolt !== null && maxGridVolt >= 244) {
    return {
      causeKey: 'overvoltage',
      label: 'High grid voltage; possible protection trip',
      detail: `Panels stayed live (${peakPvVolt != null ? `${peakPvVolt.toFixed(0)} V DC` : 'sunlit'}), while grid voltage reached ${maxGridVolt.toFixed(1)} V.`,
    };
  }
  if (peakPvPower !== null && peakPvPower >= 0.08) {
    return {
      causeKey: 'dc-unconverted',
      label: 'Panels produced DC power without AC output',
      detail: `Array produced ${peakPvPower.toFixed(2)} kW DC while AC output stayed near zero.`,
    };
  }
  return {
    causeKey: 'inverter-standby',
    label: 'Daylight AC generation dropped to zero',
    detail: peakPvVolt != null && peakPvVolt >= 120
      ? `Panels held ${peakPvVolt.toFixed(0)} V open-circuit DC while inverter output halted.`
      : 'Both DC and AC generation paused during the daylight window.',
  };
}

export function correlateOutagesWithFaults(zeroOutages, events) {
  const matchedEventKeys = new Set();
  const outageItems = (zeroOutages || []).map((outage) => {
    const matches = (events || []).filter((ev) => {
      const dist = ev.timestamp < outage.begin
        ? outage.begin - ev.timestamp
        : ev.timestamp > outage.end
          ? ev.timestamp - outage.end
          : 0;
      return dist <= TEN_MINUTES;
    });
    for (const ev of matches) {
      matchedEventKeys.add(`${ev.timestamp}:${ev.name}:${ev.code}`);
    }
    return { ...outage, faults: matches };
  });

  const standaloneFaults = (events || []).filter(
    (ev) => !matchedEventKeys.has(`${ev.timestamp}:${ev.name}:${ev.code}`)
  );

  return { outageItems, standaloneFaults };
}

export function analyzePlantWindow(rows, begin, end, guide = 245, batteryFree = true) {
  const inWindow = rows.filter((row) => row.timestamp >= begin && row.timestamp <= end);
  const production = productionWindow(inWindow, end);
  const daylight = production
    ? inWindow.filter((row) => row.timestamp >= production.begin && row.timestamp <= production.end)
    : [];

  const phases = ['R', 'S', 'T'].flatMap((phase) => {
    const values = inWindow.filter((row) => nonnegative(row[phase + 'Volt']) > 0);
    if (!values.length) return [];
    const peak = peakReading(values, (row) => row[phase + 'Volt']);
    return [{ phase, peak, count: values.filter((row) => row[phase + 'Volt'] >= guide).length, samples: values.length }];
  });
  const grid = phases.reduce((best, item) => (!best || item.peak.value > best.peak.value ? item : best), null);
  const peakAC = peakReading(daylight, acPower);
  const peakTemperature = peakReading(inWindow, (row) => readingNumber(row.invTemperation));

  const largestDrop = daylight.reduce((largest, row, index) => {
    const previous = daylight[index - 1];
    if (!previous || row.timestamp - previous.timestamp > sampleInterval * 1.5) return largest;
    const before = acPower(previous);
    const after = acPower(row);
    if (before === null || after === null || before - after < 0.25 || before - after <= (largest?.acDrop ?? 0)) {
      return largest;
    }
    const priorPV = dcPower(previous);
    const nextPV = dcPower(row);
    const dcDrop = priorPV !== null && nextPV !== null ? priorPV - nextPV : null;
    return { row, previous, acDrop: before - after, dcDrop, priorPV };
  }, null);
  if (largestDrop) {
    const start = largestDrop.row.timestamp;
    let lastTime = start;
    for (const sample of daylight) {
      if (sample.timestamp <= start) continue;
      if (sample.timestamp - lastTime > sampleInterval * 1.5 || acPower(sample) == null) break;
      if (acPower(sample) >= acPower(largestDrop.previous) - largestDrop.acDrop * 0.1) {
        largestDrop.recovery = sample.timestamp;
        break;
      }
      lastTime = sample.timestamp;
    }
    largestDrop.observedThrough = largestDrop.recovery ?? lastTime;
    largestDrop.observedMinutes = Math.round((largestDrop.observedThrough - start) / 60_000);
  }

  // Energy & conversion efficiency across window intervals
  let dcKwh = 0;
  let acKwh = 0;
  let pairedEnergyIntervals = 0;
  const conversionSamples = [];
  let dcProducedWithoutAcCount = 0;

  for (let i = 0; i < inWindow.length; i++) {
    const row = inWindow[i];
    const dc = dcPower(row);
    const ac = acPower(row);
    const ratio = conversionRatio(row, batteryFree);
    if (ratio !== null) conversionSamples.push({ row, value: ratio });
    if (dc !== null && dc >= 0.08 && ac !== null && ac <= 0.02) {
      dcProducedWithoutAcCount++;
    }
    if (i > 0) {
      const prev = inWindow[i - 1];
      const dt = row.timestamp - prev.timestamp;
      if (dt > 0 && dt <= sampleInterval * 2.5) {
        const prevDc = dcPower(prev);
        const prevAc = acPower(prev);
        if (dc !== null && prevDc !== null && ac !== null && prevAc !== null && (dc > 0.01 || prevDc > 0.01 || ac > 0.01 || prevAc > 0.01)) {
          dcKwh += ((dc + prevDc) / 2) * (dt / HOUR);
          acKwh += ((ac + prevAc) / 2) * (dt / HOUR);
          pairedEnergyIntervals++;
        }
      }
    }
  }

  const weightedEfficiencyPct =
    batteryFree && dcKwh >= 0.1 && acKwh <= dcKwh * 1.03 ? Math.min(100, (acKwh / dcKwh) * 100) : null;
  const conversionLossKwh = batteryFree && dcKwh >= 0.1 && acKwh <= dcKwh ? dcKwh - acKwh : null;

  // Daylight zero-generation outage episodes grouped per local solar day
  // (strictly between each day's own first & last active generation, so dawn/dusk ramp is never flagged)
  const zeroOutages = [];
  const activeDaylightRows = daylight.filter((row) => (acPower(row) ?? 0) > 0.02);
  const boundsByDay = new Map();
  for (const row of activeDaylightRows) {
    const dayKey = toSolarDatetimeInput(new Date(row.timestamp)).slice(0, 10);
    const cur = boundsByDay.get(dayKey);
    if (!cur) {
      boundsByDay.set(dayKey, { first: row.timestamp, last: row.timestamp });
    } else {
      if (row.timestamp < cur.first) cur.first = row.timestamp;
      if (row.timestamp > cur.last) cur.last = row.timestamp;
    }
  }

  let currentOutage = null;
  const flushOutage = () => {
    if (!currentOutage) return;
    const endTs = currentOutage.lastRow.timestamp;
    const durationMins = Math.max(5, Math.round((endTs - currentOutage.firstRow.timestamp) / 60_000) + 5);
    const cause = classifyZeroCause(currentOutage);
    zeroOutages.push({
      begin: currentOutage.firstRow.timestamp,
      end: endTs,
      inspectAt: currentOutage.firstRow.timestamp,
      sampleCount: currentOutage.rows.length,
      durationMins,
      minGridVolt: currentOutage.minGridVolt === Infinity ? null : currentOutage.minGridVolt,
      maxGridVolt: currentOutage.maxGridVolt === -Infinity ? null : currentOutage.maxGridVolt,
      peakPvVolt: currentOutage.peakPvVolt,
      peakPvPower: currentOutage.peakPvPower,
      ...cause,
    });
    currentOutage = null;
  };

  for (const row of daylight) {
    const ac = acPower(row);
    const pv = dcPower(row);
    const pvV = readMaxPvVolt(row);
    const dayKey = toSolarDatetimeInput(new Date(row.timestamp)).slice(0, 10);
    const dayBounds = boundsByDay.get(dayKey);
    const betweenSameDayActive = Boolean(dayBounds && row.timestamp > dayBounds.first && row.timestamp < dayBounds.last);
    const istMinutes = (Math.floor((row.timestamp + 19_800_000) / 60_000) % 1440 + 1440) % 1440;
    const coreSolarHours = istMinutes >= 8 * 60 && istMinutes <= 16 * 60 + 30;
    const wholeDayDownSample = !dayBounds && coreSolarHours && pvV !== null && pvV >= 110;
    const isZeroInSun = ac !== null && ac <= 0.02 && (betweenSameDayActive || wholeDayDownSample);

    if (isZeroInSun) {
      const rVolt = readPrimaryPhaseVolt(row);
      const isContinuation = currentOutage && row.timestamp - currentOutage.lastRow.timestamp <= sampleInterval * 2.5;
      if (!isContinuation) {
        flushOutage();
        currentOutage = {
          firstRow: row,
          lastRow: row,
          rows: [row],
          minGridVolt: rVolt !== null ? rVolt : Infinity,
          maxGridVolt: rVolt !== null ? rVolt : -Infinity,
          peakPvVolt: pvV,
          peakPvPower: pv,
        };
      } else {
        currentOutage.lastRow = row;
        currentOutage.rows.push(row);
        if (rVolt !== null) {
          if (rVolt < currentOutage.minGridVolt) currentOutage.minGridVolt = rVolt;
          if (rVolt > currentOutage.maxGridVolt) currentOutage.maxGridVolt = rVolt;
        }
        if (pvV !== null && (currentOutage.peakPvVolt === null || pvV > currentOutage.peakPvVolt)) {
          currentOutage.peakPvVolt = pvV;
        }
        if (pv !== null && (currentOutage.peakPvPower === null || pv > currentOutage.peakPvPower)) {
          currentOutage.peakPvPower = pv;
        }
      }
    } else {
      flushOutage();
    }
  }
  flushOutage();

  const outageMinutes = zeroOutages.reduce((sum, item) => sum + item.durationMins, 0);

  // Electrical telemetry summaries
  const pvPowerStats = summarizeSeries(daylight.length ? daylight : inWindow, dcPower);
  const pvVoltStats = summarizeSeries(daylight.length ? daylight : inWindow, (row) => {
    const v = readMaxPvVolt(row);
    return v !== null && v > 10 ? v : null;
  });
  const pvCurrentStats = summarizeSeries(daylight.length ? daylight : inWindow, readSumPvCurrent);
  const acPowerStats = summarizeSeries(daylight.length ? daylight : inWindow, acPower);
  const gridVoltActiveStats = summarizeSeries(inWindow, (row) => {
    const v = readPrimaryPhaseVolt(row);
    return v !== null && v > 50 ? v : null;
  });
  const gridZeroVoltCount = inWindow.filter((row) => {
    const v = readPrimaryPhaseVolt(row);
    return v !== null && v < 50;
  }).length;
  const gridFreqActiveStats = summarizeSeries(inWindow, (row) => {
    const f = readPrimaryPhaseFreq(row);
    return f !== null && f > 5 ? f : null;
  });
  const invTempStats = summarizeSeries(inWindow, (row) => readingNumber(row.invTemperation));
  const boostTempStats = summarizeSeries(inWindow, (row) => readingNumber(row.boostTemperation));
  const ambientTempStats = summarizeSeries(inWindow, (row) => readingNumber(row.ambientTemperation));
  const effStats = summarizeSeries(conversionSamples, (item) => item.value);

  const wholePlantNoGeneration =
    activeDaylightRows.length === 0 &&
    daylight.filter((row) => dcPower(row) > 0.02 && acPower(row) === 0).length >= 6;

  return {
    production,
    grid,
    peakAC,
    peakTemperature,
    largestDrop,
    diagnostics: {
      dcKwh: pairedEnergyIntervals ? dcKwh : null,
      acKwh: pairedEnergyIntervals ? acKwh : null,
      weightedEfficiencyPct,
      conversionLossKwh,
      dcProducedWithoutAcCount,
      zeroOutages,
      outageMinutes,
      wholePlantNoGeneration,
      activeAcSamples: activeDaylightRows.length,
      gridZeroVoltCount,
      pvPowerStats,
      pvVoltStats,
      pvCurrentStats,
      acPowerStats,
      gridVoltActiveStats,
      gridFreqActiveStats,
      invTempStats,
      boostTempStats,
      ambientTempStats,
      effStats,
    },
  };
}

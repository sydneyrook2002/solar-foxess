import { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, ChevronLeft, ChevronRight, Cpu, Sun, UtilityPole } from 'lucide-react';
import { getDeviceFaults } from '../api';
import { acPower, CHANNELS, conversionRatio, dcPower, nonnegative, powerFinding, runningState } from '../diagnosticReadings';
import { nearestReading, readingNumber } from '../insights';
import { formatSolarClock, formatSolarTime, historyLine, toSolarDatetimeInput } from '../solarTime';
import { useTheme } from '../theme';
import { analyzePlantWindow } from '../plantAnalysis';
import { ChartCard } from './EChart';
import ElectricalHistoryPanel from './ElectricalHistoryPanel';
import PlantFindings from './PlantFindings';
import PlantHealthStrip from './PlantHealthStrip';

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const viewIcons = { pv: Sun, grid: UtilityPole, inverter: Cpu };
const EMPTY = [];
const number = (value) => value == null ? '—' : Number(value.toFixed(2)).toLocaleString('en-IN');

function faultDates(begin, end) {
  if (!Number.isFinite(begin) || !Number.isFinite(end) || end < begin) return [];
  const days = [];
  for (let at = begin; at < end; at += DAY) days.push(toSolarDatetimeInput(new Date(at)).slice(0, 10));
  const last = toSolarDatetimeInput(new Date(end)).slice(0, 10);
  return [...new Set([...days, last])];
}

function useFaults(plants, begin, end, autoLoad = false) {
  const [result, setResult] = useState(null);
  const dates = faultDates(begin, end);
  const targets = plants.filter((plant) => plant.id && plant.sn).map(({ id, sn, name }) => ({ id, sn, name }));
  const key = JSON.stringify([targets, dates]);
  const [manualKey, setManualKey] = useState(null);
  const activeKey = autoLoad && dates.length && targets.length ? key : manualKey;

  useEffect(() => {
    if (activeKey !== key) return;
    let ignore = false;
    const [selected, days] = JSON.parse(key);
    void (async () => {
      const replies = [];
      for (const day of days) {
        const items = await Promise.all(selected.map(async ({ id, sn, name }) => {
          try {
            return { name, ...await getDeviceFaults(id, sn, day) };
          } catch {
            return { name, state: 'failed', events: [] };
          }
        }));
        if (ignore) return;
        replies.push(...items);
      }
      if (!ignore) setResult({ key, replies });
    })();
    return () => { ignore = true; };
  }, [key, activeKey]);

  const replies = result?.key === key ? result.replies : null;
  const events = useMemo(() => (replies || []).flatMap((item) => item.events.map((fault) => ({ ...fault, name: item.name })))
    .filter((item) => item.timestamp >= begin && item.timestamp <= end)
    .filter((item, index, items) => items.findIndex((other) => other.timestamp === item.timestamp && other.name === item.name && other.code === item.code) === index)
    .sort((a, b) => a.timestamp - b.timestamp), [begin, end, replies]);
  return {
    events,
    replies,
    loading: activeKey === key && !replies,
    load: dates.length && targets.length ? () => { setResult(null); setManualKey(key); } : null,
  };
}

function makeOption(lines, unit, begin, end, guide, color, faults = EMPTY, options = {}) {
  if (!lines.length) return null;
  const topPad = options.labelled ? 9 : lines.length > 2 ? 62 : 42;
  return {
    color,
    tooltip: { trigger: 'axis', valueFormatter: (value) => value == null ? 'No sample' : `${number(value)} ${unit}` },
    legend: options.labelled ? undefined : { top: 0, left: 16, right: 16, type: 'plain' },
    grid: { left: 47, right: 31, top: topPad, bottom: 26 },
    xAxis: { type: 'time', min: begin, max: end,
      axisLabel: { formatter: options.clock ? formatSolarClock : formatSolarTime, showMinLabel: true, showMaxLabel: true },
      splitLine: { show: false } },
    yAxis: { type: 'value', scale: unit !== 'kW', min: unit === 'kW' ? 0 : undefined, max: options.powerMax, axisLabel: { formatter: `{value} ${unit}` } },
    series: lines.map(({ name, data, derived, dashed, lineColor, smooth }, index) => ({
      name, data, type: 'line', showSymbol: data.filter(([timestamp, value]) => timestamp >= begin && timestamp <= end && value != null).length === 1,
      connectNulls: false,
      ...(smooth ? { smooth } : {}),
      ...(lineColor ? { itemStyle: { color: lineColor } } : {}),
      lineStyle: { width: index ? 1.8 : 2.6, type: dashed ? 'dashed' : 'solid', ...(lineColor ? { color: lineColor } : {}) },
      ...(index === 0 && unit === 'kW' ? { areaStyle: { opacity: .12 } } : {}),
      ...(index === 0 && (guide || faults.length) ? { markLine: {
        silent: true, symbol: 'none', lineStyle: { color: '#e78c83', type: 'dashed' },
        label: { show: false },
        data: [
          ...(guide ? [{ yAxis: guide, label: { show: true, formatter: `${guide} V guide`, position: 'insideEndTop', color: '#e78c83' } }] : []),
          ...faults.map(({ timestamp }) => ({ xAxis: timestamp })),
        ],
      } } : {}),
      ...(derived ? { tooltip: { valueFormatter: (value, dataIndex) => value == null ? 'No sample' : `${number(value)} ${unit}${derived[dataIndex] ? ' (derived from voltage × current)' : ''}` } } : {}),
    })),
  };
}

function labelFor(field) {
  if (/^pv\d+/.test(field)) return field.match(/^pv\d+/)[0].toUpperCase();
  if (/^[RST]/.test(field)) return `Phase ${field[0]}`;
  return { invTemperation: 'Inverter', boostTemperation: 'Boost', ambientTemperation: 'Ambient' }[field] || field;
}

function fieldLines(plants, expression, colorMap = null) {
  return plants.flatMap((plant) => {
    const fields = [...new Set(plant.rows.flatMap((row) => Object.keys(row).filter((field) =>
      expression.test(field) && readingNumber(row[field]) !== null)))].sort();
    return fields.flatMap((field) => {
      const pv = field.match(/^pv\d+/)?.[0];
      const phase = /^[RST]/.test(field) ? field[0] : null;
      const active = pv ? plant.rows.some((row) => ['Volt', 'Current', 'Power'].some((suffix) => nonnegative(row[pv + suffix]) > 0))
        : !phase || plant.rows.some((row) => nonnegative(row[phase + 'Volt']) > 0 || nonnegative(row[phase + 'Freq']) > 0);
      if (!active) return [];
      const data = historyLine(plant.rows, (row) => phase && /Volt$|Freq$/.test(field) && readingNumber(row[field]) <= 0
        ? null : readingNumber(row[field]));
      const byTime = new Map(plant.rows.map((row) => [row.timestamp, row]));
      return [{
        name: `${plants.length > 1 ? plant.name + ' · ' : ''}${labelFor(field)}`,
        lineColor: colorMap?.[plant.name],
        data, derived: data.map(([time]) => byTime.get(time)?.[field + 'Derived']),
      }];
    });
  });
}

function TimelineEvents({ plants, events, begin, end, time, onSelect }) {
  if (!Number.isFinite(begin) || !Number.isFinite(end) || begin >= end) return null;
  const states = plants.flatMap((plant) => plant.rows.flatMap((row, index) => {
    const previous = plant.rows[index - 1]?.runningState;
    return row.timestamp >= begin && row.timestamp <= end && previous != null && row.runningState != null && row.runningState !== previous
      ? [{ timestamp: row.timestamp, name: plant.name, message: runningState(row.runningState), type: 'state' }] : [];
  }));
  if (!states.length && !events.length) return null;
  const entries = [...states, ...events.map((event) => ({ ...event, type: 'fault' }))];
  const points = Array.from(new Map(entries.map((event) => [event.timestamp, event])).values());
  return (
    <div className="event-lane">
      <span>Events</span>
      <div className="event-lane-track">
        {points.map((event) => <button key={event.timestamp} className={event.type === 'fault' ? 'event-fault' : 'event-state'}
          aria-label={`${event.name} · ${event.message} · ${formatSolarTime(event.timestamp)} IST`}
          aria-pressed={time === event.timestamp}
          title={event.message}
          style={{ left: `${100 * (event.timestamp - begin) / (end - begin)}%` }}
          onClick={() => onSelect(event.timestamp, true)} />)}
      </div>
    </div>
  );
}

function faultReadingContext(plants, event) {
  const rows = plants.find((plant) => plant.name === event.name)?.rows || EMPTY;
  const before = rows.findLast((row) => row.timestamp <= event.timestamp && acPower(row) !== null);
  const after = rows.find((row) => row.timestamp > event.timestamp && acPower(row) !== null);
  if (!before || !after || event.timestamp - before.timestamp > 600_000 || after.timestamp - event.timestamp > 600_000) {
    return 'No nearby AC samples on both sides of this fault.';
  }
  return `Inverter AC measured ${number(acPower(before))} kW at ${formatSolarClock(before.timestamp)} and ${number(acPower(after))} kW at ${formatSolarClock(after.timestamp)} IST.`;
}

export default function EvidenceTimeline({
  plants, begin, end, selectedAt, onSelect, guide = 245, tools, comparison, periodLabel,
  emptyMessage, pairedEvidence, supporting, recentFaultNotice, onViewRecentFaults,
  colorMap, autoCheckFaults = false, weatherHourly = null, historyError = null,
}) {
  const [view, setView] = useState('pv');
  const [trace, setTrace] = useState('ac');
  const [showExpected, setShowExpected] = useState(true);
  const [cmpPowerMode, setCmpPowerMode] = useState('dc');
  const [localSelection, setLocalSelection] = useState(null);
  const workspace = useRef(null);
  const { isLight } = useTheme();
  const { events, replies, loading, load } = useFaults(plants, begin, end, !comparison || autoCheckFaults);
  const primary = plants[0];
  const timestamps = useMemo(() => [...new Set(plants.flatMap((p) => p.rows
    .filter((row) => row.timestamp >= begin && row.timestamp <= end &&
      (acPower(row) !== null || dcPower(row) !== null))
    .map((row) => row.timestamp)))].sort((a, b) => a - b), [plants, begin, end]);
  const peak = primary.rows.reduce((best, row) => row.timestamp >= begin && row.timestamp <= end && acPower(row) > (best ? acPower(best) : -1) && acPower(row) !== null ? row : best, null);
  const findings = useMemo(() => analyzePlantWindow(primary.rows, begin, end, guide, Boolean(primary.batteryFree)), [primary.rows, begin, end, guide, primary.batteryFree]);
  const currentSelection = localSelection >= begin && localSelection <= end ? localSelection : null;
  const time = comparison ? selectedAt ?? currentSelection ?? findings.largestDrop?.row.timestamp ?? peak?.timestamp : currentSelection;
  const currentEvents = events.filter((event) => event.timestamp === time);
  const select = (at, exact = false) => {
    const readings = timestamps.map((timestamp) => ({ timestamp }));
    const selected = exact ? at : readings[nearestReading(readings, at)]?.timestamp;
    if (selected != null) {
      setLocalSelection(selected);
      onSelect?.(selected);
    }
  };
  const previousTime = timestamps.findLast((timestamp) => timestamp < time);
  const nextTime = timestamps.find((timestamp) => timestamp > time);
  const mainLines = useMemo(() => {
    if (comparison) {
      const reader = cmpPowerMode === 'ac' ? acPower : dcPower;
      return plants
        .map((plant) => ({
          name: plant.name,
          lineColor: colorMap?.[plant.name],
          data: historyLine(plant.rows, reader),
        }))
        .filter(({ data }) => data.some(([timestamp, value]) => timestamp >= begin && timestamp <= end && value !== null));
    }
    return plants.flatMap((plant) => [
      { name: plants.length > 1 ? `${plant.name} AC` : 'Inverter AC', lineColor: colorMap?.[plant.name], data: historyLine(plant.rows, acPower) },
      { name: plants.length > 1 ? `${plant.name} DC` : 'PV input', lineColor: colorMap?.[plant.name], data: historyLine(plant.rows, dcPower), dashed: true },
    ].filter(({ data }) => data.some(([timestamp, value]) => timestamp >= begin && timestamp <= end && value !== null)));
  }, [plants, begin, end, comparison, cmpPowerMode, colorMap]);
  const [expectedAcLine, expectedDcLine] = useMemo(() => {
    if (comparison || !Array.isArray(weatherHourly) || !weatherHourly.length) return [null, null];
    const expColor = isLight ? '#475569' : '#e2e8f0';
    const rawPts = [];
    for (const item of weatherHourly) {
      const timeStr = item?.isoTime || item?.isoHour;
      if (!timeStr || item.expectedKw == null) continue;
      // 15-min series represents trailing 15m interval (shift -7.5m midpoint); hourly shifts -30m
      const shiftMs = item.resolution === '15m' ? 450_000 : 1_800_000;
      const ts = Date.parse(`${timeStr.replace(' ', 'T')}:00+05:30`) - shiftMs;
      if (!Number.isFinite(ts)) continue;
      rawPts.push([ts, item.expectedKw]);
    }
    rawPts.sort((a, b) => a[0] - b[0]);
    if (!rawPts.length) return [null, null];

    const interpAt = (targetTs) => {
      for (let i = 0; i < rawPts.length - 1; i += 1) {
        const [t0, v0] = rawPts[i];
        const [t1, v1] = rawPts[i + 1];
        if (t0 <= targetTs && targetTs <= t1 && t1 > t0) {
          const frac = (targetTs - t0) / (t1 - t0);
          return Math.round((v0 + frac * (v1 - v0)) * 1000) / 1000;
        }
      }
      return null;
    };

    const clipped = rawPts.filter(([ts]) => ts >= begin && ts <= end);
    const startVal = interpAt(begin);
    if (startVal != null && (!clipped.length || clipped[0][0] > begin)) clipped.unshift([begin, startVal]);
    const endVal = interpAt(end);
    if (endVal != null && (!clipped.length || clipped[clipped.length - 1][0] < end)) clipped.push([end, endVal]);
    if (clipped.length < 2) return [null, null];

    return [
      { name: 'Expected (~78% PR)', data: clipped, dashed: true, smooth: 0.3, lineColor: expColor },
      {
        name: 'Expected (~82% DC)',
        data: clipped.map(([ts, v]) => [ts, Math.round((v / 0.95) * 1000) / 1000]),
        dashed: true,
        smooth: 0.3,
        lineColor: expColor,
      },
    ];
  }, [comparison, weatherHourly, begin, end, isLight]);

  const palette = useMemo(() => isLight ? ['#a55b08', '#7955a8', '#00728e', '#28765c'] : ['#ffc264', '#c8abff', '#55d4ef', '#72d7ab'], [isLight]);
  const [mainOption, dcOption] = useMemo(() => {
    if (comparison) {
      const cmpPalette = mainLines.map((l, idx) => l.lineColor || palette[idx % palette.length]);
      return [makeOption(mainLines, 'kW', begin, end, null, cmpPalette, events, { clock: end - begin <= 24 * HOUR }), null];
    }
    const expColor = isLight ? '#475569' : '#e2e8f0';
    const baseAcLines = mainLines.filter((line) => !line.dashed);
    const acLines = showExpected && expectedAcLine && baseAcLines.length
      ? [...baseAcLines, expectedAcLine]
      : baseAcLines;
    const baseDcLines = mainLines.filter((line) => line.dashed).map((line) => ({ ...line, dashed: false }));
    const dcLines = showExpected && expectedDcLine && baseDcLines.length
      ? [...baseDcLines, expectedDcLine]
      : baseDcLines;
    const max = [...mainLines, ...(showExpected && expectedDcLine ? [expectedDcLine] : [])]
      .reduce((value, series) => series.data.reduce((peak, [, point]) => Math.max(peak, point ?? 0), value), 0);
    const clock = end - begin <= 24 * HOUR;
    const powerMax = Math.max(1, Math.ceil(max));
    const empty = { name: 'Inverter AC', data: [[begin, null], [end, null]] };
    return [
      makeOption(acLines.length ? acLines : [empty], 'kW', begin, end, null, [palette[2], expColor], events, {
        labelled: acLines.length <= 1,
        clock,
        powerMax,
      }),
      makeOption(dcLines, 'kW', begin, end, null, [palette[0], expColor], EMPTY, {
        labelled: dcLines.length <= 1,
        clock,
        powerMax,
      }),
    ];
  }, [mainLines, comparison, begin, end, palette, events, showExpected, expectedAcLine, expectedDcLine, isLight]);
  const views = useMemo(() => Object.entries(CHANNELS).map(([id, [label, channels]]) => ({
    id, label, graphs: channels.map(([title, unit, expression]) => {
      const lines = fieldLines(plants, expression, colorMap);
      const linePalette = lines.map((l, idx) => l.lineColor || (id === 'grid' ? [palette[2], palette[0], palette[1], palette[3]][idx % 4] : palette[idx % palette.length]));
      return {
        title,
        unit,
        lines,
        option: makeOption(lines, unit, begin, end, unit === 'V' && id === 'grid' ? guide : null, linePalette),
      };
    }).filter((graph) => graph.option),
  })), [plants, begin, end, guide, palette, colorMap]);
  const active = views.find((item) => item.id === view && (item.graphs.length || view === 'inverter')) || views.find((item) => item.graphs.length) || views[2];
  const primaryIndex = primary.rows.findIndex((row) => row.timestamp === time);
  const primaryRow = primary.rows[primaryIndex];
  const ratio = primaryRow ? conversionRatio(primaryRow, primary.batteryFree) : null;
  const connection = replies && replies.some((record) => record.state === 'failed' || record.state === 'unavailable')
    ? 'Some fault records couldn’t be checked.'
    : replies && !events.length ? 'No confirmed FoxESS faults recorded in this window.' : null;
  const gridOption = views.find((item) => item.id === 'grid')?.graphs.find((graph) => graph.title === 'Phase voltage')?.option;
  const thermalOption = views.find((item) => item.id === 'inverter')?.graphs.find((graph) => graph.title === 'Temperatures')?.option;
  const traces = [
    { id: 'ac', label: 'AC output', title: 'Inverter AC output', icon: Activity, option: mainOption },
    { id: 'dc', label: 'PV input', title: 'PV DC input', icon: Sun, option: dcOption },
    { id: 'grid', label: 'Grid', title: 'Grid voltage', icon: UtilityPole, option: gridOption },
    { id: 'thermal', label: 'Temperature', title: 'Inverter temperatures', icon: Cpu, option: thermalOption },
  ].filter((item) => item.option);
  const currentTrace = traces.find((item) => item.id === trace) || traces[0];
  function inspect(id, timestamp) {
    setTrace(id);
    select(timestamp, true);
    const card = workspace.current?.querySelector('.solar-chart-card');
    if (card && card.getBoundingClientRect().top < 85) card.scrollIntoView({ block: 'start' });
  }

  const pairedTimestampRows = useMemo(() => {
    if (!comparison || !Number.isFinite(time)) return [];
    return plants.map((plant, idx) => {
      const row = plant.rows.find((r) => r.timestamp === time);
      const nearFaults = events
        .filter((ev) => ev.name === plant.name && Math.abs(ev.timestamp - time) <= 1_800_000)
        .sort((a, b) => Math.abs(a.timestamp - time) - Math.abs(b.timestamp - time));
      const nearFault = nearFaults[0] || null;
      const deltaMin = nearFault ? Math.round((nearFault.timestamp - time) / 60_000) : null;
      const relTime =
        deltaMin == null
          ? null
          : deltaMin === 0
            ? 'at this reading'
            : deltaMin > 0
              ? `${deltaMin} min after this reading`
              : `${Math.abs(deltaMin)} min before this reading`;
      const dcKw = row ? dcPower(row) : null;
      const acKw = row ? acPower(row) : null;
      const missingReading = !row || (dcKw === null && acKw === null);
      const reportedZero = !missingReading && (acKw === 0 || (acKw != null && acKw <= 0.02)) && !nearFault;

      return {
        name: plant.name,
        color: colorMap?.[plant.name] || palette[idx % palette.length],
        missingReading,
        reportedZero,
        dcKw,
        pvAmps: row ? readingNumber(row.pv1Current) : null,
        pvVolts: row ? readingNumber(row.pv1Volt) : null,
        acKw,
        gridVolts: row ? readingNumber(row.RVolt) : null,
        fault: nearFault
          ? {
              label: `${nearFault.message}${nearFault.code ? ` (${nearFault.code})` : ''}`,
              relTime,
              ts: nearFault.timestamp,
            }
          : null,
      };
    });
  }, [comparison, time, plants, events, colorMap, palette]);

  const reading = (
      <aside className={comparison ? 'solar-panel diagnostic-explanation sp-dip-inspector' : 'plant-reading'}>
        <div className="diagnostic-explanation-heading">
          <h3>{Number.isFinite(time) ? `Shared snapshot · ${formatSolarTime(time)} IST` : 'Recorded events'}</h3>
          <div>
            <button className="solar-icon" aria-label="Previous reading" disabled={previousTime == null} onClick={() => select(previousTime)}><ChevronLeft size={17} /></button>
            <button className="solar-icon" aria-label="Next reading" disabled={nextTime == null} onClick={() => select(nextTime)}><ChevronRight size={17} /></button>
          </div>
        </div>
        {currentEvents.map((event) => <p key={event.name + event.code} className="diagnostic-fault-selected"><b>Confirmed fault</b> {event.name} · {event.message} {event.code && `(${event.code})`}</p>)}
        {(currentEvents.length > 0 || time != null) && <p className="diagnostic-finding" aria-live="polite">{currentEvents.length
          ? faultReadingContext(plants, currentEvents[0]) : powerFinding(primary.rows, primaryIndex)}</p>}

        {comparison && pairedTimestampRows.length > 0 ? (
          <>
            <div className="sp-dip-table-wrap">
              <table className="sp-dip-table">
                <thead>
                  <tr>
                    <th>Plant</th>
                    <th>PV DC</th>
                    <th>PV1 A</th>
                    <th>PV1 V</th>
                    <th>AC</th>
                    <th>Grid V</th>
                    <th>Status / Fault</th>
                  </tr>
                </thead>
                <tbody>
                  {pairedTimestampRows.map((row) => (
                    <tr key={row.name}>
                      <td><span className="sp-rank-dot" style={{ background: row.color }} />{row.name}</td>
                      <td>{row.missingReading ? <small className="sp-muted-tag">No reading</small> : row.dcKw != null ? `${number(row.dcKw)} kW` : '—'}</td>
                      <td>{row.missingReading ? '—' : row.pvAmps != null ? `${number(row.pvAmps)} A` : '—'}</td>
                      <td>{row.missingReading ? '—' : row.pvVolts != null ? `${Math.round(row.pvVolts)} V` : '—'}</td>
                      <td>{row.missingReading ? <small className="sp-muted-tag">No reading</small> : row.acKw != null ? `${number(row.acKw)} kW` : '—'}</td>
                      <td className={row.gridVolts >= guide ? 'sp-text-warn' : ''}>{row.gridVolts != null && row.gridVolts > 0 ? `${Math.round(row.gridVolts)} V` : '—'}</td>
                      <td>
                        {row.fault ? (
                          <button
                            type="button"
                            className="sp-fault-jump-link"
                            onClick={() => select(row.fault.ts, true)}
                          >
                            {row.fault.label} · {row.fault.relTime}
                          </button>
                        ) : row.missingReading ? (
                          <span className="sp-muted-tag">No reading</span>
                        ) : row.reportedZero ? (
                          <span className="sp-muted-tag">Reported 0 kW ({replies ? 'no fault' : 'faults unchecked'})</span>
                        ) : (
                          replies ? 'None logged' : 'Faults unchecked'
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="sp-dip-mobile-list">
              {pairedTimestampRows.map((row) => (
                <div className="sp-dip-mobile-card" key={`mob-${row.name}`}>
                  <div className="sp-dip-mob-head">
                    <span><span className="sp-rank-dot" style={{ background: row.color }} /><strong>{row.name}</strong></span>
                    {row.fault ? (
                      <button
                        type="button"
                        className="sp-pill sp-pill-warn sp-fault-jump-btn"
                        onClick={() => select(row.fault.ts, true)}
                      >
                        {row.fault.label} · {row.fault.relTime}
                      </button>
                    ) : (
                      <span className="sp-pill">
                        {row.missingReading
                          ? 'No reading'
                          : row.reportedZero
                            ? `Reported 0 kW (${replies ? 'no fault' : 'unchecked'})`
                            : replies
                              ? 'No fault logged'
                              : 'Faults unchecked'}
                      </span>
                    )}
                  </div>
                  <dl className="sp-dip-mob-grid">
                    <div><dt>PV input</dt><dd>{row.missingReading ? 'No reading' : row.dcKw != null ? `${number(row.dcKw)} kW` : '—'}</dd></div>
                    <div><dt>AC output</dt><dd>{row.missingReading ? 'No reading' : row.acKw != null ? `${number(row.acKw)} kW` : '—'}</dd></div>
                    <div><dt>Grid voltage</dt><dd className={row.gridVolts >= guide ? 'sp-text-warn' : ''}>{row.gridVolts != null && row.gridVolts > 0 ? `${Math.round(row.gridVolts)} V` : '—'}</dd></div>
                  </dl>
                  {(row.pvAmps != null || row.pvVolts != null) && (
                    <details className="sp-dip-more">
                      <summary>More readings (PV1 voltage / current)</summary>
                      <div className="sp-dip-more-vals">
                        <span>PV1 voltage: <b>{row.pvVolts != null ? `${Math.round(row.pvVolts)} V` : '—'}</b></span>
                        <span>PV1 current: <b>{row.pvAmps != null ? `${number(row.pvAmps)} A` : '—'}</b></span>
                      </div>
                    </details>
                  )}
                </div>
              ))}
            </div>
          </>
        ) : (
          <>
            {plants.map((plant) => {
              const r = plant.rows.find((row) => row.timestamp === time);
              if (!r || (dcPower(r) === null && acPower(r) === null)) return null;
              return <p className="diagnostic-snapshot" key={plant.name}>
                {comparison && <span>{plant.name} · </span>}
                {acPower(r) !== null && <span className="reading-ac">{number(acPower(r))} kW AC</span>}
                {acPower(r) !== null && dcPower(r) !== null && ' · '}
                {dcPower(r) !== null && <span className="reading-dc">{number(dcPower(r))} kW DC</span>}
              </p>;
            })}
            {ratio !== null && <p className="diagnostic-snapshot">{number(ratio)}% apparent AC/DC ratio</p>}
          </>
        )}

        {primaryRow?.runningState != null && runningState(primaryRow.runningState) !== 'Unrecognized state' && (
          <p className="diagnostic-snapshot">Inverter state · {runningState(primaryRow.runningState)}</p>
        )}
        {pairedEvidence}
        <div className="diagnostic-faults">
          {(comparison || time != null) && <strong>Confirmed FoxESS fault logs</strong>}
          {load && !replies && <button className="solar-button" onClick={load} disabled={loading}>{loading ? 'Checking faults…' : 'Check fault history'}</button>}
          {connection && <p>{connection}</p>}
          {!load && <p>No device fault feed for this window.</p>}
          {events.length > 0 && <label className="solar-field" htmlFor="timeline-fault-select">Jump to confirmed fault
            <select id="timeline-fault-select" name="faultEvent" value={currentEvents.length ? time : ''} onChange={(event) => select(Number(event.target.value), true)}>
              <option value="" disabled>Choose a fault</option>
              {events.filter((event, index) => !index || events[index - 1].timestamp !== event.timestamp).map((event) => <option key={event.timestamp} value={event.timestamp}>
                {formatSolarTime(event.timestamp)} · {event.name} · {event.message}
              </option>)}
            </select>
          </label>}
        </div>
      </aside>
  );

  const faultState = replies?.some((r) => r.state === 'failed') ? 'failed' : replies ? 'ok' : 'idle';

  return (
    <>
      {!comparison && (
        <PlantHealthStrip
          diagnostics={findings.diagnostics}
          gridFinding={findings.grid}
          guide={guide}
          events={events}
          faultState={faultState}
          faultsLoading={loading}
          onRetryFaults={load}
          onInspect={inspect}
          recentFaultNotice={recentFaultNotice}
          onViewRecentFaults={onViewRecentFaults}
          historyError={historyError}
        />
      )}
      <section ref={workspace} className={comparison ? 'diagnostic-workspace comparison-dip-workspace' : 'diagnostic-workspace plant-investigation'} aria-label={comparison ? 'Shared power and dip inspector' : 'Power and electrical history'}>
        <ChartCard
          title={comparison ? `Synchronized ${cmpPowerMode === 'ac' ? 'AC output' : 'PV solar input'} across plants` : currentTrace.title}
          icon={comparison ? (cmpPowerMode === 'ac' ? Activity : Sun) : currentTrace.icon}
          subtitle={comparison ? 'Tap any dip or timestamp to compare all electrical readings & faults in one table' : (periodLabel || 'PV input and inverter output · IST')}
          heightClass={mainLines.length ? 'diagnostic-power-plot' : 'diagnostic-empty-plot'}
          headerRight={tools}
          option={comparison ? mainOption : currentTrace.option}
          onTimeSelect={select}
          cursorTimestamp={time}
          lead={comparison ? (
            <div className="plant-trace-tabs" aria-label="Power trace measurement">
              <button type="button" aria-pressed={cmpPowerMode === 'dc'} onClick={() => setCmpPowerMode('dc')}>
                <Sun size={14} aria-hidden="true" /> PV DC input (kW)
              </button>
              <button type="button" aria-pressed={cmpPowerMode === 'ac'} onClick={() => setCmpPowerMode('ac')}>
                <Activity size={14} aria-hidden="true" /> Inverter AC output (kW)
              </button>
            </div>
          ) : ((traces.length > 1 || expectedAcLine) && <div className="plant-trace-tabs" aria-label="Chart measurement">
            {traces.map(({ id, label, icon: Icon }) => (
              <button type="button" key={id} aria-pressed={currentTrace.id === id} onClick={() => setTrace(id)}>
                <Icon size={15} aria-hidden="true" /> {label}
              </button>
            ))}
            {expectedAcLine && (currentTrace?.id === 'ac' || currentTrace?.id === 'dc') && (
              <button
                type="button"
                aria-pressed={showExpected}
                onClick={() => setShowExpected((v) => !v)}
                title="Toggle Open-Meteo expected rooftop curve"
              >
                <Sun size={14} aria-hidden="true" /> {currentTrace?.id === 'dc' ? 'Expected (~82%)' : 'Expected (~78%)'}
              </button>
            )}
          </div>)}>
          {emptyMessage || (!mainOption && <p className="solar-message diagnostic-empty">No power samples in this window.</p>)}
          {!comparison && mainLines.length > 0 && !mainLines.some((line) => !line.dashed) && <p className="solar-message">FoxESS returned PV input without AC samples in this period.</p>}
          <TimelineEvents plants={plants} events={events} begin={begin} end={end} time={time} onSelect={select} />
          {!comparison && (time != null || events.length > 0 ? reading
            : <div className="plant-plot-actions">
              {mainLines.length > 0 && <span>Tap the chart to inspect a reading.</span>}
            </div>)}
        </ChartCard>
        {comparison ? reading : <PlantFindings model={findings} guide={guide} onInspect={inspect}
          onFaults={load && !replies && !loading ? load : null} />}
        {supporting}
        {views.some((item) => item.graphs.length) && (
          comparison ? (
            <details className="solar-disclosure comparison-deeper comparison-raw-traces">
              <summary>Advanced: Individual PV1 current, PV1 voltage, grid phase &amp; temperature traces</summary>
              <section className="diagnostic-evidence" aria-label="Linked electrical traces">
                <div className="diagnostic-evidence-tabs" aria-label="Evidence view">
                  {views.filter((item) => item.graphs.length || item.id === 'inverter').map(({ id, label }) => {
                    const Icon = viewIcons[id];
                    return <button key={id} aria-pressed={active.id === id} onClick={() => setView(id)}><Icon size={16} aria-hidden="true" /> {label}</button>;
                  })}
                </div>
                <div className="diagnostic-evidence-plots">
                  {active.graphs.map(({ title, option }) => <ChartCard key={title} title={title}
                    option={option} onTimeSelect={select} cursorTimestamp={time} heightClass="diagnostic-detail-plot" />)}
                  {!active.graphs.length && <p className="solar-message">No inverter sensor history in this window.</p>}
                </div>
              </section>
            </details>
          ) : (
            <ElectricalHistoryPanel
              activeViewId={active.id}
              onSelectView={setView}
              views={views}
              primary={primary}
              diagnostics={findings.diagnostics}
              begin={begin}
              end={end}
              palette={palette}
              events={events}
              guide={guide}
              selectedTime={time}
              onSelectTime={select}
            />
          )
        )}
      </section>
    </>
  );
}

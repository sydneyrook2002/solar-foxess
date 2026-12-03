import { useMemo, useState } from 'react';
import { GitCompare, ScatterChart } from 'lucide-react';
import { completeStringPower, nonnegative } from '../diagnosticReadings';
import { matchedHourlyGaps, nearestReading, pairedReadings } from '../insights';
import { formatSolarTime } from '../solarTime';
import { useTheme } from '../theme';
import { ChartCard } from './EChart';
import EvidenceTimeline from './EvidenceTimeline';
import FleetComparisonBoard from './FleetComparisonBoard';
import RootCauseForensicsPanel from './RootCauseForensicsPanel';

const metric = (value) => Number(value.toFixed(2)).toLocaleString('en-IN');
const fieldAliases = { invTemp: 'invTemperation', boostTemp: 'boostTemperation', ambientTemp: 'ambientTemperation' };

function PairedMeasure({ title, unit, measure, peer, reference }) {
  if (!measure || measure.count < 3) return null;
  const scale = Math.max(measure.peer, measure.reference, .001);
  return <figure className="paired-measure">
    <figcaption>{title} <small>{measure.count} paired readings</small></figcaption>
    {[[peer, measure.peer], [reference, measure.reference]].map(([name, value]) => <div key={name}>
      <span>{name}</span><span className="energy-track" aria-hidden="true"><span style={{ width: `${Math.max(0, value) / scale * 100}%` }} /></span>
      <b>{metric(value)} {unit}</b>
    </div>)}
  </figure>;
}

function plantRows(waveform, name) {
  const prefix = name + '__';
  return waveform.map((row) => completeStringPower({
    timestamp: row.ts,
    ...Object.fromEntries(Object.entries(row).filter(([key]) => key.startsWith(prefix))
      .map(([key, value]) => {
        const field = key.slice(prefix.length);
        return [fieldAliases[field] || field, value];
      })),
  }));
}

function ContextCharts({ plants, bins, reference, peer }) {
  const { isLight } = useTheme();
  const colors = isLight
    ? ['#00728e', '#a55b08', '#6d40a8', '#15803d', '#be123c']
    : ['#55d4ef', '#ffc264', '#b79cff', '#34d399', '#fb7185'];
  const scatter = {
    color: colors,
    tooltip: { trigger: 'item' },
    legend: { top: 0, left: 38 },
    grid: { left: 48, right: 18, top: 41, bottom: 32 },
    xAxis: { type: 'value', name: '', scale: true, axisLabel: { formatter: '{value} V' } },
    yAxis: { type: 'value', min: 0, axisLabel: { formatter: '{value} A' } },
    series: plants.map(({ name, rows }) => ({
      name, type: 'scatter', symbolSize: 5,
      data: rows.filter((row) => nonnegative(row.pv1Volt) > 0 && nonnegative(row.pv1Current) > 0)
        .map((row) => [row.pv1Volt, row.pv1Current]),
    })),
  };
  const peerName = peer || plants[0]?.name;
  const comparable = (bins || []).flatMap((bin) => {
    if (typeof bin !== 'object' || !bin) return [];
    const item = bin.plants?.[peerName];
    return item?.medianRatio == null || item.n < 3 ? [] : [[bin.bin, item.medianRatio * 100]];
  });
  const matched = comparable.length ? {
    color: [colors[0]], grid: { left: 45, right: 16, top: 24, bottom: 31 },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', data: comparable.map(([label]) => label) },
    yAxis: { type: 'value', axisLabel: { formatter: '{value}%' } },
    series: [{ name: peerName, type: 'bar', data: comparable.map(([, value]) => value) }],
  } : null;
  return (
    <details className="solar-disclosure comparison-deeper">
      <summary>Investigate repeated patterns</summary>
      <div className="diagnostic-evidence-plots">
        <ChartCard title="PV1 voltage vs current" subtitle="Observed operating points across the selected period"
          icon={ScatterChart} option={scatter} heightClass="diagnostic-energy-plot" />
        {matched && <ChartCard title={`Output under similar ${reference} power`}
          subtitle={`${peerName} PV1 output as a share of ${reference} in each power band`} option={matched} heightClass="diagnostic-energy-plot" />}
      </div>
    </details>
  );
}

export default function ComparisonInvestigation({ diag, accounts = [], settings, onSelectAccount }) {
  const reference = diag.referencePlant;
  const names = useMemo(() => Object.keys(diag.comparison.plants), [diag.comparison.plants]);
  const peers = names.filter((name) => name !== reference);
  const [preferred, setPreferred] = useState('');
  const [traceScope, setTraceScope] = useState('all');
  const defaultPeer = [...peers].sort((a, b) =>
    (diag.comparison.plants[a].deltaPct ?? Infinity) - (diag.comparison.plants[b].deltaPct ?? Infinity))[0];
  const peer = peers.includes(preferred) ? preferred : defaultPeer;
  const [selection, setSelection] = useState(null);
  const key = JSON.stringify([peer, reference, diag.window.begin]);
  const hours = useMemo(() => matchedHourlyGaps(diag.waveform, [reference, peer], peer, reference), [diag.waveform, peer, reference]);
  const matched = hours.filter((hour) => hour.intervals);
  const largest = matched.reduce((winner, hour) => !winner || Math.abs(hour.gapKwh) > Math.abs(winner.gapKwh) ? hour : winner, null);
  const selected = matched.find((hour) => selection?.key === key && hour.start === selection.start) || largest;
  const scopeNames = traceScope === 'all' ? names : [peer, reference].filter(Boolean);
  const plants = useMemo(() => scopeNames.map((name) => {
    const device = diag.devices?.[name];
    return { name, id: device?.id, sn: device?.deviceSN, batteryFree: device?.batteryFree, rows: plantRows(diag.waveform, name) };
  }), [scopeNames, diag.devices, diag.waveform]);
  const selectedAt = selection?.key === key && selection.start === selected?.start ? selection.at : selected?.representativeAt;
  function chooseHour(hour) {
    if (hour) setSelection({ key, start: hour.start, at: hour.representativeAt });
  }

  if (!peer) return <p className="solar-message">Two plants with readings are needed to compare output.</p>;
  const summary = selected && (selected.gapKwh > 0 ? `${peer} generated ${metric(selected.gapKwh)} kWh less than ${reference}.`
    : selected.gapKwh < 0 ? `${peer} generated ${metric(-selected.gapKwh)} kWh more than ${reference}.` : 'Both plants generated the same estimated energy.');
  const positiveOrZero = (a, b) => a >= 0 && b >= 0;
  const dc = pairedReadings(diag.waveform, selected, peer, reference, 'pvPower', positiveOrZero);
  const current = pairedReadings(diag.waveform, selected, peer, reference, 'pv1Current', positiveOrZero);
  const grid = pairedReadings(diag.waveform, selected, peer, reference, 'RVolt', (a, b) => a > 0 && b > 0);
  const measuresAvailable = [dc, current, grid].some((measure) => measure?.count >= 3);
  const peerTrailsOnDC = dc?.count >= 3 && dc.reference > .2 && dc.peer < dc.reference * .9;
  const acGapPct = selected?.referenceKwh > 0 ? selected.gapKwh / selected.referenceKwh : 0;
  const dcGapPct = dc?.count >= 3 && dc.reference > .2 ? (dc.reference - dc.peer) / dc.reference : null;
  const pvSummary = selected?.gapKwh > 0 && peerTrailsOnDC
    ? `${peer} also had lower PV input in this hour. Check the string current and voltage traces for when the difference opens.`
    : dcGapPct !== null && acGapPct > .1 && acGapPct > dcGapPct + .05
      ? 'The relative gap was larger in AC energy than in average PV input. Inspect the inverter and grid traces together.'
      : null;
  const option = matched.length ? {
    tooltip: { trigger: 'axis', valueFormatter: (value) => value == null ? 'No shared intervals' : `${metric(value)} kWh` },
    grid: { left: 52, right: 14, top: 15, bottom: 29 },
    xAxis: { type: 'time', axisLabel: { formatter: formatSolarTime } },
    yAxis: { type: 'value', axisLabel: { formatter: '{value} kWh' } },
    series: [{ type: 'bar', name: 'Reference minus peer', barMaxWidth: 26,
      data: hours.map((hour) => ({ value: [hour.start, hour.gapKwh], itemStyle: {
        color: hour.gapKwh < 0 ? '#65c7ad' : '#e8a948', opacity: hour.start === selected?.start ? 1 : .62,
      } })),
    }],
  } : null;
  const capacities = [peer, reference].map((name) => diag.devices?.[name]?.dcCapacityKwp);
  return (
    <>
      <FleetComparisonBoard
        diag={diag}
        accounts={accounts}
        settings={settings}
        onSelectAccount={onSelectAccount}
      />
      <RootCauseForensicsPanel diag={diag} accounts={accounts} />
      <div className="comparison-opening">
        <ChartCard title={`Hourly generation gap · ${peer} vs ${reference}`} subtitle={`Positive bars show energy ahead at ${reference}`}
          icon={GitCompare} option={option} heightClass="diagnostic-gap-plot"
          lead={selected && <div className="gap-highlight"><strong>{summary}</strong><span>{selected.intervals}/{selected.possible} shared intervals</span></div>}
          onTimeSelect={(timestamp) => chooseHour(matched[nearestReading(matched, timestamp, 'start')])}
          cursorTimestamp={selected?.start}>
          {!option && <p className="solar-message diagnostic-empty">No shared five-minute AC intervals in this period.</p>}
        </ChartCard>
        <aside className="solar-panel comparison-story">
          <h2>Investigate hourly gap</h2>
          <label className="solar-field" htmlFor="cmp-peer-select">Compare with {reference}
            <select id="cmp-peer-select" name="peerPlant" value={peer} onChange={(event) => setPreferred(event.target.value)}>
              {peers.map((name) => <option key={name}>{name}</option>)}
            </select>
          </label>
          {selected && <>
            <label className="solar-field" htmlFor="cmp-hour-select">Shared hour (IST)
              <select id="cmp-hour-select" name="sharedHour" value={selected.start} onChange={(event) => chooseHour(matched.find((hour) => hour.start === Number(event.target.value)))}>
                {matched.map((hour) => <option key={hour.start} value={hour.start}>{formatSolarTime(hour.start)}</option>)}
              </select>
            </label>
            {names.length > 2 && (
              <label className="solar-field" htmlFor="cmp-trace-scope">Trace scope
                <select id="cmp-trace-scope" name="traceScope" value={traceScope} onChange={(event) => setTraceScope(event.target.value)}>
                  <option value="all">All {names.length} selected plants</option>
                  <option value="pair">{peer} vs {reference} only</option>
                </select>
              </label>
            )}
            {capacities.every((capacity) => capacity > 0) && <p>{metric(selected.peerKwh / capacities[0])} vs {metric(selected.referenceKwh / capacities[1])} kWh/kWp across those intervals</p>}
            {pvSummary && <p className="paired-conclusion">{pvSummary}</p>}
            {!measuresAvailable && <p>Insufficient paired electrical readings to describe this hour.</p>}
          </>}
        </aside>
      </div>
      {selected && <EvidenceTimeline key={`${key}-${selected.start}`} plants={plants}
        begin={selected.start} end={selected.end} selectedAt={selectedAt}
        onSelect={(at) => setSelection({ key, start: selected.start, at })} guide={diag.voltThreshold} comparison
        pairedEvidence={measuresAvailable && <div className="paired-evidence">
          <h4>Observed in this hour</h4>
          <PairedMeasure title="Average PV input" measure={dc} peer={peer} reference={reference} unit="kW" />
          <PairedMeasure title="PV1 current" measure={current} peer={peer} reference={reference} unit="A" />
          <PairedMeasure title="Grid voltage" measure={grid} peer={peer} reference={reference} unit="V" />
        </div>} />}
      <ContextCharts plants={plants} bins={diag.conditionBins} reference={reference} peer={peer} />
    </>
  );
}

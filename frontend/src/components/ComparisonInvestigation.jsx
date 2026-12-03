import { useMemo, useRef, useState } from 'react';
import { ArrowDownRight, BarChart3, CheckCircle2, GitCompare, ScatterChart, ShieldAlert, Sun } from 'lucide-react';
import { completeStringPower, nonnegative } from '../diagnosticReadings';
import { matchedHourlyGaps, nearestReading, pairedReadings } from '../insights';
import { buildPlantColorMap } from '../plantColors';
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
    isoTime: row.isoTime,
    shortTime: row.shortTime,
    ...Object.fromEntries(Object.entries(row).filter(([key]) => key.startsWith(prefix))
      .map(([key, value]) => {
        const field = key.slice(prefix.length);
        return [fieldAliases[field] || field, value];
      })),
  }));
}

function summarizeBandFinding(bins, reference, peerName) {
  const comparable = (bins || []).flatMap((bin) => {
    if (typeof bin !== 'object' || !bin) return [];
    const item = bin.plants?.[peerName];
    if (item?.medianRatio == null || item.n < 3) return [];
    return [{
      bin: bin.bin,
      minKw: bin.minKw,
      maxKw: bin.maxKw,
      pct: Math.round(item.medianRatio * 100),
      n: item.n,
    }];
  });
  if (!comparable.length) return { comparable: [], headline: '' };
  const worst = comparable.reduce((a, b) => (b.pct < a.pct ? b : a), comparable[0]);
  const best = comparable.reduce((a, b) => (b.pct > a.pct ? b : a), comparable[0]);
  const aboveNote = worst.minKw >= 2.0 ? `when ${reference} is above ${worst.minKw} kW` : `in the ${worst.bin} band`;
  const contrast =
    best.bin !== worst.bin && best.pct - worst.pct >= 12
      ? ` (producing ${worst.pct}% of ${reference} across ${worst.n} paired samples vs ${best.pct}% at ${best.bin})`
      : ` (${worst.pct}% of ${reference} across ${worst.n} paired samples)`;
  return {
    comparable,
    headline: `${peerName} falls furthest behind ${aboveNote}${contrast}.`,
  };
}

function PowerBandChart({ bins, reference, peer, color }) {
  const { comparable, headline } = useMemo(
    () => summarizeBandFinding(bins, reference, peer),
    [bins, reference, peer]
  );
  if (!comparable.length) return null;

  const matched = {
    color: [color || '#55d4ef'],
    grid: { left: 46, right: 16, top: 24, bottom: 32 },
    tooltip: {
      trigger: 'axis',
      formatter: (items) => {
        const idx = items?.[0]?.dataIndex ?? 0;
        const entry = comparable[idx];
        if (!entry) return '';
        return `<b>${entry.bin}</b> (${reference} power)<br/>${peer}: <b>${entry.pct}%</b> of ${reference} · ${entry.n} paired readings`;
      },
    },
    xAxis: { type: 'category', data: comparable.map((c) => c.bin) },
    yAxis: { type: 'value', min: 0, max: (val) => Math.max(110, Math.ceil(val.max / 10) * 10), axisLabel: { formatter: '{value}%' } },
    series: [{
      name: `${peer} % of ${reference}`,
      type: 'bar',
      barMaxWidth: 34,
      itemStyle: { borderRadius: [4, 4, 0, 0] },
      data: comparable.map((c) => c.pct),
    }],
  };

  return (
    <section className="sp-card sp-band-card" aria-label="Output under similar reference power">
      {headline && <p className="sp-band-lead"><strong>Key condition finding:</strong> {headline}</p>}
      <ChartCard
        title={`Output under similar ${reference} power`}
        subtitle={`Groups intervals by ${reference} PV1 output band — shows whether the gap widens at high output`}
        icon={BarChart3}
        option={matched}
        heightClass="diagnostic-energy-plot"
      />
    </section>
  );
}

function AdvancedScatterAndHourly({ plants, hourOption, colorMap, matchedHourSelected }) {
  const scatter = useMemo(() => ({
    color: plants.map((p) => colorMap[p.name] || '#55d4ef'),
    tooltip: {
      trigger: 'item',
      formatter: (params) => {
        const [v, a, pKw, timeLabel] = params.value || [];
        const powerStr = pKw != null ? `${Number(pKw).toFixed(2)} kW` : v != null && a != null ? `${((v * a) / 1000).toFixed(2)} kW` : '—';
        return `<b>${params.seriesName}</b><br/>${timeLabel ? `${timeLabel} IST<br/>` : ''}${Number(v).toFixed(1)} V · ${Number(a).toFixed(2)} A · ${powerStr}`;
      },
    },
    legend: { top: 0, left: 16, right: 16, type: 'plain' },
    grid: { left: 48, right: 18, top: 44, bottom: 32 },
    xAxis: { type: 'value', scale: true, axisLabel: { formatter: '{value} V' } },
    yAxis: { type: 'value', min: 0, axisLabel: { formatter: '{value} A' } },
    series: plants.map(({ name, rows }) => ({
      name,
      type: 'scatter',
      symbolSize: 5,
      data: rows
        .filter((row) => nonnegative(row.pv1Volt) > 0 && nonnegative(row.pv1Current) > 0)
        .map((row) => [
          row.pv1Volt,
          row.pv1Current,
          row.pv1Power ?? ((row.pv1Volt * row.pv1Current) / 1000),
          row.isoTime || row.shortTime || formatSolarTime(row.timestamp),
        ]),
    })),
  }), [plants, colorMap]);

  return (
    <details className="solar-disclosure comparison-deeper">
      <summary>Advanced: PV1 voltage vs current scatter &amp; hourly AC gap bars</summary>
      <div className="diagnostic-evidence-plots">
        <ChartCard
          title="PV1 voltage vs current operating points"
          subtitle="Each dot is one 5-min reading (hover for timestamp & PV1 power)"
          icon={ScatterChart}
          option={scatter}
          heightClass="diagnostic-energy-plot"
        />
        {hourOption && (
          <ChartCard
            title="Hourly AC energy gap bar chart"
            subtitle="Positive amber bars show intervals where the reference generated more AC energy"
            icon={GitCompare}
            option={hourOption}
            heightClass="diagnostic-energy-plot"
            cursorTimestamp={matchedHourSelected}
          />
        )}
      </div>
    </details>
  );
}

export default function ComparisonInvestigation({ diag, accounts = [], settings, onSelectAccount }) {
  const { isLight } = useTheme();
  const reference = diag.referencePlant;
  const names = useMemo(() => Object.keys(diag.comparison?.plants || diag.plants || {}), [diag.comparison, diag.plants]);
  const peers = names.filter((name) => name !== reference);
  const colorMap = useMemo(() => buildPlantColorMap(Object.keys(diag.plants || {}), isLight), [diag.plants, isLight]);
  const [preferred, setPreferred] = useState('');
  const [traceScope, setTraceScope] = useState('all');
  const [autoCheckFaults, setAutoCheckFaults] = useState(false);
  const dipSectionRef = useRef(null);

  const defaultPeer = [...peers].sort((a, b) =>
    (diag.comparison?.plants?.[a]?.deltaPct ?? Infinity) - (diag.comparison?.plants?.[b]?.deltaPct ?? Infinity))[0];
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

  function showEvidenceForPlant(targetPeer) {
    setPreferred(targetPeer);
    setSelection(null);
    setAutoCheckFaults(true);
    dipSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  if (!peer) return <p className="solar-message">Two plants with readings are needed to compare output.</p>;
  const summary = selected && (selected.gapKwh > 0 ? `${peer} generated ${metric(selected.gapKwh)} kWh less than ${reference}.`
    : selected.gapKwh < 0 ? `${peer} generated ${metric(-selected.gapKwh)} kWh more than ${reference}.` : 'Both plants generated the same estimated energy.');
  const positiveOrZero = (a, b) => a >= 0 && b >= 0;
  const dc = pairedReadings(diag.waveform, selected, peer, reference, 'pvPower', positiveOrZero);
  const current = pairedReadings(diag.waveform, selected, peer, reference, 'pv1Current', positiveOrZero);
  const grid = pairedReadings(diag.waveform, selected, peer, reference, 'RVolt', (a, b) => a > 0 && b > 0);
  const measuresAvailable = [dc, current, grid].some((measure) => measure?.count >= 3);
  const matchedIntervals = diag.comparison?.matchedIntervals ?? 0;
  const possibleIntervals = diag.comparison?.possibleIntervals ?? 0;
  const usableDays = diag.comparison?.usableDays ?? Object.values(diag.comparison?.byDate || {}).filter((d) => d.matchedIntervals > 0).length;
  const totalDays = diag.comparison?.totalDays ?? Object.keys(diag.comparison?.byDate || {}).length;
  const coveragePct = possibleIntervals > 0 ? Math.round((matchedIntervals / possibleIntervals) * 100) : 0;

  const sortedPeers = [...peers].sort((a, b) => {
    const ga = diag.rootCauses?.[a]?.gapPct ?? diag.comparison?.plants?.[a]?.deltaPct ?? 0;
    const gb = diag.rootCauses?.[b]?.gapPct ?? diag.comparison?.plants?.[b]?.deltaPct ?? 0;
    return ga - gb;
  });

  const hourOption = matched.length ? {
    tooltip: { trigger: 'axis', valueFormatter: (value) => value == null ? 'No shared intervals' : `${metric(value)} kWh` },
    grid: { left: 52, right: 14, top: 15, bottom: 29 },
    xAxis: { type: 'time', axisLabel: { formatter: formatSolarTime } },
    yAxis: { type: 'value', axisLabel: { formatter: '{value} kWh' } },
    series: [{
      type: 'bar',
      name: `${reference} minus ${peer}`,
      barMaxWidth: 26,
      data: hours.map((hour) => ({
        value: [hour.start, hour.gapKwh],
        itemStyle: {
          color: hour.gapKwh < 0 ? '#65c7ad' : '#e8a948',
          opacity: hour.start === selected?.start ? 1 : .62,
        },
      })),
    }],
  } : null;

  return (
    <>
      {/* 1. Plain-English Fleet Landing Answer */}
      <section className="sp-card sp-landing-summary" aria-label="Plain-English fleet summary">
        <div className="sp-flow-head">
          <div>
            <h2 className="sp-card-title">
              <CheckCircle2 size={17} aria-hidden="true" /> Which plant needs attention &amp; what was observed
            </h2>
            <p className="sp-muted-line">
              Comparing {names.length} plants against {reference} · {usableDays}/{totalDays} usable days · {matchedIntervals}/{possibleIntervals} shared intervals ({coveragePct}% coverage)
            </p>
          </div>
        </div>

        <div className="sp-summary-cards">
          {sortedPeers.map((name) => {
            const rc = diag.rootCauses?.[name] || {};
            const st = diag.plants?.[name] || {};
            const acGap = rc.gapPct;
            const behind = acGap != null && acGap <= -10;
            const activeStrings = st.activeStrings || ['PV1'];
            return (
              <article
                className={`sp-summary-row ${behind ? 'is-warn' : ''} ${peer === name ? 'is-focused' : ''}`}
                key={name}
              >
                <div className="sp-summary-head">
                  <div className="sp-forensic-name">
                    <span className="sp-rank-dot" style={{ background: colorMap[name] || '#55d4ef' }} />
                    <strong>{name}</strong>
                    <span className="sp-muted-tag">{activeStrings.join('+')}</span>
                    {st.arraySpec && <span className="sp-muted-tag">· {st.arraySpec}</span>}
                  </div>
                  <div className="sp-flow-badges">
                    {acGap != null ? (
                      <span className={`sp-pill ${behind ? 'sp-pill-warn' : 'sp-pill-emerald'}`}>
                        {acGap > 0 ? `+${metric(acGap)}%` : `${metric(acGap)}%`} vs {reference}
                      </span>
                    ) : (
                      <span className="sp-pill">Insufficient matched AC data</span>
                    )}
                    <button
                      type="button"
                      className="solar-button"
                      onClick={() => showEvidenceForPlant(name)}
                    >
                      Show evidence <ArrowDownRight size={14} aria-hidden="true" />
                    </button>
                  </div>
                </div>

                <p className="sp-summary-sentence">
                  {rc.summarySentence || `${name} compared against ${reference} over ${usableDays} usable day(s).`}
                </p>

                <div className="sp-confidence-strip">
                  <span><b>Observed:</b> {rc.observedLabel || rc.headline || 'Matched telemetry recorded'}</span>
                  <span><b>Possible cause:</b> {rc.possibleCauseLabel || 'Check shading, soiling & panel specs'}</span>
                  <span>
                    <b>Faults:</b>{' '}
                    {(rc.interruptionCount ?? 0) > 0
                      ? `${rc.interruptionCount} sunlit 0W interruption${rc.interruptionCount === 1 ? '' : 's'} (~${rc.interruptionMinutes ?? 0} min) — click Show evidence to check FoxESS fault logs`
                      : st.eventCount > 0
                        ? `${st.eventCount} telemetry disturbance sample(s) — verify fault logs`
                        : 'No disturbance detected in telemetry'}
                  </span>
                </div>
              </article>
            );
          })}
        </div>
      </section>

      {/* 2. Ranked Matched AC Leaderboard & Scorecard */}
      <FleetComparisonBoard
        diag={diag}
        accounts={accounts}
        settings={settings}
        onSelectAccount={onSelectAccount}
      />

      {/* 3. Shared Synchronized Power Chart + Unified Timestamp Dip Table */}
      <section ref={dipSectionRef} id="cmp-dip-evidence" className="sp-dip-section" aria-label="Single power dip and fault inspector">
        <div className="sp-card sp-dip-controls">
          <div className="sp-dip-lead">
            <strong>{selected ? `${formatSolarTime(selected.start)}–${formatSolarTime(selected.end).slice(-5)} IST · ${summary}` : 'Shared timeline inspector'}</strong>
            <span>Tap any point on the power curve to inspect PV kW, amps, volts, AC output, grid volts &amp; faults together</span>
          </div>
          <div className="sp-cmp-fields">
            <label className="solar-field" htmlFor="cmp-peer-select">
              Focus plant vs {reference}
              <select id="cmp-peer-select" name="peerPlant" value={peer} onChange={(event) => { setPreferred(event.target.value); setSelection(null); }}>
                {peers.map((name) => <option key={name}>{name}</option>)}
              </select>
            </label>
            {matched.length > 0 && (
              <label className="solar-field" htmlFor="cmp-hour-select">
                Jump to shared hour (IST)
                <select id="cmp-hour-select" name="sharedHour" value={selected?.start || ''} onChange={(event) => chooseHour(matched.find((hour) => hour.start === Number(event.target.value)))}>
                  {matched.map((hour) => <option key={hour.start} value={hour.start}>{formatSolarTime(hour.start)}</option>)}
                </select>
              </label>
            )}
            {names.length > 2 && (
              <label className="solar-field" htmlFor="cmp-trace-scope">
                Lines on chart
                <select id="cmp-trace-scope" name="traceScope" value={traceScope} onChange={(event) => setTraceScope(event.target.value)}>
                  <option value="all">All {names.length} selected plants</option>
                  <option value="pair">{peer} vs {reference} only</option>
                </select>
              </label>
            )}
          </div>
        </div>

        {selected && (
          <EvidenceTimeline
            key={`${key}-${selected.start}`}
            plants={plants}
            begin={selected.start}
            end={selected.end}
            selectedAt={selectedAt}
            onSelect={(at) => setSelection({ key, start: selected.start, at })}
            guide={diag.voltThreshold}
            comparison
            colorMap={colorMap}
            autoCheckFaults={autoCheckFaults}
            pairedEvidence={measuresAvailable && (
              <div className="paired-evidence">
                <h4>Hour averages ({peer} vs {reference})</h4>
                <PairedMeasure title="Average PV input" measure={dc} peer={peer} reference={reference} unit="kW" />
                <PairedMeasure title="PV1 current" measure={current} peer={peer} reference={reference} unit="A" />
                <PairedMeasure title="Grid voltage" measure={grid} peer={peer} reference={reference} unit="V" />
              </div>
            )}
          />
        )}
      </section>

      {/* 4. Output Under Similar Reference Power with Lead Finding */}
      <PowerBandChart
        bins={diag.conditionBins}
        reference={reference}
        peer={peer}
        color={colorMap[peer] || '#55d4ef'}
      />

      {/* 5. Root-Cause Forensics (AM/PM/Monthly Drift & Panel Configuration) */}
      <RootCauseForensicsPanel diag={diag} accounts={accounts} />

      {/* 6. Advanced Charts (PV1 Voltage vs Current Scatter w/ Timestamp + Hourly AC Gap Bars) */}
      <AdvancedScatterAndHourly
        plants={plants}
        hourOption={hourOption}
        colorMap={colorMap}
        matchedHourSelected={selected?.start}
      />
    </>
  );
}

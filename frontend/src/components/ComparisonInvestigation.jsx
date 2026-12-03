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

function shortBandLabel(binLabel) {
  return String(binLabel || '')
    .replace(/\s*kW$/i, '')
    .replace(/\.00\b/g, '')
    .replace(/(\.\d)0\b/g, '$1')
    .replace('-', '–');
}

function summarizeBandFinding(bins, reference, peerName) {
  const comparable = (bins || []).flatMap((bin) => {
    if (typeof bin !== 'object' || !bin) return [];
    const item = bin.plants?.[peerName];
    if (item?.medianRatio == null || item.n < 3) return [];
    return [{
      bin: bin.bin,
      shortBin: shortBandLabel(bin.bin),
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
    grid: { left: 46, right: 16, top: 24, bottom: 44 },
    tooltip: {
      trigger: 'axis',
      formatter: (items) => {
        const idx = items?.[0]?.dataIndex ?? 0;
        const entry = comparable[idx];
        if (!entry) return '';
        return `<b>${entry.bin}</b> (${reference} power)<br/>${peer}: <b>${entry.pct}%</b> of ${reference} · ${entry.n} paired readings`;
      },
    },
    xAxis: {
      type: 'category',
      data: comparable.map((c) => c.shortBin),
      axisLabel: { interval: 0, rotate: 24, fontSize: 11 },
    },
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
        subtitle={`Bands in kW at ${reference} (PV1) — tap any bar for exact % & paired reading count`}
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
    grid: { left: 48, right: 18, top: plants.length > 2 ? 64 : 44, bottom: 32 },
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
  const [traceScope, setTraceScope] = useState('pair');
  const [autoCheckFaults, setAutoCheckFaults] = useState(false);
  const dipSectionRef = useRef(null);

  const defaultPeer = [...peers].sort((a, b) =>
    (diag.rootCauses?.[a]?.gapPct ?? diag.comparison?.plants?.[a]?.deltaPct ?? Infinity) -
    (diag.rootCauses?.[b]?.gapPct ?? diag.comparison?.plants?.[b]?.deltaPct ?? Infinity))[0];
  const peer = peers.includes(preferred) ? preferred : defaultPeer;
  const [selection, setSelection] = useState(null);
  const [hourScope, setHourScope] = useState('global');
  const key = JSON.stringify([peer, reference, diag.window.begin]);
  const hours = useMemo(() => matchedHourlyGaps(diag.waveform, [reference, peer], peer, reference), [diag.waveform, peer, reference]);
  const matched = hours.filter((hour) => hour.intervals);
  const largest = matched.reduce((winner, hour) => !winner || Math.abs(hour.gapKwh) > Math.abs(winner.gapKwh) ? hour : winner, null);
  const zoomedHour = hourScope === 'global' ? null : matched.find((hour) => hour.start === Number(hourScope));
  const selected = zoomedHour || largest;
  const scopeNames = traceScope === 'all' ? names : [peer, reference].filter(Boolean);
  const plants = useMemo(() => scopeNames.map((name) => {
    const device = diag.devices?.[name];
    return { name, id: device?.id, sn: device?.deviceSN, batteryFree: device?.batteryFree, rows: plantRows(diag.waveform, name) };
  }), [scopeNames, diag.devices, diag.waveform]);
  const timelineBegin = zoomedHour ? zoomedHour.start : (diag.window?.beginMs ?? largest?.start ?? diag.waveform?.[0]?.ts);
  const timelineEnd = zoomedHour ? zoomedHour.end : (diag.window?.endMs ?? largest?.end ?? diag.waveform?.[diag.waveform.length - 1]?.ts);
  const selectedAt =
    selection?.key === key && (!zoomedHour || selection.start === zoomedHour.start)
      ? selection.at
      : largest?.representativeAt;

  function showEvidenceForPlant(targetPeer, { targetTs = null } = {}) {
    const targetHours = matchedHourlyGaps(diag.waveform, [reference, targetPeer], targetPeer, reference).filter((h) => h.intervals);
    const targetLargest = targetHours.reduce((w, h) => !w || Math.abs(h.gapKwh) > Math.abs(w.gapKwh) ? h : w, null);
    const nextAt = targetTs ?? targetLargest?.representativeAt ?? null;
    setPreferred(targetPeer);
    setHourScope('global');
    setSelection(nextAt ? { key: JSON.stringify([targetPeer, reference, diag.window.begin]), start: null, at: nextAt } : null);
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
      {/* 1. Plain-English Fleet Landing Summary First */}
      <section className="sp-card sp-landing-summary" aria-label="Plain-English fleet summary">
        <div className="sp-flow-head">
          <div>
            <h2 className="sp-card-title">
              <CheckCircle2 size={17} aria-hidden="true" /> Which plant needs attention &amp; next action
            </h2>
            <p className="sp-muted-line">
              vs {reference} · {usableDays}/{totalDays} usable days (≥6 shared intervals/day) · {matchedIntervals}/{possibleIntervals} shared intervals ({coveragePct}%)
            </p>
          </div>
        </div>

        <div className="sp-summary-cards">
          {sortedPeers.map((name) => {
            const rc = diag.rootCauses?.[name] || {};
            const st = diag.plants?.[name] || {};
            const acGap = rc.gapPct;
            const behind = acGap != null && acGap <= -10;
            const cov = rc.coveragePct ?? diag.comparison?.plants?.[name]?.coveragePct;
            const pvBadge = st.pvSource === 'pv1Only' ? 'PV1 only' : (st.activeStrings || ['PV1']).join('+');
            const facingLabel = diag.devices?.[name]?.parsedSpec?.facingLabel;
            return (
              <article
                className={`sp-summary-row ${behind ? 'is-warn' : ''} ${peer === name ? 'is-focused' : ''}`}
                key={name}
              >
                <div className="sp-summary-head">
                  <div className="sp-forensic-name">
                    <span className="sp-rank-dot" style={{ background: colorMap[name] || '#55d4ef' }} />
                    <strong>{name}</strong>
                    <span className="sp-muted-tag">{pvBadge}</span>
                    {facingLabel && <span className="sp-muted-tag">· {facingLabel}</span>}
                    {cov != null && <span className="sp-muted-tag">· {Math.round(cov)}% cov</span>}
                  </div>
                  <div className="sp-flow-badges">
                    {acGap != null ? (
                      <span className={`sp-pill ${behind ? 'sp-pill-warn' : 'sp-pill-emerald'}`}>
                        {acGap > 0 ? `+${metric(acGap)}%` : `${metric(acGap)}%`} AC
                      </span>
                    ) : (
                      <span className="sp-pill">Insufficient matched AC</span>
                    )}
                  </div>
                </div>

                <p className="sp-summary-sentence">
                  {rc.summarySentence || `${name} compared against ${reference}.`}
                </p>

                {rc.actions?.[0] && (
                  <p className="sp-summary-next-check">
                    <strong>Next check:</strong> {rc.actions[0]}
                  </p>
                )}

                <div className="sp-flow-badges">
                  <button
                    type="button"
                    className="solar-button"
                    onClick={() => showEvidenceForPlant(name)}
                  >
                    Show evidence <ArrowDownRight size={14} aria-hidden="true" />
                  </button>
                  {rc.primaryInterruptionTs && (
                    <button
                      type="button"
                      className="solar-button"
                      onClick={() => showEvidenceForPlant(name, { targetTs: rc.primaryInterruptionTs })}
                    >
                      View interruption ({rc.primaryInterruptionTime?.slice(-5)})
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      </section>

      {/* 2. Selected Finding Evidence (Synchronized Chart + Unified Timestamp Table + Power Band) */}
      <section ref={dipSectionRef} id="cmp-dip-evidence" className="sp-dip-section" aria-label="Single power dip and fault inspector">
        <div className="sp-card sp-dip-controls">
          <div className="sp-dip-lead">
            <strong>
              {zoomedHour
                ? `${formatSolarTime(zoomedHour.start)}–${formatSolarTime(zoomedHour.end).slice(-5)} IST · ${summary}`
                : `${peer} vs ${reference} (${diag.window.begin} – ${diag.window.end.slice(-5)} IST)`}
            </strong>
            <span>Tap any point on the curve to compare PV input, AC output, grid volts &amp; faults together</span>
          </div>
          <div className="sp-cmp-fields">
            <label className="solar-field" htmlFor="cmp-peer-select">
              Focus plant vs {reference}
              <select id="cmp-peer-select" name="peerPlant" value={peer} onChange={(event) => showEvidenceForPlant(event.target.value)}>
                {peers.map((name) => <option key={name}>{name}</option>)}
              </select>
            </label>
            {matched.length > 0 && (
              <label className="solar-field" htmlFor="cmp-hour-select">
                Time window on power chart
                <select
                  id="cmp-hour-select"
                  name="sharedHour"
                  value={hourScope}
                  onChange={(event) => {
                    const val = event.target.value;
                    setHourScope(val);
                    if (val === 'global') {
                      setSelection(null);
                    } else {
                      const hr = matched.find((hour) => hour.start === Number(val));
                      if (hr) setSelection({ key, start: hr.start, at: hr.representativeAt });
                    }
                  }}
                >
                  <option value="global">Entire global range ({matched.length} shared hrs)</option>
                  {matched.map((hour) => (
                    <option key={hour.start} value={String(hour.start)}>
                      Zoom 1h: {formatSolarTime(hour.start)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {names.length > 2 && (
              <label className="solar-field" htmlFor="cmp-trace-scope">
                Lines on chart
                <select id="cmp-trace-scope" name="traceScope" value={traceScope} onChange={(event) => setTraceScope(event.target.value)}>
                  <option value="pair">{peer} vs {reference} only</option>
                  <option value="all">All {names.length} selected plants</option>
                </select>
              </label>
            )}
          </div>
        </div>

        {timelineBegin != null && timelineEnd != null && (
          <EvidenceTimeline
            key={`${key}-${hourScope}-${timelineBegin}`}
            plants={plants}
            begin={timelineBegin}
            end={timelineEnd}
            selectedAt={selectedAt}
            onSelect={(at) => setSelection({ key, start: zoomedHour?.start ?? null, at })}
            guide={diag.voltThreshold}
            comparison
            colorMap={colorMap}
            autoCheckFaults={autoCheckFaults}
            pairedEvidence={measuresAvailable && (
              <div className="paired-evidence">
                <h4>{zoomedHour ? `Hour averages (${formatSolarTime(zoomedHour.start)} IST)` : `Peak-gap hour averages (${selected ? formatSolarTime(selected.start) : ''})`}</h4>
                <PairedMeasure title="Average PV input" measure={dc} peer={peer} reference={reference} unit="kW" />
                <PairedMeasure title="PV1 current" measure={current} peer={peer} reference={reference} unit="A" />
                <PairedMeasure title="Grid voltage" measure={grid} peer={peer} reference={reference} unit="V" />
              </div>
            )}
          />
        )}
      </section>

      <PowerBandChart
        bins={diag.conditionBins}
        reference={reference}
        peer={peer}
        color={colorMap[peer] || '#55d4ef'}
      />

      {/* 3. Full Fleet Matched AC Leaderboard & Scorecard */}
      <FleetComparisonBoard
        diag={diag}
        accounts={accounts}
        settings={settings}
        onSelectAccount={onSelectAccount}
      />

      {/* 4. Detailed Forensics & Advanced Charts */}
      <RootCauseForensicsPanel diag={diag} accounts={accounts} />

      <AdvancedScatterAndHourly
        plants={plants}
        hourOption={hourOption}
        colorMap={colorMap}
        matchedHourSelected={selected?.start}
      />
    </>
  );
}

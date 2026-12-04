import { useEffect, useMemo, useState } from 'react';
import {
  CalendarRange,
  CheckCircle2,
  Clock,
  Cpu,
  FlaskConical,
  SearchCheck,
  Sparkles,
  Sun,
  Wrench,
  Zap,
} from 'lucide-react';
import { getCompareMonthly } from '../api';
import { buildPlantColorMap } from '../plantColors';
import { useTheme } from '../theme';
import { ChartCard } from './EChart';
import PanelCleaningTracker from './PanelCleaningTracker';

const fmt = (value, digits = 1) =>
  value == null ? '—' : Number(value.toFixed(digits)).toLocaleString('en-IN');

const CATEGORY_BADGES = {
  leader: { label: 'Reference leader', tone: 'sp-pill-emerald' },
  morning_shade: { label: 'Recurring AM PV1 deficit', tone: 'sp-pill-warn' },
  afternoon_shade: { label: 'Recurring PM PV1 deficit', tone: 'sp-pill-warn' },
  dc_derate: { label: 'Lower PV1 current', tone: 'sp-pill-accent' },
  inverter: { label: 'Low conversion eff', tone: 'sp-pill-warn' },
  healthy: { label: 'No telemetry disturbance', tone: 'sp-pill-emerald' },
};

const HOUR_CHANNELS = [
  { id: 'dcKw', label: 'Total PV DC (kW)', unit: 'kW', icon: Sun },
  { id: 'pvCurrent', label: 'PV1 current (A)', unit: 'A', icon: Zap },
  { id: 'pvVolt', label: 'PV1 voltage (V)', unit: 'V', icon: Cpu },
];

export default function RootCauseForensicsPanel({ diag, accounts = [] }) {
  const { isLight } = useTheme();
  const [hourMetric, setHourMetric] = useState('dcKw');
  const [monthlyRes, setMonthlyRes] = useState(null);

  const accountIds = useMemo(() => accounts.map((a) => a.id), [accounts]);
  const monthKey = JSON.stringify(accountIds);

  useEffect(() => {
    let cancelled = false;
    getCompareMonthly({ accountIds })
      .then((data) => {
        if (!cancelled) setMonthlyRes({ key: monthKey, data });
      })
      .catch(() => {
        if (!cancelled) setMonthlyRes({ key: monthKey, error: true });
      });
    return () => {
      cancelled = true;
    };
  }, [accountIds, monthKey]);

  const colorMap = useMemo(
    () => buildPlantColorMap(Object.keys(diag.plants || {}), isLight),
    [diag.plants, isLight]
  );

  const rootCauses = diag.rootCauses || {};
  const orderedNames = useMemo(() => {
    const stats = diag.plants || {};
    return Object.keys(rootCauses).sort((a, b) => {
      const sa = stats[a]?.matchedAcSpecificYield ?? stats[a]?.matchedAcKwh ?? -1;
      const sb = stats[b]?.matchedAcSpecificYield ?? stats[b]?.matchedAcKwh ?? -1;
      return sb - sa;
    });
  }, [diag.plants, rootCauses]);

  // 1. Hourly Solar Day Shape chart (06:00 .. 18:00) + Outdoor GHI Sunlight Overlay
  const hourlyOption = useMemo(() => {
    const profile = diag.hourlyProfile || [];
    if (!profile.length || !orderedNames.length) return null;
    const ch = HOUR_CHANNELS.find((c) => c.id === hourMetric) || HOUR_CHANNELS[0];
    const labels = profile.map((h) => h.label);
    const hasGhi = hourMetric === 'dcKw' && profile.some((h) => h.ghiWm2 != null);
    const legendNames = [...orderedNames, ...(hasGhi ? ['Outdoor sun (W/m²)'] : [])];
    return {
      color: [...orderedNames.map((n) => colorMap[n] || '#55d4ef'), ...(hasGhi ? ['#94a3b8'] : [])],
      tooltip: {
        trigger: 'axis',
        valueFormatter: (v, idx) => {
          if (v == null) return '—';
          if (hasGhi && idx === orderedNames.length) return `${fmt(v, 0)} W/m²`;
          return `${fmt(v, ch.id === 'pvVolt' ? 0 : 2)} ${ch.unit}`;
        },
      },
      legend: { top: 0, left: 16, right: 16, type: 'plain', data: legendNames },
      grid: { left: 48, right: hasGhi ? 52 : 16, top: legendNames.length > 2 ? 64 : 44, bottom: 26 },
      xAxis: { type: 'category', data: labels },
      yAxis: hasGhi
        ? [
            { type: 'value', min: 0, axisLabel: { formatter: `{value} ${ch.unit}` } },
            { type: 'value', min: 0, splitLine: { show: false }, axisLabel: { formatter: '{value} W/m²' } },
          ]
        : {
            type: 'value',
            scale: ch.id === 'pvVolt',
            min: ch.id === 'pvVolt' ? undefined : 0,
            axisLabel: { formatter: `{value} ${ch.unit}` },
          },
      series: [
        ...orderedNames.map((name) => ({
          name,
          type: 'line',
          smooth: 0.25,
          symbolSize: 5,
          lineStyle: { width: name === diag.referencePlant ? 2.8 : 2.1 },
          data: profile.map((h) => h.plants?.[name]?.[ch.id] ?? null),
        })),
        ...(hasGhi
          ? [
              {
                name: 'Outdoor sun (W/m²)',
                type: 'line',
                yAxisIndex: 1,
                smooth: 0.25,
                showSymbol: false,
                lineStyle: { width: 1.8, type: 'dashed' },
                data: profile.map((h) => h.ghiWm2 ?? null),
              },
            ]
          : []),
      ],
    };
  }, [diag.hourlyProfile, diag.referencePlant, orderedNames, hourMetric, colorMap]);

  // 2. Monthly Drift Bar Chart (Sep -> Dec etc.)
  const monthlyData = monthlyRes?.key === monthKey ? monthlyRes.data : null;
  const monthlyOption = useMemo(() => {
    if (!monthlyData?.months?.length || !monthlyData?.plants?.length) return null;
    const indices = monthlyData.monthIndices || [];
    const byName = new Map(monthlyData.plants.map((p) => [p.name, p]));
    const orderedMonthly = orderedNames.map((n) => byName.get(n)).filter(Boolean);
    const list = orderedMonthly.length ? orderedMonthly : monthlyData.plants;
    return {
      color: list.map((pl) => colorMap[pl.name] || '#55d4ef'),
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        valueFormatter: (v) => (v == null ? '—' : `${fmt(v, 1)} kWh`),
      },
      legend: { top: 0, left: 16, right: 16, type: 'plain' },
      grid: { left: 50, right: 14, top: 44, bottom: 26 },
      xAxis: { type: 'category', data: monthlyData.months },
      yAxis: { type: 'value', axisLabel: { formatter: '{value} kWh' } },
      series: list.map((pl) => ({
        name: pl.name,
        type: 'bar',
        barMaxWidth: 24,
        itemStyle: { borderRadius: [4, 4, 0, 0] },
        data: indices.map((idx) => pl.monthlyKwh?.[idx] ?? 0),
      })),
    };
  }, [monthlyData, orderedNames, colorMap]);

  if (!orderedNames.length) return null;

  const hypotheses = diag.hypotheses || [];
  const activeHourChannel = HOUR_CHANNELS.find((c) => c.id === hourMetric) || HOUR_CHANNELS[0];

  return (
    <section className="sp-forensics-section" aria-label="Root-cause forensics and inverter vs array diagnosis">
      <div className="sp-flow-head">
        <div>
          <h2 className="sp-card-title">
            <SearchCheck size={18} aria-hidden="true" /> Root-cause forensics: inverter vs array &amp; shade
          </h2>
          <p className="sp-muted-line">
            Separates observed telemetry, inferred pattern hypotheses, conversion efficiency, and monthly drift against {diag.referencePlant}
          </p>
        </div>
      </div>

      {/* Per-Plant Root-Cause Diagnostic Cards */}
      <div className="sp-forensic-grid">
        {orderedNames.map((name) => {
          const rc = rootCauses[name];
          if (!rc) return null;
          const badge = CATEGORY_BADGES[rc.category] || CATEGORY_BADGES.healthy;
          const color = colorMap[name] || '#55d4ef';
          const monthlyMeta = monthlyData?.plants?.find((p) => p.name === name);
          const installDate = monthlyMeta?.installDate;
          const devMeta = diag.devices?.[name] || diag.plants?.[name] || {};
          const activeStrings = devMeta.activeStrings || ['PV1'];
          const arraySpec = devMeta.arraySpec;
          const timeBars = [
            ['AM', rc.morningRatio],
            ['Noon', rc.middayRatio],
            ['PM', rc.afternoonRatio],
          ];

          return (
            <article className="sp-card sp-forensic-card" key={name}>
              <div className="sp-forensic-top">
                <div className="sp-forensic-name">
                  <span className="sp-rank-dot" style={{ background: color }} />
                  <strong>{name}</strong>
                  <small className="sp-muted-tag">{activeStrings.join('+')}</small>
                  {arraySpec && <small className="sp-muted-tag">· {arraySpec}</small>}
                  {installDate && <small className="sp-muted-tag">· Since {installDate}</small>}
                </div>
                <div className="sp-flow-badges">
                  <span
                    className={`sp-pill ${
                      rc.inverterStatus === 'unknown' || rc.efficiencyPct == null
                        ? ''
                        : rc.inverterHealthy
                          ? 'sp-pill-emerald'
                          : 'sp-pill-warn'
                    }`}
                  >
                    {rc.inverterStatus !== 'unknown' && rc.inverterHealthy ? <CheckCircle2 size={12} aria-hidden="true" /> : null}
                    {rc.inverterStatus === 'unknown' || rc.efficiencyPct == null
                      ? 'Conversion efficiency N/A (not verified)'
                      : `Conversion efficiency · ${fmt(rc.efficiencyPct, 1)}%`}
                  </span>
                  <span className={`sp-pill ${badge.tone}`}>{badge.label}</span>
                </div>
              </div>

              <h3 className="sp-forensic-headline">{rc.headline}</h3>

              {/* Morning / Midday / Afternoon share vs Reference */}
              <div className="sp-day-split" aria-label={`${name} time-of-day PV1 ratio vs ${diag.referencePlant}`}>
                {timeBars.map(([lbl, ratio]) => {
                  const pct = ratio != null ? Math.min(130, Math.round(ratio * 100)) : null;
                  const tone = pct == null ? '' : pct < 70 ? 'is-low' : pct >= 95 ? 'is-ok' : 'is-mid';
                  return (
                    <div className="sp-split-cell" key={lbl}>
                      <div className="sp-split-row">
                        <span>{lbl}</span>
                        <b>{pct != null ? `${pct}%` : '—'}</b>
                      </div>
                      <div className="sp-meter-track">
                        <span
                          className={`sp-quota-fill ${tone || 'is-ok'}`}
                          style={{ width: `${Math.min(100, pct ?? 0)}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>

              <dl className="sp-forensic-specs">
                <div>
                  <dt>Max idle V (≤0.1 A) / V @ peak PV1</dt>
                  <dd>{rc.vocMax != null ? `${fmt(rc.vocMax, 0)}V` : '—'} / {rc.vmpAtPeak != null ? `${fmt(rc.vmpAtPeak, 0)}V` : '—'}</dd>
                </div>
                <div>
                  <dt>Current at peak power</dt>
                  <dd>{rc.impAtPeak != null ? `${fmt(rc.impAtPeak, 1)}A` : '—'} {rc.peakTime ? <small>@ {rc.peakTime.slice(-5)}</small> : null}</dd>
                </div>
                <div>
                  <dt>Interruptions (sunlit 0W)</dt>
                  <dd>
                    {(rc.interruptionCount ?? 0) > 0
                      ? `${rc.interruptionCount} event${rc.interruptionCount === 1 ? '' : 's'} · ${rc.interruptionMinutes ?? 0} min`
                      : '0 events'}
                    {rc.highGridCount > 0 ? <small> · {rc.highGridCount} high-V</small> : null}
                  </dd>
                </div>
              </dl>

              <ul className="sp-forensic-reasons">
                {(rc.reasons || []).map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>

              <div className="sp-forensic-action">
                <Wrench size={13} aria-hidden="true" />
                <span><b>Next check:</b> {rc.actions?.[0]}</span>
              </div>
            </article>
          );
        })}
      </div>

      {/* Interactive Forensic Chart synced to Global Compare Range */}
      <ChartCard
        title={`Solar day shape (06:00–18:00) · ${activeHourChannel.label}`}
        subtitle="Hourly average across global window (dashed gray = Open-Meteo outdoor sunlight W/m²)"
        icon={Clock}
        option={hourlyOption}
        heightClass="sp-forensic-plot"
        lead={
          <div className="plant-trace-tabs" aria-label="Hourly forensic channel">
            {HOUR_CHANNELS.map(({ id, label, icon: Icon }) => (
              <button
                type="button"
                key={id}
                aria-pressed={hourMetric === id}
                onClick={() => setHourMetric(id)}
              >
                <Icon size={14} aria-hidden="true" /> {label}
              </button>
            ))}
          </div>
        }
      />

      {diag.weather && (
        <section className="sp-card sp-weather-card" aria-label="Local sunlight and weather correlation">
          <div className="sp-flow-head">
            <div>
              <h3 className="sp-card-title">
                <Sun size={16} aria-hidden="true" /> Outdoor sunlight &amp; weather correlation ({diag.weather.locationLabel})
              </h3>
              <p className="sp-muted-line">{diag.weather.note}</p>
            </div>
            <div className="sp-flow-badges">
              <span className="sp-pill sp-pill-cyan">{diag.weather.daytimeIrradiationKwhM2} kWh/m² sun</span>
              {diag.weather.meanCloudPct != null && (
                <span className="sp-pill">{diag.weather.meanCloudPct}% avg cloud · {diag.weather.meanTempC}°C</span>
              )}
            </div>
          </div>
          <div className="sp-weather-grid">
            {orderedNames.map((name) => {
              const pw = diag.weather.plants?.[name];
              if (!pw) return null;
              return (
                <div className="sp-weather-item" key={`wx-${name}`}>
                  <div className="sp-forensic-name">
                    <span className="sp-rank-dot" style={{ background: colorMap[name] || '#55d4ef' }} />
                    <strong>{name}</strong>
                    {pw.facingLabel && <span className="sp-muted-tag">· {pw.facingLabel}</span>}
                  </div>
                  <div className="sp-weather-metrics">
                    <span>{pw.tilted ? 'Tilted sun:' : 'Sky sun:'} <b>{pw.irradKwhM2 != null ? `${pw.irradKwhM2} kWh/m²` : '—'}</b></span>
                    {pw.expectedAcKwh != null && (
                      <span>Exp (~78%): <b>~{fmt(pw.expectedAcKwh, 1)} kWh</b>{pw.actualVsExpectedPct != null ? ` (${pw.actualVsExpectedPct}%)` : ''}</span>
                    )}
                    <span>Corr r: <b>{pw.ghiPearsonR != null ? pw.ghiPearsonR.toFixed(2) : '—'}</b></span>
                    <span>Weather PR: <b>{pw.performanceRatioPct != null ? `${pw.performanceRatioPct}%` : '—'}</b></span>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      <PanelCleaningTracker
        accounts={accounts}
        referenceName={diag.referencePlant}
        title="Fleet panel cleaning &amp; soiling tracker"
      />

      {/* Long-Term Archive (not scoped to short Compare window) */}
      <details className="solar-disclosure sp-hypotheses-box">
        <summary>
          <CalendarRange size={15} aria-hidden="true" />
          <span>Long-term seasonal archive · Monthly yield history ({monthlyData?.year || 2026}, all months)</span>
        </summary>
        <div style={{ marginTop: 10 }}>
          <ChartCard
            title={`Monthly yield history (${monthlyData?.year || 2026})`}
            subtitle="Full-year multi-month archive — shows whether plants started equal or drifted over seasons"
            icon={CalendarRange}
            option={monthlyOption}
            heightClass="sp-forensic-plot"
          >
            {!monthlyOption && (
              <p className="solar-message diagnostic-empty">
                {monthlyRes?.error ? 'Monthly comparison report is temporarily unavailable.' : 'Loading multi-month energy history…'}
              </p>
            )}
          </ChartCard>
        </div>
      </details>

      {/* Scientific Hypothesis Checks */}
      {hypotheses.length > 0 && (
        <details className="solar-disclosure sp-hypotheses-box">
          <summary>
            <FlaskConical size={15} aria-hidden="true" />
            <span>Engineering hypothesis checks ({hypotheses.length} tested across fleet)</span>
            <Sparkles size={13} aria-hidden="true" />
          </summary>
          <div className="sp-hypotheses-grid">
            {hypotheses.map((h) => {
              const tone =
                h.status === 'Supported' ? 'sp-pill-accent' : h.status === 'Contradicted' ? 'sp-pill-emerald' : '';
              return (
                <div className="sp-hyp-item" key={h.id}>
                  <div className="sp-hyp-head">
                    <strong>{h.hypothesis}</strong>
                    <span className={`sp-pill ${tone}`}>{h.status}</span>
                  </div>
                  <p>{h.evidence}</p>
                  {h.caveat && <small>{h.caveat}</small>}
                </div>
              );
            })}
          </div>
        </details>
      )}
    </section>
  );
}

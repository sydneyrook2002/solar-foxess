import { useMemo, useState } from 'react';
import {
  Activity,
  Award,
  BarChart3,
  Cpu,
  Gauge,
  Scale,
  ShieldAlert,
  Sun,
  Thermometer,
  TrendingDown,
  UtilityPole,
  Zap,
} from 'lucide-react';
import { readingNumber } from '../insights';
import { buildPlantColorMap } from '../plantColors';
import { formatSolarClock, formatSolarTime } from '../solarTime';
import { useTheme } from '../theme';
import { ChartCard } from './EChart';

const fmt = (value, digits = 2) =>
  value == null ? '—' : Number(value.toFixed(digits)).toLocaleString('en-IN');

const METRIC_TABS = [
  { id: 'ac', label: 'AC power (kW)', unit: 'kW', icon: Activity },
  { id: 'yield', label: 'AC / kWp', unit: 'kW/kWp', icon: Scale },
  { id: 'dc', label: 'Total PV (kW)', unit: 'kW', icon: Sun },
  { id: 'pvVolt', label: 'PV1 voltage (V)', unit: 'V', icon: Zap },
  { id: 'gridVolt', label: 'Grid voltage (V)', unit: 'V', icon: UtilityPole },
  { id: 'temp', label: 'Inverter temp (°C)', unit: '°C', icon: Thermometer },
];

export default function FleetComparisonBoard({ diag, accounts = [], settings, onSelectAccount }) {
  const { isLight } = useTheme();
  const [chartTab, setChartTab] = useState('ac');

  const tariff = readingNumber(settings?.tariffPerKwh) || 0;
  const currency = settings?.currencySymbol || '₹';
  const reference = diag.referencePlant;
  const voltThreshold = diag.voltThreshold || 245;

  const colorMap = useMemo(
    () => buildPlantColorMap(Object.keys(diag.plants || {}), isLight),
    [diag.plants, isLight]
  );

  // Build unified ranked rows across ALL N selected plants using strict matched AC energy
  const matchedIntervals = diag.comparison?.matchedIntervals ?? 0;
  const possibleIntervals = diag.comparison?.possibleIntervals ?? 0;
  const usableDays = diag.comparison?.usableDays ?? Object.values(diag.comparison?.byDate || {}).filter((d) => d.matchedIntervals > 0).length;
  const totalDays = diag.comparison?.totalDays ?? Object.keys(diag.comparison?.byDate || {}).length;
  const matchedCoveragePct =
    possibleIntervals > 0 ? Math.round((matchedIntervals / possibleIntervals) * 100) : 0;

  const ranked = useMemo(() => {
    const cmpPlants = diag.comparison?.plants || {};
    const statsPlants = diag.plants || {};
    const rawCorr = diag.correlations?.plantVsPlantRaw?.[reference] || {};
    const names = Object.keys(statsPlants);
    const allHaveCapacity = names.length > 0 && names.every((n) => (statsPlants[n]?.dcCapacityKwp || 0) > 0);

    const rows = names.map((name) => {
      const st = statsPlants[name] || {};
      const cm = cmpPlants[name] || {};
      const hasMatchedAc = matchedIntervals > 0 && cm.energyKwh != null;
      const energyKwh = hasMatchedAc ? cm.energyKwh : null;
      const dcKwp = st.dcCapacityKwp || null;
      const specYield =
        hasMatchedAc && dcKwp > 0
          ? cm.specificYield ?? energyKwh / dcKwp
          : null;
      const corrR = name === reference ? 1 : rawCorr[name]?.r ?? null;
      const accountMatch = accounts.find((a) => a.id === st.id || a.name === name);
      const estValue = energyKwh != null && tariff > 0 ? energyKwh * tariff : null;
      const activeStrings = st.activeStrings || ['PV1'];

      return {
        id: accountMatch?.id || st.id,
        name,
        dcKwp,
        arraySpec: accountMatch?.arraySpec || st.arraySpec || '',
        activeStrings,
        pvSource: st.pvSource || 'pvPower',
        deviceCount: st.deviceCount || 1,
        energyKwh,
        coveragePct: cm.coveragePct ?? null,
        missingSamples: cm.missingSamples ?? null,
        dcEnergyKwh: st.integratedWindowKwh ?? null,
        estValue,
        specYield,
        peakTotalPvPower: st.peakTotalPvPower ?? st.peakPvPower,
        peakPvPower: st.peakPvPower,
        meanEfficiencyPct: st.meanEfficiencyPct,
        meanPvVolt: st.meanPvVolt,
        meanPvCurrent: st.meanPvCurrent,
        meanGridVolt: st.meanGridVolt,
        maxGridVolt: st.maxGridVolt,
        meanInvTemp: st.meanInvTemp,
        eventCount: st.eventCount || 0,
        corrR,
        deltaPctVsRef: hasMatchedAc ? cm.deltaPct ?? null : null,
      };
    });

    const metricFor = (row) => (allHaveCapacity ? row.specYield : row.energyKwh);
    rows.sort((a, b) => (metricFor(b) ?? -1) - (metricFor(a) ?? -1));

    const leader = rows[0];
    const leaderScore = leader ? metricFor(leader) : null;

    return rows.map((row, index) => {
      const score = metricFor(row);
      const gapVsLeaderPct =
        leaderScore && score != null && leaderScore > 0 ? ((score - leaderScore) / leaderScore) * 100 : null;
      return {
        ...row,
        allHaveCapacity,
        rank: index + 1,
        color: colorMap[row.name] || '#55d4ef',
        gapVsLeaderPct,
      };
    });
  }, [diag, matchedIntervals, reference, accounts, tariff, colorMap]);

  const leader = ranked[0] || null;
  const trailer = ranked.length > 1 ? ranked[ranked.length - 1] : null;
  const mostEfficient = [...ranked]
    .filter((r) => r.meanEfficiencyPct != null)
    .sort((a, b) => b.meanEfficiencyPct - a.meanEfficiencyPct)[0] || null;
  const highestVoltage = [...ranked]
    .filter((r) => r.maxGridVolt != null)
    .sort((a, b) => b.maxGridVolt - a.maxGridVolt)[0] || null;
  const lowestCoveragePlant = [...ranked]
    .filter((r) => r.coveragePct != null)
    .sort((a, b) => a.coveragePct - b.coveragePct)[0] || null;

  // Trailer diagnosis summary
  const trailerClue = useMemo(() => {
    if (!leader || !trailer || leader.name === trailer.name) return '';
    const bits = [];
    if (trailer.gapVsLeaderPct != null) {
      bits.push(`${fmt(Math.abs(trailer.gapVsLeaderPct), 1)}% behind ${leader.name}`);
    }
    if (
      leader.meanPvCurrent != null &&
      trailer.meanPvCurrent != null &&
      leader.meanPvCurrent > 0 &&
      trailer.meanPvCurrent < leader.meanPvCurrent * 0.9
    ) {
      bits.push(`lower string current (${fmt(trailer.meanPvCurrent, 1)} vs ${fmt(leader.meanPvCurrent, 1)} A)`);
    }
    if (trailer.maxGridVolt != null && trailer.maxGridVolt >= voltThreshold) {
      bits.push(`grid peak ${fmt(trailer.maxGridVolt, 0)} V`);
    }
    if (trailer.eventCount > leader.eventCount) {
      bits.push(`${trailer.eventCount} events logged`);
    }
    return bits.join(' · ') || 'Compare hourly curves below for interval differences';
  }, [leader, trailer, voltThreshold]);

  // Multi-plant N-series overlay option
  const overlayOption = useMemo(() => {
    const waveform = diag.waveform || [];
    if (!waveform.length || !ranked.length) return null;

    const spanMs =
      waveform.length >= 2 ? waveform[waveform.length - 1].ts - waveform[0].ts : 0;
    const shortClock = spanMs > 0 && spanMs <= 24 * 3_600_000;

    const series = ranked.map((plant) => {
      const prefix = `${plant.name}__`;
      const data = waveform.map((row) => {
        let val = null;
        if (chartTab === 'ac') {
          val = readingNumber(row[`${prefix}generationPower`]);
        } else if (chartTab === 'yield') {
          const p = readingNumber(row[`${prefix}generationPower`]);
          val = p != null && plant.dcKwp > 0 ? p / plant.dcKwp : null;
        } else if (chartTab === 'dc') {
          val = plant.pvSource === 'pv1Partial'
            ? readingNumber(row[`${prefix}pvPower`])
            : (readingNumber(row[`${prefix}pvPower`]) ?? readingNumber(row[`${prefix}pv1Power`]));
        } else if (chartTab === 'pvVolt') {
          const v = readingNumber(row[`${prefix}pv1Volt`]);
          val = v !== null && v > 0 ? v : null;
        } else if (chartTab === 'gridVolt') {
          const v = readingNumber(row[`${prefix}RVolt`]);
          val = v !== null && v > 0 ? v : null;
        } else if (chartTab === 'temp') {
          val = readingNumber(row[`${prefix}invTemp`]);
        }
        return [row.ts, val];
      });
      return {
        name: plant.name,
        type: 'line',
        smooth: 0.16,
        showSymbol: false,
        connectNulls: false,
        lineStyle: { width: plant.rank === 1 ? 2.5 : 2 },
        data,
      };
    });

    if (!series.some((s) => s.data.some(([, v]) => v !== null))) return null;
    const activeTab = METRIC_TABS.find((t) => t.id === chartTab) || METRIC_TABS[0];

    return {
      color: ranked.map((p) => p.color),
      tooltip: {
        trigger: 'axis',
        valueFormatter: (v) => (v == null ? 'No reading' : `${fmt(v, 2)} ${activeTab.unit}`),
      },
      legend: { top: 0, left: 16, right: 16, type: 'plain' },
      grid: { left: 48, right: 18, top: ranked.length > 2 ? 64 : 44, bottom: 26 },
      xAxis: {
        type: 'time',
        axisLabel: {
          formatter: shortClock ? formatSolarClock : formatSolarTime,
          showMinLabel: true,
          showMaxLabel: true,
          hideOverlap: true,
        },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        scale: chartTab === 'pvVolt' || chartTab === 'gridVolt' || chartTab === 'temp',
        min: chartTab === 'ac' || chartTab === 'dc' || chartTab === 'yield' ? 0 : undefined,
        axisLabel: { formatter: `{value} ${activeTab.unit}` },
      },
      series: series.map((s, idx) =>
        idx === 0 && chartTab === 'gridVolt'
          ? {
              ...s,
              markLine: {
                silent: true,
                symbol: 'none',
                lineStyle: { color: '#fb7185', type: 'dashed' },
                label: { formatter: `${voltThreshold} V guide`, position: 'insideEndTop', color: '#fb7185' },
                data: [{ yAxis: voltThreshold }],
              },
            }
          : s
      ),
    };
  }, [diag.waveform, ranked, chartTab, voltThreshold]);

  // N-Plant Energy & Specific Yield ranking bar chart
  const rankBarOption = useMemo(() => {
    if (!ranked.length) return null;
    const reversed = [...ranked].reverse();
    return {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        valueFormatter: (v) => (v == null ? '—' : fmt(v, 2)),
      },
      grid: { left: 96, right: 24, top: 18, bottom: 28 },
      xAxis: { type: 'value', splitNumber: 3, axisLabel: { formatter: '{value} kWh', hideOverlap: true } },
      yAxis: {
        type: 'category',
        data: reversed.map((r) => r.name),
        axisTick: { show: false },
      },
      series: [
        {
          name: 'AC Energy (kWh)',
          type: 'bar',
          barMaxWidth: 26,
          itemStyle: { borderRadius: [0, 5, 5, 0] },
          data: reversed.map((r) => ({
            value: r.energyKwh ?? 0,
            itemStyle: { color: r.color },
          })),
        },
      ],
    };
  }, [ranked]);

  const fleetInsights = useMemo(() => {
    const items = [...(diag.findings || [])];
    if (ranked.length >= 2 && leader && trailer && leader.name !== trailer.name && leader.energyKwh != null && trailer.energyKwh != null) {
      const kwhDiff = leader.energyKwh - trailer.energyKwh;
      const leaderMetric = leader.allHaveCapacity && leader.specYield != null
        ? `${fmt(leader.specYield, 2)} kWh/kWp`
        : `${fmt(leader.energyKwh, 2)} kWh`;
      const trailerMetric = trailer.allHaveCapacity && trailer.specYield != null
        ? `${fmt(trailer.specYield, 2)} kWh/kWp`
        : `${fmt(trailer.energyKwh, 2)} kWh`;
      items.unshift({
        id: 'fleet-spread',
        plant: `${leader.name} vs ${trailer.name}`,
        title: `${leader.name} leads ${ranked.length} plants at ${leaderMetric}; ${trailer.name} trails at ${trailerMetric}`,
        observed: `Matched AC spread across the window: ${fmt(kwhDiff, 2)} kWh${tariff > 0 ? ` (${currency}${fmt(kwhDiff * tariff, 0)})` : ''}.`,
        supportingMetrics: trailerClue,
      });
    }
    return items;
  }, [diag.findings, ranked.length, leader, trailer, tariff, currency, trailerClue]);

  const activeMetric = METRIC_TABS.find((t) => t.id === chartTab) || METRIC_TABS[0];

  return (
    <section className="sp-fleet-board" aria-label="Multi-plant fleet comparison">
      {/* Fleet Standings Cards (AC benchmark, Coverage, Efficiency, Grid Peak) */}
      <div className="sp-health-grid">
        {leader && (
          <div className="sp-health-card is-ok">
            <div className="sp-health-top">
              <span className="sp-health-label">
                <Award size={14} aria-hidden="true" /> Top AC performer (#1/{ranked.length})
              </span>
            </div>
            <strong>{leader.name}</strong>
            <small>
              {leader.energyKwh == null
                ? 'Insufficient matched AC data'
                : `${leader.allHaveCapacity && leader.specYield != null ? `${fmt(leader.specYield, 2)} kWh/kWp · ` : ''}${fmt(leader.energyKwh, 2)} kWh${leader.estValue != null ? ` (${currency}${fmt(leader.estValue, 0)})` : ''}`}
            </small>
          </div>
        )}

        {lowestCoveragePlant && (
          <div className={`sp-health-card ${lowestCoveragePlant.coveragePct < 75 ? 'is-warn' : ''}`}>
            <div className="sp-health-top">
              <span className="sp-health-label">
                <BarChart3 size={14} aria-hidden="true" /> Matched AC coverage
              </span>
            </div>
            <strong>{matchedCoveragePct}% shared ({usableDays}/{totalDays} days)</strong>
            <small>
              Lowest site: {lowestCoveragePlant.name} ({fmt(lowestCoveragePlant.coveragePct, 0)}% · {lowestCoveragePlant.missingSamples} missing)
            </small>
          </div>
        )}

        {mostEfficient && (
          <div className="sp-health-card is-ok">
            <div className="sp-health-top">
              <span className="sp-health-label">
                <Gauge size={14} aria-hidden="true" /> Best conversion
              </span>
            </div>
            <strong>{mostEfficient.name} · {fmt(mostEfficient.meanEfficiencyPct, 1)}%</strong>
            <small>Qualifying daytime DC → AC efficiency across {ranked.length} plants</small>
          </div>
        )}

        {highestVoltage && (
          <div className={`sp-health-card ${highestVoltage.maxGridVolt >= voltThreshold ? 'is-warn' : ''}`}>
            <div className="sp-health-top">
              <span className="sp-health-label">
                <Cpu size={14} aria-hidden="true" /> Highest grid peak
              </span>
            </div>
            <strong>{highestVoltage.name} · {fmt(highestVoltage.maxGridVolt, 1)} V</strong>
            <small>
              Mean {fmt(highestVoltage.meanGridVolt, 1)} V · Inv {fmt(highestVoltage.meanInvTemp, 0)}°C avg
            </small>
          </div>
        )}
      </div>

      {/* Synchronized N-Plant Multi-Series Curve + Ranking Bar */}
      <div className="sp-fleet-charts">
        <ChartCard
          title={`All ${ranked.length} plants · ${activeMetric.label}`}
          subtitle="Synchronized 5-minute timeline across selected fleet"
          icon={Activity}
          option={overlayOption}
          heightClass="sp-fleet-overlay-plot"
          lead={
            <div className="plant-trace-tabs" aria-label="Fleet chart channel">
              {METRIC_TABS.map(({ id, label, icon: Icon }) => (
                <button
                  type="button"
                  key={id}
                  aria-pressed={chartTab === id}
                  onClick={() => setChartTab(id)}
                >
                  <Icon size={14} aria-hidden="true" /> {label}
                </button>
              ))}
            </div>
          }
        />

        <ChartCard
          title="Matched AC energy leaderboard"
          subtitle={
            matchedIntervals > 0
              ? `${usableDays}/${totalDays} usable days · ${matchedIntervals}/${possibleIntervals} shared intervals (${matchedCoveragePct}% coverage)`
              : 'Insufficient matched AC data across selected plants'
          }
          icon={BarChart3}
          option={matchedIntervals > 0 ? rankBarOption : null}
          heightClass="sp-fleet-bar-plot"
        >
          {matchedIntervals === 0 && (
            <p className="solar-message diagnostic-empty">
              Insufficient matched AC data across the selected plants in this window.
            </p>
          )}
        </ChartCard>
      </div>

      {/* N-Plant Scorecard (Table on Desktop, Cards on Mobile) */}
      <div className="sp-card sp-scorecard-card">
        <div className="sp-flow-head">
          <div>
            <h2 className="sp-card-title">
              <Scale size={17} aria-hidden="true" /> Plant-by-plant AC benchmark ({ranked.length} selected)
            </h2>
            <p className="sp-muted-line">
              Ranked strictly by matched AC specific yield (kWh/kWp) · {usableDays}/{totalDays} usable days · {matchedIntervals}/{possibleIntervals} shared intervals ({matchedCoveragePct}%) · click a plant name to inspect
            </p>
          </div>
        </div>

        <div className="sp-score-table-wrap">
          <table className="sp-score-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Plant &amp; inputs</th>
                <th>Capacity</th>
                <th>Matched AC</th>
                <th>AC Yield</th>
                <th>vs #1</th>
                <th>Cov</th>
                <th>Conv Eff</th>
                <th>PV1 V / A</th>
                <th>Grid Avg / Peak</th>
                <th>Temp</th>
                <th>Sync r</th>
              </tr>
            </thead>
            <tbody>
              {ranked.map((r) => (
                <tr key={r.name}>
                  <td><span className="sp-rank-dot" style={{ background: r.color }} />{r.rank}</td>
                  <td>
                    {r.id && onSelectAccount ? (
                      <button
                        type="button"
                        className="sp-plant-link"
                        onClick={() => onSelectAccount(r.id)}
                      >
                        {r.name}
                      </button>
                    ) : (
                      <strong>{r.name}</strong>
                    )}
                    <small className="sp-cell-sub">
                      {r.pvSource === 'pv1Only' ? 'PV1 only' : r.activeStrings.join('+')}
                      {r.deviceCount > 1 ? ` · ${r.deviceCount} inv` : ''}
                      {r.arraySpec ? ` · ${r.arraySpec}` : ''}
                    </small>
                  </td>
                  <td>{r.dcKwp ? `${fmt(r.dcKwp, 2)} kWp` : '—'}</td>
                  <td>
                    {r.energyKwh != null ? (
                      <>
                        <strong>{fmt(r.energyKwh, 2)} kWh</strong>
                        {r.estValue != null && <small className="sp-cell-sub"> {currency}{fmt(r.estValue, 0)}</small>}
                      </>
                    ) : (
                      <small className="sp-cell-sub">Insufficient matched AC data</small>
                    )}
                  </td>
                  <td>
                    <strong>{r.specYield != null ? `${fmt(r.specYield, 2)}` : '—'}</strong>
                    {r.specYield != null && <small> kWh/kWp</small>}
                  </td>
                  <td className={r.rank === 1 && r.energyKwh != null ? 'sp-text-ok' : r.gapVsLeaderPct <= -10 ? 'sp-text-warn' : ''}>
                    {r.energyKwh == null ? '—' : r.rank === 1 ? 'Leader' : r.gapVsLeaderPct != null ? `${fmt(r.gapVsLeaderPct, 1)}%` : '—'}
                  </td>
                  <td>{r.coveragePct != null ? `${Math.round(r.coveragePct)}%` : '—'}</td>
                  <td>{r.meanEfficiencyPct != null ? `${fmt(r.meanEfficiencyPct, 1)}%` : 'N/A'}</td>
                  <td>{fmt(r.meanPvVolt, 0)} V · {fmt(r.meanPvCurrent, 1)} A</td>
                  <td>{fmt(r.meanGridVolt, 0)} / <b className={r.maxGridVolt >= voltThreshold ? 'sp-text-warn' : ''}>{fmt(r.maxGridVolt, 0)} V</b></td>
                  <td>{r.meanInvTemp != null ? `${fmt(r.meanInvTemp, 0)} °C` : '—'}</td>
                  <td>{r.corrR != null ? fmt(r.corrR, 3) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Mobile Cards */}
        <div className="sp-score-mobile-list">
          {ranked.map((r) => (
            <div className="sp-score-mobile-card" key={`mob-${r.name}`}>
              <div className="sp-score-mob-top">
                <span className="sp-score-mob-title">
                  <span className="sp-rank-dot" style={{ background: r.color }} />
                  #{r.rank} {r.name}
                </span>
                <span className={`sp-pill ${r.rank === 1 && r.energyKwh != null ? 'sp-pill-emerald' : r.gapVsLeaderPct <= -10 ? 'sp-pill-warn' : ''}`}>
                  {r.energyKwh == null ? 'Insufficient AC data' : r.rank === 1 ? 'Leader' : r.gapVsLeaderPct != null ? `${fmt(r.gapVsLeaderPct, 1)}% vs #1` : '—'}
                </span>
              </div>
              <dl className="sp-score-mob-grid">
                <div><dt>Matched AC</dt><dd>{r.energyKwh != null ? `${fmt(r.energyKwh, 2)} kWh` : 'Insufficient matched AC data'} {r.estValue != null ? `(${currency}${fmt(r.estValue, 0)})` : ''}</dd></div>
                <div><dt>AC Yield ({r.coveragePct != null ? `${Math.round(r.coveragePct)}%` : `${matchedCoveragePct}%`} cov)</dt><dd>{r.specYield != null ? `${fmt(r.specYield, 2)} kWh/kWp` : '—'}</dd></div>
                <div><dt>Conv Eff</dt><dd>{r.meanEfficiencyPct != null ? `${fmt(r.meanEfficiencyPct, 1)}%` : 'N/A (not verified)'}</dd></div>
                <div><dt>PV1 ({r.pvSource === 'pv1Only' ? 'PV1 only' : r.activeStrings.join('+')}) / Grid</dt><dd>{fmt(r.meanPvVolt, 0)}V · {fmt(r.meanPvCurrent, 1)}A | Peak {fmt(r.maxGridVolt, 0)}V</dd></div>
              </dl>
            </div>
          ))}
        </div>
      </div>

      {/* Fleet Insights Summary */}
      {fleetInsights.length > 0 && (
        <div className="sp-card sp-fleet-insights">
          <h2 className="sp-card-title">
            <ShieldAlert size={17} aria-hidden="true" /> Performance insights &amp; root-cause summary
          </h2>
          <ul className="sp-insight-list">
            {fleetInsights.map((item) => (
              <li key={item.id} className="sp-insight-item">
                <strong>{item.title}</strong>
                <p>{item.observed}</p>
                {item.supportingMetrics && <small>{item.supportingMetrics}</small>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

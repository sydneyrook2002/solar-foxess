import { useMemo } from 'react';
import {
  Activity,
  Cpu,
  Gauge,
  Sun,
  Thermometer,
  UtilityPole,
  Waves,
  Zap,
} from 'lucide-react';
import { acPower, conversionRatio, dcPower } from '../diagnosticReadings';
import { formatSolarClock, formatSolarTime, historyLine } from '../solarTime';
import { ChartCard } from './EChart';

const fmt = (value, digits = 1) =>
  value == null ? '—' : Number(value.toFixed(digits)).toLocaleString('en-IN');

function statsFromLines(lines) {
  let min = Infinity;
  let max = -Infinity;
  let sum = 0;
  let count = 0;
  let latest = null;
  for (const line of lines) {
    for (const [, v] of line.data || []) {
      if (v == null || !Number.isFinite(v)) continue;
      count++;
      sum += v;
      latest = v;
      if (v < min) min = v;
      if (v > max) max = v;
    }
  }
  return count ? { min, max, avg: sum / count, latest, count } : null;
}

function buildRichOption(lines, unit, begin, end, color, events = [], opts = {}) {
  if (!lines.length) return null;
  const clock = opts.clock ?? false;
  const minVal = opts.min ?? (unit === 'kW' ? 0 : undefined);
  const maxVal = opts.max;
  const guide = opts.guide;
  const guideLabel = opts.guideLabel;
  const guideColor = opts.guideColor || '#e78c83';

  return {
    color,
    tooltip: {
      trigger: 'axis',
      valueFormatter: (value) => (value == null ? 'No sample' : `${fmt(value, 2)} ${unit}`),
    },
    legend: lines.length > 1 ? { top: 0, left: 16, right: 16, type: 'plain' } : undefined,
    grid: { left: 48, right: 20, top: lines.length > 2 ? 60 : lines.length > 1 ? 42 : 12, bottom: 26 },
    xAxis: {
      type: 'time',
      min: begin,
      max: end,
      axisLabel: {
        formatter: clock ? formatSolarClock : formatSolarTime,
        showMinLabel: true,
        showMaxLabel: true,
      },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value',
      scale: unit !== 'kW' && unit !== '%',
      min: minVal,
      max: maxVal,
      splitNumber: 3,
      axisLabel: { formatter: `{value} ${unit}` },
    },
    series: lines.map(({ name, data, dashed, area = true }, idx) => ({
      name,
      data,
      type: 'line',
      smooth: 0.18,
      showSymbol: data.filter(([t, v]) => t >= begin && t <= end && v != null).length === 1,
      connectNulls: false,
      lineStyle: { width: idx === 0 ? 2.4 : 1.9, type: dashed ? 'dashed' : 'solid' },
      ...(area && idx === 0 ? { areaStyle: { opacity: 0.14 } } : {}),
      ...(idx === 0 && (guide != null || events.length)
        ? {
            markLine: {
              silent: true,
              symbol: 'none',
              lineStyle: { color: guideColor, type: 'dashed' },
              label: { show: false },
              data: [
                ...(guide != null
                  ? [
                      {
                        yAxis: guide,
                        label: {
                          show: true,
                          formatter: guideLabel || `${guide} ${unit}`,
                          position: opts.guidePosition || 'insideEndTop',
                          color: guideColor,
                        },
                      },
                    ]
                  : []),
                ...events.map(({ timestamp }) => ({ xAxis: timestamp })),
              ],
            },
          }
        : {}),
    })),
  };
}

function StatPills({ stats, unit, digits = 1 }) {
  if (!stats) return null;
  return (
    <div className="sp-chart-stats" aria-label="Series statistics">
      <span>Min <b>{fmt(stats.min, digits)}</b><small>{unit}</small></span>
      <span>Avg <b>{fmt(stats.avg, digits)}</b><small>{unit}</small></span>
      <span>Peak <b>{fmt(stats.max, digits)}</b><small>{unit}</small></span>
    </div>
  );
}

export default function ElectricalHistoryPanel({
  activeViewId,
  onSelectView,
  views,
  primary,
  diagnostics,
  begin,
  end,
  palette,
  events,
  guide = 245,
  selectedTime,
  onSelectTime,
}) {
  const clock = end - begin <= 24 * 3_600_000;
  const rows = primary?.rows || [];
  const batteryFree = Boolean(primary?.batteryFree);

  const inverterDerived = useMemo(() => {
    const effData = historyLine(rows, (row) => conversionRatio(row, batteryFree));
    const effLines = effData.some(([t, v]) => t >= begin && t <= end && v != null)
      ? [{ name: 'Efficiency', data: effData }]
      : [];

    const dcData = historyLine(rows, dcPower);
    const acData = historyLine(rows, acPower);
    const powerLines = [
      ...(dcData.some(([t, v]) => t >= begin && t <= end && v != null)
        ? [{ name: 'PV DC input', data: dcData, dashed: true, area: false }]
        : []),
      ...(acData.some(([t, v]) => t >= begin && t <= end && v != null)
        ? [{ name: 'Inverter AC', data: acData, area: true }]
        : []),
    ];

    return {
      effLines,
      effOption: buildRichOption(effLines, '%', begin, end, [palette[2]], events, {
        clock,
        min: 70,
        max: 100,
        guide: 95,
        guideLabel: '95% target',
        guideColor: palette[3],
        guidePosition: 'insideStartBottom',
      }),
      powerLines,
      powerOption: buildRichOption(powerLines, 'kW', begin, end, [palette[0], palette[2]], events, {
        clock,
        min: 0,
      }),
    };
  }, [rows, batteryFree, begin, end, palette, events, clock]);

  const tabMeta = [
    { id: 'pv', label: 'PV strings', icon: Sun },
    { id: 'grid', label: 'AC & grid', icon: UtilityPole },
    { id: 'inverter', label: 'Inverter & conversion', icon: Cpu },
  ];

  const activeRaw = views.find((v) => v.id === activeViewId) || views[0];

  // Subsystem 4-KPI summary strip
  const subsystemKpis = useMemo(() => {
    if (!diagnostics) return [];
    const {
      pvPowerStats,
      pvVoltStats,
      pvCurrentStats,
      dcKwh,
      acPowerStats,
      acKwh,
      gridVoltActiveStats,
      gridFreqActiveStats,
      weightedEfficiencyPct,
      conversionLossKwh,
      invTempStats,
      boostTempStats,
      ambientTempStats,
    } = diagnostics;

    if (activeRaw.id === 'pv') {
      return [
        { label: 'Peak DC power', value: pvPowerStats ? `${fmt(pvPowerStats.max, 2)} kW` : '—', sub: pvPowerStats ? `Avg ${fmt(pvPowerStats.avg, 2)} kW` : 'No readings' },
        { label: 'String voltage', value: pvVoltStats ? `${fmt(pvVoltStats.min, 0)}–${fmt(pvVoltStats.max, 0)} V` : '—', sub: pvVoltStats ? `Avg ${fmt(pvVoltStats.avg, 0)} V` : 'DC bus' },
        { label: 'Peak string current', value: pvCurrentStats ? `${fmt(pvCurrentStats.max, 1)} A` : '—', sub: pvCurrentStats ? `Avg ${fmt(pvCurrentStats.avg, 1)} A` : 'DC current' },
        { label: 'Window DC yield', value: dcKwh != null ? `${fmt(dcKwh, 2)} kWh` : '—', sub: 'Raw solar input energy' },
      ];
    }
    if (activeRaw.id === 'grid') {
      return [
        { label: 'Peak AC output', value: acPowerStats ? `${fmt(acPowerStats.max, 2)} kW` : '—', sub: acPowerStats ? `Avg ${fmt(acPowerStats.avg, 2)} kW` : 'Inverter AC' },
        { label: 'Grid voltage range', value: gridVoltActiveStats ? `${fmt(gridVoltActiveStats.min, 0)}–${fmt(gridVoltActiveStats.max, 0)} V` : '—', sub: `Guide ${guide} V` },
        { label: 'Grid frequency', value: gridFreqActiveStats ? `${fmt(gridFreqActiveStats.min, 2)}–${fmt(gridFreqActiveStats.max, 2)} Hz` : '—', sub: 'Nominal 50.00 Hz' },
        { label: 'Window AC yield', value: acKwh != null ? `${fmt(acKwh, 2)} kWh` : '—', sub: 'Exported to grid' },
      ];
    }
    return [
      { label: 'DC → AC efficiency', value: weightedEfficiencyPct != null ? `${fmt(weightedEfficiencyPct, 1)}%` : '—', sub: 'Weighted over daylight' },
      { label: 'Conversion loss', value: conversionLossKwh != null ? `${fmt(conversionLossKwh, 2)} kWh` : '—', sub: 'Heat & switching loss' },
      { label: 'Inverter peak temp', value: invTempStats ? `${fmt(invTempStats.max, 0)} °C` : '—', sub: boostTempStats ? `Boost peak ${fmt(boostTempStats.max, 0)} °C` : 'Internal sensor' },
      { label: 'Ambient peak', value: ambientTempStats ? `${fmt(ambientTempStats.max, 0)} °C` : '—', sub: invTempStats && ambientTempStats ? `+${fmt(invTempStats.max - ambientTempStats.avg, 0)} °C peak rise` : 'Case ambient' },
    ];
  }, [activeRaw.id, diagnostics, guide]);

  // Build enhanced cards for current tab
  const cards = useMemo(() => {
    const chartIcons = {
      Current: Zap,
      Voltage: Activity,
      'DC power': Sun,
      'Phase voltage': UtilityPole,
      'Phase current': Zap,
      'Grid frequency': Waves,
      'Phase active power': Activity,
      Temperatures: Thermometer,
    };

    const existing = activeRaw.graphs.map(({ title, unit = '', lines = [], option }) => {
      const stats = statsFromLines(lines);
      const digits = unit === 'Hz' || unit === 'kW' ? 2 : unit === 'A' ? 1 : 0;
      return {
        key: title,
        title,
        icon: chartIcons[title] || Activity,
        stats,
        unit,
        digits,
        option: lines.length
          ? buildRichOption(
              lines,
              unit,
              begin,
              end,
              activeRaw.id === 'grid' ? [palette[2], palette[0], palette[1], palette[3]] : palette,
              events,
              {
                clock,
                min: unit === 'kW' ? 0 : undefined,
                guide: unit === 'V' && activeRaw.id === 'grid' ? guide : unit === '°C' ? 60 : undefined,
                guideLabel: unit === 'V' && activeRaw.id === 'grid' ? `${guide} V guide` : unit === '°C' ? '60 °C watch' : undefined,
              }
            )
          : option,
      };
    });

    if (activeRaw.id === 'inverter') {
      const derivedCards = [];
      if (inverterDerived.effOption) {
        derivedCards.push({
          key: 'efficiency',
          title: 'Conversion efficiency',
          icon: Gauge,
          stats: statsFromLines(inverterDerived.effLines),
          unit: '%',
          digits: 1,
          option: inverterDerived.effOption,
        });
      }
      if (inverterDerived.powerOption) {
        derivedCards.push({
          key: 'dc-vs-ac',
          title: 'PV DC vs Inverter AC',
          icon: Activity,
          stats: statsFromLines(inverterDerived.powerLines.slice(-1)),
          unit: 'kW',
          digits: 2,
          option: inverterDerived.powerOption,
        });
      }
      return [...derivedCards, ...existing];
    }

    return existing;
  }, [activeRaw, begin, end, palette, events, clock, guide, inverterDerived]);

  // Helper check in case no series exist anywhere
  const hasAny = cards.length > 0;

  return (
    <section className="diagnostic-evidence sp-elec-section" aria-label="Electrical history and conversion telemetry">
      <div className="sp-elec-head">
        <div>
          <h2 className="device-chart-heading">Electrical history &amp; conversion</h2>
          <p className="sp-muted-line">
            Tap any chart point to sync the timeline inspector · thermal, string, and grid envelopes
          </p>
        </div>
        <div className="diagnostic-evidence-tabs" aria-label="Evidence view">
          {tabMeta.map(({ id, label, icon: Icon }) => {
            const tabView = views.find((v) => v.id === id);
            if (!tabView?.graphs.length && id !== 'inverter') return null;
            return (
              <button type="button" key={id} aria-pressed={activeRaw.id === id} onClick={() => onSelectView(id)}>
                <Icon size={16} aria-hidden="true" /> {label}
              </button>
            );
          })}
        </div>
      </div>

      {subsystemKpis.length > 0 && (
        <div className="sp-elec-kpi-strip">
          {subsystemKpis.map((item) => (
            <div className="sp-elec-kpi" key={item.label}>
              <span>{item.label}</span>
              <strong>{item.value}</strong>
              <small>{item.sub}</small>
            </div>
          ))}
        </div>
      )}

      <div className="diagnostic-evidence-plots sp-elec-grid">
        {cards.map(({ key, title, icon: Icon, stats, unit, digits, option }) => (
          <ChartCard
            key={key}
            title={title}
            icon={Icon}
            option={option}
            onTimeSelect={onSelectTime}
            cursorTimestamp={selectedTime}
            heightClass="diagnostic-detail-plot"
            lead={<StatPills stats={stats} unit={unit} digits={digits} />}
          />
        ))}
        {!hasAny && <p className="solar-message">No inverter sensor history in this window.</p>}
      </div>
    </section>
  );
}

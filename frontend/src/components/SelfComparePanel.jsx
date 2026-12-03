import { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  ArrowRightLeft,
  Calendar,
  Sun,
  Thermometer,
  UtilityPole,
  X,
} from 'lucide-react';
import { getDeviceFaults, getDeviceHistory } from '../api';
import { acPower, conversionRatio, dcPower, historyRows, nonnegative } from '../diagnosticReadings';
import { readingNumber } from '../insights';
import { formatSolarClock, solarDateWindow, toSolarDatetimeInput } from '../solarTime';
import { useTheme } from '../theme';
import { ChartCard } from './EChart';

const BUCKET_MIN = 5;
const HOUR = 3_600_000;
const fmt = (value, digits = 2) =>
  value == null ? '—' : Number(value.toFixed(digits)).toLocaleString('en-IN');

function niceDateLabel(dateStr) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(dateStr || '')) return dateStr;
  const dt = new Date(`${dateStr}T12:00:00Z`);
  return new Intl.DateTimeFormat('en-IN', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(dt);
}

function clockMinuteOfDay(ts) {
  const local = toSolarDatetimeInput(new Date(ts));
  const hh = Number(local.slice(11, 13));
  const mm = Number(local.slice(14, 16));
  const bucket = Math.floor(mm / BUCKET_MIN) * BUCKET_MIN;
  return hh * 60 + bucket;
}

function summarizeDay(rows, batteryFree) {
  let kwh = 0;
  let peakAc = null;
  let peakTemp = null;
  let maxGrid = null;
  let dcKwh = 0;
  let acPairKwh = 0;
  let effSum = 0;
  let effCount = 0;
  let zeroDrops = 0;

  const active = rows.filter((r) => (acPower(r) ?? 0) > 0.02);
  const firstActive = active[0]?.timestamp ?? null;
  const lastActive = active[active.length - 1]?.timestamp ?? null;

  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    const ac = acPower(r);
    const dc = dcPower(r);
    const rVolt = readingNumber(r.RVolt);
    const invT = readingNumber(r.invTemperation);
    const ratio = conversionRatio(r, batteryFree);

    if (ac !== null && (!peakAc || ac > peakAc.value)) peakAc = { value: ac, ts: r.timestamp };
    if (invT !== null && (peakTemp === null || invT > peakTemp)) peakTemp = invT;
    if (rVolt !== null && rVolt > 50 && (maxGrid === null || rVolt > maxGrid)) maxGrid = rVolt;
    if (ratio !== null) {
      effSum += ratio;
      effCount++;
    }
    if (firstActive !== null && lastActive !== null && r.timestamp > firstActive && r.timestamp < lastActive && ac !== null && ac <= 0.02) {
      zeroDrops++;
    }
    if (i > 0) {
      const prev = rows[i - 1];
      const dt = r.timestamp - prev.timestamp;
      if (dt > 0 && dt <= 15 * 60_000) {
        const prevAc = acPower(prev);
        const prevDc = dcPower(prev);
        if (ac !== null && prevAc !== null) {
          kwh += ((ac + prevAc) / 2) * (dt / HOUR);
        }
        if (dc !== null && prevDc !== null && ac !== null && prevAc !== null && (dc > 0.02 || prevDc > 0.02)) {
          dcKwh += ((dc + prevDc) / 2) * (dt / HOUR);
          acPairKwh += ((ac + prevAc) / 2) * (dt / HOUR);
        }
      }
    }
  }

  const effPct =
    batteryFree && dcKwh >= 0.1 && acPairKwh <= dcKwh * 1.03
      ? Math.min(100, (acPairKwh / dcKwh) * 100)
      : effCount
        ? effSum / effCount
        : null;

  return { kwh, peakAc, peakTemp, maxGrid, effPct, zeroDrops };
}

const METRICS = [
  { id: 'ac', label: 'AC output', unit: 'kW', icon: Activity, read: (r) => acPower(r) },
  { id: 'dc', label: 'PV input', unit: 'kW', icon: Sun, read: (r) => dcPower(r) },
  { id: 'grid', label: 'Grid voltage', unit: 'V', icon: UtilityPole, read: (r) => { const v = nonnegative(r.RVolt); return v > 0 ? v : null; } },
  { id: 'temp', label: 'Inverter temp', unit: '°C', icon: Thermometer, read: (r) => readingNumber(r.invTemperation) },
];

export default function SelfComparePanel({
  account,
  device,
  channels,
  primaryDate,
  primaryRows,
  compareDate,
  settings,
  onChangeCompareDate,
}) {
  const { isLight } = useTheme();
  const [metric, setMetric] = useState('ac');
  const [baselineRes, setBaselineRes] = useState(null);
  const [faultRes, setFaultRes] = useState(null);

  const batteryFree =
    device.hasBattery === false && Array.isArray(device.detail?.batteryList) && !device.detail.batteryList.length;
  const key = JSON.stringify([account.id, device.deviceSN, compareDate, channels]);

  useEffect(() => {
    if (!compareDate) return undefined;
    let cancelled = false;
    getDeviceHistory(account.id, device.deviceSN, {
      startDate: compareDate,
      endDate: compareDate,
      variables: channels,
    })
      .then((res) => {
        if (!cancelled) setBaselineRes({ key, rows: historyRows(res.data) });
      })
      .catch(() => {
        if (!cancelled) setBaselineRes({ key, error: true, rows: [] });
      });

    Promise.all([
      getDeviceFaults(account.id, device.deviceSN, primaryDate).catch(() => ({ events: [] })),
      getDeviceFaults(account.id, device.deviceSN, compareDate).catch(() => ({ events: [] })),
    ]).then(([aFaults, bFaults]) => {
      if (!cancelled) {
        setFaultRes({
          key,
          primaryCount: aFaults?.events?.length || 0,
          compareCount: bFaults?.events?.length || 0,
        });
      }
    });

    return () => {
      cancelled = true;
    };
  }, [account.id, device.deviceSN, compareDate, primaryDate, channels, key]);

  const activeMetric = METRICS.find((m) => m.id === metric) || METRICS[0];
  const todayStr = toSolarDatetimeInput(new Date()).slice(0, 10);
  const isPartialToday = primaryDate === todayStr;
  const maxPrimaryMin = useMemo(() => {
    if (!isPartialToday || !primaryRows.length) return 24 * 60;
    return clockMinuteOfDay(primaryRows[primaryRows.length - 1].timestamp);
  }, [isPartialToday, primaryRows]);

  const baseRows = useMemo(() => {
    if (baselineRes?.key !== key) return [];
    const win = solarDateWindow(compareDate);
    return (baselineRes.rows || []).filter((r) => r.timestamp >= win.begin && r.timestamp <= win.end);
  }, [baselineRes, key, compareDate]);

  const matchedBaseRows = useMemo(
    () => (isPartialToday ? baseRows.filter((r) => clockMinuteOfDay(r.timestamp) <= maxPrimaryMin) : baseRows),
    [baseRows, isPartialToday, maxPrimaryMin]
  );

  const stats = useMemo(() => {
    const a = summarizeDay(primaryRows, batteryFree);
    const b = summarizeDay(matchedBaseRows, batteryFree);
    const bFull = isPartialToday ? summarizeDay(baseRows, batteryFree) : b;
    return { a, b, bFull };
  }, [primaryRows, matchedBaseRows, baseRows, isPartialToday, batteryFree]);

  const chartOption = useMemo(() => {
    if (!primaryRows.length && !baseRows.length) return null;
    const baseColor = isLight ? '#7955a8' : '#b79cff';
    const targetColor = isLight ? '#00728e' : '#55d4ef';

    const mapSeries = (rows) => {
      const byMinute = new Map();
      for (const r of rows) {
        const val = activeMetric.read(r);
        if (val == null) continue;
        const m = clockMinuteOfDay(r.timestamp);
        if (m >= 5 * 60 && m <= 20 * 60) byMinute.set(m, val);
      }
      return [...byMinute.entries()]
        .sort(([m1], [m2]) => m1 - m2)
        .map(([m, v]) => [Date.UTC(2020, 0, 1, Math.floor(m / 60), m % 60), v]);
    };

    const sPrimary = mapSeries(primaryRows);
    const sCompare = mapSeries(baseRows);
    if (!sPrimary.length && !sCompare.length) return null;

    const formatClockUtc = (ts) => {
      const d = new Date(ts);
      return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`;
    };

    return {
      color: [targetColor, baseColor],
      tooltip: {
        trigger: 'axis',
        valueFormatter: (v) => (v == null ? 'No reading' : `${fmt(v, 2)} ${activeMetric.unit}`),
      },
      legend: { top: 0, left: 40 },
      grid: { left: 48, right: 18, top: 34, bottom: 26 },
      xAxis: {
        type: 'time',
        axisLabel: { formatter: formatClockUtc, showMinLabel: true, showMaxLabel: true },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        scale: activeMetric.unit !== 'kW',
        min: activeMetric.unit === 'kW' ? 0 : undefined,
        axisLabel: { formatter: `{value} ${activeMetric.unit}` },
      },
      series: [
        {
          name: niceDateLabel(primaryDate),
          type: 'line',
          smooth: 0.18,
          showSymbol: false,
          lineStyle: { width: 2.5 },
          areaStyle: { opacity: 0.12 },
          data: sPrimary,
        },
        {
          name: `${niceDateLabel(compareDate)} (baseline)`,
          type: 'line',
          smooth: 0.18,
          showSymbol: false,
          lineStyle: { width: 2, type: 'dashed' },
          data: sCompare,
        },
      ],
    };
  }, [primaryRows, baseRows, activeMetric, primaryDate, compareDate, isLight]);

  if (!compareDate) return null;

  const loading = baselineRes?.key !== key;
  const kwhDiff = stats.a.kwh - stats.b.kwh;
  const kwhPct = stats.b.kwh > 0.1 ? (kwhDiff / stats.b.kwh) * 100 : null;
  const tariff = nonnegative(settings?.tariffPerKwh);
  const currency = settings?.currencySymbol || '₹';
  const moneyDiff = tariff > 0 ? kwhDiff * tariff : null;
  const peakDiff =
    stats.a.peakAc && stats.b.peakAc ? stats.a.peakAc.value - stats.b.peakAc.value : null;
  const effDiff =
    stats.a.effPct != null && stats.b.effPct != null ? stats.a.effPct - stats.b.effPct : null;

  const faultsMatching = faultRes?.key === key ? faultRes : null;

  // Deterministic self-benchmark insight
  let insight = 'Comparing the same plant across two calendar dates aligned by solar hour (IST).';
  if (!loading && baseRows.length > 0) {
    if (stats.b.zeroDrops > stats.a.zeroDrops || (faultsMatching && faultsMatching.compareCount > faultsMatching.primaryCount)) {
      insight = `${niceDateLabel(primaryDate)} ran cleaner: ${niceDateLabel(compareDate)} lost output during ${Math.max(stats.b.zeroDrops, faultsMatching?.compareCount || 0)} outage/fault interval(s).`;
    } else if (kwhDiff >= 0.3) {
      insight = `${niceDateLabel(primaryDate)} outperformed ${niceDateLabel(compareDate)} by +${fmt(kwhDiff)} kWh (${kwhPct != null ? `+${fmt(kwhPct, 0)}%` : ''})${peakDiff && peakDiff > 0 ? `, with +${fmt(peakDiff)} kW higher peak power` : ''}.`;
    } else if (kwhDiff <= -0.3) {
      insight = `${niceDateLabel(primaryDate)} trailed ${niceDateLabel(compareDate)} by ${fmt(Math.abs(kwhDiff))} kWh${effDiff != null && effDiff < -1 ? ` with ${fmt(Math.abs(effDiff), 1)}% lower conversion efficiency` : ' — lower irradiance or mid-day clouds'}.`;
    } else {
      insight = `Consistent performance: within ${fmt(Math.abs(kwhDiff))} kWh of ${niceDateLabel(compareDate)}.`;
    }
  }

  const cutoffLabel =
    isPartialToday && primaryRows.length
      ? formatSolarClock(primaryRows[primaryRows.length - 1].timestamp)
      : null;

  return (
    <section className="sp-card sp-self-compare" aria-label="Within-plant historical date comparison">
      <div className="sp-flow-head">
        <div>
          <h2 className="sp-card-title">
            <ArrowRightLeft size={17} aria-hidden="true" />
            Self-comparison: {niceDateLabel(primaryDate)} vs {niceDateLabel(compareDate)}
            {cutoffLabel ? ` (to ${cutoffLabel})` : ''}
          </h2>
          <p className="sp-muted-line">{insight}</p>
        </div>
        <button
          type="button"
          className="solar-button"
          onClick={() => onChangeCompareDate('')}
          aria-label="Close date comparison"
        >
          <X size={14} aria-hidden="true" /> Close compare
        </button>
      </div>

      {loading ? (
        <p className="solar-message">Loading {niceDateLabel(compareDate)} telemetry…</p>
      ) : baselineRes?.error ? (
        <p className="solar-message">Could not load FoxESS history for {niceDateLabel(compareDate)}.</p>
      ) : !baseRows.length ? (
        <p className="solar-message">No readings returned by FoxESS for {niceDateLabel(compareDate)}.</p>
      ) : (
        <>
          <div className="sp-elec-kpi-strip">
            <div className="sp-elec-kpi">
              <span>Energy delta</span>
              <strong className={kwhDiff >= 0 ? 'sp-text-ok' : 'sp-text-warn'}>
                {kwhDiff >= 0 ? '+' : ''}{fmt(kwhDiff, 2)} kWh
              </strong>
              <small>
                {fmt(stats.a.kwh)} vs {fmt(stats.b.kwh)} kWh
                {moneyDiff != null ? ` (${moneyDiff >= 0 ? '+' : ''}${currency}${fmt(moneyDiff, 0)})` : ''}
                {isPartialToday && stats.bFull.kwh > stats.b.kwh ? ` · full day ${fmt(stats.bFull.kwh)} kWh` : ''}
              </small>
            </div>
            <div className="sp-elec-kpi">
              <span>Peak AC power</span>
              <strong>{stats.a.peakAc ? `${fmt(stats.a.peakAc.value)} kW` : '—'}</strong>
              <small>
                {stats.b.peakAc
                  ? `vs ${fmt(stats.b.peakAc.value)} kW @ ${formatSolarClock(stats.b.peakAc.ts)}`
                  : 'Baseline peak unavailable'}
              </small>
            </div>
            <div className="sp-elec-kpi">
              <span>Efficiency &amp; heat</span>
              <strong>{stats.a.effPct != null ? `${fmt(stats.a.effPct, 1)}%` : '—'}</strong>
              <small>
                {stats.b.effPct != null ? `Baseline ${fmt(stats.b.effPct, 1)}%` : 'Conv'}
                {stats.a.peakTemp != null ? ` · Peak ${fmt(stats.a.peakTemp, 0)}°C (vs ${fmt(stats.b.peakTemp, 0)}°C)` : ''}
              </small>
            </div>
            <div className="sp-elec-kpi">
              <span>Grid &amp; faults</span>
              <strong>
                {faultsMatching ? `${faultsMatching.primaryCount} vs ${faultsMatching.compareCount} faults` : `${stats.a.zeroDrops} vs ${stats.b.zeroDrops} drops`}
              </strong>
              <small>
                Max Grid {fmt(stats.a.maxGrid, 0)} V vs {fmt(stats.b.maxGrid, 0)} V
              </small>
            </div>
          </div>

          <ChartCard
            title={`Same-hour overlay · ${activeMetric.label}`}
            icon={Calendar}
            option={chartOption}
            heightClass="sp-self-plot"
            lead={
              <div className="plant-trace-tabs" aria-label="Comparison metric">
                {METRICS.map(({ id, label, icon: Icon }) => (
                  <button
                    type="button"
                    key={id}
                    aria-pressed={metric === id}
                    onClick={() => setMetric(id)}
                  >
                    <Icon size={14} aria-hidden="true" /> {label}
                  </button>
                ))}
              </div>
            }
          />
        </>
      )}
    </section>
  );
}

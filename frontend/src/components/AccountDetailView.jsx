import { useEffect, useMemo, useState } from 'react';
import {
  ArrowRightLeft,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Compass,
  Edit3,
  MapPin,
  Plus,
  Sun,
  Wifi,
} from 'lucide-react';
import { getAccountWeather, getDeviceFaults, getDeviceHistory, getDeviceReport } from '../api';
import { resolveWeatherWithFallback } from '../openMeteoFallback';
import { acPower, deviceChannels, historyRows, nonnegative, productionWindow, runningState } from '../diagnosticReadings';
import {
  formatSolarClock,
  formatSolarTime,
  parseSolarTimestamp,
  shiftSolarDate,
  solarDateWindow,
  solarDayWindow,
  toSolarDatetimeInput,
} from '../solarTime';
import { useTheme } from '../theme';
import { ChartCard } from './EChart';
import EvidenceTimeline from './EvidenceTimeline';
import LatestReadings from './LatestReadings';
import PanelCleaningTracker from './PanelCleaningTracker';
import { analyzePlantPeriods } from '../plantAnalysis';
import SelfComparePanel from './SelfComparePanel';
import SolarFlowDiagram from './SolarFlowDiagram';
import SolarImpactPanel from './SolarImpactPanel';

const EMPTY = [];
const HOUR = 3_600_000;
const number = (value) => Number(value.toFixed(2)).toLocaleString('en-IN');

function EnergyHistory({ account, device, dataVersion, settings, focusDate, defaultDimension = 'day' }) {
  const [override, setOverride] = useState(null);
  const [result, setResult] = useState(null);
  const { isLight } = useTheme();
  const todayStr = toSolarDatetimeInput(new Date()).slice(0, 10);
  const targetStr = focusDate || todayStr;
  const syncKey = `${targetStr}:${defaultDimension}`;
  const dimension = override?.key === syncKey ? override.dim : defaultDimension;
  const setDimension = (dim) => setOverride({ key: syncKey, dim });
  const [reqYear, reqMonth, reqDay] = targetStr.split('-').map(Number);
  const isTodayFocus = targetStr === todayStr;
  const key = JSON.stringify([account.id, device.deviceSN, dimension, reqYear, reqMonth, reqDay]);

  useEffect(() => {
    let cancelled = false;
    getDeviceReport(account.id, device.deviceSN, dimension, { year: reqYear, month: reqMonth, day: reqDay })
      .then((response) => {
        if (!cancelled) setResult({ key, response });
      })
      .catch((err) => {
        if (!cancelled) setResult({ key, error: err?.message || 'FoxESS history request failed.' });
      });
    return () => {
      cancelled = true;
    };
  }, [account.id, device.deviceSN, dimension, key, dataVersion, reqYear, reqMonth, reqDay]);

  const report = result?.key === key ? result : null;
  const option = useMemo(() => {
    const response = report?.response;
    const raw = response?.data?.find((series) => series.variable === 'generation')?.values;
    if (!Array.isArray(raw)) return null;
    const [year, month, day, hour] = toSolarDatetimeInput(new Date()).split(/[-T:]/).map(Number);
    const slots =
      dimension === 'day' && year === response.year && month === response.month && day === response.day
        ? hour + 1
        : dimension === 'month' && year === response.year && month === response.month
          ? day
          : dimension === 'year' && year === response.year
            ? month
            : raw.length;
    const values = raw.slice(0, slots).map(nonnegative);
    if (!values.some((value) => value !== null)) return null;

    const monthShort =
      response.month != null
        ? new Intl.DateTimeFormat('en-IN', { month: 'short', timeZone: 'UTC' }).format(
            Date.UTC(2020, response.month - 1, 1)
          )
        : '';

    const labels = values.map((_, i) =>
      dimension === 'day'
        ? `${String(i).padStart(2, '0')}:00`
        : dimension === 'month'
          ? `${i + 1}${monthShort ? ` ${monthShort}` : ''}`
          : new Intl.DateTimeFormat('en-IN', { month: 'short', timeZone: 'UTC' }).format(Date.UTC(2020, i, 1))
    );

    const tariff = nonnegative(settings?.tariffPerKwh);
    const currency = settings?.currencySymbol || '₹';

    return {
      color: [isLight ? '#a55b08' : '#ffc264'],
      grid: { left: 49, right: 18, top: 14, bottom: 28 },
      xAxis: { type: 'category', data: labels },
      yAxis: { type: 'value', axisLabel: { formatter: '{value} kWh' } },
      tooltip: {
        trigger: 'axis',
        valueFormatter: (value) => {
          if (value == null) return 'No report value';
          const saved = tariff > 0 ? ` (${currency}${number(value * tariff)})` : '';
          return `${number(value)} kWh${saved}`;
        },
      },
      series: [
        {
          name: 'Energy generated',
          type: 'bar',
          barMaxWidth: 34,
          data: values,
          itemStyle: { borderRadius: [4, 4, 0, 0] },
        },
      ],
    };
  }, [dimension, report, isLight, settings?.tariffPerKwh, settings?.currencySymbol]);

  const values = option?.series[0].data;
  const total = values?.reduce((sum, value) => sum + (value ?? 0), 0);
  const tariff = nonnegative(settings?.tariffPerKwh);
  const currency = settings?.currencySymbol || '₹';
  const estValue = total != null && tariff > 0 ? total * tariff : null;

  return (
    <section aria-label="Energy generation">
      <ChartCard
        title="Energy generated"
        icon={CalendarDays}
        heightClass="diagnostic-energy-plot"
        option={option}
        subtitle={
          total !== undefined
            ? `${number(total)} kWh in reported intervals${estValue !== null ? ` · ${currency}${number(estValue)} est. value` : ''}`
            : undefined
        }
        lead={
          <div className="plant-trace-tabs" aria-label="Energy breakdown">
            {Object.entries({
              day: isTodayFocus ? 'Today (hourly)' : `${reqDay}/${reqMonth} (hourly)`,
              month: isTodayFocus ? 'This month' : `${reqMonth}/${reqYear}`,
              year: isTodayFocus ? 'This year' : String(reqYear),
            }).map(([id, label]) => (
              <button
                type="button"
                key={id}
                aria-pressed={dimension === id}
                onClick={() => setDimension(id)}
              >
                {label}
              </button>
            ))}
          </div>
        }
      >
        {!option && (
          <p className="solar-message diagnostic-empty">
            {!report
              ? 'Loading energy report…'
              : report.error
                ? 'Energy report is currently unavailable.'
                : 'No generation report values in this period.'}
          </p>
        )}
      </ChartCard>
    </section>
  );
}

function PlantHistory({ account, accounts, device, dataVersion, settings, statusBadge, statusSubtext, live, globalTime, onChangeGlobalTime, onOpenSettings }) {
  const todayStr = toSolarDatetimeInput(new Date()).slice(0, 10);
  const yesterdayStr = shiftSolarDate(todayStr, -1);
  const installDate = account?.plant?.createDate?.slice(0, 10) || '2024-01-01';

  const [localPeriod, setLocalPeriod] = useState('today');
  const [localSelectedDate, setLocalSelectedDate] = useState(todayStr);

  const period = globalTime
    ? globalTime.preset === 'yesterday'
      ? 'yesterday'
      : globalTime.preset === 'date'
        ? 'date'
        : globalTime.preset === '48h' || globalTime.preset === 'recent' || globalTime.preset === '72h' || globalTime.preset === '168h'
          ? '48h'
          : 'today'
    : localPeriod;
  const selectedDate = globalTime?.focusDate || localSelectedDate;

  const setPeriod = (nextPeriod) => {
    if (onChangeGlobalTime) {
      onChangeGlobalTime((cur) => ({ ...(cur || {}), preset: nextPeriod }));
    } else {
      setLocalPeriod(nextPeriod);
    }
  };
  const setSelectedDate = (nextDate) => {
    if (onChangeGlobalTime) {
      onChangeGlobalTime((cur) => ({ ...(cur || {}), focusDate: nextDate }));
    } else {
      setLocalSelectedDate(nextDate);
    }
  };

  const [compareDate, setCompareDate] = useState('');
  const [rangeMode, setRangeMode] = useState('generation');
  const [result, setResult] = useState(null);
  const [customResult, setCustomResult] = useState(null);
  const [recentFaultSummary, setRecentFaultSummary] = useState(null);
  const [weatherState, setWeatherState] = useState(null);
  const hours = 48;
  const channels = [
    ...deviceChannels(device),
    'meterPower',
    ...['feedinPower', 'gridConsumptionPower', 'loadsPower', 'meterPower2'].filter((field) =>
      Object.hasOwn(device.metricMap || {}, field)
    ),
  ].join(',');
  const key = JSON.stringify([account.id, device.deviceSN, hours, channels]);

  useEffect(() => {
    let cancelled = false;
    getDeviceHistory(account.id, device.deviceSN, hours, channels)
      .then((response) => {
        if (!cancelled) setResult({ key, response, rows: historyRows(response.data) });
      })
      .catch((err) => {
        if (!cancelled) setResult({ key, error: err?.message || 'FoxESS history request failed.' });
      });
    return () => {
      cancelled = true;
    };
  }, [account.id, device.deviceSN, hours, channels, key, dataVersion]);

  const activeDayStr =
    period === 'today' ? todayStr : period === 'yesterday' ? yesterdayStr : period === 'date' ? selectedDate : todayStr;
  const needsCalendarFetch =
    period === 'date' && activeDayStr !== todayStr && activeDayStr !== yesterdayStr;
  const customKey = needsCalendarFetch ? JSON.stringify([account.id, device.deviceSN, activeDayStr, channels]) : null;

  useEffect(() => {
    if (!customKey) return undefined;
    let cancelled = false;
    getDeviceHistory(account.id, device.deviceSN, {
      startDate: activeDayStr,
      endDate: activeDayStr,
      variables: channels,
    })
      .then((response) => {
        if (!cancelled) setCustomResult({ key: customKey, response, rows: historyRows(response.data) });
      })
      .catch((err) => {
        if (!cancelled) setCustomResult({ key: customKey, error: err?.message || 'FoxESS history request failed.' });
      });
    return () => {
      cancelled = true;
    };
  }, [account.id, device.deviceSN, activeDayStr, channels, customKey, dataVersion]);

  // Peek recent 3-day fault count so fault alerts aren't hidden when viewing clean Today
  const recentKey = JSON.stringify([account.id, device.deviceSN, todayStr]);
  useEffect(() => {
    let cancelled = false;
    const prevDays = [shiftSolarDate(todayStr, -1), shiftSolarDate(todayStr, -2)];
    Promise.all(
      prevDays.map((d) => getDeviceFaults(account.id, device.deviceSN, d).catch(() => ({ events: [] })))
    ).then((resList) => {
      if (cancelled) return;
      const count = resList.reduce((sum, item) => sum + (item?.events?.length || 0), 0);
      setRecentFaultSummary({ key: recentKey, count });
    });
    return () => {
      cancelled = true;
    };
  }, [account.id, device.deviceSN, todayStr, recentKey]);

  const matching = result?.key === key ? result : null;
  const rows = matching?.rows || EMPTY;
  const customMatching = customKey && customResult?.key === customKey ? customResult : null;
  const activeSourceRows = needsCalendarFetch ? customMatching?.rows || EMPTY : rows;
  const activeLoadReady = needsCalendarFetch ? Boolean(customMatching) : Boolean(matching);
  const activeLoadErrorMsg = needsCalendarFetch
    ? (typeof customMatching?.error === 'string' ? customMatching.error : customMatching?.error ? 'FoxESS history couldn’t be loaded.' : null)
    : (typeof matching?.error === 'string' ? matching.error : matching?.error ? 'FoxESS history couldn’t be loaded.' : null);
  const activeLoadError = Boolean(activeLoadErrorMsg);

  const now = Date.now();
  const { begin, end } =
    period === '48h'
      ? { begin: now - hours * HOUR, end: now }
      : period === 'date'
        ? solarDateWindow(activeDayStr, now)
        : solarDayWindow(now, period === 'yesterday' ? -1 : 0);

  const windowRows = useMemo(
    () =>
      activeSourceRows.filter(
        (row) => row.timestamp >= begin && (period === 'yesterday' ? row.timestamp < end : row.timestamp <= end)
      ),
    [activeSourceRows, begin, end, period]
  );

  const batteryFree =
    device.hasBattery === false && Array.isArray(device.detail?.batteryList) && !device.detail.batteryList.length;
  const plants = useMemo(
    () => [{ id: account.id, sn: device.deviceSN, name: account.name, rows: windowRows, batteryFree }],
    [account.id, account.name, batteryFree, device.deviceSN, windowRows]
  );

  const hasPower = windowRows.some(
    (row) => nonnegative(row.generationPower) !== null || nonnegative(row.pvPower) !== null
  );
  const lastEarlierPower = rows.findLast(
    (row) => row.timestamp < begin && nonnegative(row.generationPower) !== null
  );
  const production = period !== '48h' ? productionWindow(windowRows, end) : null;
  const generation = rangeMode === 'generation' ? production : null;
  const chartBegin = generation?.begin ?? begin;
  const chartEnd = generation?.end ?? end;
  const label = generation
    ? `${formatSolarClock(chartBegin)} – ${formatSolarClock(chartEnd)} IST`
    : period === '48h'
      ? 'Last 48 hours · IST'
      : period === 'date'
        ? `${activeDayStr} · 12:00 AM to midnight IST`
        : `12:00 AM to ${period === 'today' ? formatSolarClock(end) : 'midnight'} IST`;

  const noData = !activeLoadReady
    ? 'Loading device readings…'
    : activeLoadError
      ? activeLoadErrorMsg
      : hasPower
        ? 'No generation above 20 W recorded in this window.'
        : `FoxESS hasn’t returned power readings ${period === 'today' ? 'for today yet' : 'for this date'}.`;

  const matchedDays = useMemo(() => analyzePlantPeriods(rows, Date.now()), [rows]);

  // Compute today's peak AC power for the hero summary
  const todayWindow = solarDayWindow(now, 0);
  const peakTodayAc = useMemo(() => {
    let best = null;
    for (const row of rows) {
      if (row.timestamp < todayWindow.begin || row.timestamp > todayWindow.end) continue;
      const p = acPower(row);
      if (p !== null && (!best || p > best.value)) {
        best = { value: p, timestamp: row.timestamp };
      }
    }
    return best;
  }, [rows, todayWindow.begin, todayWindow.end]);

  const [wxRetryTick, setWxRetryTick] = useState(0);
  const wxDay = period === 'today' ? todayStr : period === 'yesterday' ? yesterdayStr : selectedDate;
  const wxKey = JSON.stringify([account.id, period, wxDay, dataVersion, account.arraySpec, account.dcCapacityKwp, wxRetryTick]);
  useEffect(() => {
    let cancelled = false;
    const opts = {
      ...(period === '48h' ? { hours: 48 } : { startDate: wxDay, endDate: wxDay }),
      ...(wxRetryTick > 0 ? { refresh: true } : {}),
    };
    getAccountWeather(account.id, opts)
      .then((data) => resolveWeatherWithFallback(data))
      .then((resolved) => {
        if (!cancelled) setWeatherState({ key: wxKey, data: resolved });
      })
      .catch(() => {
        if (!cancelled) setWeatherState({ key: wxKey, data: { available: false } });
      });
    return () => {
      cancelled = true;
    };
  }, [account.id, period, wxDay, wxKey, wxRetryTick]);

  const weatherSummary = weatherState?.key === wxKey ? weatherState.data : null;

  const dcKwp = Number(account?.dcCapacityKwp || account?.plant?.capacityKwp || 0);
  const monthKwh = nonnegative(device.generation?.month);
  const lifetimeKwh = nonnegative(device.generation?.cumulative) ?? nonnegative(device.metricMap?.generation?.value);

  const chooseDate = (nextStr) => {
    if (!nextStr) return;
    const clamped = nextStr > todayStr ? todayStr : nextStr < installDate ? installDate : nextStr;
    const nextPreset = clamped === todayStr ? 'today' : clamped === yesterdayStr ? 'yesterday' : 'date';
    if (onChangeGlobalTime) {
      onChangeGlobalTime((cur) => ({ ...(cur || {}), preset: nextPreset, focusDate: clamped }));
    } else {
      setSelectedDate(clamped);
      setPeriod(nextPreset);
    }
  };

  const recentFaults = recentFaultSummary?.key === recentKey ? recentFaultSummary.count : 0;
  const recentFaultNotice =
    period === 'today' && recentFaults > 0
      ? `${recentFaults} fault${recentFaults === 1 ? '' : 's'} in last 3 days · Inspect 48h`
      : null;

  return (
    <>
      <div className="sp-hero-grid">
        <SolarFlowDiagram
          account={account}
          device={device}
          statusBadge={statusBadge}
          statusSubtext={statusSubtext}
          live={live}
          history={rows}
          settings={settings}
          peakTodayAc={peakTodayAc}
        />
        <SolarImpactPanel
          match={matchedDays}
          monthKwh={monthKwh}
          lifetimeKwh={lifetimeKwh}
          dcKwp={dcKwp}
          settings={settings}
        />
      </div>

      <section className="sp-card sp-calendar-bar" aria-label="Global history and comparison time range">
        <div className="sp-calendar-group">
          <span className="sp-compare-lbl">Global range:</span>
          <div className="plant-day-switch" aria-label="History quick window">
            {[
              ['today', 'Today', todayStr],
              ['yesterday', 'Yesterday', yesterdayStr],
              ['48h', '48h', todayStr],
            ].map(([value, title, dateVal]) => (
              <button
                type="button"
                key={value}
                aria-pressed={period === value}
                onClick={() => {
                  if (onChangeGlobalTime) {
                    onChangeGlobalTime((cur) => ({ ...(cur || {}), preset: value, focusDate: dateVal }));
                  } else {
                    setPeriod(value);
                    setSelectedDate(dateVal);
                  }
                }}
              >
                {title}
              </button>
            ))}
          </div>

          <div className="sp-date-stepper">
            <button
              type="button"
              className="solar-icon"
              aria-label="Previous calendar day"
              disabled={activeDayStr <= installDate}
              onClick={() => chooseDate(shiftSolarDate(activeDayStr, -1))}
            >
              <ChevronLeft size={16} aria-hidden="true" />
            </button>
            <label className="sp-date-input-wrap" htmlFor="single-history-date">
              <CalendarDays size={14} aria-hidden="true" />
              <input
                id="single-history-date"
                name="historyDate"
                type="date"
                min={installDate}
                max={todayStr}
                value={activeDayStr}
                onChange={(e) => chooseDate(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="solar-icon"
              aria-label="Next calendar day"
              disabled={activeDayStr >= todayStr}
              onClick={() => chooseDate(shiftSolarDate(activeDayStr, 1))}
            >
              <ChevronRight size={16} aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className="sp-compare-date-group">
          <span className="sp-compare-lbl">
            <ArrowRightLeft size={14} aria-hidden="true" /> Compare day:
          </span>
          <button
            type="button"
            className="solar-button"
            aria-pressed={compareDate === yesterdayStr && activeDayStr !== yesterdayStr}
            onClick={() => {
              const target = activeDayStr === yesterdayStr ? shiftSolarDate(yesterdayStr, -1) : yesterdayStr;
              setCompareDate(compareDate === target ? '' : target);
            }}
          >
            {activeDayStr === yesterdayStr ? 'vs 2 days ago' : 'vs Yesterday'}
          </button>
          <label className="sp-date-input-wrap" htmlFor="single-compare-date">
            <input
              id="single-compare-date"
              name="compareDate"
              type="date"
              aria-label="Pick baseline comparison date"
              min={installDate}
              max={todayStr}
              value={compareDate}
              onChange={(e) => setCompareDate(e.target.value)}
            />
          </label>
        </div>
      </section>

      {compareDate && compareDate !== activeDayStr && (
        <SelfComparePanel
          account={account}
          device={device}
          channels={channels}
          primaryDate={activeDayStr}
          primaryRows={windowRows}
          compareDate={compareDate}
          settings={settings}
          onChangeCompareDate={setCompareDate}
        />
      )}

      {weatherSummary && !weatherSummary.available && (
        <section className="sp-card sp-overview-weather" aria-label="Local outdoor sunlight unavailable">
          <div className="sp-flow-head">
            <div>
              <h2 className="sp-card-title">
                <Sun size={16} aria-hidden="true" /> Outdoor sunlight &amp; Open-Meteo estimate unavailable
              </h2>
              <p className="sp-muted-line">
                {weatherSummary.error || 'Could not reach Open-Meteo sky irradiance for this window or site location yet.'}
              </p>
            </div>
            <div className="sp-flow-badges">
              <button type="button" className="solar-button" onClick={() => setWxRetryTick((n) => n + 1)}>
                Retry weather
              </button>
              {onOpenSettings && (
                <button type="button" className="solar-button" onClick={onOpenSettings}>
                  <Edit3 size={13} aria-hidden="true" /> Pin roof &amp; angle
                </button>
              )}
            </div>
          </div>
        </section>
      )}

      {weatherSummary?.available && (
        <section className="sp-card sp-overview-weather" aria-label="Local outdoor sunlight and expected output">
          <div className="sp-flow-head">
            <div>
              <h2 className="sp-card-title">
                <Sun size={16} aria-hidden="true" /> Outdoor sunlight &amp; Open-Meteo estimate · {weatherSummary.locationLabel}
              </h2>
              <p className="sp-muted-line">
                {weatherSummary.tiltedPlane && weatherSummary.siteProfile?.facingLabel
                  ? `${weatherSummary.siteProfile.facingLabel} (tilted irradiance) · `
                  : 'Horizontal sky GHI · '}
                Regional ~9 km Open-Meteo sky benchmark (±15% cloud variance), not a revenue meter.
              </p>
            </div>
            <div className="sp-flow-badges">
              {weatherSummary.actualVsExpectedPct != null && (
                <span
                  className={`sp-pill ${
                    weatherSummary.actualVsExpectedPct >= 82
                      ? 'sp-pill-emerald'
                      : weatherSummary.actualVsExpectedPct >= 65
                        ? 'sp-pill-accent'
                        : 'sp-pill-warn'
                  }`}
                >
                  {weatherSummary.actualVsExpectedPct}% of ~{number(weatherSummary.expectedAcKwh)} kWh expected
                </span>
              )}
              {onOpenSettings && (
                <button type="button" className="solar-button" onClick={onOpenSettings}>
                  <Edit3 size={13} aria-hidden="true" />
                  {account.siteMeta?.latitude != null ? 'Site pin & angle' : 'Pin roof & angle'}
                </button>
              )}
            </div>
          </div>

          <div className="sp-overview-wx-grid">
            <div className="sp-overview-wx-cell">
              <span>Actual vs Expected (~78% PR)</span>
              <strong>
                {weatherSummary.actualAcKwh != null ? `${number(weatherSummary.actualAcKwh)} kWh` : '—'}
                {weatherSummary.expectedAcKwh != null && (
                  <small> / ~{number(weatherSummary.expectedAcKwh)} kWh</small>
                )}
              </strong>
              {period === 'today' &&
                weatherSummary.expectedFullDayAcKwh != null &&
                Math.abs(weatherSummary.expectedFullDayAcKwh - (weatherSummary.expectedAcKwh ?? 0)) >= 0.3 && (
                  <em>Full-day sky est ~{number(weatherSummary.expectedFullDayAcKwh)} kWh</em>
                )}
            </div>
            <div className="sp-overview-wx-cell">
              <span>{weatherSummary.tiltedPlane ? 'Tilted sunlight (GTI)' : 'Sky sunlight (GHI)'}</span>
              <strong>{number(weatherSummary.daytimeIrradiationKwhM2)} kWh/m²</strong>
              {weatherSummary.peakWm2 != null && <em>Peak {weatherSummary.peakWm2} W/m²</em>}
            </div>
            <div className="sp-overview-wx-cell">
              <span>Sky &amp; temp</span>
              <strong>
                {weatherSummary.meanCloudPct != null ? `${weatherSummary.meanCloudPct}% cloud` : '—'}
              </strong>
              {weatherSummary.meanTempC != null && <em>{weatherSummary.meanTempC}°C ambient</em>}
            </div>
            <div className="sp-overview-wx-cell">
              <span>Weather PR &amp; sky fit</span>
              <strong>
                {weatherSummary.performanceRatioPct != null ? `${weatherSummary.performanceRatioPct}% PR` : '—'}
              </strong>
              {weatherSummary.solarCorrelationR != null && (
                <em>Hour fit r = {weatherSummary.solarCorrelationR.toFixed(2)}</em>
              )}
            </div>
          </div>
        </section>
      )}

      <EvidenceTimeline
        plants={plants}
        begin={chartBegin}
        end={chartEnd}
        periodLabel={label}
        recentFaultNotice={recentFaultNotice}
        onViewRecentFaults={() => setPeriod('48h')}
        weatherHourly={weatherSummary?.expectedSeries || weatherSummary?.hourly}
        historyError={activeLoadErrorMsg}
        supporting={
          <div className="sp-report-grid">
            <EnergyHistory
              account={account}
              device={device}
              dataVersion={dataVersion}
              settings={settings}
              focusDate={activeDayStr}
              defaultDimension={period === '48h' ? 'month' : 'day'}
            />
            <LatestReadings account={account} device={device} />
          </div>
        }
        emptyMessage={
          (!hasPower || (period === 'today' && !production)) && (
            <div className="no-sample-note">
              <div>
                <strong>{noData}</strong>
                {lastEarlierPower && period === 'today' && (
                  <p>Latest history sample {formatSolarTime(lastEarlierPower.timestamp)} IST</p>
                )}
              </div>
              {activeLoadReady && !activeLoadError && period === 'today' && (
                <button className="solar-button" onClick={() => setPeriod('yesterday')}>
                  View yesterday
                </button>
              )}
            </div>
          )
        }
        tools={
          <div className="plant-period-tools">
            {production && (
              <button
                type="button"
                className="plant-axis-toggle"
                onClick={() => setRangeMode(rangeMode === 'full' ? 'generation' : 'full')}
              >
                {rangeMode === 'full' ? 'Use generation hours' : 'Show full day'}
              </button>
            )}
          </div>
        }
      />

      <PanelCleaningTracker
        accounts={accounts || [account]}
        focusAccountId={account.id}
        title="Panel wash &amp; soiling tracker"
      />
    </>
  );
}

export default function AccountDetailView({
  accounts,
  selectedAccountId,
  onSelectAccount,
  dataVersion,
  onOpenSettings,
  settings,
  globalTime,
  onChangeGlobalTime,
}) {
  const account = accounts.find((item) => item.id === selectedAccountId) || accounts[0];
  const devices = account?.devices || EMPTY;
  const [serial, setSerial] = useState('');
  const device = devices.find((item) => item.deviceSN === serial) || devices[0];

  if (!account) {
    return (
      <section className="solar-panel solar-empty-state">
        <Sun size={28} aria-hidden="true" />
        <h1>Connect a plant</h1>
        <p>Add a FoxESS API key to see power flow, generation and device history.</p>
        <button className="solar-button solar-button-primary" onClick={onOpenSettings}>
          <Plus size={16} /> Add plant
        </button>
      </section>
    );
  }

  const metrics = device?.metricMap || {};
  const sampleTime = parseSolarTimestamp(device?.lastUpdateTime);
  const state = metrics.runningState?.value;
  const connection =
    device?.status === 3
      ? 'Standby / Offline'
      : device?.status === 2
        ? 'Device fault'
        : device?.status === 1
          ? 'Online'
          : 'Connection unavailable';
  const stale = Number.isFinite(sampleTime) && Date.now() - sampleTime > 15 * 60_000;
  const live = device?.status === 1 && Number.isFinite(sampleTime) && !stale;
  const mode = runningState(state);
  const producing = live && nonnegative(metrics.generationPower?.value) > 0.02;
  const statusTitle = producing
    ? 'Generating'
    : device?.status === 3
      ? 'Night standby'
      : device?.status === 1 && state != null && mode !== 'Unrecognized state'
        ? `${connection} · ${mode}`
        : connection;

  const statusBadge = (
    <span className={`sp-status-pill ${producing ? 'is-live' : device?.status === 2 ? 'is-fault' : ''}`}>
      <span className="sp-status-dot" aria-hidden="true" />
      {statusTitle}
    </span>
  );

  const statusSubtext = Number.isFinite(sampleTime)
    ? `${stale ? 'Stale · ' : ''}Last reading ${formatSolarTime(sampleTime)} IST`
    : 'Device sample time unavailable';

  const capacity = nonnegative(account.dcCapacityKwp || account.plant?.capacityKwp);
  const acCap = nonnegative(device?.detail?.capacity);
  const logger = account.modules?.[0] || null;

  return (
    <div className="solar-view single-plant-view">
      <header className="page-heading home-heading sp-page-header">
        <div>
          <h1>{device?.stationName || account.name}</h1>
          <p className="page-subtitle home-location">
            {(account.siteMeta?.locationLabel || account.plant?.city) && (
              <>
                <MapPin size={14} aria-hidden="true" />
                <span>{account.siteMeta?.locationLabel || account.plant.city}</span>
              </>
            )}
            {capacity > 0 && <span>{number(capacity)} kWp DC</span>}
            {acCap > 0 && <span className="home-ac-capacity">{number(acCap)} kW AC</span>}
            {account.arraySpec && (
              <span className="home-ac-capacity">
                <Compass size={12} className="inline align-text-bottom mr-1" aria-hidden="true" />
                {account.arraySpec}
              </span>
            )}
            {logger?.softVersion && (
              <span className="home-ac-capacity">
                <Wifi size={12} className="inline align-text-bottom mr-1" aria-hidden="true" />
                Logger v{logger.softVersion}
              </span>
            )}
          </p>
        </div>
        <div className="plant-picker">
          <label className="solar-field plant-select" htmlFor="single-plant-select">
            <span className="sr-only">Plant</span>
            <select
              id="single-plant-select"
              name="plantAccount"
              value={account.id}
              onChange={(event) => onSelectAccount(event.target.value)}
            >
              {accounts.map((item) => (
                <option value={item.id} key={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          {devices.length > 1 && (
            <label className="solar-field" htmlFor="single-inverter-select">
              Inverter
              <select
                id="single-inverter-select"
                name="inverterSerial"
                value={device?.deviceSN || ''}
                onChange={(event) => setSerial(event.target.value)}
              >
                {devices.map((item, index) => (
                  <option key={item.deviceSN} value={item.deviceSN}>
                    Inverter {index + 1}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      </header>

      {device ? (
        <PlantHistory
          key={`history-${device.deviceSN}`}
          account={account}
          accounts={accounts}
          device={device}
          dataVersion={dataVersion}
          live={live}
          settings={settings}
          statusBadge={statusBadge}
          statusSubtext={statusSubtext}
          globalTime={globalTime}
          onChangeGlobalTime={onChangeGlobalTime}
          onOpenSettings={onOpenSettings}
        />
      ) : (
        <div className="solar-panel solar-message">
          <CircleAlert size={17} aria-hidden="true" />
          <span>{account.error || 'FoxESS returned no inverter for this plant.'}</span>
          {onOpenSettings && (
            <button type="button" className="solar-button" onClick={onOpenSettings}>
              Update key in Settings
            </button>
          )}
        </div>
      )}
    </div>
  );
}

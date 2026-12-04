import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, ArrowRight, BatteryCharging, CalendarClock, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, Clock, CloudSun, Compass, Cpu, Droplets, Gauge, Info,
  ArrowLeftRight, ArrowUpDown, RefreshCw, BadgeCheck, CalendarDays, History, Leaf, MapPin, Percent, PlugZap, Ruler, SlidersHorizontal, SunMedium, TowerControl, Users, Sparkles, Sun, Sunrise, Sunset, Thermometer, TrendingUp, TriangleAlert, Wallet, Wifi, Zap, SlidersHorizontal as SetupIcon, CircleCheck,
} from 'lucide-react';
import {
  addCleaningLog, deleteCleaningLog, getAccountWeather, getCleaningTracker, getDeviceFaults, getDeviceHistory, getDeviceReport,
} from '../api';
import { resolveWeatherWithFallback } from '../openMeteoFallback';
import { analyzePlantPeriods, analyzePlantWindow, compareWeatherPacing } from '../plantAnalysis';
import { historyRows, nonnegative } from '../diagnosticReadings';
import { powerFlowReadings } from '../powerFlowReadings';
import { buildInsights, verdict, partStatus } from '../plantInsights';
import { diagnoseElectrical } from '../electricalDiagnosis';
import { buildIssues, CHECKS, EVENT_LABEL, voltageVsExport, dataQuality, lossBreakdown } from '../issues';
import { siteProfile } from '../siteProfile';
import { MIN_AFTER_DAYS, alignSeries, modelEvidence, ownWashEvidence, peerPace, peerWashEvidence, soilingTrend } from '../soilingEvidence';
import { shiftSolarDate, solarDateWindow, toSolarDatetimeInput } from '../solarTime';
import { useTheme } from '../theme';
import './dashboard.css';


const DAY = 86_400_000;
const num = (v) => (v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v));
const f = (v, d = 1) => (num(v) == null ? null : num(v).toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));
const hhmm = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const isoMs = (iso) => new Date(iso.replace(' ', 'T') + ':00+05:30').getTime();
const todayStr = () => toSolarDatetimeInput(new Date()).slice(0, 10);
const VARS = 'generationPower,pvPower,pv1Volt,pv1Current,pv1Power,pv2Volt,pv2Current,pv2Power,pv3Volt,pv3Current,pv3Power,RVolt,RCurrent,RFreq,invTemperation,boostTemperation';
const TEAL = '#2dd4bf';
const VIOLET = '#a78bfa';

/* ------------------------------------------------------------------ data */
// Wash facts worked out from the days up to the viewed date only, never from the server's 'as of today' summary.
function washSummary(series, lastWash, date) {
  const prs = series.filter((r) => !r.partial && r.weatherPrPct != null).slice(-5).map((r) => r.weatherPrPct).sort((a, b) => a - b);
  const recentAvg = prs.length ? prs[Math.floor((prs.length - 1) / 2)] : null;
  const days = lastWash ? Math.round((Date.parse(`${date}T12:00:00Z`) - Date.parse(`${lastWash}T12:00:00Z`)) / 86_400_000) : null;
  return { recentAvg, lastWashDate: lastWash, daysSinceWash: days != null && days >= 0 ? days : null, washGainPct: null };
}

const NO_EXTRA = { cleaning: null, series: [], logs: [], allLogs: [], soil: {}, faults: [], extraFailed: [] };

function useDashboard(account, device, date, peerIds) {
  const [core, setCore] = useState({ date: null });
  const [extra, setExtra] = useState({ key: null });
  const [tick, setTick] = useState(0);
  const sn = device?.deviceSN;
  const peerKey = peerIds.join(',');
  const isToday = date === todayStr();

  // Stage 1: what the first screen needs (power curve, weather). Shown as soon as it arrives.
  useEffect(() => {
    if (!sn) return undefined;
    let alive = true;
    let attempt = 0;
    let retryTimer = null;
    const prev = shiftSolarDate(date, -1);
    const start = shiftSolarDate(date, -2);
    const load = async () => {
      if (!alive) return;
      const [hist, wx, wxPrev] = await Promise.allSettled([
        getDeviceHistory(account.id, sn, { startDate: start, endDate: date, variables: VARS }),
        getAccountWeather(account.id, { startDate: date, endDate: date }).then(resolveWeatherWithFallback),
        getAccountWeather(account.id, { startDate: prev, endDate: prev }).then(resolveWeatherWithFallback),
      ]);
      if (!alive) return;
      const failed = [['history', hist], ['weather', wx]].filter(([, r]) => r.status === 'rejected' || (r.status === 'fulfilled' && r.value == null)).map(([k]) => k);
      if (failed.length && attempt < 2) { attempt += 1; clearTimeout(retryTimer); retryTimer = setTimeout(load, 3000 * attempt); }
      const ok = (r) => (r.status === 'fulfilled' ? r.value : null);
      const rows = ok(hist) ? historyRows(ok(hist).data) : [];
      const ref = isToday ? Date.now() : solarDateWindow(date).end;
      const match = analyzePlantPeriods(rows, ref);
      const weather = ok(wx);
      const previousWeather = ok(wxPrev);
      setCore({ date, failed, rows, weather, previousWeather, match, pacing: compareWeatherPacing(match, weather, previousWeather) });
    };
    load();
    const t = isToday ? setInterval(load, 300_000) : null;
    return () => { alive = false; if (t) clearInterval(t); clearTimeout(retryTimer); };
  }, [account.id, sn, date, tick]);

  // Stage 2: slower context (45 days of cleaning history across plants, fault log). Fills in cards as it lands.
  const extraKey = `${account.id}|${date}|${peerKey}|${tick}`;
  useEffect(() => {
    if (!sn) return undefined;
    let alive = true;
    let attempt = 0;
    let retryTimer = null;
    const load = async () => {
      if (!alive) return;
      const [clean, faults] = await Promise.allSettled([
        getCleaningTracker({ accountIds: [account.id, ...peerIds], days: 45 }),
        getDeviceFaults(account.id, sn, date),
      ]);
      if (!alive) return;
      const extraFailed = clean.status === 'rejected' || (clean.status === 'fulfilled' && clean.value == null) ? ['cleaning'] : [];
      if (extraFailed.length && attempt < 2) { attempt += 1; clearTimeout(retryTimer); retryTimer = setTimeout(load, 3000 * attempt); }
      const ok = (r) => (r.status === 'fulfilled' ? r.value : null);
      const rawCl = ok(clean);
      // Never let days after the viewed date leak into averages, trends or wash evidence.
      const cl = rawCl ? { ...rawCl, series: (rawCl.series || []).filter((r) => r.date <= date) } : null;
      const own = (cl?.series || []).map((r) => ({ date: r.date, partial: r.isPartialDay, ...(r.plants?.[account.name] || {}) }));
      // A wash logged after the viewed day did not exist on that day.
      const upTo = (l) => (l.cleanedDate || l.cleaned_date || '').slice(0, 10) <= date;
      const allLogs = (cl?.logs || []).filter(upTo);
      const myLogs = allLogs.filter((l) => l.accountId === account.id);
      const lastWash = myLogs.map((l) => (l.cleanedDate || '').slice(0, 10)).sort().at(-1) || null;
      const aligned = peerIds.length ? alignSeries(cl, account.name) : null;
      setExtra({
        key: extraKey, extraFailed,
        cleaning: washSummary(own, lastWash, date),
        series: own, logs: myLogs, allLogs,
        soil: {
          model: modelEvidence(own, lastWash), trend: soilingTrend(own, lastWash),
          ownWash: aligned ? ownWashEvidence({ ownName: account.name, plants: aligned, logs: allLogs }) : null,
          peerWash: aligned ? peerWashEvidence({ ownName: account.name, plants: aligned, logs: allLogs }) : null,
          peerPace: aligned ? peerPace({ ownName: account.name, plants: aligned, logs: allLogs, today: date }) : [],
        },
        faults: ok(faults)?.events || [],
      });
    };
    load();
    return () => { alive = false; clearTimeout(retryTimer); };
  }, [extraKey, sn]);

  const coreReady = core.date === date;
  const extraReady = extra.key === extraKey;
  const merged = extraReady ? extra : NO_EXTRA;
  return {
    ...(coreReady ? core : { date: core.date }), ...merged,
    failed: [...(coreReady ? core.failed || [] : []), ...(extraReady ? extra.extraFailed || [] : [])],
    ready: coreReady, extraReady, reload: () => setTick((n) => n + 1),
  };
}

/* ----------------------------------------------------------- chart base */
const ChartCore = lazy(() => import('./ChartCore'));

// Draws a chart only once it is near the screen, so a long page never starts every chart (or downloads the chart engine) up front.
function Chart(props) {
  const { height = 260 } = props;
  const holder = useRef(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    if (near || !holder.current) return undefined;
    if (typeof IntersectionObserver === 'undefined') { setNear(true); return undefined; }
    const io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) { setNear(true); io.disconnect(); } }, { rootMargin: '400px 0px' });
    io.observe(holder.current);
    return () => io.disconnect();
  }, [near]);
  if (!near) return <div ref={holder} className="pd-skel pd-bone" style={{ minHeight: height, flex: `1 1 ${height}px`, width: '100%', borderRadius: 14 }} role="img" aria-label={props.label} />;
  return <Suspense fallback={<div className="pd-skel pd-bone" style={{ minHeight: height, flex: `1 1 ${height}px`, width: '100%', borderRadius: 14 }} />}><ChartCore {...props} /></Suspense>;
}
const axisTheme = (t) => ({
  x: { axisLabel: { color: t.muted, fontSize: 11, hideOverlap: true }, axisLine: { lineStyle: { color: t.line } }, axisTick: { show: false }, splitLine: { show: false } },
  y: { axisLabel: { color: t.muted, fontSize: 11 }, splitLine: { lineStyle: { color: t.line, type: 'dashed' } }, axisLine: { show: false } },
});
const area = (c) => ({ color: { type: 'linear', x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: `${c}44` }, { offset: 1, color: `${c}00` }] } });
const timeAxis = (t, begin) => {
  const ax = axisTheme(t);
  return { type: 'time', min: begin, max: begin + DAY, interval: 4 * 3_600_000, ...ax.x, axisLabel: { ...ax.x.axisLabel, formatter: (v) => hhmm(v) } };
};

const zoom = (t, { slider = true } = {}) => [
  { type: 'inside', filterMode: 'none', zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false },
  ...(slider ? [{ type: 'slider', height: 24, bottom: 2, borderColor: 'transparent', backgroundColor: `${t.line}55`, fillerColor: `${t.accent}33`, handleSize: 22, textStyle: { color: t.muted, fontSize: 10 }, brushSelect: false }] : []),
];
const washLines = (logs, t, fmt = (d) => d) => (logs || []).map((l) => ({ xAxis: fmt((l.cleanedDate || l.cleaned_date || '').slice(0, 10)), label: { formatter: 'Washed', color: '#38bdf8', fontSize: 10 }, lineStyle: { color: '#38bdf8', type: 'solid', width: 1.5 } }));

/* ------------------------------------------------------------ primitives */
function Card({ title, icon: Icon, aside, children, className = '', span, subtitle, help, collapsible = true, defaultShut = false, phoneShut = false }) {
  const [open, setOpen] = useState(false);
  const [shut, setShut] = useState(defaultShut || (phoneShut && narrow));
  return (
    <section className={`pd-card ${className}`} data-span={span}>
      {(title || aside) && (
        <header className="pd-card-head">
          <div className="pd-card-title">
            {Icon && <span className="pd-card-icon"><Icon size={16} strokeWidth={1.7} aria-hidden="true" /></span>}
            <div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>
          </div>
          {help && <button className="pd-help" aria-expanded={open} aria-label={`What is ${title}?`} onClick={() => setOpen((o) => !o)}><CircleHelp size={16} strokeWidth={1.7} /></button>}
          {collapsible && title && <button type="button" className="pd-help pd-collapse" aria-expanded={!shut} aria-label={`${shut ? 'Expand' : 'Collapse'} ${title}`} title={shut ? 'Expand' : 'Collapse'} onClick={() => setShut((v) => !v)}><ChevronDown size={16} strokeWidth={1.8} style={{ transform: shut ? 'none' : 'rotate(180deg)', transition: 'transform .2s' }} /></button>}
        </header>
      )}
      {!shut && open && help && <div className="pd-helptext">{help}</div>}
      {!shut && aside && <div className="pd-tools">{aside}</div>}
      {!shut && children}
    </section>
  );
}
function Segmented({ value, onChange, options, label }) {
  return (
    <div className="pd-seg" role="tablist" aria-label={label}>
      {options.map(([v, t]) => <button key={v} role="tab" aria-selected={value === v} onClick={() => onChange(v)}>{t}</button>)}
    </div>
  );
}
function More({ label = 'Show details', children, defaultOpen }) {
  const [open, setOpen] = useState(defaultOpen ?? !narrow);
  return (
    <div className="pd-more" data-open={open}>
      <button type="button" className="pd-more-btn" aria-expanded={open} onClick={() => setOpen((o) => !o)}>{open ? 'Show less' : label}<ChevronDown size={15} aria-hidden="true" /></button>
      <div className="pd-more-body">{children}</div>
    </div>
  );
}
const narrow = typeof window !== 'undefined' && window.matchMedia('(max-width: 640px)').matches; // first-render default only
function useNarrow() {
  const [v, setV] = useState(narrow);
  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const mq = window.matchMedia('(max-width: 640px)');
    const on = () => setV(mq.matches);
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, []);
  return v;
}
const Section = ({ title, note }) => <div className="pd-section" data-span="2"><h2>{title}</h2><p>{note}</p></div>;
const Retry = ({ what, onRetry }) => <div className="pd-retry"><p>We could not load the {what} just now.</p><button type="button" onClick={onRetry}><RefreshCw size={14} aria-hidden="true" /> Try again</button></div>;
const Empty = ({ children }) => <p className="pd-empty">{children}</p>;
const Skeleton = ({ h = 200 }) => <div className="pd-skel" style={{ height: h }} />;

/* ---------------------------------------------------------------- header */
function Header({ account, date, setDate, v }) {
  const today = todayStr();
  const meta = account.siteMeta;
  return (
    <header className="pd-header">
      <div>
        <div className="pd-title"><h1>{account.name}</h1>{v ? <span className="pd-chip" data-tone={v.tone}>{v.text}</span> : <span className="pd-skel pd-bone" style={{ height: 24, width: 96, borderRadius: 12 }} />}</div>
        <p className="pd-sub">
          <MapPin size={13} aria-hidden="true" />{meta?.locationLabel || 'Location not set'}
          {account.dcCapacityKwp ? ` · ${account.dcCapacityKwp} kWp` : ''}
          {meta?.facingCardinal ? ` · faces ${meta.facingCardinal}` : ''}
          {(account.siteSource === 'community' || account.dcSource === 'community') && <small className="pd-unverified" title="Details came from another user of this app, not the plant's owner. They may be wrong."> · details from another user, unverified</small>}
        </p>
      </div>
      <div className="pd-datebar">
        <Segmented label="Day" value={date === today ? 'today' : date === shiftSolarDate(today, -1) ? 'yest' : 'other'}
          onChange={(k) => setDate(k === 'today' ? today : shiftSolarDate(today, -1))}
          options={[['today', 'Today'], ['yest', 'Yesterday']]} />
        <div className="pd-stepper">
          <button className="pd-iconbtn" aria-label="Previous day" onClick={() => setDate(shiftSolarDate(date, -1))}><ChevronLeft size={18} /></button>
          <input type="date" aria-label="Pick a date" value={date} max={today} onChange={(e) => e.target.value && setDate(e.target.value)} />
          <button className="pd-iconbtn" aria-label="Next day" disabled={date >= today} onClick={() => setDate(shiftSolarDate(date, 1))}><ChevronRight size={18} /></button>
        </div>
      </div>
    </header>
  );
}

/* ------------------------------------------------------------------ hero */
function integrate(rows, date) {
  const { begin, end } = solarDateWindow(date);
  const pts = rows.filter((r) => r.timestamp >= begin && r.timestamp <= end && nonnegative(r.generationPower) != null);
  let kwh = 0;
  for (let i = 1; i < pts.length; i++) {
    const gap = pts[i].timestamp - pts[i - 1].timestamp;
    if (gap > 0 && gap <= 900_000) kwh += ((pts[i].generationPower + pts[i - 1].generationPower) / 2) * gap / 3_600_000;
  }
  return kwh;
}
function Hero({ account, data: loaded, date, settings, sunset }) {
  // While another date loads, drop the previous day's rows so no stale figure is shown.
  const data = loaded.ready ? loaded : { ...loaded, rows: [], weather: null, series: [], model: null };
  const t = account.totals || {};
  const isToday = date === todayStr();
  const w = data.weather;
  const energy = isToday ? num(t.todayGeneration) : (data.series || []).find((r) => r.date === date)?.kwh ?? (data.rows?.length ? integrate(data.rows, date) : null);
  const peak = data.model?.peakAC;
  const day = (data.rows || []).filter((r) => r.timestamp >= solarDateWindow(date).begin && nonnegative(r.generationPower) > 0.02);
  const first = day[0]?.timestamp;
  const last = day.at(-1)?.timestamp;
  // The inverter going idle at dusk is not 'offline', but the day is over: stop saying 'now' and 'on track'.
  const live = isToday && (num(t.generationPower) ?? 0) > 0.02;
  const pastSunset = sunset != null && Date.now() > sunset;
  const finished = isToday && !live && (pastSunset || (last != null && Date.now() - last > 30 * 60_000));
  const projected = isToday && !finished && !pastSunset && (w?.expectedAcKwh ?? 0) >= 1 && w?.expectedFullDayAcKwh && w.actualVsExpectedPct ? Math.max(energy ?? 0, w.expectedFullDayAcKwh * w.actualVsExpectedPct / 100) : null;
  const lastTs = Date.parse(String(account.devices?.[0]?.lastUpdateTime || '').replace(' IST', '').replace(' ', 'T') + (/[zZ+]/.test(String(account.devices?.[0]?.lastUpdateTime || '')) ? '' : '+05:30'));
  // Idle is only a fair word when the sun is down; in daylight a silent logger means the data stopped.
  const stale = isToday && !live && !pastSunset && Number.isFinite(lastTs) && Date.now() - lastTs > 20 * 60_000 && new Date(Date.now() + 19_800_000).getUTCHours() >= 8;
  const co2 = num(settings?.co2KgPerKwh);
  const past = (data.series || []).filter((r) => !r.partial && r.kwh > 0 && r.date < date).slice(-7).map((r) => r.kwh);
  const avg7 = past.length >= 3 ? past.reduce((a, b) => a + b, 0) / past.length : null;
  const full = projected ?? (isToday && !finished ? null : energy);
  // Compare the performance ratio (weather removed), not raw kWh: a cloudy day should not read as a fault.
  const prPast = (data.series || []).filter((r) => !r.partial && r.weatherPrPct != null && r.date < date).slice(-7).map((r) => r.weatherPrPct).sort((a, b) => a - b);
  const prMed = prPast.length >= 3 ? prPast[Math.floor(prPast.length / 2)] : null;
  const vsAvg = prMed && w?.performanceRatioPct != null && (!isToday || finished) ? (w.performanceRatioPct / prMed - 1) * 100 : null;
  const vsAvgRaw = vsAvg == null && avg7 && full != null && (!isToday || finished) ? (full / avg7 - 1) * 100 : null;
  const stats = [
    ['Now', isToday ? (live ? f(t.generationPower, 2) : stale ? 'No data' : 'Idle') : null, live ? 'kW' : '', Zap],
    ['Peak', peak ? f(peak.value, 2) : null, 'kW', Gauge],
    [isToday ? 'Yield today' : 'Yield', account.dcCapacityKwp && energy != null ? f(energy / account.dcCapacityKwp, 2) : null, 'kWh/kWp', Sun],
    ['PR', w?.performanceRatioPct != null ? f(w.performanceRatioPct, 0) : null, '%', Percent],
    ['PR vs 7 days', vsAvg != null ? `${vsAvg >= 0 ? '+' : ''}${f(vsAvg, 0)}` : null, '%', ArrowUpDown],
    ['Energy vs 7 days', vsAvgRaw != null ? `${vsAvgRaw >= 0 ? '+' : ''}${f(vsAvgRaw, 0)}` : null, '%', ArrowUpDown],
    ['CO₂ avoided', co2 && energy != null ? f(energy * co2, 1) : null, 'kg', Leaf],
    ['Active', first ? `${hhmm(first)}–${isToday && !finished ? 'now' : hhmm(last)}` : null, '', Sunrise],
  ].filter((x) => x[1] != null);
  const waiting = !data.ready || !data.extraReady ? ['Peak', 'PR', 'PR vs 7 days'].filter((l) => !stats.some((x) => x[0] === l)) : [];
  return (
    <Card className="pd-hero" span="2">
      <p className="pd-eyebrow">{isToday ? 'Generated today' : `Generated on ${date}`}</p>
      <p className="pd-big">{energy != null ? f(energy, 1) : '—'}<span>kWh</span></p>
      {projected && <p className="pd-proj">On track for about <b>{f(projected, 0)} kWh</b> by sunset</p>}
      {finished && <p className="pd-proj">Done for today{w?.actualVsExpectedPct != null ? <>, <b>{f(w.actualVsExpectedPct, 0)}%</b> of the sunlight model</> : ''}</p>}
      <dl className="pd-stats">{waiting.map((l) => <div key={l}><dt>{l}</dt><dd><span className="pd-skel pd-bone" style={{ height: 22, width: 54 }} /></dd></div>)}{stats.map(([l, v, u, Icon]) => <div key={l} title={l === 'PR' ? 'Performance ratio: energy made vs what the sunlight should give' : undefined}><dt><Icon size={13} strokeWidth={1.7} aria-hidden="true" />{l}</dt><dd>{v}<small>{u}</small></dd></div>)}</dl>
    </Card>
  );
}

/* ------------------------------------------------------------- live flow */
const clock = (ts) => (ts ? hhmm(ts) : '–');
function FlowCard({ flow, device, account, profile, date }) {
  if (!flow) return null;
  const t = account.totals || {};
  const isToday = date === todayStr();
  const live = isToday && flow.ac > 0.005;
  const strings = [1, 2, 3, 4].map((n) => ({ n, v: num(t[`pv${n}Volt`]), a: num(t[`pv${n}Current`]), w: num(t[`pv${n}Power`]) })).filter((s) => s.v > 0 || s.a > 0);
  const loss = flow.pv != null && flow.ac != null ? Math.max(0, flow.pv - flow.ac) : null;
  const dcShare = profile.kwp && flow.pv != null ? (flow.pv / profile.kwp) * 100 : null;
  const acShare = profile.acKw && flow.ac != null ? (flow.ac / profile.acKw) * 100 : null;
  const grid = flow.phases?.[0];
  const hasLoad = flow.load != null || flow.gridIn != null || flow.charge != null;
  const sun = profile.sun?.(date);
  const now = isToday ? Date.now() : (sun ? sun.sunset + 1 : 0);
  const pctDay = sun ? Math.min(100, Math.max(0, ((now - sun.sunrise) / (sun.sunset - sun.sunrise)) * 100)) : null;
  const left = sun && now < sun.sunset && now > sun.sunrise ? sun.sunset - now : null;
  const Bar = ({ v, tone }) => <span className="pd-fbar"><i style={{ width: `${Math.min(100, Math.max(2, v))}%` }} data-tone={tone} /></span>;
  return (
    <Card title={isToday ? 'Live flow' : `Flow at the day's peak`} icon={Activity} span="2" subtitle={isToday ? 'From the sun to the grid, with what each stage is doing' : `${date}, at ${flow.peakTs ? clock(flow.peakTs) : 'the busiest moment'}, when the plant made the most power`} aside={<span className="pd-live" data-on={live}>{isToday ? (live ? 'Generating' : 'Idle') : 'Peak'}</span>}>
      <div className="pd-flowwrap"><div className="pd-flow">
        <div className="pd-stage" data-on={flow.pv > 0.005}>
          <span className="pd-stage-ico"><Sun size={18} strokeWidth={1.7} aria-hidden="true" /></span>
          <small>Panels</small>
          <strong>{f(flow.pv, 2) ?? '–'}<em>kW</em></strong>
          {dcShare != null && <Bar v={dcShare} />}
          {dcShare != null && <p><b>{f(dcShare, 0)}%</b> of the array's {f(profile.kwp, 2)} kWp rating</p>}
          <small className="pd-cap">Sunlight turned into DC power</small>
        </div>
        <div className="pd-pipe" data-on={flow.pv > 0.005} aria-hidden="true"><i /></div>
        <div className="pd-stage" data-on={live}>
          <span className="pd-stage-ico"><Cpu size={18} strokeWidth={1.7} aria-hidden="true" /></span>
          <small>Inverter</small>
          <strong>{f(flow.ac, 2) ?? '–'}<em>kW</em></strong>
          {(flow.efficiency != null || acShare != null) && <Bar v={flow.efficiency != null ? flow.efficiency : acShare} tone="blue" />}
          <p>{flow.efficiency != null ? <><b>{f(flow.efficiency, 0)}%</b> converted{loss != null && loss > 0.005 ? `, ${f(loss, 2)} kW lost as heat` : ''}</> : acShare != null ? <><b>{f(acShare, 0)}%</b> of the inverter's rating</> : ''}</p>
          <small className="pd-cap">DC power turned into AC</small>
        </div>
        <div className="pd-pipe" data-on={live} aria-hidden="true"><i /></div>
        <div className="pd-stage" data-on={live}>
          <span className="pd-stage-ico"><TowerControl size={18} strokeWidth={1.7} aria-hidden="true" /></span>
          <small>{hasLoad ? 'Home and grid' : 'AC output'}</small>
          <strong>{f(hasLoad ? (flow.gridOut ?? flow.load ?? flow.ac) : flow.ac, 2) ?? '–'}<em>kW</em></strong>
          {grid?.volts > 0 && live && <Bar v={Math.max(2, Math.min(100, ((grid.volts - 207) / ((profile.gridMax || 253) - 207)) * 100))} tone={grid.volts >= (profile.gridWarn || 245) ? 'warn' : 'green'} />}
          <p>{grid?.volts ? <><b>{f(grid.volts, 0)} V</b>{grid.frequency ? ` · ${f(grid.frequency, 1)} Hz` : ''}{grid.volts >= (profile.gridWarn || 245) ? ', high' : ', normal'}{live || !isToday ? '' : ' · idle'}</> : ''}</p>
          <small className="pd-cap">{hasLoad ? 'Power reaching your home and the grid' : 'Power sent to the grid, and its voltage'}</small>
        </div>
      </div></div>
      {sun && (
        <div className="pd-sunstrip">
          <p className="pd-sunhead"><b>{isToday ? 'Daylight today' : `Daylight on ${date}`}</b>{left ? <span>{f(pctDay, 0)}% used · {Math.floor(left / 3_600_000)} h {Math.round((left % 3_600_000) / 60_000)} min left</span> : <span>{f(sun.dayLengthH, 1)} h of daylight</span>}</p>
          <div className="pd-sunline" role="img" aria-label={`Sun is ${f(pctDay, 0)} percent through the day`}><i style={{ width: `${pctDay ?? 0}%` }} /><b style={{ left: `${pctDay ?? 0}%` }} /></div>
          <div className="pd-suntimes">
            <span><Sunrise size={13} aria-hidden="true" />Sunrise {clock(sun.sunrise)}</span>
            {left && <span className="pd-sunnow">Now {clock(now)}</span>}
            <span><Sunset size={13} aria-hidden="true" />Sunset {clock(sun.sunset)}</span>
          </div>
        </div>
      )}
    </Card>
  );
}

/* -------------------------------------------------------------- insights */
const ICONS = { sky: CloudSun, yesterday: ArrowLeftRight, panels: Droplets, wash: Droplets, ownwash: BadgeCheck, peer: Users, meta: SlidersHorizontal, site: Ruler, cap2: Info, curtail: Zap, tod: Sunrise, conv: Gauge, temp: Thermometer, volt: Zap, fault: TriangleAlert, cap: Info, wait: Sun, clip: Gauge };
function InsightsCard({ items, onOpenSettings, title = 'What the data says', subtitle = 'Tap an insight to learn what it means and what to do.', help = "These findings come from comparing your plant's real output with the sunlight measured at your location, with yesterday, and with its own history. They are ranked: problems first, good news last." }) {
  const narrowNow = useNarrow();
  const renderItem = (i) => {
    const Icon = i.Icon || ICONS[i.key] || Activity;
    return (
      <li key={i.key} data-tone={i.tone}>
        <details>
          <summary>
            <span className="pd-ins-icon"><Icon size={17} strokeWidth={1.7} aria-hidden="true" /></span>
            <div><h3>{i.title}</h3><p>{i.body}</p></div>
            <ChevronDown size={16} className="pd-ins-chev" aria-hidden="true" />
          </summary>
          {i.learn && (
            <div className="pd-learn">
              <div><b>What this means</b><p>{i.learn.what}</p></div>
              <div><b>Why it happens</b><p>{i.learn.why}</p></div>
              <div><b>What to do</b><p>{i.learn.action}</p></div>
              {i.cta === 'site' && <button onClick={onOpenSettings}>Open plant settings</button>}
            </div>
          )}
        </details>
      </li>
    );
  };
  return (
    <Card title={title} icon={Sparkles} className="pd-insights" span="2" subtitle={subtitle} help={help}>
      {!items ? <Skeleton h={120} /> : !items.length ? <Empty>Nothing notable yet.</Empty> : (
        <>
        <ul>
          {items.slice(0, narrowNow ? 3 : 6).map(renderItem)}
        </ul>
        {items.length > (narrowNow ? 3 : 6) && <More label={`Show ${items.length - (narrowNow ? 3 : 6)} more findings`} defaultOpen={false}><ul>{items.slice(narrowNow ? 3 : 6).map(renderItem)}</ul></More>}
        </>
      )}
    </Card>
  );
}

/* ---------------------------------------------------------- issues (root cause) */

// One small chart per root-cause area, showing the readings behind the verdict.
function EvidenceChart({ area: name, rows, date, profile }) {
  const { begin } = useMemo(() => solarDateWindow(date), [date]);
  const pts = (k, from = begin, shift = 0) => rows.filter((r) => r.timestamp >= from && r.timestamp < from + DAY && nonnegative(r[k]) != null).map((r) => [r.timestamp + shift, nonnegative(r[k])]);
  const spec = useMemo(() => {
    if (name === 'Grid') return { note: 'Grid voltage against the warning and limit lines. Output (faint) falling when the line is high means the inverter is trimming.', main: [['Grid voltage (V)', pts('RVolt'), '#2563eb']], side: ['Output (kW)', pts('generationPower')], lines: [[profile.gridWarn || 245, 'Warning'], [profile.gridMax || 253, 'Limit']], unit: 'V', min: 'dataMin' };
    if (name === 'Shade') return { note: 'Output today against the previous days. A dip at the same clock time on several days is a fixed shadow.', main: [['Today', pts('generationPower'), '#d97706'], ...[1, 2, 3].map((k) => [`${k} day${k > 1 ? 's' : ''} before`, pts('generationPower', begin - k * DAY, k * DAY), ['#94a3b8', '#64748b', '#475569'][k - 1]])], unit: 'kW', min: 0 };
    if (name === 'Panels') return { note: 'String PV1 voltage and current. Both should rise and fall smoothly with the sun.', main: [['PV1 voltage (V)', pts('pv1Volt'), '#0d9488']], side: ['PV1 current (A)', pts('pv1Current')], unit: 'V', min: 0 };
    if (name === 'Inverter') return { note: 'Inverter casing temperature with output (faint). Conversion drifting down as it gets hot is the sign to look for.', main: [['Casing temperature (°C)', pts('invTemperation'), '#dc2626']], side: ['Output (kW)', pts('generationPower')], unit: '°C', min: 'dataMin' };
    return null;
  }, [name, rows, begin, profile]);
  if (!spec || !spec.main.some((m) => m[1].length > 2)) return null;
  return (
    <div className="pd-evidence">
      <p className="pd-foot">{spec.note}</p>
      <Chart height={230} label={`${name} evidence`} deps={[spec, begin]} build={(t) => {
        const ax = axisTheme(t);
        const series = spec.main.map(([n, d, c], i) => ({ name: n, type: 'line', data: d, showSymbol: false, smooth: 0.2, lineStyle: { width: i === 0 ? 2 : 1.2, color: c }, itemStyle: { color: c }, ...(i === 0 && spec.lines ? { markLine: { silent: true, symbol: 'none', data: spec.lines.map(([y, l]) => ({ yAxis: y, label: { formatter: l, color: t.muted, fontSize: 10 }, lineStyle: { color: l === 'Limit' ? '#dc2626' : '#d97706', type: 'dashed' } })) } } : {}) }));
        if (spec.side) series.push({ name: spec.side[0], type: 'line', yAxisIndex: 1, data: spec.side[1], showSymbol: false, areaStyle: area('#94a3b8'), lineStyle: { width: 1, color: '#94a3b8', opacity: 0.6 }, itemStyle: { color: '#94a3b8' }, z: 0 });
        const xs = spec.main.flatMap((m) => m[1].map((p) => p[0]));
        return {
          grid: { left: 40, right: spec.side ? 36 : 12, top: 16, bottom: 28 },
          xAxis: { ...timeAxis(t, begin), min: Math.max(begin, Math.min(...xs) - 1_800_000), max: Math.min(begin + DAY, Math.max(...xs) + 1_800_000), interval: 3 * 3_600_000 },
          yAxis: [{ type: 'value', min: spec.min, scale: true, ...ax.y }, ...(spec.side ? [{ type: 'value', min: 0, position: 'right', splitLine: { show: false }, axisLabel: { color: t.muted, fontSize: 11 } }] : [])],
          tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '' : Number(v).toFixed(1)) },
          series,
        };
      }} />
      <div className="pd-legend" aria-hidden="true">{spec.main.map(([n, , c]) => <span key={n}><i style={{ background: c }} />{n}</span>)}{spec.side && <span><i style={{ background: '#94a3b8' }} />{spec.side[0]}</span>}</div>
    </div>
  );
}


function ExportScatter({ rows, profile }) {
  const fit = useMemo(() => voltageVsExport(rows, nonnegative), [rows]);
  if (!fit) return <p className="pd-foot">Not enough production readings yet to relate voltage to output.</p>;
  const gWarn = profile.gridWarn || 245;
  const verdictText = fit.r2 < 0.1 ? 'Voltage barely follows output, so the level is set by the street, not by this plant.'
    : fit.k >= 3 ? `Voltage climbs about ${fit.k.toFixed(1)} V for every kW exported. That is steep, but it also includes the whole street's midday rise (every neighbour exporting at once), so it is an upper bound for this plant's own wiring. If it stays this steep, ask the installer to check the AC cable size and joints.`
    : `Voltage climbs about ${fit.k.toFixed(1)} V per kW exported, which is modest, so the plant's wiring looks fine.`;
  const base = fit.v0 >= gWarn - 5 ? ` It is already about ${Math.round(fit.v0)} V with almost no output, so the street or transformer is running high: that is a case for the electricity board.` : ` With almost no output it would be about ${Math.round(fit.v0)} V.`;
  return (
    <div className="pd-evidence">
      <p className="pd-foot">Grid voltage against output, every reading in the loaded days. {verdictText}{base} ({fit.n} readings, fit quality {Math.round(fit.r2 * 100)}%)</p>
      <Chart height={220} label="Voltage against output" deps={[fit, gWarn]} build={(t) => {
        const ax = axisTheme(t);
        const xs = fit.pts.map((p) => p[0]); const x1 = Math.max(...xs);
        return {
          grid: { left: 42, right: 14, top: 14, bottom: 34 },
          xAxis: { type: 'value', name: 'kW', nameLocation: 'middle', nameGap: 22, min: 0, ...ax.x },
          yAxis: { type: 'value', scale: true, name: 'V', ...ax.y },
          tooltip: { trigger: 'item', formatter: (p) => `${p.value[0].toFixed(2)} kW · ${p.value[1].toFixed(0)} V` },
          series: [
            { type: 'scatter', data: fit.pts, symbolSize: 4, itemStyle: { color: '#2563eb', opacity: 0.35 }, markLine: { silent: true, symbol: 'none', data: [{ yAxis: gWarn, label: { formatter: 'Warning', color: t.muted, fontSize: 10 }, lineStyle: { color: '#d97706', type: 'dashed' } }] } },
            { type: 'line', data: [[0, fit.v0], [x1, fit.v0 + fit.k * x1]], showSymbol: false, lineStyle: { color: '#dc2626', width: 2 }, itemStyle: { color: '#dc2626' }, z: 3 },
          ],
        };
      }} />
    </div>
  );
}

function EventTable({ events, classes }) {
  const list = (events || []).filter((e) => classes.includes(e.cls));
  if (!list.length) return null;
  return (
    <div className="pd-events">
      <b>Sudden drops, what they looked like</b>
      <ul>{list.slice(0, 8).map((e) => (
        <li key={e.ts}><span>{hhmm(e.ts)}</span><span>{f(e.before, 1)} to {f(e.after, 1)} kW</span><span>{EVENT_LABEL[e.cls]}{e.volt ? ` · ${Math.round(e.volt)} V` : ''}</span><span>{f(e.lost, 2)} kWh</span></li>
      ))}</ul>
    </div>
  );
}

function LossBar({ loss }) {
  if (!loss) return null;
  if (loss.shortfall <= 0.1) return <div className="pd-loss"><b>Output is at or above the sunlight model</b><p className="pd-foot">{f(loss.actual, 1)} kWh made against {f(loss.expected, 1)} kWh expected, so there is no shortfall to explain.</p></div>;
  const rows = [...loss.parts, { key: 'rest', label: loss.unexplained >= 0 ? 'Not explained (dust, shade, model error)' : 'Output above the model', kwh: Math.abs(loss.unexplained) }];
  const total = Math.max(0.01, rows.reduce((s, r) => s + r.kwh, 0));
  return (
    <div className="pd-loss">
      <b>{loss.shortfall >= 0 ? `Where ${f(loss.shortfall, 1)} kWh below the sunlight model went` : `${f(-loss.shortfall, 1)} kWh above the sunlight model`}</b>
      <div className="pd-loss-bar" aria-hidden="true">{rows.map((r) => <i key={r.key} data-k={r.key} style={{ width: `${(r.kwh / total) * 100}%` }} />)}</div>
      <ul>{rows.map((r) => <li key={r.key}><i data-k={r.key} />{r.label}<b>{f(r.kwh, 1)} kWh</b></li>)}</ul>
      <p className="pd-foot">Only losses with a clear signature are named, and dip losses are estimates (up to 20 minutes each). The rest cannot be split from output alone on this kind of inverter.</p>
    </div>
  );
}

const AREA_ICON = { Output: Activity, Grid: Zap, Shade: Compass, Panels: Sun, Inverter: Cpu, Dust: Droplets, Setup: SetupIcon };
const TONE_WORD = { issue: 'Problem', watch: 'Check', info: 'Note', good: 'Fine', unknown: 'No data' };
function IssuesCard({ insights, diagnosis, onOpenSettings, rows, date, profile, weather, device }) {
  const [sel, setSel] = useState(null);
  if (!insights || !diagnosis) return <Card title="Where to look" icon={Compass} span="2"><Skeleton h={140} /></Card>;
  const sun = profile.sun?.(date);
  const quality = sun && rows?.length ? dataQuality(rows, solarDateWindow(date).begin, sun.sunrise, sun.sunset) : null;
  const r = buildIssues({ diagnosis, insights, quality });
  const loss = lossBreakdown({ diagnosis, weather });
  const shown = sel ? r.areas.find((a) => a.area === sel) : null;
  return (
    <Card title="Where to look" icon={Compass} className="pd-issues" span="2"
      subtitle={r.open.length ? `${r.open.length} area${r.open.length === 1 ? '' : 's'} to look at, ${r.clear.length} checked and fine` : 'Nothing needs attention today'}
      help="Every finding is grouped by where the loss comes from: the grid, shade, the panels, the inverter, dust or the plant details. An area with no data is never shown as fine.">
      <ul className="pd-areas" role="tablist" aria-label="Root-cause areas">
        {r.areas.map((a) => {
          const Icon = AREA_ICON[a.area];
          return (
            <li key={a.area}>
              <button role="tab" aria-selected={sel === a.area} data-tone={a.tone} onClick={() => setSel(sel === a.area ? null : a.area)}>
                <span className="pd-area-ico"><Icon size={17} strokeWidth={1.7} aria-hidden="true" /></span>
                <b>{a.area}</b><small>{TONE_WORD[a.tone]}</small>
              </button>
            </li>
          );
        })}
      </ul>
      {!shown && r.open.length > 0 && (
        <ul className="pd-issue-list">
          {r.open.flatMap((a) => a.items.filter((x) => x.tone === 'issue' || x.tone === 'watch').slice(0, 2).map((x) => (
            <li key={x.id} data-tone={x.tone}><button onClick={() => setSel(a.area)}><small>{a.area}</small><span>{x.title}</span><ChevronRight size={15} aria-hidden="true" /></button></li>
          )))}
        </ul>
      )}
      {!shown && r.open.length === 0 && <p className="pd-foot"><CircleCheck size={14} aria-hidden="true" /> Checked and fine: {r.clear.map((a) => a.area).join(', ') || 'nothing yet'}.{r.unknown.length ? ` Not enough data to judge: ${r.unknown.map((a) => a.area).join(', ')}.` : ''}</p>}
      {shown && (
        <div className="pd-drill" data-tone={shown.tone}>
          <h3>{shown.area}</h3>
          {shown.tone === 'unknown' && <p>There is no reading that speaks to this yet, so it is not counted as fine.</p>}
          <EvidenceChart key={`${shown.area}-${date}`} area={shown.area} rows={rows || []} date={date} profile={profile} />
          {shown.area === 'Output' && <LossBar loss={loss} />}
          {shown.area === 'Grid' && <ExportScatter rows={rows || []} profile={profile} />}
          {shown.area === 'Grid' && <EventTable events={diagnosis.events} classes={['trim', 'trip', 'outage']} />}
          {shown.area === 'Shade' && <EventTable events={diagnosis.events} classes={['cloud', 'unknown']} />}
          {shown.items.map((x) => (<div key={x.id} data-tone={x.tone}><b>{x.title}</b><p>{x.body}</p>{x.learn && <details><summary>What this means and what to do</summary><p><b>Meaning.</b> {x.learn.what}</p>{x.learn.why && <p><b>Why.</b> {x.learn.why}</p>}{x.learn.action && <p><b>Do.</b> {x.learn.action}</p>}</details>}</div>))}
          {shown.good.length > 0 && <div className="pd-ruled"><b>Looks fine</b>{shown.good.map((x) => <p key={x.id}>{x.title}</p>)}</div>}
          {(shown.tone === 'issue' || shown.tone === 'watch') && <div className="pd-checks"><b>What to check</b><ul>{CHECKS[shown.area].map((c) => <li key={c}>{c}</li>)}</ul></div>}
          {shown.area === 'Setup' && <button onClick={onOpenSettings}>Open plant settings</button>}
        </div>
      )}
    </Card>
  );
}
/* ----------------------------------------------------------- power chart */
function PowerCard({ data, date, profile = {} }) {
  const [show, setShow] = useState({ ac: true, dc: true, exp: true, yest: false });
  const { begin } = useMemo(() => solarDateWindow(date), [date]);
  const rows = data.rows || [];
  const ser = useMemo(() => {
    const pick = (k, from, to, shift = 0) => rows.filter((r) => r.timestamp >= from && r.timestamp < to && r[k] != null).map((r) => [r.timestamp + shift, Math.max(0, r[k])]);
    const w = data.weather;
    return {
      ac: pick('generationPower', begin, begin + DAY), dc: pick('pvPower', begin, begin + DAY),
      yest: pick('generationPower', begin - DAY, begin, DAY),
      exp: (w?.expectedSeries?.length ? w.expectedSeries : w?.hourly || []).filter((r) => r.expectedKw != null && (r.isoTime || r.isoHour))
        .map((r) => [isoMs(r.isoTime || r.isoHour) - (r.resolution === '15m' ? 450_000 : 1_800_000), r.expectedKw]).filter((p) => p[0] >= begin && p[0] < begin + DAY),
    };
  }, [rows, data.weather, begin]);
  const lastOf = (k) => (ser[k].length ? ser[k].at(-1)[1] : null);
  const toggles = [['ac', 'AC output', 'var(--solar-accent)'], ['dc', 'Solar input', TEAL], ['exp', date === todayStr() ? 'Expected (dotted = forecast)' : 'Expected from sunlight', 'var(--solar-muted)'], ['yest', 'Day before', VIOLET]].filter(([k]) => ser[k].length);
  const model = data.model;
  const caption = useMemo(() => {
    if (!ser.ac.length || !ser.exp.length) return null;
    let above = 0; let compared = 0; let firstGap = null;
    for (const [ts, v] of ser.ac) {
      const e = ser.exp.reduce((b, p) => (Math.abs(p[0] - ts) < Math.abs(b[0] - ts) ? p : b), ser.exp[0]);
      if (Math.abs(e[0] - ts) > 1_200_000 || e[1] < 0.2) continue;
      compared++;
      if (v >= e[1] * 0.95) above++;
      else if (firstGap == null && v < e[1] * 0.75) firstGap = ts;
    }
    if (!compared) return null;
    const share = Math.round((above / compared) * 100);
    return `Output matched or beat the sunlight model for ${share}% of the day${firstGap ? `; the first clear shortfall is at ${hhmm(firstGap)}` : ''}. Drag the bar below the chart or scroll to zoom into any hour.`;
  }, [ser]);
  return (
    <Card title="Power through the day" icon={Zap} span="2" subtitle={caption || 'Drag the bar below the chart, or scroll and pinch, to zoom.'}
      help="AC output is what the inverter delivers. Solar input is what the panels send to the inverter; the gap between them is conversion loss. Expected is what the sunlight at your location should produce. Day before overlays yesterday so you can spot a changed shape, such as a new dip at the same hour."
      aside={<div className="pd-legend">{toggles.map(([k, t, c]) => <button key={k} aria-pressed={show[k]} onClick={() => setShow((s) => ({ ...s, [k]: !s[k] }))}><i style={{ background: c }} />{t}{date === todayStr() && lastOf(k) != null && k !== 'yest' && k !== 'exp' ? <em>{f(lastOf(k), 2)} kW</em> : null}</button>)}</div>}>
      {!data.ready ? <Skeleton h={330} /> : !ser.ac.length ? (data.failed?.includes('history') ? <Retry what="power readings" onRetry={data.reload} /> : <Empty>No generation recorded for this day.</Empty>) : (
        <Chart height={340} label="Power curve" deps={[ser, show, begin, model, date]} build={(t) => {
          const ax = axisTheme(t);
          const lines = [];
          if (show.exp && ser.exp.length) {
            // Open-Meteo returns the whole day. Up to now it is the satellite-measured sunlight; after now it is only a forecast.
            const cut = date === todayStr() ? Date.now() : Infinity;
            const past = ser.exp.filter((p) => p[0] <= cut);
            const future = cut === Infinity ? [] : ser.exp.filter((p) => p[0] >= (past.at(-1)?.[0] ?? cut));
            lines.push({ name: 'Expected', type: 'line', data: past, showSymbol: false, smooth: 0.25, lineStyle: { width: 1.6, color: t.muted, type: 'dashed' }, z: 1 });
            if (future.length > 1) lines.push({ name: 'Forecast', type: 'line', data: future, showSymbol: false, smooth: 0.25, lineStyle: { width: 1.2, color: t.muted, type: 'dotted', opacity: 0.45 }, z: 1 });
          }
          if (show.yest && ser.yest.length) lines.push({ name: 'Day before', type: 'line', data: ser.yest, showSymbol: false, smooth: 0.25, lineStyle: { width: 1.4, color: VIOLET, type: 'dashed' }, z: 1 });
          if (show.dc && ser.dc.length) lines.push({ name: 'Solar input', type: 'line', data: ser.dc, showSymbol: false, smooth: 0.25, lineStyle: { width: 1.5, color: TEAL }, z: 2 });
          if (show.ac) {
            const marks = [];
            if (model?.peakAC) marks.push({ name: 'Peak', coord: [model.peakAC.row.timestamp, model.peakAC.value], label: { formatter: `Peak ${model.peakAC.value.toFixed(2)} kW`, color: t.ink, fontSize: 11, position: 'top' } });
            if (model?.largestDrop) marks.push({ name: 'Drop', coord: [model.largestDrop.row.timestamp, acAt(ser.ac, model.largestDrop.row.timestamp)], itemStyle: { color: '#ef4444' }, label: { formatter: `Drop −${model.largestDrop.acDrop.toFixed(2)} kW`, color: '#ef4444', fontSize: 11, position: 'bottom' } });
            lines.push({
              name: 'AC output', type: 'line', data: ser.ac, showSymbol: false, smooth: 0.25, lineStyle: { width: 2.4, color: t.accent }, areaStyle: area(t.accent), z: 3,
              markPoint: { symbolSize: 9, symbol: 'circle', itemStyle: { color: t.accent, borderColor: t.paper, borderWidth: 2 }, data: marks },
            });
          }
          return {
            grid: { left: 38, right: 10, top: 22, bottom: 40 },
            tooltip: { trigger: 'axis', formatter: (ps) => `<b>${hhmm(ps[0].value[0])}</b><br/>${ps.map((p) => `${p.marker} ${p.seriesName} <b>${p.value[1].toFixed(2)} kW</b>`).join('<br/>')}` },
            xAxis: timeAxis(t, begin),
            yAxis: { type: 'value', min: 0, name: 'kW', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
            dataZoom: zoom(t),
            series: lines,
          };
        }} />
      )}
      {model && (
        <More label="Peak, drops, voltage, temperature" defaultOpen={false}><div className="pd-findings">
          {model.peakAC && <div><span><TrendingUp size={13} aria-hidden="true" />Peak output</span><b>{f(model.peakAC.value, 2)} kW</b><small>at {hhmm(model.peakAC.row.timestamp)}</small></div>}
          {model.largestDrop && <div data-tone="watch"><span><TriangleAlert size={13} aria-hidden="true" />Largest sudden drop</span><b>{f(model.largestDrop.acDrop, 2)} kW</b><small>at {hhmm(model.largestDrop.row.timestamp)}{model.largestDrop.dcDrop == null ? ' · no panel reading to tell the cause' : model.largestDrop.dcDrop < 0.15 ? ' · panels held, so the grid side dipped' : ' · panel input fell too, which fits a passing cloud'}</small></div>}
          {model.grid && <div data-tone={model.grid.peak.value >= (profile.gridWarn || 245) ? 'watch' : undefined}><span><Zap size={13} aria-hidden="true" />Grid voltage peak</span><b>{f(model.grid.peak.value, 0)} V</b><small>{model.grid.count} readings at or above 245 V{model.grid.peak.value >= 245 ? ' · near the inverter limit' : ''}</small></div>}
          {model.peakTemperature && <div data-tone={model.peakTemperature.value >= 70 ? 'watch' : undefined}><span><Thermometer size={13} aria-hidden="true" />Inverter peak temp</span><b>{f(model.peakTemperature.value, 0)} °C</b><small>at {hhmm(model.peakTemperature.row.timestamp)}</small></div>}
        </div></More>
      )}
    </Card>
  );
}
const acAt = (pts, ts) => (pts.reduce((b, p) => (Math.abs(p[0] - ts) < Math.abs(b[0] - ts) ? p : b), pts[0]) || [0, 0])[1];

/* --------------------------------------------------------- vs day before */
function PacingCard({ data }) {
  const m = data.match;
  const p = data.pacing;
  if (!data.ready) return <Card title="Same hours, vs the day before" icon={ArrowLeftRight}><Skeleton h={170} /></Card>;
  if (!m) return null;
  const max = Math.max(m.todayKwh, m.yesterdayKwh, 0.001);
  return (
    <Card title="Same hours, vs the day before" icon={ArrowLeftRight} subtitle="Fair comparison: identical clock hours, weather removed" help="Bars show the energy made in the same hours on both days. The tick on each bar is what the sunlight alone should give for those hours. If this day is shorter than the day before but its tick is also shorter, it was just a duller day.">
      <div className="pd-pace">
        {[['This day', m.todayKwh, p?.todayExpected], ['Day before', m.yesterdayKwh, p?.yesterdayExpected]].map(([l, v, e], i) => (
          <div key={l}>
            <span>{l}</span>
            <div className="pd-track"><i style={{ width: `${v / max * 100}%` }} data-alt={i === 1} />{e != null && <b style={{ left: `${Math.min(100, e / max * 100)}%` }} title={`Sky alone: ${f(e, 1)} kWh`} />}</div>
            <strong>{f(v, 2)} kWh</strong>
          </div>
        ))}
      </div>
      <p className="pd-foot">{hhmm(m.first)} to {hhmm(m.last)}, {m.intervals} matched intervals.{p ? ' Tick marks show what the sky alone should give.' : ''}</p>
    </Card>
  );
}

/* ----------------------------------------------------------- day parts */
function PartsCard({ weather, loading, isToday = true }) {
  if (loading) return <Card title="Morning, midday, afternoon" icon={SunMedium}><Skeleton h={170} /></Card>;
  const list = (weather?.timeOfDay || []).filter((p) => p.vsExpectedPct != null && p.samples >= 12);
  if (list.length < 2) return null;
  return (
    <Card title="Morning, midday, afternoon" icon={SunMedium} subtitle="Real output against the sunlight model" help="Each bar is real power divided by modelled power for that part of the day. 100% (the tick) means the plant matches the model. A bar far above 100% in the morning suggests the panels face more east than configured; far above in the afternoon suggests more west; a bar far below 100% usually means shade at those hours.">
      <div className="pd-parts">
        {list.map((p) => (
          <div key={p.key} data-live={partStatus(p, isToday) === 'live'} data-low={partStatus(p, isToday) === 'done' && p.vsExpectedPct < 85}>
            <div><span>{p.label}</span><small>{partStatus(p, isToday) === 'live' ? `${p.window} · so far` : p.window}</small></div>
            <div className="pd-track"><i style={{ width: `${Math.min(p.vsExpectedPct, 140) / 1.4}%` }} /><b style={{ left: `${100 / 1.4}%` }} /></div>
            <strong>{Math.round(p.vsExpectedPct)}%</strong>
            <small>{f(p.actualAvgKw, 2)} / {f(p.expectedAvgKw, 2)} kW</small>
          </div>
        ))}
      </div>
      <p className="pd-foot">Actual against expected, the tick is 100%.{list.some((p) => partStatus(p, isToday) === 'live') ? ' A part marked "so far" is still in progress: it is only judged once it ends, so it is never flagged yet.' : ''} A repeating shortfall at one time of day points to shade or array direction.</p>
    </Card>
  );
}

/* --------------------------------------------------------------- energy */
function EnergyCard({ account, device, date, dayKwh = null }) {
  const [dim, setDim] = useState('day');
  const [res, setRes] = useState(null);
  const [y, m, d] = date.split('-').map(Number);
  const key = `${account.id}|${dim}|${date}`;
  useEffect(() => {
    let alive = true;
    getDeviceReport(account.id, device.deviceSN, dim, { year: y, month: m, day: d })
      .then((r) => alive && setRes({ key, r })).catch(() => alive && setRes({ key, r: null }));
    return () => { alive = false; };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  const r = res?.key === key ? res.r : undefined;
  const raw = r?.data?.find((s) => s.variable === 'generation')?.values;
  const [cy, cm, cd, ch] = toSolarDatetimeInput(new Date()).split(/[-T:]/).map(Number);
  const slots = !Array.isArray(raw) ? 0 : dim === 'day' && cy === r.year && cm === r.month && cd === r.day ? ch + 1 : dim === 'month' && cy === r.year && cm === r.month ? cd : dim === 'year' && cy === r.year ? cm : raw.length;
  const values = Array.isArray(raw) ? raw.slice(0, slots).map(nonnegative) : [];
  const total = values.reduce((s, v) => s + (v ?? 0), 0);
  const mon = (i) => new Intl.DateTimeFormat('en-IN', { month: 'short', timeZone: 'UTC' }).format(Date.UTC(2020, i, 1));
  const labels = values.map((_, i) => (dim === 'day' ? `${String(i).padStart(2, '0')}` : dim === 'month' ? `${i + 1}` : mon(i)));
  const best = values.reduce((b, v, i) => (v != null && (b == null || v > values[b]) ? i : b), null);
  const nonzero = values.filter((v) => v != null && v > 0);
  const avg = nonzero.length > 2 ? nonzero.reduce((a, b2) => a + b2, 0) / nonzero.length : null;
  return (
    <Card title="Energy generated" icon={CalendarClock} subtitle="From the inverter's own energy report" help="Bars are the energy the inverter reports for each hour, day or month. The brightest bar is the best period and the dashed line is the average of the non-zero periods. Use Daily to see the month and Monthly to see the year." aside={<Segmented label="Energy range" value={dim} onChange={setDim} options={[['day', 'Hourly'], ['month', 'Daily'], ['year', 'Monthly']]} />}>
      {r === undefined ? <Skeleton h={220} /> : !values.some((v) => v != null) ? <Empty>No report data for this period yet.</Empty> : (
        <>
          <p className="pd-kpi"><b>{f(dim === 'day' && dayKwh != null ? dayKwh : total, 1)}</b> kWh{best != null && <small> · best {dim === 'day' ? `${labels[best]}:00` : labels[best]} with {f(values[best], 1)} kWh</small>}{dim === 'day' && dayKwh != null && Math.abs(dayKwh - total) >= 0.3 && <small title="The hourly bars are rounded and run a little low; the day total comes from the inverter's daily counter."> · bars add to {f(total, 1)}</small>}</p>
          <Chart height={220} label="Energy bars" deps={[values, dim]} build={(t) => {
            const ax = axisTheme(t);
            return {
              grid: { left: 34, right: 6, top: 14, bottom: values.length > 14 ? 40 : 22 },
              tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? 'No data' : `${f(v, 2)} kWh`) },
              xAxis: { type: 'category', data: labels, ...ax.x },
              yAxis: { type: 'value', ...ax.y },
              dataZoom: values.length > 14 ? zoom(t) : undefined,
              series: [{ name: 'Energy', type: 'bar', data: values.map((v, i) => ({ value: v, itemStyle: { color: i === best ? t.accent : `${t.accent}99`, borderRadius: [5, 5, 0, 0] } })), barMaxWidth: 26,
                markLine: avg ? { symbol: 'none', silent: true, label: { formatter: `avg ${avg.toFixed(1)}`, color: t.muted, fontSize: 10 }, lineStyle: { color: t.muted, type: 'dashed' }, data: [{ yAxis: avg }] } : undefined }],
            };
          }} />
        </>
      )}
    </Card>
  );
}

/* ----------------------------------------------------------- electrical */
function Meter({ label, value, unit, min, max, warnAbove, digits = 1 }) {
  if (value == null) return null;
  const pct = Math.max(0, Math.min(100, ((value - min) / (max - min)) * 100));
  return (
    <div className="pd-meter" data-warn={warnAbove != null && value >= warnAbove}>
      <div><span>{label}</span><strong>{f(value, digits)}<small>{unit}</small></strong></div>
      <div className="pd-track thin"><i style={{ width: `${pct}%` }} /></div>
    </div>
  );
}
function ElectricalCard({ data, date, device, account, diagnosis, profile = {} }) {
  const isToday = date === todayStr();
  const [tab, setTab] = useState('pv');
  const { begin } = solarDateWindow(date);
  const dayRows = useMemo(() => (data.rows || []).filter((r) => r.timestamp >= begin && r.timestamp < begin + DAY), [data.rows, begin]);
  const latest = useMemo(() => dayRows.findLast((r) => nonnegative(r.generationPower) > 0.02) || dayRows.at(-1), [dayRows]);
  const strings = [1, 2, 3, 4].filter((n) => dayRows.some((r) => nonnegative(r[`pv${n}Volt`]) > 0));
  const hasGrid = dayRows.some((r) => nonnegative(r.RVolt) > 0);
  const hasTemp = dayRows.some((r) => nonnegative(r.invTemperation) > 0);
  const tabs = [strings.length && ['pv', 'Solar strings'], hasGrid && ['grid', 'Grid'], hasTemp && ['temp', 'Temperature']].filter(Boolean);
  const active = tabs.find(([k]) => k === tab) ? tab : tabs[0]?.[0];
  if (!data.ready) return <Card title="Electrical health" icon={Gauge} span="2"><Skeleton h={260} /></Card>;
  if (!tabs.length) return null;
  const has = (k) => dayRows.some((r) => nonnegative(r[k]) > 0);
  const series = {
    pv: strings.flatMap((n) => [[`String ${n} voltage`, `pv${n}Volt`, 'V'], [`String ${n} current`, `pv${n}Current`, 'A']]),
    grid: [['Voltage', 'RVolt', 'V'], ['Frequency', 'RFreq', 'Hz'], ['Current', 'RCurrent', 'A']].filter(([, k]) => has(k)),
    temp: [['Inverter', 'invTemperation', '°C'], ['Booster', 'boostTemperation', '°C']].filter(([, k]) => has(k)),
  }[active];
  const palette = ['#fbbf24', TEAL, VIOLET, '#f472b6', '#60a5fa', '#a3e635'];
  return (
    <Card title="Electrical health" icon={Gauge} span="2" subtitle="What the panels, inverter, grid and shadows are doing, in plain words" help="Meters show the most recent reading against a normal range. Strings are your panel groups: similar voltage and current across strings is healthy, one far lower points to shade or a fault. Grid voltage above 245 V can make the inverter curtail power; temperatures above 70 °C reduce output." >
      <More label="Show readings and history" defaultOpen={false}><div className="pd-tools"><Segmented label="Electrical group" value={active} onChange={setTab} options={tabs} /></div>
      <h3 className="pd-sub3 pd-meters-title">{isToday ? 'Latest readings' : 'Readings at the end of this day'} <small>bar shows where the value sits in its normal range</small></h3>
      <div className="pd-meters">
        {active === 'pv' && strings.map((n) => (
          <div key={n} className="pd-group"><h3>String {n}</h3>
            <Meter label="Voltage" value={nonnegative(latest?.[`pv${n}Volt`])} unit=" V" min={0} max={600} digits={0} />
            <Meter label="Current" value={nonnegative(latest?.[`pv${n}Current`])} unit=" A" min={0} max={15} />
            <Meter label="Power" value={nonnegative(latest?.[`pv${n}Power`])} unit=" kW" min={0} max={3} digits={2} />
          </div>
        ))}
        {active === 'grid' && (
          <div className="pd-group"><h3>AC terminal</h3>
            <Meter label="Voltage" value={nonnegative(latest?.RVolt)} unit=" V" min={200} max={260} warnAbove={profile.gridWarn || 245} digits={0} />
            <Meter label="Frequency" value={nonnegative(latest?.RFreq)} unit=" Hz" min={48} max={52} digits={2} />
            <Meter label="Current" value={nonnegative(latest?.RCurrent)} unit=" A" min={0} max={30} />
          </div>
        )}
        {active === 'temp' && (
          <div className="pd-group"><h3>Thermal</h3>
            <Meter label="Inverter" value={nonnegative(latest?.invTemperation)} unit=" °C" min={20} max={90} warnAbove={70} digits={0} />
            <Meter label="Booster" value={nonnegative(latest?.boostTemperation)} unit=" °C" min={20} max={90} warnAbove={70} digits={0} />
          </div>
        )}
      </div>
      <Chart height={270} label="Electrical history" deps={[dayRows, active, begin]} build={(t) => {
        const ax = axisTheme(t);
        const units = [...new Set(series.map((s) => s[2]))];
        return {
          color: palette,
          grid: { left: 40, right: units.length > 1 ? 40 : 8, top: 18, bottom: 40 },
          dataZoom: zoom(t),
          tooltip: { trigger: 'axis', formatter: (ps) => `<b>${hhmm(ps[0].value[0])}</b><br/>${ps.map((p) => `${p.marker} ${p.seriesName} <b>${f(p.value[1], 2)}</b>`).join('<br/>')}` },
          xAxis: timeAxis(t, begin),
          yAxis: units.map((u, i) => ({ type: 'value', scale: true, ...ax.y, position: i ? 'right' : 'left', splitLine: i ? { show: false } : ax.y.splitLine, name: u, nameTextStyle: { color: t.muted, fontSize: 11 } })),
          series: series.map(([name, key, unit]) => ({
            name, type: 'line', yAxisIndex: units.indexOf(unit), showSymbol: false, smooth: 0.2, lineStyle: { width: 1.8 },
            data: dayRows.filter((r) => nonnegative(r[key]) > 0).map((r) => [r.timestamp, r[key]]),
          })),
        };
      }} />
      <div className="pd-legend static">{series.map(([name, key, unit], i) => { const last = nonnegative(latest?.[key]); return <span key={name}><i style={{ background: palette[i % palette.length] }} />{name}{last != null && <em>{f(last, unit === 'Hz' ? 2 : 1)} {unit}</em>}</span>; })}</div></More>
    </Card>
  );
}

/* -------------------------------------------------------------- weather */
function WeatherCard({ weather, failed, onRetry, isToday = true }) {
  if (weather === undefined) return <Card title="Sunlight and sky" icon={CloudSun}><Skeleton h={200} /></Card>;
  if (!weather?.available) return <Card title="Sunlight and sky" icon={CloudSun}>{failed ? <Retry what="sunlight data" onRetry={onRetry} /> : <Empty>Weather model unavailable. Set the plant location in Settings.</Empty>}</Card>;
  const hours = (weather.hourly || []).filter((h) => h.irradianceWm2 != null);
  const items = [
    ['Peak sunlight', weather.peakWm2, 'W/m²', 0], ['Daytime sun energy', weather.daytimeIrradiationKwhM2, 'kWh/m²', 1],
    ['Cloud cover', weather.meanCloudPct, '%', 0], ['Air temperature', weather.meanTempC, '°C', 1],
    [isToday ? 'Expected so far' : 'Expected', weather.expectedAcKwh, 'kWh', 1], [isToday ? 'Actual so far' : 'Actual', weather.actualAcKwh, 'kWh', 1],
  ].filter((x) => x[1] != null);
  return (
    <Card title="Sunlight and sky" icon={CloudSun} subtitle="Satellite-measured sunlight at your location" help="Sunlight is measured in watts per square metre (W/m²); full midday sun is about 1000. The amber bars are sunlight on your panels hour by hour, the dashed line is cloud cover. Expected energy is derived from this, so a cloudy day lowers expected and actual together." aside={<span className="pd-note">{weather.tiltedPlane ? weather.siteProfile?.facingLabel || 'Tilted plane' : 'Horizontal sunlight'}</span>}>
      <dl className="pd-stats compact" style={{ '--c': 3 }}>{items.map(([l, v, u, d]) => <div key={l}><dt>{l}</dt><dd>{f(v, d)}<small>{u}</small></dd></div>)}</dl>
      <More label="Show hourly sunlight">
      {hours.length > 2 && (
        <Chart height={170} label="Sunlight by hour" deps={[hours]} build={(t) => {
          const ax = axisTheme(t);
          return {
            grid: { left: 34, right: 34, top: 8, bottom: 22 },
            tooltip: { trigger: 'axis' },
            xAxis: { type: 'category', data: hours.map((h) => String(h.hour).padStart(2, '0')), ...ax.x },
            yAxis: [{ type: 'value', ...ax.y }, { type: 'value', max: 100, ...ax.y, splitLine: { show: false } }],
            series: [
              { name: 'Sunlight (W/m²)', type: 'bar', data: hours.map((h) => h.irradianceWm2), itemStyle: { color: `${t.accent}aa`, borderRadius: [4, 4, 0, 0] }, barMaxWidth: 18 },
              { name: 'Cloud %', type: 'line', yAxisIndex: 1, data: hours.map((h) => h.cloudPct), showSymbol: false, smooth: true, lineStyle: { width: 1.5, color: VIOLET, type: 'dashed' } },
            ],
          };
        }} />
      )}
      <div className="pd-legend static"><span><i style={{ background: 'var(--solar-accent)' }} />Sunlight on panels (W/m²)</span><span><i style={{ background: VIOLET }} />Cloud cover (%)</span></div>
      <p className="pd-foot">{weather.prBasisNote || 'Expected output comes from measured sunlight at your plant.'}</p></More>
    </Card>
  );
}

/* -------------------------------------------------------------- soiling */
function SoilingCard({ account, data }) {
  const [note, setNote] = useState('');
  const [when, setWhen] = useState(todayStr());
  const [washTime, setWashTime] = useState('evening');
  const [adding, setAdding] = useState(false);
  const [saveErr, setSaveErr] = useState('');
  const [saving, setSaving] = useState(false);
  if (!data.ready || !data.extraReady) return <Card title="Panel health and soiling" icon={Droplets} span="2"><Skeleton h={260} /></Card>;
  const s = data.cleaning;
  const series = (data.series || []).filter((r) => !r.partial);
  if (data.failed?.includes('cleaning') && !series.length) return <Card title="Panel health and soiling" icon={Droplets} span="2"><Retry what="daily history" onRetry={data.reload} /></Card>;
  const baseVals = series.map((r) => r.expectedPrPct).filter((v) => v != null).sort((a, b) => a - b);
  const base = baseVals.length ? baseVals[Math.floor((baseVals.length - 1) / 2)] : null;
  const low = series.filter((r) => r.kwh != null && r.expectedKwh && r.kwh / r.expectedKwh < 0.8).slice(-5).reverse();
  const m = data.soil?.model; const pw = data.soil?.peerWash;
  const ow = data.soil?.ownWash;
  const tr = data.soil?.trend;
  const trendText = tr?.significant ? ` Output has been sliding about ${f(-tr.perDay, 1)} points a day over ${tr.days} clear days, so at this rate it would be roughly 5 points down about ${tr.daysTo5} days after the last clear day, so washing soon would help.` : '';
  const owDone = ow && !ow.pending && ow.afterDays >= MIN_AFTER_DAYS;
  const washedEv = m?.verdict === 'washed' ? (owDone
    ? (ow.clear && ow.jumpPct >= 3
      ? { tone: 'good', chip: 'Wash worked', text: `Since the wash on ${m.washDate}, output is ${Math.round(ow.jumpPct)}% above where it stood against ${ow.peer}, whose usual swing is only ±${ow.noisePct.toFixed(1)}%. That gain is consistent with the dust that came off.` }
      : { tone: 'info', chip: 'No gain measured', text: `Since the wash on ${m.washDate}, output against ${ow.peer} is ${ow.jumpPct >= 0 ? '+' : ''}${Math.round(ow.jumpPct)}% (its usual swing is ±${ow.noisePct.toFixed(1)}%), over ${ow.afterDays} full day${ow.afterDays > 1 ? 's' : ''}. Washing changed nothing we can measure so far, so the earlier low reading was probably not dust. It likely came from the sunlight model, the roof direction setting or shade. A few more clear days will confirm.` })
    : { tone: 'info', chip: 'Washed, measuring', text: `Washed on ${m.washDate}. We need ${MIN_AFTER_DAYS} full days after the wash to measure its effect against a nearby plant${ow && !ow.pending ? ` (${ow.afterDays} so far)` : ''}, because one day is as much weather as dust. Check back in a couple of days.` }) : null;
  const ev = washedEv ? washedEv
    : pw?.clear && pw.jumpPct >= 3 ? { tone: 'issue', chip: 'Dust likely', text: `${pw.plant} gained about ${Math.round(pw.jumpPct)}% against your plant after its wash on ${pw.date}. Dust may be building at a similar rate here, so yours are probably losing a similar share.` }
    : m?.verdict === 'likely' ? { tone: 'issue', chip: 'Dust likely', text: `Recent performance is ${Math.round(m.gap)} points below your best days since the last wash, well outside the usual swing of about ±${Math.round(m.noise)}.` }
    : m?.verdict === 'possible' ? { tone: 'watch', chip: 'Possible dust', text: `Performance is ${Math.round(m.gap)} points under your best days. That is above the normal swing of ±${Math.round(m.noise)} but the sunlight model alone cannot confirm dust.${trendText}` }
    : m?.verdict === 'none' ? { tone: 'good', chip: 'No sign yet', text: `Recent performance is within the plant's normal swing of about ±${Math.round(m.noise)}. This is not proof the glass is clean, since the sunlight model is only a rough baseline.${trendText}` }
    : { tone: 'info', chip: 'Too early', text: 'Not enough clear days yet to judge dust. Dust shows as a slow slide over weeks.' };
  const tone = ev.tone;
  const logs = data.logs || [];
  const stats = s ? [
    ['Recent performance ratio', s.recentAvg, '%', Gauge],
    ['Last washed', s.lastWashDate || 'not logged', '', Droplets], ['Days since wash', s.daysSinceWash, 'd', Clock],
    ['Wash gain', owDone && ow.clear ? ow.jumpPct : null, '%', Sparkles],
    ['Trend', tr ? Math.round(tr.perDay * 10) / 10 : null, tr ? ' pts/day' : '', Gauge],
  ].filter((x) => x[1] != null) : [];
  const canEdit = account.canEdit !== false;
  const submit = (e) => { e.preventDefault(); if (saving) return; setSaving(true); setSaveErr(''); addCleaningLog({ accountId: account.id, cleanedDate: when, note, washTime }).then(() => { setNote(''); setAdding(false); data.reload(); }).catch((err) => setSaveErr(err?.message || 'Could not save the wash.')).finally(() => setSaving(false)); };
  const marks = (t) => ({ symbol: 'none', silent: true, data: washLines(logs, t, (d) => d.slice(5)), label: { color: '#38bdf8', fontSize: 10 } });
  return (
    <Card title="Panel health and soiling" icon={Droplets} span="2" subtitle="Is dust costing you energy, and when to wash"
      help="Performance ratio (PR) is energy made divided by energy the sunlight should give. It drifts down as dust builds and jumps back after rain or a wash. Blue lines on the charts mark washes you logged, so you can see how much each one helped. Log every wash for the best advice."
      aside={<span className="pd-chip" data-tone={tone}>{ev.chip}</span>}>
      <p className="pd-lead">{ev.text}</p>
      {stats.length > 0 && <dl className="pd-stats compact" style={{ '--c': 4 }}>{stats.map(([l, v, u, Icon]) => <div key={l}><dt><Icon size={13} strokeWidth={1.7} aria-hidden="true" />{l}</dt><dd>{typeof v === 'number' ? f(v, Number.isInteger(v) || v > 20 ? 0 : 1) : v}<small>{u}</small></dd></div>)}</dl>}
      <More label="Show charts" defaultOpen={false}>
      <div className="pd-two">
        <div>
          <h3 className="pd-sub3">Daily performance ratio <small>dashed line is the plant's healthy baseline</small></h3>
          {series.some((r) => r.weatherPrPct != null) ? (
            <Chart height={230} label="Performance ratio by day" deps={[series, logs]} build={(t) => {
              const ax = axisTheme(t);
              const pts = series.filter((r) => r.weatherPrPct != null);
              return {
                grid: { left: 34, right: 10, top: 14, bottom: 40 },
                tooltip: { trigger: 'axis', valueFormatter: (v) => `${f(v, 1)}%` },
                xAxis: { type: 'category', data: pts.map((r) => r.date.slice(5)), ...ax.x },
                yAxis: { type: 'value', min: (v) => Math.floor(v.min - 5), ...ax.y },
                dataZoom: zoom(t),
                series: [{
                  name: 'PR', type: 'line', data: pts.map((r) => r.weatherPrPct), smooth: 0.2, symbolSize: 5, lineStyle: { width: 2.2, color: t.accent }, itemStyle: { color: t.accent }, areaStyle: area(t.accent),
                  markLine: { symbol: 'none', silent: true, label: { color: t.muted, fontSize: 10 }, data: [
                    ...(base ? [{ yAxis: base, label: { formatter: 'baseline', color: t.muted, fontSize: 10 }, lineStyle: { color: t.muted, type: 'dashed' } }] : []),
                    ...washLines(logs, t, (d) => d.slice(5)),
                  ] },
                }],
              };
            }} />
          ) : (data.failed?.includes('cleaning') ? <Retry what="daily history" onRetry={data.reload} /> : <Empty>Not enough clear days to compute PR yet.</Empty>)}
        </div>
        <div>
          <h3 className="pd-sub3">Daily energy vs sunlight-expected <small>bars: real, dashed: expected</small></h3>
          {series.some((r) => r.kwh != null) ? (
            <Chart height={230} label="Daily energy" deps={[series, logs]} build={(t) => {
              const ax = axisTheme(t);
              return {
                grid: { left: 34, right: 10, top: 14, bottom: 40 },
                tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '—' : `${f(v, 1)} kWh`) },
                xAxis: { type: 'category', data: series.map((r) => r.date.slice(5)), ...ax.x },
                yAxis: { type: 'value', ...ax.y },
                dataZoom: zoom(t),
                series: [
                  { name: 'Actual', type: 'bar', data: series.map((r) => r.kwh), itemStyle: { color: t.accent, borderRadius: [3, 3, 0, 0] }, barMaxWidth: 12, markLine: marks(t) },
                  { name: 'Expected', type: 'line', data: series.map((r) => r.expectedKwh), showSymbol: false, lineStyle: { width: 1.6, color: t.muted, type: 'dashed' } },
                ],
              };
            }} />
          ) : (data.failed?.includes('cleaning') ? <Retry what="daily history" onRetry={data.reload} /> : <Empty>No daily data yet.</Empty>)}
        </div>
      </div>
      <div className="pd-legend static"><span><i style={{ background: 'var(--solar-accent)' }} />Real</span><span><i style={{ background: 'var(--solar-muted)' }} />Expected / baseline</span><span><i style={{ background: '#38bdf8' }} />Panel wash</span></div>
      {low.length > 0 && (
        <div className="pd-low"><h3 className="pd-sub3">Low-output days <small>below 80% of what the sky allowed</small></h3>
          <ul>{low.map((r) => <li key={r.date}><span>{r.date}</span><b>{f(r.kwh, 1)} of {f(r.expectedKwh, 1)} kWh</b><small>{Math.round(r.kwh / r.expectedKwh * 100)}% · cloud {r.cloudPct ?? '–'}%{r.faults?.length ? ' · inverter fault that day' : ''}{r.anomalyNote ? ` · ${r.anomalyNote}` : ''}</small></li>)}</ul>
        </div>
      )}
      </More>
      <div className="pd-wash">
        <div className="pd-wash-head">
          <h3 className="pd-sub3">Wash history</h3>
          {canEdit && !adding && <button className="pd-primary" onClick={() => setAdding(true)}><Droplets size={15} aria-hidden="true" /> I washed my panels</button>}
        </div>
        {logs.length === 0 && !adding && <p className="pd-foot">No washes logged yet. Log one and the app will measure how much it recovered.</p>}
        {logs.slice(0, 6).map((l) => (
          <p key={l.id}><Droplets size={13} aria-hidden="true" /><span>{(l.cleanedDate || l.cleaned_date || '').slice(0, 10)}</span>{l.washTime === 'morning' && <small>daytime wash</small>}{l.note && <small>{l.note}</small>}{canEdit && <button onClick={() => { if (window.confirm('Remove this wash from the log? The wash-effect measurement will change.')) deleteCleaningLog(l.id).then(data.reload).catch((err) => setSaveErr(err?.message || 'Could not remove the wash.')); }}>Remove</button>}</p>
        ))}
        {canEdit && adding && (
          <form onSubmit={submit}>
            {saveErr && <p className="pd-foot" role="alert">{saveErr}</p>}
            <input type="date" value={when} max={todayStr()} onChange={(e) => setWhen(e.target.value)} aria-label="Wash date" />
            <select value={washTime} onChange={(e) => setWashTime(e.target.value)} aria-label="When on that day">
              <option value="evening">After sunset (clean from next day)</option>
              <option value="morning">Morning / daytime (clean from this day)</option>
            </select>
            <input type="text" value={note} placeholder="Note, e.g. water wash only" onChange={(e) => setNote(e.target.value)} aria-label="Wash note" />
            <button type="submit" className="pd-primary">Save wash</button>
            <button type="button" className="pd-ghost" onClick={() => setAdding(false)}>Cancel</button>
          </form>
        )}
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------ device card */
function DeviceCard({ account, device, profile, date }) {
  const sun = profile.sun?.(date);
  const orient = profile.orientation?.(date);
  const d = device.detail || {};
  const mod = account.modules?.[0];
  const q = account.apiQuota;
  const meta = account.siteMeta;
  const rows = [
    ['Inverter', [device.deviceType, d.productType].filter(Boolean).join(' · '), Cpu],
    ['Rated output', d.capacity ? `${d.capacity} kW AC` : null, Zap],
    ['Panels', meta?.panelCount && meta?.panelWatts ? `${meta.panelCount} × ${meta.panelWatts} W = ${f((meta.panelCount * meta.panelWatts) / 1000, 2)} kWp` : account.dcCapacityKwp ? `${account.dcCapacityKwp} kWp (${account.dcCapacitySource === 'foxcloud' ? 'from FoxCloud' : 'configured'})` : null, Sun],
    ['Array direction', meta?.facingCardinal ? `${meta.facingCardinal}${meta.facingDeg != null ? ` ${Math.round(meta.facingDeg)}°` : ''}${meta.tiltDeg != null ? ` · tilt ${Math.round(meta.tiltDeg)}°` : ''}` : 'not set', Compass],
    ['Connection', mod ? `${mod.signal != null ? `${mod.signal}% signal` : 'online'}${mod.softVersion ? ` · fw ${mod.softVersion}` : ''}` : device.status === 1 ? 'online' : sun && Date.now() > sun.sunset ? 'idle after sunset' : 'offline', Wifi],
    ['Last reading', device.lastUpdateTime ? device.lastUpdateTime.slice(0, 16).replace('T', ' ') + ' IST' : null, Clock],
    ['This month', f(account.totals?.monthGeneration, 0) != null && account.totals?.monthGeneration != null ? `${f(account.totals.monthGeneration, 0)} kWh` : null, CalendarDays],
    ['Lifetime', account.totals?.cumulativeGeneration != null ? `${f(account.totals.cumulativeGeneration, 0)} kWh` : null, History],
    ['Installed', account.plant?.createDate ? account.plant.createDate.slice(0, 10) : null, CalendarClock],
    ['Data allowance', q?.total && q.remaining != null ? `${q.remaining.toLocaleString('en-IN')} of ${q.total.toLocaleString('en-IN')} API calls left today` : null, Activity],
    ['Sun', sun ? `${clock(sun.sunrise)} to ${clock(sun.sunset)} · ${f(sun.dayLengthH, 1)} h` : null, Sunrise],
    ['Array vs ideal', orient ? `${f(orient.relativePct, 0)}% on this day${profile.annualOrientationPct ? ` · about ${f(profile.annualOrientationPct, 0)}% over a year` : ''}` : null, Compass],
    ['Array vs inverter', profile.dcAcRatio ? `${f(profile.dcAcRatio * 100, 0)}% (${f(profile.kwp, 2)} kWp on ${f(profile.acKw, 0)} kW)` : null, Gauge],
    ['Serial', device.deviceSN ? `…${device.deviceSN.slice(-6)}` : null, Info],
  ].filter((r) => r[1]);
  return (
    <Card title="Plant and device" icon={Cpu} span="2" subtitle="What is installed and how it is connected" help="Details come from FoxCloud and from the site settings you entered. Array direction and tilt feed the sunlight model: if they are wrong, expected output and performance ratio will be off.">
      <More label="Show plant details"><dl className="pd-info">{rows.map(([l, v, Icon]) => <div key={l}><dt><Icon size={14} strokeWidth={1.7} aria-hidden="true" />{l}</dt><dd>{v}</dd></div>)}</dl></More>
    </Card>
  );
}

/* --------------------------------------------------------------- page */
export default function PlantDashboard({ account, onOpenCompare, onOpenSettings, otherCount, settings, peerIds = [] }) {
  const device = account.devices?.[0];
  const [date, setDate] = useState(todayStr());
  const data = useDashboard(account, device, date, peerIds);
  const isToday = date === todayStr();
  const peakRow = useMemo(() => {
    if (isToday || !data.ready || !data.rows?.length) return null;
    const { begin, end } = solarDateWindow(date);
    return data.rows.filter((r) => r.timestamp >= begin && r.timestamp < end && num(r.generationPower) != null).reduce((b, r) => (!b || num(r.generationPower) > num(b.generationPower) ? r : b), null);
  }, [isToday, data.ready, data.rows, date]);
  const flow = useMemo(() => {
    if (!device) return null;
    if (isToday) return powerFlowReadings(device, []);
    if (!peakRow) return null;
    const pv = num(peakRow.pvPower); const ac = num(peakRow.generationPower);
    return { pv, ac, efficiency: pv > 0 && ac != null ? Math.min(100, (ac / pv) * 100) : null, phases: [{ volts: num(peakRow.RVolt), frequency: num(peakRow.RFreq) }], peakTs: peakRow.timestamp };
  }, [device, isToday, peakRow]);
  const profile = useMemo(() => siteProfile(account, device), [account, device]);
  const model = useMemo(() => {
    if (!data.ready || !data.rows?.length) return null;
    const { begin, end } = solarDateWindow(date);
    return analyzePlantWindow(data.rows, begin, end, profile?.gridWarn ?? 245, device?.hasBattery === false);
  }, [data.ready, data.rows, date, device]);
  const full = useMemo(() => ({ ...data, model }), [data, model]);
  const diagnosis = useMemo(() => (data.ready ? diagnoseElectrical({ rows: data.rows || [], begin: solarDateWindow(date).begin, device, account, weather: data.weather, faults: data.faults, profile }) : null), [data, date, device, account, profile]);
  const sunNow = profile.sun?.(date);
  const inProgress = isToday && !(sunNow && Date.now() > sunNow.sunset);
  const insights = useMemo(() => (data.ready && data.extraReady ? buildInsights({ account, flow, device, profile, diagnosis, isToday: inProgress, date, ...data }) : null), [inProgress, data, account, flow, profile, diagnosis, isToday]);
  const v = insights ? verdict(insights, diagnosis) : null;
  const partsVisible = !data.ready || (data.weather?.timeOfDay || []).filter((p) => p.vsExpectedPct != null && p.samples >= 12).length >= 2;
  const rowCount = 2 + (partsVisible ? 1 : 0) + (!data.ready || data.match ? 1 : 0);
  if (!device) return <Empty>{account.error || 'No inverter data for this plant yet.'}</Empty>;
  return (
    <div className="pd">
      <Header account={account} date={date} setDate={setDate} v={v} />
      <div className="pd-grid">
        <Hero account={account} data={full} date={date} settings={settings} sunset={profile.sun?.(date)?.sunset} />
        <PowerCard data={full} date={date} profile={profile} />
        <IssuesCard insights={insights} diagnosis={diagnosis} onOpenSettings={onOpenSettings} rows={data.rows} date={date} profile={profile} weather={data.weather} />
        <FlowCard flow={flow} device={device} account={account} profile={profile} date={date} />
        <Section title="How the day compares" note="Against the sunlight model and the day before" />
        <div className="pd-row" data-count={rowCount}>
        <PacingCard data={data} />
        <PartsCard weather={data.weather} loading={!data.ready} isToday={isToday} />
        <WeatherCard isToday={inProgress} weather={data.ready ? data.weather : undefined} failed={data.failed?.includes('weather')} onRetry={data.reload} />
        <EnergyCard account={account} device={device} date={date} dayKwh={(data.series || []).find((r) => r.date === date)?.kwh ?? null} />
        </div>
        <Section title="Health checks" note="Panels, inverter, grid, shade and dust" />
        <ElectricalCard data={data} date={date} device={device} account={account} diagnosis={diagnosis} profile={profile} />
        <SoilingCard account={account} data={data} />
        <Section title="Your plant" note="What is installed and where" />
        <DeviceCard account={account} device={device} profile={profile} date={date} />
      </div>
      <section className="pd-compare">
        <div><h2>Compare with other plants</h2><p>{otherCount > 0 ? `${otherCount} other ${otherCount === 1 ? 'plant' : 'plants'} to benchmark against yours.` : 'Optional. Add another plant to benchmark against yours.'}</p></div>
        <button onClick={onOpenCompare}>{otherCount > 0 ? 'Open comparison' : 'Add a plant'}</button>
      </section>
    </div>
  );
}

export { Card, Chart, Empty, InsightsCard, More, Retry, Segmented, Skeleton, area, axisTheme, zoom };

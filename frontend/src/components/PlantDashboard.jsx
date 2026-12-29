import { plantConfidence } from '../confidence.js';
import { getSnap, putSnap } from '../snapshot.js';
import { Fragment, Suspense, createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, ArrowRight, BatteryCharging, CalendarClock, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, Clock, CloudSun, Compass, Cpu, Droplets, Gauge, Info,
  ArrowLeftRight, ArrowUpDown, RefreshCw, BadgeCheck, CalendarDays, History, Leaf, MapPin, Percent, PlugZap, Ruler, SlidersHorizontal, SunMedium, TowerControl, Users, Sparkles, Sun, Sunrise, Sunset, Thermometer, TrendingUp, TriangleAlert, Wallet, Wifi, Zap, SlidersHorizontal as SetupIcon, CircleCheck,
} from 'lucide-react';
import { getCompareModel,
  addCleaningLog, deleteCleaningLog, getAccountWeather, getDayForecast, getOrientationCheck, getCleaningTracker, getSunlightCheck, getClearBenchmark, getDeviceFaults, getDeviceHistory, getDeviceReport, postWeatherContribution,
} from '../api';
import { savedTime, useSavedFirst } from '../useSavedFirst';
import { resolveWeatherWithFallback } from '../openMeteoFallback';
import { contributeWeather } from '../weatherContribute';
import RoofSunView from './RoofSunView';
import { sunPosition } from '../sunPosition';
import { lazyRetry } from '../lazyRetry';
import { cutNear } from '../compareFacts';
import { StopList, groupStops, stopNote, stopSeries, stopsOnly, useStops } from './Stops';
import { believableFit, directionSentence, oneSidedShortfall, twoCauses } from '../roofAngleReading';
import { clockOf, lookTimes, partOfDay, shortfalls, spanOf } from '../shadeWords';
import { analyzePlantPeriods, analyzePlantWindow, compareWeatherPacing } from '../plantAnalysis';
import { historyRows, nonnegative } from '../diagnosticReadings';
import { MIN_DIM_MS, reportLine, useNow } from '../updating';
import { powerFlowReadings } from '../powerFlowReadings';
import { buildInsights, verdict, partStatus } from '../plantInsights';
import { diagnoseElectrical } from '../electricalDiagnosis';
import { buildIssues, CHECKS, EVENT_LABEL, voltageVsExport, dataQuality, lossBreakdown } from '../issues';
import { siteProfile } from '../siteProfile';
import { EARLY_AFTER_DAYS, MIN_AFTER_DAYS, alignSeries, fleetGap, modelEvidence, ownWashEvidence, peerPace, peerWashEvidence, soilingTrend } from '../soilingEvidence';
import { isDaylightIST, shiftSolarDate, solarDateWindow, toSolarDatetimeInput } from '../solarTime';
import { useTheme } from '../theme';
import './dashboard.css';


const DAY = 86_400_000;

// The sky for the day in words, from the hourly share of sunlight blocked (0 clear, 100 dark): "09-14h clear, 15-16h some cloud, 17h cloudy".
function skyWords(hours) {
  const rows = (hours || []).filter((h) => h.irradianceWm2 > 0 && ('skyCoverPct' in h ? h.skyCoverPct : h.cloudPct) != null)
    .map((h) => { const c = 'skyCoverPct' in h ? h.skyCoverPct : h.cloudPct; return { hour: h.hour, kind: c <= 15 ? 'clear' : c <= 50 ? 'some cloud' : 'cloudy' }; });
  const runs = [];
  for (const r of rows) {
    const last = runs.at(-1);
    if (last && last.kind === r.kind && r.hour - last.to <= 1) last.to = r.hour; else runs.push({ kind: r.kind, from: r.hour, to: r.hour });
  }
  const pad = (n) => String(n).padStart(2, '0');
  return runs.map((r) => `${r.from === r.to ? `${pad(r.from)}h` : `${pad(r.from)}-${pad(r.to)}h`} ${r.kind}`).join(', ');
}

// When the server's sunlight is old (its provider refused it), this browser asks the provider, hands the answer to the server and reads the weather
// again, so the page still gets the server's full model (own baseline, healthy reference, roof inputs). The crude browser-only estimate is the last resort.
async function weatherViaServer(accountId, day) {
  const wx = await getAccountWeather(accountId, { startDate: day, endDate: day });
  if (!wx || (wx.available && !wx.stale)) return wx;
  const p = wx.siteProfile || {};
  if (Number.isFinite(Number(p.latitude)) && Number.isFinite(Number(p.longitude))) {
    try {
      await contributeWeather([{ latitude: p.latitude, longitude: p.longitude, tiltDeg: p.tiltDeg, facingDeg: p.facingDeg }], day, day, postWeatherContribution);
      const again = await getAccountWeather(accountId, { startDate: day, endDate: day });
      if (again?.available && !again.stale) return again;
    } catch { /* fall through to the browser-only estimate */ }
  }
  return resolveWeatherWithFallback(wx);
}
const num = (v) => (v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v));
const f = (v, d = 1) => (num(v) == null ? null : num(v).toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));
const hhmm = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const isoMs = (iso) => new Date(iso.replace(' ', 'T') + ':00+05:30').getTime();
// Midpoint of a sunlight interval (plus an optional measured lag, currently none).
const MODEL_LAG = 1_200_000; // keep equal to MODEL_LAG_MS on the server (see analytics.py)
const modelMs = (r) => isoMs(r.isoTime || r.isoHour) - (r.resolution === '15m' ? 450_000 : 1_800_000) + MODEL_LAG;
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

// The roof-angle and shade check, shared by several cards. New roof details mean a new check.
function useOrientation(account, wanted = true) {
  return useSavedFirst(wanted ? `orient:${account.id}:${JSON.stringify([account.siteMeta, account.dcCapacityKwp])}` : null, () => getOrientationCheck(account.id));
}

function useDashboard(account, device, date, peerIds) {
  const [core, setCore] = useState({ date: null });
  const [extra, setExtra] = useState({ key: null });
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const sn = device?.deviceSN;
  const peerKey = peerIds.join(',');
  const isToday = date === todayStr();
  // Editing location, tilt, direction or size changes the sunlight model, so reload as soon as they change.
  const siteKey = JSON.stringify([account.siteMeta, account.dcCapacityKwp, account.arraySpec]);

  // Stage 1: what the first screen needs (power curve, weather). Shown as soon as it arrives.
  useEffect(() => {
    if (!sn) return undefined;
    let alive = true;
    let attempt = 0;
    let retryTimer = null;
    const prev = shiftSolarDate(date, -1);
    const start = shiftSolarDate(date, -2);
    const snapKey = `core:${account.id}:${sn}:${date}`;
    let fresh = false; let cachedShown = false;
    const build = (raw, failed, cachedAt) => {
      const rows = raw.hist ? historyRows(raw.hist.data) : [];
      const ref = isToday ? Date.now() : solarDateWindow(date).end - 1; // the last moment of that day, not midnight of the next
      const match = analyzePlantPeriods(rows, ref);
      setCore({ date, failed, cachedAt, rows, weather: raw.wx, previousWeather: raw.wxPrev, match, pacing: compareWeatherPacing(match, raw.wx, raw.wxPrev) });
    };
    // Open on what was seen last time (dimmed) while the fresh data loads.
    getSnap(snapKey).then((snap) => { if (alive && !fresh && snap?.data) { cachedShown = true; build(snap.data, [], snap.at); } });
    const load = async () => {
      if (!alive) return;
      const [hist, wx, wxPrev] = await Promise.allSettled([
        getDeviceHistory(account.id, sn, { startDate: start, endDate: date, variables: VARS }),
        weatherViaServer(account.id, date),
        weatherViaServer(account.id, prev),
      ]);
      if (!alive) return;
      const failed = [['history', hist], ['weather', wx]].filter(([, r]) => r.status === 'rejected' || (r.status === 'fulfilled' && r.value == null)).map(([k]) => k);
      const willRetry = failed.length && attempt < 2;
      if (willRetry) { attempt += 1; clearTimeout(retryTimer); retryTimer = setTimeout(load, 3000 * attempt); }
      const ok = (r) => (r.status === 'fulfilled' ? r.value : null);
      const raw = { hist: ok(hist), wx: ok(wx), wxPrev: ok(wxPrev) };
      // Keep showing the saved copy instead of an error while a retry is coming, and when the readings cannot be had at all.
      if (cachedShown && (willRetry || !raw.hist)) return;
      fresh = true;
      build(raw, failed, null);
      if (!failed.length) putSnap(snapKey, raw);
    };
    load();
    // A later reload keeps the cards on screen, dimmed until the new figures are in.
    const again = () => {
      const from = Date.now();
      setBusy(true);
      load().finally(() => setTimeout(() => { if (alive) setBusy(false); }, Math.max(0, MIN_DIM_MS - (Date.now() - from))));
    };
    setBusy(false);
    reloadCore.current = isToday ? again : null;
    // A new inverter report reloads the page's data (below); this slower timer only covers the sunlight side when the inverter is silent.
    // Only while the sun is up and the tab is visible; a finished day never changes.
    const t = isToday ? setInterval(() => { if (isDaylightIST() && !document.hidden) again(); }, 600_000) : null;
    return () => { alive = false; if (t) clearInterval(t); clearTimeout(retryTimer); };
  }, [account.id, sn, date, tick, siteKey]);

  // The chart and the day's figures follow the same report as the headline numbers, so the two never show different moments.
  const reloadCore = useRef(null);
  const reported = device?.lastUpdateTime;
  const seenReport = useRef(reported);
  useEffect(() => {
    if (reported === seenReport.current) return;
    seenReport.current = reported;
    reloadCore.current?.();
  }, [reported]);

  // Stage 2: slower context (45 days of cleaning history across plants, fault log). Fills in cards as it lands.
  const extraKey = `${account.id}|${date}|${peerKey}|${tick}|${siteKey}`;
  useEffect(() => {
    if (!sn) return undefined;
    let alive = true;
    let attempt = 0;
    let retryTimer = null;
    const snapKey = `extra:${account.id}:${date}:${peerKey}`;
    let fresh = false; let cachedShown = false;
    const build = (rawCl, faultList, extraFailed, cachedAt, sun = null) => {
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
        series: own, logs: myLogs, allLogs, weatherAvailable: cl?.weatherAvailable,
        soil: {
          model: modelEvidence(own, lastWash), trend: soilingTrend(own, lastWash),
          ownWash: aligned ? ownWashEvidence({ ownName: account.name, plants: aligned, logs: allLogs }) : null,
          peerWash: aligned ? peerWashEvidence({ ownName: account.name, plants: aligned, logs: allLogs }) : null,
          peerPace: aligned ? peerPace({ ownName: account.name, plants: aligned, logs: allLogs, today: date }) : [],
          fleetGap: aligned ? fleetGap({ plants: aligned }) : null,
          // The server's verdict: it compares with same-sky neighbours (within 2 km) and knows their washes.
          server: cl?.plantSummaries?.[account.name] || null,
          sunCheck: sun?.sites?.find((x) => x.available && (x.plants || []).includes(account.name)) || null,
        },
        faults: faultList,
        cachedAt,
      });
    };
    getSnap(snapKey).then((snap) => { if (alive && !fresh && snap?.data) { cachedShown = true; build(snap.data.cl, snap.data.faults || [], [], snap.at); } });
    const load = async () => {
      if (!alive) return;
      // The sunlight check is a side note: it must never hold up the page, so it is not awaited with the rest.
      const sunP = getSunlightCheck().catch(() => null);
      const [clean, faults] = await Promise.allSettled([
        getCleaningTracker({ accountIds: [account.id, ...peerIds], days: 45 }),
        getDeviceFaults(account.id, sn, date),
      ]);
      if (!alive) return;
      const extraFailed = clean.status === 'rejected' || (clean.status === 'fulfilled' && clean.value == null) ? ['cleaning'] : [];
      const willRetry = extraFailed.length && attempt < 2;
      if (willRetry) { attempt += 1; clearTimeout(retryTimer); retryTimer = setTimeout(load, 3000 * attempt); }
      const ok = (r) => (r.status === 'fulfilled' ? r.value : null);
      if (cachedShown && extraFailed.length) return;
      fresh = true;
      const faultList = ok(faults)?.events || [];
      build(ok(clean), faultList, extraFailed, null, null);
      if (!extraFailed.length) putSnap(snapKey, { cl: ok(clean), faults: faultList });
      sunP.then((sun) => { if (alive && sun) build(ok(clean), faultList, extraFailed, null, sun); });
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
    ready: coreReady, extraReady, busy, reload: () => setTick((n) => n + 1),
    // Saved copy from the last visit, shown dimmed until fresh data replaces it.
    // Only the main data (power, weather) decides this: it loads in a second or two. The 45-day cleaning history is slow and
    // updates quietly when it lands, so it must not keep the page dimmed.
    savedAt: (coreReady && core.cachedAt) || null,
  };
}

/* ----------------------------------------------------------- chart base */
// This plant's dips to zero (and holes in its readings) for the day shown and the three before it, for every power chart on the page.
const PlantStops = createContext(null);
const useDayStops = (begin) => {
  const plants = useContext(PlantStops);
  const date = new Date(begin + 19_800_000).toISOString().slice(0, 10);
  return { plants, groups: groupStops(plants).filter((g) => g.date === date), all: groupStops(plants) };
};

const ChartCore = lazyRetry(() => import('./ChartCore'));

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

// Time axis trimmed to the hours that have data (an hour of margin), so a daylight curve fills the width.
const fitTimeAxis = (t, begin, stamps) => {
  const base = timeAxis(t, begin);
  const xs = (stamps || []).filter((x) => Number.isFinite(x));
  if (xs.length < 3) return base;
  const hr = 3_600_000;
  const lo = Math.max(begin, Math.floor((Math.min(...xs) - hr) / hr) * hr);
  const hi = Math.min(begin + DAY, Math.ceil((Math.max(...xs) + hr) / hr) * hr);
  return { ...base, min: lo, max: hi, interval: (hi - lo) > 10 * hr ? 2 * hr : hr };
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
  const [whole, setWhole] = useState(false);
  return (
    <section className={`pd-card ${className}`} data-span={span}>
      {(title || aside) && (
        <header className="pd-card-head">
          <div className="pd-card-title">
            {Icon && <span className="pd-card-icon"><Icon size={16} strokeWidth={1.7} aria-hidden="true" /></span>}
            <div><h2>{title}</h2>{subtitle && <p data-full={whole || undefined} onClick={() => setWhole((v) => !v)}>{subtitle}</p>}</div>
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
function Header({ account, date, setDate, v, conf }) {
  const today = todayStr();
  const meta = account.siteMeta;
  const [wide] = useState(() => window.matchMedia('(min-width: 641px)').matches);
  return (
    <header className="pd-header">
      <div>
        <div className="pd-title"><h1>{account.name}</h1>{conf?.provisional ? <span className="pd-chip" data-tone="info" title="The details came from another user and the output does not fit the roof angle entered, so the verdicts are provisional.">{conf.shade ? 'Shade or details to check' : 'Details need confirming'}</span> : v ? <span className="pd-chip" data-tone={v.tone}>{v.text}</span> : <span className="pd-skel pd-bone" style={{ height: 24, width: 96, borderRadius: 12 }} />}{conf && <span className="pd-chip pd-conf" data-level={conf.level} title={`${conf.basis}. More data and verified details make the verdicts more reliable.`}>{conf.label}</span>}</div>
        <p className="pd-sub">
          <MapPin size={13} aria-hidden="true" />{meta?.locationLabel || 'Location not set'}
          {account.dcCapacityKwp ? ` · ${account.dcCapacityKwp} kWp` : ''}
          {meta?.facingCardinal ? ` · faces ${meta.facingCardinal}` : ''}
        </p>
        {/* On a phone these notes are folded, so the day's figures are not pushed off the screen. */}
        {(conf?.provisional || (v?.reason && v.tone !== 'good') || (conf && conf.level !== 'solid' && conf.steps.length > 0) || account.siteSource === 'community' || account.dcSource === 'community') && (
          <details className="pd-whys" open={wide}>
            <summary>{conf?.provisional ? 'Why the verdicts are provisional' : 'More about this verdict'}</summary>
            <p className="pd-sub">
              {conf?.provisional && <small className="pd-why">{conf.shade ? `${twoCauses(conf.shade)} Check both: if the roof differs from Settings, correct it there. Until then the verdicts below are provisional.` : 'The model cannot judge this plant until the owner confirms the roof direction and tilt. The verdicts below are provisional.'}</small>}
              {!conf?.provisional && v?.reason && v.tone !== 'good' && <small className="pd-why">{v.reason}</small>}
              {conf && conf.level !== 'solid' && conf.steps.length > 0 && <small className="pd-why">{conf.basis}. To raise confidence: {conf.steps.join('; ')}.</small>}
              {(account.siteSource === 'community' || account.dcSource === 'community') && <small className="pd-unverified" title="Details came from another user of this app, not the plant's owner. They may be wrong.">Details from another user, unverified</small>}
            </p>
          </details>
        )}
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
// An inverter that has stopped reporting in daylight: its last values (often zeros from yesterday evening) say nothing about now.
function silentSince(lastSeen, sun, offline) {
  // The inverter's own last report, or failing that the newest reading in today's history.
  const last = typeof lastSeen === 'number' ? lastSeen : Date.parse(String(lastSeen || '').replace(/ IST.*$/, '').replace(' ', 'T') + '+05:30');
  const now = Date.now();
  if (!sun || now < sun.sunrise + 3_600_000) return null;
  const sunUp = now < sun.sunset - 1_800_000;
  if (!Number.isFinite(last)) return offline && sunUp ? 'The inverter is offline, so what it is making now is unknown. Check that the inverter is on and its Wi-Fi dongle is connected.' : null;
  const gone = last < sun.sunrise || (sunUp && (offline || now - last > 3_600_000));
  if (!gone) return null;
  const when = new Date(last).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false });
  return `Nothing has arrived from the inverter since ${when}, so what it is making now is unknown. Check that the inverter is on and its Wi-Fi dongle is connected.`;
}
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
// FoxESS's daily total can lag behind readings that reached it late. When the chart's own readings already add up to well over it,
// the total is behind, so the readings are counted instead.
function pastDayTotal(data, date) {
  const total = (data.series || []).find((r) => r.date === date)?.kwh ?? null;
  const read = data.rows?.length ? integrate(data.rows, date) : null;
  const behind = total != null && read != null && read > total * 1.15 + 0.3;
  return { kwh: behind || total == null ? read : total, behind, total };
}
// What the app's own checks found on this day, in a few words: only things that have already happened.
function reasons(groups) {
  const span = (g) => `${hhmm(g.from)} to ${g.open ? 'now' : hhmm(g.to)}`;
  const lost = (g) => g.items.reduce((a, s) => a + (s.lost || 0), 0);
  const minutes = (list) => Math.round(list.reduce((a, g) => a + (g.to - g.from) / 60_000, 0));
  const out = [];
  const dips = groups.filter((g) => g.kind === 'drop' && (g.cause === 'cloud' || g.cause === 'light')).sort((a, b) => lost(b) - lost(a));
  if (dips.length) {
    const big = dips[0];
    const total = dips.reduce((a, g) => a + lost(g), 0);
    const near = big.items[0].fell || [];
    out.push(`likely cloud ${span(big)}${dips.length > 1 ? ` and ${dips.length - 1} more spell${dips.length > 2 ? 's' : ''}` : ''}${total >= 0.1 ? ` (about ${total.toFixed(1)} kWh less than usual)` : ''}.${near.length ? ` ${near.join(', ')} dipped then too.` : ''}`);
  }
  const low = groups.filter((g) => g.kind === 'drop' && (g.cause === 'long' || g.cause === 'other'));
  if (low.length) out.push(`low output ${span(low[0])}, cause not clear.`);
  const cuts = groups.filter((g) => g.kind === 'zero' && g.cause === 'cut');
  if (cuts.length) out.push(`power cuts: ${minutes(cuts)} minutes.`);
  const stopped = groups.filter((g) => g.kind === 'zero' && g.cause !== 'cut');
  if (stopped.length) out.push(`inverter stopped: ${minutes(stopped)} minutes.`);
  const silent = groups.filter((g) => g.kind === 'silent');
  if (silent.length) out.push(`no readings for ${minutes(silent)} minutes.`);
  return out.map((s) => s[0].toUpperCase() + s.slice(1)).join(' ');
}
// Behind by no more than the cloud the plant's own readings showed (current down, voltage normal): the sky, not the plant.
function cloudCovers(groups, pct, shortKwh) {
  if (pct == null || pct >= 90 || !(shortKwh > 0)) return false;
  const cloud = groups.filter((g) => g.kind === 'drop' && (g.cause === 'cloud' || g.cause === 'light')).reduce((a, g) => a + g.items.reduce((b, s) => b + (s.lost || 0), 0), 0);
  return cloud >= Math.max(shortKwh * (90 - pct) / (100 - pct), shortKwh / 2); // most of the shortfall, and enough to explain 'behind'
}

function Hero({ account, data: loaded, date, settings, sunset, silent, plantDay }) {
  // While another date loads, drop the previous day's rows so no stale figure is shown.
  const data = loaded.ready ? loaded : { ...loaded, rows: [], weather: null, series: [], model: null };
  const t = account.totals || {};
  const isToday = date === todayStr();
  const clockNow = useNow();
  // The plant's own hour-by-hour pattern against the sunlight model, learned from its finished days (the server keeps it for an hour).
  const shape = useOrientation(account, isToday).data?.hourProfile || null;
  const w = data.weather;
  const past1 = isToday ? null : pastDayTotal(data, date);
  const energy = isToday ? num(t.todayGeneration) : past1.kwh;
  const peak = data.model?.peakAC;
  const day = (data.rows || []).filter((r) => r.timestamp >= solarDateWindow(date).begin && nonnegative(r.generationPower) > 0.02);
  const first = day[0]?.timestamp;
  const last = day.at(-1)?.timestamp;
  // The inverter going idle at dusk is not 'offline', but the day is over: stop saying 'now' and 'on track'.
  const readDay = account.staleReading ? String(account.staleReading.readAt).slice(0, 10) : null; // these readings are not live
  const readAt = account.staleReading ? `${readDay !== todayStr() ? `${readDay.slice(8)}/${readDay.slice(5, 7)} ` : ''}${String(account.staleReading.readAt).slice(11, 16)}` : null;
  const live = isToday && !readAt && (num(t.generationPower) ?? 0) > 0.02;
  const pastSunset = sunset != null && Date.now() > sunset;
  const nearSunset = sunset != null && sunset - Date.now() < 30 * 60_000;
  // A saved copy shown while the fresh reading loads is old because nobody asked for a while, not because the inverter stopped: only a live reading can say the day is done by its age.
  const finished = isToday && !silent && !live && (pastSunset || nearSunset || (!account.staleReading && last != null && Date.now() - last > 15 * 60_000));
  const modelLeft = w?.expectedFullDayAcKwh != null && w?.expectedAcKwh != null ? Math.max(0, w.expectedFullDayAcKwh - w.expectedAcKwh) : null;
  const hourNow = new Date(Date.now() + 19_800_000).getUTCHours() + 1;
  const modelNow = (w?.hourly || []).filter((h) => h.date === date && h.hour === hourNow).map((h) => h.expectedKw)[0];
  // The anchor is the sunlight model: what is left is the model's own remaining output for a plant of this size and efficiency. The
  // morning's ratio is NOT carried into the afternoon (a plant that is high now and shaded later would be over-projected), and a
  // plant's own repeating pattern never lowers what the model says should be there: a shortfall is the finding, not the baseline.
  // Only when the plant is running ABOVE the model right now does the rest of the day follow the plant.
  // Against a healthy plant of this size, not against the plant's own fitted baseline (which already contains its own faults, so about
  // 100% of it is automatic). With no other plant to measure a healthy level on, the plant's own baseline is all there is.
  const healthyScale = w?.referencePrFactor > 0 && w?.expectedPrFactor > 0 ? Math.max(0.3, w.expectedPrFactor / w.referencePrFactor) : 1;
  // Power right now against the same healthy yardstick. The hourly expectation uses the plant's own efficiency, so it is scaled up first:
  // compared unscaled, a plant with a low fitted baseline reads 'above the model' and its whole day gets inflated.
  const nowRatio = modelNow > 0.05 && num(t.generationPower) != null ? num(t.generationPower) / (modelNow / healthyScale) : null;
  const leftRatio = nowRatio != null && nowRatio > 1 ? Math.min(1.5, nowRatio) : 1;
  const leftKwh = modelLeft != null ? (modelLeft / healthyScale) * leftRatio : null;
  // Hours still to come at which this plant has been consistently below the model on its finished days (shade, roof angle).
  const lowAhead = (shape?.lowWindows || []).filter((win) => win.to > hourNow - 1);
  const projected = isToday && live && !finished && !pastSunset && (w?.expectedAcKwh ?? 0) >= 1 && leftKwh != null ? (energy ?? 0) + leftKwh : null;
  // Two different figures, never mixed: what a healthy plant should make in the whole day, and what is expected of THIS plant (the
  // dashed line on the power chart), which is also what the finish and the on-track word are worked out from.
  const healthyDay = w?.referenceFullDayAcKwh > 0 ? w.referenceFullDayAcKwh : projected;
  const finish = isToday && !finished && !pastSunset && !silent && !readAt && plantDay?.rest != null ? (energy ?? 0) + plantDay.rest : null;
  const pct = plantDay?.soFarPct ?? null;
  const stops = useDayStops(solarDateWindow(date).begin).groups;
  const status = pct == null ? null : pct > 105 ? 'Ahead' : pct >= 90 ? 'On track' : cloudCovers(stops, pct, plantDay.shortKwh) ? 'Low from cloud' : 'Behind';
  const found = reasons(stops);
  const lastTs = Date.parse(String(account.devices?.[0]?.lastUpdateTime || '').replace(' IST', '').replace(' ', 'T') + (/[zZ+]/.test(String(account.devices?.[0]?.lastUpdateTime || '')) ? '' : '+05:30'));
  // Idle is only a fair word when the sun is down; in daylight a silent logger means the data stopped.
  const stale = isToday && !live && !pastSunset && Number.isFinite(lastTs) && Date.now() - lastTs > 20 * 60_000 && new Date(Date.now() + 19_800_000).getUTCHours() >= 8;
  const past = (data.series || []).filter((r) => !r.partial && r.kwh > 0 && r.date < date).slice(-7).map((r) => r.kwh);
  const avg7 = past.length >= 3 ? past.reduce((a, b) => a + b, 0) / past.length : null;
  const full = projected ?? (isToday && !finished ? null : energy);
  // Compare the performance ratio (weather removed), not raw kWh: a cloudy day should not read as a fault.
  const prPast = (data.series || []).filter((r) => !r.partial && r.weatherPrPct != null && r.date < date).slice(-7).map((r) => r.weatherPrPct).sort((a, b) => a - b);
  const prMed = prPast.length >= 3 ? prPast[Math.floor(prPast.length / 2)] : null;
  const vsAvg = prMed && w?.performanceRatioPct != null && (!isToday || finished) ? (w.performanceRatioPct / prMed - 1) * 100 : null;
  const vsAvgRaw = vsAvg == null && avg7 && full != null && (!isToday || finished) ? (full / avg7 - 1) * 100 : null;
  const stats = [
    ['Peak', peak ? f(peak.value, 2) : null, 'kW', Gauge],
    [isToday ? 'Yield today' : 'Yield', account.dcCapacityKwp && energy != null ? f(energy / account.dcCapacityKwp, 2) : null, 'kWh/kWp', Sun],
    ['PR', !silent && w?.performanceRatioPct != null ? f(w.performanceRatioPct, 0) : null, '%', Percent],
    ['PR vs 7 days', vsAvg != null ? `${vsAvg >= 0 ? '+' : ''}${f(vsAvg, 0)}` : null, '%', ArrowUpDown],
    ['Energy vs 7 days', vsAvgRaw != null ? `${vsAvgRaw >= 0 ? '+' : ''}${f(vsAvgRaw, 0)}` : null, '%', ArrowUpDown],
    ['Producing', first ? `${hhmm(first)}–${isToday && !finished && !silent ? 'now' : hhmm(last)}` : null, '', Sunrise],
  ].filter((x) => x[1] != null);
  const waiting = !data.ready || !data.extraReady ? ['Peak', 'PR', 'PR vs 7 days'].filter((l) => !stats.some((x) => x[0] === l)) : [];
  const reported = !readAt && !silent ? reportLine(account.devices?.[0]?.lastUpdateTime, clockNow) : null;
  const wifi = account.wifi;
  const online = account.devices?.[0]?.status === 1;
  return (
    <Card className="pd-hero" span="2">
      <p className="pd-eyebrow">{isToday ? `Generated today${account.devices?.[0]?.generation?.todayUpTo ? `, up to ${String(account.devices[0].generation.todayUpTo).slice(11, 16)}` : ''}` : `Generated on ${date}${past1.behind ? ', added up from the readings' : ''}`}</p>
      {energy != null || !data.ready ? <p className="pd-big">{energy != null ? f(energy, 2) : '…'}<span>kWh</span></p> : <p className="pd-unknown">Total not known</p>}
      {isToday && (reported || wifi) && <p className="pd-proj pd-reported">
        {reported && <span>{account.updating ? 'Updating…' : reported}</span>}
        {wifi && <span className="pd-wifi" data-tone={!online || wifi.signalDbm < -75 ? 'watch' : undefined}><Wifi size={13} strokeWidth={1.8} aria-hidden="true" />Wi-Fi: <b>{wifi.name || 'name not known'}</b>{!online ? ` · offline now${wifi.name ? '' : ', the name shows once it reconnects'}` : wifi.signalDbm != null ? ` · signal ${signalText(wifi.signalDbm)}` : ''}</span>}
      </p>}
      <div className="pd-hero-notes">
        {isToday && readAt && <p className="pd-proj" data-tone="watch">{account.staleReading.source === 'saved' ? 'Getting the latest readings. ' : `Can't reach ${account.staleReading.source === 'server' ? 'the app server' : 'FoxESS'} right now. `}These are the readings from <b>{readAt}</b>{account.staleReading.source === 'saved' ? '.' : '; they will update when it answers.'}</p>}
        {isToday && silent && <p className="pd-proj" data-tone="watch">{silent}</p>}
        {projected && !(plantDay?.lineKwh > 0) && (leftKwh >= 1
          ? <p className="pd-proj">A healthy plant of this size should make about <b>{f(healthyDay, 0)} kWh</b> today, going by the sunlight</p>
          : <p className="pd-proj">About <b>{f(leftKwh, 1)} kWh</b> more expected before sunset: the sun is low, so little is left to make</p>)}
        {plantDay?.lineKwh > 0 && <p className="pd-proj">{w?.referenceFullDayAcKwh > 0 && <>Solar model (healthy plant): about <b>{f(w.referenceFullDayAcKwh * (plantDay.liftDay || 1), 0)} kWh</b>. </>}Expected from this plant, with its own shade and roof: about <b>{f(plantDay.lineKwh, 0)} kWh</b>.{finish != null && <> Likely to finish near <b>{f(finish, 0)} kWh</b>{plantDay.give >= 0.1 ? `, give or take ${f(plantDay.give, 1)}` : ''}.</>}</p>}
        {status && <p className="pd-proj" data-tone={status === 'Behind' ? 'watch' : undefined}>{status}: <b>{pct}%</b> of what {isToday && !finished && !pastSunset ? 'is expected from this plant by now' : 'was expected from this plant'}{plantDay.clearer ? '. The sky over this roof was clearer than the satellite saw, so the plant is believed' : ''}.</p>}
        {(found || status === 'Behind') && <p className="pd-proj">{status === 'Behind' || status === 'Low from cloud' ? 'Why' : 'Seen'}: {found || 'no cause found yet.'}</p>}
        {plantDay?.lineKwh > 0 && <More label="How is this worked out?" defaultOpen={false}><p className="pd-proj">The sunlight on this roof (measured by satellite for the hours gone, the average of four weather forecasts ahead, cloud included) times what this plant made of such sunlight at each time of day on its {plantDay.basis} ({plantDay.days}). A day counts as cloud-free if the satellite saw a clear sky or this plant's own curve is smooth; no other plant is needed. Where the plant made clearly more than the satellite allows, the plant is believed and the line is raised, never above a clear day. On track compares what it has made since 07:00 with that line; a shortfall matched by cloud seen in the plant’s own readings reads “Low from cloud”. The finish is what it has made plus the rest of the day, taken partly from the forecast and partly from how clear the plant has found the sky today, more so as the day goes on. A power cut cannot be foreseen.</p></More>}
        {projected && lowAhead.length > 0 && (
          <p className="pd-proj" data-tone="watch">Likely shade: {shortfalls(lowAhead)}. Expect the same today, even in full sun.</p>
        )}
        {finished && <p className="pd-proj">Done for today{status == null && w?.actualVsExpectedPct != null ? <>, <b>{f(w.actualVsExpectedPct * healthyScale, 0)}%</b> of what the sunlight model gives a healthy plant of this size</> : ''}{!stale && Number.isFinite(lastTs) && Date.now() - lastTs < 20 * 60_000 ? ' · the inverter is still on and reporting, there is just no sunlight left' : ''}</p>}
      </div>
      <dl className="pd-stats">{waiting.map((l) => <div key={l}><dt>{l}</dt><dd><span className="pd-skel pd-bone" style={{ height: 22, width: 54 }} /></dd></div>)}{stats.map(([l, v, u, Icon]) => <div key={l} title={l === 'PR' ? 'Performance ratio: energy made vs what the sunlight should give' : undefined}><dt><Icon size={13} strokeWidth={1.7} aria-hidden="true" />{l}</dt><dd>{v}<small>{u}</small></dd></div>)}</dl>
    </Card>
  );
}

// Common rule of thumb for Wi-Fi signal, in dBm: closer to zero is stronger.
const signalWord = (dbm) => (dbm >= -60 ? 'good' : dbm >= -75 ? 'fair' : 'weak, readings may drop out');
const signalText = (dbm) => (dbm == null ? null : `${signalWord(dbm)} (${dbm} dBm)`);

/* ------------------------------------------------------------- live flow */
const clock = (ts) => (ts ? hhmm(ts) : '–');
function FlowCard({ flow, device, account, profile, date, expectedKw, active }) {
  if (!flow) return null;
  const t = account.totals || {};
  const isToday = date === todayStr();
  const live = isToday && flow.ac > 0.005;
  const strings = [1, 2, 3, 4].map((n) => ({ n, v: num(t[`pv${n}Volt`]), a: num(t[`pv${n}Current`]), w: num(t[`pv${n}Power`]) })).filter((s) => s.v > 0 || s.a > 0);
  const loss = flow.pv != null && flow.ac != null ? Math.max(0, flow.pv - flow.ac) : null;
  // What the sunlight allows right now, not the nameplate: 2.3 kW from a 3.7 kWp array is fine at 10 am.
  // Not judged with a low sun: the figure for the current hour is a forecast, and near sunset it is far too rough (it read 179%).
  const lat = Number(account.siteMeta?.latitude); const lon = Number(account.siteMeta?.longitude);
  const clockAt = new Date((isToday ? Date.now() : flow.peakTs || 0) + 19_800_000);
  const lowSun = !!(lat && lon) && sunPosition(lat, lon, date, clockAt.getUTCHours() + clockAt.getUTCMinutes() / 60).elevation < 25;
  const sunShare = !lowSun && expectedKw > 0.2 && flow.ac != null ? (flow.ac / expectedKw) * 100 : null;
  const dcShare = sunShare;
  const acShare = profile.acKw && flow.ac != null ? (flow.ac / profile.acKw) * 100 : null;
  const grid = flow.phases?.[0];
  const hasLoad = flow.load != null || flow.gridIn != null || flow.charge != null;
  const sun = profile.sun?.(date);
  const now = isToday ? Date.now() : (sun ? sun.sunset + 1 : 0);
  const pctDay = sun ? Math.min(100, Math.max(0, ((now - sun.sunrise) / (sun.sunset - sun.sunrise)) * 100)) : null;
  const left = sun && now < sun.sunset && now > sun.sunrise ? sun.sunset - now : null;
  const Bar = ({ v, tone }) => <span className="pd-fbar"><i style={{ width: `${Math.min(100, Math.max(2, v))}%` }} data-tone={tone} /></span>;
  return (
    <Card title={isToday ? 'Live flow' : `Flow at the day's peak`} icon={Activity} span="2" subtitle={isToday ? (hasLoad ? 'From the sun to the grid, with what each stage is doing' : 'From the sun to the inverter output, with what each stage is doing') : `${date}, at ${flow.peakTs ? clock(flow.peakTs) : 'the busiest moment'}, when the plant made the most power`} aside={<span className="pd-live" data-on={live}>{isToday ? (live ? 'Generating' : 'Idle') : 'Peak'}</span>}>
      <div className="pd-flowwrap"><div className="pd-flow">
        <div className="pd-stage" data-on={flow.pv > 0.005}>
          <span className="pd-stage-ico"><Sun size={18} strokeWidth={1.7} aria-hidden="true" /></span>
          <small>Panels</small>
          <strong>{f(flow.pv, 2) ?? '–'}<em>kW</em></strong>
          {dcShare != null && <Bar v={dcShare} />}
          {dcShare != null && <p><b>{f(dcShare, 0)}%</b> of what the sunlight {isToday ? 'forecast for this hour' : 'model'} gives a healthy plant (about {f(expectedKw, 2)} kW out)</p>}
          {lowSun && live && <p>The sun is low, so this moment is not compared. The day's total above is the fair check.</p>}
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
          <small className="pd-cap">{hasLoad ? 'Power reaching your home and the grid' : 'Power leaving the inverter, and the grid voltage. With no CT meter, what your home uses and what reaches the grid are not known.'}</small>
        </div>
      </div>{!hasLoad && <p className="pd-flownote">No CT meter, so home use and grid export are not known.</p>}</div>
      {sun && (
        <div className="pd-sunstrip">
          <p className="pd-sunhead"><b>{isToday ? 'Daylight today' : `Daylight on ${date}`}</b>{left ? <span>{f(pctDay, 0)}% used · {Math.floor(left / 3_600_000)} h {Math.round((left % 3_600_000) / 60_000)} min left</span> : <span>{f(sun.dayLengthH, 1)} h of daylight</span>}</p>
          <div className="pd-sunline" role="img" aria-label={`Sun is ${f(pctDay, 0)} percent through the day`}><i style={{ width: `${pctDay ?? 0}%` }} /><b style={{ left: `${pctDay ?? 0}%` }} /></div>
          <div className="pd-suntimes">
            <span><Sunrise size={13} aria-hidden="true" />Sunrise {clock(sun.sunrise)}</span>
            {active?.first && <span className="pd-sunnow">Producing {clock(active.first)}{active.last && (!left || !live) ? ` to ${clock(active.last)}` : isToday ? ' to now' : ''}</span>}
            {!active?.first && left && <span className="pd-sunnow">Now {clock(now)}</span>}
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
function EvidenceChart({ area: name, rows, date, profile, events = [], windows = [], weather = null }) {
  const { begin } = useMemo(() => solarDateWindow(date), [date]);
  const pts = (k, from = begin, shift = 0) => rows.filter((r) => r.timestamp >= from && r.timestamp < from + DAY && nonnegative(r[k]) != null).map((r) => [r.timestamp + shift, nonnegative(r[k])]);
  const spec = useMemo(() => {
    if (name === 'Grid') return { note: 'Grid voltage against the warning and limit lines. Output (faint) falling when the line is high means the inverter is trimming.', main: [['Grid voltage (V)', pts('RVolt'), '#2563eb']], side: ['Output (kW)', pts('generationPower')], lines: [[profile.gridWarn || 245, 'Warning'], [profile.gridMax || 253, 'Limit']], unit: 'V', min: 'dataMin' };
    if (name === 'Shade') {
      // The sunlight model for today, so the gap between the orange line and the grey one is how far behind the plant is.
      const src = (weather?.expectedSeries?.length ? weather.expectedSeries : weather?.hourly || []).filter((r) => r.expectedKw != null && (r.isoTime || r.isoHour));
      const own = src.map((r) => [modelMs(r), r.expectedKw]).filter((p) => p[0] >= begin && p[0] < begin + DAY);
      const k = weather?.referencePrFactor > 0 && weather?.expectedPrFactor > 0 ? weather.referencePrFactor / weather.expectedPrFactor : null;
            const same = !k || Math.abs(k - 1) <= 0.02;
      const healthyLine = same ? own : own.map(([x, y]) => [x, y * k]);
      return { note: 'Output today (orange) against the solar model (green: the satellite sunlight on this roof, the size of this plant and normal physics losses; no plant is used for comparison, and no data from this plant is in it). The gap between orange and green is how far behind the plant is. The faint white line is this plant\'s own usual level, learned from its own days, so it hides any loss the plant always has: orange near white only means a normal day for this plant. A dip at the same clock time on several days is a fixed shadow.', main: [['Today', pts('generationPower'), '#d97706'], ...(healthyLine.length ? [['Solar model (physics, no plant data in it)', healthyLine, '#4ade80']] : []), ...(!same && own.length ? [["This plant's own usual (learned)", own, '#e5e7eb']] : []), ...[1, 2, 3].map((k2) => [`${k2} day${k2 > 1 ? 's' : ''} before`, pts('generationPower', begin - k2 * DAY, k2 * DAY), ['#94a3b8', '#64748b', '#475569'][k2 - 1]])], unit: 'kW', min: 0 };
    }
    if (name === 'Panels') return { note: 'String PV1 voltage and current. Both should rise and fall smoothly with the sun.', main: [['PV1 voltage (V)', pts('pv1Volt'), '#0d9488']], side: ['PV1 current (A)', pts('pv1Current')], unit: 'V', min: 0 };
    if (name === 'Inverter') return { note: 'Inverter casing temperature with output (faint). Conversion drifting down as it gets hot is the sign to look for.', main: [['Casing temperature (°C)', pts('invTemperation'), '#dc2626']], side: ['Output (kW)', pts('generationPower')], unit: '°C', min: 'dataMin' };
    return null;
  }, [name, rows, begin, profile, weather]);
  const { groups: stopped, plants: stopPlants, all } = useDayStops(begin);
  if (!spec || !spec.main.some((m) => m[1].length > 2)) return null;
  return (
    <div className="pd-evidence">
      <p className="pd-foot">{spec.note}</p>
      <Chart height={230} label={`${name} evidence`} deps={[spec, begin, stopPlants]} build={(t) => {
        const ax = axisTheme(t);
        const series = spec.main.map(([n, d, c], i) => ({ name: n, type: 'line', data: d, showSymbol: false, smooth: 0.2, lineStyle: { width: i === 0 ? 2 : /^Solar model/.test(n) ? 2 : 1.2, color: c, ...(/^(Solar model|This plant)/.test(n) ? { type: 'dashed' } : {}), ...(/^This plant/.test(n) ? { opacity: 0.45 } : {}) }, itemStyle: { color: c }, ...(i === 0 && spec.lines ? { markLine: { silent: true, symbol: 'none', data: spec.lines.map(([y, l]) => ({ yAxis: y, label: { formatter: l, color: t.muted, fontSize: 10 }, lineStyle: { color: l === 'Limit' ? '#dc2626' : '#d97706', type: 'dashed' } })) } } : {}) }));
        // Mark on the graph every time the text names: bands for repeating low spots, thin lines for sudden drops.
        const bands = name === 'Shade' ? windows.map((w) => [{ xAxis: begin + w.from * 3_600_000, name: `Low ${clockOf(w.from)}-${clockOf(w.to)}` }, { xAxis: begin + w.to * 3_600_000 }]) : [];
        const dropClasses = name === 'Shade' ? ['cloud', 'unknown'] : name === 'Grid' ? ['trim', 'trip', 'outage'] : [];
        const drops = events.filter((e) => dropClasses.includes(e.cls) && e.ts >= begin && e.ts < begin + DAY).slice(0, 8);
        if (series[0] && (bands.length || drops.length)) {
          if (bands.length) series[0].markArea = { silent: true, itemStyle: { color: 'rgba(220,38,38,0.14)' }, label: { color: t.muted, fontSize: 10, position: 'insideTop' }, data: bands };
          if (drops.length) {
            const ml = drops.map((e) => ({ xAxis: e.ts, label: { formatter: hhmm(e.ts), color: t.muted, fontSize: 9, position: 'insideEndTop' }, lineStyle: { color: '#dc2626', type: 'dotted', width: 1 } }));
            series[0].markLine = { silent: true, symbol: 'none', data: [...(series[0].markLine?.data || []), ...ml] };
          }
        }
        if (spec.side) series.push({ name: spec.side[0], type: 'line', yAxisIndex: 1, data: spec.side[1], showSymbol: false, areaStyle: area('#94a3b8'), lineStyle: { width: 1, color: '#94a3b8', opacity: 0.6 }, itemStyle: { color: '#94a3b8' }, z: 0 });
        const xs = spec.main.flatMap((m) => m[1].map((p) => p[0]));
        return {
          grid: { left: 40, right: spec.side ? 36 : 12, top: 16, bottom: 28 },
          xAxis: { ...timeAxis(t, begin), min: Math.max(begin, Math.min(...xs) - 1_800_000), max: Math.min(begin + DAY, Math.max(...xs) + 1_800_000), interval: 3 * 3_600_000 },
          yAxis: [{ type: 'value', min: spec.min, scale: true, ...ax.y }, ...(spec.side ? [{ type: 'value', min: 0, position: 'right', splitLine: { show: false }, axisLabel: { color: t.muted, fontSize: 11 } }] : [])],
          tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '' : Number(v).toFixed(1)) },
          // Grid and temperature charts: only stops. The shade chart already draws the shade hours, and its earlier-day lines get their own stops.
          series: [...series, ...(name === 'Shade' ? [stopSeries(t, stopped.filter((g) => g.cause !== 'shade')),
            ...[1, 2, 3].map((n) => stopSeries(t, stopsOnly(all.filter((g) => g.date === new Date(begin - n * DAY + 19_800_000).toISOString().slice(0, 10))), { shift: n * DAY, note: `, ${n} day${n > 1 ? 's' : ''} before` }))]
            : [stopSeries(t, name === 'Panels' ? stopped : stopsOnly(stopped))])],
        };
      }} />
      {name === 'Shade' && (windows.length > 0 || events.some((e) => ['cloud', 'unknown'].includes(e.cls))) && <p className="pd-foot">{windows.length > 0 ? 'Red bands: hours that fall far short even on good days (a fixed shadow, or a roof that is not as entered). ' : ''}Dotted lines: today's sudden drops, each labelled with the time it happened.</p>}
      <div className="pd-legend" aria-hidden="true">{spec.main.map(([n, , c]) => <span key={n}><i style={{ background: c }} />{n}</span>)}{spec.side && <span><i style={{ background: '#94a3b8' }} />{spec.side[0]}</span>}</div>
    </div>
  );
}


function ExportScatter({ rows, profile }) {
  const fit = useMemo(() => voltageVsExport(rows, nonnegative), [rows]);
  if (!fit) return <p className="pd-foot">Not enough production readings yet to relate voltage to output.</p>;
  const gWarn = profile.gridWarn || 245;
  const verdictText = fit.r2 < 0.1 ? 'Voltage barely follows output, so the level is set by the street, not by this plant.'
    : fit.k >= 3 ? `Voltage climbs about ${fit.k.toFixed(1)} V for every kW the inverter puts out. That is steep, but it also includes the whole street's midday rise (every neighbour exporting at once), so it is an upper bound for this plant's own wiring. If it stays this steep, ask the installer to check the AC cable size and joints.`
    : `Voltage climbs about ${fit.k.toFixed(1)} V per kW of inverter output, which is modest, so the plant's wiring looks fine.`;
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
function IssuesCard({ insights, diagnosis, onOpenSettings, rows, date, profile, weather, device, orient, provisional, silent }) {
  const [sel, setSel] = useState(null);
  if (silent) return <Card title="Where to look" icon={Compass} span="2" subtitle="Nothing can be judged without readings"><p className="pd-foot" data-tone="watch">{silent}</p></Card>;
  if (!insights || !diagnosis) return <Card title="Where to look" icon={Compass} span="2"><Skeleton h={140} /></Card>;
  const sun = profile.sun?.(date);
  const quality = sun && rows?.length ? dataQuality(rows, solarDateWindow(date).begin, sun.sunrise, sun.sunset) : null;
  const r = buildIssues({ diagnosis, insights, quality, baseline: { fitted: weather?.calibration?.status === 'fitted', ownPr: weather?.expectedPrFactor, refPr: weather?.referencePrFactor } });
  const loss = lossBreakdown({ diagnosis, weather });
  const shown = sel ? r.areas.find((a) => a.area === sel) : null;
  return (
    <Card title="Where to look" icon={Compass} className="pd-issues" span="2"
      subtitle={r.open.length ? `${r.open.length} area${r.open.length === 1 ? '' : 's'} to look at, ${r.clear.length} checked and fine` : 'Nothing needs attention today'}
      help="Every finding is grouped by where the loss comes from: the grid, shade, the panels, the inverter, dust or the plant details. An area with no data is never shown as fine.">
      {provisional && <p className="pd-foot" data-tone="watch"><b>Provisional.</b> These findings rest on roof details entered by someone else, and the output does not fit them. Treat every verdict here as a pointer until the owner {oneSidedShortfall(orient) ? `says whether something shades the panels in the ${oneSidedShortfall(orient).side} and confirms the direction and tilt` : 'confirms the direction and tilt'}.</p>}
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
          <EvidenceChart key={`${shown.area}-${date}`} area={shown.area} rows={rows || []} date={date} profile={profile} events={diagnosis.events || []} windows={orient?.hourProfile?.lowWindows || []} weather={weather} />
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
const MODEL_GREEN = '#4ade80';
function PowerCard({ data, date, profile = {}, meta, silent, plantDay }) {
  const [show, setShow] = useState({ ac: true, dc: true, model: true, exp: true, yest: false });
  const { begin } = useMemo(() => solarDateWindow(date), [date]);
  const rows = data.rows || [];
  const ser = useMemo(() => {
    const pick = (k, from, to, shift = 0) => rows.filter((r) => r.timestamp >= from && r.timestamp < to && r[k] != null).map((r) => [r.timestamp + shift, Math.max(0, r[k])]);
    const w = data.weather;
    return {
      ac: pick('generationPower', begin, begin + DAY), dc: pick('pvPower', begin, begin + DAY),
      yest: pick('generationPower', begin - DAY, begin, DAY),
      // Two lines: the solar model (a healthy plant of this size, none of this plant's data in it) and what is expected of THIS plant,
      // with its own shade and roof (the same line the figures at the top come from). A new plant has only the first.
      model: (w?.expectedSeries?.length ? w.expectedSeries : w?.hourly || []).filter((r) => r.expectedKw != null && (r.isoTime || r.isoHour))
        .map((r) => [modelMs(r), r.expectedKw * (w.referencePrFactor > 0 && w.expectedPrFactor > 0 ? w.referencePrFactor / w.expectedPrFactor : 1)])
        // Where the plant proved the satellite's sunlight too low, the healthy line is raised by as much as the plant's line.
        .map(([t, kw]) => [t, kw * ((plantDay?.lift || []).find(([m]) => t - begin >= m * 60_000 && t - begin < (m + 15) * 60_000)?.[1] || 1)])
        .filter((p) => p[0] >= begin && p[0] < begin + DAY),
      exp: (plantDay?.line || []).filter(([, kw]) => kw > 0.005).map(([m, kw]) => [begin + m * 60_000, kw]),
    };
  }, [rows, data.weather, begin, plantDay]);
  const staleSun = !!data.weather?.stale;
  const { groups: today, plants: stopPlants, all } = useDayStops(begin);
  const before = show.yest ? all.filter((g) => g.date === new Date(begin - DAY + 19_800_000).toISOString().slice(0, 10)) : [];
  const lastOf = (k) => (ser[k].length ? ser[k].at(-1)[1] : null);
  const toggles = [['ac', 'AC output', 'var(--solar-accent)'], ['dc', 'Solar input', TEAL], ['model', data.weather?.stale ? 'Solar model (old data)' : 'Solar model', MODEL_GREEN], ['exp', 'Expected from this plant', 'var(--solar-muted)'], ['yest', 'Day before', VIOLET]].filter(([k]) => ser[k].length);
  const model = data.model;
  const drop = model?.largestDrop;
  const dropCut = drop && Number(drop.row.generationPower) < 0.05 ? cutNear(data.faults, drop.row.timestamp, { before: 6, after: 1 }) : null;
  const caption = useMemo(() => {
    const due = ser.exp.length ? ser.exp : ser.model;
    if (!ser.ac.length || !due.length) return null;
    let above = 0; let compared = 0; let firstGap = null;
    for (const [ts, v] of ser.ac) {
      const e = due.reduce((b, p) => (Math.abs(p[0] - ts) < Math.abs(b[0] - ts) ? p : b), due[0]);
      if (Math.abs(e[0] - ts) > 1_200_000 || e[1] < 0.2) continue;
      // Near sunrise and sunset the inverter is only just starting or stopping, so those readings are not judged.
      const clockAt = new Date(ts + 19_800_000);
      if (meta?.latitude && meta?.longitude && sunPosition(Number(meta.latitude), Number(meta.longitude), date, clockAt.getUTCHours() + clockAt.getUTCMinutes() / 60).elevation < 15) continue;
      // A logged power cut is not the plant falling short.
      if (cutNear(data.faults, ts, { before: 3, after: 9 })) continue;
      compared++;
      if (v >= e[1] * 0.95) above++;
      else if (firstGap == null && v < e[1] * 0.75) firstGap = ts;
    }
    if (!compared) return null;
    const share = Math.round((above / compared) * 100);
    return `With the sun well up, output matched or beat ${ser.exp.length ? 'what is expected from this plant' : 'the solar model'} ${share}% of the time${firstGap ? `; the first clear shortfall is at ${hhmm(firstGap)}` : ''}. Drag the bar below the chart or scroll to zoom into any hour.${data.weather?.stale ? ' The sunlight data is old, so treat this comparison with care.' : ''}`;
  }, [ser, data.weather?.stale, data.faults, meta, date]);
  return (
    <Card title="Power through the day" icon={Zap} span="2" subtitle={caption || 'Drag the bar below the chart, or scroll and pinch, to zoom.'}
      help="AC output is what the inverter delivers. Solar input is what the panels send to the inverter; the gap between them is conversion loss. Solar model (green) is what a healthy plant of this size and roof angle should make from the sunlight, with nothing of this plant in it. Expected from this plant (grey) is what it makes of that sunlight on cloud-free days, so its own shade and roof are in it; its forecast part is drawn faint. Day before overlays yesterday so you can spot a changed shape."
      aside={<div className="pd-legend">{toggles.map(([k, t, c]) => <button key={k} aria-pressed={show[k]} onClick={() => setShow((s) => ({ ...s, [k]: !s[k] }))}><i style={{ background: c }} />{t}{date === todayStr() && !silent && lastOf(k) != null && k !== 'yest' && k !== 'exp' && k !== 'model' ? <em>{f(lastOf(k), 2)} kW</em> : null}</button>)}</div>}>
      {!data.ready ? <Skeleton h={330} /> : !ser.ac.length ? (data.failed?.includes('history') ? <Retry what="power readings" onRetry={data.reload} /> : <Empty>No generation recorded for this day.</Empty>) : (
        <Chart height={340} label="Power curve" deps={[ser, show, begin, model, date, staleSun, stopPlants]} build={(t) => {
          const ax = axisTheme(t);
          const lines = [];
          if (show.exp && ser.exp.length) {
            // Open-Meteo returns the whole day. Up to now it is the satellite-measured sunlight; after now it is only a forecast.
            const cut = date === todayStr() ? Date.now() : Infinity;
            const past = ser.exp.filter((p) => p[0] <= cut);
            const future = cut === Infinity ? [] : ser.exp.filter((p) => p[0] >= (past.at(-1)?.[0] ?? cut));
            lines.push({ name: staleSun ? 'This plant (old data)' : 'This plant', type: 'line', data: past, showSymbol: false, smooth: 0.25, lineStyle: { width: 1.6, color: t.muted, type: 'dashed', opacity: staleSun ? 0.3 : 1 }, z: 1 });
            if (future.length > 1) lines.push({ name: 'Forecast', type: 'line', data: future, showSymbol: false, smooth: 0.25, lineStyle: { width: 1.2, color: t.muted, type: 'dotted', opacity: staleSun ? 0.2 : 0.45 }, z: 1 });
          }
          if (show.model && ser.model.length) lines.push({ name: 'Solar model', type: 'line', data: ser.model, showSymbol: false, smooth: 0.25, lineStyle: { width: 1.6, color: MODEL_GREEN, type: 'dashed', opacity: staleSun ? 0.3 : 0.9 }, itemStyle: { color: MODEL_GREEN }, z: 1 });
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
            xAxis: fitTimeAxis(t, begin, ser.ac.map((p) => p[0])),
            yAxis: { type: 'value', min: 0, name: 'kW', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
            dataZoom: zoom(t),
            series: [...lines, stopSeries(t, today), stopSeries(t, stopsOnly(before), { shift: DAY, note: ', day before' })],
          };
        }} />
      )}
      {data.ready && ser.ac.length > 0 && <StopList plants={stopPlants} groups={[...today, ...before]} names={false} dated={before.length > 0} />}
      {model && (
        <More label="Peak, drops, voltage, temperature" defaultOpen={false}><div className="pd-findings">
          {model.peakAC && <div><span><TrendingUp size={13} aria-hidden="true" />Peak output</span><b>{f(model.peakAC.value, 2)} kW</b><small>at {hhmm(model.peakAC.row.timestamp)}</small></div>}
          {model.largestDrop && <div data-tone="watch"><span><TriangleAlert size={13} aria-hidden="true" />Largest sudden drop</span><b>{f(model.largestDrop.acDrop, 2)} kW</b><small>at {hhmm(model.largestDrop.row.timestamp)}{dropCut ? ` · power cut: the inverter logged '${dropCut.message}' at ${hhmm(dropCut.timestamp)}` : model.largestDrop.dcDrop == null ? ' · no panel reading to tell the cause' : model.largestDrop.dcDrop < 0.15 ? ' · panels held, so the grid side dipped' : ' · panel input fell too, which fits a passing cloud'}</small></div>}
          {model.grid && <div data-tone={model.grid.peak.value >= (profile.gridWarn || 245) ? 'watch' : undefined}><span><Zap size={13} aria-hidden="true" />Grid voltage peak</span><b>{f(model.grid.peak.value, 0)} V</b><small>{model.grid.count} readings at or above 245 V{model.grid.peak.value >= 245 ? ' · near the inverter limit' : ''}. The street sets this voltage, not your plant. It only costs you energy if output drops while it is high: the inverter backs off near its limit (about 253 V) to protect itself.</small></div>}
          {model.peakTemperature && <div data-tone={model.peakTemperature.value >= 70 ? 'watch' : undefined}><span><Thermometer size={13} aria-hidden="true" />Inverter peak temp</span><b>{f(model.peakTemperature.value, 0)} °C</b><small>at {hhmm(model.peakTemperature.row.timestamp)}</small></div>}
        </div></More>
      )}
    </Card>
  );
}
const acAt = (pts, ts) => (pts.reduce((b, p) => (Math.abs(p[0] - ts) < Math.abs(b[0] - ts) ? p : b), pts[0]) || [0, 0])[1];


/* ---------------------------------------------------- shade tracker (days) */
const COMPASS_POINTS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
const compassName = (deg) => `${COMPASS_POINTS[Math.round((((deg % 360) + 360) % 360) / 45) % 8]} ${Math.round(deg)}°`;

// Would a different direction or tilt give more over a year here? A design estimate from the sunlight model for the roof angle entered
// in Settings (the plant's own few winter weeks cannot say what suits a whole year), kept apart from the data check above.
function RotationCard({ account }) {
  const orientation = useOrientation(account);
  const res = orientation.error ? {} : orientation.data;
  const r = res?.rotation;
  if (!res) return <Card title="Best roof direction" span="2" icon={Compass} subtitle="Would a different direction give more over a year?"><Skeleton h={80} /></Card>;
  if (!r) return <Card title="Best roof direction" span="2" icon={Compass} subtitle="Would a different direction give more over a year?"><p className="pd-foot">Enter the roof direction and tilt in Settings to see whether another direction would give more.</p></Card>;
  const inst = r.installed; const rot = r.bestRotation; const best = r.best;
  const flush = r.mounting === 'flush';
  const wrongAngle = res.verdict === 'mismatch';
  return (
    <Card title="Best roof direction" span="2" icon={Compass} subtitle="Would a different direction give more over a year?">
      <p>Installed: faces <b>{compassName(inst.facingDeg)}</b>, tilted <b>{Math.round(inst.tiltDeg)}°</b>.</p>
      {r.worthSaying ? (
        <>
          {rot.gainPct >= 3 && <p>Turned to face <b>{compassName(rot.facingDeg)}</b> at the same tilt it would give about <b>{f(rot.gainPct, 1)}% more</b> over a typical year.</p>}
          {best.gainPct > rot.gainPct + 1 && <p>The best angle for this location is about <b>{compassName(best.facingDeg)}, {best.tiltDeg}°</b>: about <b>{f(best.gainPct, 1)}% more</b> than now.</p>}
        </>
      ) : (
        <p>The installed direction is within <b>{f(Math.max(rot.gainPct, best.gainPct, 0), 1)}%</b> of the best for this location (the best is about {compassName(best.facingDeg)}, {best.tiltDeg}°), so turning it would not be worth the work. Near the equator the sun is high, so direction matters little on low tilts.</p>
      )}
      {flush && r.worthSaying && <p className="pd-foot">Panels laid flush follow the roof's own slope, so this only applies if they can be re-mounted on a frame.</p>}
      {wrongAngle && <p className="pd-foot" data-tone="watch">The data check above says the entered angle may not match how this plant behaves, so confirm the real direction and tilt before relying on this.</p>}
      <p className="pd-foot">{r.basis} It is not measured on this plant, and it ignores shade and the roof's layout.</p>
    </Card>
  );
}

function ShadeCard({ date, weather, orient, unverified }) {
  const lows = orient?.hourProfile?.lowWindows || [];
  const days = orient?.hourProfile?.days;
  const said = lows.length ? `Likely shade: ${shortfalls(lows)}.` : '';
  const verdict = !orient ? 'Checking the last days against the sunlight model for this roof.'
    : directionSentence(orient) ? `${said} ${directionSentence(orient)}`.trim()
    : lows.length ? said
    : orient.hourProfile?.shadeJudged ? `No sign of shade between 08:00 and 16:00 over the last ${days} finished days.`
    : 'Not enough finished days with clear sky yet to look for shade.';
  return (
    <Card title="Shade and roof" icon={Sunrise} span="2" subtitle={verdict}
      help="Each hour shows what the plant made against what the sun should give this roof. Hours that fall far short even on the better days of the last two weeks are how a fixed shadow behaves. No other plant is used.">
      <RoofSunView orient={orient} weather={weather} date={date} unverified={unverified} />
      {directionSentence(orient) && <p className="pd-foot"><b>What to do:</b> stand on the roof with a phone compass and note the real direction and slope, then correct them in Settings. If the plant belongs to someone else, ask the owner to confirm them. The expected output follows the angle entered, so every verdict gets better once it is right.</p>}
      {lows.length > 0 && !directionSentence(orient) && (
        <p className="pd-foot"><b>What to do:</b> on a sunny day, stand by the panels and look {lookTimes(lows)} for a tree, wall, water tank, antenna or neighbouring building throwing a shadow on them. On a string of panels in series, a shadow on even one panel pulls the whole string down, so a small shadow can cost far more than its size. If you cannot remove the object, ask the installer about moving that panel or adding power optimisers. This is a pointer from the numbers, not proof: confirm it by eye.</p>
      )}
    </Card>
  );
}

/* ------------------------------------------------ the panels: what the sunlight should have given against what was made */
const UNEXPLAINED_MUCH = 0.15; // this share of the day's expected output, unaccounted for, is worth questioning
const gapShare = (d) => (d?.expected > 0 && d.made != null ? (d.other || 0) / d.expected : null);
const shortDay = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });

// Expected is the solar model for this roof; the difference is split into what can be accounted for (stops, daily shade, cloud) and what
// cannot. Only a large unaccounted part on several days points at the panels. Days before the last wash say nothing about them.
function PanelsCard({ data, account, date }) {
  const start = new Date(Date.parse(`${date}T00:00:00Z`) - 6 * 86_400_000).toISOString().slice(0, 10);
  const got = useSavedFirst(`model:${JSON.stringify([[account.id], start, date])}`,
    () => getCompareModel({ accountIds: [account.id], startDate: start, endDate: date }));
  const mine = { days: got.data ? got.data.plants?.[0]?.days || [] : undefined, failed: got.error };
  const day = mine.days?.find((d) => d.date === date);
  // Whether the inverter passes the panels' power on as AC, from the day's own readings.
  const conv = useMemo(() => {
    const shares = (data.rows || []).filter((x) => num(x.pvPower) > 0.5 && num(x.generationPower) != null).map((x) => Math.min(1, x.generationPower / x.pvPower)).sort((a, b) => a - b);
    return shares.length >= 6 ? shares[Math.floor(shares.length / 2)] : null;
  }, [data.rows]);

  const title = 'Are the panels doing their job?';
  const help = 'Expected is what a healthy plant of this size and roof angle should make from the sunlight at its place. What is missing is split into time the plant was stopped, likely shade, likely cloud (the drop beyond what it made at the same hours on its recent clear days), and the part nothing accounts for. Only that last part, large on several days, points at the panels (dirt, a new shadow, a weak panel).';
  if (!mine.days && !mine.failed) return <Card title={title} icon={Zap} span="2" subtitle="Working it out…" help={help}><Skeleton h={120} /></Card>;
  if (!day || day.expected == null || day.made == null || day.expected < 0.5) return null;

  const washed = data.weather?.calibration?.washedOn;
  const earlier = mine.days.filter((d) => d.date < date && gapShare(d) != null && (!washed || d.date >= washed));
  const high = earlier.filter((d) => gapShare(d) > UNEXPLAINED_MUCH).length;
  const persistent = earlier.length >= 3 && high >= Math.ceil(0.6 * earlier.length);
  const bigToday = gapShare(day) > UNEXPLAINED_MUCH;
  const since = washed && washed > mine.days[0].date ? ` since the wash on ${shortDay(washed)}` : '';
  const shaded = day.shade > 0.1 * day.expected;
  const panels = persistent ? `Worth a check: ${high} of the ${earlier.length} days before this${since} had a large shortfall nothing explains. Look for dirt, a shadow or a weak panel.`
    : !bigToday ? (shaded ? 'Apart from that, nothing points at the panels.' : 'Nothing points at the panels.')
      : earlier.length < 3 ? `A large part is unexplained, but there are too few days${since} to say it is the panels.`
        : `A large part is unexplained, but only ${high} of the ${earlier.length} days before this${since} were like that, so it is not clearly the panels.`;
  const verdict = shaded ? `Shade at its usual hours is the main loss: ${f(day.shade, 1)} kWh. ${panels}` : panels;

  const missing = day.expected - day.made;
  const clear = day.clearDays || [];
  const against = clear.length === 1 ? `the same hours on one clear day, ${shortDay(clear[0])}, so this is rough`
    : `the same hours on ${clear.length} clear days, ${shortDay(clear[0] || date)} to ${shortDay(clear.at(-1) || date)}`;
  // Each part with how sure it is and why.
  const parts = [
    { name: 'Power cut, off or silent', v: day.stopped, why: 'It made nothing, or sent no readings, in daylight.' },
    { name: 'Likely shade', v: day.shade, why: 'It is low at these hours day after day. Look at the panels then to be sure.' },
    day.cloud == null ? { name: 'Cloud', v: null, why: 'Cannot be separated: no clear day in the 30 days before, so what it normally makes at those hours is not known. Counted under unexplained.' }
      : { name: 'Likely cloud', v: day.cloud, why: `Its readings looked like less light. Measured against ${against}.${day.shade > 0 ? ' Rougher on a shaded roof.' : ''}` },
    { name: 'Unexplained', v: day.other, why: 'No cause found. It can be dirt, a weak panel, cloud too small to spot, or error in the sunlight estimate.', open: true },
  ].filter((p) => p.v == null || p.v >= 0.05);
  return (
    <Card title={title} icon={Zap} span="2" className="pd-wx" subtitle={verdict} help={help}>
      <p className="pd-gap-head">Should have made <b>{f(day.expected, 1)} kWh</b>{date === todayStr() ? ' by now' : ''}, made <b>{f(day.made, 1)} kWh</b>.</p>
      {missing >= 0.05 ? (
        <dl className="pd-gap" data-tone={persistent ? 'watch' : ''}>
          <div><dt>Missing</dt><dd>{f(missing, 1)} kWh</dd></div>
          {parts.map((p) => <div key={p.name} data-part={p.open ? 'open' : ''}><dt>{p.name}<small>{p.why}</small></dt><dd>{p.v == null ? 'unknown' : `${p.name === 'Likely cloud' ? 'about ' : ''}${f(p.v, 1)} kWh`}</dd></div>)}
          {day.other <= -0.05 && <div><dt>Made up at other times</dt><dd>{f(-day.other, 1)} kWh</dd></div>}
        </dl>
      ) : <p className="pd-gap-head">Nothing is missing.</p>}
      {conv != null && conv < 0.94 && <p className="pd-alert" data-tone="error"><TriangleAlert size={16} aria-hidden="true" /><span>The inverter turns only {f(conv * 100, 1)}% of the panels' power into AC (healthy is about 94–98%).</span></p>}
      <p className="pd-foot">The sunlight comes from a satellite, which can miss small clouds, so a small unexplained part means little.</p>
    </Card>
  );
}

/* ------------------------------------------------ plant's own clear-day benchmark */
// The plant's own best days make the fairest yardstick for a sunny day: same panels, roof and shadows. A stretch where today
// falls well short of them, in hours that were mostly clear, is a real loss (shade, dirt or a fault), not a modelling guess.
function BenchmarkCard({ data, account, device, date }) {
  const [state, setState] = useState({ status: 'idle' });
  useEffect(() => { setState({ status: 'idle' }); }, [account.id, date]);
  const sn = device?.deviceSN;
  const run = async () => {
    setState({ status: 'loading' });
    try { setState({ status: 'done', b: await getClearBenchmark(account.id, sn, date) }); }
    catch (err) { setState({ status: 'error', message: err.message || 'Could not load the benchmark.' }); }
  };
  const { begin } = useMemo(() => solarDateWindow(date), [date]);
  const b = state.b;
  const res = useMemo(() => {
    if (!b?.available || !data.ready) return null;
    const cloudAt = Object.fromEntries((data.weather?.hourly || []).map((r) => [r.hour - 1, r.skyCoverPct ?? r.cloudPct])); // sky hours are labelled by their end; cloud is read from the measured sunlight, not the forecast
    const now = date === todayStr() ? Date.now() : Infinity;
    const rows = data.rows || [];
    const cells = b.bins.map((x) => {
      const from = begin + (x.minute - 7) * 60_000; const to = from + 15 * 60_000;
      if (from > now) return { ...x, actual: null };
      const v = rows.filter((r) => r.timestamp >= from && r.timestamp < to && nonnegative(r.generationPower) != null).map((r) => r.generationPower);
      return { ...x, actual: v.length ? v.reduce((p, q) => p + q, 0) / v.length : null, clear: (cloudAt[Math.floor(x.minute / 60)] ?? 100) <= 50 };
    });
    const live = cells.filter((c) => c.actual != null);
    if (live.length < 6) return null;
    const ratio = live.reduce((p, c) => p + c.actual, 0) / Math.max(0.001, live.reduce((p, c) => p + c.kw, 0));
    // Open-Meteo's cloud figure proved unreliable (95-100% on days the plant made 85% of a clear day), so a day that ran near
    // the plant's best days counts as sunny whatever that figure says.
    const dayClear = ratio >= 0.8;
    const windows = []; let cur = null;
    for (const c of cells) {
      const low = c.actual != null && (c.clear || dayClear) && c.kw >= 0.4 && c.actual < c.kw * 0.85;
      if (low) { if (!cur) { cur = { from: c.minute, to: c.minute, cells: [] }; windows.push(cur); } cur.to = c.minute; cur.cells.push(c); } else cur = null;
    }
    const found = windows.filter((w) => w.cells.length >= 3).map((w) => ({ ...w, lostKwh: w.cells.reduce((p, c) => p + (c.kw - c.actual) * 0.25, 0), pct: (1 - w.cells.reduce((p, c) => p + c.actual, 0) / w.cells.reduce((p, c) => p + c.kw, 0)) * 100 }));
    const clearShare = dayClear ? 1 : live.filter((c) => c.clear).length / live.length;
    return { cells, ratio, found, clearShare };
  }, [b, data.rows, data.weather, data.ready, begin, date]);
  const { groups: stopped, plants: stopPlants } = useDayStops(begin);
  const mm = (m) => `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(Math.round(m % 60)).padStart(2, '0')}`;
  const subtitle = state.status !== 'done' ? 'How today compares with this plant\'s own best days'
    : !b?.available ? (b?.message || 'No benchmark available yet.')
    : !res ? 'Too little of the day to compare yet.'
    : res.clearShare < 0.4 ? `Too dull for a fair test: shade and dirt only show in direct sun. Over the same hours the plant made ${Math.round(res.ratio * 100)}% of its clear-day output, which is mostly the sky.`
    : res.found.length ? `${Math.round(res.ratio * 100)}% of its clear-day output. Short in ${res.found.map((w) => `${mm(w.from - 7)}–${mm(w.to + 8)}`).join(', ')}.`
    : `${Math.round(res.ratio * 100)}% of its clear-day output, with no stretch standing out as short.`;
  return (
    <Card title="Against this plant's best days" icon={Gauge} span="2" subtitle={subtitle}
      help={`The plant's own best days are the fairest yardstick for a sunny day: same panels, same roof, same shadows. Best days are chosen by capacity utilisation factor (CUF): a day's energy divided by the panel size times 24 hours. In Tamil Nadu a clear day is about ${Math.round((b?.cuf || 0.205) * 100)}%, which is about 18 kWh for a 3.66 kWp plant, so the cut-off scales with plant size. The line is their typical output at each time of day and the band is how much they vary. A stretch where today falls well short in hours that were mostly clear is a real loss, not a guess.`}>
      {state.status === 'idle' && <button className="pd-load" onClick={run}>Compare with its best days</button>}
      {state.status === 'loading' && <Skeleton h={220} />}
      {state.status === 'error' && <p className="pd-foot">{state.message} <button className="pd-load" onClick={run}>Try again</button></p>}
      {state.status === 'done' && b?.available && res && (
        <>
          <Chart height={240} label="Output against the plant's clear-day benchmark" deps={[res, begin, stopPlants]} build={(t) => {
            const ax = axisTheme(t);
            const ts = (m) => begin + m * 60_000;
            return {
              grid: { left: 38, right: 10, top: 14, bottom: 26 },
              tooltip: { trigger: 'axis', formatter: (ps) => { const m = Math.round((ps[0].value[0] - begin) / 60_000); const c = res.cells.find((x) => x.minute === m); return `<b>${mm(m)}</b><br/>Today ${c?.actual != null ? c.actual.toFixed(2) + ' kW' : '–'}<br/>Best days ${c ? c.kw.toFixed(2) : '–'} kW`; } },
              xAxis: fitTimeAxis(t, begin, (res.cells || []).filter((c) => c.actual != null && c.actual > 0.02).map((c) => ts(c.minute))),
              yAxis: { type: 'value', min: 0, name: 'kW', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
              series: [
                { name: 'low', type: 'line', stack: 'band', data: res.cells.map((c) => [ts(c.minute), c.lo]), showSymbol: false, lineStyle: { opacity: 0 }, silent: true, z: 0 },
                { name: 'band', type: 'line', stack: 'band', data: res.cells.map((c) => [ts(c.minute), Math.max(0, c.hi - c.lo)]), showSymbol: false, lineStyle: { opacity: 0 }, areaStyle: { color: t.muted, opacity: 0.18 }, silent: true, z: 0 },
                { name: 'Best days', type: 'line', data: res.cells.map((c) => [ts(c.minute), c.kw]), showSymbol: false, smooth: 0.2, lineStyle: { width: 1.6, color: t.muted, type: 'dashed' }, z: 1 },
                { name: 'Today', type: 'line', data: res.cells.filter((c) => c.actual != null).map((c) => [ts(c.minute), c.actual]), showSymbol: false, smooth: 0.2, lineStyle: { width: 2.4, color: t.accent }, z: 3,
                  markArea: { silent: true, itemStyle: { color: 'rgba(239,68,68,.16)' }, data: res.found.map((w) => [{ xAxis: ts(w.from - 7) }, { xAxis: ts(w.to + 8) }]) } },
                stopSeries(t, stopped),
              ],
            };
          }} />
          {res.found.length > 0 && (
            <ul className="pd-bench">{res.found.map((w) => <li key={w.from}><b>{mm(w.from - 7)}–{mm(w.to + 8)}</b> was {Math.round(w.pct)}% under its best days in clear sky, about {f(w.lostKwh, 2)} kWh lost.</li>)}</ul>
          )}
          <p className="pd-foot">Compared with {b.days.length} of the plant's own clear days (above {f(b.cutoffKwh, 1)} kWh, {Math.round(b.cuf * 100)}% CUF scaled to {f(b.kwp, 2)} kWp), most recent {b.days.at(-1)}. The shaded band is how much those days varied.{b.seasonAdjusted ? ' Their curve is shifted to the sun on this date, so a later sunrise is not counted as a loss.' : (Date.parse(`${date}T00:00:00Z`) - Date.parse(`${b.days.at(-1)}T00:00:00Z`)) / 86_400_000 > 21 ? ' Those days are over three weeks old and the sun has moved since: set the plant location so they can be adjusted.' : ''}{res.found.length ? ' If the same stretch is red on several sunny days, it is a fixed shadow.' : ''}</p>
        </>
      )}
      {state.status === 'done' && b?.available && !res && <p className="pd-foot">Too little of the day to compare yet.</p>}
    </Card>
  );
}

/* ------------------------------------------------- inverter heat vs output */
function HeatCard({ data, date }) {
  const { begin, end } = useMemo(() => solarDateWindow(date), [date]);
  const pts = useMemo(() => (data.rows || []).filter((r) => r.timestamp >= begin && r.timestamp < end).map((r) => {
    const temp = num(r.invTemperation); const pv = num(r.pvPower); const ac = num(r.generationPower);
    return temp > 0 && pv > 0.5 && ac != null ? { temp, eff: Math.min(100, (ac / pv) * 100), ac, pv } : null;
  }).filter(Boolean), [data.rows, begin, end]);
  // Inverters convert less efficiently at low load, and the morning is both cool and low-load. Judge heat only at 1 kW and above.
  const loaded = useMemo(() => pts.filter((p) => p.pv >= 1), [pts]);
  if (!data.ready || loaded.length < 12) return null;
  const mean = (a) => a.reduce((x, y) => x + y.eff, 0) / a.length;
  const tmin = Math.min(...loaded.map((p) => p.temp)); const tmax = Math.max(...loaded.map((p) => p.temp));
  const cool = loaded.filter((p) => p.temp <= tmin + (tmax - tmin) / 3); const hot = loaded.filter((p) => p.temp >= tmax - (tmax - tmin) / 3);
  const have = tmax - tmin >= 8 && cool.length >= 5 && hot.length >= 5;
  const drop = have ? mean(cool) - mean(hot) : null;
  // Shown only when heat is costing output: a flat cloud of dots says nothing anyone can act on.
  if (!(drop > 2)) return null;
  const verdict = `Conversion falls from ${mean(cool).toFixed(1)}% when cool to ${mean(hot).toFixed(1)}% when hot (${Math.round(tmax)} °C): heat is costing about ${drop.toFixed(1)} points. Give the inverter shade and airflow.`;
  return (
    <Card title="Inverter heat vs conversion" span="2" icon={Thermometer} subtitle={verdict}
      help="Each dot is one reading: the inverter's temperature against how much of the panel power it turned into AC. Inverters lose a little more as they heat up and, when very hot, cut their output to protect themselves. A line that slopes down to the right means heat is hurting; a flat line means it is not.">
      <Chart height={200} label="Inverter temperature against conversion efficiency" deps={[loaded]} build={(t) => {
        const ax = axisTheme(t);
        return {
          grid: { left: 40, right: 12, top: 12, bottom: 32 },
          tooltip: { formatter: (p) => `${Math.round(p.value[0])} °C · ${p.value[1].toFixed(1)}% converted` },
          xAxis: { type: 'value', name: '°C', nameLocation: 'middle', nameGap: 20, nameTextStyle: { color: t.muted, fontSize: 11 }, min: (v) => Math.floor(v.min - 2), ...ax.y, splitLine: { show: false } },
          yAxis: { type: 'value', name: '% converted', nameTextStyle: { color: t.muted, fontSize: 11, align: 'left' }, min: (v) => Math.max(0, Math.floor(v.min - 2)), max: 100, ...ax.y },
          series: [{ type: 'scatter', symbolSize: 5, itemStyle: { color: t.accent, opacity: 0.6 }, data: loaded.map((p) => [p.temp, p.eff]) }],
        };
      }} />
    </Card>
  );
}

/* ------------------------------------------------ the day against the sun */
const skyChip = (pct) => (pct == null ? null : pct < 20 ? 'Clear sky' : pct < 50 ? 'Some cloud' : pct < 80 ? 'Mostly cloudy' : 'Overcast');

// The same clock hours on this day and the one before, in words: how much more or less was made, and whether the sun explains it.
function SameHours({ match: m, pacing: p, isToday }) {
  if (!m) return null;
  const [now, before] = isToday ? ['Today', 'Yesterday'] : ['This day', 'Day before'];
  const max = Math.max(m.todayKwh, m.yesterdayKwh, 0.001);
  const diff = m.yesterdayKwh >= 0.05 ? Math.round((m.todayKwh / m.yesterdayKwh - 1) * 100) : null;
  const sun = p?.yesterdayExpected > 0.05 && p.todayExpected != null ? Math.round((p.todayExpected / p.yesterdayExpected - 1) * 100) : null;
  const made = diff == null ? null : Math.abs(diff) < 5 ? 'About the same' : `${Math.abs(diff)}% ${diff < 0 ? 'less' : 'more'}`;
  const why = sun == null ? '' : Math.abs(sun) < 10 ? ', under much the same sun' : `, with ${Math.abs(sun)}% ${sun < 0 ? 'less' : 'more'} sunlight`;
  return (
    <div className="pd-day-prev">
      <p className="pd-day-label">Same hours {isToday ? 'yesterday' : 'the day before'} <small>{hhmm(m.first)} to {hhmm(m.last)}</small></p>
      {made && <p className="pd-day-say">{made}{isToday ? ' today' : ' on this day'}{why}</p>}
      <div className="pd-pace">
        {[[now, m.todayKwh], [before, m.yesterdayKwh]].map(([l, v], i) => (
          <div key={l}><span>{l}</span><div className="pd-track thin"><i style={{ width: `${v / max * 100}%` }} data-alt={i === 1 ? 'before' : undefined} /></div><strong>{f(v, 2)} kWh</strong></div>
        ))}
      </div>
    </div>
  );
}

function SunDayCard({ data, isToday = true, dayKwh = null, today = false }) {
  const weather = data.ready ? data.weather : undefined;
  const title = today ? 'Today against yesterday' : 'The day against the sun';
  if (!data.ready) return <Card title={title} icon={CloudSun}><Skeleton h={260} /></Card>;
  const w = weather?.available ? weather : null;
  const hours = (w?.hourly || []).filter((h) => h.irradianceWm2 != null);
  // The model's 'expected' is what THIS plant usually makes in this sunlight; a healthy plant of its size is scaled up from it (as in the top card).
  const scale = w?.referencePrFactor > 0 && w?.expectedPrFactor > 0 ? Math.max(0.3, w.expectedPrFactor / w.referencePrFactor) : 1;
  const usual = w?.expectedAcKwh ?? null;
  const healthy = usual != null ? usual / scale : null;
  const pct = w?.actualVsExpectedPct != null ? w.actualVsExpectedPct * scale : null;
  const made = dayKwh ?? w?.actualAcKwh ?? null;
  const own = w?.calibrationDays >= 3 && scale < 0.95;
  const chips = w ? [skyChip(w.meanSkyCoverPct ?? w.meanCloudPct), w.meanTempC != null ? `${f(w.meanTempC, 0)} °C` : null, w.tiltedPlane ? w.siteProfile?.facingLabel && `Faces ${w.siteProfile.facingLabel.replace(/^Faces /, '')}` : 'Flat-ground sunlight'].filter(Boolean) : [];
  const figures = w ? [['Peak sunlight', w.peakWm2, 'W/m²', 0], ['Sun energy', w.daytimeIrradiationKwhM2, 'kWh/m²', 1], ['Cloud cover', w.meanSkyCoverPct ?? w.meanCloudPct, '%', 0]].filter((x) => x[1] != null) : [];
  return (
    <Card title={title} icon={CloudSun} className="pd-wx pd-day" subtitle={today ? 'The same clock hours, and whether the sun was different' : 'From satellite-measured sunlight'} help={today ? 'Compares exactly the same clock hours today and yesterday, and says whether the sunlight was different. How today stands against the sunlight model is in the card at the top.' : 'A healthy plant is what the sunlight at this plant\'s own place should give panels of this size. The bar shows how much of that was made. The second part compares exactly the same clock hours on the day before, and says whether the sunlight was different.'}>
      {!w && (data.failed?.includes('weather') ? <Retry what="sunlight data" onRetry={data.reload} /> : <Empty>Sunlight data is not available. Set the plant location in Settings.</Empty>)}
      {!today && w && pct != null && healthy > 0 && (
        <div>
          <p className="pd-day-big"><b>{f(pct, 0)}%</b> of what a healthy plant would make</p>
          <div className="pd-track pd-day-bar"><i style={{ width: `${Math.min(100, pct)}%` }} /></div>
          <div className="pd-day-ends"><span>Made {made != null ? `${f(made, 1)} kWh` : 'not known'}</span><span>Healthy plant {f(healthy, 1)} kWh</span></div>
          {own && <p className="pd-day-note">This plant usually makes about {f(usual, 1)} kWh in this much sunlight.</p>}
        </div>
      )}
      {!today && w && pct == null && <p className="pd-day-note">{made != null ? `Made ${f(made, 1)} kWh. ` : ''}Too little sunlight yet to judge it.</p>}
      {weather?.bifacial?.meanGainPct > 0 && weather.calibrationDays >= 7 && weather.referencePrFactor > 0 && weather.expectedPrFactor / weather.referencePrFactor < 0.8 && (
        <p className="pd-formula" data-tone="watch"><b>No extra gain is showing.</b> Even with the white-roof gain counted, this plant makes only {f((weather.expectedPrFactor / weather.referencePrFactor) * 100, 0)}% of what the sunlight model gives a healthy plant. Either the panels are not bifacial (then take the white roof off in Settings), or something else is costing output, such as shade or dirt.</p>
      )}
      <SameHours match={data.match} pacing={data.pacing} isToday={isToday} />
      {chips.length > 0 && <ul className="pd-day-chips">{chips.map((c) => <li key={c}>{c}</li>)}</ul>}
      {w && (
        <More label="How the sunlight figure is worked out" defaultOpen={false}>
          <dl className="pd-stats compact" style={{ '--c': 3 }}>{figures.map(([l, v, u, d]) => <div key={l}><dt>{l}</dt><dd>{f(v, d)}<small>{u}</small></dd></div>)}</dl>
          {weather.dcCapacityKwp > 0 && weather.expectedPrFactor != null && weather.daytimeIrradiationKwhM2 > 0 && (
        <p className="pd-formula"><b>How expected is worked out:</b> {f(weather.dcCapacityKwp, 2)} kWp × {f(weather.daytimeIrradiationKwhM2, 2)} kWh/m² of sunlight × {f(weather.expectedPrFactor * 100, 0)}% ({weather.calibrationDays >= 3 ? `your own clean-panel days, ${weather.calibrationDays} used` : (weather.referencePrFactor && Math.abs(weather.referencePrFactor - weather.expectedPrFactor) < 0.0005 ? 'what the sunlight model gives a healthy plant, until your plant has enough clean days of its own' : 'a typical clean-panel value, until your plant has enough clean days')}).</p>
      )}
          {weather.bifacial && (
        <p className="pd-foot">{weather.bifacial.meanGainPct != null
          ? <>Bifacial panels: a white roof under a frame adds about <b>{f(weather.bifacial.meanGainPct, 1)}%</b> to the sunlight counted here. That figure was measured, not assumed: one white roof against two frame roofs about 1 km away with the same sunlight on the panels (so far a single white roof, so treat it as a first estimate).</>
          : <>Bifacial panels: no rear-side gain is counted for this plant. The only gain measured so far is for a white roof under a raised frame (about 8% more than an ordinary roof); nothing was measured for other roofs, so none is assumed. A plant's own steady rear gain is already inside its efficiency.</>}</p>
      )}
          {weather.solarCorrelationR != null && (
        <p className="pd-formula" data-tone={weather.solarCorrelationR >= 0.9 ? 'good' : 'watch'}><b>Is the sunlight data right?</b> {weather.solarCorrelationR >= 0.9 ? `Yes, it rises and falls with your inverter closely (match ${f(weather.solarCorrelationR, 2)} out of 1).` : `Only a loose match with your inverter (${f(weather.solarCorrelationR, 2)} out of 1): the sky model may be off here, or shade is shaping your output.`}</p>
      )}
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
              { name: 'Cloud %', type: 'line', yAxisIndex: 1, data: hours.map((h) => ('skyCoverPct' in h ? h.skyCoverPct : h.cloudPct)), showSymbol: false, smooth: true, connectNulls: false, lineStyle: { width: 1.5, color: VIOLET, type: 'dashed' } },
            ],
          };
        }} />
      )}
      {skyWords(hours) && <p className="pd-formula"><b>The sky today:</b> {skyWords(hours)}.</p>}
      <div className="pd-legend static"><span><i style={{ background: 'var(--solar-accent)' }} />Sunlight on panels (W/m²)</span><span><i style={{ background: VIOLET }} />Share of sunlight blocked by cloud (%): 0 is clear, 100 is dark</span></div>
      <p className="pd-foot">Gold bars are the sunlight that reached the panels each hour. The dashed line is how much of the possible sunlight was blocked: 0% is a clear sky, 100% is dark. It is left blank when the sun is too low to tell. A tall bar with the line near 0 is a clear, sunny hour.</p>
      <p className="pd-foot">{weather.prBasisNote || 'Expected output comes from measured sunlight at your plant.'}</p>
        </More>
      )}
    </Card>
  );
}

/* ----------------------------------------------------------- day parts */
function PartsCard({ weather, loading, isToday = true }) {
  if (loading) return <Card title="Morning, midday, afternoon" icon={SunMedium}><Skeleton h={170} /></Card>;
  const list = (weather?.timeOfDay || []).filter((p) => p.vsExpectedPct != null && p.samples >= 12);
  if (list.length < 2) return null;
  return (
    <Card title="Morning, midday, afternoon" icon={SunMedium} className="pd-wx" subtitle="Real output against a healthy plant in the sunlight model" help="Each bar is real power divided by what the sunlight model gives a healthy plant of this size in that part of the day. 100% (the tick) means the plant matches the model. A bar far above 100% in the morning suggests the panels face more east than configured; far above in the afternoon suggests more west; a bar far below 100% usually means shade at those hours.">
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
  const [y, m, d] = date.split('-').map(Number);
  const dipped = stopNote(useDayStops(solarDateWindow(date).begin).groups);
  const report = useSavedFirst(`report:${account.id}|${dim}|${date}`, () => getDeviceReport(account.id, device.deviceSN, dim, { year: y, month: m, day: d }));
  const r = report.error ? null : report.data;
  const raw = r?.data?.find((s) => s.variable === 'generation')?.values;
  const [cy, cm, cd, ch] = toSolarDatetimeInput(new Date()).split(/[-T:]/).map(Number);
  const slots = !Array.isArray(raw) ? 0 : dim === 'day' && cy === r.year && cm === r.month && cd === r.day ? ch + 1 : dim === 'month' && cy === r.year && cm === r.month ? cd : dim === 'year' && cy === r.year ? cm : raw.length;
  const values = Array.isArray(raw) ? raw.slice(0, slots).map(nonnegative) : [];
  // The inverter's hourly report adds up to 7-10% less than its own daily total on every day, finished or not (not a lag), so the bars
  // are scaled by one factor to match the day's total shown beside them. Beyond 20% apart something else is wrong: show the bars as they are.
  const reported = values.reduce((s, v) => s + (v ?? 0), 0);
  const scaleBy = dim === 'day' && dayKwh != null && reported > 0 ? dayKwh / reported : 1;
  const scaled = scaleBy > 1.03 && scaleBy <= 1.2;
  if (scaled) values.forEach((v, i) => { if (v != null) values[i] = v * scaleBy; });
  const total = values.reduce((s, v) => s + (v ?? 0), 0);
  const mon = (i) => new Intl.DateTimeFormat('en-IN', { month: 'short', timeZone: 'UTC' }).format(Date.UTC(2020, i, 1));
  const labels = values.map((_, i) => (dim === 'day' ? `${String(i).padStart(2, '0')}` : dim === 'month' ? `${i + 1}` : mon(i)));
  const best = values.reduce((b, v, i) => (v != null && (b == null || v > values[b]) ? i : b), null);
  // Hourly bars: skip the dark hours so the day fills the width.
  const firstOn = dim === 'day' ? values.findIndex((v) => v != null && v > 0) : -1;
  const lastOn = dim === 'day' ? values.reduce((l, v, i) => (v != null && v > 0 ? i : l), -1) : -1;
  const lo = firstOn >= 0 ? Math.max(0, firstOn - 1) : 0;
  const hi = firstOn >= 0 ? Math.min(values.length, lastOn + 2) : values.length;
  const shownValues = values.slice(lo, hi);
  const shownLabels = labels.slice(lo, hi);
  const nonzero = values.filter((v) => v != null && v > 0);
  const avg = nonzero.length > 2 ? nonzero.reduce((a, b2) => a + b2, 0) / nonzero.length : null;
  return (
    <Card title="Energy generated" icon={CalendarClock} subtitle="From the inverter's own energy report" help="Bars are the energy the inverter reports for each hour, day or month. The brightest bar is the best period and the dashed line is the average of the non-zero periods. Use Daily to see the month and Monthly to see the year." aside={<Segmented label="Energy range" value={dim} onChange={setDim} options={[['day', 'Hourly'], ['month', 'Daily'], ['year', 'Monthly']]} />}>
      {r === undefined ? <Skeleton h={220} /> : !values.some((v) => v != null) ? <Empty>No report data for this period yet.</Empty> : (
        <>
          <p className="pd-kpi"><b>{f(dim === 'day' && dayKwh != null ? dayKwh : total, 1)}</b> kWh{best != null && <small> · best {dim === 'day' ? `${labels[best]}:00` : labels[best]} with {f(values[best], 1)} kWh</small>}{dim === 'day' && dayKwh != null && Math.abs(dayKwh - total) >= 0.3 && <small title="The hourly bars are rounded and run a little low; the day total comes from the inverter's daily counter."> · bars add to {f(total, 1)}</small>}{scaled && <small title="The inverter's hourly report adds up to a few percent below its own daily total every day."> · bars scaled up {Math.round((scaleBy - 1) * 100)}% to match the day total</small>}</p>
          <Chart height={220} label="Energy bars" deps={[values, dim, lo, hi]} build={(t) => {
            const ax = axisTheme(t);
            return {
              grid: { left: 34, right: 6, top: 14, bottom: shownValues.length > 14 ? 40 : 22 },
              tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? 'No data' : `${f(v, 2)} kWh`) },
              xAxis: { type: 'category', data: shownLabels, ...ax.x },
              yAxis: { type: 'value', ...ax.y },
              dataZoom: shownValues.length > 14 ? zoom(t) : undefined,
              series: [{ name: 'Energy', type: 'bar', data: shownValues.map((v, i) => ({ value: v, itemStyle: { color: i + lo === best ? t.accent : `${t.accent}99`, borderRadius: [5, 5, 0, 0] } })), barMaxWidth: 26,
                markLine: avg ? { symbol: 'none', silent: true, label: { formatter: `avg ${avg.toFixed(1)}`, color: t.muted, fontSize: 10 }, lineStyle: { color: t.muted, type: 'dashed' }, data: [{ yAxis: avg }] } : undefined }],
            };
          }} />
          {dim === 'day' && dipped && <p className="pd-foot">Some hours are lower for this: {dipped}.</p>}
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
  const { groups: stopped, plants: stopPlants } = useDayStops(begin);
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
      <Chart height={270} label="Electrical history" deps={[dayRows, active, begin, stopPlants]} build={(t) => {
        const ax = axisTheme(t);
        const units = [...new Set(series.map((s) => s[2]))];
        return {
          color: palette,
          grid: { left: 40, right: units.length > 1 ? 40 : 8, top: 18, bottom: 40 },
          dataZoom: zoom(t),
          tooltip: { trigger: 'axis', formatter: (ps) => `<b>${hhmm(ps[0].value[0])}</b><br/>${ps.map((p) => `${p.marker} ${p.seriesName} <b>${f(p.value[1], 2)}</b>`).join('<br/>')}` },
          xAxis: fitTimeAxis(t, begin, dayRows.filter((r) => nonnegative(r.generationPower) > 0.02).map((r) => r.timestamp)),
          yAxis: units.map((u, i) => ({ type: 'value', scale: true, ...ax.y, position: i ? 'right' : 'left', splitLine: i ? { show: false } : ax.y.splitLine, name: u, nameTextStyle: { color: t.muted, fontSize: 11 } })),
          series: [...series.map(([name, key, unit]) => ({
            name, type: 'line', yAxisIndex: units.indexOf(unit), showSymbol: false, smooth: 0.2, lineStyle: { width: 1.8 },
            data: dayRows.filter((r) => nonnegative(r[key]) > 0).map((r) => [r.timestamp, r[key]]),
          })), stopSeries(t, active === 'pv' ? stopped : stopsOnly(stopped))],
        };
      }} />
      <div className="pd-legend static">{series.map(([name, key, unit], i) => { const last = nonnegative(latest?.[key]); return <span key={name}><i style={{ background: palette[i % palette.length] }} />{name}{last != null && <em>{f(last, unit === 'Hz' ? 2 : 1)} {unit}</em>}</span>; })}</div></More>
    </Card>
  );
}

/* -------------------------------------------------------------- weather */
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
  const owDone = ow && !ow.pending && (ow.afterDays >= MIN_AFTER_DAYS || (ow.clear && ow.afterDays >= EARLY_AFTER_DAYS));
  const washedEv = m?.verdict === 'washed' ? (owDone
    ? (ow.clear && ow.jumpPct >= 3
      ? { tone: 'good', chip: 'Wash worked', text: `Since the wash on ${m.washDate}, output is ${Math.round(ow.jumpPct)}% above where it stood against ${ow.peer}, whose usual swing is only ±${ow.noisePct.toFixed(1)}%. That gain is consistent with the dust that came off.${ow.preliminary ? ` Preliminary: only ${ow.afterDays} full days since the wash.` : ''}` }
      : { tone: 'info', chip: 'No gain measured', text: `Since the wash on ${m.washDate}, output against ${ow.peer} is ${ow.jumpPct >= 0 ? '+' : ''}${Math.round(ow.jumpPct)}% (its usual swing is ±${ow.noisePct.toFixed(1)}%), over ${ow.afterDays} full day${ow.afterDays > 1 ? 's' : ''}. Washing changed nothing we can measure so far, so the earlier low reading was probably not dust. It likely came from the sunlight model, the roof direction setting or shade. A few more clear days will confirm.` })
    : { tone: 'info', chip: 'Washed, measuring', text: `Washed on ${m.washDate}. We need ${MIN_AFTER_DAYS} full days after the wash to measure its effect against a nearby plant${ow && !ow.pending ? ` (${ow.afterDays} so far)` : ''}, because one day is as much weather as dust. Check back in a couple of days.` }) : null;
  const sv = data.soil?.server;
  const ev = washedEv ? washedEv
    : sv?.cleanRecommended && sv.lastWashDate == null ? { tone: sv.decayFromPeakPct != null && sv.decayFromPeakPct <= -10 ? 'issue' : 'watch', chip: 'Worth washing', text: sv.recommendationText }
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
          ) : (data.failed?.includes('cleaning') ? <Retry what="daily history" onRetry={data.reload} /> : <Empty>{data.weatherAvailable === false ? 'The weather service is not answering right now (its free daily limit may be used up), so the performance ratio cannot be worked out. It comes back when the service does; the energy chart below does not need it.' : 'Not enough clear days to compute PR yet.'}</Empty>)}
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
  const d = device.detail || {};
  const q = account.apiQuota;
  const meta = account.siteMeta;
  const rows = [
    ['Inverter', [device.deviceType, d.productType].filter(Boolean).join(' · '), Cpu],
    ['Rated output', d.capacity ? `${d.capacity} kW AC` : null, Zap],
    ['Panels', meta?.panelCount && meta?.panelWatts ? `${meta.panelCount} × ${meta.panelWatts} W = ${f((meta.panelCount * meta.panelWatts) / 1000, 2)} kWp` : account.dcCapacityKwp ? `${account.dcCapacityKwp} kWp (${account.dcCapacitySource === 'foxcloud' ? 'from FoxCloud' : 'configured'})` : null, Sun],
    ['Array direction', meta?.facingCardinal ? `${meta.facingCardinal}${meta.facingDeg != null ? ` ${Math.round(meta.facingDeg)}°` : ''}${meta.tiltDeg != null ? ` · tilt ${Math.round(meta.tiltDeg)}°` : ''}` : 'not set', Compass],
    ['Connection', `${device.status === 1 ? 'online' : sun && Date.now() > sun.sunset ? 'idle after sunset' : 'offline'}${account.wifi?.firmware ? ` · logger fw ${account.wifi.firmware}` : ''}`, Wifi],
    ['Wi-Fi network', account.wifi?.name, Wifi],
    ['Wi-Fi signal', signalText(account.wifi?.signalDbm), Wifi],
    ['Logger address', account.wifi?.ip ? `${account.wifi.ip}${account.wifi.gateway ? ` · router ${account.wifi.gateway}` : ''}` : null, Info],
    ['Last reading', device.lastUpdateTime ? device.lastUpdateTime.slice(0, 16).replace('T', ' ') + ' IST' : null, Clock],
    ['This month', f(account.totals?.monthGeneration, 0) != null && account.totals?.monthGeneration != null ? `${f(account.totals.monthGeneration, 0)} kWh` : null, CalendarDays],
    ['Lifetime', account.totals?.cumulativeGeneration != null ? `${f(account.totals.cumulativeGeneration, 0)} kWh` : null, History],
    ['Installed', account.plant?.createDate ? account.plant.createDate.slice(0, 10) : null, CalendarClock],
    ['Data allowance', q?.total && q.remaining != null ? `${q.remaining.toLocaleString('en-IN')} of ${q.total.toLocaleString('en-IN')} API calls left today` : null, Activity],
    ['Sun', sun ? `${clock(sun.sunrise)} to ${clock(sun.sunset)} · ${f(sun.dayLengthH, 1)} h` : null, Sunrise],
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
export default function PlantDashboard({ account, onOpenCompare, onOpenSettings, otherCount, settings, peerIds = [], peers = [], openRefs = [] }) {
  const device = account.devices?.[0];
  // A refresh keeps the day being viewed (per browser tab); a new tab or a new day starts on today.
  const [date, setDateRaw] = useState(() => { const d = sessionStorage.getItem('solar-date-v1'); return d && /^\d{4}-\d{2}-\d{2}$/.test(d) && d <= todayStr() ? d : todayStr(); });
  const setDate = useCallback((d) => { setDateRaw(d); try { sessionStorage.setItem('solar-date-v1', d); } catch { /* storage may be blocked */ } }, []);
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
  const silent = isToday && !account.staleReading ? silentSince(device?.lastUpdateTime || data.rows?.at(-1)?.timestamp, sunNow, device?.status != null && device.status !== 1) : null;
  const lean = null; // the old neighbour comparison is gone; the roof-angle check below covers the direction question
  const dayBefore = (n) => new Date(Date.parse(`${date}T00:00:00Z`) - n * DAY).toISOString().slice(0, 10);
  const stops = useStops([account.id], dayBefore(3), date, isToday ? data.rows?.at(-1)?.timestamp || 0 : 0);
  // This plant's expected line for the day and, today, its likely finish; asked again when a new reading arrives.
  const plantDay = useSavedFirst(device ? `line:${account.id}:${date}` : null, () => getDayForecast(account.id, date), isToday ? device?.lastUpdateTime : 0).data || null;
  // The plant against ITS OWN roof's sunlight model, hour by hour (the server keeps it for an hour).
  const orient = useOrientation(account).data || null;
  const insights = useMemo(() => (data.ready && data.extraReady ? buildInsights({ account, flow, device, profile, diagnosis, isToday: inProgress, date, lean, orient, ...data }) : null), [inProgress, data, account, flow, profile, diagnosis, isToday, lean, orient]);
  // A silent inverter cannot be 'running well'.
  const v = silent ? { tone: 'watch', text: device?.status != null && device.status !== 1 ? 'Offline' : 'No readings' } : insights ? verdict(insights, diagnosis) : null;
  // One figure for the day's energy, shown wherever a card needs it: the inverter's own daily counter (today) or the saved day total.
  const settled = data.ready && date !== todayStr() ? pastDayTotal(data, date) : null;
  const dayKwhTotal = (date === todayStr() ? num(account.totals?.todayGeneration) : null) ?? (settled?.behind ? settled.kwh : (data.series || []).find((r) => r.date === date)?.kwh ?? null);
  const confidence = useMemo(() => (data.ready && data.extraReady ? plantConfidence({ account, weather: data.weather, series: data.series, orient }) : null), [data.ready, data.extraReady, account, data.weather, data.series, orient]);
  const active = useMemo(() => {
    const { begin, end } = solarDateWindow(date);
    const on = (data.rows || []).filter((r) => r.timestamp >= begin && r.timestamp < end && nonnegative(r.generationPower) > 0.02);
    return { first: on[0]?.timestamp, last: on.at(-1)?.timestamp };
  }, [data.rows, date]);
  // Expected output at the moment shown in the flow card (now, or the day's peak on a past date).
  const expectedNow = useMemo(() => {
    const w = data.weather;
    const pts = (w?.expectedSeries?.length ? w.expectedSeries : w?.hourly || []).filter((r) => r.expectedKw != null && (r.isoTime || r.isoHour))
      .map((r) => [modelMs(r), r.expectedKw]);
    if (!pts.length) return null;
    const at = isToday ? Date.now() : peakRow?.timestamp;
    if (!at) return null;
    // Between two model points, read the line joining them rather than jumping to whichever is nearer.
    const before = pts.filter((p) => p[0] <= at).at(-1); const after = pts.find((p) => p[0] > at);
    if (before && after && after[0] - before[0] <= 3_600_000) return before[1] + ((after[1] - before[1]) * (at - before[0])) / (after[0] - before[0]);
    const near = before && (!after || at - before[0] <= after[0] - at) ? before : after;
    return near && Math.abs(near[0] - at) <= 1_800_000 ? near[1] : null;
  }, [data.weather, isToday, peakRow]);
  const partsVisible = !data.ready || (data.weather?.timeOfDay || []).filter((p) => p.vsExpectedPct != null && p.samples >= 12).length >= 2;
  const rowCount = 2 + (partsVisible ? 1 : 0);
  if (!device) return <Empty>{account.error || 'No inverter data for this plant yet.'}</Empty>;
  return (
    <div className="pd" data-stale-sun={data.weather?.stale ? '' : undefined} data-saved={data.savedAt ? '' : undefined} data-updating={account.updating || data.busy ? '' : undefined}>
      <Header account={account} date={date} setDate={setDate} v={v} conf={confidence} />
      {data.ready && account.siteMeta?.latitude != null && !data.weather?.available && (
        <p className="pd-banner" role="status"><TriangleAlert size={15} aria-hidden="true" /> {/429|limit|exceed/i.test(String(data.weather?.error || '')) ? "Open-Meteo's free request limit has been reached (this is the sunlight service, not your inverter or FoxESS). It resets about 05:30 IST." : data.weather?.error ? 'Open-Meteo could not be reached (a network or service problem on its side, not your inverter or FoxESS).' : 'Sunlight data has not arrived yet.'} Until it returns, expected output, performance ratio and the clean-panel baseline cannot be worked out. Your real readings are unaffected. <button onClick={data.reload}>Try again</button></p>
      )}
      {data.savedAt && <p className="pd-saved" role="status">Showing what you saw at {savedTime(data.savedAt)}. {account.staleReading?.source === 'server' ? 'It could not be updated.' : 'Updating now.'}</p>}
      {data.ready && data.weather?.stale && (
        <p className="pd-banner" role="status"><TriangleAlert size={15} aria-hidden="true" /> Sunlight data is old{data.weather.asOf ? ` (last received ${new Date(data.weather.asOf * 1000).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })} IST)` : ''}, because Open-Meteo is not answering right now. Expected output and the cards that depend on sunlight are dimmed and may be out of date. Your real readings are live. <button onClick={data.reload}>Try again</button></p>
      )}
      <PlantStops.Provider value={stops}>
      <div className="pd-grid">
        <Hero account={account} data={full} date={date} settings={settings} sunset={profile.sun?.(date)?.sunset} silent={silent} plantDay={plantDay} />
        <PowerCard data={full} date={date} profile={profile} meta={account.siteMeta} silent={silent} plantDay={plantDay} />
        <PanelsCard data={full} account={account} date={date} />
        <BenchmarkCard data={full} account={account} device={device} date={date} />
        <IssuesCard insights={insights} diagnosis={diagnosis} onOpenSettings={onOpenSettings} rows={data.rows} date={date} profile={profile} weather={data.weather} orient={orient} provisional={!!confidence?.provisional} silent={silent} />
        {!silent && <FlowCard flow={flow} device={device} account={account} profile={profile} date={date} expectedKw={expectedNow != null && data.weather?.referencePrFactor > 0 && data.weather?.expectedPrFactor > 0 ? expectedNow * data.weather.referencePrFactor / data.weather.expectedPrFactor : expectedNow} active={active} />}
        <Section title="How the day compares" note="Against the sunlight model and the day before" />
        <div className="pd-row" data-count={rowCount}>
        <SunDayCard data={data} isToday={inProgress} dayKwh={dayKwhTotal} today={isToday} />
        <EnergyCard account={account} device={device} date={date} dayKwh={dayKwhTotal} />
        <PartsCard weather={data.weather} loading={!data.ready} isToday={isToday} />
        </div>
        <Section title="Health checks" note="Panels, inverter, grid, shade and dust" />
        <ShadeCard date={date} weather={data.weather} orient={orient} unverified={account.siteSource === 'community' || account.dcSource === 'community'} />
        <HeatCard data={data} date={date} />
        <ElectricalCard data={data} date={date} device={device} account={account} diagnosis={diagnosis} profile={profile} />
        <SoilingCard account={account} data={data} />
        <RotationCard account={account} />
        <Section title="Your plant" note="What is installed and where" />
        <DeviceCard account={account} device={device} profile={profile} date={date} />
      </div>
      </PlantStops.Provider>
      <section className="pd-compare">
        <div><h2>Compare with other plants</h2><p>{otherCount > 0 ? `${otherCount} other ${otherCount === 1 ? 'plant' : 'plants'} to benchmark against yours.` : 'Optional. Add another plant to benchmark against yours.'}</p></div>
        <button onClick={onOpenCompare}>{otherCount > 0 ? 'Open comparison' : 'Add a plant'}</button>
      </section>
    </div>
  );
}

export { Card, Chart, Empty, InsightsCard, More, Retry, Segmented, Skeleton, area, axisTheme, zoom };

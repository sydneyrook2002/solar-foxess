import { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, ArrowLeftRight, Check, Download, Plus, TriangleAlert, Users } from 'lucide-react';
import { getDeviceFaults, getDiagnostics, getExportUrl, postWeatherContribution } from '../api';
import { getSnap, putSnap } from '../snapshot';
import { cutNear } from '../compareFacts';
import { contributeWeather } from '../weatherContribute';
import { isDaylightIST, toSolarDatetimeInput } from '../solarTime';
import { Card, Chart, Empty, More, Retry, Segmented, Skeleton, axisTheme, zoom } from './PlantDashboard';
import { LongTerm, Moment, MomentHint } from './CompareDetails';
import CompareModel from './CompareModel';
import { groupStops, stopSeries, stopsOnly, useStops } from './Stops';
import './dashboard.css';

const COLORS = ['#f59e0b', '#38bdf8', '#a78bfa', '#34d399', '#f472b6', '#fb923c', '#22d3ee', '#a3e635'];
const HOUR = 3_600_000;
const PERIODS = [['today', 'Today'], ['yesterday', 'Yesterday'], ['3', '3 days'], ['7', '7 days']];
const f = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? '–' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));
const hhmm = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const stamp = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')} ${hhmm(ts)}`; };

// The whole days to compare: "3 days" and "7 days" are finished days, so a half-gone today cannot drag a plant down.
function daysFor(period, custom) {
  const back = (n) => toSolarDatetimeInput(new Date(Date.now() - n * 24 * HOUR)).slice(0, 10);
  if (period === 'custom' && custom) return custom;
  if (period === 'today') return [back(0), back(0)];
  if (period === 'yesterday') return [back(1), back(1)];
  return [back(Number(period)), back(1)];
}

function useDiagnostics({ ids, reference, from, to, guide, active, version }) {
  const [res, setRes] = useState({ key: null });
  const [tick, setTick] = useState(0);
  const contributed = useRef({});
  const today = toSolarDatetimeInput(new Date());
  const start = `${from}T00:00`;
  const end = to >= today.slice(0, 10) ? today : `${to}T23:59`;
  // A range that ended more than an hour ago cannot change, so a new overview reading must not re-fetch it.
  const live = isDaylightIST() && end >= toSolarDatetimeInput(new Date(Date.now() - 3_600_000));
  const baseKey = JSON.stringify([ids, reference, from, to, guide]);
  // A live range follows new readings, but at most every 10 minutes: each refetch asks FoxESS for today again.
  const versionBucket = live && version ? Math.floor(Date.parse(version) / 600_000) : 0;
  const key = JSON.stringify([baseKey, tick, versionBucket]);
  useEffect(() => {
    if (!active || !(start < end)) return undefined;
    let alive = true; let attempt = 0; let timer;
    const run = () => getDiagnostics({ startDate: start, endDate: end, referenceId: reference, accountIds: ids, voltThreshold: guide })
      .then((diag) => {
        if (!alive) return;
        setRes({ key, baseKey, diag });
        putSnap(`diag:${baseKey}`, diag);
        // The server's sunlight provider refused it: ask from this browser, hand the answer over, and read the comparison again once.
        const sites = Object.values(diag?.plants || {}).map((p) => ({ ...(p.siteMeta || {}), dcCapacityKwp: p.dcCapacityKwp }))
          .filter((m) => Number.isFinite(Number(m.latitude)) && Number.isFinite(Number(m.longitude)) && Number(m.dcCapacityKwp) > 0);
        const down = sites.length > 0 && Object.keys(diag.plants).every((n) => !diag.weather?.plants?.[n]?.weatherOwn);
        if (down && !contributed.current[key]) {
          contributed.current[key] = true;
          contributeWeather(sites, start.slice(0, 10), end.slice(0, 10), postWeatherContribution).then((kept) => { if (kept && alive) run(); }).catch(() => {});
        }
      })
      .catch((err) => {
        if (!alive) return;
        if (attempt < 2) { attempt += 1; timer = setTimeout(run, 3000 * attempt); } else setRes((cur) => ({ key, baseKey, diag: cur.baseKey === baseKey ? cur.diag : null, error: err?.message || 'Comparison request failed.' }));
      });
    // The last answer for these plants and days stands in while the new one is fetched.
    getSnap(`diag:${baseKey}`).then((s) => { if (alive && s) setRes((cur) => (cur.baseKey === baseKey && cur.diag ? cur : { key: null, baseKey, diag: s.data })); });
    run();
    return () => { alive = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, active]);
  const done = res.key === key;
  // Same plants and period, newer reading: keep showing the last answer (dimmed) while the new one loads.
  const sameInputs = res.baseKey === baseKey;
  return {
    diag: done || sameInputs ? res.diag : null, error: done ? res.error : null, loading: !done && !(sameInputs && res.diag),
    refreshing: !done && sameInputs && !!res.diag, reload: () => setTick((n) => n + 1), start, end, valid: start < end,
  };
}

/* ------------------------------------------------------------- power cuts */
// The inverters' own fault logs, only for the plants and days that had a sudden drop or recovery. null while they load.
function usePowerCuts(diag) {
  const [res, setRes] = useState({ diag: null, logs: null });
  useEffect(() => {
    if (!diag) return undefined;
    let alive = true;
    const wanted = new Map((diag.events || []).filter((e) => e.type.startsWith('mppt_')).map((e) => {
      const day = new Date(e.ts + 19_800_000).toISOString().slice(0, 10);
      return [`${e.plant}|${day}`, { plant: e.plant, day }];
    }));
    Promise.all([...wanted.values()].map(async ({ plant, day }) => {
      const dev = diag.devices?.[plant];
      if (!dev?.id || !dev?.deviceSN) return [plant, []];
      try { return [plant, (await getDeviceFaults(dev.id, dev.deviceSN, day)).events || []]; } catch { return [plant, []]; }
    })).then((pairs) => {
      if (!alive) return;
      const logs = {};
      for (const [plant, events] of pairs) logs[plant] = [...(logs[plant] || []), ...events];
      setRes({ diag, logs });
    });
    return () => { alive = false; };
  }, [diag]);
  return res.diag === diag ? res.logs : null;
}
const cutFor = (logs, e) => cutNear(logs?.[e.plant], e.ts, e.type === 'mppt_transition_jump_up' ? { before: 15, after: 1 } : { before: 6, after: 5 });
const andList = (a) => (a.length < 2 ? a.join('') : `${a.slice(0, -1).join(', ')} and ${a.at(-1)}`);

const METRICS = [
  ['dc', 'DC power', 'pvPower', 'kW'], ['volt', 'DC voltage', 'pv1Volt', 'V'], ['cur', 'DC current', 'pv1Current', 'A'],
  ['grid', 'Grid voltage', 'RVolt', 'V'], ['freq', 'Frequency', 'RFreq', 'Hz'], ['temp', 'Inverter temp', 'invTemp', '°C'], ['eff', 'Efficiency', 'efficiencyPct', '%'],
];

function Timeline({ diag, colorOf, stops, manyDays }) {
  const [metric, setMetric] = useState('grid');
  const [hidden, setHidden] = useState({});
  const [moment, setMoment] = useState(null);
  const names = Object.keys(diag.plants);
  const [, , key, unit] = METRICS.find((m) => m[0] === metric);
  const series = names.map((n) => {
    const pts = (diag.waveform || []).map((w) => [w.ts, w[`${n}__${key}`]]).filter((p) => p[1] != null && !(metric === 'grid' && p[1] < 50));
    return { n, pts };
  });
  const latest = (s) => s.pts.at(-1)?.[1];
  const groups = groupStops(stops, names.filter((n) => !hidden[n]));
  return (
    <Card title="Side by side through time" icon={Activity} span="2" subtitle="Every plant on the same clock. Drag the bar below the chart, or scroll and pinch, to zoom."
      aside={<Segmented label="Metric" value={metric} onChange={setMetric} options={METRICS.map((m) => [m[0], m[1]])} />}>
      <Chart height={300} label={`${key} over time`} onTime={(ts) => setMoment(ts)} deps={[diag, metric, JSON.stringify(hidden), stops]} build={(t) => {
        const ax = axisTheme(t);
        return {
          grid: { left: 42, right: 12, top: 18, bottom: 62 },
          tooltip: { trigger: 'axis', formatter: (ps) => `<b>${stamp(ps[0].value[0])}</b><br/>${ps.map((p) => `${p.marker} ${p.seriesName} <b>${f(p.value[1], unit === 'Hz' ? 2 : 1)} ${unit}</b>`).join('<br/>')}` },
          xAxis: { type: 'time', ...ax.x, axisLabel: { ...ax.x.axisLabel, hideOverlap: true, margin: 10, formatter: (v) => `${stamp(v).slice(0, 5)}
${hhmm(v)}` } },
          yAxis: { type: 'value', scale: !['ac', 'dc', 'cur'].includes(metric), name: unit, nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
          dataZoom: zoom(t),
          series: [...series.filter((s) => !hidden[s.n]).map((s, i, arr) => ({
            name: s.n, type: 'line', showSymbol: false, smooth: 0.15, connectNulls: false, lineStyle: { width: 1.7, color: colorOf(s.n) }, itemStyle: { color: colorOf(s.n) }, data: s.pts,
            ...(i === 0 && metric === 'grid' ? { markLine: { symbol: 'none', silent: true, data: [{ yAxis: diag.voltThreshold, label: { formatter: `${Math.round(diag.voltThreshold)} V guide`, color: t.muted, fontSize: 10 }, lineStyle: { color: '#ef4444', type: 'dashed' } }] } } : {}),
            z: arr.length - i,
          })), stopSeries(t, ['ac', 'dc', 'cur'].includes(metric) ? groups.filter((g) => g.cause !== 'shade' || series.filter((s) => !hidden[s.n]).length <= 2) : stopsOnly(groups), { labels: !manyDays, named: true })],
        };
      }} />
      <div className="pd-legend">
        {series.map((s) => (
          <button type="button" key={s.n} aria-pressed={!hidden[s.n]} onClick={() => setHidden((h) => ({ ...h, [s.n]: !h[s.n] }))}>
            <i style={{ background: colorOf(s.n) }} />{s.n}{latest(s) != null && <em>{f(latest(s), unit === 'Hz' ? 2 : 1)} {unit}</em>}
          </button>
        ))}
      </div>
      {moment == null ? <MomentHint /> : <Moment diag={diag} colorOf={colorOf} ts={moment} onClear={(ts) => setMoment(ts)} />}
    </Card>
  );
}

function EventsCard({ diag, colorOf, logs }) {
  const kinds = { mppt_transition_drop: 'Output drop', mppt_transition_jump_up: 'Output recovery', grid_overvoltage: 'High grid voltage' };
  // events of the same kind within 10 minutes become one incident, with every plant it touched
  const groups = [];
  for (const e of [...(diag.events || [])].sort((a, b) => b.ts - a.ts)) {
    const g = groups.find((x) => x.type === e.type && Math.abs(x.ts - e.ts) <= 10 * 60_000);
    if (g) { g.plants.add(e.plant); g.items.push(e); } else groups.push({ type: e.type, ts: e.ts, time: e.time, severity: e.severity, plants: new Set([e.plant]), items: [e] });
  }
  // What can honestly be said about one incident: a logged power cut where there is one, otherwise only what was seen.
  const told = (g) => {
    const who = [...g.plants];
    if (g.type === 'grid_overvoltage') return { title: kinds[g.type], text: `${andList(who)}: the street voltage went to 250 V or more. The grid sets it, not the panels.` };
    const cut = g.items.map((e) => cutFor(logs, e)).filter(Boolean);
    const logged = who.filter((p) => g.items.some((e) => e.plant === p && cutFor(logs, e)));
    if (cut.length) {
      const back = g.type === 'mppt_transition_jump_up';
      const rest = who.filter((p) => !logged.includes(p));
      return { title: back ? 'Power back after a cut' : 'Power cut', text: `${andList(logged)} logged that the grid went off at ${hhmm(Math.min(...cut.map((c) => c.timestamp)))}${back ? ', and output returned' : ''}.${rest.length ? ` ${andList(rest)} changed at the same time without logging it.` : ''}` };
    }
    return { title: kinds[g.type] || g.type, text: who.length > 1 ? `${andList(who)} at the same minutes. ${logs ? 'No power cut was logged: a wide cloud, the grid or a data gap are all possible.' : 'Checking the fault logs…'}` : `${who[0]}: ${g.items[0].summary}` };
  };
  const row = (g, i) => (
    <li key={`${g.ts}-${g.type}-${i}`} data-sev={g.severity}>
      <span className="pd-ev-dot" style={{ background: colorOf([...g.plants][0]) }} />
      <div>
        <b>{told(g).title}</b> <small>{g.time}</small>
        <p>{told(g).text}</p>
      </div>
    </li>
  );
  const counts = Object.entries(groups.reduce((a, g) => ({ ...a, [told(g).title]: (a[told(g).title] || 0) + 1 }), {}));
  return (
    <Card title="Incidents" icon={TriangleAlert} span="2" defaultShut={groups.length > 4} subtitle={groups.length ? counts.map(([k, v]) => `${v} ${k.toLowerCase()}`).join(' · ') : 'Nothing unusual recorded'}
      help="Automatically found moments where output fell or rose sharply, or grid voltage went high. Events within ten minutes of each other are grouped; one that hits several plants at once could be the grid, a wide cloud or a data gap, so check each plant.">
      {!groups.length ? <Empty>No incidents in this range.</Empty> : (
        <>
          <ul className="pd-events">{groups.slice(0, 3).map(row)}</ul>
          {groups.length > 3 && <More label={`Show ${groups.length - 3} more`} defaultOpen={false}><ul className="pd-events">{groups.slice(3).map(row)}</ul></More>}
        </>
      )}
    </Card>
  );
}

export default function CompareDashboard({ accounts, active = true, dataVersion, onOpenSettings, onSelectAccount, selectedAccountId }) {
  const [period, setPeriod] = useState('today');
  const [custom, setCustom] = useState(null);
  const [selection, setSelection] = useState(null);
  const [technical, setTechnical] = useState(false);
  const selected = selection ? accounts.filter((a) => selection.includes(a.id)) : accounts;
  const ids = selected.map((a) => a.id);
  const [from, to] = daysFor(period, custom);
  const valid = from <= to;
  const stops = useStops(ids, from, to, to >= toSolarDatetimeInput(new Date()).slice(0, 10) ? dataVersion : 0);
  const toggle = (id) => {
    if (ids.includes(id) && ids.length <= 2) return;
    setSelection(ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id]);
  };
  const colorOf = useMemo(() => {
    const order = accounts.map((a) => a.name);
    return (n) => COLORS[Math.max(0, order.indexOf(n)) % COLORS.length];
  }, [accounts]);

  if (accounts.length < 2) {
    return (
      <div className="pd"><header className="pd-header"><div><div className="pd-title"><h1>Compare plants</h1></div><p className="pd-sub">Each plant against its own solar model, then side by side.</p></div></header>
        <section className="pd-compare"><div><h2>Add a second plant</h2><p>Comparison needs at least two plants. Connect another FoxESS plant to start.</p></div><button type="button" onClick={onOpenSettings}>Add a plant</button></section></div>
    );
  }
  const openPlant = onSelectAccount ? (name) => { const a = accounts.find((x) => x.name === name); if (a) onSelectAccount(a.id); } : null;
  return (
    <div className="pd">
      <header className="pd-header">
        <div>
          <div className="pd-title"><h1>Compare plants</h1></div>
          <p className="pd-sub"><Users size={13} aria-hidden="true" />Each against its own solar model first, then side by side</p>
        </div>
        <div className="pd-datebar"><Segmented label="Time range" value={period} onChange={setPeriod} options={PERIODS} /></div>
      </header>

      <div className="pd-chips" role="group" aria-label="Plants included">
        {accounts.map((a) => {
          const on = ids.includes(a.id);
          return (
            <button type="button" key={a.id} aria-pressed={on} disabled={on && ids.length <= 2} onClick={() => toggle(a.id)} title={on && ids.length <= 2 ? 'At least two plants stay selected' : `Toggle ${a.name}`}>
              <i style={{ background: colorOf(a.name) }} />{a.name}{on && <Check size={13} aria-hidden="true" />}
            </button>
          );
        })}
        {selected.length < accounts.length && <button type="button" onClick={() => setSelection(null)}><Plus size={13} aria-hidden="true" /> All</button>}
      </div>

      <More label="Choose other dates" defaultOpen={false}>
        <div className="pd-options">
          <label>From<input type="date" value={from} onChange={(e) => { if (e.target.value) { setPeriod('custom'); setCustom([e.target.value, to]); } }} /></label>
          <label>To (up to 7 days)<input type="date" value={to} onChange={(e) => { if (e.target.value) { setPeriod('custom'); setCustom([from, e.target.value]); } }} /></label>
        </div>
      </More>

      {!valid ? <Empty>Choose a start date before the end date.</Empty> : (
        <div className="pd-grid">
          <CompareModel stops={stops} ids={ids} start={from} end={to} version={to >= toSolarDatetimeInput(new Date()).slice(0, 10) ? dataVersion : 0} colorOf={colorOf} preferred={selectedAccountId} onOpenPlant={openPlant} />
        </div>
      )}

      <button type="button" className="pd-more-btn pd-technical" aria-expanded={technical} onClick={() => setTechnical((v) => !v)}>{technical ? 'Hide technical details' : 'Technical details: voltage, current, power cuts, monthly energy, cleaning'}</button>
      {technical && valid && <TechnicalDetails stops={stops} accounts={selected} ids={ids} from={from} to={to} active={active} version={dataVersion} colorOf={colorOf} />}
    </div>
  );
}

// Raw readings, loaded only when asked for. Nothing here ranks one plant against another.
function TechnicalDetails({ accounts, ids, from, to, active, version, colorOf, stops }) {
  const guide = 250;
  const reference = ids[0];   // the server wants one plant to line the clocks up by; nothing here is measured against it
  const { diag, error, loading, reload, start, end } = useDiagnostics({ ids, reference, from, to, guide, active, version });
  const logs = usePowerCuts(diag);
  const exportOpts = { startDate: start, endDate: end, referenceId: reference, accountIds: ids, voltThreshold: guide };
  if (error) return <div className="pd-grid"><Card title="Technical details" icon={ArrowLeftRight} span="2"><Retry what="readings" onRetry={reload} /></Card></div>;
  if (loading || !diag?.comparison) return <div className="pd-grid"><Card span="2"><Skeleton h={34} /><Skeleton h={260} /></Card></div>;
  return (
    <div className="pd-grid">
      <Timeline diag={diag} colorOf={colorOf} stops={stops} manyDays={from !== to} />
      <EventsCard diag={diag} colorOf={colorOf} logs={logs} />
      <LongTerm diag={diag} accounts={accounts} colorOf={colorOf} />
      <Card span="2"><div className="pd-export">
        <a href={getExportUrl('csv', exportOpts)}><Download size={14} aria-hidden="true" /> Readings (CSV)</a>
        <a href={getExportUrl('json', exportOpts)}><Download size={14} aria-hidden="true" /> Full diagnostics (JSON)</a>
      </div></Card>
    </div>
  );
}

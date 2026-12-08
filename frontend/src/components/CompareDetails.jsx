// The parts of Compare kept under "Technical details": the raw readings at one moment, monthly energy and cleaning.
import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, CalendarRange, CheckCircle2, MousePointerClick, Sparkles } from 'lucide-react';
import { getCompareMonthly, getDeviceFaults } from '../api';
import { Card, Chart, Empty, Skeleton, axisTheme } from './PlantDashboard';
import PanelCleaningTracker from './PanelCleaningTracker';

const f = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? '–' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));
const hhmm = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const stamp = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')} ${hhmm(ts)}`; };

const FIELDS = [['generationPower', 'AC power', 'kW', 2], ['pvPower', 'DC power', 'kW', 2], ['pv1Volt', 'DC voltage', 'V', 0], ['pv1Current', 'DC current', 'A', 1], ['RVolt', 'Grid voltage', 'V', 0], ['RFreq', 'Frequency', 'Hz', 2], ['invTemp', 'Inverter temp', '°C', 0], ['efficiencyPct', 'Conversion', '%', 1]];

export function Moment({ diag, colorOf, ts, onClear }) {
  const names = Object.keys(diag.plants);
  const wf = diag.waveform || [];
  const idx = useMemo(() => { let best = -1; let d = Infinity; wf.forEach((w, i) => { const x = Math.abs(w.ts - ts); if (x < d) { d = x; best = i; } }); return best; }, [wf, ts]);
  const [faults, setFaults] = useState(null);
  const reqId = useRef(0);
  useEffect(() => { reqId.current += 1; setFaults(null); }, [ts]);
  if (idx < 0) return null;
  const row = wf[idx];
  const check = async () => {
    const mine = ++reqId.current;
    setFaults('loading');
    const day = new Date(row.ts + 19_800_000).toISOString().slice(0, 10);
    let failed = false;
    const out = await Promise.all(names.map(async (n) => {
      const dev = diag.devices?.[n];
      if (!dev?.id || !dev?.deviceSN) return [];
      try { const r = await getDeviceFaults(dev.id, dev.deviceSN, day); return (r.events || []).filter((e) => Math.abs(e.timestamp - row.ts) <= 15 * 60_000).map((e) => ({ ...e, name: n })); } catch { failed = true; return []; }
    }));
    if (mine === reqId.current) setFaults(failed && !out.flat().length ? 'error' : out.flat());
  };
  return (
    <div className="pd-moment">
      <div className="pd-moment-head">
        <b>{stamp(row.ts)}</b>
        <span>
          <button type="button" onClick={() => idx > 0 && onClear(wf[idx - 1].ts, true)} aria-label="Earlier reading">‹</button>
          <button type="button" onClick={() => idx < wf.length - 1 && onClear(wf[idx + 1].ts, true)} aria-label="Later reading">›</button>
          <button type="button" onClick={() => onClear(null)}>Close</button>
        </span>
      </div>
      <div className="pd-tablewrap"><table className="pd-table">
        <thead><tr><th>Reading</th>{names.map((n) => <th key={n}><i className="pd-dot" style={{ background: colorOf(n) }} />{n}</th>)}</tr></thead>
        <tbody>{FIELDS.map(([k, l, u, d]) => <tr key={k}><td>{l}</td>{names.map((n) => <td key={n}>{row[`${n}__${k}`] == null ? '–' : `${f(row[`${n}__${k}`], d)} ${u}`}</td>)}</tr>)}</tbody>
      </table></div>
      <div className="pd-moment-faults">
        {faults == null && <button type="button" onClick={check}><AlertTriangle size={14} aria-hidden="true" /> Check inverter fault logs near this time</button>}
        {faults === 'loading' && <Skeleton h={34} />}
        {faults === 'error' && <p className="pd-foot"><AlertTriangle size={13} aria-hidden="true" /> Could not read the fault logs. <button type="button" onClick={check}>Try again</button></p>}
        {Array.isArray(faults) && (faults.length ? <ul className="pd-events">{faults.map((e, i) => <li key={i} data-sev="warning"><span className="pd-ev-dot" style={{ background: colorOf(e.name) }} /><div><b>{e.name}</b> <small>{hhmm(e.timestamp)}</small><p>{e.message || e.code}</p></div></li>)}</ul> : <p className="pd-foot"><CheckCircle2 size={13} aria-hidden="true" /> The inverters logged no fault within 15 minutes of this reading.</p>)}
      </div>
    </div>
  );
}
export const MomentHint = () => <p className="pd-foot"><MousePointerClick size={13} aria-hidden="true" /> Tap the chart to see every plant's readings at that moment.</p>;

/* --------------------------------------- long-term: monthly yield, cleaning */
export function LongTerm({ diag, accounts, colorOf, onInspectDay }) {
  const ids = useMemo(() => accounts.map((a) => a.id), [accounts]);
  const key = JSON.stringify(ids);
  const [res, setRes] = useState(null);
  useEffect(() => {
    let alive = true;
    getCompareMonthly({ accountIds: ids }).then((data) => alive && setRes({ key, data })).catch(() => alive && setRes({ key, error: true }));
    return () => { alive = false; };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  const m = res?.key === key ? res.data : null;
  // Different sizes make raw kWh meaningless for 'did they drift apart', so use kWh per kWp whenever every plant has a size.
  const capOf = (name) => Number(accounts.find((a) => a.name === name)?.dcCapacityKwp) || 0;
  const perKwp = !!m?.plants?.length && m.plants.every((p) => capOf(p.name) > 0);
  const unit = perKwp ? 'kWh/kWp' : 'kWh';
  const monthly = (p, i) => { const v = p.monthlyKwh?.[i]; return v == null ? null : perKwp ? v / capOf(p.name) : v; };
  return (
    <>
      <Card phoneShut title="Month by month" icon={CalendarRange} span="2" subtitle={`${perKwp ? 'Energy per kWp' : 'Energy in kWh (plants differ in size)'} across ${m?.year || 'the year'}: did the plants start equal or drift apart?`}>
        {!res || res.key !== key ? <Skeleton h={220} /> : res.error || !m?.months?.length ? <Empty>The monthly report is not available right now.</Empty> : (
          <Chart height={240} label="Monthly yield" deps={[m, perKwp]} build={(t) => {
            const ax = axisTheme(t); const idxs = m.monthIndices || [];
            return {
              grid: { left: 44, right: 8, top: 18, bottom: 26 },
              tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v) => (v == null ? '–' : `${f(v, perKwp ? 1 : 0)} ${unit}`) },
              xAxis: { type: 'category', data: m.months, ...ax.x },
              yAxis: { type: 'value', name: unit, nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
              series: m.plants.map((p) => ({ name: p.name, type: 'bar', barMaxWidth: 18, itemStyle: { color: colorOf(p.name), borderRadius: [4, 4, 0, 0] }, data: idxs.map((i) => monthly(p, i)) })),
            };
          }} />
        )}
        {m?.plants?.length > 0 && <div className="pd-legend static">{m.plants.map((p) => <span key={p.name}><i style={{ background: colorOf(p.name) }} />{p.name}</span>)}</div>}
      </Card>
      <Card title="Panel cleaning, all plants" icon={Sparkles} span="2" subtitle="Soiling trend and wash log for every plant" defaultShut>
        <PanelCleaningTracker accounts={accounts} referenceName={diag.referencePlant} onInspectDay={onInspectDay} title="Cleaning and soiling" />
      </Card>
    </>
  );
}

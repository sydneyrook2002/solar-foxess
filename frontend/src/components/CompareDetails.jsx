import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle, CalendarRange, CheckCircle2, FlaskConical, MousePointerClick, Scale, SearchCheck, Sparkles, Sun, Table2, Trophy, Wrench,
} from 'lucide-react';
import { getCompareMonthly, getDeviceFaults } from '../api';
import { matchedHourlyGaps } from '../insights';
import { Card, Chart, Empty, More, Segmented, Skeleton, axisTheme, zoom } from './PlantDashboard';
import PanelCleaningTracker from './PanelCleaningTracker';

const f = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? '–' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));
const hhmm = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const stamp = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')} ${hhmm(ts)}`; };

const BADGE = {
  leader: ['Reference', 'good'], morning_shade: ['Weak mornings', 'watch'], afternoon_shade: ['Weak afternoons', 'watch'],
  dc_derate: ['Lower DC current', 'watch'], inverter: ['Low conversion', 'issue'], grid_limited: ['Grid limited', 'watch'], healthy: ['In line', 'good'], needs_details: ['Needs details', 'info'], insufficient_data: ['Not enough data', 'info'],
};

/* ---------------------------------------------- one card per plant: what is going on */
export function PlantCards({ diag, colorOf }) {
  const names = Object.keys(diag.rootCauses || {}).sort((a, b) => (diag.plants[b]?.matchedAcSpecificYield ?? 0) - (diag.plants[a]?.matchedAcSpecificYield ?? 0));
  if (!names.length) return null;
  return (
    <Card title="Plant by plant" icon={SearchCheck} span="2" subtitle="What each plant is doing, in one card"
      help="Each card summarises one plant against the reference: how it performs in the morning, at midday and in the afternoon, what its panels and inverter reported, and the next thing worth checking.">
      <div className="pd-pcards">
        {names.map((n) => {
          const rc = diag.rootCauses[n]; const dev = diag.devices?.[n] || {}; const pl = diag.plants[n] || {};
          const [label, tone] = BADGE[rc.category] || BADGE.healthy;
          const bars = [['Morning', rc.morningRatio], ['Midday', rc.middayRatio], ['Afternoon', rc.afternoonRatio]];
          return (
            <article key={n} className="pd-pcard">
              <header>
                <i style={{ background: colorOf(n) }} /><strong>{n}</strong>
                <span className="pd-tag" data-tone={tone === 'good' ? 'accent' : tone}>{label}</span>
              </header>
              <p className="pd-pcard-head">{rc.headline}</p>
              {rc.category === 'needs_details' ? <p className="pd-foot">The morning, midday and afternoon shares against the reference are hidden until this plant's size is entered, because a smaller plant would look weak.</p> : <div className="pd-tod">
                {bars.map(([l, r]) => {
                  const p = r == null ? null : Math.round(r * 100);
                  return (
                    <div key={l}><span>{l}<b>{p == null ? '–' : `${p}%`}</b></span><span className="pd-track"><i style={{ width: `${Math.min(100, p ?? 0)}%`, background: p == null ? 'transparent' : p < 70 ? '#ef4444' : p >= 95 ? colorOf(n) : '#f59e0b' }} /></span></div>
                  );
                })}
              </div>}
              <More label="Show evidence" defaultOpen={false}>
                <dl className="pd-stats compact">
                  <div><dt>Conversion</dt><dd>{rc.efficiencyPct == null ? '–' : f(rc.efficiencyPct, 1)}<small>%</small></dd></div>
                  <div><dt>Voltage at peak</dt><dd>{f(rc.vmpAtPeak, 0)}<small>V</small></dd></div>
                  <div><dt>Current at peak</dt><dd>{f(rc.impAtPeak, 1)}<small>A</small></dd></div>
                  <div><dt>Idle voltage</dt><dd>{f(rc.vocMax, 0)}<small>V</small></dd></div>
                  <div><dt>Interruptions</dt><dd>{rc.interruptionCount ?? 0}<small>{rc.interruptionMinutes ? ` · ${rc.interruptionMinutes} min` : ''}</small></dd></div>
                  <div><dt>High grid events</dt><dd>{rc.highGridCount ?? 0}</dd></div>
                </dl>
                {(dev.parsedSpec || pl.arraySpec) && <p className="pd-foot">{[dev.parsedSpec?.facingCardinal && `Faces ${dev.parsedSpec.facingCardinal}`, pl.arraySpec, (pl.activeStrings || []).join('+')].filter(Boolean).join(' · ')}</p>}
                <ul className="pd-reasons">{(rc.reasons || []).map((l) => <li key={l}>{l}</li>)}</ul>
              </More>
              {rc.actions?.[0] && <p className="pd-next"><Wrench size={13} aria-hidden="true" /><span><b>Next check:</b> {rc.actions[0]}</span></p>}
            </article>
          );
        })}
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ scorecard */
export function Scorecard({ diag, colorOf }) {
  const ref = diag.referencePlant; const names = Object.keys(diag.plants);
  const rows = names.map((n) => {
    const p = diag.plants[n] || {}; const c = diag.comparison?.plants?.[n] || {};
    return { n, kwp: p.dcCapacityKwp, yield: c.specificYield, energy: c.energyKwh, cov: c.coveragePct, eff: p.meanEfficiencyPct, v: p.meanPvVolt, a: p.meanPvCurrent, gAvg: p.meanGridVolt, gMax: p.maxGridVolt, temp: p.meanInvTemp, events: p.eventCount || 0, r: n === ref ? 1 : diag.correlations?.plantVsPlantRaw?.[ref]?.[n]?.r, delta: c.deltaPct };
  }).sort((a, b) => (b.yield ?? -1) - (a.yield ?? -1));
  const best = (key, dir = 1) => [...rows].filter((r) => r[key] != null).sort((a, b) => dir * (b[key] - a[key]))[0];
  const highlights = [
    ['Most energy per kWp', rows[0]?.n, rows[0]?.yield != null && `${f(rows[0].yield, 2)} kWh/kWp`],
    rows.length > 1 && ['Furthest behind', rows.at(-1)?.n, rows.at(-1)?.delta != null && `${f(rows.at(-1).delta, 1)}% vs ${ref}`],
    ['Best conversion', best('eff')?.n, best('eff') && `${f(best('eff').eff, 1)}%`],
    ['Highest grid voltage', best('gMax')?.n, best('gMax') && `${f(best('gMax').gMax, 0)} V`],
    ['Fewest readings', best('cov', -1)?.n, best('cov', -1) && `${f(best('cov', -1).cov, 0)}% coverage`],
  ].filter((h) => h && h[1]);
  return (
    <Card phoneShut title="Scorecard" icon={Table2} span="2" subtitle="Every plant, every key number">
      <div className="pd-hl">{highlights.map(([l, n, v]) => <div key={l}><small>{l}</small><b><i style={{ background: colorOf(n) }} />{n}</b><span>{v}</span></div>)}</div>
      <More label="Show full table" defaultOpen={false}>
        <div className="pd-tablewrap"><table className="pd-table">
          <thead><tr>{['Plant', 'kWp', 'kWh/kWp', 'Matched kWh', 'Coverage', 'Conversion', 'PV volts', 'PV amps', 'Grid avg', 'Grid peak', 'Inverter temp', 'Tracks ref (r)', 'Events'].map((h) => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.n}><td><i className="pd-dot" style={{ background: colorOf(r.n) }} />{r.n}</td><td>{f(r.kwp, 2)}</td><td>{f(r.yield, 2)}</td><td>{f(r.energy, 1)}</td><td>{r.cov == null ? '–' : `${f(r.cov, 0)}%`}</td><td>{r.eff == null ? '–' : `${f(r.eff, 1)}%`}</td><td>{f(r.v, 0)}</td><td>{f(r.a, 1)}</td><td>{f(r.gAvg, 0)}</td><td>{f(r.gMax, 0)}</td><td>{f(r.temp, 0)}°</td><td>{f(r.r, 2)}</td><td>{r.events}</td></tr>
          ))}</tbody>
        </table></div>
      </More>
    </Card>
  );
}

/* ---------------------------- two plants head to head: where the energy gap is */
export function PairGap({ diag, colorOf }) {
  const ref = diag.referencePlant;
  const peers = Object.keys(diag.plants).filter((n) => n !== ref);
  const [peer, setPeer] = useState(peers[0]);
  const focus = peers.includes(peer) ? peer : peers[0];
  const hours = useMemo(() => (focus ? matchedHourlyGaps(diag.waveform || [], [ref, focus], focus, ref).filter((h) => h.intervals) : []), [diag.waveform, focus, ref]);
  if (!focus) return null;
  const lost = hours.reduce((a, h) => a + (h.referenceKwh - h.peerKwh), 0);
  return (
    <Card phoneShut title="Where the gap comes from" icon={Scale} span="2" subtitle={`${focus} against ${ref}, hour by hour`}
      aside={peers.length > 1 ? <Segmented label="Plant to inspect" value={focus} onChange={setPeer} options={peers.map((n) => [n, n])} /> : null}
      help="Bars show how much more (or less) energy the reference made than this plant in each matched hour. Bars that cluster in the morning or the afternoon point to roof direction or shade; bars spread across the day point to size, dirt or the inverter.">
      {!hours.length ? <Empty>No hour has readings from both plants yet.</Empty> : (
        <>
          <Chart height={250} label="Energy gap by hour" deps={[hours]} build={(t) => {
            const ax = axisTheme(t);
            return {
              grid: { left: 42, right: 8, top: 18, bottom: 72 },
              tooltip: { trigger: 'axis', valueFormatter: (v) => `${v >= 0 ? '+' : ''}${f(v, 2)} kWh` },
              xAxis: { type: 'category', data: hours.map((h) => stamp(h.start)), ...ax.x, axisLabel: { ...ax.x.axisLabel, hideOverlap: true, interval: 'auto', formatter: (v) => String(v).replace(' ', '\n') } },
              yAxis: { type: 'value', name: 'kWh', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
              dataZoom: zoom(t),
              series: [{ name: `${ref} minus ${focus}`, type: 'bar', barMaxWidth: 16, data: hours.map((h) => ({ value: h.referenceKwh - h.peerKwh, itemStyle: { color: h.referenceKwh - h.peerKwh >= 0 ? colorOf(ref) : colorOf(focus), borderRadius: [3, 3, 0, 0] } })) }],
            };
          }} />
          <div className="pd-legend static"><span><i style={{ background: colorOf(ref) }} />{ref} made more</span><span><i style={{ background: colorOf(focus) }} />{focus} made more</span></div>
          <p className="pd-foot">Across {hours.length} matched hours the reference made {f(Math.abs(lost), 1)} kWh {lost >= 0 ? 'more' : 'less'} than {focus}.</p>
        </>
      )}
    </Card>
  );
}

/* --------------------------------------- tap a moment on the chart to inspect it */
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

/* ------------------------------------------------ solar day shape (channels + sun) */
const CHANNELS = [['dcKw', 'DC power', 'kW'], ['pvCurrent', 'Current', 'A'], ['pvVolt', 'Voltage', 'V']];
export function DayChannels({ diag, colorOf }) {
  const names = Object.keys(diag.plants); const [ch, setCh] = useState('dcKw');
  const profile = (diag.hourlyProfile || []).filter((h) => names.some((n) => h.plants?.[n]?.n >= 3));
  const [, label, unit] = CHANNELS.find((c) => c[0] === ch);
  const hasSun = profile.some((h) => h.ghiWm2 != null);
  if (profile.length < 2) return null;
  return (
    <Card phoneShut title="Shape of the solar day" icon={Sun} span="2" subtitle="Hourly average of what the panels delivered, with the sunlight above them"
      aside={<Segmented label="Channel" value={ch} onChange={setCh} options={CHANNELS.map((c) => [c[0], c[1]])} />}>
      <Chart height={250} label={`${label} by hour`} deps={[diag, ch]} build={(t) => {
        const ax = axisTheme(t);
        return {
          grid: { left: 44, right: hasSun ? 40 : 8, top: 22, bottom: 26 },
          tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '–' : `${f(v, 2)}`) },
          xAxis: { type: 'category', data: profile.map((h) => h.label), ...ax.x },
          yAxis: [{ type: 'value', scale: ch === 'pvVolt', name: unit, nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y }, ...(hasSun ? [{ type: 'value', min: 0, name: 'W/m²', position: 'right', nameTextStyle: { color: t.muted, fontSize: 11 }, axisLabel: { color: t.muted, fontSize: 10 }, splitLine: { show: false } }] : [])],
          series: [
            ...(hasSun ? [{ name: 'Sunlight (W/m²)', type: 'line', yAxisIndex: 1, showSymbol: false, areaStyle: { color: '#fbbf2422' }, lineStyle: { width: 0 }, itemStyle: { color: '#fbbf24' }, z: 0, data: profile.map((h) => h.ghiWm2 ?? null) }] : []),
            ...names.map((n) => ({ name: n, type: 'line', smooth: 0.25, showSymbol: false, lineStyle: { width: 2, color: colorOf(n) }, itemStyle: { color: colorOf(n) }, data: profile.map((h) => h.plants?.[n]?.[ch] ?? null) })),
          ],
        };
      }} />
      <div className="pd-legend static">{names.map((n) => <span key={n}><i style={{ background: colorOf(n) }} />{n}</span>)}{hasSun && <span><i style={{ background: '#fbbf24' }} />Sunlight (modelled)</span>}</div>
    </Card>
  );
}

/* --------------------------------------- long-term: monthly yield, hypotheses, cleaning */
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
  const hyps = diag.hypotheses || [];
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
      {hyps.length > 0 && (
        <Card title="Theories we tested" icon={FlaskConical} span="2" subtitle={`${hyps.length} checks across the plants`} defaultShut>
          <ul className="pd-hyps">{hyps.map((h) => (
            <li key={h.id}><div><b>{h.hypothesis}</b><span className="pd-tag" data-tone={h.status === 'Supported' ? 'accent' : undefined}>{h.status}</span></div><p>{h.evidence}</p>{h.caveat && <small>{h.caveat}</small>}</li>
          ))}</ul>
        </Card>
      )}
      <Card title="Panel cleaning, all plants" icon={Sparkles} span="2" subtitle="Soiling trend and wash log for every plant" defaultShut>
        <PanelCleaningTracker accounts={accounts} referenceName={diag.referencePlant} onInspectDay={onInspectDay} title="Cleaning and soiling" />
      </Card>
    </>
  );
}
export { Trophy };

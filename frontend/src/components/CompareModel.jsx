// Compare plants the right way round: first each plant against its OWN solar model, then those results side by side.
import { Fragment, useEffect, useState } from 'react';
import { Activity, CalendarDays, ChevronDown, Scale, SearchCheck, Sun } from 'lucide-react';
import { getCompareModel } from '../api';
import { lookTimes, spanOf } from '../shadeWords';
import { StopList, groupStops, stopSeries } from './Stops';
import { Card, Chart, Empty, Retry, Skeleton, axisTheme, zoom } from './PlantDashboard';

const f = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? '–' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));
const dayName = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const stamp = (ts) => { const d = new Date(ts + 19_800_000); return `${d.getUTCDate()}/${d.getUTCMonth() + 1} ${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const share = (made, expected) => (expected > 0 && made != null ? Math.round((100 * made) / expected) : null);
export const periodLabel = (start, end) => (start === end ? dayName(start) : `${dayName(start)} to ${dayName(end)}`);

// Only days that have both figures count, so a day without sunlight data cannot make a plant look better or worse.
export function totals(plant, only) {
  const days = plant.days.filter((d) => d.expected != null && d.made != null && (!only || only.has(d.date)));
  const sum = (k) => days.reduce((t, d) => t + (d[k] || 0), 0);
  const expected = sum('expected'); const made = sum('made');
  return { days: days.length, expected, made, stopped: sum('stopped'), shade: sum('shade'), cloud: days.length && days.every((d) => d.cloud == null) ? null : sum('cloud'), other: sum('other'), share: share(made, expected) };
}

export function useModelCompare(ids, start, end, version) {
  const [res, setRes] = useState({});
  const [tick, setTick] = useState(0);
  const key = JSON.stringify([ids, start, end]);
  useEffect(() => {
    let live = true;
    getCompareModel({ accountIds: ids, startDate: start, endDate: end })
      .then((data) => { if (live) setRes({ key, data }); })
      .catch(() => { if (live) setRes((cur) => (cur.key === key && cur.data ? cur : { key, error: true })); });
    return () => { live = false; };
  }, [key, version, tick]); // eslint-disable-line react-hooks/exhaustive-deps
  const mine = res.key === key;
  return { data: mine ? res.data : null, error: mine && res.error, reload: () => { setRes({}); setTick((n) => n + 1); } };
}

function reading(plant, t) {
  if (!t.days) return { text: 'No figures for these days', tone: 'info' };
  if (t.stopped > 0.15 * t.expected) return { text: `Stopped or silent: ${f(t.stopped)} kWh lost`, tone: 'watch' };
  if (plant.windows.length) return { text: `Shade ${plant.windows.map(spanOf).join(' and ')}`, tone: 'issue' };
  if (!plant.shadeJudged) return { text: 'Too few clear days to check shade', tone: 'info' };
  if (t.share < 80) return { text: 'Short, with no shade pattern', tone: 'watch' };
  return { text: 'No shade found', tone: 'good' };
}

const nextCheck = (plant, t) => (plant.windows.length ? `On a sunny day, stand by the panels and look ${lookTimes(plant.windows)} for a wall, tank, tree or antenna casting a shadow.`
  : t.stopped > 0.15 * t.expected ? 'Check that the inverter stayed on and its Wi-Fi connected on those days.'
    : t.share != null && t.share < 80 ? 'Check the panels for dirt, and the direction and tilt in Settings.' : 'Nothing to do.');

// The readings the shade label rests on, one finished day to a row.
function Proof({ plant }) {
  const days = plant.proof.filter((r) => r.rest != null || r.low != null).slice(-7).reverse();
  const low = plant.windows.length ? plant.windows.map(spanOf).join(' and ') : null;
  const cell = (v) => (v == null ? '–' : `${v}%`);
  if (!days.length) return <p className="pd-foot">No finished days to show yet.</p>;
  return (
    <>
      <table className="pd-proof">
        <thead><tr><th>Day</th><th>Clear sky</th>{low && <th>{low}</th>}<th>{low ? 'Other hours' : '08:00 to 16:00'}</th></tr></thead>
        <tbody>{days.map((r) => <tr key={r.date}><td>{dayName(r.date)}</td><td>{cell(r.sky)}</td>{low && <td data-low>{cell(r.low)}</td>}<td>{cell(r.rest)}</td></tr>)}</tbody>
      </table>
      <p className="pd-foot">Shade check, last finished days. Clear sky: how much of a cloudless day's sunlight arrived{low ? ' in those hours' : ''}. The other figures: output against what a cloudless sky should give.</p>
    </>
  );
}

function ExpectedCard({ plants, when, colorOf, onOpenPlant }) {
  const [open, setOpen] = useState(null);
  const rows = plants.map((p) => ({ p, t: totals(p) })).sort((a, b) => (b.t.share ?? -1) - (a.t.share ?? -1));
  return (
    <Card title="Solar model against generated" icon={SearchCheck} span="2" subtitle={`${when}. Each plant has its own model: its place, size and roof angle.`}
      help="Expected is what a healthy plant of this size, at this roof angle, should make from the sunlight at its own place. It is the same figure as on the plant's own page. No plant is measured against another. Tap a plant for the readings behind its label.">
      <div className="pd-cmp" role="table">
        <div className="pd-cmp-row pd-cmp-head" role="row"><span>Plant</span><span>Expected</span><span>Generated</span><span className="pd-cmp-bar" /><span>Share</span><span className="pd-cmp-why">What the data shows</span></div>
        {rows.map(({ p, t }) => {
          const r = reading(p, t); const shown = open === p.id;
          return (
            <Fragment key={p.id}>
              <button type="button" className="pd-cmp-row" aria-expanded={shown} onClick={() => setOpen(shown ? null : p.id)}>
                <span className="pd-cmp-name"><i style={{ background: colorOf(p.name) }} /><b>{p.name}</b><ChevronDown size={14} aria-hidden="true" /><small>{[p.facingCardinal, p.kwp && `${p.kwp} kWp`].filter(Boolean).join(' · ')}</small></span>
                <span>{t.days ? f(t.expected) : '–'}<small>kWh</small></span>
                <span>{t.days ? f(t.made) : '–'}<small>kWh</small></span>
                <span className="pd-cmp-bar" aria-hidden="true"><span><i style={{ width: `${Math.min(100, t.share || 0)}%`, background: colorOf(p.name) }} /></span></span>
                <span><b>{t.share == null ? '–' : `${t.share}%`}</b></span>
                <span className="pd-cmp-why" data-tone={r.tone}>{r.text}</span>
              </button>
              {shown && (
                <div className="pd-cmp-detail">
                  <Proof plant={p} />
                  <p className="pd-foot"><b>Next check:</b> {nextCheck(p, t)}</p>
                  {onOpenPlant && <button type="button" className="pd-linkname" onClick={() => onOpenPlant(p.name)}>Open {p.name}'s page</button>}
                </div>
              )}
            </Fragment>
          );
        })}
      </div>
    </Card>
  );
}

function MissingCard({ plants, when, colorOf }) {
  const rows = plants.map((p) => ({ p, t: totals(p) })).filter((r) => r.t.days).sort((a, b) => (b.t.expected - b.t.made) - (a.t.expected - a.t.made));
  const kwh = (v) => (Math.abs(v) < 0.05 ? '0' : f(v));
  return (
    <Card title="Where the missing energy went" icon={Sun} span="2" subtitle={`${when}, in kWh. Expected minus generated.`}
      help="Likely shade: how far short the plant was during its own repeating shade hours. Stopped or silent: daylight when it made nothing or sent no readings (a power cut, switched off or offline). Likely cloud: while its readings looked like less light, how far short it was of the same hours on its own recent clear days. A dash means there was no clear day to compare with. Not explained: the rest, which can be dirt, the roof details, the panels or error in the sunlight estimate. A minus there means the plant beat the model at other times.">
      <div className="pd-tablewrap"><table className="pd-proof">
        <thead><tr><th>Plant</th><th>Short in total</th><th>Likely shade</th><th>Stopped or silent</th><th>Likely cloud</th><th>Not explained</th></tr></thead>
        <tbody>{rows.map(({ p, t }) => {
          const gap = t.expected - t.made;
          return (
            <tr key={p.id}><td><i className="pd-dot" style={{ background: colorOf(p.name) }} />{p.name}</td>
              <td data-low>{gap <= 0.05 ? 'none' : f(gap)}</td><td>{p.windows.length ? kwh(t.shade) : '–'}</td><td>{kwh(t.stopped)}</td><td>{t.cloud == null ? '–' : kwh(t.cloud)}</td><td>{kwh(t.other)}</td></tr>
          );
        })}</tbody>
      </table></div>
    </Card>
  );
}

function HeadToHead({ plants, when, a, b, setPair }) {
  const A = plants.find((p) => p.id === a); const B = plants.find((p) => p.id === b);
  if (!A || !B) return null;
  const has = (p) => p.days.filter((d) => d.expected != null && d.made != null).map((d) => d.date);
  const both = new Set(has(A).filter((d) => has(B).includes(d)));
  const ta = totals(A, both); const tb = totals(B, both);
  const [hi, lo, th, tl] = ta.made >= tb.made ? [A, B, ta, tb] : [B, A, tb, ta];
  const gap = th.made - tl.made; const anyway = th.expected - tl.expected; const short = gap - anyway;
  const roof = (p) => `${p.name}: ${[p.facingCardinal && `faces ${p.facingCardinal}`, p.tiltDeg != null && `tilt ${Math.round(p.tiltDeg)}°`, p.kwp && `${p.kwp} kWp`].filter(Boolean).join(', ')}`;
  const pick = (value, other, set) => (
    <select value={value} onChange={(e) => set(e.target.value)} aria-label="Plant to compare">{plants.filter((p) => p.id !== other).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
  );
  return (
    <Card title="Head to head" icon={Scale} span="2" subtitle={`Why one made more than the other · ${when}`}
      help="The gap in generation splits into two parts. Expected anyway: what their own solar models already allow for (roof direction and tilt, size, and the sunlight at each place). The rest is one plant falling further short of its own model than the other. Only days with figures for both are counted.">
      <div className="pd-vs">{pick(a, b, (v) => setPair([v, b]))}<span>against</span>{pick(b, a, (v) => setPair([a, v]))}</div>
      {!both.size ? <Empty>No day has figures for both.</Empty> : (
        <>
          <table className="pd-proof">
            <thead><tr><th>{both.size} day{both.size > 1 ? 's' : ''}</th><th>{hi.name}</th><th>{lo.name}</th></tr></thead>
            <tbody>
              <tr><td>Expected by its own model</td><td>{f(th.expected)} kWh</td><td>{f(tl.expected)} kWh</td></tr>
              <tr><td>Generated</td><td>{f(th.made)} kWh</td><td>{f(tl.made)} kWh</td></tr>
              <tr><td>Share of its model</td><td data-low>{th.share}%</td><td data-low>{tl.share}%</td></tr>
            </tbody>
          </table>
          <p className="pd-vs-say"><b>{hi.name} made {f(gap)} kWh more.</b> {anyway >= 0.05 ? `${f(anyway)} kWh of that is expected anyway from their roofs, sizes and sunlight` : anyway <= -0.05 ? `Their roofs, sizes and sunlight would have put ${lo.name} ${f(-anyway)} kWh ahead` : 'Their roofs, sizes and sunlight expect the same from both'}; {short >= 0.05 ? `${f(short)} kWh is ${lo.name} falling further short of its own model.` : 'neither fell further short of its own model than the other.'}</p>
          <p className="pd-foot">{roof(hi)}. {roof(lo)}. These come from Settings; a wrong direction or size changes the split.</p>
        </>
      )}
    </Card>
  );
}

function DayByDay({ plants, colorOf }) {
  const dates = plants[0]?.days.map((d) => d.date) || [];
  const rows = [...plants].sort((a, b) => (totals(b).share ?? -1) - (totals(a).share ?? -1));
  return (
    <Card title="Day by day" icon={CalendarDays} span="2" subtitle="Generated as a share of that day's own model. Cloud is already in the model.">
      <div className="pd-tablewrap"><table className="pd-proof pd-heat">
        <thead><tr><th>Plant</th>{dates.map((d) => <th key={d}>{dayName(d)}</th>)}</tr></thead>
        <tbody>{rows.map((p) => (
          <tr key={p.id}><td><i className="pd-dot" style={{ background: colorOf(p.name) }} />{p.name}</td>
            {p.days.map((d) => { const s = share(d.made, d.expected); return <td key={d.date} data-level={s == null ? undefined : s < 60 ? 'far' : s < 75 ? 'short' : undefined} title={s == null ? 'No figure' : `${f(d.made)} of ${f(d.expected)} kWh`}>{s == null ? '–' : `${s}%`}</td>; })}
          </tr>
        ))}</tbody>
      </table></div>
    </Card>
  );
}

function PowerCard({ plants, colorOf, pair, stops, manyDays }) {
  const [chosen, setChosen] = useState(null);
  const ids = (chosen || pair).filter((id) => plants.some((p) => p.id === id));
  const shown = plants.filter((p) => ids.includes(p.id));
  const groups = groupStops(stops, shown.map((p) => p.name));
  const toggle = (id) => setChosen(ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id]);
  return (
    <Card title="Power through the day" icon={Activity} span="2" subtitle="Solid line: what the plant made. Dashed line: what its own model expected.">
      <div className="pd-legend">{plants.map((p) => <button type="button" key={p.id} aria-pressed={ids.includes(p.id)} onClick={() => toggle(p.id)}><i style={{ background: colorOf(p.name) }} />{p.name}</button>)}</div>
      {!shown.length ? <Empty>Pick a plant to draw.</Empty> : (
        <Chart height={300} label="Generated and expected power over time" deps={[plants, ids.join(), stops]} build={(t) => {
          const ax = axisTheme(t);
          return {
            grid: { left: 42, right: 12, top: 18, bottom: 62 },
            tooltip: { trigger: 'axis', formatter: (ps) => `<b>${stamp(ps[0].value[0])}</b><br/>${ps.map((x) => `${x.marker} ${x.seriesName} <b>${f(x.value[1], 2)} kW</b>`).join('<br/>')}` },
            xAxis: { type: 'time', ...ax.x, axisLabel: { ...ax.x.axisLabel, hideOverlap: true, formatter: (v) => stamp(v).replace(' ', '\n') } },
            yAxis: { type: 'value', name: 'kW', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
            dataZoom: zoom(t),
            series: [...shown.flatMap((p) => [
              { name: `${p.name} made`, type: 'line', showSymbol: false, connectNulls: false, lineStyle: { width: 2, color: colorOf(p.name) }, itemStyle: { color: colorOf(p.name) }, data: p.series.map((r) => [r[0], r[1]]) },
              { name: `${p.name} expected`, type: 'line', showSymbol: false, lineStyle: { width: 1.5, type: 'dashed', color: colorOf(p.name) }, itemStyle: { color: colorOf(p.name) }, data: p.series.map((r) => [r[0], r[2]]) },
            ]), stopSeries(t, shown.length > 2 ? groups.filter((g) => g.cause !== 'shade') : groups, { labels: !manyDays, named: shown.length > 1 })],
          };
        }} />
      )}
      {shown.length > 0 && <StopList plants={stops} groups={groups} dated={manyDays} />}
    </Card>
  );
}

export default function CompareModel({ stops, ids, start, end, version, colorOf, preferred, onOpenPlant }) {
  const { data, error, reload } = useModelCompare(ids, start, end, version);
  const [picked, setPair] = useState(null);
  if (error) return <Card title="Comparison" icon={Scale} span="2"><Retry what="comparison" onRetry={reload} /></Card>;
  if (!data) return <><Card span="2"><Skeleton h={34} /><Skeleton h={260} /></Card><Card span="2"><Skeleton h={34} /><Skeleton h={190} /></Card></>;
  const plants = data.plants;
  const when = periodLabel(data.startDate, data.endDate);
  // To start with: the plant being viewed against the one furthest short of its own model.
  const known = (pair) => pair && pair.every((id) => plants.some((p) => p.id === id)) && pair[0] !== pair[1];
  const first = plants.find((p) => p.id === preferred) || plants[0];
  const worst = [...plants].filter((p) => p.id !== first?.id).sort((a, b) => (totals(a).share ?? 999) - (totals(b).share ?? 999))[0];
  const pair = known(picked) ? picked : [first?.id, worst?.id];
  return (
    <>
      <ExpectedCard plants={plants} when={when} colorOf={colorOf} onOpenPlant={onOpenPlant} />
      <MissingCard plants={plants} when={when} colorOf={colorOf} />
      <HeadToHead plants={plants} when={when} a={pair[0]} b={pair[1]} setPair={setPair} />
      <DayByDay plants={plants} colorOf={colorOf} />
      <PowerCard plants={plants} colorOf={colorOf} pair={pair} stops={stops} manyDays={data.startDate !== data.endDate} />
    </>
  );
}

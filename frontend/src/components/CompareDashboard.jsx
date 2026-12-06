import { isNearby } from '../geo';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, ArrowLeftRight, BarChart3, CalendarDays, Check, Cloud, Download, Gauge, Medal, Plus, Settings2, Sparkles, Sunrise, TowerControl, TriangleAlert, Users, Zap,
} from 'lucide-react';
import { getDiagnostics, getExportUrl, postWeatherContribution } from '../api';
import { contributeWeather } from '../weatherContribute';
import { isDaylightIST, toSolarDatetimeInput } from '../solarTime';
import { Card, Chart, Empty, InsightsCard, More, Retry, Segmented, Skeleton, axisTheme, zoom } from './PlantDashboard';
import { DayChannels, LongTerm, Moment, MomentHint, PairGap, PlantCards, Scorecard } from './CompareDetails';
import './dashboard.css';

const COLORS = ['#f59e0b', '#38bdf8', '#a78bfa', '#34d399', '#f472b6', '#fb923c', '#22d3ee', '#a3e635'];
const HOUR = 3_600_000;
const PERIODS = [['today', 'Today'], ['yesterday', 'Yesterday'], ['recent', 'Since yesterday'], ['72h', '3 days'], ['168h', '7 days']];
const f = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? '–' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));
const pct = (v) => `${Math.round(v)}%`;
const hhmm = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const stamp = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')} ${hhmm(ts)}`; };

function rangeFor(period, custom) {
  const now = new Date();
  const yesterday = toSolarDatetimeInput(new Date(now.getTime() - 24 * HOUR)).slice(0, 10);
  const nowInput = toSolarDatetimeInput(now);
  if (period === 'custom' && custom) return custom;
  if (period === 'recent') return [`${yesterday}T00:00`, nowInput];
  if (period === 'today') return [`${nowInput.slice(0, 10)}T00:00`, nowInput];
  if (period === 'yesterday') return [`${yesterday}T00:00`, `${yesterday}T23:59`];
  return [toSolarDatetimeInput(new Date(now.getTime() - Number.parseInt(period, 10) * HOUR)), nowInput];
}

/* ----------------------------------------------------------------- data */
function useDiagnostics({ ids, reference, period, custom, guide, active, version }) {
  const [res, setRes] = useState({ key: null });
  const [tick, setTick] = useState(0);
  const contributed = useRef({});
  const [start, end] = useMemo(() => rangeFor(period, custom), [period, custom, version, tick]);
  // A range that ended more than an hour ago cannot change, so a new overview reading must not re-fetch it.
  const live = isDaylightIST() && end >= toSolarDatetimeInput(new Date(Date.now() - 3_600_000));
  const baseKey = JSON.stringify([ids, reference, period, custom, guide]);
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

const CATEGORY = {
  leader: 'Reference', dc_derate: 'Lower DC current', afternoon_shade: 'Weak afternoons', morning_shade: 'Weak mornings',
  grid_limited: 'Grid limited', inverter: 'Low conversion', healthy: 'In line', needs_details: 'Needs details', insufficient_data: 'Not enough data',
};
const label = (c) => CATEGORY[c] || String(c || '').replace(/_/g, ' ');

/* -------------------------------------------------------------- insights */
function buildCompareInsights(diag) {
  const names = Object.keys(diag.plants);
  const ref = diag.referencePlant;
  const spec = (n) => diag.devices?.[n]?.parsedSpec;
  const out = [];
  for (const n of names.filter((x) => x !== ref)) {
    const rc = diag.rootCauses?.[n]; if (!rc) continue;
    if (rc.gapPct == null) {
      out.push({ key: `plant-${n}`, Icon: Users, tone: 'info', rank: 4, title: `${n} cannot be compared fairly yet`, body: `Without ${n}'s panel size a gap to ${ref} would only measure how big the plants are. Add its size and location in plant settings.`, cta: 'site',
        learn: { what: 'A fair comparison divides each plant by its own size and judges it against the sunlight at its own location.', why: 'Size and place are missing for this plant.', action: 'Open plant settings and enter the panel count and watts, location, tilt and direction.' } });
      continue;
    }
    const gap = rc.gapPct; const abs = Math.abs(gap);
    const known = rc.capacityVerified !== false && !!spec(n)?.facingCardinal;
    const sameFacing = spec(n)?.facingCardinal && spec(n)?.facingCardinal === spec(ref)?.facingCardinal;
    const dirNote = known && !sameFacing && abs < 10 && gap < 0;
    const tone = gap >= -3 ? 'good' : dirNote ? 'info' : known ? (abs >= 15 ? 'issue' : 'watch') : 'watch';
    const title = abs < 3 ? `${n} matches ${ref}`
      : dirNote ? `${n} is ${pct(abs)} behind ${ref}; a different roof direction may explain part of it`
      : !known ? `${n} is ${pct(abs)} ${gap < 0 ? 'behind' : 'ahead of'} ${ref}, but the cause cannot be told yet`
        : gap < 0 ? `${n}: ${rc.headline}` : `${n} is ${pct(abs)} ahead of ${ref}`;
    out.push({
      key: `plant-${n}`, Icon: Users, tone, rank: tone === 'issue' ? 0 : tone === 'watch' ? 1 : 5, title,
      body: rc.summarySentence,
      cta: known ? undefined : 'site',
      learn: {
        what: `${rc.observedLabel}. ${(rc.reasons || []).slice(0, 2).join(' ')}`,
        why: `${rc.possibleCauseLabel}.${known ? '' : ' Direction, panel count or size is missing for this plant, so this is a pointer and not a verdict.'}${sameFacing ? '' : ' The plants face different ways, which alone changes when in the day each one peaks.'}`,
        action: (rc.actions || []).join(' ') || 'No action needed.',
      },
    });
  }
  // dips that hit several plants in the same ten minutes are the grid, not the roofs
  const drops = (diag.events || []).filter((e) => e.type === 'mppt_transition_drop');
  const clusters = [];
  for (const e of [...drops].sort((x, y) => x.ts - y.ts)) {
    const last = clusters.at(-1);
    if (last && e.ts - last.end <= 10 * 60_000) { last.end = e.ts; last.plants.add(e.plant); } else clusters.push({ end: e.ts, plants: new Set([e.plant]) });
  }
  // Only plants a few km apart share a feeder and a sky. Elsewhere, matching dips are a pointer, not proof of the grid.
  const plantPlace = (n) => diag.plants[n]?.siteMeta;
  const closeSet = (set) => { const list = [...set]; return list.length >= 2 && list.every((x, i) => list.every((y, j) => i === j || isNearby(plantPlace(x), plantPlace(y)))); };
  const sharedClusters = clusters.filter((k) => k.plants.size >= 2);
  const shared = sharedClusters.filter((k) => closeSet(k.plants)).length;
  const sharedFar = sharedClusters.length - shared;
  const peakV = Math.max(...names.map((n) => diag.plants[n].maxGridVolt || 0));
  if (shared >= 1) {
    out.push({
      key: 'shared', Icon: TowerControl, tone: 'watch', rank: 0,
      title: `${shared} output dip${shared > 1 ? 's' : ''} at the same minutes in nearby plants`,
      body: `Grid voltage reached ${Math.round(peakV)} V (warning ${Math.round(diag.voltThreshold)} V). These plants are close together, so they can share a cloud as well as a feeder. It points at the grid only if each plant's own page shows its string voltage rising and current falling at those minutes.`,
      learn: {
        what: 'When the local grid voltage is too high, every inverter on the feeder reduces its power for a few minutes. On a chart it looks like a sudden dip in full sun.',
        why: 'Midday is when most rooftop plants export together, which pushes the voltage up. Matching dips can also be one cloud passing over close plants, so check the voltage signature on each plant page.',
        action: 'Report the times to the electricity board. A single plant with a dip no neighbour has is the one to check for shade or a fault.',
      },
    });
  }
  if (sharedFar >= 1) {
    out.push({
      key: 'shared-far', Icon: Cloud, tone: 'info', rank: 4,
      title: `${sharedFar} dip${sharedFar > 1 ? 's' : ''} at the same minutes in plants in different places`,
      body: 'These plants are not close enough to share a feeder or a sky, so this is not proof of a grid problem.',
      learn: {
        what: 'Output fell at the same minutes at plants that are several kilometres apart.',
        why: 'A broad cloud band, a regional grid event or a FoxCloud data gap can reach several places together. A local grid trim cannot, because each plant sits on its own feeder.',
        action: 'Check each plant on its own page: its grid voltage and its own sunlight data say more than the match in time.',
      },
    });
  }
  for (const x of diag.findings || []) {
    if (shared && /^overvolt/.test(x.id)) continue;
    out.push({ key: `finding-${x.id}`, Icon: Zap, tone: x.evidenceStrength === 'High' ? 'watch' : 'info', rank: 3, title: x.title, body: `${x.observed} ${x.supportingMetrics || ''}`.trim(), learn: { what: x.observed, why: (x.possibleExplanations || []).join(' '), action: x.furtherTest || 'No action needed.' } });
  }
  for (const h of diag.hypotheses || []) {
    out.push({ key: `hyp-${h.id}`, Icon: Sparkles, tone: 'info', rank: 6, title: `${h.status}: ${h.hypothesis}`, body: h.evidence, learn: { what: h.hypothesis, why: h.evidence, action: h.caveat || 'No action needed.' } });
  }
  return out.sort((a, b) => a.rank - b.rank);
}

/* ------------------------------------------------------------ leaderboard */
function Leaderboard({ diag, colorOf, onOpenSettings, onOpenPlant }) {
  const ref = diag.referencePlant;
  // Rank by each plant's output against ITS OWN sunlight model, so a plant under a clearer sky or of a different size does not win by luck.
  const score = (n) => { const w = diag.weather?.plants?.[n]; return w?.weatherOwn && w.actualVsExpectedPct != null && diag.plants[n]?.dcCapacityKwp ? w.actualVsExpectedPct : null; };
  const all = Object.keys(diag.plants).map((n) => ({ n, s: score(n), c: diag.comparison?.plants?.[n], rc: diag.rootCauses?.[n], spec: diag.devices?.[n]?.parsedSpec, p: diag.plants[n], tilted: diag.weather?.plants?.[n]?.tilted }));
  const hasPlace = (r) => Number.isFinite(Number(r.p.siteMeta?.latitude)) && Number.isFinite(Number(r.p.siteMeta?.longitude)) && Number(r.p.dcCapacityKwp) > 0;
  // Plants that do have a place and a size but got no sky score: the sunlight provider is not answering (daily limit or outage).
  // Say that, and still rank them by kWh per kWp over the same matched intervals instead of showing nothing.
  const skyDown = all.some((r) => r.s == null && hasPlace(r));
  const fallback = skyDown ? all.filter((r) => r.s == null && hasPlace(r) && Number.isFinite(Number(r.c?.specificYield))) : [];
  const ranked = all.filter((r) => r.s != null).sort((a, b) => b.s - a.s);
  const byYield = fallback.map((r) => ({ ...r, y: Number(r.c.specificYield) })).sort((a, b) => b.y - a.y);
  const unranked = all.filter((r) => r.s == null && !fallback.includes(r));
  const refScore = score(ref);
  const max = Math.max(...ranked.map((r) => r.s), 100);
  return (
    <Card title="Who is doing best for its own sky" icon={Medal} span="2" subtitle="Each plant's output against the sunlight at its own location"
      help="Every plant is judged against what the sunlight at its own place should give it, using its own size, so a bigger plant or a sunnier town does not win by luck. 100% means the plant made what its sunlight model expects. A plant without a location or size cannot be judged this way, so it is listed separately instead of being ranked.">
      {ranked.length === 0 && byYield.length === 0 && (all.some((r) => !hasPlace(r))
        ? <p className="pd-note"><TriangleAlert size={14} aria-hidden="true" /> Add a location and a size for a plant to rank it fairly.</p>
        : <p className="pd-note"><TriangleAlert size={14} aria-hidden="true" /> Sunlight data is not available right now, and there is not enough matched output in this period to rank by kWh per kWp. Try a longer period.</p>)}
      {byYield.length > 0 && (
        <>
          <p className="pd-note"><TriangleAlert size={14} aria-hidden="true" /> There is no usable sunlight score for this period (too early in the day for a fair ratio, or the weather service is not answering), so these plants are ranked by kWh per kWp over the same time. Different roof directions will differ here.</p>
          <ol className="pd-rank">
            {byYield.map((r, i) => (
              <li key={r.n}>
                <span className="pd-rank-n" style={{ background: `${colorOf(r.n)}22`, color: colorOf(r.n) }}>{i + 1}</span>
                <div className="pd-rank-main">
                  <div className="pd-rank-head">
                    {onOpenPlant ? <button type="button" className="pd-linkname" onClick={() => onOpenPlant(r.n)}>{r.n}</button> : <strong>{r.n}</strong>}
                    {r.spec?.facingCardinal && <span className="pd-tag">{r.spec.facingCardinal} {Math.round(r.spec.facingDeg)}°</span>}
                    {r.p.dcCapacityKwp && <span className="pd-tag">{r.p.dcCapacityKwp} kWp</span>}
                    {r.n === ref && <span className="pd-tag" data-tone="accent">Reference</span>}
                  </div>
                  <span className="pd-track"><i style={{ width: `${Math.max(3, (r.y / byYield[0].y) * 100)}%`, background: colorOf(r.n) }} /></span>
                </div>
                <div className="pd-rank-val"><b>{f(r.y, 2)}</b><small>kWh/kWp</small></div>
              </li>
            ))}
          </ol>
        </>
      )}
      <ol className="pd-rank">
        {ranked.map((r, i) => {
          const gap = refScore != null && r.n !== ref ? r.s - refScore : null;
          return (
            <li key={r.n}>
              <span className="pd-rank-n" style={{ background: `${colorOf(r.n)}22`, color: colorOf(r.n) }}>{i + 1}</span>
              <div className="pd-rank-main">
                <div className="pd-rank-head">
                  {onOpenPlant ? <button type="button" className="pd-linkname" onClick={() => onOpenPlant(r.n)}>{r.n}</button> : <strong>{r.n}</strong>}
                  {r.spec?.facingCardinal && <span className="pd-tag">{r.spec.facingCardinal} {Math.round(r.spec.facingDeg)}°</span>}
                  {r.p.dcCapacityKwp && <span className="pd-tag">{r.p.dcCapacityKwp} kWp</span>}
                  {r.n === ref && <span className="pd-tag" data-tone="accent">Reference</span>}
                  {r.tilted === false && <span className="pd-tag" data-tone="watch" title="Direction or tilt not set, so the sunlight model is approximate">approximate</span>}
                </div>
                <span className="pd-track"><i style={{ width: `${Math.max(3, (r.s / max) * 100)}%`, background: colorOf(r.n) }} /></span>
                <small className="pd-rank-sub">{f(r.c?.specificYield, 2)} kWh/kWp in the matched intervals (not weather-adjusted)</small>
              </div>
              <div className="pd-rank-val"><b>{f(r.s, 0)}%</b><small>of its sunlight</small>{gap != null && <em data-neg={gap < -8}>{Math.abs(gap) < 8 ? 'level' : `${gap >= 0 ? '+' : ''}${f(gap, 0)} pts`}</em>}</div>
            </li>
          );
        })}
      </ol>
      {unranked.length > 0 && (
        <div className="pd-unranked">
          <p className="pd-note"><TriangleAlert size={14} aria-hidden="true" /> Not ranked: {unranked.map((r) => r.n).join(', ')}. {unranked.some((r) => !hasPlace(r)) ? `${unranked.length > 1 ? 'They need' : 'It needs'} a location and a panel size before ${unranked.length > 1 ? 'they' : 'it'} can be judged against ${unranked.length > 1 ? 'their' : 'its'} own sky.` : 'Not enough matched output in this period yet.'}</p>
          <ul className="pd-rank-un">{unranked.map((r) => <li key={r.n}><strong>{r.n}</strong><small>{f(r.c?.specificYield, 2)} kWh/kWp matched, no sky model</small></li>)}</ul>
          {onOpenSettings && <button className="pd-linkbtn" onClick={onOpenSettings}>Add plant details</button>}
        </div>
      )}
      <p className="pd-foot">{diag.comparison?.matchedIntervals ?? '–'} of {diag.comparison?.possibleIntervals ?? '–'} daytime intervals matched across all plants · {diag.comparison?.usableDays ?? '–'} of {diag.comparison?.totalDays ?? '–'} days usable</p>
    </Card>
  );
}

/* --------------------------------------------------------------- timeline */
const METRICS = [
  ['ac', 'AC power', 'generationPower', 'kW'], ['dc', 'DC power', 'pvPower', 'kW'], ['volt', 'DC voltage', 'pv1Volt', 'V'], ['cur', 'DC current', 'pv1Current', 'A'],
  ['grid', 'Grid voltage', 'RVolt', 'V'], ['freq', 'Frequency', 'RFreq', 'Hz'], ['temp', 'Inverter temp', 'invTemp', '°C'], ['eff', 'Efficiency', 'efficiencyPct', '%'], ['rel', 'Share of reference', 'relRatio', '%'],
];
function Timeline({ diag, colorOf }) {
  const [metric, setMetric] = useState('ac');
  const [hidden, setHidden] = useState({});
  const [moment, setMoment] = useState(null);
  const names = Object.keys(diag.plants);
  const [, , key, unit] = METRICS.find((m) => m[0] === metric);
  const series = names.map((n) => {
    const pts = (diag.waveform || []).map((w) => [w.ts, w[`${n}__${key}`]]).filter((p) => p[1] != null && !(metric === 'grid' && p[1] < 50));
    return { n, pts: key === 'relRatio' ? pts.map((p) => [p[0], p[1] * 100]) : pts };
  });
  const latest = (s) => s.pts.at(-1)?.[1];
  return (
    <Card title="Side by side through time" icon={Activity} span="2" subtitle="Every plant on the same clock. Drag the bar below the chart, or scroll and pinch, to zoom."
      aside={<Segmented label="Metric" value={metric} onChange={setMetric} options={METRICS.map((m) => [m[0], m[1]])} />}>
      <Chart height={300} label={`${key} over time`} onTime={(ts) => setMoment(ts)} deps={[diag, metric, JSON.stringify(hidden)]} build={(t) => {
        const ax = axisTheme(t);
        return {
          grid: { left: 42, right: 12, top: 18, bottom: 62 },
          tooltip: { trigger: 'axis', formatter: (ps) => `<b>${stamp(ps[0].value[0])}</b><br/>${ps.map((p) => `${p.marker} ${p.seriesName} <b>${f(p.value[1], unit === 'Hz' ? 2 : 1)} ${unit}</b>`).join('<br/>')}` },
          xAxis: { type: 'time', ...ax.x, axisLabel: { ...ax.x.axisLabel, hideOverlap: true, margin: 10, formatter: (v) => `${stamp(v).slice(0, 5)}
${hhmm(v)}` } },
          yAxis: { type: 'value', scale: !['ac', 'dc', 'cur'].includes(metric), name: unit, nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
          dataZoom: zoom(t),
          series: series.filter((s) => !hidden[s.n]).map((s, i, arr) => ({
            name: s.n, type: 'line', showSymbol: false, smooth: 0.15, connectNulls: false, lineStyle: { width: 1.7, color: colorOf(s.n) }, itemStyle: { color: colorOf(s.n) }, data: s.pts,
            ...(i === 0 && metric === 'grid' ? { markLine: { symbol: 'none', silent: true, data: [{ yAxis: diag.voltThreshold, label: { formatter: `${Math.round(diag.voltThreshold)} V guide`, color: t.muted, fontSize: 10 }, lineStyle: { color: '#ef4444', type: 'dashed' } }] } } : {}),
            ...(i === 0 && metric === 'rel' ? { markLine: { symbol: 'none', silent: true, data: [{ yAxis: 100, label: { formatter: diag.referencePlant, color: t.muted, fontSize: 10 }, lineStyle: { color: t.muted, type: 'dashed' } }] } } : {}),
            z: arr.length - i,
          })),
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

/* ------------------------------------------------------- shape of the day */
function DayShape({ diag, colorOf }) {
  const names = Object.keys(diag.plants);
  const parts = [['morning', 'Morning'], ['midday', 'Midday'], ['afternoon', 'Afternoon']];
  const hours = (diag.hourlyProfile || []).filter((h) => names.some((n) => h.plants?.[n]?.n >= 3));
  const [kind, setKind] = useState('acKw');
  return (
    <>
      <Card phoneShut title="Morning, midday, afternoon" icon={Sunrise} subtitle={`Each plant as a share of ${diag.referencePlant}`}
        help="A bar at 100% matches the reference. Plants that face differently swap places across the day: an east-facing plant leads in the morning and trails in the afternoon. A gap at only one time of day points to shade or direction, a gap at all times points to size, dirt or the inverter.">
        <Chart height={250} label="Share of reference by part of day" deps={[diag]} build={(t) => {
          const ax = axisTheme(t);
          return {
            grid: { left: 40, right: 8, top: 20, bottom: 26 },
            tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '–' : `${f(v, 0)}%`) },
            xAxis: { type: 'category', data: parts.map((p) => p[1]), ...ax.x },
            yAxis: { type: 'value', min: 0, ...ax.y },
            series: names.map((n, i) => ({
              name: n, type: 'bar', barMaxWidth: 22, itemStyle: { color: colorOf(n), borderRadius: [4, 4, 0, 0] },
              data: parts.map(([k]) => { const v = diag.periods?.[n]?.[k]?.meanRatioVsRef; return v == null ? null : v * 100; }),
              ...(i === 0 ? { markLine: { symbol: 'none', silent: true, data: [{ yAxis: 100, label: { show: false }, lineStyle: { color: t.muted, type: 'dashed' } }] } } : {}),
            })),
          };
        }} />
        <div className="pd-legend static">{names.map((n) => <span key={n}><i style={{ background: colorOf(n) }} />{n}</span>)}</div>
      </Card>
      <Card phoneShut title="Average day by hour" icon={BarChart3} subtitle="Typical output in each hour over the chosen days"
        aside={<Segmented label="Side" value={kind} onChange={setKind} options={[['acKw', 'AC power'], ['dcKw', 'DC power']]} />}>
        {hours.length < 2 ? <Empty>Not enough overlapping hours yet.</Empty> : (
          <Chart height={250} label="Average output by hour" deps={[diag, kind]} build={(t) => {
            const ax = axisTheme(t);
            return {
              grid: { left: 40, right: 8, top: 18, bottom: 26 },
              tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '–' : `${f(v, 2)} kW`) },
              xAxis: { type: 'category', data: hours.map((h) => h.label), ...ax.x },
              yAxis: { type: 'value', min: 0, name: 'kW', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
              series: names.map((n) => ({ name: n, type: 'line', smooth: 0.25, showSymbol: false, lineStyle: { width: 2, color: colorOf(n) }, itemStyle: { color: colorOf(n) }, data: hours.map((h) => h.plants?.[n]?.[kind] ?? null) })),
            };
          }} />
        )}
        <div className="pd-legend static">{names.map((n) => <span key={n}><i style={{ background: colorOf(n) }} />{n}</span>)}</div>
      </Card>
    </>
  );
}

/* ------------------------------------------------------- days and power bands */
function DaysAndBands({ diag, colorOf }) {
  const names = Object.keys(diag.plants);
  const days = Object.keys(diag.comparison?.byDate || {}).sort();
  const bins = (diag.conditionBinsFaultFree?.length ? diag.conditionBinsFaultFree : diag.conditionBins || []).filter((b) => names.some((n) => b.plants?.[n]?.n >= 5));
  return (
    <>
      <Card phoneShut title="Day by day" icon={CalendarDays} subtitle="Energy in the matched intervals of each day">
        {!days.length ? <Empty>No complete day in this range yet.</Empty> : (
          <>
            <Chart height={240} label="Energy per day" deps={[diag]} build={(t) => {
              const ax = axisTheme(t);
              return {
                grid: { left: 40, right: 8, top: 18, bottom: 26 },
                tooltip: { trigger: 'axis', valueFormatter: (v) => `${f(v, 1)} kWh` },
                xAxis: { type: 'category', data: days.map((d) => d.slice(5)), ...ax.x },
                yAxis: { type: 'value', name: 'kWh', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
                series: names.map((n) => ({ name: n, type: 'bar', barMaxWidth: 20, itemStyle: { color: colorOf(n), borderRadius: [4, 4, 0, 0] }, data: days.map((d) => diag.comparison.byDate[d]?.energyKwh?.[n] ?? null) })),
              };
            }} />
            <div className="pd-legend static">{names.map((n) => <span key={n}><i style={{ background: colorOf(n) }} />{n}</span>)}</div>
            <p className="pd-foot">{days.map((d) => `${d.slice(5)}: ${diag.comparison.byDate[d].matchedIntervals} of ${diag.comparison.byDate[d].possibleIntervals} intervals matched`).join(' · ')}</p>
          </>
        )}
      </Card>
      <Card phoneShut title="At the same power level" icon={Gauge} subtitle={`Output of each plant when ${diag.referencePlant} makes the same power`}
        help="Intervals are grouped by how much power the reference was making. Inside each group, a plant at 100% delivers the same as the reference. A plant that is fine when the sun is weak but falls behind when it is strong is usually limited by the inverter, its string voltage, or heat.">
        {!bins.length ? <Empty>Not enough overlapping readings yet.</Empty> : (
          <>
            <Chart height={240} label="Share of reference by power band" deps={[diag]} build={(t) => {
              const ax = axisTheme(t);
              return {
                grid: { left: 40, right: 8, top: 18, bottom: 40 },
                tooltip: { trigger: 'axis', valueFormatter: (v) => (v == null ? '–' : `${f(v, 0)}%`) },
                xAxis: { type: 'category', data: bins.map((b) => b.bin.replace(' kW', '')), ...ax.x, axisLabel: { ...ax.x.axisLabel, hideOverlap: true } },
                yAxis: { type: 'value', min: 0, ...ax.y },
                series: names.map((n, i) => ({
                  name: n, type: 'line', smooth: 0.2, symbolSize: 6, lineStyle: { width: 2, color: colorOf(n) }, itemStyle: { color: colorOf(n) },
                  data: bins.map((b) => { const p = b.plants?.[n]; return p && p.n >= 5 && p.medianRatio != null ? p.medianRatio * 100 : null; }),
                  ...(i === 0 ? { markLine: { symbol: 'none', silent: true, data: [{ yAxis: 100, label: { show: false }, lineStyle: { color: t.muted, type: 'dashed' } }] } } : {}),
                })),
              };
            }} />
            <div className="pd-legend static">{names.map((n) => <span key={n}><i style={{ background: colorOf(n) }} />{n}</span>)}</div>
            <ul className="pd-patterns">{names.filter((n) => diag.plateauAnalysis?.[n]).map((n) => <li key={n}><i style={{ background: colorOf(n) }} /><b>{n}</b><span>{diag.plateauAnalysis[n].pattern}</span><small>{pct((diag.plateauAnalysis[n].lowPowerMeanRatio ?? 0) * 100)} at low power, {pct((diag.plateauAnalysis[n].highPowerMeanRatio ?? 0) * 100)} at high</small></li>)}</ul>
          </>
        )}
      </Card>
    </>
  );
}

/* -------------------------------------------------------------------- events */
function EventsCard({ diag, colorOf }) {
  const kinds = { mppt_transition_drop: 'Output drop', mppt_transition_jump_up: 'Output recovery', grid_overvoltage: 'High grid voltage' };
  // events of the same kind within 10 minutes become one incident, with every plant it touched
  const groups = [];
  for (const e of [...(diag.events || [])].sort((a, b) => b.ts - a.ts)) {
    const g = groups.find((x) => x.type === e.type && Math.abs(x.ts - e.ts) <= 10 * 60_000);
    if (g) { g.plants.add(e.plant); g.items.push(e); } else groups.push({ type: e.type, ts: e.ts, time: e.time, severity: e.severity, plants: new Set([e.plant]), items: [e] });
  }
  const row = (g, i) => (
    <li key={`${g.ts}-${g.type}-${i}`} data-sev={g.severity}>
      <span className="pd-ev-dot" style={{ background: colorOf([...g.plants][0]) }} />
      <div>
        <b>{kinds[g.type] || g.type}</b> <small>{g.time}</small>
        <p>{g.plants.size > 1 ? `Hit ${[...g.plants].join(' and ')} at the same minutes: a wide cloud, a regional grid event or a data gap are all possible. Open each plant to see its string voltage at that time.` : `${[...g.plants][0]}: ${g.items[0].summary}`}</p>
      </div>
    </li>
  );
  const counts = Object.entries(groups.reduce((a, g) => ({ ...a, [kinds[g.type] || g.type]: (a[kinds[g.type] || g.type] || 0) + 1 }), {}));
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

/* ------------------------------------------------------------ technical tabs */
const Table = ({ head, rows }) => (
  <div className="pd-tablewrap"><table className="pd-table"><thead><tr>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead><tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody></table></div>
);
function Technical({ diag, colorOf }) {
  const [tab, setTab] = useState('mppt');
  const names = Object.keys(diag.plants);
  const ref = diag.referencePlant;
  const pts = diag.mppt?.points || [];
  const intra = diag.correlations?.intraPlant?.[ref] || [];
  const rollKeys = [...new Set((diag.rollingCorrelation || []).flatMap((r) => Object.keys(r)).filter((k) => k !== 'ts'))];
  return (
    <Card phoneShut title="Technical details" icon={Settings2} span="2" subtitle="The full evidence behind the findings"
      aside={<Segmented label="Detail" value={tab} onChange={setTab} options={[['mppt', 'Operating points'], ['corr', 'Correlation'], ['fit', 'Fit vs reference'], ['fw', 'Firmware'], ['wx', 'Sunlight']]} />}>
      {tab === 'mppt' && (
        <>
          <Chart height={260} label="Panel voltage and current" deps={[diag]} build={(t) => {
            const ax = axisTheme(t);
            return {
              grid: { left: 42, right: 12, top: 18, bottom: 34 },
              tooltip: { trigger: 'item', formatter: (p) => `${p.marker} ${p.seriesName}<br/><b>${f(p.value[0], 0)} V · ${f(p.value[1], 1)} A</b>` },
              xAxis: { type: 'value', scale: true, name: 'V', nameTextStyle: { color: t.muted, fontSize: 11 }, ...ax.x, splitLine: { lineStyle: { color: t.line, type: 'dashed' } } },
              yAxis: { type: 'value', name: 'A', nameTextStyle: { color: t.muted, fontSize: 11, align: 'right' }, ...ax.y },
              series: names.map((n) => ({ name: n, type: 'scatter', symbolSize: 5, itemStyle: { color: colorOf(n), opacity: 0.55 }, data: pts.filter((p) => p.plant === n && p.pv1Current > 0.5).map((p) => [p.pv1Volt, p.pv1Current]) })),
            };
          }} />
          <div className="pd-legend static">{names.map((n) => <span key={n}><i style={{ background: colorOf(n) }} />{n}</span>)}</div>
          <Table head={['Plant', 'Typical V', 'Typical A', `Time above ${Math.round(diag.voltThreshold)} V`, 'Power at high V', 'Power at normal V']}
            rows={names.map((n) => { const r = diag.mppt?.regimes?.[n] || {}; return [n, `${f(r.medianVolt, 0)} V`, `${f(r.medianCurrent, 1)} A`, `${f(r.highVoltTimeWeightedPct, 1)}%`, `${f(r.highVoltMeanPower, 2)} kW`, `${f(r.nominalVoltMeanPower, 2)} kW`]; })} />
          <p className="pd-foot">Each dot is one reading. A plant sitting at higher voltage and lower current than the others runs a different string layout or is held back by the inverter.</p>
        </>
      )}
      {tab === 'corr' && (
        <>
          <Table head={['Plant', `Pearson vs ${ref}`, 'Spearman', 'Readings', 'Coverage']} rows={names.map((n) => { const c = diag.correlations?.plantVsPlantRaw?.[ref]?.[n] || diag.correlations?.plantVsPlantRaw?.[n]?.[ref] || diag.correlations?.plantVsPlantRaw?.[n]?.[n]; return [n, f(c?.pearson, 2), f(c?.spearman, 2), c?.n ?? '–', c?.coveragePct != null ? `${f(c.coveragePct, 0)}%` : '–']; })} />
          {intra.length > 0 && <Table head={['Inside each plant', ...names]} rows={intra.map((row, i) => [row.label, ...names.map((n) => f(diag.correlations?.intraPlant?.[n]?.[i]?.pearson, 2))])} />}
          {rollKeys.length > 0 && (
            <Chart height={200} label="Rolling correlation" deps={[diag]} build={(t) => {
              const ax = axisTheme(t);
              return {
                grid: { left: 36, right: 10, top: 14, bottom: 40 }, tooltip: { trigger: 'axis' }, dataZoom: zoom(t),
                xAxis: { type: 'time', ...ax.x, axisLabel: { ...ax.x.axisLabel, formatter: (v) => stamp(v) } }, yAxis: { type: 'value', max: 1, ...ax.y },
                series: rollKeys.map((k) => ({ name: k.replace(/__.*/, ''), type: 'line', showSymbol: false, lineStyle: { width: 1.5, color: colorOf(k.replace(/__.*/, '')) }, data: (diag.rollingCorrelation || []).filter((r) => r[k] != null).map((r) => [r.ts, r[k]]) })),
              };
            }} />
          )}
          <p className="pd-foot">Correlation near 1 means a plant rises and falls with the reference, as it should when plants are close enough to share a sky; plants in different places also differ with local cloud. A low value means something local is shaping its output.</p>
        </>
      )}
      {tab === 'fit' && (
        <>
          <Table head={['Plant', 'Slope', 'Offset (kW)', 'Fit (R²)', 'Typical miss (kW)', 'Readings']} rows={names.map((n) => { const r = diag.regression?.[n] || {}; return [n, f(r.slope, 2), f(r.intercept, 2), f(r.r2, 2), f(r.rmse, 2), r.n ?? '–']; })} />
          <Table head={['Plant', 'Normal-running share of reference', 'Share during grid trims', 'Normal readings', 'Trim readings']} rows={names.map((n) => { const r = diag.periodSeparation?.[n] || {}; return [n, r.faultFreeMeanRatioVsRef != null ? pct(r.faultFreeMeanRatioVsRef * 100) : '–', r.disturbedMeanRatioVsRef != null ? pct(r.disturbedMeanRatioVsRef * 100) : '–', r.faultFreeSamples ?? '–', r.shutdownOrOvervoltSamples ?? '–']; })} />
          <p className="pd-foot">Slope below 1 means the plant makes that fraction of the reference's power at the same moment.</p>
        </>
      )}
      {tab === 'fw' && (
        <>
          <Table head={['Plant', 'Serial group', 'Product', 'Hardware', 'Master', 'Slave', 'Manager', 'AFCI']} rows={(diag.firmwareComparison?.plants || []).map((p) => [p.plant, p.serialGroup, p.productType, p.hardwareVersion, p.masterVersion, p.slaveVersion, p.managerVersion, p.afciVersion])} />
          <p className="pd-foot">{Object.values(diag.firmwareComparison?.differences || {}).some(Boolean) ? 'Some versions differ between plants, which can change how each inverter behaves.' : 'All plants run the same inverter firmware, so firmware does not explain any gap.'}</p>
        </>
      )}
      {tab === 'wx' && (
        <>
          <dl className="pd-stats compact">
            {[['Peak sunlight', diag.weather?.peakGhiWm2, 'W/m²', 0], ['Day sun energy', diag.weather?.daytimeIrradiationKwhM2, 'kWh/m²', 1], ['Cloud cover', diag.weather?.meanCloudPct, '%', 0], ['Air temp', diag.weather?.meanTempC, '°C', 1], ['Morning sun', diag.weather?.morningGhiWm2, 'W/m²', 0], ['Midday sun', diag.weather?.middayGhiWm2, 'W/m²', 0], ['Afternoon sun', diag.weather?.afternoonGhiWm2, 'W/m²', 0]]
              .filter((x) => x[1] != null).map(([l, v, u, d]) => <div key={l}><dt>{l}</dt><dd>{f(v, d)}<small>{u}</small></dd></div>)}
          </dl>
          <Table head={['Plant', 'Performance ratio (matched hours)', 'Actual vs expected', 'Sun on panels (kWh/m²)', 'Tracks sunlight (r)']} rows={names.map((n) => { const w = diag.weather?.plants?.[n] || {}; return [n, w.performanceRatioPct != null ? `${f(w.performanceRatioPct, 0)}%` : '–', w.actualVsExpectedPct != null ? `${f(w.actualVsExpectedPct, 0)}%` : '–', f(w.irradKwhM2, 1), f(w.ghiPearsonR, 2)]; })} />
          <p className="pd-foot">{diag.weather?.note}</p>
        </>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------- page */
export default function CompareDashboard({ accounts, active = true, dataVersion, onOpenSettings, onSelectAccount, selectedAccountId }) {
  const [period, setPeriod] = useState('recent');
  const [custom, setCustom] = useState(null);
  const [selection, setSelection] = useState(null);
  const [referenceId, setReference] = useState(selectedAccountId || '');
  const [guideInput, setGuideInput] = useState('245');
  const [guide, setGuide] = useState(245);
  const selected = selection ? accounts.filter((a) => selection.includes(a.id)) : accounts;
  const ids = selected.map((a) => a.id);
  const reference = ids.includes(referenceId) ? referenceId : ids[0];
  const toggle = (id) => {
    if (ids.includes(id) && ids.length <= 2) return;
    setSelection(ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id]);
  };
  const { diag, error, loading, refreshing, reload, start, end, valid } = useDiagnostics({ ids, reference, period, custom, guide, active, version: dataVersion });
  const colorOf = useMemo(() => {
    const order = accounts.map((a) => a.name);
    return (n) => COLORS[Math.max(0, order.indexOf(n)) % COLORS.length];
  }, [accounts]);
  const insights = useMemo(() => (diag ? buildCompareInsights(diag) : null), [diag]);
  const exportOpts = { startDate: start, endDate: end, referenceId: reference, accountIds: ids, voltThreshold: guide };

  if (accounts.length < 2) {
    return (
      <div className="pd"><header className="pd-header"><div><div className="pd-title"><h1>Compare plants</h1></div><p className="pd-sub">Benchmark your plant against others, each measured against its own sunlight.</p></div></header>
        <section className="pd-compare"><div><h2>Add a second plant</h2><p>Comparison needs at least two plants. Connect another FoxESS plant to start.</p></div><button type="button" onClick={onOpenSettings}>Add a plant</button></section></div>
    );
  }
  return (
    <div className="pd">
      <header className="pd-header">
        <div>
          <div className="pd-title"><h1>Compare plants</h1></div>
          <p className="pd-sub"><Users size={13} aria-hidden="true" />{selected.length} of {accounts.length} plants · matched against {accounts.find((a) => a.id === reference)?.name}</p>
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

      <More label="Options: reference plant, custom dates, export">
        <div className="pd-options">
          <label>Reference plant
            <select value={reference} onChange={(e) => setReference(e.target.value)}>{selected.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
          </label>
          <label>Grid high guide (V)
            <input type="number" min={100} max={500} value={guideInput} onChange={(e) => setGuideInput(e.target.value)} onBlur={() => { const v = Number(guideInput); if (v >= 100 && v <= 500) setGuide(v); else setGuideInput(String(guide)); }} />
          </label>
          <label>Start (IST)<input type="datetime-local" value={start} onChange={(e) => { setPeriod('custom'); setCustom([e.target.value, end]); }} /></label>
          <label>End (IST)<input type="datetime-local" value={end} onChange={(e) => { setPeriod('custom'); setCustom([start, e.target.value]); }} /></label>
          <div className="pd-export">
            <a href={getExportUrl('csv', exportOpts)}><Download size={14} aria-hidden="true" /> Aligned telemetry CSV</a>
            <a href={getExportUrl('json', exportOpts)}><Download size={14} aria-hidden="true" /> Full diagnostics JSON</a>
          </div>
        </div>
      </More>

      {!valid ? <Empty>Choose a start before the end (up to 7 days).</Empty>
        : error ? <Card title="Comparison" icon={ArrowLeftRight} span="2"><Retry what="comparison" onRetry={reload} /></Card>
          : loading || !diag?.comparison ? (
            <div className="pd-grid" role="status" aria-label="Matching plants">
              <Card span="2"><Skeleton h={34} /><Skeleton h={190} /></Card>
              <Card span="2"><Skeleton h={34} /><Skeleton h={220} /></Card>
              <Card span="2"><Skeleton h={34} /><Skeleton h={300} /></Card>
            </div>
          ) : (
            <div className="pd-grid" data-refreshing={refreshing ? '' : undefined} aria-busy={refreshing || undefined}>
              <Leaderboard diag={diag} colorOf={colorOf} onOpenSettings={onOpenSettings} onOpenPlant={onSelectAccount ? (name) => { const a = accounts.find((x) => x.name === name); if (a) onSelectAccount(a.id); } : null} />
              <InsightsCard items={insights} onOpenSettings={onOpenSettings} title="What the comparison says" subtitle="Tap a finding to see the evidence and what to do."
                help="Each finding combines the matched energy, the time of day, the electrical readings and what is known about each roof. Where a plant's direction or size is unknown, the app says so instead of guessing a cause." />
              <PlantCards diag={diag} colorOf={colorOf} />
              <Timeline diag={diag} colorOf={colorOf} />
              <PairGap diag={diag} colorOf={colorOf} />
              <div className="pd-row" data-count="2"><DayShape diag={diag} colorOf={colorOf} /></div>
              <DayChannels diag={diag} colorOf={colorOf} />
              <div className="pd-row" data-count="2"><DaysAndBands diag={diag} colorOf={colorOf} /></div>
              <Scorecard diag={diag} colorOf={colorOf} />
              <EventsCard diag={diag} colorOf={colorOf} />
              <Technical diag={diag} colorOf={colorOf} />
              <LongTerm diag={diag} accounts={selected} colorOf={colorOf} />
            </div>
          )}
    </div>
  );
}

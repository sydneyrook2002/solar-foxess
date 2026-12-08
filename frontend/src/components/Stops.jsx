// Why a power line drops: every dip to zero with what was recorded, and sharp falls checked against the plant's own data.
// Shown as bands on the chart and a short list under it.
import { useEffect, useState } from 'react';
import { getStops } from '../api';

const IST = 19_800_000;
const hm = (ts) => new Date(ts + IST).toISOString().slice(11, 16);
const day = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const andList = (a) => (a.length < 2 ? a.join('') : `${a.slice(0, -1).join(', ')} and ${a.at(-1)}`);

// null while loading, false when the check itself failed.
export function useStops(ids, start, end, version) {
  const [res, setRes] = useState({});
  const key = JSON.stringify([ids, start, end]);
  useEffect(() => {
    let live = true;
    getStops({ accountIds: ids, startDate: start, endDate: end })
      .then((data) => { if (live) setRes({ key, plants: data.plants }); })
      .catch(() => { if (live) setRes((cur) => (cur.key === key && cur.plants ? cur : { key, plants: false })); });
    return () => { live = false; };
  }, [key, version]); // eslint-disable-line react-hooks/exhaustive-deps
  return res.key === key ? res.plants : null;
}

// One entry for the same thing happening to several plants at about the same time.
export function groupStops(plants, names) {
  const all = (plants || []).filter((p) => !names || names.includes(p.name))
    .flatMap((p) => p.stops.map((s) => ({ ...s, plant: p.name }))).sort((a, b) => a.from - b.from);
  const groups = [];
  for (const s of all) {
    const g = groups.find((x) => x.cause === s.cause && x.kind === s.kind && x.date === s.date && Math.abs(x.from - s.from) <= 600_000 && !x.items.some((i) => i.plant === s.plant));
    if (g) { g.items.push(s); g.to = Math.max(g.to, s.to); g.open = g.open || s.open; } else groups.push({ cause: s.cause, kind: s.kind, date: s.date, from: s.from, to: s.to, open: s.open, items: [s] });
  }
  return groups;
}

const LOOK = {
  cut: { title: 'Power cut', band: 'rgba(239,68,68,.18)', dot: '#ef4444' },
  fault: { title: 'Inverter fault', band: 'rgba(239,68,68,.18)', dot: '#ef4444' },
  noGrid: { title: 'No grid voltage', band: 'rgba(239,68,68,.18)', dot: '#ef4444' },
  none: { title: 'Made nothing, no cause recorded', band: 'rgba(245,158,11,.2)', dot: '#f59e0b' },
  unread: { title: 'Made nothing, fault log not readable', band: 'rgba(245,158,11,.2)', dot: '#f59e0b' },
  paused: { title: 'Inverter stopped, reason not recorded', band: 'rgba(245,158,11,.2)', dot: '#f59e0b' },
  cloud: { title: 'Likely cloud', band: 'rgba(96,165,250,.18)', dot: '#60a5fa' },
  light: { title: 'Less light, cloud not certain', band: 'rgba(96,165,250,.1)', dot: '#93c5fd' },
  shade: { title: 'Daily shade', band: 'rgba(148,163,184,.14)', dot: '#94a3b8' },
  long: { title: 'Low for a long time', band: 'rgba(245,158,11,.2)', dot: '#f59e0b' },
  other: { title: 'Low, not a plain loss of light', band: 'rgba(245,158,11,.2)', dot: '#f59e0b' },
  silent: { title: 'No readings', band: 'rgba(148,163,184,.2)', dot: '#94a3b8' },
};
const inverterStopped = (g) => g.kind === 'zero' && (g.cause === 'none' || g.cause === 'unread') && g.items.every((s) => s.gridV >= 180 && s.panelV >= 100);
const lookOf = (g) => (g.kind === 'silent' && (g.cause === 'none' || g.cause === 'unread') ? LOOK.silent : inverterStopped(g) ? LOOK.paused : LOOK[g.cause]);

function lowEvidence(g) {
  const one = g.items.length === 1;
  const s = g.items[0];
  const kwh = g.items.reduce((t, x) => t + (x.lost || 0), 0);
  const lost = g.items.map((x) => Math.round(100 * (1 - x.kw / (x.usual || x.clear))));
  const range = Math.min(...lost) === Math.max(...lost) ? `${lost[0]}%` : `${Math.min(...lost)} to ${Math.max(...lost)}%`;
  if (g.cause === 'shade') {
    return `${one ? `Output averaged ${s.kw} kW where a clear sky gives this roof ${s.clear} kW.` : `Output was ${range} under a clear sky.`} Its readings show this on ${one && s.lowDays != null ? `${s.lowDays} of the last ${s.days} days` : 'most days'} at the same hours, so it comes from something shading the panels or from the roof angle. It is not counted as cloud, though cloud can add to it on a dull day.`;
  }
  const parts = [one
    ? `Output averaged ${s.kw} kW where ${s.ownDays ? 'it makes' : 'its solar model gives'} ${s.usual} kW ${s.ownDays ? 'at this time on its better days' : 'under a clear sky'}${kwh >= 0.05 ? ` (about ${kwh.toFixed(1)} kWh less)` : ''}.`
    : `Output was ${range} under what is usual for the time.`];
  if (g.cause === 'cloud') parts.push('Panel voltage stayed normal and only the current was down, which is what less light does. A daily shadow would already be in the usual figure.');
  else if (g.cause === 'long') parts.push('It stayed low and steady for over 90 minutes. Thick cloud does that, and so does something lying on the panels: if the sky was clear, look at them.');
  else if (g.cause === 'other') parts.push('The panel voltage did not behave as it does when light is lost, and no fault was logged.');
  else parts.push('This is in its daily shade hours or there are too few readings, so cloud cannot be told apart.');
  if (g.open) parts.push('It was still low at the latest reading.');
  // What the neighbours add, which never changes the answer.
  const fell = [...new Set(g.items.flatMap((x) => x.fell))].filter((n) => one || !g.items.some((x) => x.plant === n));
  const held = [...new Set(g.items.flatMap((x) => x.nextDoorHeld))];
  if (fell.length) parts.push(`${andList(fell)} close by ${fell.length > 1 ? 'were' : 'was'} low too${g.cause === 'cloud' ? ', which supports it' : ''}.`);
  else if (!one) parts.push('They were low at the same time, which supports it.');
  if (held.length && g.cause === 'cloud') parts.push(`${andList(held)} next door was not, so if this repeats at the same time, look for a shadow.`);
  return parts.join(' ');
}

function evidence(g) {
  if (g.kind === 'drop') return lowEvidence(g);
  const times = g.items.map((s) => s.at).filter(Boolean);
  const when = times.length ? (hm(Math.min(...times)) === hm(Math.max(...times)) ? hm(times[0]) : `${hm(Math.min(...times))} to ${hm(Math.max(...times))}`) : '';
  const said = andList([...new Set(g.items.map((s) => s.message).filter(Boolean))].map((m) => `"${m}"`));
  const who = g.items.length > 1 ? 'The inverters' : 'The inverter';
  if (g.cause === 'cut') return `${who} logged ${said} at ${when}: the street supply was off, so it had to stop.`;
  if (g.cause === 'fault') return `${who} logged ${said} at ${when}.`;
  const grid = g.items.map((s) => s.gridV).filter((v) => v != null);
  if (g.cause === 'noGrid') return `${who} measured ${Math.min(...grid)} V from the grid. Nothing was written to the fault log.`;
  const log = g.cause === 'unread' ? 'The fault log could not be read.' : 'Nothing in the fault log.';
  if (g.kind === 'silent') return `Nothing arrived from the inverter, so it is not known what it made. ${log}${g.open ? ' Readings can also arrive late.' : ''}`;
  const panels = g.items.map((s) => s.panelV).filter((v) => v != null);
  if (inverterStopped(g)) return `The grid was on (${Math.min(...grid)} V) and the panels still had ${Math.min(...panels)} V, so the sun and the street supply were there: the inverter itself was not taking power. It did not record why. ${g.cause === 'unread' ? log : ''}`.trim();
  return `${log}${grid.length ? ` The grid was on (${Math.min(...grid)} V).` : ''}`;
}

const spanOf = (g) => (g.open ? `${hm(g.from)} to the latest reading` : hm(g.from) === hm(g.to) ? hm(g.from) : `${hm(g.from)} to ${hm(g.to)}`);

// Cloud and shade change how much the panels make, so they belong only on charts of power or panel current. A stop (power cut, fault,
// silence) belongs on every chart over the day.
export const stopsOnly = (groups) => groups.filter((g) => g.kind !== 'drop');
// One line for charts of energy by the hour: which stops made some bars lower.
export const stopNote = (groups) => stopsOnly(groups).map((g) => `${lookOf(g).title.split(',')[0].toLowerCase()} ${spanOf(g)}`).join('; ');
const whose = (g) => (g.items.length > 2 ? `${g.items.length} plants` : g.items.map((s) => s.plant).join(', '));

// An empty series that only carries the shaded bands; add it to any chart with a time axis. `named` says whose band it is on a chart
// with several plants; `note` is added to each label (e.g. which day).
export function stopSeries(t, groups, { labels = true, shift = 0, named = false, note = '' } = {}) {
  return {
    name: 'stops', type: 'line', data: [], silent: true,
    markArea: {
      silent: true, label: { show: labels, color: t.muted, fontSize: 9, position: 'insideTop', rotate: 90, align: 'right', offset: [0, 6] },
      data: [...groups].sort((a, b) => (b.cause === 'shade') - (a.cause === 'shade')).map((g) => [
        { xAxis: g.from - 150_000 + shift, name: `${lookOf(g).title.split(',')[0]}${named ? ` · ${whose(g)}` : ''}${note}`, itemStyle: { color: lookOf(g).band } },
        { xAxis: Math.max(g.to, g.from + 150_000) + shift },
      ]),
    },
  };
}

export function StopList({ plants, groups, names = true, dated = false }) {
  if (plants === null) return <p className="pd-foot">Checking the fault logs for any dip to zero…</p>;
  if (plants === false) return <p className="pd-foot">The fault logs could not be checked just now.</p>;
  const unread = plants.filter((p) => p.unread?.length).map((p) => p.name);
  const row = (g) => (
    <li key={`${g.from}-${g.cause}-${g.kind}-${g.items[0].plant}`}>
      <span className="pd-ev-dot" style={{ background: lookOf(g).dot }} />
      <div>
        <b>{lookOf(g).title}</b> <small>{dated ? `${day(g.date)}, ` : ''}{spanOf(g)}{names ? ` · ${andList(g.items.map((s) => s.plant))}` : ''}</small>
        <p>{evidence(g)}</p>
      </div>
    </li>
  );
  return (
    <div className="pd-stops">
      <b>{groups.length ? 'Why the lines drop' : 'No dips to explain'}</b>
      {!groups.length && <p className="pd-foot">Output never fell to zero in daylight, and no readings are missing.</p>}
      {groups.length > 0 && <ul className="pd-events">{groups.slice(0, 5).map(row)}</ul>}
      {groups.length > 5 && <details><summary>Show {groups.length - 5} more</summary><ul className="pd-events">{groups.slice(5).map(row)}</ul></details>}
      {unread.length > 0 && <p className="pd-foot">Readings could not be checked for {andList(unread)}.</p>}
    </div>
  );
}

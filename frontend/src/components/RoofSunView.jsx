import { useState } from 'react';
import { sunPosition } from '../sunPosition';
import Roof3D from './Roof3D';
import { aboveModel, believableFit, directionSentence, facingWords, oneSidedShortfall, twoCauses } from '../roofAngleReading';

// Roof and sun in one place, so a verdict can be checked against the numbers it rests on:
//  - the roof in 3D (Roof3D) with the sun's path coloured by how the plant did at each hour, and the hours that run low shaded red;
//  - what each hour of the day made against what the sun should give;
//  - the numbers (entered angle, best fit, today against the solar model, days behind it) and the reading in words.
const pad = (n) => String(n).padStart(2, '0');
const angDiff = (a, b) => Math.abs(((a - b + 540) % 360) - 180);

const ABBR = { north: 'N', 'north-east': 'NE', east: 'E', 'south-east': 'SE', south: 'S', 'south-west': 'SW', west: 'W', 'north-west': 'NW' };
const SHARE = (pct) => (pct >= 115 ? '#38bdf8' : pct >= 85 ? '#34d399' : pct >= 55 ? '#f59e0b' : '#ef4444');
const t12 = (n) => (n % 12 === 0 ? 12 : n % 12);
const clock = (h) => (h === 12 ? '11am-12pm' : `${t12(h - 1)}-${t12(h)}${h < 12 ? 'am' : 'pm'}`);

// What each hour of the day really gave, against what the sun should give: a filled bar (the plant, a typical day of the last ones, each day a dot)
// inside a dashed box (the solar model). The gap between the bar and the box is the problem; its shape across the day says where to look.
function DayShape({ rows, lat, lon, date }) {
  const W = 600; const H = 290; const L = 38; const Rr = 8; const T = 26; const B = 62;
  const maxKw = Math.max(...rows.flatMap((r) => [r.modelKw, r.realKw, ...(r.dayKw || [])])) * 1.12;
  const slot = (W - L - Rr) / rows.length; const bw = Math.min(46, slot * 0.62);
  const y = (kw) => H - B - (kw / maxKw) * (H - B - T);
  const grid = []; for (let g = 0; g <= maxKw; g += maxKw > 3 ? 1 : 0.5) grid.push(g);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Each hour of the day: what the plant made against what the sun should give" className="pd-rs-day">
      {grid.map((g) => <g key={g}><line x1={L} x2={W - Rr} y1={y(g)} y2={y(g)} stroke="currentColor" opacity={g === 0 ? 0.4 : 0.1} strokeDasharray={g === 0 ? '' : '3 3'} /><text x={L - 6} y={y(g) + 3} textAnchor="end" fontSize="10" fill="currentColor" opacity="0.6">{g}</text></g>)}
      <text x={L - 6} y={T - 12} textAnchor="end" fontSize="10" fill="currentColor" opacity="0.6">kW</text>
      {rows.map((r, i) => {
        const cx = L + slot * (i + 0.5); const col = SHARE(r.pctOfModel); const sun = sunPosition(lat, lon, date, r.hour - 0.5);
        const top = Math.max(r.modelKw, r.realKw, ...(r.dayKw || []));
        return (
          <g key={r.hour}>
            <rect x={cx - bw / 2} y={y(r.modelKw)} width={bw} height={y(0) - y(r.modelKw)} fill="rgba(74,222,128,0.07)" stroke="#4ade80" strokeWidth="1.4" strokeDasharray="4 3" rx="2" />
            <rect x={cx - bw / 2 + 4} y={y(r.realKw)} width={bw - 8} height={Math.max(1, y(0) - y(r.realKw))} fill={col} opacity="0.88" rx="2"><title>{`${clock(r.hour)}: made ${r.realKw} kW, the sun should give ${r.modelKw} kW (${r.pctOfModel}%), typical of ${r.kwDays} days`}</title></rect>
            {(r.dayKw || []).map((kw, k) => <circle key={k} cx={cx + (((k * 37) % 11) - 5) * (bw / 26)} cy={y(kw)} r="2.1" style={{ fill: 'var(--solar-ink)' }} opacity="0.5" />)}
            <text x={cx} y={y(top) - 7} textAnchor="middle" fontSize="12" fontWeight="700" fill={col}>{r.pctOfModel}%</text>
            <text x={cx} y={H - B + 15} textAnchor="middle" fontSize="11" fill="currentColor" opacity="0.85">{clock(r.hour)}</text>
            <text x={cx} y={H - B + 29} textAnchor="middle" fontSize="10" fill="#fbbf24" opacity="0.9">sun {ABBR[facingWords(sun.azimuth)]}</text>
            <text x={cx} y={H - B + 42} textAnchor="middle" fontSize="9" fill="currentColor" opacity="0.5">{Math.round(sun.elevation)}° high</text>
          </g>
        );
      })}
    </svg>
  );
}

export default function RoofSunView({ orient, weather, date, unverified = false }) {
  const [tab, setTab] = useState('hours');
  const p = weather?.siteProfile || {};
  const lat = Number(p.latitude); const lon = Number(p.longitude);
  // Universal: the direction comes from the plant's own settings; the roof-angle check only adds colours and the ghost block when it has something to say.
  const facing = Number.isFinite(Number(orient?.entered?.facingDeg)) ? Number(orient.entered.facingDeg) : (p.facingDeg == null ? NaN : Number(p.facingDeg));
  const tilt = Number.isFinite(Number(orient?.entered?.tiltDeg)) ? Number(orient.entered.tiltDeg) : (p.tiltDeg == null ? null : Number(p.tiltDeg));
  if (!Number.isFinite(lat) || !Number.isFinite(lon) || !Number.isFinite(facing)) return null;
  const hours = orient?.hourProfile?.hours || [];
  const fit = believableFit(orient);
  const best = fit && (angDiff(fit.facingDeg, facing) > 25 || Math.abs(fit.tiltDeg - (tilt ?? 0)) >= 10) ? fit : null;
  const lows = orient?.hourProfile?.lowWindows || [];
  const aboves = aboveModel(orient);
  const wedges = lows.map((w) => ({ w, a: sunPosition(lat, lon, date, w.from + 0.2), b: sunPosition(lat, lon, date, w.to - 0.2) }));

  // The reading, in one place with its evidence.
  const ref = Number(weather?.referencePrFactor); const own = Number(weather?.expectedPrFactor);
  const modelSoFar = weather?.expectedAcKwh > 0 && ref > 0 && own > 0 ? weather.expectedAcKwh * (ref / own) : null;
  const todayPct = modelSoFar && weather?.actualAcKwh != null ? Math.round((100 * weather.actualAcKwh) / modelSoFar) : null;
  const learnedPct = ref > 0 && own > 0 && weather?.calibration?.status === 'fitted' ? Math.round((100 * own) / ref) : null;
  const dirWrong = !!aboves;
  const point = (deg) => `${facingWords(deg)} (${Math.round(deg)}°)`;
  // A plant-wide shortfall this large cannot come from direction alone, least of all on a nearly flat roof: the setup (panel count, kWp, tilt), shade or an inverter limit come first.
  const rowsAll = hours.filter((h) => h.realKw != null && h.modelKw > 0);
  const overallPct = rowsAll.length ? (100 * rowsAll.reduce((t, h) => t + h.realKw, 0)) / rowsAll.reduce((t, h) => t + h.modelKw, 0) : null;
  const bigGap = overallPct != null && overallPct < 75;
  const tone = dirWrong ? 'watch' : lows.length ? 'watch' : hours.length ? 'good' : 'info';
  const headline = bigGap ? `Output is only about ${Math.round(overallPct)}% of what the sun should give` : dirWrong ? (unverified ? 'The roof details may be wrong' : 'The roof angle may not be as entered')
    : lows.length ? 'A low spot that repeats: possibly a fixed shadow'
      : hours.length ? 'Nothing unusual by the hour' : 'Not enough finished days to read the hours yet';
  const evidence = [];
  for (const { w, a, b } of wedges) {
    const top = Math.max(a.elevation, b.elevation);
    evidence.push(<>{pad(w.from)}-{pad(w.to)}h makes <b>{w.medianPct}%</b> of what this plant manages in a typical hour, low on {w.lowDays} of {w.days} days. The sun is then {facingWords(a.azimuth) === facingWords(b.azimuth) ? facingWords(a.azimuth) : `${facingWords(a.azimuth)} to ${facingWords(b.azimuth)}`}, up to {Math.round(top)}° high, so a blocker would have to rise above {Math.round(top)}° as seen from the panels ({(Math.tan((top * Math.PI) / 180) * 10).toFixed(1)} m of height per 10 m of distance).{top > 40 ? ' That is steep: only a tall object right beside the panels would do it.' : ''}</>);
  }
  if (aboves) evidence.push(<>{pad(aboves.from)}-{pad(aboves.to)}h makes <b>{Math.round(aboves.min)}% to {Math.round(aboves.max)}%</b> of what a roof facing {facingWords(facing)} gets. Shade cannot raise output above the model, so the direction may be off too, though at a low tilt it explains little.</>);
  if (orient?.entered?.rms != null) {
    const off = Math.round(orient.entered.rms * 100);
    evidence.push(orient.verdict === 'ok' ? <>Direction check on clear hours: as entered, the roof is off by about <b>{off}%</b> hour to hour. That is normal scatter, so there is nothing to change.</>
      : best ? <>Direction check on clear hours: as entered it is off by about <b>{off}%</b> hour to hour. Facing {point(best.facingDeg)}, tilted {Math.round(best.tiltDeg)}°, would be off by only <b>{Math.round(best.rms * 100)}%</b>.</>
        : <>Direction check on clear hours: as entered it is off by about <b>{off}%</b> hour to hour, and no believable roof angle fixes that. Something other than direction is involved: shade, panel count or kWp, an inverter limit or two roof planes.</>);
  }
  if (!lows.length && !aboves && hours.length) evidence.push(<>No hour stands out from the rest of the day, so the output does not point to a shadow.</>);

  const chip = (label, value, sub) => <div className="pd-rs-chip"><small>{label}</small><b>{value}</b>{sub && <span>{sub}</span>}</div>;
  // What the output alone says about the way the panels face. Usually nothing, on low roofs, and then it says so.
  const WHY = { flat: 'turning a roof this low hardly changes the output', noFit: 'no direction explains the day, so something else is cutting output', wide: 'too many directions fit equally well', few: 'not enough clear hours yet' };
  const directionChip = (d) => (!d ? null : d.canTell
    ? chip('Direction from output', `${facingWords(d.fromDeg) === facingWords(d.toDeg) ? facingWords(d.facingDeg) : `${facingWords(d.fromDeg)} to ${facingWords(d.toDeg)}`}`, `${Math.round(d.fromDeg)}° to ${Math.round(d.toDeg)}°, an estimate. ${lows.length ? 'Shade at the low hours would look the same' : 'Shade can look the same'}, so check with a compass`)
    : chip('Direction from output', 'cannot tell', `${WHY[d.why] || WHY.few}. Check with a phone compass`));
  // The plain reading: what the chart shows, in a sentence anyone can follow.
  const table = hours.filter((h) => h.realKw != null && h.modelKw > 0);
  const sumReal = table.reduce((t, h) => t + h.realKw, 0); const sumModel = table.reduce((t, h) => t + h.modelKw, 0);
  const overall = sumModel > 0 ? Math.round((100 * sumReal) / sumModel) : null;
  const first = table[0]; const last = table.at(-1);
  const plain = [];
  if (overall != null) plain.push(`Over the last ${orient.hourProfile.days} days this plant made about ${overall}% of what the sun should give it.`);
  if (table.length >= 4 && first && last && Math.abs(last.pctOfModel - first.pctOfModel) >= 25) plain.push(`The gap is not even: ${clock(first.hour)} makes ${first.pctOfModel}% and ${clock(last.hour)} makes ${last.pctOfModel}%.`);
  const shade = oneSidedShortfall(orient);
  if (shade) plain.push(`${twoCauses(shade)} Look at the panels at about ${shade.side === 'morning' ? '10 am' : '3 pm'} on a sunny day, and check the roof's direction and slope.`);
  else if (bigGap) plain.push(`A gap this size is mostly not about direction: at ${tilt != null ? `${Math.round(tilt)}° tilt` : 'a low tilt'} the compass direction moves the prediction very little. Check first the panel count and kWp${unverified ? ' (the details came from another user)' : ''}, then shade and any inverter limit.${dirWrong ? ' The uneven shape is a smaller hint that the direction may also be off.' : ''}`);
  else if (dirWrong) plain.push(unverified ? 'That shape is what a roof facing a different way looks like, and the details came from another user, so check the real direction first.' : 'That shape is what a roof facing a different way looks like: check the real direction with a phone compass.');
  else if (lows.length) plain.push(`One time of day runs low on most days (${lows.map((w) => `${pad(w.from)}-${pad(w.to)}h`).join(', ')}), which points to something blocking the sun from the ${facingWords(wedges[0].a.azimuth)}.`);
  else if (overall != null && overall >= 85) plain.push('Every hour is close to what the sun should give. Nothing to fix.');
  const hasBars = table.length >= 3;
  const view = tab === 'hours' && hasBars ? 'hours' : 'sun';
  return (
    <section className="pd-roofsun" data-tone={tone}>
      <div className="pd-rs-head">
        <div className="pd-rs-title"><span className="pd-rs-icon" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="6.5" cy="6.5" r="2.6" /><path d="M6.5 1.5v1M1.5 6.5h1M2.9 2.9l.7.7M10.1 2.9l-.7.7" /><path d="M9 20l2-8h9l-2 8z" /><path d="M10 16h9M14.5 12l-1 8" /></svg></span><b>Roof and sun</b></div>
        {hasBars && <div className="pd-seg" role="tablist" aria-label="Roof and sun view">
          <button role="tab" aria-selected={view === 'hours'} onClick={() => setTab('hours')}>Hour by hour</button>
          <button role="tab" aria-selected={view === 'sun'} onClick={() => setTab('sun')}>Sun and roof</button>
        </div>}
      </div>
      <div className="pd-rs-callout" data-tone={tone}>
        <span className="pd-rs-verdict">{headline}</span>
        {plain.length > 0 && <p className="pd-rs-plain">{plain.join(' ')}</p>}
      </div>
      <div className="pd-rs-stage">
        {view === 'hours' ? (
          <>
            <DayShape rows={table} lat={lat} lon={lon} date={date} />
            <div className="pd-rs-key" aria-hidden="true">
              <span><i className="box" />what the sun should give</span>
              <span><i style={{ background: '#34d399' }} />made about that</span>
              <span><i style={{ background: '#f59e0b' }} />somewhat short</span>
              <span><i style={{ background: '#ef4444' }} />far short</span>
              <span><i className="dot" />each of the last days</span>
            </div>
          </>
        ) : (
          <Roof3D lat={lat} lon={lon} date={date} facing={facing} tilt={tilt ?? 0} panels={Number(p.panelCount)} white={p.roofSurface === 'white'} mounting={p.mounting} rows={table} lows={lows} days={orient?.hourProfile?.days} />
        )}
      </div>
      <div className="pd-rs-chips">
        {chip('Entered in Settings', tilt === 0 ? 'flat roof' : `faces ${point(facing)}`, tilt != null ? `tilted ${Math.round(tilt)}°${unverified ? ' · unverified' : ''}` : unverified ? 'unverified' : null)}
        {directionChip(orient?.direction)}
        {todayPct != null ? chip('Today vs the sun', `${todayPct}%`, `${weather.actualAcKwh} of ${modelSoFar.toFixed(1)} kWh in the hours compared`) : null}
        {overall != null ? chip('Last days vs the sun', `${overall}%`, `${orient.hourProfile.days} finished days`) : null}
      </div>
      <details className="pd-rs-more">
        <summary>How this was worked out</summary>
        {learnedPct != null && <p className="pd-foot">This plant's own usual level, learned from its own days, is {learnedPct}% of what the sun should give. A loss it always has is part of that level, so the bars compare with the sun, not with the plant's habit.</p>}
        {evidence.length > 0 && <ul className="pd-rs-evidence">{evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>}
        <p className="pd-foot">{shade ? `Check both: shadows on the panels in the ${shade.side}, and the roof's direction and slope. Correct the details in Settings if they differ. ` : bigGap ? 'Confirm the panel count, kWp and tilt with the owner, then look for shade and inverter limits; a phone compass check of the direction is quick too. ' : directionSentence(orient) ? 'Check the roof direction with a phone compass and correct it in Settings. ' : ''}A picture from the numbers, not a survey: confirm it by looking at the roof.</p>
      </details>
    </section>
  );
}

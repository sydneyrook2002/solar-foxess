import { useState } from 'react';
import { sunPosition } from '../sunPosition';
import { aboveModel, believableFit, directionSentence, facingWords } from '../roofAngleReading';

// Roof and sun in one place, so a verdict can be checked against the numbers it rests on:
//  - a sky view (compass direction across, height of the sun up) with today's sun, each hour coloured by how the plant did at that hour,
//    the hours that run low as a red band with the height a blocking object would need, and where the panels point;
//  - the roof from above (panels as entered, a ghost block where the output says they point);
//  - the numbers (entered angle, best fit, today against the solar model, days behind it) and the reading in words.
const COLOR = { low: '#ef4444', short: '#f59e0b', ok: '#34d399', high: '#38bdf8', none: '#64748b' };
const pad = (n) => String(n).padStart(2, '0');
// The same bands as the hour-by-hour bars, so a dot and a bar never disagree about an hour.
const kind = (pct) => (pct == null ? 'none' : pct >= 115 ? 'high' : pct >= 85 ? 'ok' : pct >= 55 ? 'short' : 'low');
const angDiff = (a, b) => Math.abs(((a - b + 540) % 360) - 180);

function TopView({ facing, best, wedges }) {
  const C = 80; const R = 66;
  const at = (az, r) => [C + r * Math.sin((az * Math.PI) / 180), C - r * Math.cos((az * Math.PI) / 180)];
  const Block = ({ az, stroke, dash, fill }) => (
    <g transform={`rotate(${az} ${C} ${C})`}>
      <rect x={C - 20} y={C - 11} width="40" height="22" rx="2" fill={fill} stroke={stroke} strokeWidth="1.5" strokeDasharray={dash} />
      {!dash && [1, 2].map((i) => <line key={i} x1={C - 20 + i * 13.3} y1={C - 11} x2={C - 20 + i * 13.3} y2={C + 11} stroke={stroke} strokeWidth="0.7" opacity="0.6" />)}
      <path d={`M ${C} ${C - 11} L ${C} ${C - 27} M ${C - 4} ${C - 22} L ${C} ${C - 27} L ${C + 4} ${C - 22}`} stroke={stroke} strokeWidth="1.5" fill="none" />
    </g>
  );
  return (
    <svg viewBox="0 0 160 160" width="160" height="160" role="img" aria-label="Roof from above" className="pd-rs-top">
      <circle cx={C} cy={C} r={R} fill="none" stroke="currentColor" opacity="0.15" strokeDasharray="3 3" />
      {[['N', 0], ['E', 90], ['S', 180], ['W', 270]].map(([l, az]) => { const [x, y] = at(az, R + 9); return <text key={l} x={x} y={y + 4} textAnchor="middle" fontSize="10" fill="currentColor" opacity="0.7">{l}</text>; })}
      {wedges.map(({ a, b }, i) => {
        const [x1, y1] = at(a.azimuth, R); const [x2, y2] = at(b.azimuth, R);
        return <path key={i} d={`M ${C} ${C} L ${x1} ${y1} A ${R} ${R} 0 0 1 ${x2} ${y2} Z`} fill="rgba(239,68,68,0.18)" stroke="rgba(239,68,68,0.55)" strokeDasharray="3 3"><title>A blocking object would sit in this direction</title></path>;
      })}
      {best && <Block az={best.facingDeg} stroke="#a78bfa" dash="4 3" fill="none" />}
      <Block az={facing} stroke="#e5e7eb" fill="rgba(148,163,184,0.28)" />
    </svg>
  );
}

function SkyView({ lat, lon, date, hours, lows, aboves, rows }) {
  const W = 600; const H = 372; const L = 40; const Rr = 40; const T = 26; const B = 78;
  const path = [];
  for (let m = 5 * 60; m <= 19 * 60; m += 10) {
    const s = sunPosition(lat, lon, date, m / 60);
    if (s.elevation > 0) path.push(s);
  }
  if (path.length < 2) return null;
  const azs = path.map((s) => s.azimuth);
  const lo = Math.floor((Math.min(...azs) - 12) / 15) * 15; const hi = Math.ceil((Math.max(...azs) + 12) / 15) * 15;
  const maxEl = Math.max(60, Math.ceil((Math.max(...path.map((s) => s.elevation)) + 8) / 10) * 10);
  const x = (az) => L + ((az - lo) / (hi - lo)) * (W - L - Rr);
  const y = (el) => H - B - (el / maxEl) * (H - B - T);
  const ticks = []; for (let a = Math.ceil(lo / 45) * 45; a <= hi; a += 45) ticks.push(a);
  const els = []; for (let e = 0; e <= maxEl; e += 20) els.push(e);
  const dots = hours.map((h) => ({ ...h, sun: sunPosition(lat, lon, date, h.hour - 0.5) })).filter((h) => h.sun.elevation > 1);
  const bands = [
    ...lows.map((w) => ({ t: 'low', a: sunPosition(lat, lon, date, w.from + 0.2), b: sunPosition(lat, lon, date, w.to - 0.2), label: `low ${pad(w.from)}-${pad(w.to)}h` })),
    ...(aboves ? [{ t: 'high', a: sunPosition(lat, lon, date, aboves.from + 0.2), b: sunPosition(lat, lon, date, aboves.to - 0.2), label: `far above ${pad(aboves.from)}-${pad(aboves.to)}h` }] : []),
  ];
  // Prediction and reality in kW, drawn where the sun is at each hour: dotted = what the sun should give, solid = what the plant made.
  const maxKw = Math.max(0.5, ...(rows || []).flatMap((r) => [r.modelKw, r.realKw, r.altKw || 0])) * 1.1;
  const yk = (kw) => H - B - (kw / maxKw) * (H - B - T);
  const kwPts = (rows || []).map((r) => { const sun = sunPosition(lat, lon, date, r.hour - 0.5); return { x: x(sun.azimuth), model: yk(r.modelKw), real: yk(r.realKw), alt: r.altKw != null ? yk(r.altKw) : null, r }; });
  const kwTicks = []; for (let g = 0; g <= maxKw; g += maxKw > 3 ? 1 : 0.5) kwTicks.push(g);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Sky view: sun path today with how the plant did each hour" className="pd-rs-sky">
      {els.map((e) => <g key={e}><line x1={L} x2={W - Rr} y1={y(e)} y2={y(e)} stroke="currentColor" opacity={e === 0 ? 0.4 : 0.1} strokeDasharray={e === 0 ? '' : '3 3'} /><text x={L - 6} y={y(e) + 3} textAnchor="end" fontSize="10" fill="currentColor" opacity="0.6">{e}°</text></g>)}
      {ticks.map((a) => <g key={`t${a}`}><line x1={x(a)} x2={x(a)} y1={T} y2={H - B} stroke="currentColor" opacity="0.07" /><text x={x(a)} y={T - 8} textAnchor="middle" fontSize="10" fill="currentColor" opacity="0.65">{a === 180 ? 'S' : a === 90 ? 'E' : a === 270 ? 'W' : a === 135 ? 'SE' : a === 225 ? 'SW' : a === 45 ? 'NE' : a === 315 ? 'NW' : `${a}°`}</text></g>)}
      {bands.map((b, i) => {
        const x1 = x(Math.min(b.a.azimuth, b.b.azimuth)); const x2 = x(Math.max(b.a.azimuth, b.b.azimuth)); const top = Math.max(b.a.elevation, b.b.elevation);
        const c = b.t === 'low' ? '239,68,68' : '56,189,248';
        return (
          <g key={i}>
            <rect x={x1} y={T} width={Math.max(6, x2 - x1)} height={H - B - T} fill={`rgba(${c},0.12)`} stroke={`rgba(${c},0.45)`} strokeDasharray="3 3" />
            <text x={(x1 + x2) / 2} y={T + 12} textAnchor="middle" fontSize="10" fill={`rgb(${c})`}>{b.label}</text>
            {b.t === 'low' && <><line x1={x1} x2={Math.max(x1 + 6, x2)} y1={y(top)} y2={y(top)} stroke="#ef4444" strokeWidth="2.5" /><text x={x1 - 5} y={y(top) + 3} textAnchor="end" fontSize="10" fill="#fca5a5">a blocker must reach {Math.round(top)}°</text></>}
          </g>
        );
      })}
      <polyline points={path.map((s) => `${x(s.azimuth)},${y(s.elevation)}`).join(' ')} fill="none" stroke="#fbbf24" strokeWidth="2" opacity="0.85" />
      {dots.map((d, di) => {
        const k = kind(d.pctOfModel); const cx = x(d.sun.azimuth); const cy = H - B + 24;  // hour dots sit in a strip under the ground line so they never cover the curves
        return (
          <g key={d.hour}>
            <circle cx={cx} cy={cy} r="10" fill={COLOR[k]} opacity="0.95"><title>{`${pad(d.hour - 1)}:00 to ${pad(d.hour)}:00: ${d.pctOfModel != null ? `${Math.round(d.pctOfModel)}% of the solar model` : 'no reading'}; sun ${Math.round(d.sun.azimuth)}° (${facingWords(d.sun.azimuth)}), ${Math.round(d.sun.elevation)}° high`}</title></circle>
            <text x={cx} y={cy + 3.5} textAnchor="middle" fontSize="9" fontWeight="700" fill="#0b0b0c">{d.hour}</text>
            {d.pctOfModel != null && <text x={cx} y={cy + (di % 2 ? 33 : 22)} textAnchor="middle" fontSize="9" fill={COLOR[k]}>{Math.round(d.pctOfModel)}%</text>}
          </g>
        );
      })}
      {kwPts.length > 1 && <>
        {kwPts.every((q) => q.alt != null) && <polyline points={kwPts.map((q) => `${q.x},${q.alt}`).join(' ')} fill="none" stroke="#a78bfa" strokeWidth="2" strokeDasharray="6 4" strokeLinecap="round" />}
        <polyline points={kwPts.map((q) => `${q.x},${q.model}`).join(' ')} fill="none" stroke="#4ade80" strokeWidth="2" strokeDasharray="2 4" strokeLinecap="round" />
        <polyline points={kwPts.map((q) => `${q.x},${q.real}`).join(' ')} fill="none" stroke="#fb923c" strokeWidth="2.4" strokeLinejoin="round" />
        {kwPts.map((q) => <circle key={q.r.hour} cx={q.x} cy={q.real} r="3.2" fill="#fb923c"><title>{`${clock(q.r.hour)}: made ${q.r.realKw} kW, the sun should give ${q.r.modelKw} kW`}</title></circle>)}
        {kwTicks.map((g) => <text key={g} x={W - Rr + 6} y={yk(g) + 3} fontSize="10" fill="#fb923c" opacity="0.85">{g} kW</text>)}
      </>}
    </svg>
  );
}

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
  // The plain reading: what the chart shows, in a sentence anyone can follow.
  const table = hours.filter((h) => h.realKw != null && h.modelKw > 0);
  const sumReal = table.reduce((t, h) => t + h.realKw, 0); const sumModel = table.reduce((t, h) => t + h.modelKw, 0);
  const overall = sumModel > 0 ? Math.round((100 * sumReal) / sumModel) : null;
  const first = table[0]; const last = table.at(-1);
  const plain = [];
  if (overall != null) plain.push(`Over the last ${orient.hourProfile.days} days this plant made about ${overall}% of what the sun should give it.`);
  if (table.length >= 4 && first && last && Math.abs(last.pctOfModel - first.pctOfModel) >= 25) plain.push(`The gap is not even: ${clock(first.hour)} makes ${first.pctOfModel}% and ${clock(last.hour)} makes ${last.pctOfModel}%.`);
  if (bigGap) plain.push(`A gap this size is mostly not about direction: at ${tilt != null ? `${Math.round(tilt)}° tilt` : 'a low tilt'} the compass direction moves the prediction very little. Check first the panel count and kWp${unverified ? ' (the details came from another user)' : ''}, then shade and any inverter limit.${dirWrong ? ' The uneven shape is a smaller hint that the direction may also be off.' : ''}`);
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
          <>
            <div className="pd-rs-grid">
              <SkyView lat={lat} lon={lon} date={date} hours={hours} lows={lows} aboves={aboves} rows={best ? table : table.map((r) => ({ ...r, altKw: null }))} />
              <div className="pd-rs-side"><TopView facing={facing} best={best} wedges={wedges} /><p className="pd-foot">From above, north at the top. Grey: the panels as entered, the arrow is the way they face.{best ? ' Purple dashed: where the output says they point.' : ''}{wedges.length ? ' Red wedge: where a blocker would have to be.' : ''}</p></div>
            </div>
            <div className="pd-rs-key" aria-hidden="true">
              <span><i style={{ background: '#fbbf24', height: 3 }} />today's sun (left scale: how high)</span>
              <span><i style={{ background: 'repeating-linear-gradient(90deg,#4ade80 0 3px,transparent 3px 7px)', height: 3, width: 18 }} />what the sun should give, kW (right scale)</span>
              <span><i style={{ background: '#fb923c', height: 3, width: 18 }} />what the plant really made, kW</span>
              {table.length > 1 && table.every((r) => r.altKw != null) && best && <span><i style={{ background: 'repeating-linear-gradient(90deg,#a78bfa 0 6px,transparent 6px 10px)', height: 3, width: 18 }} />what the sun would give if the roof faced {point(best.facingDeg)}, tilted {Math.round(best.tiltDeg)}°</span>}
              <span><i style={{ background: COLOR.low, borderRadius: '50%' }} />hour far short</span>
              <span><i style={{ background: COLOR.short, borderRadius: '50%' }} />hour somewhat short</span>
              <span><i style={{ background: COLOR.ok, borderRadius: '50%' }} />hour about right</span>
              <span><i style={{ background: COLOR.high, borderRadius: '50%' }} />hour far above</span>
              <span>number in a dot = the hour it ends at</span>
            </div>
          </>
        )}
      </div>
      <div className="pd-rs-chips">
        {chip('Entered in Settings', tilt === 0 ? 'flat roof' : `faces ${point(facing)}`, tilt != null ? `tilted ${Math.round(tilt)}°${unverified ? ' · unverified' : ''}` : unverified ? 'unverified' : null)}
        {best ? chip('Output looks more like', `faces ${point(best.facingDeg)}`, `tilted ${Math.round(best.tiltDeg)}°, worth checking`) : null}
        {todayPct != null ? chip('Today vs the sun', `${todayPct}%`, `${weather.actualAcKwh} of ${modelSoFar.toFixed(1)} kWh in the hours compared`) : null}
        {overall != null ? chip('Last days vs the sun', `${overall}%`, `${orient.hourProfile.days} finished days`) : null}
      </div>
      <details className="pd-rs-more">
        <summary>How this was worked out</summary>
        {learnedPct != null && <p className="pd-foot">This plant's own usual level, learned from its own days, is {learnedPct}% of what the sun should give. A loss it always has is part of that level, so the bars compare with the sun, not with the plant's habit.</p>}
        {evidence.length > 0 && <ul className="pd-rs-evidence">{evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>}
        <p className="pd-foot">{bigGap ? 'Confirm the panel count, kWp and tilt with the owner, then look for shade and inverter limits; a phone compass check of the direction is quick too. ' : directionSentence(orient) ? 'Check the roof direction with a phone compass and correct it in Settings. ' : ''}A picture from the numbers, not a survey: confirm it by looking at the roof.</p>
      </details>
    </section>
  );
}

import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Pause, Play } from 'lucide-react';
import { sunPosition } from '../sunPosition';
import { facingWords } from '../roofAngleReading';

// A roof in 3D, drawn in SVG: the house, the panels at their entered direction and tilt, the sun where it really is, and the shadow the
// panels throw. World axes are metres: x east, y north, z up. The panel layout (one row) is a drawing, not a survey of the roof.
const rad = (d) => (d * Math.PI) / 180;
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const mul = (a, k) => [a[0] * k, a[1] * k, a[2] * k];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const dir = (az, el) => [Math.sin(rad(az)) * Math.cos(rad(el)), Math.cos(rad(az)) * Math.cos(rad(el)), Math.sin(rad(el))];

const HOUSE = { w: 8.4, d: 5.6, h: 3.2 };
const SKY = 8.2;   // radius of the dome the sun travels on
const PANEL = { w: 1.13, l: 2.28 };
const SHARE = (pct) => (pct >= 115 ? '#38bdf8' : pct >= 85 ? '#34d399' : pct >= 55 ? '#f59e0b' : '#ef4444');
const pad = (n) => String(n).padStart(2, '0');
const hhmm = (h) => { const m = Math.round(h * 60); return `${pad(Math.floor(m / 60))}:${pad(m % 60)}`; };
const nowIST = () => { const t = new Date(Date.now() + 19_800_000); return { date: t.toISOString().slice(0, 10), hour: t.getUTCHours() + t.getUTCMinutes() / 60 }; };

function Scene({ lat, lon, date, hour, facing, tilt, panels, white, mounting, yaw, pitch, rows = [], lows = [], compact }) {
  const phone = !compact && window.innerWidth < 640;   // a tighter frame and larger words on a small screen
  const W = compact ? 132 : phone ? 500 : 640; const H = compact ? 100 : 420;
  const k = compact ? 6.4 : phone ? 25.5 : 27;
  const words = phone ? 1.5 : 1;
  const cx = W / 2; const cy = compact ? H * 0.65 : H * 0.65;
  const clip = `r3d${useId().replace(/:/g, '')}`;
  const C = rad(yaw); const P = rad(pitch);
  const right = [-Math.cos(C), Math.sin(C), 0];
  const up = [-Math.sin(C) * Math.sin(P), -Math.cos(C) * Math.sin(P), Math.cos(P)];
  const eye = [Math.sin(C) * Math.cos(P), Math.cos(C) * Math.cos(P), Math.sin(P)];
  const xy = (p) => [cx + k * dot(p, right), cy - k * dot(p, up)];
  const pts = (list) => list.map((p) => xy(p).map((v) => v.toFixed(1)).join(',')).join(' ');

  const sun = sunPosition(lat, lon, date, hour);
  const day = sun.elevation > 0;
  const toSun = dir(sun.azimuth, sun.elevation);
  const path = useMemo(() => {
    const out = [];
    for (let t = 5; t <= 19.01; t += 0.2) {
      const s = sunPosition(lat, lon, date, t);
      if (s.elevation > 0) out.push({ t, p: mul(dir(s.azimuth, s.elevation), SKY) });
    }
    return out;
  }, [lat, lon, date]);

  // The panels: `down` runs down the slope towards the way they face, `across` along the row.
  const f = rad(facing); const s = rad(tilt);
  const normal = [Math.sin(f) * Math.sin(s), Math.cos(f) * Math.sin(s), Math.cos(s)];
  const down = [Math.sin(f) * Math.cos(s), Math.cos(f) * Math.cos(s), -Math.sin(s)];
  const across = [Math.cos(f), -Math.sin(f), 0];
  const n = Math.min(Math.max(panels || 6, 1), 14);
  const perRow = n > 7 ? Math.ceil(n / 2) : n;
  const rowCount = Math.ceil(n / perRow);
  const lowEdge = mounting === 'frame' ? 1.2 : mounting === 'flush' ? 0.15 : 0.5;
  const centre = [0, 0, HOUSE.h + lowEdge + (PANEL.l * rowCount * Math.sin(s)) / 2];
  const at = (u, v) => add(centre, add(mul(across, u), mul(down, v)));
  const quads = Array.from({ length: n }, (_, i) => {
    const col = i % perRow; const row = Math.floor(i / perRow);
    const u = (col - (perRow - 1) / 2) * (PANEL.w + 0.06); const v = (row - (rowCount - 1) / 2) * (PANEL.l + 0.08);
    const c = [at(u - PANEL.w / 2, v - PANEL.l / 2), at(u + PANEL.w / 2, v - PANEL.l / 2), at(u + PANEL.w / 2, v + PANEL.l / 2), at(u - PANEL.w / 2, v + PANEL.l / 2)];
    return { c, u, v, depth: dot(at(u, v), eye) };
  }).sort((a, b) => a.depth - b.depth);
  const half = (perRow * (PANEL.w + 0.06)) / 2; const reach = (rowCount * PANEL.l) / 2;
  const legs = [[-half, -reach], [half, -reach], [half, reach], [-half, reach]].map(([u, v]) => at(u, v));

  // How squarely the sun strikes the panels (1 = straight on): it sets how brightly they are drawn.
  const strike = day ? Math.max(0, dot(normal, toSun)) : 0;
  const glow = `rgb(${Math.round(30 + 40 * strike)}, ${Math.round(48 + 110 * strike)}, ${Math.round(92 + 150 * strike)})`;
  const onRoof = (p) => add(p, mul(toSun, -(p[2] - HOUSE.h) / toSun[2]));

  const hx = HOUSE.w / 2; const hy = HOUSE.d / 2;
  // The house is drawn square to the panels (its real outline is not known).
  const ahead = [Math.sin(f), Math.cos(f), 0];
  const corner = (x, y, z) => add(add(mul(across, x * hx), mul(ahead, y * hy)), [0, 0, z]);
  const walls = [[ahead, [-1, 1], [1, 1]], [across, [1, 1], [1, -1]], [mul(ahead, -1), [1, -1], [-1, -1]], [mul(across, -1), [-1, -1], [-1, 1]]];
  const roof = [corner(-1, -1, HOUSE.h), corner(1, -1, HOUSE.h), corner(1, 1, HOUSE.h), corner(-1, 1, HOUSE.h)];
  const ring = Array.from({ length: 60 }, (_, i) => mul(dir(i * 6, 0), SKY));

  const rowAt = (t) => rows.find((r) => t >= r.hour - 1 && t < r.hour);
  const segments = path.slice(1).map((b, i) => {
    const a = path[i]; const r = rowAt((a.t + b.t) / 2);
    return { a: a.p, b: b.p, colour: r ? SHARE(r.pctOfModel) : '#fbbf24', front: dot(add(a.p, b.p), eye) > 0, judged: !!r };
  });
  const arc = (front) => segments.filter((g) => g.front === front).map((g, i) => {
    const [x1, y1] = xy(g.a); const [x2, y2] = xy(g.b);
    return <line key={i} x1={x1} y1={y1} x2={x2} y2={y2} stroke={g.colour} strokeWidth={compact ? 1.4 : g.judged ? 4.5 : 2} strokeLinecap="round" opacity={front ? 0.95 : 0.55} />;
  });
  const [sx, sy] = xy(mul(toSun, SKY));
  const sunDisc = day && (
    <g>
      <circle cx={sx} cy={sy} r={compact ? 9 : 30} fill="url(#r3d-glow)" />
      <circle cx={sx} cy={sy} r={compact ? 3.6 : 10} fill="#fde047" stroke="#f59e0b" strokeWidth={compact ? 0.8 : 1.5} />
    </g>
  );
  const tip = mul(dir(facing, 0), SKY * 0.78); const tail = mul(dir(facing, 0), SKY * 0.56);
  const side = mul(dir(facing + 90, 0), 0.45); const back = mul(dir(facing, 0), -0.9);

  return (
    <svg viewBox={`0 0 ${W} ${H}`} width={compact ? W : '100%'} height={compact ? H : undefined} aria-hidden="true">
      <defs>
        <radialGradient id="r3d-glow"><stop offset="0" stopColor="#fde047" stopOpacity="0.65" /><stop offset="1" stopColor="#fde047" stopOpacity="0" /></radialGradient>
        <clipPath id={clip}><polygon points={pts(roof)} /></clipPath>
      </defs>
      <polygon points={pts(ring)} fill="currentColor" fillOpacity="0.06" stroke="currentColor" strokeOpacity="0.25" strokeDasharray="3 4" />
      {!compact && lows.map((w, i) => {
        const arcPts = path.filter((q) => q.t >= w.from && q.t <= w.to).map((q) => q.p);
        if (arcPts.length < 2) return null;
        const foot = arcPts.map((p) => mul([p[0], p[1], 0], SKY / Math.hypot(p[0], p[1]))).reverse();
        const [lx, ly] = xy(arcPts[Math.floor(arcPts.length / 2)]);
        return (
          <g key={i}>
            <polygon points={pts([...arcPts, ...foot])} fill="#ef4444" fillOpacity="0.14" stroke="#ef4444" strokeOpacity="0.6" strokeDasharray="4 4" />
            <text x={lx} y={ly - 10} textAnchor="middle" fontSize={11 * words} fill="#f87171">low {pad(w.from)}-{pad(w.to)}h</text>
          </g>
        );
      })}
      {['N', 'E', 'S', 'W'].map((l, i) => {
        const [x, y] = xy(mul(dir(i * 90, 0), SKY * 1.12));
        return <text key={l} x={x} y={y + (compact ? 3 : 4)} textAnchor="middle" fontSize={compact ? 8 : 13 * words} fontWeight="700" fill={l === 'N' ? '#f87171' : 'currentColor'} opacity={compact && l !== 'N' ? 0 : 0.85}>{l}</text>;
      })}
      <polygon points={pts([tip, add(add(tip, back), side), add(add(tip, back), mul(side, -1))])} fill="#a78bfa" />
      <polyline points={pts([tail, add(tip, back)])} stroke="#a78bfa" strokeWidth={compact ? 1.6 : 4} fill="none" />
      {arc(false)}
      {day && toSun[2] > 0 && dot(toSun, eye) <= 0 && sunDisc}
      {walls.map(([nv, a, b], i) => (dot(nv, eye) > 0.001 ? (
        <polygon key={i} points={pts([corner(a[0], a[1], 0), corner(b[0], b[1], 0), corner(b[0], b[1], HOUSE.h), corner(a[0], a[1], HOUSE.h)])}
          fill={`rgb(${[88, 108, 76, 96][i]}, ${[92, 112, 80, 100][i]}, ${[104, 126, 92, 112][i]})`} stroke="rgba(255,255,255,0.14)" />
      ) : null))}
      <polygon points={pts(roof)} fill={white ? '#d9dde3' : '#7d828c'} stroke="rgba(255,255,255,0.35)" />
      {day && toSun[2] > 0.08 && (
        <g clipPath={`url(#${clip})`} fill="#000" fillOpacity="0.38">
          {quads.map((q, i) => <polygon key={i} points={pts(q.c.map(onRoof))} />)}
        </g>
      )}
      {legs.map((p, i) => { const [x1, y1] = xy(p); const [x2, y2] = xy([p[0], p[1], HOUSE.h]); return <line key={i} x1={x1} y1={y1} x2={x2} y2={y2} stroke="#475569" strokeWidth={compact ? 1 : 3} />; })}
      {quads.map((q, i) => (
        <g key={i}>
          <polygon points={pts(q.c)} fill={glow} stroke="#cbd5e1" strokeWidth={compact ? 0.5 : 1.2} />
          {!compact && [-1, 0, 1].map((m) => <polyline key={m} points={pts([at(q.u - PANEL.w / 2, q.v + (m * PANEL.l) / 4), at(q.u + PANEL.w / 2, q.v + (m * PANEL.l) / 4)])} stroke="#cbd5e1" strokeOpacity="0.3" fill="none" />)}
        </g>
      ))}
      {!compact && day && strike > 0 && [-half * 0.7, 0, half * 0.7].map((u) => {
        const [x, y] = xy(at(u, 0));
        return <line key={u} x1={sx} y1={sy} x2={x} y2={y} stroke="#fde047" strokeWidth="1.2" strokeDasharray="2 6" opacity={0.25 + 0.5 * strike} />;
      })}
      {arc(true)}
      {day && dot(toSun, eye) > 0 && sunDisc}
      {!compact && path.length > 0 && [path[0], path[path.length - 1]].map((q, i) => {
        const [x, y] = xy(q.p);
        return <text key={i} x={x} y={y + 18} textAnchor={x < W * 0.2 ? 'start' : x > W * 0.8 ? 'end' : 'middle'} fontSize={11 * words} fill="#d97706">{i ? 'sunset' : 'sunrise'} {hhmm(q.t)}</text>;
      })}
    </svg>
  );
}

// Three.js is large, so it is fetched only when a 3D view is on screen.
const loadScene = () => import('./roofScene.js');

const isDark = () => document.documentElement.dataset.theme === 'dark';
function useDark() {
  const [dark, setDark] = useState(isDark);
  useEffect(() => {
    const watch = new MutationObserver(() => setDark(isDark()));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    return () => watch.disconnect();
  }, []);
  return dark;
}

function useSnapshot(config, ready) {
  const [url, setUrl] = useState(null);
  const key = JSON.stringify(config);
  useEffect(() => {
    if (!ready) return undefined;
    let live = true;
    loadScene().then((m) => { if (live) setUrl(m.roofSnapshot(JSON.parse(key), 132, 100)); }).catch(() => {});   // the drawing stays
    return () => { live = false; };
  }, [key, ready]);
  return url;
}

// The small one for a list of plants: the roof with the sun where it is right now.
export function RoofThumb({ meta }) {
  const dark = useDark();
  const lat = Number(meta?.latitude); const lon = Number(meta?.longitude); const tilt = Number(meta?.tiltDeg);
  const facing = Number(meta?.facingDeg);
  const ready = meta?.latitude != null && meta?.longitude != null && meta?.facingDeg != null && meta?.tiltDeg != null;
  const { date, hour } = nowIST();
  const sun = sunPosition(lat, lon, date, hour);
  const shot = useSnapshot({ lat, lon, date, hour: Math.round(hour * 6) / 6, facing, tilt, panels: Number(meta?.panelCount), white: meta?.roofSurface === 'white', mounting: meta?.mounting, dark }, ready);
  if (!ready) return null;
  const words = `${tilt === 0 ? 'Flat panels' : `Panels face ${facingWords(facing)}, tilted ${Math.round(tilt)}°`}. ${sun.elevation > 0 ? `Sun now in the ${facingWords(sun.azimuth)}, ${Math.round(sun.elevation)}° high.` : 'The sun is down.'}`;
  return (
    <span className="r3d-thumb" role="img" aria-label={words} title={words} data-night={sun.elevation <= 0 || undefined}>
      {shot ? <img src={shot} width="132" height="100" alt="" /> : <Scene compact lat={lat} lon={lon} date={date} hour={hour} facing={facing} tilt={tilt} panels={Number(meta.panelCount)} white={meta.roofSurface === 'white'} mounting={meta.mounting} yaw={facing + 28} pitch={32} />}
    </span>
  );
}

// The large one: drag to turn the house, slide or play to move the sun through the day.
export default function Roof3D({ lat, lon, date, facing, tilt, panels, white, mounting, rows, lows, days }) {
  const [flat, setFlat] = useState(false);   // true when the browser cannot do 3D: the drawing is shown instead
  const host = useRef(null);
  const dark = useDark();
  const view = useRef(null);
  const rise = useMemo(() => { for (let t = 4; t < 12; t += 0.05) if (sunPosition(lat, lon, date, t).elevation > 0) return t; return 6; }, [lat, lon, date]);
  const set = useMemo(() => { for (let t = 20; t > 12; t -= 0.05) if (sunPosition(lat, lon, date, t).elevation > 0) return t; return 18; }, [lat, lon, date]);
  const start = () => { const n = nowIST(); return n.date === date && n.hour > rise && n.hour < set ? n.hour : 10; };
  const [hour, setHour] = useState(start);
  const [playing, setPlaying] = useState(false);
  useEffect(() => {
    if (!playing) return undefined;
    const id = setInterval(() => setHour((h) => (h + 0.1 > set ? rise : h + 0.1)), 80);
    return () => clearInterval(id);
  }, [playing, rise, set]);
  const at = Math.min(set, Math.max(rise, hour));
  const sun = sunPosition(lat, lon, date, at);
  const f = rad(facing); const s = rad(tilt);
  const strike = Math.round(100 * Math.max(0, dot([Math.sin(f) * Math.sin(s), Math.cos(f) * Math.sin(s), Math.cos(s)], dir(sun.azimuth, sun.elevation))));
  const row = (rows || []).find((r) => at >= r.hour - 1 && at < r.hour);

  const latest = useRef(at); latest.current = at;
  const built = JSON.stringify({ lat, lon, date, facing, tilt, panels, white, mounting, dark, rows: (rows || []).map((r) => ({ hour: r.hour, pctOfModel: r.pctOfModel })), lows: lows || [] });
  useEffect(() => {
    let live = true;
    loadScene().then((m) => { if (live && host.current) view.current = m.createRoofView(host.current, { ...JSON.parse(built), hour: latest.current }); })
      .catch(() => { if (live) setFlat(true); });
    return () => { live = false; view.current?.destroy(); view.current = null; };
  }, [built]);
  useEffect(() => { view.current?.setHour(at); }, [at]);

  return (
    <div className="r3d">
      <div className="r3d-stage" data-night={sun.elevation <= 0 || undefined} data-low={(sun.elevation > 0 && sun.elevation < 15) || undefined} role="img" aria-label={`3D view of the roof. At ${hhmm(at)} the sun is in the ${facingWords(sun.azimuth)}, ${Math.round(sun.elevation)} degrees high.`}>
        {flat
          ? <Scene lat={lat} lon={lon} date={date} hour={at} facing={facing} tilt={tilt} panels={panels} white={white} mounting={mounting} yaw={facing + 28} pitch={30} rows={rows} lows={lows} />
          : <><div className="r3d-canvas" ref={host} /><span className="r3d-hint">drag to turn</span></>}
      </div>
      <div className="r3d-time">
        <button type="button" className="r3d-play" onClick={() => setPlaying((p) => !p)} aria-label={playing ? 'Pause the day' : 'Play the day'}>{playing ? <Pause size={15} aria-hidden="true" /> : <Play size={15} aria-hidden="true" />}</button>
        <input type="range" min={rise} max={set} step="0.05" value={at} onChange={(e) => { setPlaying(false); setHour(Number(e.target.value)); }} aria-label="Time of day" aria-valuetext={hhmm(at)} />
        <b>{hhmm(at)}</b>
      </div>
      <div className="r3d-facts">
        <div><small>Sun</small><b>{facingWords(sun.azimuth)}</b><span>{Math.round(sun.elevation)}° high</span></div>
        <div><small>Sunlight on the panels</small><b>{strike}%</b><span>of a head-on hit, by angle alone</span></div>
        {row
          ? <div style={{ '--r3d': SHARE(row.pctOfModel) }} data-judged><small>This hour, last {days} days</small><b>{row.pctOfModel}%</b><span>made {row.realKw.toFixed(2)} of {row.modelKw.toFixed(2)} kW the sun should give</span></div>
          : <div><small>This hour</small><b>–</b><span>no comparison for this hour</span></div>}
      </div>
    </div>
  );
}

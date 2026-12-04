import { useEffect, useRef, useState } from 'react';
import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url';
import { Check, MapPin, RotateCcw, RotateCw, Search, X } from 'lucide-react';
import { resolveLocation } from '../api';

maplibregl.setWorkerUrl(workerUrl);

// The one map for a plant's site. The arrow's tail is the roof location (the centre of the screen), and the arrow
// points the way the panels face. Paste a Google Maps link to jump to the roof, drag to place the tail on it, then
// turn the map until the panels' HIGH edge is at the top: rain would run down the screen, so the panels face the
// compass direction pointing down the screen. MapLibre's bearing is the compass direction at the top of the screen,
// so facing = bearing + 180.
const SATELLITE = {
  version: 8,
  sources: {
    sat: {
      type: 'raster',
      tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
      tileSize: 256,
      maxzoom: 19,
      attribution: 'Imagery © Esri, Maxar, Earthstar Geographics',
    },
  },
  layers: [{ id: 'sat', type: 'raster', source: 'sat' }],
};

const DEFAULT_CENTER = [11.672828, 78.052574];
const NAMES = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW'];
const norm = (d) => ((Math.round(d) % 360) + 360) % 360;
export const cardinal8 = (d) => ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][Math.floor((norm(d) + 22.5) / 45) % 8];
const name16 = (d) => NAMES[Math.floor((norm(d) + 11.25) / 22.5) % 16];
const round6 = (n) => Number(Number(n).toFixed(6));
const metres = (a, b) => Math.hypot((a.lat - b.lat) * 111_320, (a.lon - b.lon) * 111_320 * Math.cos((a.lat * Math.PI) / 180));

export default function SiteMap({ latitude, longitude, locationLabel, initialFacing, initialMounting, onApply, onClose }) {
  const box = useRef(null);
  const mapRef = useRef(null);
  // The point the link (or the saved pin) named. Moving the arrow away from it makes the arrow's spot the location.
  const anchor = useRef(null);
  const hasPin = Number.isFinite(Number(latitude)) && Number.isFinite(Number(longitude));
  const start = hasPin ? [Number(latitude), Number(longitude)] : DEFAULT_CENTER;
  const [bearing, setBearing] = useState(initialFacing != null ? norm(Number(initialFacing) + 180) : 0);
  const [pos, setPos] = useState({ lat: start[0], lon: start[1] });
  const [label, setLabel] = useState(hasPin ? locationLabel || '' : '');
  const [pinned, setPinned] = useState(hasPin);
  const [facingSet, setFacingSet] = useState(initialFacing != null);
  const [mounting, setMounting] = useState(initialMounting || '');
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const facing = norm(bearing + 180);

  useEffect(() => {
    if (!box.current || mapRef.current) return undefined;
    const map = new maplibregl.Map({
      container: box.current,
      style: SATELLITE,
      center: [start[1], start[0]],
      zoom: hasPin ? 19 : 12,
      maxZoom: 21,
      bearing,
      pitch: 0,
      maxPitch: 0,
      attributionControl: { compact: true },
    });
    map.on('rotate', () => { setBearing(norm(map.getBearing())); setFacingSet(true); });
    anchor.current = { lat: start[0], lon: start[1] };
    map.on('moveend', () => {
      const c = map.getCenter();
      const here = { lat: round6(c.lat), lon: round6(c.lng) };
      setPos(here);
      if (anchor.current && metres(here, anchor.current) > 25) { setLabel(''); setPinned(true); }
    });
    mapRef.current = map;
    return () => { map.remove(); mapRef.current = null; };
    // The map is created once; later changes are pushed in by the handlers below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const turn = (next) => { const b = norm(next); setBearing(b); setFacingSet(true); mapRef.current?.setBearing(b); };

  const find = async (e) => {
    e?.preventDefault?.();
    const q = query.trim();
    if (!q) return;
    setBusy(true); setErr('');
    try {
      const res = await resolveLocation(q);
      mapRef.current?.jumpTo({ center: [res.longitude, res.latitude], zoom: 19 });
      anchor.current = { lat: round6(res.latitude), lon: round6(res.longitude) };
      setPos(anchor.current);
      setLabel(res.label || ''); setPinned(true); setQuery('');
    } catch (ex) {
      setErr(ex.message || 'Could not find that link or town.');
    } finally {
      setBusy(false);
    }
  };

  const apply = () => {
    const out = {
      latitude: pos.lat,
      longitude: pos.lon,
      locationLabel: label || `Pinned (${pos.lat.toFixed(4)}, ${pos.lon.toFixed(4)})`,
    };
    if (facingSet) { out.facingDeg = facing; out.facingCardinal = cardinal8(facing); }
    if (mounting) out.mounting = mounting;
    onApply(out);
  };

  return (
    <div className="rdm" role="dialog" aria-modal="true" aria-label="Set the plant's location and panel direction on the satellite map">
      <div className="rdm-bar">
        <strong>Place the arrow on your panels, then turn the map until their higher edge is at the top</strong>
        <button type="button" className="rdm-x" onClick={onClose} aria-label="Close"><X size={18} /></button>
      </div>
      <form className="rdm-search" onSubmit={find}>
        <input type="text" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Paste a Google Maps link, coordinates or town" aria-label="Paste a Google Maps link, coordinates or town" />
        <button type="submit" disabled={busy || !query.trim()}><Search size={14} aria-hidden="true" /> {busy ? 'Finding…' : 'Go'}</button>
      </form>
      {err && <p className="rdm-err" role="alert">{err}</p>}
      <div className="rdm-stage">
        <div ref={box} className="rdm-map" />
        <div className="rdm-top" aria-hidden="true">HIGH EDGE ↑</div>
        <svg className="rdm-arrow" viewBox="0 0 60 130" aria-hidden="true">
          <line x1="30" y1="14" x2="30" y2="104" stroke="#fff" strokeWidth="5" strokeLinecap="round" />
          <polygon points="12,94 48,94 30,124" fill="#fff" />
          <circle cx="30" cy="14" r="9" fill="#fff" />
          <line x1="30" y1="14" x2="30" y2="104" stroke="#f59e0b" strokeWidth="3" strokeLinecap="round" />
          <polygon points="16,97 44,97 30,118" fill="#f59e0b" />
          <circle cx="30" cy="14" r="6" fill="#f59e0b" />
        </svg>
        <div className="rdm-bottom" aria-hidden="true">↓ RAIN RUNS THIS WAY · PANELS FACE THIS WAY</div>
      </div>
      <div className="rdm-controls">
        <p className="rdm-read">
          <MapPin size={13} aria-hidden="true" /> {label || `${pos.lat.toFixed(5)}, ${pos.lon.toFixed(5)}`}
          {' · '}Panels face <b>{name16(facing)}</b> <span>{facing}°</span>{!facingSet && <span> (turn the map to set)</span>}
        </p>
        <div className="rdm-row">
          <button type="button" onClick={() => turn(bearing - 1)} aria-label="Turn left 1 degree"><RotateCcw size={15} /> 1°</button>
          <input type="range" min="0" max="359" step="1" value={bearing} onChange={(e) => turn(Number(e.target.value))} aria-label="Map rotation" />
          <button type="button" onClick={() => turn(bearing + 1)} aria-label="Turn right 1 degree">1° <RotateCw size={15} /></button>
        </div>
        <div className="rdm-mount" role="group" aria-label="How the panels are mounted">
          <button type="button" aria-pressed={mounting === 'flush'} onClick={() => setMounting('flush')}>Laid on the roof sheets</button>
          <button type="button" aria-pressed={mounting === 'frame'} onClick={() => setMounting('frame')}>On a frame</button>
        </div>
        <p className="rdm-hint">{mounting === 'flush' ? 'Panels follow the roof, so they tilt with its slope (usually a low 5–15°). Line the roof\'s high side up.' : mounting === 'frame' ? 'A frame sets its own angle, whatever the roof does. Line the frame\'s high side up.' : 'Pick how the panels sit so a sensible tilt is suggested.'} Drag to move the map under the arrow, scroll to zoom, right-drag or two fingers to turn. On a frame, line the frame's high side up.</p>
        <div className="rdm-row rdm-end">
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="button" className="rdm-ok" onClick={apply} disabled={!pinned && !facingSet}><Check size={15} /> Use this</button>
        </div>
      </div>
    </div>
  );
}

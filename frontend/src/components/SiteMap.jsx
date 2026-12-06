import { useEffect, useRef, useState } from 'react';
import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url';
import { Check, FlipVertical2, Layers, MapPin, Ruler, RotateCcw, RotateCw, Search, X } from 'lucide-react';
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
    osm: { type: 'raster', tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'], tileSize: 256, maxzoom: 19, attribution: '© OpenStreetMap contributors' },
    roads: { type: 'raster', tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}'], tileSize: 256, maxzoom: 16 },
    places: { type: 'raster', tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}'], tileSize: 256, maxzoom: 16 },
  },
  layers: [
    { id: 'sat', type: 'raster', source: 'sat' },
    { id: 'osm', type: 'raster', source: 'osm', layout: { visibility: 'none' } },
    { id: 'roads', type: 'raster', source: 'roads', layout: { visibility: 'none' } },
    { id: 'places', type: 'raster', source: 'places', layout: { visibility: 'none' } },
  ],
};

// Free imagery layers. Esri publishes every past release of its imagery ("Wayback"), so when the default picture of a roof is
// old, an older or newer release may still show it. The release list comes from Esri's own public index.
const ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
const CLARITY = 'https://clarity.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
const waybackUrl = (release) => `https://wayback.maptiles.arcgis.com/arcgis/rest/services/world_imagery/mapserver/tile/${release}/{z}/{y}/{x}`;
const WAYBACK_INDEX = 'https://s3-us-west-2.amazonaws.com/config.maptiles.arcgis.com/waybackconfig.json';

const DEFAULT_CENTER = [11.672828, 78.052574];
const NAMES = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW'];
const norm = (d) => ((Math.round(d) % 360) + 360) % 360;
export const cardinal8 = (d) => ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][Math.floor((norm(d) + 22.5) / 45) % 8];
const name16 = (d) => NAMES[Math.floor((norm(d) + 11.25) / 22.5) % 16];
const round6 = (n) => Number(Number(n).toFixed(6));
// Compass direction (0-360) of the straight line from a to b.
const azimuth = (a, b) => {
  const r = Math.PI / 180;
  const dl = (b.lon - a.lon) * r;
  const y = Math.sin(dl) * Math.cos(b.lat * r);
  const x = Math.cos(a.lat * r) * Math.sin(b.lat * r) - Math.sin(a.lat * r) * Math.cos(b.lat * r) * Math.cos(dl);
  return (Math.atan2(y, x) / r + 360) % 360;
};
const metres = (a, b) => Math.hypot((a.lat - b.lat) * 111_320, (a.lon - b.lon) * 111_320 * Math.cos((a.lat * Math.PI) / 180));

export default function SiteMap({ latitude, longitude, locationLabel, initialFacing, initialMounting, onApply, onClose, inline = false }) {
  const box = useRef(null);
  const mapRef = useRef(null);
  // The point the link (or the saved pin) named. Moving the arrow away from it makes the arrow's spot the location.
  const anchor = useRef(null);
  const edgeMode = useRef(false);
  const edgePts = useRef([]);
  const edgeMarks = useRef([]);
  const [picking, setPicking] = useState(false);
  const [edgeHint, setEdgeHint] = useState('');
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
  const [layer, setLayer] = useState('esri');
  const [releases, setReleases] = useState(null);
  const [release, setRelease] = useState('');

  // Show one of: satellite (standard, Clarity or an archived release), satellite with roads and place names, or a street map.
  const show = (kind, rel) => {
    const m = mapRef.current;
    if (!m) return;
    const vis = (id, on) => m.getLayer(id) && m.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
    vis('sat', kind !== 'streets');
    vis('osm', kind === 'streets');
    vis('roads', kind === 'hybrid');
    vis('places', kind === 'hybrid');
    const url = kind === 'clarity' ? CLARITY : kind === 'wayback' && rel ? waybackUrl(rel) : ESRI;
    m.getSource('sat')?.setTiles([url]);
  };
  const pickLayer = async (kind) => {
    setLayer(kind);
    if (kind === 'wayback' && !releases) {
      try {
        const cfg = await (await fetch(WAYBACK_INDEX)).json();
        const list = Object.entries(cfg)
          .map(([id, v]) => ({ id, date: (String(v.itemTitle).match(/\d{4}-\d{2}-\d{2}/) || [''])[0] }))
          .filter((r) => r.date)
          .sort((x, y) => y.date.localeCompare(x.date));
        setReleases(list);
        if (list.length) { setRelease(list[0].id); show('wayback', list[0].id); }
      } catch { setReleases([]); setErr('Could not load the list of older imagery. Check your connection and try again.'); }
      return;
    }
    show(kind, release);
  };
  const pickRelease = (id) => { setRelease(id); show('wayback', id); };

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
    // Align to a roof edge: tap two points along the ridge or eave and the map turns until that edge runs left to right.
    map.on('click', (e) => {
      if (!edgeMode.current) return;
      const pt = { lat: e.lngLat.lat, lon: e.lngLat.lng };
      const el = document.createElement('div');
      el.className = 'rdm-dot';
      edgeMarks.current.push(new maplibregl.Marker({ element: el }).setLngLat([pt.lon, pt.lat]).addTo(map));
      edgePts.current.push(pt);
      if (edgePts.current.length === 1) { setEdgeHint('Now tap a second point further along the same edge.'); return; }
      const [a, b] = edgePts.current;
      const next = (azimuth(a, b) + 90) % 360;
      edgeMode.current = false; setPicking(false); edgePts.current = [];
      setEdgeHint('Turned so the edge runs left to right. If the high side of the roof is at the bottom, press Flip.');
      const nb = norm(next); setBearing(nb); setFacingSet(true); map.setBearing(nb);
    });
    mapRef.current = map;
    return () => { edgeMarks.current.forEach((m) => m.remove()); map.remove(); mapRef.current = null; };
    // The map is created once; later changes are pushed in by the handlers below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const startEdge = () => {
    edgeMarks.current.forEach((m) => m.remove()); edgeMarks.current = []; edgePts.current = [];
    edgeMode.current = true; setPicking(true); setEdgeHint('Tap one end of a roof edge (the ridge or the lower edge).');
  };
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
    // Only save a location when one was given (a link, a saved pin, or the map was moved). Turning the map alone must not
    // store the starting view as this plant's address.
    const out = pinned ? {
      latitude: pos.lat,
      longitude: pos.lon,
      locationLabel: label || `Pinned (${pos.lat.toFixed(4)}, ${pos.lon.toFixed(4)})`,
    } : {};
    if (facingSet) { out.facingDeg = facing; out.facingCardinal = cardinal8(facing); }
    if (mounting) out.mounting = mounting;
    onApply(out);
  };

  return (
    <div className={inline ? 'rdm rdm-inline' : 'rdm'} role={inline ? 'group' : 'dialog'} aria-modal={inline ? undefined : 'true'} aria-label="Set the plant's location and panel direction on the satellite map">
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
        <div className="rdm-layers rdm-layers-float" role="group" aria-label="Satellite imagery">
          <Layers size={14} aria-hidden="true" />
          <button type="button" aria-pressed={layer === 'esri'} onClick={() => pickLayer('esri')}>Satellite</button>
          <button type="button" aria-pressed={layer === 'hybrid'} onClick={() => pickLayer('hybrid')}>With roads</button>
          <button type="button" aria-pressed={layer === 'streets'} onClick={() => pickLayer('streets')}>Streets</button>
          <button type="button" aria-pressed={layer === 'clarity'} onClick={() => pickLayer('clarity')}>Clarity</button>
          <button type="button" aria-pressed={layer === 'wayback'} onClick={() => pickLayer('wayback')}>Older / newer</button>
          {layer === 'wayback' && releases?.length > 0 && (
            <select value={release} onChange={(e) => pickRelease(e.target.value)} aria-label="Imagery release date">
              {releases.map((r) => <option key={r.id} value={r.id}>{r.date}</option>)}
            </select>
          )}
        </div>

        <div className="rdm-guide" aria-hidden="true" />
        <div className="rdm-guide rdm-guide-v" aria-hidden="true" />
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
        {layer === 'wayback' && <p className="rdm-hint">Esri keeps every past release of its imagery. Step through the dates until your roof looks current. Many dates show the same picture for a place, since the area was only photographed now and then.</p>}
        <p className="rdm-read">
          <MapPin size={13} aria-hidden="true" /> {label || `${pos.lat.toFixed(5)}, ${pos.lon.toFixed(5)}`}
          {' · '}Panels face <b>{name16(facing)}</b> <span>{facing}°</span>{!facingSet && <span> (turn the map to set)</span>}
        </p>
        <div className="rdm-row">
          <button type="button" onClick={() => turn(bearing - 1)} aria-label="Turn left 1 degree"><RotateCcw size={15} /> 1°</button>
          <input type="range" min="0" max="359" step="1" value={bearing} onChange={(e) => turn(Number(e.target.value))} aria-label="Map rotation" />
          <button type="button" onClick={() => turn(bearing + 1)} aria-label="Turn right 1 degree">1° <RotateCw size={15} /></button>
        </div>
        <div className="rdm-row">
          <button type="button" onClick={startEdge} aria-pressed={picking}><Ruler size={15} aria-hidden="true" /> {picking ? 'Tap two points on the edge' : 'Align to a roof edge'}</button>
          <button type="button" onClick={() => turn(bearing + 180)}><FlipVertical2 size={15} aria-hidden="true" /> Flip</button>
        </div>
        {edgeHint && <p className="rdm-hint" role="status">{edgeHint}</p>}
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

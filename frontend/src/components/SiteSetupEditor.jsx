import { lazy, Suspense, useState } from 'react';
import { Compass, MapPin, Sun } from 'lucide-react';
import { presetForTilt, TILT_HINT_GAP_DEG, tiltFromFrame } from '../tiltFromFrame';
const SiteMap = lazy(() => import('./SiteMap'));

const CARDINALS = [
  { id: '', label: 'Not sure', deg: null },
  { id: 'N', label: 'N', deg: 0 },
  { id: 'NE', label: 'NE', deg: 45 },
  { id: 'E', label: 'E', deg: 90 },
  { id: 'SE', label: 'SE', deg: 135 },
  { id: 'S', label: 'S', deg: 180 },
  { id: 'SW', label: 'SW', deg: 225 },
  { id: 'W', label: 'W', deg: 270 },
  { id: 'NW', label: 'NW', deg: 315 },
];

const SLOPES = [
  { id: '', label: 'Not sure', tilt: null },
  { id: 'flat', label: 'Flat (0°)', tilt: 0 },
  { id: 'low', label: 'Low (~5–8°)', tilt: 6 },
  { id: 'medium', label: 'Medium (~15°)', tilt: 15 },
  { id: 'steep', label: 'Steep (~25°)', tilt: 25 },
];

function cardinalFromDeg(deg) {
  const dirs = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
  return dirs[Math.floor((((Number(deg) % 360) + 360) % 360 + 22.5) / 45) % 8];
}

export function buildArraySpecSummary(siteMeta) {
  if (!siteMeta) return '';
  const parts = [];
  if (siteMeta.panelCount && siteMeta.panelWatts) {
    parts.push(`${siteMeta.panelCount}x${siteMeta.panelWatts}W`);
  }
  if (siteMeta.facingCardinal && siteMeta.facingDeg != null) {
    parts.push(`${siteMeta.facingCardinal} ${Math.round(siteMeta.facingDeg)}°`);
  } else if (siteMeta.facingCardinal) {
    parts.push(siteMeta.facingCardinal);
  }
  if (siteMeta.slopePreset === 'flat') {
    parts.push('Flat');
  } else if (siteMeta.slopePreset && siteMeta.tiltDeg != null) {
    const title = siteMeta.slopePreset[0].toUpperCase() + siteMeta.slopePreset.slice(1);
    parts.push(`${title} (~${Math.round(siteMeta.tiltDeg)}°)`);
  }
  const head = parts.join(' ');
  const inputs = Array.isArray(siteMeta.mappedInputs) && siteMeta.mappedInputs.length
    ? siteMeta.mappedInputs.join('/')
    : '';
  if (head && inputs) return `${head} - ${inputs}`;
  return head || inputs || '';
}

// Roof tilt from a measurement. The solar data cannot tell 5 degrees from 15 on a near-flat roof, so a measured tilt is the reliable
// one. Heights are not stored: this only works out a number and offers it; the owner decides.
function TiltHelper({ meta, onUse }) {
  const [open, setOpen] = useState(false);
  const [low, setLow] = useState('');
  const [high, setHigh] = useState('');
  const [rows, setRows] = useState('2');
  const [portrait, setPortrait] = useState(true);
  const result = tiltFromFrame({ lowFt: low, highFt: high, rows, longSideUpSlope: portrait });
  const entered = meta.tiltDeg;
  const differs = result && entered != null && Math.abs(result.tiltDeg - entered) >= TILT_HINT_GAP_DEG;

  return (
    <div className="sp-tilt-helper">
      <button type="button" className="sp-tilt-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {open ? 'Hide' : 'Measure the tilt from your frame'}
      </button>
      {open && (
        <div className="sp-tilt-body">
          <p className="sp-site-hint">
            The generation data cannot tell a 5° roof from a 15° one, so measure it. Tilt = how much higher one edge is than the other,
            over the length of the panels up the slope.
          </p>
          <div className="sp-site-grid-2">
            <label className="sp-site-sub">Low edge height (ft)
              <input type="number" min="0" step="0.1" value={low} onChange={(e) => setLow(e.target.value)} />
            </label>
            <label className="sp-site-sub">High edge height (ft)
              <input type="number" min="0" step="0.1" value={high} onChange={(e) => setHigh(e.target.value)} />
            </label>
            <label className="sp-site-sub">Panels stacked up the slope
              <input type="number" min="1" step="1" value={rows} onChange={(e) => setRows(e.target.value)} />
            </label>
          </div>
          <div className="sp-pill-picker" role="group" aria-label="Panel direction on the slope">
            <span className="sp-site-sub inline-flex items-center mr-1">Each panel:</span>
            <button type="button" aria-pressed={portrait} onClick={() => setPortrait(true)}>Long side up the slope</button>
            <button type="button" aria-pressed={!portrait} onClick={() => setPortrait(false)}>Short side up the slope</button>
          </div>
          {result ? (
            <p className="sp-site-hint" role="status">
              {`A ${result.dropM} m rise over ${result.slopeM} m of panels is a tilt of about ${result.tiltDeg}°.`}
              {differs ? ` Your setting says ${Math.round(entered)}°, which is ${Math.round(Math.abs(result.tiltDeg - entered))}° different; this measured value is the more reliable one.` : ''}
              {' '}
              <button type="button" className="sp-tilt-use" onClick={() => onUse(result.tiltDeg)}>Use {result.tiltDeg}°</button>
            </p>
          ) : (
            (low !== '' || high !== '') && <p className="sp-site-hint">Enter the low and high edge heights (high edge not lower than the low one).</p>
          )}
        </div>
      )}
    </div>
  );
}

export default function SiteSetupEditor({
  siteMeta,
  dcCapacityKwp,
  detectedStrings = [],
  onChangeMeta,
  onChangeDc,
  defaultMapOpen = false,
}) {
  const [showRoofMap, setShowRoofMap] = useState(defaultMapOpen);
  const meta = siteMeta || {};
  const inputs = Array.isArray(meta.mappedInputs) ? meta.mappedInputs : [];
  const hasPin = meta.latitude != null && meta.longitude != null;

  const updateField = (patch) => {
    const next = { ...meta, ...patch };
    Object.keys(next).forEach((k) => {
      if (next[k] === '' || next[k] == null || (Array.isArray(next[k]) && next[k].length === 0)) {
        delete next[k];
      }
    });
    onChangeMeta(Object.keys(next).length ? next : null);
  };

  const handlePanelChange = (countVal, wattsVal) => {
    const cnt = countVal === '' ? null : Number(countVal);
    const w = wattsVal === '' ? null : Number(wattsVal);
    updateField({
      panelCount: cnt && cnt > 0 ? Math.round(cnt) : null,
      panelWatts: w && w > 0 ? w : null,
    });
    if (onChangeDc && cnt > 0 && w >= 50) {
      onChangeDc(String(Number(((cnt * w) / 1000).toFixed(2))));
    }
  };

  const toggleInput = (pv) => {
    const next = inputs.includes(pv) ? inputs.filter((item) => item !== pv) : [...inputs, pv];
    updateField({ mappedInputs: next.sort() });
  };

  const previewSummary = buildArraySpecSummary(meta);

  return (
    <div className="sp-site-editor">
      {/* 1. Location and direction: one satellite map */}
      <div className="sp-site-block">
        <div className="sp-site-row-head">
          <span className="sp-site-label">
            <MapPin size={13} aria-hidden="true" /> Roof location and panel direction
          </span>
          <button type="button" onClick={() => setShowRoofMap(true)} className="sp-link-btn">
            {hasPin ? 'Change on the map' : 'Open the satellite map'}
          </button>
        </div>
        <p className="sp-site-hint">
          {hasPin
            ? `${meta.locationLabel || 'Pinned'} (${Number(meta.latitude).toFixed(4)}, ${Number(meta.longitude).toFixed(4)})${meta.facingCardinal ? ` · panels face ${meta.facingCardinal}${meta.facingDeg != null ? ` ${Math.round(meta.facingDeg)}°` : ''}` : ''}`
            : 'Paste a Google Maps link, place the arrow on your panels and turn the map to set where they face. This also sets the sky used for the weather model.'}
        </p>
        {showRoofMap && (
          <Suspense fallback={null}>
            <SiteMap
              inline
              latitude={meta.latitude}
              longitude={meta.longitude}
              locationLabel={meta.locationLabel}
              initialFacing={meta.facingDeg}
              initialMounting={meta.mounting}
              onClose={() => setShowRoofMap(false)}
              onApply={(patch) => {
                // Suggest a tilt only when none is set: laid on roof sheets follows the roof's low slope, a frame is usually steeper.
                const tilt = !meta.slopePreset && patch.mounting === 'flush' ? { slopePreset: 'low', tiltDeg: 6 }
                  : !meta.slopePreset && patch.mounting === 'frame' ? { slopePreset: 'medium', tiltDeg: 15 } : {};
                updateField({ ...patch, ...tilt });
                setShowRoofMap(false);
              }}
            />
          </Suspense>
        )}
      </div>

      <div className="sp-site-block">
        <label className="sp-site-check">
          <input type="checkbox" checked={meta.openRoof === true} onChange={(e) => updateField({ openRoof: e.target.checked })} />
          <span><b>Open roof</b> — no tree, wall, tank or building throws a shadow on these panels at any time of day</span>
        </label>
        <p className="sp-site-hint">Plants marked open are used as the clean reference when the shade tracker checks the other plants. Only tick this if you are sure.</p>
      </div>

      {/* 2. Panels & Capacity */}
      <div className="sp-site-grid-3">
        <div>
          <label className="sp-site-sub" htmlFor="site-panel-count">Panel count</label>
          <input
            id="site-panel-count"
            type="number"
            min="1"
            max="500"
            value={meta.panelCount ?? ''}
            onChange={(e) => handlePanelChange(e.target.value, meta.panelWatts ?? '')}
            placeholder="e.g. 6"
            className="sp-site-input"
          />
        </div>
        <div>
          <label className="sp-site-sub" htmlFor="site-panel-watts">Watts / panel</label>
          <input
            id="site-panel-watts"
            type="number"
            min="50"
            max="1500"
            value={meta.panelWatts ?? ''}
            onChange={(e) => handlePanelChange(meta.panelCount ?? '', e.target.value)}
            placeholder="e.g. 610"
            className="sp-site-input"
          />
        </div>
        <div>
          <label className="sp-site-sub" htmlFor="site-dc-kwp">Total kWp DC</label>
          <input
            id="site-dc-kwp"
            type="number"
            step="0.01"
            min="0"
            value={dcCapacityKwp ?? ''}
            onChange={(e) => onChangeDc?.(e.target.value)}
            placeholder="Auto"
            className="sp-site-input font-mono"
          />
        </div>
      </div>

      {/* 3. Facing Direction & Slope Preset */}
      <div className="sp-site-block">
        <div className="sp-site-row-head">
          <span className="sp-site-label">
            <Compass size={13} aria-hidden="true" /> Rainwater flow / facing direction (optional)
          </span>
          {previewSummary && <span className="sp-site-badge">{previewSummary}</span>}
        </div>
        <p className="sp-site-hint">
          Stand facing the way rainwater drains off the glass (high edge → low edge), or choose Not sure.
        </p>

        <div className="sp-pill-picker" role="group" aria-label="Panel compass facing">
          {CARDINALS.map((c) => {
            const active = (meta.facingCardinal || '') === c.id;
            return (
              <button
                type="button"
                key={c.id || 'none'}
                aria-pressed={active}
                onClick={() => updateField({ facingCardinal: c.id, facingDeg: c.deg })}
              >
                {c.label}
              </button>
            );
          })}
          <label className="sp-deg-input" aria-label="Exact compass degrees">
            <input
              type="number"
              min="0"
              max="359"
              step="1"
              value={meta.facingDeg ?? ''}
              onChange={(e) => {
                const raw = e.target.value;
                if (raw === '') {
                  updateField({ facingDeg: null, facingCardinal: '' });
                } else {
                  const d = ((Number(raw) % 360) + 360) % 360;
                  updateField({ facingDeg: Math.round(d), facingCardinal: cardinalFromDeg(d) });
                }
              }}
              placeholder="°"
            />
            <span>°</span>
          </label>
        </div>

        <div className="sp-pill-picker" role="group" aria-label="Roof slope preset">
          <span className="sp-site-sub inline-flex items-center mr-1">
            <Sun size={12} className="mr-1" aria-hidden="true" /> Slope:
          </span>
          {SLOPES.map((s) => {
            const active = (meta.slopePreset || '') === s.id;
            return (
              <button
                type="button"
                key={s.id || 'unsure-slope'}
                aria-pressed={active}
                onClick={() => updateField({ slopePreset: s.id, tiltDeg: s.tilt })}
              >
                {s.label}
              </button>
            );
          })}
        </div>

        <TiltHelper meta={meta} onUse={(tiltDeg) => updateField({ tiltDeg, slopePreset: presetForTilt(tiltDeg) || 'low' })} />
      </div>

      {/* 3b. Bifacial: how the rear side is fed */}
      <div className="sp-site-block">
        <div className="sp-site-row-head">
          <span className="sp-site-label">Bifacial rear side (optional)</span>
        </div>
        <p className="sp-site-hint">
          Bifacial panels also collect light bounced up from the roof. Only one gain has been measured so far: panels on a raised frame over a white roof make about 8% more than the same panels over an ordinary roof (one white roof against two frame roofs about 1 km away).
          Nothing is assumed for any other roof, so choosing a different mounting or surface changes nothing in the model. Set both if yours is a frame over white. This only holds for bifacial (two-sided) panels: with ordinary single-sided panels, leave the roof surface unset.
        </p>
        <div className="sp-pill-picker" role="group" aria-label="How the panels are mounted">
          <span className="sp-site-sub inline-flex items-center mr-1">Mounting:</span>
          {[['frame', 'Raised on a frame'], ['flush', 'Flush on the roof'], ['', 'Not sure']].map(([id, label]) => (
            <button type="button" key={id || 'unsure-mount'} aria-pressed={(meta.mounting || '') === id} onClick={() => updateField({ mounting: id })}>{label}</button>
          ))}
        </div>
        <div className="sp-pill-picker" role="group" aria-label="Roof surface under the panels">
          <span className="sp-site-sub inline-flex items-center mr-1">Roof surface:</span>
          {[['white', 'White / light'], ['grey', 'Grey concrete'], ['dark', 'Dark'], ['', 'Not sure']].map(([id, label]) => (
            <button type="button" key={id || 'unsure-roof'} aria-pressed={(meta.roofSurface || '') === id} onClick={() => updateField({ roofSurface: id })}>{label}</button>
          ))}
        </div>
      </div>

      {/* 4. PV Input Mapping + Note */}
      <div className="sp-site-grid-2">
        <div>
          <span className="sp-site-sub block mb-1">
            Inverter PV input {detectedStrings.length ? `(live: ${detectedStrings.join(', ')})` : ''}
          </span>
          <div className="sp-pill-picker">
            {['PV1', 'PV2'].map((pv) => (
              <button
                type="button"
                key={pv}
                aria-pressed={inputs.includes(pv)}
                onClick={() => toggleInput(pv)}
              >
                {pv}
              </button>
            ))}
          </div>
        </div>
        <div>
          <label className="sp-site-sub" htmlFor="site-note">Site / shade note (optional)</label>
          <input
            id="site-note"
            type="text"
            value={meta.note ?? ''}
            onChange={(e) => updateField({ note: e.target.value })}
            placeholder="e.g. Afternoon shade from tank"
            className="sp-site-input"
          />
        </div>
      </div>
    </div>
  );
}

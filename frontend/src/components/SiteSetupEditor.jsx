import { useState } from 'react';
import { Compass, MapPin, Sun } from 'lucide-react';
import LocationPinMap from './LocationPinMap';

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

export default function SiteSetupEditor({
  siteMeta,
  dcCapacityKwp,
  detectedStrings = [],
  onChangeMeta,
  onChangeDc,
  defaultMapOpen = false,
}) {
  const [showMap, setShowMap] = useState(defaultMapOpen);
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
      {/* 1. Location Map Pin */}
      <div className="sp-site-block">
        <div className="sp-site-row-head">
          <span className="sp-site-label">
            <MapPin size={13} aria-hidden="true" /> Sky &amp; rooftop location
          </span>
          <button
            type="button"
            onClick={() => setShowMap((v) => !v)}
            className="sp-link-btn"
          >
            {showMap ? 'Hide map' : hasPin ? 'Change map pin' : 'Open map pin'}
          </button>
        </div>
        {!showMap && (
          <p className="sp-site-hint">
            {hasPin
              ? `${meta.locationLabel || 'Pinned'} (${Number(meta.latitude).toFixed(4)}, ${Number(meta.longitude).toFixed(4)})`
              : 'Optional — uses Open-Meteo regional weather when pinned or falls back to FoxESS station city.'}
          </p>
        )}
        {showMap && (
          <LocationPinMap
            latitude={meta.latitude}
            longitude={meta.longitude}
            locationLabel={meta.locationLabel}
            onChange={({ latitude, longitude, locationLabel }) =>
              updateField({ latitude, longitude, locationLabel })
            }
          />
        )}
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

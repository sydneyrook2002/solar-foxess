import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import { MapPin, Search, X } from 'lucide-react';
import { resolveLocation } from '../api';

const DEFAULT_CENTER = [11.672828, 78.052574];

const PIN_ICON = L.divIcon({
  className: 'sp-map-pin-wrapper',
  html: '<span class="sp-map-pin-dot"></span><span class="sp-map-pin-pulse"></span>',
  iconSize: [24, 24],
  iconAnchor: [12, 12],
});

export default function LocationPinMap({ latitude, longitude, locationLabel, onChange }) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const markerRef = useRef(null);
  const onChangeRef = useRef(onChange);
  const labelRef = useRef(locationLabel);

  const [query, setQuery] = useState('');
  const [resolving, setResolving] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');

  useEffect(() => {
    onChangeRef.current = onChange;
    labelRef.current = locationLabel;
  }, [onChange, locationLabel]);

  const hasPin = Number.isFinite(Number(latitude)) && Number.isFinite(Number(longitude));

  useEffect(() => {
    const el = containerRef.current;
    if (!el || mapRef.current) return undefined;

    const initLat = hasPin ? Number(latitude) : DEFAULT_CENTER[0];
    const initLon = hasPin ? Number(longitude) : DEFAULT_CENTER[1];
    const map = L.map(el, {
      center: [initLat, initLon],
      zoom: hasPin ? 14 : 11,
      zoomControl: true,
      attributionControl: true,
    });

    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap',
    }).addTo(map);

    map.on('click', (e) => {
      const lat = Number(e.latlng.lat.toFixed(6));
      const lon = Number(e.latlng.lng.toFixed(6));
      onChangeRef.current({
        latitude: lat,
        longitude: lon,
        locationLabel: `Pinned (${lat.toFixed(4)}, ${lon.toFixed(4)})`,
      });
    });

    mapRef.current = map;
    const timer = window.setTimeout(() => map.invalidateSize(), 120);
    let ro = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => map.invalidateSize());
      ro.observe(el);
    }

    return () => {
      window.clearTimeout(timer);
      if (ro) ro.disconnect();
      map.remove();
      mapRef.current = null;
      markerRef.current = null;
    };
    // Init Leaflet instance once per mount; coordinate changes sync below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    if (hasPin) {
      const lat = Number(latitude);
      const lon = Number(longitude);
      if (!markerRef.current) {
        const marker = L.marker([lat, lon], { icon: PIN_ICON, draggable: true }).addTo(map);
        marker.on('dragend', () => {
          const pos = marker.getLatLng();
          const rLat = Number(pos.lat.toFixed(6));
          const rLon = Number(pos.lng.toFixed(6));
          onChangeRef.current({
            latitude: rLat,
            longitude: rLon,
            locationLabel: `Pinned (${rLat.toFixed(4)}, ${rLon.toFixed(4)})`,
          });
        });
        markerRef.current = marker;
      } else {
        markerRef.current.setLatLng([lat, lon]);
      }
      map.setView([lat, lon], Math.max(map.getZoom(), 14), { animate: true });
    } else if (markerRef.current) {
      map.removeLayer(markerRef.current);
      markerRef.current = null;
    }
  }, [hasPin, latitude, longitude]);

  const handleResolve = async (e) => {
    e?.preventDefault?.();
    const trimmed = query.trim();
    if (!trimmed) return;
    setResolving(true);
    setErrorMsg('');
    try {
      const res = await resolveLocation(trimmed);
      onChange({
        latitude: res.latitude,
        longitude: res.longitude,
        locationLabel: res.label,
      });
      setQuery('');
    } catch (err) {
      setErrorMsg(err.message || 'Could not locate that link or town.');
    } finally {
      setResolving(false);
    }
  };

  return (
    <div className="sp-map-box">
      <div className="sp-map-search-row">
        <input
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              handleResolve();
            }
          }}
          placeholder="Paste Google Maps link, coordinates, or town name"
          aria-label="Search town or paste Google Maps link"
          className="sp-map-input"
        />
        <button
          type="button"
          onClick={handleResolve}
          disabled={resolving || !query.trim()}
          className="solar-button"
        >
          <Search size={13} aria-hidden="true" />
          {resolving ? 'Finding…' : 'Pin'}
        </button>
        {hasPin && (
          <button
            type="button"
            onClick={() => onChange({ latitude: null, longitude: null, locationLabel: '' })}
            className="solar-button"
            title="Clear location pin"
          >
            <X size={13} aria-hidden="true" />
            Clear
          </button>
        )}
      </div>

      {errorMsg && <p className="sp-map-error">{errorMsg}</p>}

      <div ref={containerRef} className="sp-map-canvas" aria-label="Interactive rooftop location map" />

      <div className="sp-map-meta">
        <span>
          <MapPin size={12} aria-hidden="true" />
          {hasPin ? (
            <>
              {' '}<strong>{locationLabel || 'Pinned site'}</strong> ({Number(latitude).toFixed(4)}, {Number(longitude).toFixed(4)})
            </>
          ) : (
            ' Tap anywhere on the map or paste a Google Maps link to set the sky location'
          )}
        </span>
      </div>
    </div>
  );
}

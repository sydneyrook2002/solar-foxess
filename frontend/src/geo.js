// Plants are not in one area, so "same sky" comparisons are only fair for plants that are really close together.
export const NEARBY_KM = 5;

const pin = (a) => {
  const m = a?.siteMeta || a || {};
  const lat = Number(m.latitude); const lon = Number(m.longitude);
  return Number.isFinite(lat) && Number.isFinite(lon) && (lat || lon) ? { lat, lon } : null;
};

export function distanceKm(a, b) {
  const p = pin(a); const q = pin(b);
  if (!p || !q) return null;
  const rad = Math.PI / 180;
  const dLat = (q.lat - p.lat) * rad; const dLon = (q.lon - p.lon) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(p.lat * rad) * Math.cos(q.lat * rad) * Math.sin(dLon / 2) ** 2;
  return 6371 * 2 * Math.asin(Math.sqrt(h));
}

// Unknown location counts as "not nearby": better to skip a same-sky test than to run it on the wrong place.
export const isNearby = (a, b, km = NEARBY_KM) => {
  const d = distanceKm(a, b);
  return d != null && d <= km;
};

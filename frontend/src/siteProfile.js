// Everything we can know about a plant from its metadata alone (location, panels, direction, tilt, inverter),
// before looking at a single reading. Insights are gated on this: no metadata, no model-based advice.
const RAD = Math.PI / 180;
const IST = 19_800_000;

function declination(doy) { return 23.44 * Math.sin(RAD * (360 / 365) * (doy - 81)); }
function dayOfYear(ts) { const d = new Date(ts + IST); return Math.floor((Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) - Date.UTC(d.getUTCFullYear(), 0, 0)) / 86_400_000); }
// equation of time in minutes
function eot(doy) { const b = RAD * (360 / 365) * (doy - 81); return 9.87 * Math.sin(2 * b) - 7.53 * Math.cos(b) - 1.5 * Math.sin(b); }

// Sun position for a timestamp: elevation and azimuth (degrees, azimuth clockwise from north).
export function sunAt(ts, lat, lon) {
  const doy = dayOfYear(ts);
  const dec = declination(doy) * RAD;
  const d = new Date(ts); // UTC clock
  const utcMin = d.getUTCHours() * 60 + d.getUTCMinutes() + d.getUTCSeconds() / 60;
  const solarMin = utcMin + lon * 4 + eot(doy);
  const ha = (solarMin / 4 - 180) * RAD;
  const la = lat * RAD;
  const sinEl = Math.sin(la) * Math.sin(dec) + Math.cos(la) * Math.cos(dec) * Math.cos(ha);
  const el = Math.asin(sinEl);
  const az = Math.atan2(Math.sin(ha), Math.cos(ha) * Math.sin(la) - Math.tan(dec) * Math.cos(la)) / RAD + 180;
  return { el: el / RAD, az: (az + 360) % 360 };
}

// Sunrise, sunset, solar noon (timestamps) for a local IST date string 'YYYY-MM-DD'.
export function sunTimes(dateStr, lat, lon) {
  const begin = Date.parse(`${dateStr}T00:00:00+05:30`);
  const doy = dayOfYear(begin + 12 * 3_600_000);
  const dec = declination(doy) * RAD;
  const cosH = (Math.sin(-0.833 * RAD) - Math.sin(lat * RAD) * Math.sin(dec)) / (Math.cos(lat * RAD) * Math.cos(dec));
  if (cosH > 1 || cosH < -1) return null;
  const H = Math.acos(cosH) / RAD; // degrees
  const noonUtcMin = 720 - lon * 4 - eot(doy);
  const utcMidnight = Math.floor((begin + 12 * 3_600_000) / 86_400_000) * 86_400_000;
  const noonTs = utcMidnight + noonUtcMin * 60_000;
  return { sunrise: noonTs - H * 4 * 60_000, sunset: noonTs + H * 4 * 60_000, noon: noonTs, dayLengthH: (2 * H) / 15 };
}

const CARD = { N: 0, NNE: 22.5, NE: 45, ENE: 67.5, E: 90, ESE: 112.5, SE: 135, SSE: 157.5, S: 180, SSW: 202.5, SW: 225, WSW: 247.5, W: 270, WNW: 292.5, NW: 315, NNW: 337.5 };

// Plane-of-array clear-sky factor averaged over a day, relative to an ideal plane. Direct beam + 15% isotropic diffuse.
function dayFactor(dateStr, lat, lon, tilt, azim) {
  const begin = Date.parse(`${dateStr}T00:00:00+05:30`);
  let e = 0; let curve = [];
  for (let m = 0; m < 24 * 60; m += 10) {
    const ts = begin + m * 60_000;
    const { el, az } = sunAt(ts, lat, lon);
    if (el <= 2) { curve.push({ ts, v: 0 }); continue; }
    const z = (90 - el) * RAD; const t = tilt * RAD;
    const cosI = Math.max(0, Math.cos(z) * Math.cos(t) + Math.sin(z) * Math.sin(t) * Math.cos((az - azim) * RAD));
    const beam = Math.sin(el * RAD) ** 0.7 > 0 ? Math.exp(-0.18 / Math.max(Math.sin(el * RAD), 0.1)) : 0; // simple air-mass attenuation
    const v = beam * cosI + 0.15 * Math.sin(el * RAD) * (1 + Math.cos(t)) / 2;
    e += v; curve.push({ ts, v });
  }
  return { sum: e, curve };
}

export function siteProfile(account, device) {
  const meta = account?.siteMeta || {};
  const plant = account?.plant || {};
  const lat = Number(meta.latitude); const lon = Number(meta.longitude);
  const hasLoc = Number.isFinite(lat) && Number.isFinite(lon) && (lat !== 0 || lon !== 0);
  const kwp = Number(account?.dcCapacityKwp) || null;
  const acKw = Number(device?.detail?.capacity) || Number(account?.totals?.inverterCapacityKw) || null;
  const panels = Number(meta.panelCount) || null;
  const watts = Number(meta.panelWatts) || null;
  const facing = Number(meta.facingDeg);
  const hasAim = Number.isFinite(facing) && Number.isFinite(Number(meta.tiltDeg));
  const tilt = Number(meta.tiltDeg);
  const mapped = (meta.mappedInputs || []).length || 1;
  const country = plant.country || null;
  const gridNominal = ['US', 'CA', 'MX'].includes(country) ? 240 : ['JP'].includes(country) ? 100 : 230;
  const gaps = [];
  if (!hasLoc) gaps.push({ k: 'location', label: 'location', why: 'the sunlight model, sunrise and sunset' });
  if (!panels || !watts) gaps.push({ k: 'panels', label: 'panel count and wattage', why: 'exact yield per kWp and string checks' });
  if (!hasAim) gaps.push({ k: 'aim', label: 'panel direction and tilt', why: 'expected output, peak time and performance ratio' });
  const p = {
    lat: hasLoc ? lat : null, lon: hasLoc ? lon : null, place: meta.locationLabel || [plant.city, plant.country].filter(Boolean).join(', ') || null,
    kwp, acKw, panels, watts, dcAcRatio: kwp && acKw ? kwp / acKw : null,
    panelsPerString: panels ? Math.round((panels / mapped) * 10) / 10 : null, strings: mapped,
    facingDeg: hasAim ? facing : null, facingLabel: meta.facingCardinal || null, tiltDeg: hasAim ? tilt : null,
    gridNominal, gridWarn: Math.round(gridNominal * 1.065), gridMax: Math.round(gridNominal * 1.1),
    complete: gaps.length === 0, gaps,
    installed: plant.createDate ? plant.createDate.slice(0, 10) : null,
  };
  p.sun = (dateStr) => (hasLoc ? sunTimes(dateStr, lat, lon) : null);
  // How good is this orientation compared with the best fixed plane here (south in the north, tilt about latitude)?
  p.orientation = (dateStr) => {
    if (!hasLoc || !hasAim) return null;
    const bestAz = lat >= 0 ? 180 : 0; const bestTilt = Math.min(Math.abs(lat), 35);
    const mine = dayFactor(dateStr, lat, lon, tilt, facing); const best = dayFactor(dateStr, lat, lon, bestTilt, bestAz);
    if (!best.sum) return null;
    const centroid = (c) => { const s = c.reduce((a, x) => a + x.v, 0); return s ? c.reduce((a, x) => a + x.ts * x.v, 0) / s : null; };
    return { relativePct: (mine.sum / best.sum) * 100, centroidTs: centroid(mine.curve), idealCentroidTs: centroid(best.curve), curve: mine.curve };
  };
  p.annualOrientationPct = (() => {
    if (!hasLoc || !hasAim) return null;
    const y = new Date(Date.now() + IST).getUTCFullYear();
    const v = [`${y}-03-21`, `${y}-06-21`, `${y}-09-21`, `${y}-12-21`].map((d) => p.orientation(d)?.relativePct).filter(Boolean);
    return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
  })();
  return p;
}

// Energy-weighted time of the plant's output for a day.
export function outputCentroid(rows, begin, end) {
  const pts = rows.filter((r) => r.timestamp >= begin && r.timestamp < end && r.generationPower > 0.05);
  const s = pts.reduce((a, r) => a + r.generationPower, 0);
  return s > 0 && pts.length > 12 ? pts.reduce((a, r) => a + r.timestamp * r.generationPower, 0) / s : null;
}

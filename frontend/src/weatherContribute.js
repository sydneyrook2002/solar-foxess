// When the server's own address is refused by Open-Meteo, this browser (its own connection) asks instead and hands the
// answer to the server, which keeps it for every plant and page.
const FIELDS = 'shortwave_radiation,direct_radiation,diffuse_radiation,cloud_cover,temperature_2m';
const attempted = new Map();

const az = (compass) => { let om = ((Number(compass) - 180) % 360 + 360) % 360; if (om > 180) om -= 360; return Math.round(om * 10) / 10; };

function normalise(raw, tilted) {
  const h = raw?.hourly || {};
  const hours = (h.time || []).map((t, i) => ({
    isoHour: String(t).replace('T', ' '), ghiWm2: h.shortwave_radiation?.[i] ?? null,
    gtiWm2: tilted ? (h.global_tilted_irradiance?.[i] ?? null) : null,
    directWm2: h.direct_radiation?.[i] ?? null, diffuseWm2: h.diffuse_radiation?.[i] ?? null,
    cloudPct: h.cloud_cover?.[i] ?? null, tempC: h.temperature_2m?.[i] ?? null,
  }));
  const m = raw?.minutely_15 || {};
  const minutely15 = (m.time || []).map((t, i) => ({
    isoTime: String(t).replace('T', ' '), ghiWm2: m.shortwave_radiation?.[i] ?? null, gtiWm2: tilted ? (m.global_tilted_irradiance?.[i] ?? null) : null,
  }));
  return { hours, minutely15 };
}

async function askSatellite(lat, lon, tilted, tilt, facing, startDate, endDate) {
  const params = { latitude: String(lat), longitude: String(lon), hourly: tilted ? 'global_tilted_irradiance,shortwave_radiation' : 'shortwave_radiation',
    start_date: startDate, end_date: endDate, timezone: 'Asia/Kolkata', models: 'satellite_radiation_seamless' };
  if (tilted) { params.tilt = String(tilt); params.azimuth = String(az(facing)); }
  try {
    const res = await fetch(`https://satellite-api.open-meteo.com/v1/archive?${new URLSearchParams(params)}`);
    if (!res.ok) return null;
    const h = (await res.json())?.hourly || {};
    const map = new Map();
    (h.time || []).forEach((t, i) => {
      const ghi = h.shortwave_radiation?.[i] ?? null; const gti = h.global_tilted_irradiance?.[i] ?? null;
      if (ghi != null || gti != null) map.set(String(t).replace('T', ' '), { ghi, gti });
    });
    return map.size ? map : null;
  } catch { return null; }
}

async function askOpenMeteo(site, startDate, endDate) {
  const lat = Number(site.latitude); const lon = Number(site.longitude);
  const tilt = Number(site.tiltDeg); const facing = Number(site.facingDeg);
  const canTilt = Number.isFinite(tilt) && Number.isFinite(facing) && tilt >= 0;
  const tries = canTilt ? [true, false] : [false];
  for (const tilted of tries) {
    const params = { latitude: String(lat), longitude: String(lon), hourly: tilted ? `${FIELDS},global_tilted_irradiance` : FIELDS,
      minutely_15: tilted ? 'shortwave_radiation,global_tilted_irradiance' : 'shortwave_radiation', start_date: startDate, end_date: endDate, timezone: 'Asia/Kolkata' };
    if (tilted) { params.tilt = String(tilt); params.azimuth = String(az(facing)); }
    try {
      const res = await fetch(`https://api.open-meteo.com/v1/forecast?${new URLSearchParams(params)}`);
      if (!res.ok) continue;
      const raw = await res.json();
      if (raw?.hourly?.time?.length) {
        const out = { ...normalise(raw, tilted), tilted, satellite: false };
        // Same rule as the server: the satellite's measured hours replace the forecast model's, and then the forecast 15-minute series is dropped.
        const sat = await askSatellite(lat, lon, tilted, tilt, facing, startDate, endDate);
        if (sat) {
          let merged = 0;
          out.hours = out.hours.map((row) => {
            const hit = sat.get(row.isoHour);
            if (!hit) return row;
            merged += 1;
            return { ...row, ghiWm2: hit.ghi ?? row.ghiWm2, gtiWm2: tilted ? (hit.gti ?? row.gtiWm2) : null };
          });
          if (merged) { out.satellite = true; out.minutely15 = []; }
        }
        return out;
      }
    } catch { /* try the next form */ }
  }
  return null;
}

/** Sends one copy per distinct pinned place; returns true if the server kept something. Tries each window at most once per 20 minutes. */
export async function contributeWeather(sites, startDate, endDate, post) {
  const today = new Date(Date.now() + 19_800_000).toISOString().slice(0, 10);
  const end = endDate > today ? today : endDate;
  if (!(startDate <= end)) return false;
  if ((Date.parse(today) - Date.parse(startDate)) / 86_400_000 > 60) return false; // older days come from the archive, not this route
  let kept = false;
  const seen = new Set();
  for (const site of sites) {
    const id = `${Number(site.latitude).toFixed(4)},${Number(site.longitude).toFixed(4)}:${site.tiltDeg}:${site.facingDeg}:${startDate}:${end}`;
    if (seen.has(id)) continue;
    seen.add(id);
    if (Date.now() - (attempted.get(id) || 0) < 20 * 60_000) continue;
    attempted.set(id, Date.now());
    const got = await askOpenMeteo(site, startDate, end);
    if (!got) continue;
    try {
      const out = await post({ latitude: Number(site.latitude), longitude: Number(site.longitude), tiltDeg: Number.isFinite(Number(site.tiltDeg)) ? Number(site.tiltDeg) : null,
        facingDeg: Number.isFinite(Number(site.facingDeg)) ? Number(site.facingDeg) : null, ...got });
      if (out?.daysKept) kept = true;
    } catch { /* the server refused; nothing more to do */ }
  }
  return kept;
}

let asked = 0;

/** Whatever sunlight the server could not get for any plant is fetched here and handed over, so no plant has to be opened for it.
    Screens that read it are told to ask again. */
export async function fillSunlight(missing, post) {
  if (Date.now() - asked < 20 * 60_000) return false;
  asked = Date.now();
  const { sites = [] } = (await missing()) || {};
  let kept = false;
  for (const site of sites) {
    if (await contributeWeather([site], site.start, site.end, post)) kept = true;
  }
  if (kept) window.dispatchEvent(new Event('sunlight'));
  return kept;
}

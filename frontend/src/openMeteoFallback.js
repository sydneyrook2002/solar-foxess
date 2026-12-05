const EXPECTED_PR_FACTOR = 0.78;
const _clientWxCache = new Map();

function toOpenMeteoAzimuth(compassDeg) {
  let om = ((Number(compassDeg) - 180) % 360 + 360) % 360;
  if (om > 180) om -= 360;
  return Math.round(om * 10) / 10;
}

function pearsonR(xs, ys) {
  if (xs.length < 3 || xs.length !== ys.length) return null;
  const n = xs.length;
  const mx = xs.reduce((a, b) => a + b, 0) / n;
  const my = ys.reduce((a, b) => a + b, 0) / n;
  let num = 0;
  let dx = 0;
  let dy = 0;
  for (let i = 0; i < n; i += 1) {
    const a = xs[i] - mx;
    const b = ys[i] - my;
    num += a * b;
    dx += a * a;
    dy += b * b;
  }
  return dx > 0 && dy > 0 ? Math.round((num / Math.sqrt(dx * dy)) * 10000) / 10000 : null;
}

export async function resolveWeatherWithFallback(serverWeather) {
  // A server copy marked stale (the server's Open-Meteo allowance is spent) is also worth replacing: this browser asks from
  // its own connection. If that fails too, the stale copy stays and the page says so.
  if (!serverWeather || (serverWeather.available && !serverWeather.stale)) return serverWeather;

  const profile = serverWeather.siteProfile || {};
  let lat = profile.latitude ?? serverWeather.fallbackLat;
  let lon = profile.longitude ?? serverWeather.fallbackLon;
  let locLabel = profile.locationLabel || serverWeather.fallbackLocationLabel || 'Pinned site';

  const startDate = serverWeather.startDate;
  const endDate = serverWeather.endDate;
  if (!startDate || !endDate) return serverWeather;

  if ((lat == null || lon == null) && locLabel) {
    try {
      const geoUrl = `https://geocoding-api.open-meteo.com/v1/search?name=${encodeURIComponent(locLabel)}&count=3&language=en&format=json`;
      const geoRes = await fetch(geoUrl);
      if (geoRes.ok) {
        const geoJson = await geoRes.json();
        const top = geoJson?.results?.[0];
        if (top) {
          lat = top.latitude;
          lon = top.longitude;
          locLabel = [top.name, top.admin1].filter(Boolean).join(', ') || locLabel;
        }
      }
    } catch {
      // ignore geocode failure
    }
  }

  if (lat == null || lon == null) return serverWeather;

  const tiltDeg = profile.tiltDeg;
  const facingDeg = profile.facingDeg;
  const useTilted = tiltDeg != null && facingDeg != null && Number(tiltDeg) >= 0;
  const cacheKey = `${Number(lat).toFixed(4)},${Number(lon).toFixed(4)}:${useTilted ? tiltDeg : 'flat'}:${facingDeg ?? ''}:${startDate}:${endDate}`;
  const hit = _clientWxCache.get(cacheKey);

  let raw = hit && Date.now() - hit.at < 15 * 60_000 ? hit.raw : null;
  let actuallyTilted = hit?.tilted ?? useTilted;

  if (!raw) {
    const todayIso = new Date(Date.now() + 19_800_000).toISOString().slice(0, 10);
    const daysAgo = (Date.parse(todayIso) - Date.parse(startDate)) / 86_400_000;
    const isRecent = daysAgo <= 60;
    const base = isRecent ? 'https://api.open-meteo.com/v1/forecast' : 'https://archive-api.open-meteo.com/v1/archive';
    const fields = 'shortwave_radiation,direct_radiation,diffuse_radiation,cloud_cover,temperature_2m';

    const attempts = useTilted
      ? [
          {
            tilted: true,
            params: {
              latitude: String(lat),
              longitude: String(lon),
              hourly: `${fields},global_tilted_irradiance`,
              ...(isRecent ? { minutely_15: 'shortwave_radiation,global_tilted_irradiance' } : {}),
              tilt: String(tiltDeg),
              azimuth: String(toOpenMeteoAzimuth(facingDeg)),
              start_date: startDate,
              end_date: endDate,
              timezone: 'Asia/Kolkata',
            },
          },
          {
            tilted: false,
            params: {
              latitude: String(lat),
              longitude: String(lon),
              hourly: fields,
              ...(isRecent ? { minutely_15: 'shortwave_radiation' } : {}),
              start_date: startDate,
              end_date: endDate,
              timezone: 'Asia/Kolkata',
            },
          },
        ]
      : [
          {
            tilted: false,
            params: {
              latitude: String(lat),
              longitude: String(lon),
              hourly: fields,
              ...(isRecent ? { minutely_15: 'shortwave_radiation' } : {}),
              start_date: startDate,
              end_date: endDate,
              timezone: 'Asia/Kolkata',
            },
          },
        ];

    for (const attempt of attempts) {
      try {
        const res = await fetch(`${base}?${new URLSearchParams(attempt.params)}`);
        if (!res.ok) continue;
        const json = await res.json();
        if (json?.hourly?.time?.length) {
          raw = json;
          actuallyTilted = attempt.tilted && json.hourly.global_tilted_irradiance?.some(Number.isFinite) === true;
          _clientWxCache.set(cacheKey, { at: Date.now(), raw, tilted: actuallyTilted });
          break;
        }
      } catch {
        // try next fallback
      }
    }
  }

  if (!raw?.hourly?.time?.length) return serverWeather;

  const h = raw.hourly;
  const effCap = Number(serverWeather.dcCapacityKwp || profile.specCapacityKwp || 0) || null;
  const actualAcKwh = serverWeather.actualAcKwh;
  const hourlyActualKw = serverWeather.hourlyActualKw || {};
  const endHourIso = serverWeather.endHourIso;

  const wxHours = [];
  for (let i = 0; i < h.time.length; i += 1) {
    const tStr = h.time[i];
    if (!tStr || tStr.length < 16) continue;
    const hr = Number(tStr.slice(11, 13));
    if (hr < 6 || hr > 18) continue;
    const ghi = h.shortwave_radiation?.[i] ?? null;
    const gti = actuallyTilted ? (h.global_tilted_irradiance?.[i] ?? null) : null;
    const input = actuallyTilted ? gti : ghi;
    const irrad = Number.isFinite(input) ? Math.max(0, input) : null;
    wxHours.push({
      isoHour: tStr.replace('T', ' '),
      date: tStr.slice(0, 10),
      hour: hr,
      ghiWm2: ghi != null ? Math.round(ghi) : null,
      gtiWm2: gti != null ? Math.round(gti) : null,
      irradianceWm2: irrad != null ? Math.round(irrad) : null,
      expectedKw: effCap && irrad != null ? Math.round(effCap * (irrad / 1000) * EXPECTED_PR_FACTOR * 1000) / 1000 : null,
      cloudPct: h.cloud_cover?.[i] != null ? Math.round(h.cloud_cover[i]) : null,
      tempC: h.temperature_2m?.[i] != null ? Math.round(h.temperature_2m[i] * 10) / 10 : null,
    });
  }
  if (!wxHours.length) return serverWeather;

  const soFar = endHourIso ? wxHours.filter((x) => x.isoHour <= endHourIso) : wxHours;
  const active = soFar.filter((hour) => hour.irradianceWm2 != null);

  const soFarIrrad = Math.round((active.reduce((s, x) => s + x.irradianceWm2, 0) / 1000) * 100) / 100;
  const fullDayIrrad = Math.round((wxHours.reduce((s, x) => s + x.irradianceWm2, 0) / 1000) * 100) / 100;
  const horizIrrad = Math.round((active.reduce((s, x) => s + Math.max(0, x.ghiWm2 || 0), 0) / 1000) * 100) / 100;

  const expectedFull = effCap && fullDayIrrad > 0 ? Math.round(effCap * fullDayIrrad * EXPECTED_PR_FACTOR * 100) / 100 : null;

  const expectedSoFar = effCap && soFarIrrad > 0 ? Math.round(effCap * soFarIrrad * EXPECTED_PR_FACTOR * 100) / 100 : null;

  const xs = [];
  const ys = [];
  for (const item of active) {
    const kw = hourlyActualKw[item.isoHour];
    if (kw != null && item.irradianceWm2 >= 20) {
      xs.push(item.irradianceWm2);
      ys.push(kw);
    }
  }

  const clouds = active.map((x) => x.cloudPct).filter((v) => v != null);
  const temps = active.map((x) => x.tempC).filter((v) => v != null);

  const m15 = raw.minutely_15 || {};
  const expectedSeries = [];
  if (Array.isArray(m15.time) && m15.time.length) {
    for (let i = 0; i < m15.time.length; i += 1) {
      const tStr = m15.time[i];
      if (!tStr || tStr.length < 16) continue;
      const hr = Number(tStr.slice(11, 13));
      if (hr < 5 || hr > 19) continue;
      const ghi = m15.shortwave_radiation?.[i] ?? null;
      const gti = actuallyTilted ? (m15.global_tilted_irradiance?.[i] ?? null) : null;
      const input = actuallyTilted ? gti : ghi;
      const irrad = Number.isFinite(input) ? Math.max(0, input) : null;
      expectedSeries.push({
        isoTime: tStr.replace('T', ' '),
        irradianceWm2: irrad != null ? Math.round(irrad) : null,
        expectedKw: effCap && irrad != null ? Math.round(effCap * (irrad / 1000) * EXPECTED_PR_FACTOR * 1000) / 1000 : null,
        resolution: '15m',
      });
    }
  }
  if (!expectedSeries.length) {
    for (const item of wxHours) {
      expectedSeries.push({
        isoTime: item.isoHour,
        irradianceWm2: item.irradianceWm2,
        expectedKw: item.expectedKw,
        resolution: '1h',
      });
    }
  }

  return {
    available: true,
    source: 'Open-Meteo (browser)',
    location: { name: locLabel, latitude: lat, longitude: lon },
    locationLabel: locLabel,
    tiltedPlane: actuallyTilted,
    tiltDeg: actuallyTilted ? tiltDeg : null,
    compassFacingDeg: actuallyTilted ? facingDeg : null,
    siteProfile: profile,
    dcCapacityKwp: effCap,
    expectedPrFactor: EXPECTED_PR_FACTOR,
    calibration: { status: 'browser-fallback' },
    daytimeIrradiationKwhM2: soFarIrrad,
    fullDayIrradiationKwhM2: fullDayIrrad,
    horizontalIrradiationKwhM2: horizIrrad,
    peakWm2: active.length ? Math.max(...active.map((x) => x.irradianceWm2)) : null,
    meanCloudPct: clouds.length ? Math.round(clouds.reduce((a, b) => a + b, 0) / clouds.length) : null,
    meanTempC: temps.length ? Math.round((temps.reduce((a, b) => a + b, 0) / temps.length) * 10) / 10 : null,
    actualAcKwh,
    expectedAcKwh: expectedSoFar,
    expectedFullDayAcKwh: expectedFull,
    actualVsExpectedPct: expectedSoFar && actualAcKwh != null ? Math.round((actualAcKwh / expectedSoFar) * 1000) / 10 : null,
    performanceRatioPct: effCap && soFarIrrad > 0 && actualAcKwh != null ? Math.round((actualAcKwh / (effCap * soFarIrrad)) * 1000) / 10 : null,
    solarCorrelationR: pearsonR(xs, ys),
    hourly: wxHours,
    expectedSeries,
  };
}

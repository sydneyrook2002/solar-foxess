// Groups every finding (electrical diagnosis + insights) into root-cause areas so the plant page can answer
// "what is wrong, where, and what was ruled out" instead of listing unrelated cards.
export const AREAS = ['Output', 'Grid', 'Shade', 'Panels', 'Inverter', 'Dust', 'Setup'];

const INSIGHT_AREA = {
  sky: 'Output', yesterday: 'Output', fleet: 'Output', fleetlow: 'Output', sunlightdata: 'Setup', roofdir: 'Shade',
  curtail: 'Grid', volt: 'Grid',
  tod: 'Shade',
  clip: 'Inverter', conv: 'Inverter', temp: 'Inverter', fault: 'Inverter',
  panels: 'Dust', dustserver: 'Dust', wash: 'Dust', ownwash: 'Dust', peer: 'Dust',
  meta: 'Setup', cap: 'Setup', cap2: 'Setup', site: 'Setup',
};
const DIAG_AREA = { Panels: 'Panels', Inverter: 'Inverter', Grid: 'Grid', Shading: 'Shade' };

export const CHECKS = {
  Output: ['Compare against the sunlight model, not against yesterday: weather moves energy a lot.', 'A shortfall with a clear sky and no other finding often means dust or shade: check the other areas.', 'Check the inverter was online for the whole day.'],
  Grid: ['Compare the voltage with other plants on the same street or feeder.', 'If it stays above the warning level, report it to the electricity board.', 'Ask the installer whether the inverter\'s grid limit can be set to the allowed maximum.'],
  Shade: ['Look at the roof at the time of the dip for a fixed shadow: tree, wall, tank, neighbour.', 'A shadow repeats at the same clock time; clouds do not.', 'Check if the dip moves earlier or later with the seasons.'],
  Panels: ['Check the string fuse, connectors and isolator.', 'Inspect panels for cracks, hot spots or loose cabling.', 'A much lower peak than rated under bright sun points to shade, dirt or mismatch.'],
  Inverter: ['Keep the inverter shaded and its vents clear.', 'Check the fault history and read any code on the display.', 'Compare conversion at cool and hot hours before blaming the unit.'],
  Dust: ['Log a wash when you clean the panels so the gain can be measured.', 'Dust shows as a slow slide over weeks, not one bad day.', 'Wash in the early morning or evening, not on hot glass.'],
  Setup: ['Enter location, panel count, tilt and direction in plant settings.', 'The sunlight model is only as good as these details.'],
};

const RANK = { issue: 3, watch: 2, info: 1, good: 0 };
const worst = (a, b) => (RANK[b] > RANK[a] ? b : a);

export function buildIssues({ diagnosis, insights, quality, baseline }) {
  const groups = Object.fromEntries(AREAS.map((a) => [a, { area: a, tone: null, items: [], good: [] }]));
  (diagnosis || []).forEach((d) => {
    const g = groups[DIAG_AREA[d.area]];
    if (!g) return;
    g.tone = g.tone ? worst(g.tone, d.tone) : d.tone;
    (d.tone === 'good' ? g.good : g.items).push({ id: `d-${d.area}`, tone: d.tone, title: d.title, body: d.detail });
  });
  const faultShown = (diagnosis || []).some((d) => d.faults);
  const gridCovered = (diagnosis || []).some((d) => d.area === 'Grid' && d.tone !== 'good');
  (insights || []).forEach((i) => {
    const g = groups[INSIGHT_AREA[i.key]];
    if (!g || (gridCovered && (i.key === 'curtail' || i.key === 'volt')) || (faultShown && i.key === 'fault')) return; // the electrical diagnosis already explains it
    g.tone = g.tone ? worst(g.tone, i.tone) : i.tone;
    (['good', 'info'].includes(i.tone) && g.area !== 'Setup' && i.key !== 'tod' ? g.good : g.items).push({ id: `i-${i.key}`, tone: i.tone, title: i.title, body: i.body, learn: i.learn });
  });
  if (quality) {
    const g = groups.Setup;
    const low = quality.coverage < 0.8 || quality.gapMin >= 60;
    const item = { id: 'quality', tone: low ? 'watch' : 'good', title: low ? `Only ${Math.round(quality.coverage * 100)}% of the daylight readings arrived` : `${Math.round(quality.coverage * 100)}% of the daylight readings arrived`, body: `${quality.samples} of about ${quality.expected} readings (one every ~${quality.stepMin} min). Longest silence ${quality.gapMin} min.${low ? ' Gaps weaken every verdict on this page and hide short dips.' : ''}` };
    g.tone = g.tone ? worst(g.tone, item.tone) : item.tone;
    (low ? g.items : g.good).push(item);
  }
  // Panels and Dust are judged against the plant's own learned level, which already contains any permanent loss. When that level is far under
  // a healthy plant's, 'fine' would hide the loss, so those two say what they cannot see.
  const own = Number(baseline?.ownPr); const ref = Number(baseline?.refPr);
  if (baseline?.fitted && own > 0 && ref > 0 && own < 0.7 * ref) {
    // A limit of the check, not a fault found: shown as a note.
    const note = { tone: 'info', title: `Judged against this plant's own usual level, which is only ${Math.round((100 * own) / ref)}% of a healthy plant's`, body: 'A loss that has always been there is part of that usual level, so this check cannot see it. Look at the Output and Shade findings, and confirm the plant details with the owner.' };
    for (const a of ['Panels', 'Dust']) {
      const g = groups[a];
      if (g.tone == null || g.tone === 'good' || g.tone === 'info') { g.tone = 'info'; g.items.push({ id: `base-${a}`, ...note }); }
    }
  }
  const areas = AREAS.map((a) => {
    const g = groups[a];
    const tone = g.tone == null ? 'unknown' : g.items.some((x) => x.tone === 'issue') ? 'issue' : g.items.some((x) => x.tone === 'watch') ? 'watch' : g.items.length ? 'info' : 'good';
    return { ...g, tone, items: g.items.sort((x, y) => RANK[y.tone] - RANK[x.tone]) };
  });
  const open = areas.filter((a) => a.tone === 'issue' || a.tone === 'watch');
  return { areas, open, clear: areas.filter((a) => a.tone === 'good'), unknown: areas.filter((a) => a.tone === 'unknown') };
}

export const EVENT_LABEL = { trim: 'Inverter backing off (grid high)', trip: 'Inverter tripped', cloud: 'Lost sunlight (cloud or shadow)', outage: 'Grid outage', unknown: 'Cause unclear' };

// Voltage rise per kW exported, fitted on production readings. On a plain on-grid inverter the voltage at the
// terminals is the grid's voltage plus (cable resistance x current), so the two numbers say different things:
// a high intercept points at the street/transformer, a steep slope at the plant's own wiring.
export function voltageVsExport(rows, nonneg) {
  const pts = rows.map((r) => [nonneg(r.generationPower), nonneg(r.RVolt)]).filter(([p, v]) => p != null && v > 150 && p > 0.2);
  if (pts.length < 30) return null;
  const n = pts.length; const mx = pts.reduce((s, p) => s + p[0], 0) / n; const my = pts.reduce((s, p) => s + p[1], 0) / n;
  const sxx = pts.reduce((s, p) => s + (p[0] - mx) ** 2, 0); const sxy = pts.reduce((s, p) => s + (p[0] - mx) * (p[1] - my), 0);
  if (sxx < 1) return null;
  const k = sxy / sxx; const v0 = my - k * mx;
  const syy = pts.reduce((s, p) => s + (p[1] - my) ** 2, 0);
  return { pts, k, v0, r2: syy ? (sxy * sxy) / (sxx * syy) : 0, n };
}

// How complete the day's data is. A low-end logger drops samples, and every verdict is weaker when it does.
export function dataQuality(rows, begin, sunrise, sunset, lastTs) {
  if (!sunrise || !sunset) return null;
  const from = Math.max(begin, sunrise); const to = Math.min(sunset, Date.now());
  if (to - from < 3_600_000) return null;
  const ts = rows.filter((r) => r.timestamp >= from && r.timestamp <= to).map((r) => r.timestamp).sort((a, b) => a - b);
  const step = ts.length > 3 ? [...ts.slice(1).map((t, i) => t - ts[i])].sort((a, b) => a - b)[Math.floor((ts.length - 1) / 2)] : 300_000;
  const expected = Math.max(1, Math.round((to - from) / Math.max(60_000, step)));
  let gap = 0; let gapAt = null;
  for (let i = 1; i < ts.length; i++) if (ts[i] - ts[i - 1] > gap) { gap = ts[i] - ts[i - 1]; gapAt = ts[i - 1]; }
  return { coverage: Math.min(1, ts.length / expected), samples: ts.length, expected, gapMin: Math.round(gap / 60_000), gapAt, stepMin: Math.round(step / 60_000), lastTs };
}

// Where the day's shortfall against the sunlight model went, as far as the readings can say. Dust, shade and model
// error cannot be told apart from output alone, so they stay as one honest "unexplained" remainder.
export function lossBreakdown({ diagnosis, weather }) {
  if (!weather?.available || !(weather.expectedAcKwh >= 1) || weather.actualAcKwh == null) return null;
  const events = diagnosis?.events || [];
  const sum = (f) => events.filter(f).reduce((s, e) => s + (e.lost || 0), 0);
  const parts = [
    { key: 'grid', label: 'Grid high or trip', kwh: sum((e) => e.cls === 'trim' || e.cls === 'trip' || (e.linked && e.cls === 'unknown')) },
    { key: 'outage', label: 'Grid outage', kwh: sum((e) => e.cls === 'outage') },
    { key: 'cloud', label: 'Sudden dips (cloud or shadow)', kwh: sum((e) => e.cls === 'cloud' || (e.cls === 'unknown' && !e.linked)) },
  ].filter((p) => p.kwh >= 0.05);
  const shortfall = weather.expectedAcKwh - weather.actualAcKwh;
  // Above the model there is no shortfall to explain, and dips on a cloudy day are already part of the model's sky.
  if (shortfall <= 0.1) return { expected: weather.expectedAcKwh, actual: weather.actualAcKwh, shortfall, parts: [], unexplained: 0 };
  const explained = parts.reduce((s, p) => s + p.kwh, 0);
  return { expected: weather.expectedAcKwh, actual: weather.actualAcKwh, shortfall, parts, unexplained: shortfall - explained };
}

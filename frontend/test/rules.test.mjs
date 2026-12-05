import test from 'node:test';
import assert from 'node:assert/strict';
import { isNearby, distanceKm } from '../src/geo.js';
import { partStatus } from '../src/plantInsights.js';
import { MIN_AFTER_DAYS, modelEvidence, fleetGap } from '../src/soilingEvidence.js';
import { diagnoseElectrical } from '../src/electricalDiagnosis.js';

test('past days are always done', () => assert.equal(partStatus({ window: '09:00-12:00' }, false), 'done'));
test('wash needs at least 3 after-days', () => assert.ok(MIN_AFTER_DAYS >= 3));
test('unknown location is never nearby', () => assert.equal(isNearby({}, { latitude: 10, longitude: 78 }), false));
test('distance of a point to itself is 0', () => assert.equal(Math.round(distanceKm({ latitude: 10, longitude: 78 }, { latitude: 10, longitude: 78 }) ?? 0), 0));
test('no measured grid voltage gives no grid verdict of good', () => {
  const begin = Date.UTC(2026, 11, 3) - 19_800_000;
  const rows = Array.from({ length: 20 }, (_, i) => ({ timestamp: begin + (8 + i / 2) * 3_600_000, pvPower: 3, generationPower: 3, pv1Volt: 300, pv1Current: 10 }));
  try {
    const d = diagnoseElectrical({ rows, begin, device: {}, account: {}, weather: null, faults: [], profile: {} });
    const g = d?.find?.((x) => x.area === 'Grid');
    if (g) assert.notEqual(g.tone, 'good');
  } catch (e) { assert.fail(String(e)); }
});

import { buildIssues } from '../src/issues.js';
test('issues group findings by root-cause area', () => {
  const r = buildIssues({
    diagnosis: [{ area: 'Grid', tone: 'watch', title: 'g', detail: 'd' }, { area: 'Shading', tone: 'good', title: 's', detail: 'd' }],
    insights: [{ key: 'conv', tone: 'watch', title: 'c', body: 'b' }, { key: 'panels', tone: 'good', title: 'p', body: 'b' }],
  });
  assert.deepEqual(r.open.map((a) => a.area), ['Grid', 'Inverter']);
  assert.ok(r.clear.some((a) => a.area === 'Shade'));
  assert.ok(r.unknown.some((a) => a.area === 'Panels'));
});

function dayRows(drops) {
  const begin = Date.UTC(2026, 11, 3) - 19_800_000;
  const rows = [];
  for (let m = 9 * 60; m < 16 * 60; m += 5) {
    const d = drops.find((x) => m >= x.at && m < x.at + 15);
    rows.push({ timestamp: begin + m * 60_000, pvPower: 3.3, generationPower: d ? 0.8 : 3.1, pv1Volt: d ? d.v : 300, pv1Current: d ? 3 : 10, RVolt: d ? d.rv : 252 });
  }
  return { begin, rows };
}
const run = ({ begin, rows }) => diagnoseElectrical({ rows, begin, device: {}, account: {}, weather: null, faults: [], profile: {} });
test('string voltage rising while current falls near the limit is grid trimming', () => {
  const g = run(dayRows([{ at: 11 * 60, v: 322, rv: 251 }, { at: 13 * 60, v: 322, rv: 251 }])).find((x) => x.area === 'Grid');
  assert.match(g.title, /cutting your output/);
});
test('the same drops with flat string voltage are not blamed on the grid', () => {
  const g = run(dayRows([{ at: 11 * 60, v: 296, rv: 249 }, { at: 13 * 60, v: 296, rv: 249 }])).find((x) => x.area === 'Grid');
  assert.doesNotMatch(g.title, /cutting your output/);
});
test('a single reading at the rating is not clipping', async () => {
  const { clippedRun } = await import('../src/electricalDiagnosis.js');
  const mk = (v) => v.map((g, i) => ({ timestamp: i * 300_000, generationPower: g }));
  assert.equal(clippedRun(mk([3, 4.9, 3]), 0, 1e9, 5), null);
  assert.ok(clippedRun(mk([4.9, 4.95, 4.92, 4.9]), 0, 1e9, 5));
});
test('isolation faults go to Panels, not Grid', () => {
  const { begin, rows } = dayRows([]);
  const d = diagnoseElectrical({ rows, begin, device: {}, account: {}, weather: null, faults: [{ message: 'PV isolation fault' }], profile: {} });
  assert.equal(d.find((x) => x.area === 'Panels').faults, true);
  assert.notEqual(d.find((x) => x.area === 'Grid').faults, true);
});

import { lossBreakdown, voltageVsExport, dataQuality } from '../src/issues.js';
test('loss breakdown names only signed losses and leaves the rest unexplained', () => {
  const l = lossBreakdown({ diagnosis: Object.assign([], { events: [{ cls: 'trim', lost: 0.4 }, { cls: 'cloud', lost: 0.3 }] }), weather: { available: true, expectedAcKwh: 10, actualAcKwh: 8 } });
  assert.equal(l.parts.length, 2);
  assert.ok(Math.abs(l.unexplained - 1.3) < 1e-9);
  assert.equal(lossBreakdown({ diagnosis: [], weather: { available: false } }), null);
});
test('voltage rises with export is fitted', () => {
  const rows = Array.from({ length: 60 }, (_, i) => ({ generationPower: 0.5 + (i % 12) * 0.25, RVolt: 232 + 2 * (0.5 + (i % 12) * 0.25) }));
  const fit = voltageVsExport(rows, (v) => v);
  assert.ok(Math.abs(fit.k - 2) < 0.01 && Math.abs(fit.v0 - 232) < 0.05);
});
test('data quality sees a gap', () => {
  const now = Date.now(); const rows = [];
  for (let t = now - 5 * 3_600_000; t <= now; t += 300_000) if (t < now - 3 * 3_600_000 || t > now - 2 * 3_600_000) rows.push({ timestamp: t });
  const q = dataQuality(rows, now - 6 * 3_600_000, now - 5 * 3_600_000, now + 3_600_000, null);
  assert.ok(q.gapMin >= 55 && q.coverage < 0.9);
});

import { plantConfidence } from '../src/confidence.js';
const sunny = (n, kwh = 19) => Array.from({ length: n }, (_, i) => ({ date: `2026-11-${String(i + 1).padStart(2, '0')}`, kwh }));
const verified = { dcCapacityKwp: 3.66, siteSource: 'owner', dcSource: 'owner', siteMeta: { latitude: 11.6, longitude: 78, facingDeg: 213, tiltDeg: 15 } };
test('confidence is early without size, location or three sunny days', () => {
  assert.equal(plantConfidence({ account: { siteMeta: {} }, weather: { available: true }, series: sunny(10) }).level, 'early');
  assert.equal(plantConfidence({ account: verified, weather: { available: true }, series: sunny(2) }).level, 'early');
});
test('confidence rises to solid with verified details, sunlight and six sunny days', () => {
  assert.equal(plantConfidence({ account: verified, weather: { available: true }, series: sunny(4) }).level, 'fair');
  assert.equal(plantConfidence({ account: verified, weather: { available: true }, series: sunny(6) }).level, 'solid');
});
test('details from other users cap confidence at fair and say what to do', () => {
  const c = plantConfidence({ account: { ...verified, siteSource: 'community' }, weather: { available: true }, series: sunny(8) });
  assert.equal(c.level, 'fair');
  assert.ok(c.steps.some((s) => /owner/.test(s)));
});
test('cloudy days do not count as sunny days', () => {
  const mixed = [...sunny(2), ...Array.from({ length: 6 }, (_, i) => ({ date: `2026-10-0${i + 1}`, kwh: 8 }))];
  assert.equal(plantConfidence({ account: verified, weather: { available: true }, series: mixed }).clear, 2);
});

// ---- shade: a dip must repeat on every earlier day and not be explainable by luck
const SHADE_IST = 19_800_000;
const SHADE_DAY = 86_400_000;
function shadeDay(begin, dipMinutes) {
  const rows = [];
  for (let m = 6 * 60; m <= 18 * 60 + 30; m += 5) {
    const dipping = dipMinutes.some((d) => m >= d && m < d + 10);
    rows.push({ timestamp: begin + m * 60_000, generationPower: dipping ? 0.7 : 3, pvPower: dipping ? 0.8 : 3.1, pv1Volt: 300, pv1Current: dipping ? 2.7 : 10.3, RVolt: 232, RFreq: 50 });
  }
  return rows;
}
const shadeFor = (perDay) => {
  const begin = Date.parse('2026-12-05T00:00:00Z') - SHADE_IST;
  const rows = [...shadeDay(begin - 2 * SHADE_DAY, perDay[0]), ...shadeDay(begin - SHADE_DAY, perDay[1]), ...shadeDay(begin, perDay[2])];
  const out = diagnoseElectrical({ rows, begin, device: {}, account: { dcCapacityKwp: 3.66 }, weather: null, faults: [], profile: { gridWarn: 245, gridMax: 253 } });
  return out.find((x) => x.area === 'Shading');
};
test('one dip at the same time on all three days is a repeating shade', () => {
  const s = shadeFor([[13 * 60 + 40], [13 * 60 + 35], [13 * 60 + 42]]);
  assert.match(s.title, /Repeating dip/);
});
test('many dips a day that happen to line up once are cloud, not shade', () => {
  const s = shadeFor([[9 * 60, 10 * 60 + 40, 11 * 60 + 50, 13 * 60 + 15, 14 * 60 + 50, 16 * 60], [9 * 60 + 25, 10 * 60 + 5, 12 * 60 + 40, 13 * 60 + 41, 15 * 60 + 30, 16 * 60 + 40], [10 * 60 + 15, 11 * 60 + 45, 12 * 60 + 38, 13 * 60 + 40, 15 * 60 + 5]]);
  assert.doesNotMatch(s.title, /Repeating dip/);
});
test('grid over the limit with no lost output is only a note, never a flag', () => {
  const begin = Date.parse('2026-12-05T00:00:00Z') - SHADE_IST;
  const at = (v) => diagnoseElectrical({ rows: shadeDay(begin, []).map((r, i) => ({ ...r, RVolt: i % 6 === 0 ? v : 232 })), begin, device: {}, account: { dcCapacityKwp: 3.66 }, weather: null, faults: [], profile: { gridWarn: 245, gridMax: 253 } }).find((x) => x.area === 'Grid');
  assert.equal(at(253.2).tone, 'info');
  assert.equal(at(257).tone, 'info');
});

test('a plant that always makes half of the others is caught by the fleet gap, a normal one is not', () => {
  const day = (own, peers) => ({ partial: false, own: { weatherPrPct: own }, peer: Object.fromEntries(peers.map((v, i) => [`P${i}`, { weatherPrPct: v }])) });
  const low = fleetGap({ plants: Array.from({ length: 7 }, () => day(40, [74, 78, 70])) });
  assert.ok(low.medianPct <= 60 && low.belowDays === 7);
  const fine = fleetGap({ plants: Array.from({ length: 7 }, () => day(72, [74, 78, 70])) });
  assert.ok(fine.medianPct > 90 && fine.belowDays === 0);
  assert.equal(fleetGap({ plants: [day(40, [74, 78, 70])] }), null);
});

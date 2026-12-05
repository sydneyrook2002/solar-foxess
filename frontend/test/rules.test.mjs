import test from 'node:test';
import assert from 'node:assert/strict';
import { isNearby, distanceKm } from '../src/geo.js';
import { partStatus } from '../src/plantInsights.js';
import { MIN_AFTER_DAYS, modelEvidence } from '../src/soilingEvidence.js';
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
    rows.push({ timestamp: begin + m * 60_000, pvPower: 3.3, generationPower: d ? 0.8 : 3.1, pv1Volt: d ? d.v : 300, pv1Current: d ? 3 : 10, RVolt: d ? d.rv : d === undefined ? 250 : 250 });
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

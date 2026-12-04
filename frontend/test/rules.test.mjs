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

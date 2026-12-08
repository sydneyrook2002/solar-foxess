// Facts the comparison and plant pages share: logged power cuts.
const IST = 19_800_000;
const MIN = 60_000;

// 'No utility' is the inverter saying the grid itself was off.
export const isPowerCut = (e) => /utility|mains|power cut/i.test(`${e?.message || ''} ${e?.code || ''}`);

// The logged cut that explains a reading at `ts`. Readings come every five minutes, so a drop shows within about six minutes of the cut,
// and the return of power can show a while later.
export function cutNear(faults, ts, { before = 6, after = 5 } = {}) {
  return (faults || []).find((e) => isPowerCut(e) && e.timestamp >= ts - before * MIN && e.timestamp <= ts + after * MIN) || null;
}

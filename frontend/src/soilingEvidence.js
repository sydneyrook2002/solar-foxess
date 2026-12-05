// Soiling evidence. The satellite sunlight model is noisy day to day, so it can only ever say "possible".
// The strong evidence is a neighbouring plant under the same sky: if it jumps after a wash, dust was costing energy.
const mean = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null);
const median = (a) => { const s = [...a].sort((x, y) => x - y); return s.length ? (s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2) : null; };
const sd = (a) => { const m = mean(a); return a.length > 2 ? Math.sqrt(mean(a.map((x) => (x - m) ** 2))) : null; };

// A wash can only be judged after this many complete days: one day is weather noise as much as dust.
export const MIN_AFTER_DAYS = 3;
// A strong, clean jump is already clear after this many complete days (marked preliminary until MIN_AFTER_DAYS).
export const EARLY_AFTER_DAYS = 2;
// First day the panels were clean: a wash after sunset leaves the wash day as dirty output (same rule as the server).
const cleanFrom = (log) => {
  const d = (log.cleanedDate || '').slice(0, 10);
  if (!d || log.washTime === 'morning') return d;
  return new Date(Date.parse(`${d}T12:00:00Z`) + 86_400_000).toISOString().slice(0, 10);
};
// Clear when every day after sits outside the range seen before and the move is well beyond the usual swing.
const clearJump = (before, after, jump, noise) => after.length >= EARLY_AFTER_DAYS && Math.abs(jump) >= Math.max(3, 3 * noise)
  && (jump > 0 ? after.every((x) => x > Math.max(...before)) : after.every((x) => x < Math.min(...before)));
const quantile = (a, q) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[Math.min(s.length - 1, Math.floor((s.length - 1) * q))] : null; };

export function modelEvidence(series, washDate) {
  let days = series.filter((r) => !r.partial && r.weatherPrPct != null && r.weatherPrPct > 20);
  if (washDate) {
    // Dust can only build up after the last wash, so judge from that day on and never against pre-wash days.
    const post = days.filter((r) => r.date >= washDate);
    const pre = days.filter((r) => r.date < washDate).slice(-10).map((r) => r.weatherPrPct);
    if (post.length < 7) {
      const before = median(pre); const after = post.length ? median(post.map((r) => r.weatherPrPct)) : null;
      return { verdict: 'washed', washDate, days: post.length, before, after, lift: before != null && after != null ? after - before : null, noise: sd(pre) };
    }
    days = post;
  }
  if (days.length < (washDate ? 8 : 12)) return { verdict: 'insufficient', days: days.length };
  const prs = days.map((r) => r.weatherPrPct);
  const recent = median(prs.slice(-5));
  // The upper quartile of the window, not the top few days: picking the very best days makes every plant look like it has a gap.
  const best = quantile(prs.slice(-30), 0.75);
  const noise = sd(prs.slice(-14)) ?? 6;
  const gap = best - recent;
  // The sunlight model alone is a rough baseline: 'likely' also needs a significant downward trend, otherwise it stays 'possible'.
  const slide = soilingTrend(series, washDate)?.significant === true;
  const verdict = gap >= 8 && gap >= 2.5 * noise && slide ? 'likely' : gap >= 5 && gap >= 1.5 * noise ? 'possible' : 'none';
  return { verdict, recent, best, gap, noise, days: days.length };
}

// For every logged wash of ANOTHER plant, how much did that plant's output change relative to this one?
export function peerWashEvidence({ ownName, plants, logs }) {
  const out = [];
  for (const log of logs || []) {
    if (log.plantName === ownName) continue;
    const washDate = (log.cleanedDate || '').slice(0, 10);
    const rows = plants.filter((r) => r.own?.specificYield && r.peer?.[log.plantName]?.specificYield);
    const ratio = (r) => r.peer[log.plantName].specificYield / r.own.specificYield;
    const before = rows.filter((r) => r.date < washDate && !r.partial).slice(-10).map(ratio);
    const after = rows.filter((r) => r.date >= cleanFrom(log) && !r.partial && (r.own.kwh ?? 0) >= 3).map(ratio);
    if (before.length < 5 || !after.length) continue;
    const jump = (mean(after) / mean(before) - 1) * 100;
    const noise = ((sd(before) ?? 0) / mean(before)) * 100;
    out.push({ plant: log.plantName, date: washDate, beforePct: mean(before) * 100, jumpPct: jump, noisePct: noise, beforeDays: before.length, afterDays: after.length, preliminary: after.length < MIN_AFTER_DAYS, clear: clearJump(before, after, jump, noise) });
  }
  const byJump = (a, b) => Math.abs(b.jumpPct) - Math.abs(a.jumpPct);
  return out.filter((o) => o.clear).sort(byJump)[0] || out.sort(byJump)[0] || null;
}

// Re-shape the tracker response into rows of {date, partial, own, peer:{name: stats}}.
export function alignSeries(tracker, ownName) {
  return (tracker?.series || []).map((r) => ({
    date: r.date, partial: r.isPartialDay, own: r.plants?.[ownName],
    peer: Object.fromEntries(Object.entries(r.plants || {}).filter(([n]) => n !== ownName)),
  }));
}

// Same-sky check against neighbouring plants: is the latest complete day's ratio to each peer in line with its usual ratio?
export function peerPace({ ownName, plants, logs, today }) {
  const out = [];
  const cutoff = new Date(Date.parse(`${today}T12:00:00Z`) - 14 * 86_400_000).toISOString().slice(0, 10);
  if ((logs || []).some((l) => l.plantName === ownName && (l.cleanedDate || '').slice(0, 10) >= cutoff)) return out;
  const names = new Set(plants.flatMap((r) => Object.keys(r.peer || {})));
  for (const name of names) {
    const washed = (logs || []).some((l) => l.plantName === name && (l.cleanedDate || '').slice(0, 10) >= new Date(Date.parse(`${today}T12:00:00Z`) - 14 * 86_400_000).toISOString().slice(0, 10));
    if (washed) continue;
    const rows = plants.filter((r) => !r.partial && r.own?.specificYield > 0.3 && r.peer[name]?.specificYield > 0.3);
    if (rows.length < 10) continue;
    const ratios = rows.map((r) => r.peer[name].specificYield / r.own.specificYield);
    const recent = ratios.slice(-3); const base = ratios.slice(-13, -3);
    if (base.length < 7) continue;
    const bm = median(base); const noise = ((sd(base) ?? 0) / bm) * 100;
    // own plant relative to the peer: > 0 means we are doing better than usual
    const devPct = (bm / mean(recent) - 1) * 100;
    if (noise > 10) continue;
    out.push({ plant: name, devPct, noisePct: noise, usualPct: (1 / bm) * 100, days: base.length, recentDays: recent.length, date: rows.at(-1).date, clear: Math.abs(devPct) >= Math.max(4, 2.5 * noise) });
  }
  return out.sort((a, b) => (b.clear - a.clear) || (a.noisePct - b.noisePct));
}

// How much did this plant's own wash lift it against each neighbour? Uses the steadiest neighbour as the yardstick.
export function ownWashEvidence({ ownName, plants, logs }) {
  const out = [];
  for (const log of (logs || []).filter((l) => l.plantName === ownName)) {
    const washDate = (log.cleanedDate || '').slice(0, 10);
    const names = new Set(plants.flatMap((r) => Object.keys(r.peer || {})));
    for (const name of names) {
      const rows = plants.filter((r) => r.own?.specificYield && r.peer?.[name]?.specificYield);
      const ratio = (r) => r.own.specificYield / r.peer[name].specificYield;
      const before = rows.filter((r) => r.date < washDate && !r.partial).slice(-10).map(ratio);
      // Only complete days: NE and SW roofs make different shares of the morning and afternoon, so a part-day ratio is biased.
      const after = rows.filter((r) => r.date >= cleanFrom(log) && !r.partial && (r.own.kwh ?? 0) >= 3).map(ratio);
      if (before.length < 5) continue;
      const noise = ((sd(before) ?? 0) / mean(before)) * 100;
      if (noise > 10) continue;
      if (!after.length) { out.push({ peer: name, date: washDate, pending: true, noisePct: noise, beforeDays: before.length, afterDays: 0, clear: false, jumpPct: 0 }); continue; }
      const jump = (mean(after) / mean(before) - 1) * 100;
      out.push({ peer: name, date: washDate, jumpPct: jump, noisePct: noise, beforeDays: before.length, afterDays: after.length, preliminary: after.length < MIN_AFTER_DAYS, clear: clearJump(before, after, jump, noise) });
    }
  }
  return out.sort((a, b) => a.noisePct - b.noisePct)[0] || null;
}

// Slow slide of the performance ratio since the last wash (robust Theil-Sen slope, so one cloudy day cannot fake a trend).
export function soilingTrend(series, washDate) {
  const days = series.filter((r) => !r.partial && r.weatherPrPct != null && r.weatherPrPct > 20 && (!washDate || r.date >= washDate));
  if (days.length < 10) return null;
  const t0 = Date.parse(`${days[0].date}T12:00:00Z`);
  const pts = days.map((r) => [(Date.parse(`${r.date}T12:00:00Z`) - t0) / 86_400_000, r.weatherPrPct]);
  const slopes = [];
  for (let i = 0; i < pts.length; i++) for (let j = i + 1; j < pts.length; j++) if (pts[j][0] - pts[i][0] >= 2) slopes.push((pts[j][1] - pts[i][1]) / (pts[j][0] - pts[i][0]));
  if (slopes.length < 10) return null;
  const perDay = median(slopes);
  const icpt = median(pts.map(([x, y]) => y - perDay * x));
  const resid = sd(pts.map(([x, y]) => y - (icpt + perDay * x))) ?? 6;
  const span = pts.at(-1)[0];
  const significant = perDay <= -0.15 && -perDay * span >= 2 * resid;
  return { perDay, span, days: days.length, totalPct: perDay * span, residPct: resid, significant, daysTo5: significant ? Math.ceil(5 / -perDay) : null };
}

// Absolute comparison with the same-sky plants: this plant's weather-normalised PR against the median PR of the others on the same
// complete days. The "own normal" checks cannot see a permanent shortfall (wrong direction, a weak string, a fixed shadow),
// because that shortfall IS the plant's normal. PR (not kWh per kWp) so that tilt and sky differences cancel as far as the model allows.
export function fleetGap({ plants }) {
  const rows = (plants || []).filter((r) => !r.partial && r.own?.weatherPrPct > 20);
  const ratios = [];
  for (const r of rows.slice(-7)) {
    const peers = Object.values(r.peer || {}).map((x) => x?.weatherPrPct).filter((v) => v > 20);
    if (peers.length < 2) continue;
    ratios.push(r.own.weatherPrPct / median(peers));
  }
  if (ratios.length < 5) return null;
  return { medianPct: median(ratios) * 100, days: ratios.length, belowDays: ratios.filter((v) => v < 0.85).length };
}

// Rule-based diagnosis from the inverter's own readings. It deliberately avoids the satellite sunlight
// model: every check uses only the plant's own electrical data (and its own previous days).
import { nonnegative } from './diagnosticReadings.js';

const DAY = 86_400_000;
const mean = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null);
const hhmm = (ts) => { const d = new Date(ts + 19_800_000); return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`; };
const r1 = (v, d = 1) => Number(v).toFixed(d);

// Sudden output drops that recover. A cloud, a shadow and an inverter backing off at high grid voltage all look the
// same on the AC curve, so each drop is classified from the DC side as well:
//   cloud : string current falls, string voltage stays flat or sags, grid voltage not near the limit
//   trim  : string voltage rises while current falls (the inverter moves off the maximum power point) with the grid high
//   trip  : output goes to zero while the grid is still present and was near the limit just before
//   outage: the grid itself disappeared
function dips(rows, begin, gWarn, gMax = 253, minDrop = 0.7) {
  const pts = rows.filter((r) => r.timestamp >= begin + 7 * 3_600_000 && r.timestamp <= begin + 18.5 * 3_600_000 && nonnegative(r.generationPower) != null);
  const events = [];
  for (let i = 2; i < pts.length; i++) {
    const before = Math.max(pts[i - 1].generationPower, pts[i - 2].generationPower);
    const drop = before - pts[i].generationPower;
    if (drop >= minDrop && pts[i].generationPower <= before * 0.6 && pts[i].timestamp - pts[i - 1].timestamp <= 600_000) {
      const volt = Math.max(nonnegative(pts[i - 1].RVolt) || 0, nonnegative(pts[i - 2].RVolt) || 0);
      const rv = nonnegative(pts[i].RVolt);
      const vB = mean([pts[i - 1], pts[i - 2]].map((r) => nonnegative(r.pv1Volt)).filter((v) => v > 0));
      const vA = nonnegative(pts[i].pv1Volt);
      const iB = mean([pts[i - 1], pts[i - 2]].map((r) => nonnegative(r.pv1Current)).filter((v) => v > 0));
      const iA = nonnegative(pts[i].pv1Current);
      const haveDc = vB != null && vA != null && iB != null && iA != null && vA > 0;
      const dV = haveDc ? vA / vB - 1 : null;
      const iDrop = haveDc ? 1 - iA / iB : null;
      const outage = rv != null && rv < 50;
      let cls = 'unknown';
      if (outage) cls = 'outage';
      else if (pts[i].generationPower < 0.05 && rv != null && rv > 180 && volt >= gMax - 2) cls = 'trip';
      else if (haveDc && dV >= 0.03 && iDrop >= 0.3 && volt >= gMax - 2) cls = 'trim';
      else if (haveDc && dV < 0.03 && iDrop >= 0.3) cls = 'cloud';
      // Without DC readings the grid can only be suspected when the voltage is right at the limit.
      const linked = cls === 'trim' || cls === 'trip' || (cls === 'unknown' && volt >= gMax - 2);
      // Energy lost: whole event, from the drop until output is back above 85% of what it was.
      let lost = 0;
      for (let j = i; j < pts.length && pts[j].timestamp - pts[i].timestamp <= 20 * 60_000 && pts[j].generationPower < before * 0.85; j++) {
        const dt = Math.min(10 * 60_000, (pts[j + 1]?.timestamp ?? pts[j].timestamp + 300_000) - pts[j].timestamp) / 3_600_000;
        lost += (before - pts[j].generationPower) * dt;
      }
      const ev = { ts: pts[i].timestamp, size: drop, volt, voltKnown: volt > 0, outage, cls, linked, signature: cls === 'trim' || cls === 'cloud', lost: lost || (drop * 5) / 60, before, after: pts[i].generationPower, dV, iDrop };
      const last = events.at(-1);
      if (last && pts[i].timestamp - last.ts < 30 * 60_000) { if (drop > last.size) Object.assign(last, ev); } else events.push(ev);
    }
  }
  return events;
}

// Several consecutive samples on a flat ceiling at the inverter rating: a single reading touching the rating is not clipping.
export function clippedRun(rows, from, to, rated) {
  if (!(rated > 0)) return null;
  const pts = rows.filter((r) => r.timestamp >= from && r.timestamp < to && nonnegative(r.generationPower) != null);
  let run = []; let best = [];
  for (const r of pts) {
    if (r.generationPower >= rated * 0.95 && (!run.length || r.generationPower >= run[0] * 0.98)) run.push(r.generationPower);
    else { if (run.length > best.length) best = run; run = r.generationPower >= rated * 0.95 ? [r.generationPower] : []; }
  }
  if (run.length > best.length) best = run;
  return best.length >= 3 ? { samples: best.length, peak: Math.max(...best) } : null;
}

export function diagnoseElectrical({ rows, begin, device, account, weather, faults = [], profile }) {
  const gWarn = profile?.gridWarn ?? 245; const gMax = profile?.gridMax ?? 253; const gNom = profile?.gridNominal ?? 230;
  const day = rows.filter((r) => r.timestamp >= begin && r.timestamp < begin + DAY);
  const when = Date.now() >= begin && Date.now() < begin + DAY ? 'today' : `on ${new Date(begin + 19_800_000).toISOString().slice(0, 10)}`;
  const prod = day.filter((r) => nonnegative(r.pvPower) > 0.3 && nonnegative(r.generationPower) != null);
  if (prod.length < 6) return null;
  const out = [];
  const kwp = Number(account.dcCapacityKwp) || null;
  const rated = Number(device?.detail?.capacity) || null;

  const interruptions = faults.filter((e) => e && (e.code || e.message));
  // Each logged fault belongs to one area, by what the message is about, and is shown once.
  const family = (e) => { const m = `${e.message || ''} ${e.code || ''}`;
    if (/utility|mains|power cut|island|grid/i.test(m)) return 'Grid';   // 'No utility' is the grid being cut, not the inverter failing
    if (/(dc bus|bus|relay|dsp|fan|over ?temp|temperature|hardware|inverter)/i.test(m)) return 'Inverter';
    if (/isolat|insulat|ground|earth|arc|pv|string/i.test(m)) return 'Panels';
    if (/(grid|mains|utility|island|freq(uency)?|volt(age)?|ac)/i.test(m)) return 'Grid';
    return 'Inverter'; };
  const faultsBy = { Grid: [], Panels: [], Inverter: [] };
  interruptions.forEach((e) => faultsBy[family(e)].push(e));
  const faultNote = (list, tail) => `FoxCloud logged ${list.length} fault${list.length > 1 ? 's' : ''}: ${list.slice(0, 2).map((e) => e.message || e.code).join(', ')}. ${tail}`;
  // ---------------- Panels (DC side)
  const strings = [1, 2, 3, 4].filter((n) => day.some((r) => nonnegative(r[`pv${n}Volt`]) > 0));
  const mapped = (account.siteMeta?.mappedInputs || []).map((s) => Number(String(s).replace(/\D/g, ''))).filter(Boolean);
  const missing = strings.length ? mapped.filter((n) => !strings.includes(n)) : [];
  const peakDc = Math.max(...prod.map((r) => r.pvPower));
  const peakDcAt = prod.find((r) => r.pvPower === peakDc)?.timestamp;
  const volts = strings.length ? prod.map((r) => nonnegative(r.pv1Volt)).filter((v) => v > 0) : [];
  let panels;
  if (missing.length) {
    panels = { tone: 'issue', title: `String PV${missing[0]} reported nothing ${when}`, detail: `PV${missing[0]} is assigned to panels but never produced a reading while PV${strings[0] ?? 1} did. Check that string's fuse, connectors and isolator.` };
  } else if (strings.length > 1) {
    const cur = strings.map((n) => mean(prod.map((r) => nonnegative(r[`pv${n}Current`])).filter((v) => v > 0.5)));
    const valid = cur.filter((v) => v != null);
    const hi = Math.max(...valid); const lo = Math.min(...valid);
    panels = valid.length < 2 ? { tone: 'good', title: 'Panels are delivering', detail: 'Only one string carried current, so strings cannot be compared.' }
      : lo / hi < 0.85
      ? { tone: 'watch', title: `Strings are unbalanced (${Math.round((1 - lo / hi) * 100)}% apart)`, detail: `String ${strings[cur.indexOf(lo)]} averages ${r1(lo)} A against ${r1(hi)} A on the best string. Equal strings should match within about 10%: look for shade, dirt or a failing panel on the weak string.` }
      : { tone: 'good', title: 'Strings are balanced', detail: `${strings.length} strings carry matching current (within ${Math.round((1 - lo / hi) * 100)}%). One weak string would show here first.` };
  } else {
    const share = kwp ? peakDc / kwp : null;
    const vmin = volts.length ? Math.min(...volts) : null;
    const vmax = volts.length ? Math.max(...volts) : null;
    // The verdict is the sunlight model's, over the WHOLE day: a fault in the panels (shade, dirt, a weak string) is there from morning to
    // evening, so one hour or one peak says little. Every hour of the day where the model has real sun is compared, with the model turned
    // from AC into DC by this plant's own measured inverter efficiency, so this area judges the panels and not the inverter.
    const conv = (() => { const hi = prod.filter((r) => r.pvPower >= 0.8); const dc = hi.reduce((a, r) => a + r.pvPower, 0); return dc > 0 ? Math.min(1, hi.reduce((a, r) => a + r.generationPower, 0) / dc) : 0.97; })();
    const hourly = (weather?.hourly || []).filter((h) => h.expectedKw > 0);
    const topModel = Math.max(0, ...hourly.map((h) => h.expectedKw));
    const sunny = hourly.filter((h) => h.expectedKw >= 0.3 * topModel);
    const dcMean = (hourLabel) => mean(prod.filter((r) => Math.floor((r.timestamp + 19_800_000) / 3_600_000) % 24 + 1 === hourLabel).map((r) => r.pvPower));
    const paired = sunny.map((h) => ({ h, real: dcMean(h.hour) })).filter((x) => x.real != null);
    const realSum = paired.reduce((a, x) => a + x.real, 0);
    const modelSum = paired.reduce((a, x) => a + x.h.expectedKw / conv, 0);
    const vsModel = paired.length >= 4 && modelSum > 0 ? realSum / modelSum : null;
    const lowHours = paired.filter((x) => x.real < 0.75 * x.h.expectedKw / conv).length;
    const own = Number(weather?.expectedPrFactor); const ref = Number(weather?.referencePrFactor);
    const yard = own > 0 && ref > 0 && Math.abs(own / ref - 1) > 0.03 ? "this plant's usual level" : 'what the sunlight model expects';
    const voltNote = vmin ? ` String PV1 voltage stayed between ${Math.round(vmin)} and ${Math.round(vmax)} V while producing.` : '';
    panels = vsModel != null ? {
      tone: vsModel < 0.75 ? 'watch' : 'good',
      title: vsModel < 0.75 ? `Panels made ${Math.round(vsModel * 100)}% of ${yard} over the day` : `Panels are at ${Math.round(vsModel * 100)}% of ${yard} over the day`,
      detail: `Across the ${paired.length} sunniest hours of the day (${String(paired[0].h.hour - 1).padStart(2, '0')}:00 to ${String(paired.at(-1).h.hour).padStart(2, '0')}:00), the panels made ${r1(realSum, 1)} kWh of DC against ${r1(modelSum, 1)} kWh expected from the sunlight on this roof at this plant's own efficiency; ${lowHours} of those ${paired.length} hours were more than 25% under.${share != null ? ` The single highest reading was ${r1(peakDc, 2)} kW at ${hhmm(peakDcAt)} (${Math.round(share * 100)}% of the ${r1(kwp, 2)} kWp rating, low in winter because the sun on the panels is weak, not a fault).` : ''}${voltNote} ${vsModel < 0.75 ? 'A fault in the panels would show every hour of the day and again on other days: look at whether yesterday was low too before acting.' : 'A fault in the panels would show all day, so nothing here points at them.'}`,
    } : {
      tone: share != null && (weather?.peakWm2 ?? 0) >= 600 && share / (weather.peakWm2 / 1000) < 0.6 ? 'watch' : 'good',
      title: share != null ? `Panels delivered up to ${Math.round(share * 100)}% of their rating` : 'Panels are delivering',
      detail: `Peak DC power ${r1(peakDc, 2)} kW at ${hhmm(peakDcAt)}${kwp ? ` from a ${r1(kwp, 2)} kWp array` : ''}.${voltNote} There is not enough sunlight data for this plant to judge it against what the sun gave.`,
    };
  }
  if (faultsBy.Panels.length) panels = { ...panels, tone: 'issue', faults: true, title: `${faultsBy.Panels.length} panel-side fault${faultsBy.Panels.length > 1 ? 's' : ''} logged`, detail: `${faultNote(faultsBy.Panels, 'Isolation or string faults mean current is leaking or a string is unsafe: have the array inspected.')} ${panels.detail}` };
  out.push({ area: 'Panels', ...panels });

  // ---------------- Inverter
  const eff = prod.filter((r) => r.pvPower >= 0.8).map((r) => ({ e: r.generationPower / r.pvPower, t: nonnegative(r.invTemperation), v: nonnegative(r.RVolt), ts: r.timestamp })).filter((x) => x.e > 0.5 && x.e < 1.05);
  const avgEff = mean(eff.map((x) => x.e));
  const hot = eff.filter((x) => x.t >= 62);
  const cool = eff.filter((x) => x.t != null && x.t < 55);
  const temps = day.map((r) => nonnegative(r.invTemperation)).filter((v) => v != null);
  const peakT = temps.length ? Math.max(...temps) : null;
  const peakAc = Math.max(...prod.map((r) => r.generationPower));
  const clip = clippedRun(day, begin, begin + DAY, rated);
  let inv;
  if (avgEff != null && avgEff < 0.9) {
    inv = { tone: 'watch', title: `Inverter converts at ${Math.round(avgEff * 100)}%`, detail: `Healthy inverters turn 95 to 98% of DC into AC. Yours loses more, which is usually heat or running outside its best voltage range.` };
  } else if (hot.length >= 6 && cool.length >= 6 && mean(cool.map((x) => x.e)) - mean(hot.map((x) => x.e)) > 0.02) {
    inv = { tone: 'watch', title: 'Efficiency drops when the inverter is hot', detail: `Conversion is ${Math.round(mean(cool.map((x) => x.e)) * 100)}% when cool and ${Math.round(mean(hot.map((x) => x.e)) * 100)}% above 62 °C${peakT != null ? ` (peak ${Math.round(peakT)} °C)` : ''}. Shade the unit and keep its vents clear.` };
  } else if (clip) {
    inv = { tone: 'watch', title: 'Inverter held at its power limit', detail: `Output sat flat near ${r1(clip.peak, 2)} kW of a ${rated} kW rating for ${clip.samples} readings in a row, so extra sun was clipped. Fine occasionally; frequent clipping means the array outgrew the inverter.` };
  } else {
    inv = { tone: 'good', title: avgEff != null ? `Inverter converts at ${Math.round(avgEff * 100)}%` : 'Inverter behaving normally', detail: `Conversion stays ${avgEff != null ? 'near ' + Math.round(avgEff * 100) + '%' : 'steady'} ${peakT != null ? ` and the casing peaked at ${Math.round(peakT)} °C` : ''}${rated ? `, with ${r1(peakAc, 2)} of ${rated} kW used at best` : ''}. Nothing points at the inverter.` };
  }
  if (faultsBy.Inverter.length) inv = { ...inv, tone: 'issue', faults: true, title: `${faultsBy.Inverter.length} inverter fault${faultsBy.Inverter.length > 1 ? 's' : ''} logged`, detail: `${faultNote(faultsBy.Inverter, 'An inverter code needs a look: read it on the display or ask the installer.')} ${inv.detail}` };
  out.push({ area: 'Inverter', ...inv });

  // ---------------- Grid
  const gv = prod.map((r) => ({ v: nonnegative(r.RVolt), f: nonnegative(r.RFreq), ts: r.timestamp })).filter((x) => x.v > 0);
  const vmaxGrid = gv.length ? Math.max(...gv.map((x) => x.v)) : null;
  const high = gv.filter((x) => x.v >= gWarn);
  const fs = gv.map((x) => x.f).filter((x) => x > 0);
  const minDrop = Math.max(0.3, 0.15 * (Number(account.dcCapacityKwp) || 0));
  const allDips = dips(rows, begin, gWarn, gMax, minDrop);
  const gridDips = allDips.filter((e) => e.linked && !e.outage);
  const lostKwh = gridDips.reduce((t, e) => t + e.lost, 0);
  let grid;
  if (gridDips.length >= 2) {
    const pk = Math.max(...gridDips.map((e) => e.volt));
    grid = {
      tone: pk >= gMax - 2 && (gridDips.length >= 6 || lostKwh >= 0.5) ? 'issue' : 'watch',
      title: gridDips.some((e) => e.signature || e.cls === 'trip') ? `High grid voltage is cutting your output (${gridDips.length} times)` : `Output dropped ${gridDips.length} times while grid voltage was high`,
      detail: `${gridDips.length} sudden drops ${when} came right after grid voltage reached ${Math.round(Math.min(...gridDips.map((e) => e.volt)))} to ${Math.round(pk)} V (warning ${gWarn} V, limit about ${gMax} V). ${gridDips.every((e) => e.cls === 'trim' || e.cls === 'trip') ? 'The string voltage rose while its current fell each time, the signature of the inverter backing off, not of a cloud.' : gridDips.some((e) => e.cls === 'trim' || e.cls === 'trip') ? 'In some of them the string voltage rose while its current fell, which fits the inverter backing off.' : 'The string readings could not confirm the cause, so the grid is only a suspect.'} A plant on the same feeder dipping at the same minutes would add evidence. Roughly ${r1(lostKwh, 1)} kWh lost ${when}. If it keeps happening, report it to the electricity board.`,
    };
  } else if (high.length) {
    const effHigh = mean(eff.filter((x) => x.v >= gWarn).map((x) => x.e));
    const effLow = mean(eff.filter((x) => x.v != null && x.v < gWarn - 5).map((x) => x.e));
    const limited = effHigh != null && effLow != null && effLow - effHigh > 0.015;
    grid = {
      // At the limit is a watch item; it becomes an issue when clearly over it or when output visibly falls in those moments.
      // High voltage alone does not hurt the inverter, so it is only a note. It is flagged when output was actually lost
      // (trim or trip): 'issue' if the grid was over the limit at the time, 'watch' otherwise.
      tone: limited ? (vmaxGrid >= gMax ? 'issue' : 'watch') : 'info',
      title: `Grid voltage reached ${Math.round(vmaxGrid)} V`,
      detail: `${high.length} readings were at or above ${gWarn} V (limit about ${gMax} V, nominal ${gNom} V). ${limited ? `Conversion fell from ${Math.round(effLow * 100)}% to ${Math.round(effHigh * 100)}% in those moments, so the inverter is likely trimming output. ` : effHigh != null && effLow != null ? 'Conversion did not visibly drop in those moments. ' : 'There is not enough data to tell whether output suffered. '}Across five plants over a week, conversion stayed within about half a point from 235 V to 265 V, so high voltage by itself does not make the inverter convert less. What it can do is trip the inverter (a Grid Over Voltage fault), and the trip level differs between inverters. High midday voltage is set mostly by the grid around you: if it starts tripping the inverter, report it to the electricity board.`,
    };
  } else {
    grid = !gv.length ? { tone: 'info', title: 'No grid readings for this day', detail: 'The inverter reported no grid voltage, so the grid cannot be checked.' } : { tone: 'good', title: vmaxGrid ? `Grid steady at ${Math.round(Math.min(...gv.map((x) => x.v)))} to ${Math.round(vmaxGrid)} V` : 'Grid readings normal', detail: `${fs.length ? `Frequency held between ${r1(Math.min(...fs), 2)} and ${r1(Math.max(...fs), 2)} Hz. ` : ''}Voltage stayed under the ${gWarn} V warning level, so the grid is not limiting your output.` };
  }
  if (faultsBy.Grid.length) {
    // A power cut (no utility) is outside the plant: the inverter stops by design and restarts when the grid is back. Only other grid
    // faults (over voltage, frequency, islanding) point at the connection and need a look.
    const cuts = faultsBy.Grid.filter((e) => /utility|mains|power cut/i.test(`${e.message || ''} ${e.code || ''}`));
    const onlyCuts = cuts.length === faultsBy.Grid.length;
    const note = faultNote(faultsBy.Grid, onlyCuts ? 'The grid was cut, so the inverter stopped by design and restarts a minute or so after the power returns. This is not a plant defect.' : 'A grid fault stops the inverter without any plant defect.');
    const tone = onlyCuts ? 'watch' : 'issue';
    const title = onlyCuts ? `${cuts.length} power cut${cuts.length > 1 ? 's' : ''} logged (no utility)` : `${faultsBy.Grid.length} grid fault${faultsBy.Grid.length > 1 ? 's' : ''} logged`;
    grid = grid.tone === 'good' || grid.tone === 'info' ? { tone, title, detail: note, faults: true } : { ...grid, tone: onlyCuts ? grid.tone : 'issue', detail: `${grid.detail} ${note}`, faults: true };
  }
  out.push({ area: 'Grid', ...grid });

  // ---------------- Shading: the same sudden dip at the same clock time on several days
  // 'Not the grid' is only a finding when the grid voltage was actually recorded at that moment.
  const shadeOnly = (list) => list.filter((e) => !e.linked && !e.outage && (e.cls === 'cloud' || (e.cls === 'unknown' && e.voltKnown)));
  const todayDips = shadeOnly(allDips);
  const others = [1, 2].map((n) => shadeOnly(dips(rows, begin - n * DAY, gWarn, gMax, minDrop)).map((e) => e.ts + n * DAY));
  // A dip repeats only if it lines up (within 10 minutes) on EVERY earlier day, and only if that is unlikely to be luck. On a
  // partly cloudy week a plant has 4 to 7 dips a day, so some dip will land near any given minute by chance: the chance is
  // worked out from how many dips each day had and a repeat is reported only when it is under 5%.
  const WINDOW = 10 * 60_000; const DAYLIGHT_MIN = 11.5 * 60;
  const dayHasData = [1, 2].map((n) => rows.some((r) => r.timestamp >= begin - n * DAY && r.timestamp < begin - (n - 1) * DAY));
  const haveHistory = dayHasData.filter(Boolean).length;
  const used = others.filter((_, i) => dayHasData[i]);
  const byChance = (n) => 1 - Math.pow(1 - (2 * WINDOW / 60_000) / DAYLIGHT_MIN, n);
  const luck = Math.min(1, todayDips.length * used.reduce((p, list) => p * byChance(list.length), 1));
  const repeats = haveHistory >= 2 && luck < 0.05
    ? todayDips.map((e) => ({ ...e, days: 1 + used.filter((list) => list.some((t) => Math.abs(t - e.ts) <= WINDOW)).length })).filter((e) => e.days === used.length + 1)
    : [];
  let shade;
  if (repeats.length) {
    const top = [...repeats].sort((a, b) => b.days - a.days || b.size - a.size)[0];
    shade = { tone: 'watch', title: `Repeating dip around ${hhmm(top.ts)}`, detail: `Output fell by ${r1(top.size, 1)} kW at about ${hhmm(top.ts)} on ${top.days} of the last ${haveHistory + 1} days. ${top.cls === 'cloud' ? 'The string voltage stayed flat while its current fell, which is lost sunlight, not the inverter backing off.' : 'The grid voltage was below the warning level just before, so grid trimming is unlikely.'} Clouds do not keep time, so look at the roof around then for a fixed shadow (tree, wall, tank, neighbour).` };
  } else if (haveHistory >= 2) {
    shade = { tone: 'good', title: 'No repeating sudden dip', detail: `Sudden dips${todayDips.length ? ` (${todayDips.length} ${when})` : ''} that were not caused by the grid did not line up with the same time on every previous day, or there were so many that lining up could be luck. That is what passing clouds look like. A fixed shadow would repeat at the same time every day, and usually only one or two dips would.` };
  } else {
    shade = { tone: 'info', title: 'Need another day to check shading', detail: 'Shade shows up as the same dip at the same clock time on several days. At least two earlier days are needed to tell, and they are not loaded for this date.' };
  }
  out.push({ area: 'Shading', ...shade });
  out.events = allDips;
  out.curtail = { count: allDips.length, linked: gridDips.length, lostKwh, peakV: gridDips.length ? Math.max(...gridDips.map((e) => e.volt)) : null };
  return out;
}

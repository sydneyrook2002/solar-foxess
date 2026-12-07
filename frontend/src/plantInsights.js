import { directionSentence } from './roofAngleReading.js';
// Turns raw telemetry, weather model and cleaning stats into a short ranked list of findings.
// Each finding carries a plain-language explanation (learn) so the page teaches as well as reports.
import { clippedRun } from './electricalDiagnosis.js';
import { MIN_AFTER_DAYS } from './soilingEvidence.js';
const pct = (v) => `${Math.round(v)}%`;
const kwh = (v) => `${v.toFixed(1)} kWh`;

const MODEL_NOTE_CAL = 'The "expected" value is computed from satellite-measured sunlight at your location, on a panel tilted and facing the way you configured, scaled by your plant\'s own fitted efficiency (its performance ratio).';
const MODEL_NOTE_DEFAULT = 'The "expected" value is computed from satellite-measured sunlight at your location, on a panel tilted and facing the way you configured, scaled by a typical efficiency of 78%. It is a rough guide until your plant\'s own efficiency is fitted.';

// A part of the day (e.g. "14:30–18:30") is only judged once it has finished; before that it is just "so far".
export function partStatus(p, isToday = true) {
  if (!isToday) return 'done';
  const m = /(\d+):(\d+)\D+(\d+):(\d+)/.exec(p?.window || '');
  if (!m) return 'done';
  const d = new Date(Date.now() + 19_800_000);
  return d.getUTCHours() * 60 + d.getUTCMinutes() >= Number(m[3]) * 60 + Number(m[4]) ? 'done' : 'live';
}

const MIN_PACING_HOURS = 4;

export function buildInsights({ isToday = true, date, account, flow, weather, previousWeather, match, pacing, cleaning, rows, device, soil, profile, diagnosis, lean, orient }) {
  const noise = Math.max(5, Math.round(soil?.model?.noise ?? 8));
  const out = [];
  const t = account.totals || {};
  const siteFacing = weather?.siteProfile?.facingLabel || account.siteMeta?.facingCardinal;

  const cu = diagnosis?.curtail;
  if (cu && cu.linked >= 2) {
    out.push({
      key: 'curtail', tone: cu.peakV >= (profile?.gridMax ?? 253) - 2 && (cu.linked >= 6 || cu.lostKwh >= 0.5) ? 'issue' : 'watch', rank: cu.peakV >= (profile?.gridMax ?? 253) - 2 ? 0 : 1,
      title: `High grid voltage cut your output ${cu.linked} times`,
      body: `Sudden drops followed grid voltage peaks of up to ${Math.round(cu.peakV)} V. About ${cu.lostKwh.toFixed(1)} kWh lost in this window. It looks like the grid rather than your panels, since the drops followed voltage peaks.`,
      learn: {
        what: 'When the grid voltage at your connection rises above the safe limit, the inverter reduces its power for a few minutes until the voltage falls back. On the output curve this looks like sudden dips even in full sun.',
        why: 'Around midday many rooftop plants on the same feeder export at once and push the local voltage up. Plants on the same feeder, even on opposite roofs, drop at the same minutes. That is the sign it is the grid and not shade or dust.',
        action: 'Note the times and report it to the electricity board. An installer can also check cable size and the voltage limit setting on the inverter, and a nearby plant dipping at the same time confirms it.',
      },
    });
  }
  const modelOk = !profile || (profile.lat != null && profile.facingDeg != null);
  if (profile && !profile.complete) {
    out.push({
      key: 'meta', tone: 'watch', rank: -1, cta: 'site',
      title: 'Finish your plant profile for sharper insights',
      body: `Missing: ${profile.gaps.map((g) => g.label).join(', ')}. Without it the sunlight model and the checks built on it are rough.`,
      learn: {
        what: 'Every comparison in this app starts from what your plant is: where it is, how many panels it has, which way they face and how steeply they tilt.',
        why: profile.gaps.map((g) => `Without ${g.label} we cannot give exact ${g.why}.`).join(' '),
        action: 'Open plant settings and fill the missing details. Insights that depend on them stay quiet until then.',
      },
    });
  }
  if (modelOk && weather?.available && weather.actualVsExpectedPct != null && weather.expectedAcKwh > 0.3) {
    const v = weather.actualVsExpectedPct;
    const dev = v - 100;
    const inside = Math.abs(dev) <= noise;
    const fitted = weather.calibration?.status === 'fitted';
    // Only a plant-fitted baseline can justify an 'issue'; the default 78% factor is too rough for that.
    const refPr = Number(weather.referencePrFactor); const ownPr = Number(weather.expectedPrFactor);
    // The plant's fitted efficiency already contains any permanent loss (shade, a weak string), so agreeing with it proves nothing about
    // the plant. When that baseline is far under a healthy plant's, say so instead of calling the day 'in line with the model'.
    const lowBase = fitted && refPr > 0 && ownPr > 0 && ownPr < 0.85 * refPr;
    const baseTone = dev >= -noise ? 'good' : dev >= -(noise + 12) || !fitted ? 'watch' : 'issue';
    const tone = lowBase && baseTone === 'good' ? 'watch' : baseTone;
    out.push({
      key: 'sky', tone, rank: tone === 'issue' ? 0 : 5,
      title: lowBase && inside ? `In line with its own usual level, which is only ${pct(100 * ownPr / refPr)} of a healthy plant's` : inside ? 'In line with the sunlight model' : dev > 0 ? `${pct(dev)} above the sunlight model` : `${pct(-dev)} below the sunlight model`,
      body: `${kwh(weather.actualAcKwh)} ${isToday ? 'so far ' : ''}against ${kwh(weather.expectedAcKwh)} the model expects. The model is a rough guide for this plant (about ±${noise}% day to day), so only bigger gaps mean something.${lowBase ? ` That level is this plant's own fitted ${pct(100 * ownPr)} PR; the sunlight model gives a healthy plant of this size ${pct(100 * refPr)}, so a steady loss is already built into what this plant is compared with.` : ''}`,
      learn: {
        what: `The model turns satellite-measured sunlight at your location into expected energy, using your configured panel size, direction and tilt. ${isToday ? 'So far it says' : 'It says'} ${kwh(weather.expectedAcKwh)}; the plant made ${kwh(weather.actualAcKwh)}. ${weather?.calibration?.status && !['browser-fallback', 'default'].includes(weather.calibration.status) ? MODEL_NOTE_CAL : MODEL_NOTE_DEFAULT}`,
        why: inside ? `The difference is smaller than this plant's normal day-to-day swing (about ±${noise}%), so it carries no signal either way.`
          : dev > 0 ? 'Above the model usually means the model is conservative here: satellite sunlight is averaged over an area and an hour, and it misses short bright spells when sun breaks through cloud edges. It is not evidence of anything wrong.'
            : 'Well below the model can mean shade, dust, a limiting inverter or a fault, but it can also be a satellite timing error. Treat it as a prompt to look at the checks in Electrical health, not as proof.',
        action: inside ? 'No action needed.' : dev > 0 ? 'No action needed.' : 'Check the diagnosis in Electrical health and compare with a neighbouring plant under the same sky.',
      },
    });
  }

  // Both days need real sunlight behind them: a ratio of two tiny numbers swings wildly.
  // A short early window is the least reliable stretch of the day for the satellite sunlight (low sun, cloud placed an hour off), so the day-before
  // verdict waits until the matched window spans at least 4 hours; the 'Same hours' card still shows the raw figures meanwhile.
  const matchedHours = match?.first != null && match?.last != null ? (match.last - match.first) / 3600000 : 0;
  if (pacing && matchedHours >= MIN_PACING_HOURS && pacing.yesterdayKwh > 0.2 && pacing.yesterdayExpected >= 1 && pacing.todayExpected >= 1) {
    const raw = (pacing.todayKwh / pacing.yesterdayKwh - 1) * 100;
    const weatherEffect = (pacing.todayExpected / pacing.yesterdayExpected - 1) * 100;
    const adjusted = ((pacing.todayKwh / pacing.todayExpected) / (pacing.yesterdayKwh / pacing.yesterdayExpected) - 1) * 100;
    // Under heavy overcast the satellite sunlight estimate is at its least certain (easily 20% off for a few hours),
    // so a gap against the day before is not proof of a fault. Cap it at 'watch' there.
    const overcast = Math.max(Number(weather?.meanCloudPct) || 0, Number(previousWeather?.meanCloudPct) || 0) >= 85;
    // Not reliable under heavy overcast: say so instead of raising an alarm or a false all-clear.
    // Yesterday can simply have been an unusually good day: if today is still at or above the plant's own recent norm, a small gap to it is not a fault.
    const todayPr = Number(weather?.performanceRatioPct); const normPr = Number(soil?.model?.recent);
    const aboveNorm = Number.isFinite(todayPr) && Number.isFinite(normPr) && todayPr >= normPr - 3 && adjusted > -12;
    const tone = overcast && adjusted <= -5 ? 'info' : adjusted > -5 ? 'good' : aboveNorm ? 'info' : adjusted > -12 ? 'watch' : 'issue';
    out.push({
      key: 'yesterday', tone, rank: tone === 'issue' ? 1 : 4,
      title: overcast && adjusted <= -5 ? 'Day-before comparison is not reliable when the sunlight service reports heavy cloud' : Math.abs(adjusted) < 3 ? 'Same efficiency as the day before' : adjusted > 0 ? `${pct(adjusted)} more efficient than the day before` : `${pct(-adjusted)} less efficient than the day before`,
      body: `Same hours of the day: ${raw >= 0 ? '+' : ''}${pct(raw)} energy, but the sky was ${weatherEffect >= 0 ? pct(weatherEffect) + ' brighter' : pct(-weatherEffect) + ' dimmer'}. The weather-adjusted change is the real one.${overcast && adjusted <= -5 ? ' Heavy cloud makes the sunlight estimate less certain, so treat this as a pointer, not proof.' : ''}${aboveNorm && adjusted <= -5 ? ` Today is still at or above this plant's own recent level (${pct(todayPr)} against ${pct(normPr)}), so yesterday was an unusually good day, not today a bad one.` : ''}`,
      learn: {
        what: 'Comparing two days kWh against kWh is unfair because sunshine changes. This compares the exact same clock hours on both days and then divides out how much sun each day had.',
        why: adjusted >= -5 ? 'The plant converted sunlight into power as well as it did the day before.' : 'The plant turned the same sunlight into noticeably less power than the day before. That points at the plant, not the weather.',
        action: adjusted >= -5 ? 'No action needed.' : 'Check for a new fault, a tripped string, or something shading the array that was not there yesterday.',
      },
    });
  }

  const m = modelOk ? soil?.model : null;
  const pw = soil?.peerWash;
  const ow = soil?.ownWash;
  if (ow && ow.pending) {
    out.push({
      key: 'ownwash', tone: 'info', rank: 3,
      title: `Washed on ${ow.date}: waiting for one full day to measure the gain`,
      body: `We compare whole days against ${ow.peer}, because part-days mix up the two plants' different sun angles.${isToday ? ' Check back tomorrow.' : ''}`,
      learn: { what: `${ow.peer} is close enough to share the same sky, so dividing your output by theirs cancels the weather. Before the wash your share was steady within ±${ow.noisePct.toFixed(1)}% over ${ow.beforeDays} days.`, why: 'Roofs facing different directions make their energy at different hours, so a half-finished day would give a wrong ratio. A full day is fair.', action: 'No action needed.' },
    });
  } else if (ow) {
    out.push({
      key: 'ownwash', tone: ow.clear && ow.jumpPct >= 3 ? 'good' : 'info', rank: 1,
      title: ow.clear && ow.jumpPct >= 3 ? `Your wash on ${ow.date} lifted you about ${pct(ow.jumpPct)} against ${ow.peer}` : ow.afterDays < MIN_AFTER_DAYS ? `Washed on ${ow.date}: ${ow.afterDays} of ${MIN_AFTER_DAYS} full days measured` : `No clear change yet since the ${ow.date} wash`,
      body: `Per kWp you made a steady share of ${ow.peer}'s output before the wash (within ±${ow.noisePct.toFixed(1)}% over ${ow.beforeDays} days). Over ${ow.afterDays} full day${ow.afterDays > 1 ? 's' : ''} since, it is ${ow.jumpPct >= 0 ? '+' : ''}${pct(ow.jumpPct)}.`,
      learn: {
        what: `${ow.peer} is close enough to share the same sky, so dividing your output by theirs cancels the weather. A measured jump after your wash is consistent with the energy dust was costing you.`,
        why: ow.clear ? 'No other change was logged for your plant besides the wash, so the jump most likely comes from it.' : `The change is inside the normal day-to-day wobble (about ±${ow.noisePct.toFixed(1)}%).`,
        action: ow.afterDays < 3 ? 'Check again in a few days: the figure firms up as more clear days arrive.' : 'No action needed.',
      },
    });
  }
  if (pw && pw.clear && pw.jumpPct >= 3) {
    const washedSince = ow && ow.date >= pw.date; // this plant was washed after the neighbour: the "wash yours" advice is already done
    out.push({
      key: 'wash', tone: washedSince ? 'info' : 'watch', rank: 1,
      title: `${pw.plant}'s wash lifted it ${pct(pw.jumpPct)} above yours`,
      body: `Before the wash on ${pw.date} it made ${pct(pw.beforePct)} of your per-kWp output day after day (steady within ±${pw.noisePct.toFixed(1)}%). Since then it is ${pct(pw.jumpPct)} higher against yours. That gap is consistent with the dust it removed.`,
      learn: {
        what: `Two plants close enough to share a sky should keep the same ratio from day to day. ${pw.plant} kept a steady ratio against yours for ${pw.beforeDays} days, then jumped by ${pct(pw.jumpPct)} after its wash. That jump is measured, not modelled.`,
        why: 'No other change was logged for that plant besides the wash, so the jump is consistent with the energy dust was costing it. Roof direction and local sky can differ between the two plants, so the comparison is approximate.',
        action: washedSince ? `You washed on ${ow.date}. Your own result against ${ow.peer} will be measured after ${MIN_AFTER_DAYS} full days, and that settles whether dust was costing you too.` : pw.afterDays < 3 ? `Only ${pw.afterDays} day since the wash, so treat the number as preliminary. Wash yours and log it: your own before and after will confirm it.` : 'Wash yours and log it: your own before and after will confirm the gain.',
      },
    });
  } else if (m && m.verdict === 'washed') {
    out.push({
      key: 'panels', tone: 'good', rank: 6,
      title: `Washed on ${m.washDate}, too early to judge dust`,
      body: m.lift != null ? `Performance since the wash is ${pct(m.after)} against ${pct(m.before)} in the 10 days before (${m.days} day${m.days === 1 ? '' : 's'} of data).` : `Only partial-day data since the wash${isToday ? ' so far' : ''}.`,
      learn: {
        what: 'Performance ratio (PR) is energy made divided by the energy the sunlight should give. A wash resets dust to zero, so judging starts from the wash date.',
        why: 'Dust needs a couple of weeks to build up again. If output still looks low right after a wash, the cause is not dust: look at the Electrical health checks and the plant direction and tilt settings.',
        action: 'No action needed. We start watching for dust again from the wash date.',
      },
    });
  } else if (m) {
    const t2 = m.verdict === 'likely' ? 'issue' : m.verdict === 'possible' ? 'watch' : m.verdict === 'none' ? 'good' : 'info';
    out.push({
      key: 'panels', tone: t2, rank: t2 === 'issue' ? 0 : t2 === 'watch' ? 2 : 6,
      title: m.verdict === 'likely' ? 'Dust is likely costing you energy' : m.verdict === 'possible' ? 'Possible dust build-up, cannot confirm' : m.verdict === 'none' ? 'No sign of dust yet' : 'Too early to judge dust',
      body: m.verdict === 'insufficient' ? `Only ${m.days} usable days so far. Dust shows as a slow slide over weeks.`
        : `Recent performance is ${pct(m.recent)} against ${pct(m.best)} on your best days, a ${Math.round(m.gap)}-point gap. This plant's daily figure swings about ±${Math.round(m.noise)}% on its own.`,
      learn: {
        what: 'Performance ratio (PR) is the energy your plant made divided by the energy the sunlight should have given it. Dust lowers it slowly, rain or a wash lifts it.',
        why: m.verdict === 'none' ? `The recent gap (${Math.round(m.gap || 0)} points) is inside this plant's normal day-to-day swing (about ±${Math.round(m.noise || 0)}%), so there is no evidence of dust. Absence of a signal is not proof of clean glass, because the sunlight model is only a rough baseline.`
          : m.verdict === 'insufficient' ? 'We need roughly two weeks of clear and cloudy days to separate dust from weather noise.'
            : `PR is ${Math.round(m.gap)} points under your best days, which is ${(m.gap / Math.max(m.noise, 1)).toFixed(1)} times this plant's normal swing. ${m.verdict === 'likely' ? 'That is large enough to suspect dust.' : 'That is suggestive but not conclusive, because the sunlight model is only a rough baseline.'}`,
        action: m.verdict === 'likely' ? 'Wash the panels and log it. Your own before and after, and a neighbouring plant if you compare, will show the gain.' : 'The most reliable test is a wash: log it and watch the gap against a neighbouring plant. Panels in dry weather usually need washing every 3 to 4 weeks.',
      },
    });
  }

  const tod = !modelOk ? [] : weather?.timeOfDay?.filter((p) => p.vsExpectedPct != null && p.samples >= 12 && partStatus(p, isToday) === 'done') || [];
  if (tod.length >= 2) {
    const worst = [...tod].sort((a, b) => a.vsExpectedPct - b.vsExpectedPct)[0];
    const best = [...tod].sort((a, b) => b.vsExpectedPct - a.vsExpectedPct)[0];
    const direction = siteFacing ? `Right now the array is set as: ${siteFacing}.` : 'The array direction is not set.';
    if (worst.vsExpectedPct < 85) {
      out.push({
        key: 'tod', tone: 'info', rank: 1, title: `${worst.label} produced only ${pct(worst.vsExpectedPct)} of expected`,
        body: `${worst.label} (${worst.window}) delivered ${pct(worst.vsExpectedPct)} of what the model predicted, while ${best.label.toLowerCase()} reached ${pct(best.vsExpectedPct)}. One day is not proof: a dip that repeats at the same time on several days is what points to shade.`,
        learn: {
          what: `We split the day into morning, midday and afternoon and compared real output with the model in each part. ${worst.label} was the weak one: ${f2(worst.actualAvgKw)} kW real against ${f2(worst.expectedAvgKw)} kW expected.`,
          why: 'If it happens day after day at the same hours, something is blocking the sun then: a tree, a building, a water tank, or a neighbouring roof. Shade on even one panel can pull down a whole string, so the loss is bigger than the shaded area.',
          action: 'Look at the roof at that hour for shadows. If a shadow is the cause, trimming or moving the object recovers the energy. If nothing shades the array, check the configured direction and tilt in plant settings.',
        },
      });
    } else if (best.vsExpectedPct - worst.vsExpectedPct > 40) {
      const morningStrong = /morn/i.test(best.label);
      const lean = morningStrong ? 'east' : 'west';
      const lowTilt = weather?.siteProfile?.tiltDeg != null && weather.siteProfile.tiltDeg < 10;
      out.push({
        key: 'tod', tone: 'info', rank: 4, // one day against a noisy sky model is a pointer, never a flag title: `${best.label} runs ${pct(best.vsExpectedPct - 100)} above the model, ${worst.label.toLowerCase()} does not`,
        body: `${best.label} produced ${pct(best.vsExpectedPct)} of the model's estimate while ${worst.label.toLowerCase()} produced ${pct(worst.vsExpectedPct)}. One day is not proof, but it looks like the panels lean more toward the ${lean} than configured${lowTilt ? ' (with a tilt this low the direction matters little, so a shadow or the tilt itself may matter more)' : ''}.`,
        cta: 'site',
        learn: {
          what: `The model predicts how much power the panels give in each part of the day from the sun's position and the direction and tilt you configured. ${direction} In the ${best.label.toLowerCase()} (${best.window}) the plant made ${f2(best.actualAvgKw)} kW against ${f2(best.expectedAvgKw)} kW predicted, and in the ${worst.label.toLowerCase()} ${f2(worst.actualAvgKw)} against ${f2(worst.expectedAvgKw)}.`,
          why: 'The sun is in the east in the morning and in the west in the afternoon. Panels facing east collect more early, panels facing west collect more late. When one part of the day beats the model by a wide margin and another does not, the real panels most likely face more toward the strong side than configured, or sit at a different tilt. It is not a fault: your plant is fine, the model just has the wrong direction.',
          action: 'Open plant settings, press "Change on the map" and check the arrow against the panels. The wrong side is easy to pick, so if the high edge is on the other side, turn the map 180°. A phone compass on the roof also works. A correct direction makes the expected output, performance ratio and soiling numbers across the whole app accurate.',
        },
      });
    }
  }

  // The server's soiling verdict (same-sky neighbours within 2 km, including the wash they logged) must agree with the dust card.
  const sv = soil?.server;
  if (sv?.cleanRecommended && sv.lastWashDate == null) {
    out.push({
      key: 'dustserver', tone: sv.decayFromPeakPct != null && sv.decayFromPeakPct <= -10 ? 'issue' : 'watch', rank: 0,
      title: 'Washing the panels is suggested',
      body: sv.recommendationText,
      learn: {
        what: 'Dust is judged against plants that share this sky, so cloud cancels out. A neighbour that was washed and now out-produces this plant is the strongest evidence, stronger than the sunlight model alone.',
        why: 'Part of what the neighbour gained was its own dust coming off, so only the share this plant is still down against the clean neighbour is counted as its loss.',
        action: 'Wash in the early morning or evening, not on hot glass, then log it so the app measures the recovery.',
      },
    });
  }
  // Two independent yardsticks, neighbours first: (1) the same-sky neighbours' performance ratio on the same days (cloud cancels),
  // (2) the fixed fleet reference: this plant's PR on its clear-ish days against the median of all plants (works with no neighbour).
  const fg = soil?.fleetGap;
  const nbLow0 = fg && fg.medianPct <= 85 && fg.belowDays >= Math.max(5, Math.ceil(fg.days * 0.7));
  // Server side same-day neighbour ratio works in any weather and needs only 4 full days, so a young plant can be scored too.
  const anchorVal = sv && sv.anchorDays >= 4 ? sv.vsAnchorsPct : null;
  const nbSrv = anchorVal != null && anchorVal <= 85 ? anchorVal : null;
  const nbLow = nbLow0 || nbSrv != null;
  const nbLevel = nbLow0 ? fg.medianPct : nbSrv;
  // ONE healthy-plant yardstick: the plant's fitted efficiency against what a healthy plant of this size converts (the weather model's
  // reference, on the same sunlight as the plant's own expectation, rear gain included). The server's clear-day figure rests on other
  // sunlight, so it is only a fallback for a plant with no fitted baseline of its own.
  const wOwn = Number(weather?.expectedPrFactor); const wRef = Number(weather?.referencePrFactor);
  const refValW = weather?.calibration?.status === 'fitted' && wOwn > 0 && wRef > 0 ? 100 * wOwn / wRef : null;
  const refVal = refValW ?? (sv && sv.clearDays >= 3 ? sv.vsReferencePct : null);
  const refLow = refVal != null && refVal <= 85;
  if (sv?.fleetWideLow && sv.referencePrPct != null) {
    out.push({
      key: 'fleetlow', tone: 'watch', rank: 1,
      title: 'Every plant is converting less sunlight than expected',
      body: `Even the best plants only reach ${pct(sv.referencePrPct)} performance ratio, while a sound array normally gives about 70 to 85%. Comparing plants with each other cannot show this, so a plant that matches the others is not proven healthy.`,
      learn: {
        what: 'A physical check that does not depend on any single plant: well built arrays convert about 70 to 85% of the sunlight that lands on them.',
        why: 'A fleet wide shortfall points at something shared: the sunlight data for the area, a shared setup assumption such as the tilt, heavy dust everywhere, or a long run of poor weather.',
        action: 'Check whether the plants were all last washed long ago, and compare against the production figures your inverter app reports.',
      },
    });
  }
  if (nbLow || refLow) {
    // Use the lowest credible reading; both are shown so the reader sees whether they agree.
    const level = Math.min(...[nbLow ? nbLevel : null, refLow ? refVal : null].filter((v) => v != null));
    const direction = profile?.facingLabel ? ` This roof is entered as facing ${profile.facingLabel}${profile.tiltDeg != null ? ` at ${Math.round(profile.tiltDeg)}° tilt` : ''}.` : '';
    const both = nbLow && refLow;
    // Where in the day the plant falls short is judged against ITS OWN roof's sunlight model (entered angle), never against plants that
    // face another way.
    const windows = orient?.hourProfile?.lowWindows || [];
    const leanOff = windows.length > 0;
    const afternoonStrong = leanOff && windows[0].to <= 12;   // the low hours are in the morning
    const hh = (w) => `${String(w.from).padStart(2, '0')}:00 to ${String(w.to).padStart(2, '0')}:00`;
    const cause = leanOff
      ? ` Against this roof's own sunlight model it is consistently low at ${windows.map((w) => `${hh(w)} (about ${w.medianPct}% of its usual level, low on ${w.lowDays} of ${w.days} days)`).join(' and ')}, while the rest of the day is close to normal, so the panels and inverter can deliver. ${directionSentence(orient) ? ` ${directionSentence(orient)}` : orient.angleFits ? 'A roof leaning another way would explain that, so either the direction entered in Settings is wrong or something shades it then.' : 'No roof angle explains it, so a fixed shadow at those hours is the likelier cause.'}${windows.some((w) => w.days < 8) ? ` Only ${Math.min(...windows.map((w) => w.days))} finished days are behind this so far, so it is early.` : ''}`
      : '';
    out.push({
      key: 'fleet', tone: level <= 70 ? 'issue' : 'watch', rank: 0,
      title: refVal != null ? `Making only ${pct(refVal)} of what the sunlight model gives a healthy plant of this size` : `Converting only ${pct(level)} as much of its sunlight as the plants near it`,
      body: `${nbLow0 ? `Against the plants near it, its performance ratio was ${pct(fg.medianPct)} of theirs (below 85% on ${fg.belowDays} of the last ${fg.days} full days). ` : nbSrv != null ? `On the same days it makes ${pct(nbSrv)} of what ${(sv.anchorPlants || []).join(' and ')} make from the same sky (their output measures the real sunlight on the roof), over ${sv.anchorDays} days. ` : ''}${refVal != null ? `${refValW != null ? `Its own fitted efficiency is ${pct(100 * wOwn)} PR; the sunlight model gives a healthy plant of this size ${pct(100 * wRef)} (from sunlight on the roof, cell temperature, wiring and inverter losses), so it makes ${pct(refVal)} of that. ` : `Against a healthy plant of its size in the sunlight model (${pct(sv.referencePrPct)} PR, ${sv.referenceConfidence} confidence) it makes ${pct(refVal)}. `}` : ''}${both ? 'The two agree. ' : ''}Clouds cancel out in both, so this is about this plant or its setup.${cause}`,
      learn: {
        what: `Its performance ratio (energy made against the sunlight it received) is compared two ways: with the plants that share its sky on the same days, and with a fixed reference taken from all plants on clear days.${direction} The other checks on this page compare the plant with its own normal, so a shortfall that has always been there looks normal to them. These two do not.`,
        why: 'A permanent gap this large usually means one of: the roof direction or tilt is not what is entered, a fixed shadow (look at the Shade tracker, which also checks the direction), a weak or disconnected string (compare the PV current with the others), an export limit or cap, or the panel count or size entered is wrong.',
        action: leanOff ? `Stand on the roof with a phone compass and note the real direction and slope, then look ${afternoonStrong ? 'east' : 'west'} for trees, tanks or walls that shade the panels ${afternoonStrong ? 'before' : 'after'} midday. If the direction differs from Settings, correct it and the expected output will follow. Then check the Shade tracker's roof-direction line.` : 'Open the Shade tracker and read its roof-direction line. Then check on the roof: compass direction and slope, anything shading the panels in the morning, and the panel count. Compare the PV1 current and voltage of this plant with another plant at the same hour in Compare, and ask the installer whether an export limit is set.',
      },
    });
  }
  const lowWins = orient?.hourProfile?.lowWindows || [];
  if (lowWins.length) {
    const hh = (w) => `${String(w.from).padStart(2, '0')}:00 to ${String(w.to).padStart(2, '0')}:00`;
    const morning = lowWins[0].to <= 12;
    // The entered tilt may simply be too flat: a much steeper tilt that clearly fits better is a rival to a fixed shadow.
    const steeperFits = !!(orient.entered && orient.best && orient.best.tiltDeg - orient.entered.tiltDeg >= 15 && orient.entered.rms - orient.best.rms >= 0.04);
    const unverifiedSite = account?.siteSource === 'community' || account?.dcSource === 'community';
    out.push({
      key: 'roofdir', tone: 'watch', rank: 1,
      title: directionSentence(orient) ? `${lowWins.map(hh).join(' and ')} is low, but other hours are far above the model: the roof angle may be wrong` : `${lowWins.map(hh).join(' and ')} runs below the sunlight model on most days`,
      body: `Against the sunlight model for this roof as entered in Settings, ${lowWins.map((w) => `${hh(w)} makes about ${w.medianPct}% of this plant's usual level (low on ${w.lowDays} of ${w.days} days)`).join(' and ')}. A dip that comes at the same hours every day is not cloud. ${directionSentence(orient) ? directionSentence(orient) : steeperFits ? `A roof steeper than the ${Math.round(orient.entered.tiltDeg)}° entered would give the same slide (the output fits best at ${Math.round(orient.best.tiltDeg)}°, ${Math.round(100 * (1 - orient.best.rms / orient.entered.rms))}% closer than as entered), so shade is only one of two explanations${unverifiedSite ? ', and the roof details came from another user' : ''}. Check the real slope before blaming a shadow.` : orient.angleFits ? 'A roof leaning another way would explain it, so either the direction entered is wrong or something shades it then.' : 'No roof angle explains it, so a fixed shadow at those hours is the likelier cause.'}${lowWins.some((w) => w.days < 8) ? ` Only ${Math.min(...lowWins.map((w) => w.days))} finished days are behind this so far, so it is early.` : ''}`,
      learn: {
        what: 'Every hour of the day is compared with what the sunlight model says this roof should give at that hour, on all of its finished days, in any weather. Other plants are not used: roofs that face another way follow a different shape.',
        why: 'The rest of the day is close to normal, so the panels, strings and inverter can deliver. A shadow can only lower output, so the usual causes are a fixed shadow at those hours or a roof direction or tilt that differs from Settings.',
        action: `Look ${morning ? 'east' : 'west'} at that hour for trees, tanks or walls, and check the roof's real compass direction and slope against Settings.`,
      },
    });
  }
  const sc = soil?.sunCheck;
  if (sc && sc.reliableDaysPct != null) {
    const low = sc.reliableDaysPct < 60;
    out.push({
      key: 'sunlightdata', tone: 'info', rank: 8,
      title: low ? `Sunlight data is uncertain on ${100 - sc.reliableDaysPct}% of recent days` : `Sunlight data agrees across sources on ${sc.reliableDaysPct}% of recent days`,
      body: `Satellite, ECMWF and ICON sunlight totals were compared for the last ${sc.days} days. On the days they disagree by more than 15% (usually patchy cloud) a model based verdict is a weaker guide, so read those days against the neighbouring plants instead.${sc.nasaVsSatellitePct != null ? ` NASA POWER, a coarse 50 km check, reads about ${pct(sc.nasaVsSatellitePct)} of the satellite figure.` : ''}`,
      learn: {
        what: 'Three independent sunlight estimates are compared each day. When they agree, the model is a good yardstick. When they split, the true sunlight is uncertain.',
        why: 'Single day verdicts on cloudy, patchy days rest on sunlight that nobody can pin down. Comparisons with plants under the same sky do not have this problem.',
        action: 'Nothing to do. Trust the same-sky comparisons first on cloudy days.',
      },
    });
  }
  const pp = (soil?.peerPace || [])[0];
  if (pp) {
    const dev = pp.devPct;
    const tone = !pp.clear ? 'good' : dev <= -4 ? 'issue' : 'watch';
    out.push({
      key: 'peer', tone: tone === 'watch' && dev > 0 ? 'good' : tone, rank: pp.clear && dev < 0 ? 0 : 5,
      title: !pp.clear ? `Tracking ${pp.plant} as usual` : dev < 0 ? `${pct(-dev)} behind ${pp.plant} compared with normal` : `${pct(dev)} ahead of ${pp.plant} compared with normal`,
      body: `Per kWp you normally make ${pct(pp.usualPct)} of ${pp.plant}'s output (steady within ±${pp.noisePct.toFixed(1)}% over ${pp.days} days). Over the last ${pp.recentDays || 3} days that ratio ${pp.clear ? (dev < 0 ? 'slipped' : 'rose') : 'held'}.`,
      learn: {
        what: `Both plants are close enough to share a sky, so cloud and sunshine cancel out when you divide one by the other. This is a measured comparison with no weather model involved. Your usual ratio to ${pp.plant} is ${pct(pp.usualPct)}.`,
        why: pp.clear ? (dev < 0 ? 'When your share drops while theirs holds, something changed on your side: dust, a new shadow, a string or the inverter. It could also be a short outage that hit only one of you.' : 'A rise usually means they lost output (dust, shade, outage) or you just cleaned.') : `The change is inside the normal day-to-day wobble (about ±${pp.noisePct.toFixed(1)}%), so nothing stands out.`,
        action: pp.clear && dev < 0 ? 'Check the diagnosis in Electrical health, then look at the panels and inverter.' : 'No action needed.',
      },
    });
  }
  if (profile?.panels && profile.watts && profile.kwp) {
    const sum = (profile.panels * profile.watts) / 1000;
    if (Math.abs(sum / profile.kwp - 1) > 0.05) out.push({ key: 'cap2', tone: 'watch', rank: 3, cta: 'site', title: 'Panel size does not add up', body: `${profile.panels} × ${profile.watts} W is ${sum.toFixed(2)} kWp but the plant is set to ${profile.kwp} kWp.`, learn: { what: 'Yield per kWp and expected output both scale with the array size.', why: 'If the two numbers disagree, every percentage in the app is off by the same amount.', action: 'Correct the panel count, wattage or capacity in plant settings.' } });
  }
  if (profile?.dcAcRatio && profile.kwp && profile.acKw) {
    const o = profile.orientation?.(date || new Date(Date.now() + 19_800_000).toISOString().slice(0, 10));
    const yr = profile.annualOrientationPct;
    out.push({
      key: 'site', tone: 'info', rank: 7,
      title: `${profile.panels ? `${profile.panels} panels` : `${profile.kwp} kWp`} on a ${profile.acKw} kW inverter${o ? `, ${pct(o.relativePct)} of an ideal angle ${isToday ? 'today' : 'on this day'}` : ''}`,
      body: `The array is ${pct(profile.dcAcRatio * 100)} of the inverter's size${profile.dcAcRatio < 0.9 ? `, so it will almost never clip and has room for about ${(profile.acKw * 1.1 - profile.kwp).toFixed(1)} kWp more` : profile.dcAcRatio > 1.3 ? ', so it will clip on bright days' : ''}.${o && profile.facingLabel ? ` Facing ${profile.facingLabel} at ${Math.round(profile.tiltDeg)}° tilt collects ${pct(o.relativePct)} of what a south-facing panel at your latitude would ${isToday ? 'today' : 'on this day'}${yr ? ` and about ${pct(yr)} over a year` : ''}.` : ''}`,
      learn: {
        what: 'These come from your plant settings and the sun\'s path over your location, not from readings.',
        why: `${profile.tiltDeg != null && profile.tiltDeg < 15 ? 'With a flat tilt, direction matters little, so a north-east roof costs less than you might expect. ' : ''}A fixed panel collects most when it faces the equator at a tilt close to your latitude. How far yours is from that explains part of any gap to the model.`,
        action: 'Nothing to do. This is the context behind the numbers elsewhere on the page.',
      },
    });
  }

  const rated = Number(device?.detail?.capacity);
  const peak = rows?.length ? rows.filter((r) => (isToday || !date ? r.timestamp > Date.now() - 36 * 3_600_000 : r.timestamp >= Date.parse(`${date}T00:00:00+05:30`) && r.timestamp < Date.parse(`${date}T00:00:00+05:30`) + 86_400_000)).reduce((m, r) => Math.max(m, r.generationPower || 0), 0) : 0;
  const dayStart = date ? Date.parse(`${date}T00:00:00+05:30`) : null;
  const clip = clippedRun(rows || [], dayStart ?? Date.now() - 24 * 3_600_000, (dayStart ?? Date.now() - 24 * 3_600_000) + 86_400_000, rated);
  if (clip) {
    out.push({
      key: 'clip', tone: 'watch', rank: 3, title: 'Inverter reached its limit',
      body: `Output stayed flat near ${clip.peak.toFixed(2)} kW, the inverter's ${rated} kW rating, for ${clip.samples} readings in a row. Extra sun above that is wasted.`,
      learn: {
        what: 'An inverter can only push out its rated power. If the panels could give more, the inverter holds the output flat. That flat top is called clipping.',
        why: 'Occasional clipping on the sunniest hour is normal and cheap. Frequent clipping means the array is larger than the inverter suits.',
        action: 'No action unless this happens for hours every sunny day.',
      },
    });
  }

  if (isToday && flow?.efficiency != null && flow.pv > 2 && flow.efficiency < 90) {
    out.push({ key: 'conv', tone: 'watch', rank: 2, title: `Inverter converting at ${pct(flow.efficiency)}`, body: 'DC to AC conversion is below the usual 94 to 98%. Check inverter temperature and ventilation.',
      learn: { what: 'The inverter turns the panels\' DC power into AC for your home. Some energy is always lost as heat.', why: 'Below about 94% the unit is losing more than normal, often because it is hot or running outside its best range.', action: 'Check airflow and direct sun on the inverter, and compare the inverter temperature trend.' } });
  }
  if (isToday && Number(t.invTemp) >= 70) out.push({ key: 'temp', tone: 'watch', rank: 2, title: `Inverter running hot (${Math.round(t.invTemp)}°C)`, body: 'Sustained heat reduces output. Check ventilation and direct sun on the unit.',
    learn: { what: 'Inverters protect themselves by cutting power when they get too hot.', why: 'Heat usually comes from poor ventilation, direct afternoon sun on the casing, or dust on the cooling fins.', action: 'Give it shade and airflow. If it keeps happening, ask an installer to check the fan and fins.' } });
  if (isToday && Number(t.rVolt) > (profile?.gridMax ?? 253) - 3) out.push({ key: 'volt', tone: 'watch', rank: 0, title: `Grid voltage high (${Math.round(t.rVolt)} V)`, body: 'The inverter may curtail or trip above its voltage limit.',
    learn: { what: `Your inverter must stay below the grid voltage limit (about ${profile?.gridMax ?? 253} V here). Above it, the inverter reduces power or switches off to protect the grid.`, why: 'High voltage at midday is common when many neighbours export at once.', action: 'If output drops while voltage is high, tell your electricity board; an installer can also adjust cable size or tap settings.' } });
  if (isToday && Number(t.faultCount) > 0) out.push({ key: 'fault', tone: 'issue', rank: 0, title: `${t.faultCount} active fault${t.faultCount > 1 ? 's' : ''}`, body: 'Open the inverter app for the fault code.',
    learn: { what: 'The inverter has reported a fault to FoxCloud.', why: 'Faults can be grid problems (voltage, frequency), insulation or hardware issues.', action: 'Note the fault code and time, then contact your installer if it repeats.' } });
  if (account.dcCapacitySource === 'foxcloud') out.push({ key: 'cap', tone: 'info', rank: 6, title: 'Panel size is unverified', body: 'Capacity comes from FoxCloud. Set the real panel count and wattage so yield and expected output are exact.', cta: 'site',
    learn: { what: 'Yield per kWp and expected output both depend on how many panels you have and their wattage.', why: 'FoxCloud\'s recorded capacity is whatever the installer typed in and is often rounded or wrong.', action: 'Enter panel count and wattage in plant settings.' } });

  if (!out.length) out.push({ key: 'wait', tone: 'info', rank: 9, title: 'Waiting for more data', body: 'Insights appear once the plant has produced for a while.', learn: { what: 'Insights compare real output with measured sunlight, which needs a few hours of generation.', why: 'Early in the morning there is not enough data to judge.', action: 'Check back later today.' } });
  return out.sort((a, b) => a.rank - b.rank);
}

const f2 = (v) => (v == null ? '–' : Number(v).toFixed(2));

export function verdict(insights, diagnosis = []) {
  // The header must agree with the 'Where to look' card, so the electrical diagnosis counts too.
  const dTone = (diagnosis || []).some((d) => d.tone === 'issue') ? 'issue' : (diagnosis || []).some((d) => d.tone === 'watch') ? 'watch' : null;
  const why = (tone) => (diagnosis || []).find((d) => d.tone === tone)?.title || insights.find((i) => i.tone === tone)?.title || null;
  if (dTone === 'issue') return { tone: 'issue', text: 'Needs attention', reason: why('issue') };
  // Nothing to judge is not the same as running well.
  if (!insights.some((i) => ['good', 'watch', 'issue'].includes(i.tone))) return { tone: 'info', text: 'Not enough data yet' };
  if (insights.some((i) => i.tone === 'issue')) return { tone: 'issue', text: 'Needs attention', reason: why('issue') };
  if (dTone === 'watch' || insights.some((i) => i.tone === 'watch')) return { tone: 'watch', text: 'Worth a look', reason: why('watch') };
  return { tone: 'good', text: 'Running well' };
}

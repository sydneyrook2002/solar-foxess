import { conversionRatio, nonnegative } from './diagnosticReadings.js';
import { readingNumber } from './insights.js';

export const hasDisplayedPower = (value) => value >= 0.005;

export function powerFlowReadings(device, history = []) {
  const metrics = device.metricMap || {};
  const read = (field) => readingNumber(metrics[field]?.value);
  const observed = (field) => Math.abs(read(field)) > 0 || history.some((row) => Math.abs(row[field]) > 0);
  const pv = nonnegative(read('pvPower'));
  const ac = nonnegative(read('generationPower'));
  const batteryFree = device.hasBattery === false && Array.isArray(device.detail?.batteryList) && !device.detail.batteryList.length;
  const efficiency = conversionRatio({ pvPower: pv, generationPower: ac }, batteryFree);
  const phases = ['R', 'S', 'T'].flatMap((phase) => {
    const volts = read(phase + 'Volt');
    const frequency = read(phase + 'Freq');
    return volts > 0 || frequency > 0 ? [{ phase, volts: volts > 0 ? volts : null, frequency: frequency > 0 ? frequency : null }] : [];
  });
  // Some inverters report AC output as feed-in without an independent meter.
  const meterObserved = observed('meterPower') || observed('gridConsumptionPower');
  const reportedFeedin = nonnegative(read('feedinPower'));
  const gridIn = meterObserved ? nonnegative(read('gridConsumptionPower')) : null;
  const gridOut = meterObserved ? reportedFeedin : null;
  const reportedLoad = observed('loadsPower') ? nonnegative(read('loadsPower')) : null;
  const standaloneSolar = batteryFree && device.detail?.thirdPartyGen === false;
  const balancedLoad = standaloneSolar && ac !== null && gridIn !== null && gridOut !== null && (gridIn > 0 || gridOut > 0)
    ? nonnegative(ac + gridIn - gridOut) : null;
  const load = reportedLoad ?? balancedLoad;
  const charge = nonnegative(read('SoC'));
  return {
    pv, ac, efficiency, phases, gridIn, gridOut, meterObserved, reportedFeedin, load,
    lossW: efficiency !== null ? Math.round((pv - ac) * 1000) : null,
    loadEstimated: reportedLoad === null && balancedLoad !== null,
    charge: charge !== null && (device.hasBattery === true || device.detail?.batteryList?.length > 0) ? charge : null,
    dayEnergy: nonnegative(device.generation?.today),
  };
}

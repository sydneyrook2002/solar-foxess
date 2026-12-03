import { useState } from 'react';
import { Activity, BatteryCharging, Cpu, Gauge, Server, Sun, Thermometer, UtilityPole, Wifi } from 'lucide-react';
import { nonnegative, runningState } from '../diagnosticReadings';
import { readingNumber } from '../insights';

const headings = {
  solar: ['PV strings', Sun],
  grid: ['AC & grid', UtilityPole],
  thermal: ['Thermal', Thermometer],
  battery: ['Battery', BatteryCharging],
  inverter: ['Inverter', Cpu],
  other: ['Additional sensors', Gauge],
};

const fieldNames = {
  invTemperation: ['thermal', 'Inverter'],
  boostTemperation: ['thermal', 'Boost circuit'],
  ambientTemperation: ['thermal', 'Ambient sensor'],
  chargeTemperature: ['thermal', 'Charging module'],
  dspTemperature: ['thermal', 'DSP'],
  PowerFactor: ['grid', 'Power factor'],
  ReactivePower: ['grid', 'Reactive power'],
  meterPower: ['grid', 'Meter active power'],
  meterPower2: ['grid', 'Second meter active power'],
  SoC: ['battery', 'State of charge'],
  SOH: ['battery', 'State of health'],
};

const kindNames = { Volt: 'voltage', Current: 'current', Freq: 'frequency', Power: 'power' };
const displayedElsewhere = new Set([
  'pvPower',
  'generationPower',
  'loadsPower',
  'gridConsumptionPower',
  'currentFault',
  'currentFaultCount',
  'feedinPower',
  'generation',
  'todayYield',
  'runningState',
]);

function identify(key, item, phases, strings) {
  if (fieldNames[key]) return fieldNames[key];
  const string = key.match(/^pv(\d+)(Volt|Current|Power)$/);
  if (string) return ['solar', strings.length > 1 ? `PV${string[1]} ${kindNames[string[2]]}` : kindNames[string[2]]];
  const phase = key.match(/^([RST])(Volt|Current|Freq|Power)$/);
  if (phase) return ['grid', phases > 1 ? `Phase ${phase[1]} ${kindNames[phase[2]]}` : kindNames[phase[2]]];
  if (/^bat|^invBat/.test(key)) return ['battery', item.name || 'Battery measurement'];
  return ['other', item.name || 'Additional sensor'];
}

function number(value) {
  return value.toLocaleString('en-IN', { maximumFractionDigits: 2 });
}

export default function LatestReadings({ account, device }) {
  const [tab, setTab] = useState('sensors');
  const metrics = device.metricMap || {};
  const detail = device.detail || {};
  const plant = account?.plant || {};
  const logger = account?.modules?.[0] || null;
  const quota = account?.apiQuota || null;

  const read = (key) => readingNumber(metrics[key]?.value);
  const phases = ['R', 'S', 'T'].filter((phase) => read(phase + 'Volt') > 0 || read(phase + 'Freq') > 0);
  const activeStrings = [
    ...new Set(
      Object.keys(metrics)
        .filter((key) => /^pv\d+(Volt|Current|Power)$/.test(key) && read(key) > 0)
        .map((key) => key.match(/^pv\d+/)[0])
    ),
  ];

  const groups = Object.fromEntries(Object.keys(headings).map((key) => [key, []]));
  for (const [key, item] of Object.entries(metrics)) {
    if (displayedElsewhere.has(key)) continue;
    const value = readingNumber(item.value);
    const string = key.match(/^pv\d+/)?.[0];
    if (value === null || (value === 0 && !activeStrings.includes(string))) continue;
    const [group, label] = identify(key, item, phases.length, activeStrings);
    groups[group].push({ key, label, value: number(value), unit: item.unit?.replace('℃', '°C') });
  }

  const faults = nonnegative(metrics.currentFaultCount?.value);
  if (faults > 0) groups.inverter.push({ key: 'faults', label: 'Active faults', value: number(faults) });
  const code = read('currentFault');
  if (code > 0) groups.inverter.push({ key: 'fault-code', label: 'Reported fault code', value: number(code) });
  const state = read('runningState');
  const vendorState = state === null ? null : runningState(state);
  if (vendorState && vendorState !== 'Unrecognized state') {
    groups.inverter.push({ key: 'state', label: 'Running state', value: vendorState });
  }

  const dcKwp = Number(account?.dcCapacityKwp || plant?.capacityKwp || 0);
  const acKw = Number(detail?.capacity || 0);
  const dcAc = dcKwp > 0 && acKw > 0 ? dcKwp / acKw : null;

  const passportRows = [
    ['Inverter', `${detail.deviceType || device.deviceType || '-'} ${detail.productType ? `(${detail.productType})` : ''}`],
    ['Serial number', device.deviceSN || '-'],
    ['Rated capacity', [dcKwp > 0 && `${number(dcKwp)} kWp DC`, acKw > 0 && `${number(acKw)} kW AC`, dcAc && `DC:AC ${number(dcAc)}`].filter(Boolean).join(' · ') || '-'],
    ['Firmware (M/S/Mgr)', `${detail.masterVersion || '-'} / ${detail.slaveVersion || '-'} / ${detail.managerVersion || '-'}`],
    ['Data logger', logger ? `${logger.moduleSN || '-'} · v${logger.softVersion || '-'}${logger.signal != null ? ` · Signal ${logger.signal}%` : ''}` : device.moduleSN || '-'],
    ['Commissioned', plant.createDate ? plant.createDate.slice(0, 10) : '-'],
    ['Daily API quota', quota ? `${quota.remaining.toLocaleString('en-IN')} / ${quota.total.toLocaleString('en-IN')} left` : '-'],
  ];

  const feedin = nonnegative(metrics.feedinPower?.value);
  const ac = nonnegative(metrics.generationPower?.value);
  const reportedFeedinMatchesOutput = feedin > 0 && ac !== null && Math.abs(feedin - ac) < 0.001;

  return (
    <section className="sp-card sp-readings-card" id="latest-readings" aria-label="Latest electrical readings and hardware passport">
      <div className="sp-readings-head">
        <h2>
          {tab === 'sensors' ? <Activity size={17} aria-hidden="true" /> : <Server size={17} aria-hidden="true" />}
          {tab === 'sensors' ? 'Live electrical readings' : 'Hardware & API passport'}
        </h2>
        <div className="sp-seg-tabs" role="tablist" aria-label="Reading view">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'sensors'}
            onClick={() => setTab('sensors')}
          >
            Sensors
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'passport'}
            onClick={() => setTab('passport')}
          >
            Hardware
          </button>
        </div>
      </div>

      {tab === 'sensors' ? (
        <div className="sp-sensor-groups">
          {Object.entries(groups)
            .filter(([, items]) => items.length > 0)
            .map(([group, items]) => {
              const [label, Icon] = headings[group];
              const groupTitle = group === 'solar' && activeStrings.length === 1 ? `${activeStrings[0].toUpperCase()} string` : label;
              return (
                <div className={`sp-sensor-group sp-sg-${group}`} key={group}>
                  <h3>
                    <Icon size={14} aria-hidden="true" />
                    <span>{groupTitle}</span>
                  </h3>
                  <dl>
                    {items.map((reading) => (
                      <div key={reading.key}>
                        <dt>{reading.label}</dt>
                        <dd>
                          {reading.value}
                          {reading.unit && <small> {reading.unit}</small>}
                        </dd>
                      </div>
                    ))}
                  </dl>
                </div>
              );
            })}
          {reportedFeedinMatchesOutput && (
            <p className="sp-sensor-note">
              FoxESS reports {number(feedin)} kW as feed-in, matching inverter AC output (no separate CT meter detected).
            </p>
          )}
        </div>
      ) : (
        <dl className="sp-passport-list">
          {passportRows.map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
          {logger && (
            <div className="sp-passport-signal">
              <dt>
                <Wifi size={13} aria-hidden="true" /> Logger signal
              </dt>
              <dd>{logger.signal != null ? `${logger.signal}% (${logger.status === 1 ? 'Online' : 'Offline'})` : '-'}</dd>
            </div>
          )}
        </dl>
      )}
    </section>
  );
}

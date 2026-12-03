import { Activity, ArrowDownRight, ArrowUpRight, Clock3, Cpu, Thermometer, UtilityPole } from 'lucide-react';
import { formatSolarClock } from '../solarTime';

const format = (value, maximumFractionDigits = 2) => value.toLocaleString('en-IN', { maximumFractionDigits });

export function MorningComparison({ match }) {
  if (!match) return null;
  const max = Math.max(match.todayKwh, match.yesterdayKwh, .001);
  const gapInHundredths = Math.round(match.todayKwh * 100) - Math.round(match.yesterdayKwh * 100);
  const bars = [['Today', match.todayKwh], ['Yesterday', match.yesterdayKwh]];
  const status = gapInHundredths === 0 ? 'About even with yesterday'
    : `${format(Math.abs(gapInHundredths) / 100)} kWh ${gapInHundredths < 0 ? 'behind' : 'ahead of'} yesterday`;
  return (
    <section className="morning-comparison" aria-label="Today and yesterday at the same time">
      <div>
        <span className="matched-time"><Clock3 size={15} aria-hidden="true" /> {`${formatSolarClock(match.first)} to ${formatSolarClock(match.last)} IST`}</span>
        <h2>{status}</h2>
        <p>Estimated AC energy across {match.intervals} of {match.possible} adjacent intervals available today.</p>
      </div>
      <dl className="matched-energy-bars">
        {bars.map(([label, value]) => <div key={label}>
          <dt>{label}</dt>
          <dd><span className="energy-track" aria-hidden="true"><span style={{ width: `${value / max * 100}%` }} /></span><strong>{format(value)} kWh</strong></dd>
        </div>)}
      </dl>
    </section>
  );
}

export default function PlantFindings({ model, guide, onInspect, onFaults }) {
  const { grid, peakAC, peakTemperature, largestDrop } = model;
  const hasData = grid || peakAC || peakTemperature;
  if (!hasData) return null;
  let dropFinding;
  if (largestDrop) {
    dropFinding = largestDrop.dcDrop === null ? 'PV input is missing at one of the samples.'
      : largestDrop.dcDrop >= .25 ? `PV input also fell by ${format(largestDrop.dcDrop)} kW. The drop was visible on the DC side.`
        : Math.abs(largestDrop.dcDrop) <= .15 && largestDrop.priorPV >= .2
          ? 'PV input held. Grid readings and fault history can help explain the AC drop.'
          : 'PV input also changed. The source is unresolved.';
  }
  return (
    <aside className="findings-panel" aria-label="Electrical findings">
      <h2>What the readings show</h2>
      {largestDrop ? <div className="finding-item finding-power">
        <ArrowDownRight size={19} aria-hidden="true" />
        <div><h3>{format(largestDrop.acDrop)} kW AC drop</h3><p>{dropFinding}</p>
          <button type="button" onClick={() => onInspect('ac', largestDrop.row.timestamp)}>Inspect {formatSolarClock(largestDrop.row.timestamp)} <ArrowUpRight size={13} /></button>
        </div>
      </div> : peakAC && <div className="finding-item finding-power">
        <Activity size={19} aria-hidden="true" />
        <div><h3>{format(peakAC.value)} kW peak AC</h3><p>No drop of 0.25 kW or more between adjacent readings in this window.</p>
          <button type="button" onClick={() => onInspect('ac', peakAC.row.timestamp)}>Inspect peak <ArrowUpRight size={13} /></button>
        </div>
      </div>}
      {grid && <div className="finding-item finding-grid">
        <UtilityPole size={19} aria-hidden="true" />
        <div><h3>{format(grid.peak.value, 1)} V grid peak</h3>
          <p>Phase {grid.phase} had {grid.count} of {grid.samples} readings at or above the {guide} V analysis guide.</p>
          <button type="button" onClick={() => onInspect('grid', grid.peak.row.timestamp)}>Inspect voltage <ArrowUpRight size={13} /></button>
        </div>
      </div>}
      {peakTemperature && <div className="finding-item finding-temperature">
        <Thermometer size={19} aria-hidden="true" />
        <div><h3>{format(peakTemperature.value, 1)} °C inverter peak</h3>
          <p>Compare temperature and output at {formatSolarClock(peakTemperature.row.timestamp)}.</p>
          <button type="button" onClick={() => onInspect('thermal', peakTemperature.row.timestamp)}>Inspect temperature <ArrowUpRight size={13} /></button>
        </div>
      </div>}
      {onFaults && <button type="button" className="finding-fault-action" onClick={onFaults}><Cpu size={16} aria-hidden="true" /> Check inverter fault history</button>}
    </aside>
  );
}

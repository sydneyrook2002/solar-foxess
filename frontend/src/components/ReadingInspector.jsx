import { ChevronLeft, ChevronRight } from 'lucide-react';
import { formatSolarTime } from '../solarTime';

export default function ReadingInspector({ timestamp, readings, previous, next, label = 'Selected reading' }) {
  if (!Number.isFinite(timestamp)) return null;
  return (
    <div className="reading-inspector">
      <div className="reading-inspector-header">
        <div aria-live="polite">
          <span>{label}</span>
          <strong>{formatSolarTime(timestamp)} IST</strong>
        </div>
        {(previous || next) && (
          <div className="reading-stepper">
            <button className="solar-icon" disabled={!previous} onClick={previous} aria-label="Previous reading"><ChevronLeft size={19} /></button>
            <button className="solar-icon" disabled={!next} onClick={next} aria-label="Next reading"><ChevronRight size={19} /></button>
          </div>
        )}
      </div>
      <dl className="reading-values">
        {readings.map(({ label: name, value, unit }) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}{unit && <small>{unit}</small>}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

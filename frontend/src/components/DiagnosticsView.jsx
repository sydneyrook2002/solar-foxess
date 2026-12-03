import { useEffect, useMemo, useState } from 'react';
import { Download, SlidersHorizontal } from 'lucide-react';
import { getDiagnostics, getExportUrl } from '../api';
import { toSolarDatetimeInput } from '../solarTime';
import ComparisonInvestigation from './ComparisonInvestigation';

const PERIODS = {
  recent: 'Since yesterday',
  today: 'Today',
  yesterday: 'Yesterday',
  '24h': 'Last 24 hours',
  '48h': 'Last 48 hours',
  '72h': 'Last 3 days',
  '168h': 'Last 7 days',
  custom: 'Custom dates',
};
const HOUR = 3_600_000;

function rangeFor(period) {
  const now = new Date();
  const yesterday = toSolarDatetimeInput(new Date(now.getTime() - 24 * HOUR)).slice(0, 10);
  const nowInput = toSolarDatetimeInput(now);
  if (period === 'recent') return [yesterday + 'T00:00', nowInput];
  if (period === 'today') return [nowInput.slice(0, 10) + 'T00:00', nowInput];
  if (period === 'yesterday') return [yesterday + 'T00:00', yesterday + 'T23:59'];
  return [toSolarDatetimeInput(new Date(now.getTime() - Number.parseInt(period, 10) * HOUR)), nowInput];
}

export default function DiagnosticsView({
  accounts,
  plantControls,
  settings,
  active,
  dataVersion,
  onSelectAccount,
}) {
  const [period, setPeriod] = useState('recent');
  const [customRange, setCustomRange] = useState(() => rangeFor('recent'));
  const [preferredReference, setReference] = useState('');
  const [guideInput, setGuideInput] = useState('245');
  const [guide, setGuide] = useState(245);
  const [result, setResult] = useState(null);
  const accountKey = JSON.stringify(accounts.map((account) => account.id));
  const referenceId = accounts.find((account) => account.id === preferredReference)?.id || accounts[0]?.id;
  const [startDate, endDate] = useMemo(
    () => (period === 'custom' ? customRange : rangeFor(period)),
    [period, customRange, dataVersion]
  );
  const queryKey = JSON.stringify([accountKey, referenceId, period, period === 'custom' ? customRange : null, guide]);
  const current = result?.key === queryKey ? result : null;
  const validRange = startDate && endDate && startDate < endDate;

  useEffect(() => {
    if (!active || !validRange) return;
    let cancelled = false;
    getDiagnostics({ startDate, endDate, referenceId, accountIds: JSON.parse(accountKey), voltThreshold: guide })
      .then((diag) => {
        if (!cancelled) setResult({ key: queryKey, diag });
      })
      .catch(() => {
        if (!cancelled) setResult({ key: queryKey, error: true });
      });
    return () => {
      cancelled = true;
    };
  }, [accountKey, active, endDate, guide, queryKey, referenceId, startDate, validRange]);

  return (
    <div className="solar-view">
      <section className="sp-card sp-cmp-toolbar" aria-label="Comparison configuration">
        {plantControls}
        <div className="sp-cmp-quick-row">
          <div className="plant-day-switch" aria-label="Quick comparison windows">
            {[
              ['today', 'Today'],
              ['recent', 'Since yesterday'],
              ['72h', '3 days'],
              ['168h', '7 days'],
            ].map(([id, lbl]) => (
              <button
                type="button"
                key={id}
                aria-pressed={period === id}
                onClick={() => setPeriod(id)}
              >
                {lbl}
              </button>
            ))}
          </div>
          {period === '168h' && (
            <span className="sp-pill sp-pill-cyan">7-day multi-plant forensics active</span>
          )}
          {validRange && accounts.length > 0 && (
            <div className="sp-flow-badges" aria-label="Export comparison data">
              <a
                className="solar-button"
                href={getExportUrl('csv', {
                  startDate,
                  endDate,
                  referenceId,
                  accountIds: JSON.parse(accountKey),
                  voltThreshold: guide,
                })}
              >
                <Download size={14} aria-hidden="true" /> Export CSV
              </a>
              <a
                className="solar-button"
                href={getExportUrl('json', {
                  startDate,
                  endDate,
                  referenceId,
                  accountIds: JSON.parse(accountKey),
                  voltThreshold: guide,
                })}
              >
                <Download size={14} aria-hidden="true" /> Export JSON
              </a>
            </div>
          )}
        </div>
        <div className="sp-cmp-fields">
          <label className="solar-field" htmlFor="cmp-period">
            <span><SlidersHorizontal size={12} aria-hidden="true" /> Period</span>
            <select
              id="cmp-period"
              name="comparePeriod"
              value={period}
              onChange={(event) => {
                if (event.target.value === 'custom') setCustomRange([startDate, endDate]);
                setPeriod(event.target.value);
              }}
            >
              {Object.entries(PERIODS).map(([id, label]) => (
                <option key={id} value={id}>{label}</option>
              ))}
            </select>
          </label>
          <label className="solar-field" htmlFor="cmp-reference">
            Reference baseline
            <select
              id="cmp-reference"
              name="referencePlant"
              value={referenceId}
              onChange={(event) => setReference(event.target.value)}
            >
              {accounts.map(({ id, name }) => (
                <option value={id} key={id}>{name}</option>
              ))}
            </select>
          </label>
          {period === 'custom' && (
            <>
              <label className="solar-field" htmlFor="cmp-start">
                Start (IST)
                <input
                  id="cmp-start"
                  name="compareStart"
                  type="datetime-local"
                  value={startDate}
                  onChange={(event) => setCustomRange([event.target.value, endDate])}
                />
              </label>
              <label className="solar-field" htmlFor="cmp-end">
                End (IST)
                <input
                  id="cmp-end"
                  name="compareEnd"
                  type="datetime-local"
                  value={endDate}
                  onChange={(event) => setCustomRange([startDate, event.target.value])}
                />
              </label>
            </>
          )}
          <label className="solar-field" htmlFor="cmp-guide">
            Grid high guide (V)
            <input
              id="cmp-guide"
              name="voltageGuide"
              type="number"
              min={100}
              max={500}
              value={guideInput}
              onChange={(event) => setGuideInput(event.target.value)}
              onBlur={() => {
                const voltage = Number(guideInput);
                if (voltage >= 100 && voltage <= 500) setGuide(voltage);
                else setGuideInput(String(guide));
              }}
            />
          </label>
        </div>
      </section>

      {!validRange ? (
        <p className="solar-message" role="status">Choose a start and end time in order (up to 7 days).</p>
      ) : !current ? (
        <p className="solar-panel solar-message" role="status">Matching {accounts.length}-plant telemetry…</p>
      ) : current.error ? (
        <p className="solar-panel solar-message" role="status">
          Comparison data is temporarily unavailable. Check the date range (max 7 days) or try again after refresh.
        </p>
      ) : (
        current.diag?.comparison && (
          <ComparisonInvestigation
            diag={current.diag}
            accounts={accounts}
            settings={settings}
            onSelectAccount={onSelectAccount}
          />
        )
      )}
    </div>
  );
}

import { useEffect, useMemo, useState } from 'react';
import { Download, SlidersHorizontal } from 'lucide-react';
import { getDiagnostics, getExportUrl } from '../api';
import { toSolarDatetimeInput } from '../solarTime';
import ComparisonInvestigation from './ComparisonInvestigation';

const GLOBAL_PERIOD_LABELS = {
  today: 'Today',
  yesterday: 'Yesterday',
  recent: 'Since yesterday',
  '72h': '3 days',
  '168h': '7 days',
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
  if (period === '48h') return [toSolarDatetimeInput(new Date(now.getTime() - 48 * HOUR)), nowInput];
  return [toSolarDatetimeInput(new Date(now.getTime() - Number.parseInt(period, 10) * HOUR)), nowInput];
}

function toComparePeriod(globalTime) {
  if (!globalTime?.preset) return 'recent';
  if (globalTime.preset === '48h') return 'recent';
  if (globalTime.preset === 'date' && globalTime.focusDate) return 'custom';
  if (Object.hasOwn(GLOBAL_PERIOD_LABELS, globalTime.preset)) return globalTime.preset;
  return 'recent';
}

export default function DiagnosticsView({
  accounts,
  plantControls,
  settings,
  active,
  dataVersion,
  onSelectAccount,
  globalTime,
  onChangeGlobalTime,
}) {
  const [localPeriod, setLocalPeriod] = useState('recent');
  const [localCustomRange, setLocalCustomRange] = useState(() => rangeFor('recent'));
  const period = globalTime ? toComparePeriod(globalTime) : localPeriod;
  const customRange =
    globalTime?.preset === 'date' && globalTime.focusDate
      ? [
          `${globalTime.focusDate}T00:00`,
          globalTime.focusDate === toSolarDatetimeInput(new Date()).slice(0, 10)
            ? toSolarDatetimeInput(new Date())
            : `${globalTime.focusDate}T23:59`,
        ]
      : globalTime?.customRange || localCustomRange;

  const setPeriod = (nextPeriod) => {
    if (nextPeriod === 'custom') {
      const nextRange = rangeFor(period === 'custom' ? 'recent' : period);
      if (onChangeGlobalTime) {
        onChangeGlobalTime((cur) => ({ ...(cur || {}), preset: 'custom', customRange: cur?.customRange || nextRange }));
      } else {
        setLocalCustomRange(nextRange);
        setLocalPeriod('custom');
      }
      return;
    }
    if (onChangeGlobalTime) {
      onChangeGlobalTime((cur) => ({ ...(cur || {}), preset: nextPeriod }));
    } else {
      setLocalPeriod(nextPeriod);
    }
  };

  const setCustomRange = (nextRange) => {
    if (onChangeGlobalTime) {
      onChangeGlobalTime((cur) => ({ ...(cur || {}), preset: 'custom', customRange: nextRange }));
    } else {
      setLocalCustomRange(nextRange);
    }
  };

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
      .catch((err) => {
        if (!cancelled) setResult({ key: queryKey, error: err?.message || 'Comparison request failed.' });
      });
    return () => {
      cancelled = true;
    };
  }, [accountKey, active, endDate, guide, queryKey, referenceId, startDate, validRange]);

  return (
    <div className="solar-view">
      <section className="sp-card sp-cmp-toolbar" aria-label="Global comparison controls">
        <div className="sp-cmp-top-row">
          <div className="sp-global-time-wrap">
            <div className="plant-day-switch" aria-label="Global comparison time range">
              {[
                ['today', 'Today'],
                ['yesterday', 'Yesterday'],
                ['recent', 'Since yest.'],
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
          </div>

          <div className="sp-cmp-action-cluster">
            {validRange && accounts.length > 0 && (
              <details className="sp-export-menu">
                <summary className="solar-button">
                  <Download size={14} aria-hidden="true" /> Export
                </summary>
                <div className="sp-export-dropdown" role="menu">
                  <a
                    role="menuitem"
                    href={getExportUrl('csv', {
                      startDate,
                      endDate,
                      referenceId,
                      accountIds: JSON.parse(accountKey),
                      voltThreshold: guide,
                    })}
                  >
                    Aligned telemetry CSV
                  </a>
                  <a
                    role="menuitem"
                    href={getExportUrl('json', {
                      startDate,
                      endDate,
                      referenceId,
                      accountIds: JSON.parse(accountKey),
                      voltThreshold: guide,
                    })}
                  >
                    Full diagnostics JSON
                  </a>
                </div>
              </details>
            )}
          </div>
        </div>

        <details className="sp-cmp-filters">
          <summary>
            <span><SlidersHorizontal size={14} aria-hidden="true" /> Filters &amp; plants ({accounts.length} selected · Ref: {accounts.find((a) => a.id === referenceId)?.name || '—'}{period === 'custom' ? ' · Custom dates' : ''})</span>
          </summary>
          <div className="sp-cmp-filters-body">
            {plantControls}
            <div className="sp-cmp-fields">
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
              <div className="solar-field">
                <span>Custom dates</span>
                <button
                  type="button"
                  className="solar-button"
                  aria-pressed={period === 'custom'}
                  onClick={() => setPeriod(period === 'custom' ? 'recent' : 'custom')}
                >
                  {period === 'custom' ? 'Custom range active' : 'Pick custom Start / End'}
                </button>
              </div>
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
            </div>
          </div>
        </details>
      </section>

      {!validRange ? (
        <p className="solar-message" role="status">Choose a start and end time in order (up to 7 days).</p>
      ) : !current ? (
        <p className="solar-panel solar-message" role="status">Matching {accounts.length}-plant telemetry…</p>
      ) : current.error ? (
        <p className="solar-panel solar-message" role="status">
          {typeof current.error === 'string'
            ? current.error
            : 'Comparison data is temporarily unavailable. Check the date range (max 7 days) or try again after refresh.'}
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

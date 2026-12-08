import { useEffect, useMemo, useState } from 'react';
import { Droplets, Plus, Sparkles, Trash2 } from 'lucide-react';
import { addCleaningLog, deleteCleaningLog, getCleaningTracker } from '../api';
import { getSnap, putSnap } from '../snapshot';
import { buildPlantColorMap } from '../plantColors';
import { toSolarDatetimeInput } from '../solarTime';
import { useTheme } from '../theme';
import { ChartCard } from './EChart';

export default function PanelCleaningTracker({
  accounts = [],
  focusAccountId = '',
  referenceName = '',
  title = 'Panel wash history & soiling decay',
  onInspectDay,
}) {
  const { isLight } = useTheme();
  const todayStr = toSolarDatetimeInput(new Date()).slice(0, 10);

  const trackedAccounts = useMemo(() => {
    if (!focusAccountId) return accounts;
    const target = accounts.find((a) => a.id === focusAccountId);
    const ref = accounts[0];
    if (!target) return accounts;
    return ref && ref.id !== target.id ? [ref, target] : [target];
  }, [accounts, focusAccountId]);

  const accountIds = useMemo(() => trackedAccounts.map((a) => a.id), [trackedAccounts]);
  const referenceId = useMemo(() => {
    if (referenceName) {
      const match = trackedAccounts.find((a) => a.name === referenceName);
      if (match) return match.id;
    }
    return trackedAccounts[0]?.id || '';
  }, [trackedAccounts, referenceName]);

  const queryKey = JSON.stringify([accountIds, referenceId]);
  const [state, setState] = useState(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [chartMode, setChartMode] = useState('auto');
  const [showForm, setShowForm] = useState(false);

  const editableAccounts = useMemo(
    () => (focusAccountId ? trackedAccounts.filter((a) => a.id === focusAccountId) : accounts).filter((a) => a.canEdit !== false),
    [focusAccountId, trackedAccounts, accounts]
  );
  const editableAccountIds = useMemo(() => new Set(editableAccounts.map((a) => a.id)), [editableAccounts]);
  const [washAccountId, setWashAccountId] = useState(editableAccounts[0]?.id || '');
  const [washDate, setWashDate] = useState(todayStr);
  const [washNote, setWashNote] = useState('');
  const [washTime, setWashTime] = useState('evening');
  const [saving, setSaving] = useState(false);
  const [formErr, setFormErr] = useState('');

  useEffect(() => {
    setWashAccountId((cur) => {
      if (focusAccountId && editableAccountIds.has(focusAccountId)) return focusAccountId;
      return editableAccountIds.has(cur) ? cur : (editableAccounts[0]?.id || '');
    });
  }, [focusAccountId, editableAccounts, editableAccountIds]);

  useEffect(() => {
    if (!accountIds.length) return undefined;
    let cancelled = false; let done = false;
    // The saved copy opens the page; after a wash is logged (reloadTick) only the new figures will do.
    const saved = reloadTick > 0 ? Promise.resolve() : getSnap(`washes:${queryKey}`).then((s) => {
      if (!cancelled && !done && s) setState({ key: queryKey, data: s.data });
    });
    getCleaningTracker({ accountIds, referenceId, days: 45, refresh: reloadTick > 0 })
      .then((data) => {
        done = true;
        if (!cancelled) setState({ key: queryKey, data });
        putSnap(`washes:${queryKey}`, data);
      })
      .catch(() => saved.then(() => {
        if (!cancelled) setState((cur) => (cur?.key === queryKey && cur.data ? cur : { key: queryKey, error: true }));
      }));
    return () => {
      cancelled = true;
    };
  }, [queryKey, accountIds, referenceId, reloadTick]);

  const data = state?.key === queryKey ? state.data : null;
  const focusName = focusAccountId ? accounts.find((a) => a.id === focusAccountId)?.name : null;

  const plantNames = useMemo(() => {
    const names = Object.keys(data?.plantSummaries || {});
    if (focusName && names.includes(focusName)) {
      return [focusName, ...names.filter((n) => n !== focusName)];
    }
    return names;
  }, [data, focusName]);

  const colorMap = useMemo(() => buildPlantColorMap(plantNames, isLight), [plantNames, isLight]);

  const activeMode = useMemo(() => {
    if (chartMode === 'pr' && data?.weatherAvailable) return 'pr';
    if (chartMode === 'ratio' && data?.multiPlant) return 'ratio';
    if (chartMode === 'kwh') return 'kwh';
    // Plants in different places do not share a sky, so a ratio against another plant misleads; prefer each plant's own weather-adjusted figure.
    if (data?.weatherAvailable) return 'pr';
    return 'kwh';
  }, [chartMode, data, focusName]);

  const expectedCurvePlant = useMemo(() => {
    if (!data?.weatherAvailable || !plantNames.length) return null;
    if (focusName && plantNames.includes(focusName)) return focusName;
    if (data?.referencePlant && plantNames.includes(data.referencePlant)) return data.referencePlant;
    return plantNames[0];
  }, [data, focusName, plantNames]);

  const chartOption = useMemo(() => {
    const rawSeries = data?.series || [];
    if (!rawSeries.length || !plantNames.length) return null;

    const displayPlants =
      activeMode === 'ratio'
        ? plantNames.filter((n) => n !== data.referencePlant)
        : focusName && activeMode === 'kwh'
          ? [focusName]
          : plantNames;
    if (!displayPlants.length) return null;

    const unit = activeMode === 'kwh' ? 'kWh' : activeMode === 'pr' ? '% PR' : '%';
    const logs = (data?.logs || []).filter((log) => displayPlants.includes(log.plantName));
    const washDates = [...new Set(logs.map((l) => l.cleanedDate))];
    const visibleSeries =
      activeMode === 'ratio'
        ? rawSeries
        : rawSeries.filter((row) => !row.isPartialDay || washDates.includes(row.date));
    const dates = visibleSeries.map((row) => row.date.slice(5));
    const washMarkLines = washDates
      .map((d) => {
        const idx = visibleSeries.findIndex((row) => row.date === d);
        if (idx < 0) return null;
        const logNames = logs.filter((l) => l.cleanedDate === d).map((l) => l.plantName).join(', ');
        return {
          xAxis: idx,
          lineStyle: { color: '#38bdf8', type: 'dashed', width: 1.5 },
          label: { show: true, formatter: `Washed (${logNames})`, position: 'insideStartTop', color: '#38bdf8', fontSize: 10 },
        };
      })
      .filter(Boolean);

    const refBaseline =
      activeMode === 'ratio'
        ? [
            {
              yAxis: 100,
              lineStyle: { color: isLight ? '#475569' : '#94a3b8', type: 'dotted', width: 1.2 },
              label: {
                show: true,
                formatter: `${data?.referencePlant || 'Ref'} (100%)`,
                position: 'insideEndTop',
                color: isLight ? '#334155' : '#cbd5e1',
                fontSize: 10,
              },
            },
          ]
        : [];

    const allMarkLines = [...washMarkLines, ...refBaseline];
    const expectedLabel =
      expectedCurvePlant && activeMode === 'kwh'
        ? `Weather baseline (${expectedCurvePlant})`
        : null;

    const legendItems = expectedLabel ? [...displayPlants, expectedLabel] : displayPlants;
    const seriesColors = expectedLabel
      ? [...displayPlants.map((n) => colorMap[n] || '#38bdf8'), isLight ? '#334155' : '#f8fafc']
      : displayPlants.map((n) => colorMap[n] || '#38bdf8');

    const lineSeries = displayPlants.map((name, idx) => {
      const faultPts = visibleSeries
        .map((row, rIdx) => {
          const cell = row.plants?.[name];
          if (!cell?.faults?.length || row.isPartialDay) return null;
          const yVal = activeMode === 'pr' ? cell.weatherPrPct : activeMode === 'ratio' ? cell.ratioVsRefPct : cell.kwh;
          if (yVal == null) return null;
          return {
            name: cell.anomalyNote || `Fault ${cell.faults[0]?.code || ''}`,
            coord: [rIdx, yVal],
            value: `!`,
            itemStyle: { color: '#ef4444' },
          };
        })
        .filter(Boolean);

      return {
        name,
        type: 'line',
        smooth: 0.25,
        symbolSize: 5,
        connectNulls: true,
        lineStyle: { width: idx === 0 ? 2.6 : 2 },
        data: visibleSeries.map((row) => {
          const cell = row.plants?.[name];
          if (!cell) return null;
          if (activeMode === 'pr') return row.isPartialDay ? null : (cell.weatherPrPct ?? null);
          if (activeMode === 'ratio') return cell.ratioVsRefPct ?? null;
          return row.isPartialDay ? null : (cell.kwh ?? null);
        }),
        ...(faultPts.length
          ? {
              markPoint: {
                symbol: 'pin',
                symbolSize: 24,
                label: { fontSize: 10, fontWeight: 700, color: '#fff' },
                data: faultPts,
              },
            }
          : {}),
        ...(idx === 0 && allMarkLines.length
          ? {
              markLine: {
                silent: true,
                symbol: 'none',
                data: allMarkLines,
              },
            }
          : {}),
      };
    });

    if (expectedLabel && expectedCurvePlant) {
      lineSeries.push({
        name: expectedLabel,
        type: 'line',
        smooth: 0.25,
        symbol: 'none',
        connectNulls: true,
        lineStyle: {
          width: 1.8,
          type: 'dashed',
          color: isLight ? '#334155' : '#f8fafc',
        },
        data: visibleSeries.map((row) => (row.isPartialDay ? null : (row.plants?.[expectedCurvePlant]?.expectedKwh ?? null))),
      });
    }

    return {
      color: seriesColors,
      tooltip: {
        trigger: 'axis',
        formatter: (items) => {
          if (!Array.isArray(items) || !items.length) return '';
          const rIdx = items[0].dataIndex;
          const row = visibleSeries[rIdx];
          if (!row) return '';
          const lines = [`<b>${row.date}</b>${row.cloudPct != null ? ` · Cloud ${row.cloudPct}%` : ''}`];
          const anomalies = [];
          for (const item of items) {
            if (item.value == null) continue;
            lines.push(`${item.marker} ${item.seriesName}: <b>${item.value} ${unit}</b>`);
            const note = row.plants?.[item.seriesName]?.anomalyNote;
            if (note) anomalies.push(`${item.seriesName}: ${note}`);
          }
          for (const a of anomalies) {
            lines.push(`<span style="color:#f87171">! ${a}</span>`);
          }
          return lines.join('<br/>');
        },
      },
      legend: { top: 0, left: 12, right: 12, type: 'plain', data: legendItems },
      grid: { left: 52, right: 16, top: legendItems.length > 2 ? 58 : 42, bottom: 26 },
      xAxis: { type: 'category', data: dates },
      yAxis: {
        type: 'value',
        scale: activeMode !== 'kwh',
        min: activeMode === 'kwh' ? 0 : undefined,
        axisLabel: { formatter: `{value} ${unit}` },
      },
      series: lineSeries,
    };
  }, [data, plantNames, focusName, activeMode, expectedCurvePlant, colorMap, isLight]);

  const handleAddWash = async (e) => {
    e.preventDefault();
    if (!washAccountId || !washDate) return;
    setSaving(true);
    setFormErr('');
    try {
      await addCleaningLog({ accountId: washAccountId, cleanedDate: washDate, note: washNote, washTime });
      setWashNote('');
      setShowForm(false);
      setReloadTick((n) => n + 1);
    } catch (err) {
      setFormErr(err.message || 'Could not save wash log.');
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteWash = async (logId) => {
    try {
      await deleteCleaningLog(logId);
      setReloadTick((n) => n + 1);
    } catch (err) {
      setFormErr(err.message || 'Could not remove that wash.');
    }
  };

  if (!accounts.length) return null;

  const summaryPlants = focusName && plantNames.includes(focusName) ? [focusName] : plantNames;
  const visibleLogs = (data?.logs || []).filter((l) => !focusName || l.plantName === focusName);
  const anomalyDays = (data?.series || []).flatMap((row) => summaryPlants.flatMap((plant) => {
    const note = row.plants?.[plant]?.anomalyNote;
    return note && !row.isPartialDay ? [{ day: row.date, plant, note }] : [];
  })).reverse();

  return (
    <section className="sp-card sp-cleaning-section" aria-label="Panel cleaning history and soiling tracker">
      <div className="sp-flow-head">
        <div>
          <h3 className="sp-card-title">
            <Droplets size={16} aria-hidden="true" /> {title}
          </h3>
          <p className="sp-muted-line">
            {data?.weatherAvailable
              ? 'Normalized against Open-Meteo sky irradiance so cloudy days stay separated from panel dust & wash recovery.'
              : 'Track wash dates against daily yield so you can see wash recovery and when dust builds up again.'}
          </p>
        </div>
        <div className="sp-flow-badges">
          {(data?.weatherAvailable || data?.multiPlant) && (
            <div className="plant-trace-tabs" aria-label="Cleaning chart mode">
              {data?.weatherAvailable && (
                <button
                  type="button"
                  aria-pressed={activeMode === 'pr'}
                  onClick={() => setChartMode('pr')}
                >
                  Weather PR %
                </button>
              )}
              <button
                type="button"
                aria-pressed={activeMode === 'kwh'}
                onClick={() => setChartMode('kwh')}
              >
                {data?.weatherAvailable ? 'kWh + Expected' : 'Daily kWh'}
              </button>
              {data?.multiPlant && (
                <button
                  type="button"
                  aria-pressed={activeMode === 'ratio'}
                  onClick={() => setChartMode('ratio')}
                >
                  % vs {data.referencePlant}
                </button>
              )}
            </div>
          )}
          {editableAccounts.length > 0 ? (
            <button
              type="button"
              className="solar-button solar-button-primary"
              onClick={() => setShowForm((v) => !v)}
            >
              <Plus size={14} aria-hidden="true" />
              {showForm ? 'Close' : 'Log panel wash'}
            </button>
          ) : (
            <span className="sp-pill">Owner manages wash logs</span>
          )}
        </div>
      </div>

      {showForm && editableAccounts.length > 0 && (
        <form onSubmit={handleAddWash} className="sp-wash-form">
          {editableAccounts.length > 1 && (
            <label className="sp-wash-field">
              <span>Plant</span>
              <select
                value={washAccountId}
                onChange={(e) => setWashAccountId(e.target.value)}
                className="sp-site-input"
              >
                {editableAccounts.map((a) => (
                  <option key={a.id} value={a.id}>{a.name}</option>
                ))}
              </select>
            </label>
          )}
          <label className="sp-wash-field">
            <span>Cleaned date</span>
            <input
              type="date"
              max={todayStr}
              value={washDate}
              onChange={(e) => setWashDate(e.target.value)}
              className="sp-site-input"
              required
            />
          </label>
          <label className="sp-wash-field">
            <span>When that day</span>
            <select value={washTime} onChange={(e) => setWashTime(e.target.value)} className="sp-site-input">
              <option value="evening">After sunset</option>
              <option value="morning">Morning / daytime</option>
            </select>
          </label>
          <label className="sp-wash-field sp-wash-note">
            <span>Note (optional)</span>
            <input
              type="text"
              value={washNote}
              onChange={(e) => setWashNote(e.target.value)}
              placeholder="e.g. Water wash after dust"
              className="sp-site-input"
            />
          </label>
          <button type="submit" disabled={saving} className="solar-button solar-button-primary">
            <Sparkles size={14} aria-hidden="true" />
            {saving ? 'Saving…' : 'Save wash'}
          </button>
          {formErr && <p className="sp-map-error">{formErr}</p>}
        </form>
      )}

      {data && summaryPlants.length > 0 && (
        <div className="sp-wash-grid">
          {summaryPlants.map((name) => {
            const ps = data.plantSummaries?.[name];
            if (!ps) return null;
            return (
              <div className={`sp-wash-card ${ps.cleanRecommended ? 'is-due' : ''}`} key={`wash-${name}`}>
                <div className="sp-wash-head">
                  <div className="sp-forensic-name">
                    <span className="sp-rank-dot" style={{ background: colorMap[name] || '#38bdf8' }} />
                    <strong>{name}</strong>
                    {ps.lastWashDate && <span className="sp-muted-tag">Washed {ps.lastWashDate} ({ps.daysSinceWash}d ago)</span>}
                  </div>
                  <div className="sp-flow-badges">
                    {ps.washGainPct != null && (
                      <span className={`sp-pill ${ps.washGainPct >= 0 ? 'sp-pill-emerald' : 'sp-pill-warn'}`}>
                        {ps.washGainPct > 0 ? `+${ps.washGainPct}%` : `${ps.washGainPct}%`} post-wash
                      </span>
                    )}
                    {ps.cleanRecommended && (
                      <span className="sp-pill sp-pill-warn">Clean suggested</span>
                    )}
                  </div>
                </div>
                <p className="sp-muted-line">{ps.recommendationText}</p>
                {ps.lastWashDate === todayStr && data?.multiPlant && (
                  <p className="sp-muted-line">
                    Today is still in progress — tap <strong>% vs {data.referencePlant}</strong> for live morning comparison; full Weather PR settles after sunset.
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}

      {chartOption && (
        <ChartCard
          title={
            activeMode === 'pr'
              ? 'Weather-normalized efficiency (Open-Meteo PR %)'
              : activeMode === 'ratio'
                ? `Soiling & wash recovery (% vs ${data.referencePlant})`
                : data?.weatherAvailable
                  ? 'Daily yield vs Open-Meteo sky expected (kWh)'
                  : 'Daily yield & wash history (kWh)'
          }
          subtitle={
            activeMode === 'pr'
              ? 'AC yield normalized by estimated sunlight and array rating. Inspect low days for weather, telemetry gaps, or faults.'
              : data?.weatherAvailable
                ? 'Dashed curve is the daily weather model. Inspect a low day for the intraday duration.'
                : 'Vertical dashed lines mark logged washes (45-day daily report)'
          }
          icon={Droplets}
          option={chartOption}
          heightClass="sp-forensic-plot"
        />
      )}

      {onInspectDay && anomalyDays.length > 0 && (
        <details className="solar-disclosure sp-wash-history">
          <summary>Inspect low-output days</summary>
          <ul className="sp-wash-list">
            {anomalyDays.map(({ day, plant, note }) => (
              <li key={`${day}-${plant}`}>
                <span><strong>{plant} · {day}</strong><br />{note}</span>
                <button type="button" className="solar-button" onClick={() => onInspectDay(day)}>Inspect day</button>
              </li>
            ))}
          </ul>
        </details>
      )}

      {visibleLogs.length > 0 && (
        <details className="solar-disclosure sp-wash-history">
          <summary>Logged washes ({visibleLogs.length})</summary>
          {formErr && <p className="sp-map-error" role="alert">{formErr}</p>}
          <ul className="sp-wash-list">
            {visibleLogs.map((log) => (
              <li key={log.id}>
                <span>
                  <strong>{log.plantName}</strong> · {log.cleanedDate}
                  {log.note ? ` · ${log.note}` : ''}
                </span>
                {editableAccountIds.has(log.accountId) && (
                  <button
                    type="button"
                    onClick={() => handleDeleteWash(log.id)}
                    className="sp-link-btn"
                    aria-label={`Remove ${log.plantName} wash on ${log.cleanedDate}`}
                  >
                    <Trash2 size={13} aria-hidden="true" />
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

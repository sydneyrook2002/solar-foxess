import { useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Cpu,
  ShieldAlert,
  Thermometer,
  UtilityPole,
} from 'lucide-react';
import { correlateOutagesWithFaults } from '../plantAnalysis';
import { formatSolarClock, formatSolarTime } from '../solarTime';

const fmt = (value, digits = 1) =>
  value == null ? '—' : Number(value.toFixed(digits)).toLocaleString('en-IN');

export default function PlantHealthStrip({
  diagnostics,
  gridFinding,
  guide = 245,
  events = [],
  faultState,
  faultsLoading,
  onRetryFaults,
  onInspect,
  recentFaultNotice,
  onViewRecentFaults,
  historyError = null,
}) {
  const [showAllFaults, setShowAllFaults] = useState(false);

  if (!diagnostics) return null;

  const {
    dcKwh,
    acKwh,
    weightedEfficiencyPct,
    conversionLossKwh,
    dcProducedWithoutAcCount,
    zeroOutages,
    outageMinutes,
    wholePlantNoGeneration,
    activeAcSamples,
    acPowerStats,
    gridZeroVoltCount,
    gridVoltActiveStats,
    gridFreqActiveStats,
    invTempStats,
    ambientTempStats,
  } = diagnostics;

  const { outageItems, standaloneFaults } = correlateOutagesWithFaults(zeroOutages, events);
  const firstOutageTs = outageItems[0]?.inspectAt ?? standaloneFaults[0]?.timestamp ?? null;
  const combinedItems = [
    ...outageItems.map((outage) => ({ kind: 'outage', timestamp: outage.begin, outage })),
    ...standaloneFaults.map((ev) => ({ kind: 'fault', timestamp: ev.timestamp, ev })),
  ].sort((a, b) => a.timestamp - b.timestamp);
  const visibleItems = showAllFaults ? combinedItems : combinedItems.slice(0, 3);
  const hiddenCount = combinedItems.length - visibleItems.length;

  // Card 1: Whole-plant generation / outage status
  const hasGenerationHistory = activeAcSamples >= 2;
  let genTone = hasGenerationHistory ? 'is-ok' : '';
  let genTitle = hasGenerationHistory ? 'No stops detected' : 'Insufficient generation data';
  let genSub = hasGenerationHistory ? 'Based on reported AC readings' : 'More AC readings are needed';
  if (historyError) {
    genTone = 'is-bad';
    genTitle = 'History request failed';
    genSub = historyError;
  } else if (!acPowerStats) {
    genTitle = 'No AC readings';
    genSub = 'No inverter output samples in this range';
  } else if (!activeAcSamples) {
    genTitle = 'No AC generation recorded';
    genSub = 'Reported output stayed near 0 kW';
  }
  if (wholePlantNoGeneration) {
    genTone = 'is-bad';
    genTitle = 'DC input with zero AC output';
    genSub = 'Multiple paired readings show PV power and 0 kW AC';
  } else if (outageItems.length > 0) {
    genTone = 'is-warn';
    genTitle = `${outageItems.length} zero-output ${outageItems.length === 1 ? 'stop' : 'stops'}`;
    genSub = `~${outageMinutes} min lost · ${events.length ? `${events.length} fault match` : 'click inspect below'}`;
  } else if (events.length > 0) {
    genTone = 'is-warn';
    genTitle = `${events.length} fault ${events.length === 1 ? 'event' : 'events'}`;
    genSub = 'Check fault timeline below';
  }

  // Card 2: Panel DC vs Inverter AC conversion
  let convTone = weightedEfficiencyPct != null ? 'is-ok' : '';
  let convTitle = weightedEfficiencyPct != null ? `${fmt(weightedEfficiencyPct, 1)}% DC → AC` : 'Awaiting DC+AC';
  let convSub =
    conversionLossKwh != null && dcKwh != null
      ? `${fmt(acKwh, 2)} AC of ${fmt(dcKwh, 2)} DC kWh · ${fmt(conversionLossKwh, 2)} kWh loss`
      : 'Insufficient paired intervals';
  if (dcProducedWithoutAcCount > 0) {
    convTone = 'is-bad';
    convTitle = `Blocked AC (${dcProducedWithoutAcCount}×)`;
    convSub = `Panels made DC power while AC stayed 0 kW`;
  } else if (weightedEfficiencyPct != null && weightedEfficiencyPct < 92) {
    convTone = 'is-warn';
  }

  // Card 3: Grid quality & utility outages
  let gridTone = gridVoltActiveStats ? 'is-ok' : '';
  let gridTitle = gridVoltActiveStats
    ? `${fmt(gridVoltActiveStats.min, 0)}–${fmt(gridVoltActiveStats.max, 0)} V`
    : 'No grid samples';
  const freqSpan = gridFreqActiveStats
    ? `${fmt(gridFreqActiveStats.min, 2)}–${fmt(gridFreqActiveStats.max, 2)} Hz`
    : '';
  let gridSub = freqSpan || 'Phase R monitoring';
  if (gridZeroVoltCount > 0) {
    gridTone = 'is-bad';
    gridSub = `${gridZeroVoltCount} utility dropout${gridZeroVoltCount === 1 ? '' : 's'} (<50 V)${freqSpan ? ` · ${freqSpan}` : ''}`;
  } else if (gridFinding?.count > 0) {
    gridTone = 'is-warn';
    gridSub = `${gridFinding.count} readings ≥${guide} V guide${freqSpan ? ` · ${freqSpan}` : ''}`;
  }

  // Card 4: Thermal headroom
  const peakInv = invTempStats?.max ?? null;
  const avgAmb = ambientTempStats?.avg ?? null;
  const invDelta = peakInv != null && avgAmb != null ? peakInv - avgAmb : null;
  let thermTone = peakInv != null ? 'is-ok' : '';
  let thermTitle = peakInv != null ? `${fmt(peakInv, 0)} °C inv peak` : 'No temp data';
  let thermSub =
    peakInv != null
      ? invDelta != null && invDelta >= 0
        ? `Avg ${fmt(invTempStats.avg, 0)} °C · +${fmt(invDelta, 0)} °C vs ambient`
        : `Average ${fmt(invTempStats.avg, 0)} °C`
      : 'No temperature samples in this range';
  if (peakInv != null && peakInv >= 68) {
    thermTone = 'is-bad';
    thermSub = `High thermal load · derating risk`;
  } else if (peakInv != null && peakInv >= 58) {
    thermTone = 'is-warn';
  }

  const hasIssues = outageItems.length > 0 || standaloneFaults.length > 0;

  return (
    <section className="sp-health-wrap" aria-label="Plant health diagnostics and fault correlation">
      <div className="sp-health-grid">
        <div className={`sp-health-card ${genTone}`}>
          <div className="sp-health-top">
            <span className="sp-health-label">
              {genTone === 'is-ok' ? <CheckCircle2 size={14} aria-hidden="true" /> : <Activity size={14} aria-hidden="true" />}
              Generation status
            </span>
            {firstOutageTs != null && (
              <button type="button" className="sp-inline-jump" onClick={() => onInspect('ac', firstOutageTs)}>
                Inspect <ArrowUpRight size={12} aria-hidden="true" />
              </button>
            )}
          </div>
          <strong>{genTitle}</strong>
          <small>{genSub}</small>
        </div>

        <div className={`sp-health-card ${convTone}`}>
          <div className="sp-health-top">
            <span className="sp-health-label">
              <Cpu size={14} aria-hidden="true" />
              Inverter conversion
            </span>
          </div>
          <strong>{convTitle}</strong>
          <small>{convSub}</small>
        </div>

        <div className={`sp-health-card ${gridTone}`}>
          <div className="sp-health-top">
            <span className="sp-health-label">
              <UtilityPole size={14} aria-hidden="true" />
              Grid quality
            </span>
            {gridVoltActiveStats?.maxRow && (
              <button
                type="button"
                className="sp-inline-jump"
                onClick={() => onInspect('grid', gridVoltActiveStats.maxRow.timestamp)}
              >
                Peak <ArrowUpRight size={12} aria-hidden="true" />
              </button>
            )}
          </div>
          <strong>{gridTitle}</strong>
          <small>{gridSub}</small>
        </div>

        <div className={`sp-health-card ${thermTone}`}>
          <div className="sp-health-top">
            <span className="sp-health-label">
              <Thermometer size={14} aria-hidden="true" />
              Thermal headroom
            </span>
            {invTempStats?.maxRow && (
              <button
                type="button"
                className="sp-inline-jump"
                onClick={() => onInspect('thermal', invTempStats.maxRow.timestamp)}
              >
                Peak <ArrowUpRight size={12} aria-hidden="true" />
              </button>
            )}
          </div>
          <strong>{thermTitle}</strong>
          <small>{thermSub}</small>
        </div>
      </div>

      {hasIssues ? (
        <div className="sp-fault-correlator">
          <div className="sp-fault-correlator-head">
            <span className="sp-card-title">
              <ShieldAlert size={16} aria-hidden="true" />
              Zero-generation &amp; fault correlation ({outageItems.length + standaloneFaults.length})
            </span>
            <span className="sp-muted-line">
              Matches daytime 0 kW drops against PV open-circuit voltage, grid readings, and FoxESS fault records
            </span>
          </div>

          <ul className="sp-fault-list">
            {visibleItems.map((entry) => {
              if (entry.kind === 'outage') {
                const { outage } = entry;
                const timeRange =
                  outage.begin === outage.end
                    ? `${formatSolarTime(outage.begin)} IST`
                    : `${formatSolarTime(outage.begin)} – ${formatSolarClock(outage.end)} IST`;
                return (
                  <li className="sp-fault-row" key={`out-${outage.begin}-${outage.end}`}>
                    <div className="sp-fault-main">
                      <div className="sp-fault-badges">
                        <span className="sp-pill sp-pill-warn">
                          <AlertTriangle size={12} aria-hidden="true" /> 0 kW outage · ~{outage.durationMins}m
                        </span>
                        {outage.faults.length > 0 ? (
                          outage.faults.map((f) => (
                            <span className="sp-pill sp-pill-accent" key={`${f.timestamp}-${f.code}`}>
                              {f.code ? `Code ${f.code} · ` : ''}
                              {f.message}
                            </span>
                          ))
                        ) : (
                          <span className="sp-pill">
                            {faultsLoading ? 'Checking FoxESS fault log…' : 'No fault code logged in window'}
                          </span>
                        )}
                      </div>
                      <strong className="sp-fault-title">
                        {timeRange} — {outage.label}
                      </strong>
                      <p className="sp-fault-detail">
                        {outage.detail}
                        {outage.minGridVolt != null ? ` (Grid RVolt: ${fmt(outage.minGridVolt, 1)}–${fmt(outage.maxGridVolt, 1)} V)` : ''}
                      </p>
                    </div>
                    <button
                      type="button"
                      className="solar-button"
                      onClick={() => onInspect('ac', outage.inspectAt)}
                    >
                      Inspect <ArrowUpRight size={14} aria-hidden="true" />
                    </button>
                  </li>
                );
              }
              const { ev } = entry;
              return (
                <li className="sp-fault-row" key={`standalone-${ev.timestamp}-${ev.code}`}>
                  <div className="sp-fault-main">
                    <div className="sp-fault-badges">
                      <span className="sp-pill sp-pill-accent">
                        <Activity size={12} aria-hidden="true" /> {ev.code ? `Code ${ev.code}` : 'Inverter fault'}
                      </span>
                      <span className="sp-pill">{ev.message}</span>
                    </div>
                    <strong className="sp-fault-title">
                      {formatSolarTime(ev.timestamp)} IST — {ev.message}
                    </strong>
                    <p className="sp-fault-detail">
                      Recorded by FoxESS inverter fault log for {ev.name}.
                    </p>
                  </div>
                  <button
                    type="button"
                    className="solar-button"
                    onClick={() => onInspect('ac', ev.timestamp)}
                  >
                    Inspect <ArrowUpRight size={14} aria-hidden="true" />
                  </button>
                </li>
              );
            })}
          </ul>
          {combinedItems.length > 3 && (
            <button
              type="button"
              className="solar-button sp-fault-more"
              onClick={() => setShowAllFaults((prev) => !prev)}
            >
              {showAllFaults ? (
                <>
                  <ChevronUp size={14} aria-hidden="true" /> Show fewer events
                </>
              ) : (
                <>
                  <ChevronDown size={14} aria-hidden="true" /> Show all {combinedItems.length} events (+{hiddenCount} more)
                </>
              )}
            </button>
          )}
        </div>
      ) : (
        <div className="sp-fault-clear-bar">
          <span>
            <CheckCircle2 size={15} aria-hidden="true" />
            {faultsLoading
              ? 'Checking FoxESS fault history for this window…'
              : faultState === 'failed'
                ? 'Zero-drop check complete · FoxESS fault history request failed.'
                : 'No daytime zero-generation drops or FoxESS inverter faults recorded in this window.'}
          </span>
          {faultState === 'failed' && onRetryFaults && (
            <button type="button" className="solar-button" onClick={onRetryFaults}>
              Retry fault check
            </button>
          )}
          {recentFaultNotice && onViewRecentFaults && (
            <button type="button" className="solar-button" onClick={onViewRecentFaults}>
              {recentFaultNotice}
            </button>
          )}
        </div>
      )}
    </section>
  );
}

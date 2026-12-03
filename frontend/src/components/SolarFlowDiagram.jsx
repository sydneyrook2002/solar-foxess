import { Activity, BatteryCharging, CircuitBoard, House, Sun, UtilityPole, Wifi } from 'lucide-react';
import { powerFlowReadings } from '../powerFlowReadings';

const fmt = (value, digits = 2) =>
  value === null || value === undefined || !Number.isFinite(Number(value))
    ? null
    : Number(Number(value).toFixed(digits)).toLocaleString('en-IN');

function FlowConnector({ label, active, color = 'accent', reverse = false }) {
  return (
    <div className={`sp-flow-wire sp-wire-${color} ${active ? 'is-active' : ''}`} aria-hidden="true">
      <span className="sp-wire-tag">{label}</span>
      <svg viewBox="0 0 80 12" className="sp-wire-svg" preserveAspectRatio="none">
        <line x1="2" y1="6" x2="78" y2="6" className="sp-wire-track" />
        {active && (
          <line
            x1="2"
            y1="6"
            x2="78"
            y2="6"
            className={`sp-wire-pulse ${reverse ? 'is-reverse' : ''}`}
          />
        )}
      </svg>
    </div>
  );
}

export default function SolarFlowDiagram({
  account,
  device,
  statusBadge,
  statusSubtext,
  live,
  history = [],
  settings,
  peakTodayAc = null,
}) {
  const flow = powerFlowReadings(device, history);
  const metrics = device?.metricMap || {};
  const dcKwp = Number(account?.dcCapacityKwp || account?.plant?.capacityKwp || 0);
  const acCapKw = Number(device?.detail?.capacity || 0);
  const logger = account?.modules?.[0] || null;

  const pvVolts = metrics.pv1Volt?.value ?? metrics.pv2Volt?.value ?? null;
  const pvAmps = metrics.pv1Current?.value ?? metrics.pv2Current?.value ?? null;
  const grid = flow.phases[0];
  const gridCurrent = metrics.RCurrent?.value ?? null;

  const hasBattery = Boolean(flow.charge !== null || device?.hasBattery);
  const hasMeter = Boolean(flow.meterObserved && (flow.gridIn !== null || flow.gridOut !== null));
  const hasLoad = flow.load !== null;

  const utilizationPct =
    dcKwp > 0 && flow.pv !== null ? Math.min(Math.round((flow.pv / dcKwp) * 100), 120) : null;
  const tariff = Number(settings?.tariffPerKwh ?? 8.0);
  const currency = settings?.currencySymbol || '₹';
  const todayValue = flow.dayEnergy !== null && tariff > 0 ? flow.dayEnergy * tariff : null;
  const specificToday = flow.dayEnergy !== null && dcKwp > 0 ? flow.dayEnergy / dcKwp : null;

  const pvActive = Boolean(live && flow.pv > 0.02);
  const acActive = Boolean(live && flow.ac > 0.02);

  return (
    <section className="sp-card sp-flow-card" aria-label="Live energy flow">
      <div className="sp-flow-head">
        <div>
          <h2 className="sp-card-title">
            <Activity size={17} aria-hidden="true" />
            Live energy flow
          </h2>
          {statusSubtext && <p className="sp-muted-line">{statusSubtext}</p>}
        </div>
        <div className="sp-flow-badges">
          {logger?.signal != null && (
            <span className="sp-pill sp-pill-muted" title={`Logger ${logger.moduleSN || ''} · v${logger.softVersion || '-'}`}>
              <Wifi size={12} aria-hidden="true" />
              {logger.signal}%
            </span>
          )}
          {statusBadge}
        </div>
      </div>

      {/* Main 3-Node Visual Flow */}
      <div className="sp-flow-stage">
        {/* Node 1: Solar Array */}
        <div className="sp-node sp-node-pv">
          <div className="sp-node-icon">
            <Sun size={21} aria-hidden="true" />
          </div>
          <div className="sp-node-meta">
            <span className="sp-node-label">Solar array</span>
            <strong className="sp-node-val">
              {flow.pv !== null ? (
                <>
                  {fmt(flow.pv)} <small>kW</small>
                </>
              ) : (
                <span className="sp-val-muted">No reading</span>
              )}
            </strong>
            <span className="sp-node-sub">
              {pvVolts != null && pvAmps != null ? (
                <>
                  <span className="sp-nowrap">{fmt(pvVolts, 0)} V</span> ·{' '}
                  <span className="sp-nowrap">{fmt(pvAmps, 1)} A</span>
                </>
              ) : dcKwp > 0 ? (
                `${fmt(dcKwp)} kWp`
              ) : (
                'DC input'
              )}
            </span>
          </div>
        </div>

        <FlowConnector label="DC" active={pvActive} color="accent" />

        {/* Node 2: Inverter */}
        <div className="sp-node sp-node-inv">
          <div className="sp-node-icon">
            <CircuitBoard size={21} aria-hidden="true" />
          </div>
          <div className="sp-node-meta">
            <span className="sp-node-label">Inverter</span>
            <strong className="sp-node-val">
              {flow.ac !== null ? (
                <>
                  {fmt(flow.ac)} <small>kW</small>
                </>
              ) : (
                <span className="sp-val-muted">No reading</span>
              )}
            </strong>
            <span className="sp-node-sub">
              {flow.efficiency !== null
                ? `${fmt(flow.efficiency, 1)}% eff`
                : acCapKw > 0
                  ? `${fmt(acCapKw, 0)} kW rated`
                  : 'AC output'}
            </span>
          </div>
        </div>

        <FlowConnector
          label={hasMeter ? 'Grid' : 'AC'}
          active={acActive || (live && flow.gridIn > 0.02)}
          color="cyan"
          reverse={Boolean(live && flow.gridIn > 0.02 && !(flow.gridOut > 0.02))}
        />

        {/* Node 3: Grid / Home */}
        <div className="sp-node sp-node-grid">
          <div className="sp-node-icon">
            {hasLoad ? <House size={21} aria-hidden="true" /> : <UtilityPole size={21} aria-hidden="true" />}
          </div>
          <div className="sp-node-meta">
            <span className="sp-node-label">{hasLoad ? 'Home & Grid' : 'AC Grid'}</span>
            <strong className="sp-node-val">
              {hasLoad ? (
                <>
                  {fmt(flow.load)} <small>kW</small>
                </>
              ) : grid?.volts != null ? (
                <>
                  {fmt(grid.volts, 1)} <small>V</small>
                </>
              ) : (
                <span className="sp-val-muted">Standby</span>
              )}
            </strong>
            <span className="sp-node-sub">
              {grid?.frequency != null ? (
                <>
                  <span className="sp-nowrap">{fmt(grid.frequency, 2)} Hz</span>
                  {gridCurrent != null ? (
                    <>
                      {' · '}
                      <span className="sp-nowrap">{fmt(gridCurrent, 1)} A</span>
                    </>
                  ) : null}
                </>
              ) : hasMeter ? (
                'Metered'
              ) : (
                'Single-phase'
              )}
            </span>
          </div>
        </div>
      </div>

      {/* Live Array Capacity Bar (when generating or DC kWp known) */}
      {dcKwp > 0 && (
        <div className="sp-capacity-bar-wrap">
          <div className="sp-capacity-bar-head">
            <span>Array utilization ({fmt(dcKwp)} kWp rated)</span>
            <strong>
              {utilizationPct !== null ? `${utilizationPct}% live` : 'Idle'}
              {flow.lossW != null && flow.lossW >= 0 ? ` · ${flow.lossW} W conversion diff` : ''}
            </strong>
          </div>
          <div className="sp-progress-track" aria-hidden="true">
            <span
              className="sp-progress-fill"
              style={{ width: `${Math.min(utilizationPct ?? 0, 100)}%` }}
            />
          </div>
        </div>
      )}

      {/* Optional Battery & Metered Grid Pills (shown only if hardware supports them) */}
      {(hasBattery || hasMeter) && (
        <div className="sp-flow-extras">
          {hasBattery && (
            <span className="sp-pill sp-pill-accent">
              <BatteryCharging size={13} aria-hidden="true" />
              Battery {flow.charge !== null ? `${fmt(flow.charge, 0)}%` : 'Connected'}
            </span>
          )}
          {flow.gridOut !== null && flow.gridOut > 0 && (
            <span className="sp-pill sp-pill-cyan">Export {fmt(flow.gridOut)} kW</span>
          )}
          {flow.gridIn !== null && flow.gridIn > 0 && (
            <span className="sp-pill sp-pill-muted">Import {fmt(flow.gridIn)} kW</span>
          )}
        </div>
      )}

      {/* Balanced 4-Metric KPI Strip (2x2 mobile, 4x1 tablet/laptop) */}
      <dl className="sp-flow-metrics">
        <div>
          <dt>Generated today</dt>
          <dd className="sp-val-accent">
            {flow.dayEnergy !== null ? (
              <>
                {fmt(flow.dayEnergy)} <small>kWh</small>
              </>
            ) : (
              '-'
            )}
          </dd>
          {specificToday !== null && <span className="sp-metric-sub">{fmt(specificToday)} kWh/kWp</span>}
        </div>
        <div>
          <dt>Saved today</dt>
          <dd className="sp-val-emerald">
            {todayValue !== null ? `${currency}${fmt(todayValue, 0)}` : '-'}
          </dd>
          <span className="sp-metric-sub">@ {currency}{fmt(tariff)}/kWh</span>
        </div>
        <div>
          <dt>Peak today</dt>
          <dd>
            {peakTodayAc?.value != null ? (
              <>
                {fmt(peakTodayAc.value)} <small>kW</small>
              </>
            ) : (
              '-'
            )}
          </dd>
          <span className="sp-metric-sub">
            {dcKwp > 0 && peakTodayAc?.value != null
              ? `${Math.round((peakTodayAc.value / dcKwp) * 100)}% of kWp`
              : 'Max AC output'}
          </span>
        </div>
        <div>
          <dt>Conversion</dt>
          <dd className="sp-val-cyan">
            {flow.efficiency !== null ? `${fmt(flow.efficiency, 1)}%` : '-'}
          </dd>
          <span className="sp-metric-sub">
            {flow.inverterTemp !== null ? `Inv ${fmt(flow.inverterTemp, 0)}°C` : 'DC → AC'}
          </span>
        </div>
      </dl>
    </section>
  );
}

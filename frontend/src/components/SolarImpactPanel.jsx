import { Clock3, IndianRupee, Leaf, Trees } from 'lucide-react';
import { formatSolarClock } from '../solarTime';

const fmt = (value, maximumFractionDigits = 2) =>
  Number(Number(value).toFixed(maximumFractionDigits)).toLocaleString('en-IN', {
    maximumFractionDigits,
  });

export default function SolarImpactPanel({
  match,
  monthKwh,
  lifetimeKwh,
  dcKwp,
  settings,
}) {
  const currency = settings?.currencySymbol || '₹';
  const tariff = Number(settings?.tariffPerKwh ?? 8.0);
  const co2Factor = Number(settings?.co2KgPerKwh ?? 0.82);

  const monthSaved = monthKwh !== null ? monthKwh * tariff : null;
  const lifetimeSaved = lifetimeKwh !== null ? lifetimeKwh * tariff : null;
  const co2Tonnes = lifetimeKwh !== null ? (lifetimeKwh * co2Factor) / 1000 : null;
  const treesApprox = lifetimeKwh !== null ? Math.round((lifetimeKwh * co2Factor) / 21.77) : null;
  const monthSpecific = monthKwh !== null && dcKwp > 0 ? monthKwh / dcKwp : null;

  const hasMatch = Boolean(match);
  const maxPace = hasMatch ? Math.max(match.todayKwh, match.yesterdayKwh, 0.001) : 1;
  const gapCents = hasMatch ? Math.round(match.todayKwh * 100) - Math.round(match.yesterdayKwh * 100) : 0;
  const paceTitle = !hasMatch
    ? 'Daily pacing'
    : gapCents === 0
      ? 'Even with yesterday'
      : `${fmt(Math.abs(gapCents) / 100)} kWh ${gapCents < 0 ? 'behind' : 'ahead of'} yesterday`;

  return (
    <section className="sp-card sp-impact-card" aria-label="Savings, pacing, and environmental impact">
      {/* Today vs Yesterday Pace */}
      <div className="sp-pace-block">
        <div className="sp-pace-head">
          <span className="sp-pace-kicker">
            <Clock3 size={14} aria-hidden="true" />
            {hasMatch
              ? `${formatSolarClock(match.first)} – ${formatSolarClock(match.last)} IST`
              : 'Today vs yesterday'}
          </span>
          {hasMatch && (
            <span className={`sp-pill ${gapCents >= 0 ? 'sp-pill-emerald' : 'sp-pill-warn'}`}>
              {gapCents >= 0 ? '+' : '-'}
              {fmt(Math.abs(gapCents) / 100)} kWh
            </span>
          )}
        </div>
        <h2 className="sp-pace-title">{paceTitle}</h2>
        {hasMatch ? (
          <dl className="sp-pace-bars">
            <div>
              <dt>Today</dt>
              <dd>
                <span className="sp-pace-track" aria-hidden="true">
                  <span className="sp-pace-fill-today" style={{ width: `${(match.todayKwh / maxPace) * 100}%` }} />
                </span>
                <strong>{fmt(match.todayKwh)} kWh</strong>
              </dd>
            </div>
            <div>
              <dt>Yesterday</dt>
              <dd>
                <span className="sp-pace-track" aria-hidden="true">
                  <span className="sp-pace-fill-prev" style={{ width: `${(match.yesterdayKwh / maxPace) * 100}%` }} />
                </span>
                <strong>{fmt(match.yesterdayKwh)} kWh</strong>
              </dd>
            </div>
          </dl>
        ) : (
          <p className="sp-muted-line">
            Matched-interval pacing appears once today and yesterday overlap.
          </p>
        )}
      </div>

      {/* Financial & Fox-Forest Eco Tiles (2x2) */}
      <div className="sp-impact-grid">
        <div className="sp-impact-tile">
          <div className="sp-impact-label">
            <IndianRupee size={13} aria-hidden="true" />
            This month
          </div>
          <div className="sp-impact-val">
            {monthKwh !== null ? (
              <>
                {fmt(monthKwh)} <small>kWh</small>
              </>
            ) : (
              '-'
            )}
          </div>
          <div className="sp-impact-sub sp-val-emerald">
            {monthSaved !== null ? `${currency}${fmt(monthSaved, 0)} saved` : '-'}
            {monthSpecific !== null ? ` · ${fmt(monthSpecific, 1)} kWh/kWp` : ''}
          </div>
        </div>

        <div className="sp-impact-tile">
          <div className="sp-impact-label">
            <IndianRupee size={13} aria-hidden="true" />
            Lifetime value
          </div>
          <div className="sp-impact-val">
            {lifetimeKwh !== null ? (
              <>
                {fmt(lifetimeKwh, 0)} <small>kWh</small>
              </>
            ) : (
              '-'
            )}
          </div>
          <div className="sp-impact-sub sp-val-emerald">
            {lifetimeSaved !== null ? `${currency}${fmt(lifetimeSaved, 0)} total saved` : '-'}
          </div>
        </div>

        <div className="sp-impact-tile">
          <div className="sp-impact-label">
            <Leaf size={13} aria-hidden="true" />
            CO₂ avoided
          </div>
          <div className="sp-impact-val sp-val-cyan">
            {co2Tonnes !== null ? (
              <>
                {fmt(co2Tonnes)} <small>tonnes</small>
              </>
            ) : (
              '-'
            )}
          </div>
          <div className="sp-impact-sub">{fmt(co2Factor)} kg/kWh grid offset</div>
        </div>

        <div className="sp-impact-tile">
          <div className="sp-impact-label">
            <Trees size={13} aria-hidden="true" />
            Eco equivalent
          </div>
          <div className="sp-impact-val sp-val-emerald">
            {treesApprox !== null ? (
              <>
                ~{treesApprox.toLocaleString('en-IN')} <small>trees</small>
              </>
            ) : (
              '-'
            )}
          </div>
          <div className="sp-impact-sub">Clean solar impact</div>
        </div>
      </div>
    </section>
  );
}

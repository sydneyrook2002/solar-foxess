import { isNearby } from '../geo';
import { useState } from 'react';
import { ChevronDown, Zap } from 'lucide-react';
import PlantDashboard from './PlantDashboard';

const num = (v) => { const n = Number(v); return Number.isFinite(n) ? n : null; };
const fmt = (v, d = 1) => (v == null ? '–' : v.toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));

// Every plant at a glance: tap one to open its full page below.
function FleetStrip({ accounts, selectedId, onSelect }) {
  const [shut, setShut] = useState(() => { try { return localStorage.getItem('solar.fleet.shut') === '1'; } catch { return false; } });
  const toggle = () => setShut((v) => { try { localStorage.setItem('solar.fleet.shut', v ? '0' : '1'); } catch { /* ignore */ } return !v; });
  const ordered = [...accounts].sort((x, y) => (Number(y.canEdit !== false) - Number(x.canEdit !== false)) || (Number(!!y.isPrimary) - Number(!!x.isPrimary)));
  const rows = ordered.map((a) => {
    const t = a.totals || {};
    const now = num(t.generationPower); const today = num(t.todayGeneration); const kwp = num(a.dcCapacityKwp);
    const online = (a.devices || []).some((d) => d.status === 1);
    const faults = num(t.faultCount) ?? 0;
    const lu = String(a.devices?.[0]?.lastUpdateTime || '');
    const lastTs = Date.parse(lu.replace(' IST', '').replace(' ', 'T') + (/[zZ+]/.test(lu) ? '' : '+05:30'));
    const stale = Number.isFinite(lastTs) && Date.now() - lastTs > 30 * 60_000;
    const hourIst = new Date(Date.now() + 19_800_000).getUTCHours();
    // What the readings alone can honestly say. It is a status, not a performance score: judging output needs the
    // plant's own sky, which the Compare and plant pages do.
    const daylight = hourIst >= 9 && hourIst < 16;
    const status = faults > 0 ? { tone: 'bad', label: `${faults} fault${faults === 1 ? '' : 's'}` }
      : daylight && (!online || stale) ? { tone: 'warn', label: 'No data in daylight' }
      : now != null && now > 0.02 ? { tone: 'good', label: 'Producing' }
      : daylight && (today ?? 0) < 0.05 ? { tone: 'warn', label: 'Not producing in daylight' }
      : { tone: 'idle', label: today != null && today > 0.05 ? 'Done for now' : 'Idle' };
    const flag = !kwp ? 'Needs details' : null;
    return { status, flag, a, now, today, kwp, online, share: kwp && now != null ? Math.min(100, (now / kwp) * 100) : null, yieldKwp: kwp && today != null ? today / kwp : null };
  });
  const totalNow = rows.reduce((s, r) => s + (r.now || 0), 0);
  const totalToday = rows.reduce((s, r) => s + (r.today || 0), 0);
  return (
    <section className="pd-fleet" aria-label="All plants">
      <header>
        <h2><Zap size={15} aria-hidden="true" /> All plants</h2>
        <button type="button" className="pd-help pd-collapse" aria-expanded={!shut} aria-label={shut ? 'Show all plants' : 'Hide all plants'} onClick={toggle}><ChevronDown size={16} strokeWidth={1.8} style={{ transform: shut ? 'none' : 'rotate(180deg)', transition: 'transform .2s' }} /></button>
        <p>{rows.length} plants · <b>{fmt(totalNow, 2)} kW</b> now · <b>{fmt(totalToday, 1)} kWh</b> today</p>
      </header>
      {!shut && [['Your plants', rows.filter((r) => r.a.canEdit !== false)], ['Comparison plants', rows.filter((r) => r.a.canEdit === false)]].filter(([, list]) => list.length).map(([label, list]) => (
        <div key={label} className="pd-fleet-group">
          {rows.some((r) => r.a.canEdit === false) && <h3>{label}</h3>}
          <ul>
            {list.map(({ a, now, today, kwp, online, share, yieldKwp, flag, status }) => (
              <li key={a.id}>
                <button type="button" aria-pressed={a.id === selectedId} onClick={() => onSelect(a.id)}>
                  <span className="pd-fleet-name"><i data-on={online} aria-hidden="true" />{a.name}</span>
                  {now != null && now > 0.02 ? <strong>{fmt(now, 2)}<em>kW</em></strong> : <strong>{fmt(today, 1)}<em>kWh today</em></strong>}
                  <span className="pd-fleet-status" data-tone={status.tone}>{status.label}</span>
                  {flag && <span className="pd-flag" data-soft>{flag}</span>}
                  {share != null && <span className="pd-fbar"><i style={{ width: `${Math.max(2, share)}%` }} /></span>}
                  <span className="pd-fleet-foot">{now != null && now > 0.02 ? <><b>{fmt(today, 1)}</b> kWh today</> : 'Idle'}{yieldKwp != null ? ` · ${fmt(yieldKwp, 2)} kWh/kWp` : ''}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

// The signed-in user's own plant is the page; every other plant is a comparison plant.
export default function Overview({ accounts, selectedAccountId, onSelectAccount, onOpenSettings, onOpenCompare, settings }) {
  const account = accounts.find((a) => a.id === selectedAccountId)
    || accounts.find((a) => a.isPrimary && a.canEdit !== false) || accounts.find((a) => a.canEdit !== false) || accounts[0];
  if (!account) {
    return (
      <section className="home-empty">
        <h1>Connect your plant</h1>
        <p>Sign in with FoxCloud to see your plant here.</p>
        <button className="home-btn" onClick={onOpenSettings}>Manage plants</button>
      </section>
    );
  }
  const others = accounts.filter((a) => a !== account);
  return (
    <>
    {accounts.length > 1 && <div className="pd"><FleetStrip accounts={accounts} selectedId={account.id} onSelect={(id) => { onSelectAccount?.(id); window.scrollTo({ top: 0, behavior: 'smooth' }); }} /></div>}
    <PlantDashboard
      key={account.id}
      account={account}
      otherCount={others.length}
      peerIds={others.filter((o) => isNearby(o, account)).map((o) => o.id)}
      peers={others.filter((o) => isNearby(o, account))}
      openRefs={others.filter((o) => o.siteMeta?.openRoof === true)}
      settings={settings}
      onOpenSettings={onOpenSettings}
      onOpenCompare={others.length > 0 ? onOpenCompare : onOpenSettings}
    />
    </>
  );
}

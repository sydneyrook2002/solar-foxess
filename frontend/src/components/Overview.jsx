import { isNearby } from '../geo';
import { sunTimes } from '../siteProfile';
import { useEffect, useState } from 'react';
import { getDeviceFaults } from '../api';
import { ChevronDown, Zap } from 'lucide-react';
import PlantDashboard from './PlantDashboard';
import { reportLine, useNow } from '../updating';

const num = (v) => { if (v == null || v === '') return null; const n = Number(v); return Number.isFinite(n) ? n : null; };
const fmt = (v, d = 1) => (v == null ? '–' : v.toLocaleString('en-IN', { maximumFractionDigits: d, minimumFractionDigits: d }));

// What the overview readings alone say about one plant. Daylight is the plant's own sun (45 minutes either side are left out, where
// output is too low to judge), not a fixed clock window: "Done for now" must only appear once the day is really over.
function readState(a) {
  const t = a.totals || {};
  // FoxESS not answering leaves the live totals at their empty zeros: that is 'unknown', never 'zero output'.
  // When it did answer earlier today, the server keeps that reading and says when it was taken: today's kWh stands, 'now' does not.
  const readDay = a.staleReading ? String(a.staleReading.readAt).slice(0, 10) : null;
  const earlierDay = !!readDay && readDay !== new Date(Date.now() + 19_800_000).toISOString().slice(0, 10);
  const readAt = a.staleReading ? `${earlierDay ? `${readDay.slice(8)}/${readDay.slice(5, 7)} ` : ''}${String(a.staleReading.readAt).slice(11, 16)}` : null;
  const down = a.staleReading?.source === 'saved' ? null : a.staleReading?.source === 'server' ? 'the app' : 'FoxESS';
  const noReading = !!readAt || a.status === 'error' || !!a.devices?.[0]?.realTimeError;
  const now = noReading ? null : num(t.generationPower); const today = earlierDay ? null : num(t.todayGeneration); const kwp = num(a.dcCapacityKwp);
  const solar = noReading ? null : num(t.pvPower); // what FoxESS calls Solar: power off the panels, before the inverter
  const online = !noReading && (a.devices || []).some((d) => d.status === 1);
  const faults = num(t.faultCount) ?? 0;
  const stamp = String(a.devices?.[0]?.lastUpdateTime || '');
  const lastTs = Date.parse(stamp.replace(' IST', '').replace(' ', 'T') + (/[zZ+]/.test(stamp) ? '' : '+05:30'));
  const stale = Number.isFinite(lastTs) && Date.now() - lastTs > 30 * 60_000;
  const hourIst = new Date(Date.now() + 19_800_000).getUTCHours();
  const lat = num(a.siteMeta?.latitude); const lon = num(a.siteMeta?.longitude);
  const sun = lat != null && lon != null ? sunTimes(new Date(Date.now() + 19_800_000).toISOString().slice(0, 10), lat, lon) : null;
  const daylight = sun ? Date.now() > sun.sunrise + 45 * 60_000 && Date.now() < sun.sunset - 45 * 60_000 : hourIst >= 9 && hourIst < 16;
  // No grid voltage means a power cut: the inverter stops by design and restarts about a minute after the grid is back.
  const gridDown = online && num(t.rVolt) != null && num(t.rVolt) < 50;
  const sn = a.devices?.[0]?.deviceSN || a.devices?.[0]?.sn || null;
  return { now, solar, today, kwp, online, faults, stale, daylight, gridDown, noReading, readAt, down, idle: !(now != null && now > 0.02), sn, stamp };
}

// Every plant at a glance: tap one to open its full page below.
function FleetStrip({ accounts, selectedId, onSelect }) {
  const [shut, setShut] = useState(() => { try { return localStorage.getItem('solar.fleet.shut') === '1'; } catch { return false; } });
  const toggle = () => setShut((v) => { try { localStorage.setItem('solar.fleet.shut', v ? '0' : '1'); } catch { /* ignore */ } return !v; });
  const ordered = [...accounts].sort((x, y) => (Number(y.canEdit !== false) - Number(x.canEdit !== false)) || (Number(!!y.isPrimary) - Number(!!x.isPrimary)));
  // Plants that are idle in daylight with no live fault: ask for today's fault log, because a short grid cut has already
  // cleared from the live count while the inverter is still restarting. One read per plant per new telemetry report.
  const [recent, setRecent] = useState({});
  const clockNow = useNow();
  const states = ordered.map((a) => ({ a, ...readState(a) }));
  const wanted = states.filter((x) => x.daylight && x.idle && x.online && x.faults === 0 && !x.gridDown && !x.noReading && x.sn);
  const wantedKey = wanted.map((x) => `${x.a.id}:${x.sn}:${x.stamp}`).join('|');
  useEffect(() => {
    let live = true;
    const day = new Date(Date.now() + 19_800_000).toISOString().slice(0, 10);
    wanted.forEach((x) => {
      getDeviceFaults(x.a.id, x.sn, day).then((res) => {
        const last = (res?.events || []).reduce((m, e) => (e.timestamp > (m?.timestamp || 0) ? e : m), null);
        if (live) setRecent((r) => ({ ...r, [x.a.id]: last ? { ts: last.timestamp, message: last.message || `fault ${last.code}` } : null }));
      }).catch(() => {});
    });
    return () => { live = false; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantedKey]);
  const rows = states.map(({ a, now, solar, today, kwp, online, faults, daylight, gridDown, idle, stale, noReading, readAt, down, stamp }) => {
    const ev = recent[a.id];
    const at = ev ? new Date(ev.ts + 19_800_000).toISOString().slice(11, 16) : null;
    const cut = ev && Date.now() - ev.ts < 20 * 60_000;
    const status = noReading ? { tone: 'warn', label: readAt ? (down ? `Can't reach ${down} · last reading ${readAt}` : `Saved reading ${readAt} · updating`) : 'No reading from FoxESS' }
      : gridDown ? { tone: 'bad', label: faults > 0 ? `Grid down · ${faults} fault${faults === 1 ? '' : 's'}` : 'Grid down' }
      : faults > 0 ? { tone: 'bad', label: `${faults} fault${faults === 1 ? '' : 's'}` }
      : daylight && (!online || stale) ? { tone: 'warn', label: online ? 'No data in daylight' : 'Inverter offline' }
      : !idle ? { tone: 'good', label: 'Producing' }
      : daylight && ev ? { tone: 'warn', label: cut ? `${ev.message} at ${at}, restarting` : `Stopped since ${ev.message} at ${at}` }
      : daylight && (today ?? 0) < 0.05 ? { tone: 'warn', label: 'Not producing in daylight' }
      : daylight ? { tone: 'warn', label: 'Stopped, sun is up' }
      : { tone: 'idle', label: today != null && today > 0.05 ? 'Done for now' : 'Idle' };
    const flag = !kwp ? 'Needs details' : null;
    // Silent in daylight: say when it was last heard from rather than calling it idle.
    const heard = !noReading && daylight && stale && stamp ? `Last heard ${stamp.slice(8, 10)}/${stamp.slice(5, 7)} ${stamp.slice(11, 16)}` : null;
    const reported = noReading || heard ? null : reportLine(stamp, clockNow);
    return { status, flag, readAt, heard, reported, a, now, solar, today, kwp, online, share: kwp && now != null ? Math.min(100, (now / kwp) * 100) : null, yieldKwp: kwp && today != null ? today / kwp : null };
  });
  const total = (key) => (rows.some((r) => r[key] != null) ? rows.reduce((s, r) => s + (r[key] || 0), 0) : null);
  const totalNow = total('solar') ?? total('now');
  const totalToday = total('today');
  return (
    <section className="pd-fleet" aria-label="All plants">
      <header>
        <h2><Zap size={15} aria-hidden="true" /> All plants</h2>
        <button type="button" className="pd-help pd-collapse" aria-expanded={!shut} aria-label={shut ? 'Show all plants' : 'Hide all plants'} onClick={toggle}><ChevronDown size={16} strokeWidth={1.8} style={{ transform: shut ? 'none' : 'rotate(180deg)', transition: 'transform .2s' }} /></button>
        <p>{rows.length} plants · <b>{fmt(totalNow, 2)} kW</b> solar now · <b>{fmt(totalToday, 2)} kWh</b> today</p>
      </header>
      {!shut && [['Your plants', rows.filter((r) => r.a.canEdit !== false)], ['Comparison plants', rows.filter((r) => r.a.canEdit === false)]].filter(([, list]) => list.length).map(([label, list]) => (
        <div key={label} className="pd-fleet-group">
          {rows.some((r) => r.a.canEdit === false) && <h3>{label}</h3>}
          <ul>
            {list.map(({ a, now, solar, today, kwp, online, share, yieldKwp, flag, status, readAt, heard, reported }) => (
              <li key={a.id}>
                <button type="button" aria-pressed={a.id === selectedId} data-updating={a.updating ? '' : undefined} aria-busy={a.updating || undefined} onClick={() => onSelect(a.id)}>
                  <span className="pd-fleet-name"><i data-on={online} aria-hidden="true" />{a.name}</span>
                  {now != null && now > 0.02 ? <strong>{fmt(solar ?? now, 2)}<em>{solar != null ? `kW solar · ${fmt(now, 2)} out` : 'kW out'}</em></strong> : <strong>{fmt(today, 2)}<em>kWh today</em></strong>}
                  <span className="pd-fleet-status" data-tone={status.tone}>{status.label}</span>
                  {flag && <span className="pd-flag" data-soft>{flag}</span>}
                  {share != null && <span className="pd-fbar"><i style={{ width: `${Math.max(2, share)}%` }} /></span>}
                  <span className="pd-fleet-foot">{now != null && now > 0.02 ? <><b>{fmt(today, 2)}</b> kWh today</> : readAt ? `As of ${readAt}` : heard ? heard : status.label === 'Inverter offline' ? (a.devices?.[0]?.generation?.todayUpTo ? `Up to ${String(a.devices[0].generation.todayUpTo).slice(11, 16)}` : 'Output unknown') : now == null ? 'Output unknown' : 'Idle'}{yieldKwp != null ? ` · ${fmt(yieldKwp, 2)} kWh/kWp` : ''}</span>
                  {reported && <span className="pd-fleet-foot">{a.updating ? 'Updating…' : reported}</span>}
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

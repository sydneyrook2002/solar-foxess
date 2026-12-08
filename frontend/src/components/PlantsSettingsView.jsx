import { Fragment, useEffect, useState } from 'react';
import { Activity, CheckCircle2, KeyRound, LogIn, LogOut, MapPin, Pencil, Plus, RefreshCw, SlidersHorizontal, Trash2, TriangleAlert, Users, Zap } from 'lucide-react';
import { Card } from './PlantDashboard';
import './dashboard.css';
import { getUsage, answerSuggestion, createAccount, deleteAccount, loginWithFoxess, testAccountConnection, updateAccount } from '../api';
import { distanceKm } from '../geo';
import { RoofThumb } from './Roof3D';
import SiteSetupEditor, { buildArraySpecSummary } from './SiteSetupEditor';

const REASONS = [
  [/^warmer/, 'Background refresh'], [/orientation-check/, 'Roof and sun'], [/\/weather/, 'Sunlight comparison'], [/\/history/, 'Day chart'],
  [/\/report$/, 'Daily totals'], [/\/faults/, 'Fault log'], [/^user:overview/, 'All plants screen'], [/^user:cleaning/, 'Cleaning advice'],
  [/^user:diagnostics/, 'Diagnostics'], [/^user:compare/, 'Compare screen'], [/^user:accounts$/, 'Plant list'], [/sunlight-check/, 'Sunlight check'], [/^user:accounts\/foxess-login/, 'Signing in'], [/^user:usage/, 'This screen'],
];
const reasonName = (raw) => REASONS.find(([re]) => re.test(raw))?.[1] || raw.replace(/^user:/, '');
// FoxESS addresses in plain words. Rows saved before the address was kept in full only have its last word.
const CALL_NAMES = {
  'real/query': 'Live reading', 'device/generation': "Today's total", generation: "Today's total", 'history/query': 'Day chart',
  'report/query': 'Energy totals', 'fault/history': 'Fault log', history: 'Fault log', query: 'Readings and charts',
  'user/getAccessCount': 'Allowance check (free)', getAccessCount: 'Allowance check (free)', 'device/list': 'Inverter list', 'plant/list': 'Plant list',
  'module/list': 'Logger list', list: 'Inverter and plant lists', 'device/detail': 'Inverter details', 'plant/detail': 'Plant details', detail: 'Inverter and plant details',
};
const OP_NAMES = {
  get_real_time_data: 'Live reading', get_generation: "Today's total", get_history_data: 'Day chart', get_report: 'Energy totals',
  get_fault_history: 'Fault log', get_access_count: 'Allowance check', list_devices: 'Inverter list', get_plant_list: 'Plant list',
  get_plant_detail: 'Plant details', get_device_detail: 'Inverter details', get_module_list: 'Logger list', get_scheduler: 'Schedule',
};
const clockAt = (seconds) => new Date(seconds * 1000).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false });
const CALL_GROUPS = [['today-live', "Today's data"], ['past-day', 'Older days'], ['metadata', 'Plant setup, no readings']];
const count = (n) => Number(n || 0).toLocaleString('en-IN');
const dayName = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });

// Leads with the one question that matters (are we near FoxESS's limit?), then each plant; the debugging lists stay folded away.
// The allowance figures are FoxESS's own (per plant key); the breakdowns underneath come from the app's log.
function UsageCard({ accounts, resetsIn, onRefresh }) {
  const [usage, setUsage] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    getUsage(7).then((u) => { if (live) setUsage(u); }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, []);
  const days = usage?.days || [];
  const today = days[0];
  const plants = accounts.map((acc) => {
    const total = Number(acc.apiQuota?.total || 0);
    const used = total > 0 ? Math.max(0, total - Number(acc.apiQuota.remaining ?? 0)) : null;
    return { id: acc.id, name: acc.name, total, used, pct: used != null ? (100 * used) / total : null };
  }).sort((a, b) => (b.used ?? -1) - (a.used ?? -1));
  const known = plants.filter((p) => p.used != null);
  const worst = known[0] && known.reduce((m, p) => (p.pct > m.pct ? p : m));
  const tight = worst?.pct >= 60;
  const usedAll = known.reduce((n, p) => n + p.used, 0);
  const asked = CALL_GROUPS.map(([purpose, label]) => {
    const rows = Object.entries(today?.calls || {}).filter(([key]) => key.startsWith(`${purpose}|`))
      .map(([key, n]) => [CALL_NAMES[key.split('|')[1]] || key.split('|')[1], n]);
    const named = rows.reduce((m, [name, n]) => m.set(name, (m.get(name) || 0) + n), new Map());
    return { purpose, label, total: today?.byPurpose?.[purpose] || 0, rows: [...named].sort((a, b) => b[1] - a[1]) };
  });
  const older = today?.byPurpose?.['past-day'] || 0;
  const mostInADay = Math.max(1, ...days.map((d) => d.total));
  const notes = (usage?.warnings || []).filter((w) => !w.includes('allowance'));
  const saved = usage?.saved || { database: 0, asleep: 0, byPlant: {} };
  const hours = usage?.byHour || [];
  const busiestHour = Math.max(1, ...hours);
  const firstHour = hours.findIndex((n) => n > 0);
  const since = firstHour > 0 ? String(firstHour).padStart(2, '0') : null;
  return (
    <Card title="FoxESS usage" icon={Activity} span="2" phoneShut
      subtitle={known.length ? `${count(usedAll)} calls used today · resets in ${resetsIn}` : 'FoxESS has not reported the allowance yet'}
      help="The app asks FoxESS for your readings; each request is one call. Each plant has its own key with its own daily allowance, which resets at 05:30 IST. The used figures are FoxESS's own count, refreshed every few minutes. When a plant runs out, its live readings pause until the reset.">
      {worst && (
        <p className="pd-alert" data-tone={tight ? 'error' : 'ok'}>
          {tight ? <TriangleAlert size={18} aria-hidden="true" /> : <CheckCircle2 size={18} aria-hidden="true" />}
          <span>{tight
            ? <><b>Running low.</b> {worst.name} has used {Math.round(worst.pct)}% of today's FoxESS allowance. At 100% its live readings pause until the reset.</>
            : <><b>Well within the limit.</b> The most any plant has used is {Math.round(worst.pct)}% of today's FoxESS allowance.</>}</span>
        </p>
      )}
      {failed && <p className="pd-foot">Could not load the app's call log.</p>}
      {usage?.sync?.last_error && <p className="pd-alert" data-tone="error"><TriangleAlert size={18} aria-hidden="true" /><span>Saving to the database had a problem: {usage.sync.last_error}</span></p>}
      <table className="pd-usage">
        <thead><tr><th scope="col">Plant</th><th scope="col">Used today</th><th scope="col">Share of daily allowance</th><th scope="col">Avoided</th></tr></thead>
        <tbody>
          {plants.map((p) => (
            <tr key={p.id}>
              <th scope="row">{p.name}</th>
              <td>{p.used != null ? `${count(p.used)} of ${count(p.total)}` : 'unknown'}</td>
              <td>{p.pct != null ? <><span className="pd-fbar" aria-hidden="true"><i data-tone={p.pct >= 60 ? 'warn' : 'green'} style={{ width: `${Math.min(100, Math.max(2, p.pct))}%` }} /></span><b>{Math.round(p.pct)}%</b></> : '–'}</td>
              <td>{count(saved.byPlant[p.name])}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <button type="button" className="pd-btn" onClick={onRefresh}><RefreshCw size={14} aria-hidden="true" /> Refresh</button>
      {today && (
        <>
          <h3 className="pd-usage-head">Were only today's readings asked for?</h3>
          <p className="pd-answer">{older === 0
            ? <><b>Yes.</b> Every reading asked from FoxESS today was today's. The rest was plant setup, which holds no readings.</>
            : <><b>Not entirely.</b> {count(older)} calls fetched older days that were not saved yet. Each is saved now and not asked again.</>}</p>
          <table className="pd-usage">
            <tbody>
              {asked.map((g) => (
                <tr key={g.purpose}>
                  <th scope="row">{g.label}{g.rows.length > 0 && <small>{g.rows.map(([name, n]) => `${name} ${count(n)}`).join(' · ')}</small>}</th>
                  <td>{count(g.total)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="pd-foot">This covers the {count(today.total)} calls the app logged.{usedAll > today.total ? ` FoxESS counts ${count(usedAll)}, so some calls are not in the log.` : ''}</p>
        </>
      )}
      {today && (
        <>
          <h3 className="pd-usage-head">Calls we avoided today</h3>
          <dl className="pd-kinds">
            <div><dt>Read from our database instead</dt><dd>{count(saved.database)}</dd></div>
            <div><dt>Skipped: inverter off or day done</dt><dd>{saved.asleep ? count(saved.asleep) : 'none yet'}</dd></div>
          </dl>
          {since != null && <p className="pd-foot">Counted from {since}:00 today.</p>}
        </>
      )}
      {hours.some((n) => n > 0) && (
        <>
          <h3 className="pd-usage-head">FoxESS calls by hour{since != null ? `, counted from ${since}:00` : ''}</h3>
          <ol className="pd-hours">
            {hours.map((n, h) => (
              <li key={h} title={`${String(h).padStart(2, '0')}:00, ${n} calls`}>
                <i style={{ height: n ? `${Math.max(6, (100 * n) / busiestHour)}%` : 0 }} aria-hidden="true" />
                <span>{h % 3 === 0 ? h : ''}</span>
                <em>{`${h}:00 ${n} calls`}</em>
              </li>
            ))}
          </ol>
        </>
      )}
      {days.length > 1 && (
        <>
          <h3 className="pd-usage-head">Calls the app logged, day by day</h3>
          <table className="pd-usage">
            <tbody>
              {days.map((d, n) => (
                <tr key={d.day}>
                  <th scope="row">{n === 0 ? 'Today so far' : dayName(d.day)}</th>
                  <td>{count(d.total)}</td>
                  <td><span className="pd-fbar" aria-hidden="true"><i style={{ width: `${Math.max(2, (100 * d.total) / mostInADay)}%` }} /></span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {(usage?.recent || []).length > 0 && (
        <>
          <h3 className="pd-usage-head">Latest calls and why</h3>
          <table className="pd-usage">
            <tbody>
              {usage.recent.map((c, n) => (
                <tr key={`${c.at}-${n}`}>
                  <th scope="row">{c.plant}: {OP_NAMES[c.op] || c.op}<small>{reasonName(c.reason)}{c.skipped ? ' · not sent, inverter off' : c.ok ? '' : ' · failed'}</small></th>
                  <td>{clockAt(c.at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {today && (
        <details className="pd-tech">
          <summary>Technical details</summary>
          {notes.map((w) => <p key={w} className="pd-foot">{w}</p>)}
          {(usage.byReason || []).length > 0 && (
            <>
              <h3 className="pd-usage-head">What started the calls (last 7 days)</h3>
              <table className="pd-usage">
                <thead><tr><th scope="col">Started by</th><th scope="col">Today</th><th scope="col">7 days</th></tr></thead>
                <tbody>{usage.byReason.slice(0, 8).map((r) => <tr key={r.reason}><th scope="row">{reasonName(r.reason)}</th><td>{count(r.today)}</td><td>{count(r.calls)}</td></tr>)}</tbody>
              </table>
            </>
          )}
          {(usage.db || []).length > 0 && (
            <>
              <h3 className="pd-usage-head">Database time (last 7 days)</h3>
              <table className="pd-usage">
                <thead><tr><th scope="col">Screen or job</th><th scope="col">Average</th><th scope="col">Slowest</th></tr></thead>
                <tbody>{usage.db.slice(0, 8).map((r) => <tr key={r.reason}><th scope="row">{reasonName(r.reason)}</th><td>{count(Math.round(r.ms / Math.max(1, r.requests)))} ms</td><td>{count(r.slowestMs)} ms</td></tr>)}</tbody>
              </table>
            </>
          )}
          {Object.keys(today.weather || {}).length > 0 && <p className="pd-foot">Sunlight data requests today: {Object.entries(today.weather).map(([k, n]) => `${k} ${n}`).join(' · ')}</p>}
          {usage.sync?.enabled && <p className="pd-foot">{usage.sync.pending ? `${usage.sync.pending} change(s) waiting to be saved to the database` : 'Everything is saved to the database'}</p>}
        </details>
      )}
    </Card>
  );
}

export default function PlantsSettingsView({ accounts, onDataChanged, session, onLogout }) {
  const [name, setName] = useState('');
  const [method, setMethod] = useState('login');
  const [foxUser, setFoxUser] = useState('');
  const [foxPass, setFoxPass] = useState('');
  const [allowCreateKey, setAllowCreateKey] = useState(false);
  const [needsKey, setNeedsKey] = useState(false);
  const [apiKey, setApiKey] = useState('');
  const [baseUrl, setBaseUrl] = useState('https://www.foxesscloud.com');
  const [testResult, setTestResult] = useState(null);
  const [testing, setTesting] = useState(false);
  const [savingPlant, setSavingPlant] = useState(false);
  const [plantError, setPlantError] = useState('');
  const [plantSuccess, setPlantSuccess] = useState('');
  const [editingId, setEditingId] = useState(null);
  const [editName, setEditName] = useState('');
  const [editDc, setEditDc] = useState('');
  const [editSiteMeta, setEditSiteMeta] = useState(null);
  const [editKey, setEditKey] = useState('');

  const ownedPlants = accounts.filter((account) => account.canEdit !== false);
  const comparisonPlants = accounts.filter((account) => account.canEdit === false);

  const handleLinkWithLogin = async (event) => {
    event.preventDefault();
    if (savingPlant) return;
    setSavingPlant(true);
    setPlantError('');
    setPlantSuccess('');
    try {
      const created = await createAccount({
        name: name.trim() || 'FoxESS plant',
        foxessUsername: foxUser.trim(),
        foxessPassword: foxPass,
        createIfMissing: allowCreateKey,
        forComparison: true,
      });
      setName('');
      setFoxUser('');
      setFoxPass('');
      setNeedsKey(false);
      setAllowCreateKey(false);
      setPlantSuccess(created.canEdit ? 'This plant is already in My plants.' : `Linked ${created.name} for comparison.`);
      await onDataChanged(true);
    } catch (error) {
      if (String(error.message).includes('No active FoxESS API key')) setNeedsKey(true);
      setPlantError(error.message);
    } finally {
      setSavingPlant(false);
    }
  };

  // Checks the FoxCloud login without linking anything. It never creates a key, even if the box below is ticked.
  const handleTestLogin = async () => {
    if (testing || !foxUser.trim() || !foxPass) return;
    setTesting(true);
    setPlantError('');
    setPlantSuccess('');
    setTestResult(null);
    try {
      const r = await loginWithFoxess({ username: foxUser.trim(), password: foxPass, createIfMissing: false });
      setTestResult({ deviceCount: r.deviceCount ?? 0, plant: r.plant || null, how: r.action === 'revealed' ? 'existing API key found and reused' : r.action });
      setNeedsKey(false);
    } catch (error) {
      if (String(error.message).includes('No active FoxESS API key')) setNeedsKey(true);
      setPlantError(error.message);
    } finally {
      setTesting(false);
    }
  };

  const handleTestKey = async () => {
    if (!apiKey.trim()) return;
    setTesting(true);
    setPlantError('');
    setPlantSuccess('');
    setTestResult(null);
    try {
      const result = await testAccountConnection(apiKey.trim(), baseUrl);
      if (!result.deviceCount) throw new Error('FoxESS accepted the key but returned no inverters.');
      setTestResult(result);
    } catch (error) {
      setPlantError(error.message);
    } finally {
      setTesting(false);
    }
  };

  const handleAddPlant = async (event) => {
    event.preventDefault();
    if (!testResult || savingPlant) return;
    setSavingPlant(true);
    setPlantError('');
    setPlantSuccess('');
    try {
      const created = await createAccount({
        name: name.trim() || testResult.plant?.stationName || 'FoxESS plant',
        apiKey: apiKey.trim(),
        baseUrl,
        forComparison: true,
      });
      setName('');
      setApiKey('');
      setTestResult(null);
      setPlantSuccess(created.canEdit ? 'This plant is already in My plants.' : 'Comparison plant linked.');
      await onDataChanged(true);
    } catch (error) {
      setPlantError(error.message);
    } finally {
      setSavingPlant(false);
    }
  };

  const SUGGESTION_LABEL = { latitude: 'Latitude', longitude: 'Longitude', facingDeg: 'Panels face', tiltDeg: 'Tilt', mounting: 'Mounting', dcCapacityKwp: 'Panel size', panelCount: 'Panel count', panelWatts: 'Panel watts' };
  const SHOWN_SUGGESTION = ['latitude', 'longitude', 'facingDeg', 'tiltDeg', 'mounting', 'dcCapacityKwp', 'panelCount', 'panelWatts'];
  const showValue = (key, v) => (v == null ? 'not set' : key === 'dcCapacityKwp' ? `${v} kWp` : key === 'facingDeg' ? `${Math.round(v)}°` : key === 'tiltDeg' ? `${Math.round(v)}°` : key === 'latitude' || key === 'longitude' ? Number(v).toFixed(5) : key === 'mounting' ? (v === 'flush' ? 'on the roof sheets' : 'on a frame') : String(v));
  const [reviewing, setReviewing] = useState('');
  const answer = async (acc, action) => {
    setReviewing(acc.id); setPlantError('');
    try {
      await answerSuggestion(acc.id, action);
      setPlantSuccess(action === 'accept' ? `Done. ${acc.name} now uses these details, and everyone comparing it sees them as yours.` : 'Suggestion dismissed.');
      await onDataChanged(true);
    } catch (err) {
      setPlantError(err.message);
    } finally {
      setReviewing('');
    }
  };

  const startEdit = (acc) => {
    setEditingId(acc.id);
    setEditName(acc.name || '');
    setEditDc(acc.dcCapacityKwp ? String(acc.dcCapacityKwp) : '');
    setEditSiteMeta(acc.siteMeta || null);
    setEditKey('');
  };

  const handleSaveEdit = async (accId) => {
    setSavingPlant(true);
    setPlantError('');
    try {
      const dcTrim = editDc.trim();
      const specSummary = buildArraySpecSummary(editSiteMeta);
      const saved = await updateAccount(accId, {
        name: editName.trim() || undefined,
        apiKey: editKey.trim() || undefined,
        dcCapacityKwp: dcTrim ? Number(dcTrim) : null,
        clearDcCapacity: !dcTrim,
        arraySpec: specSummary || null,
        clearArraySpec: !specSummary,
        siteMeta: editSiteMeta || null,
        clearSiteMeta: !editSiteMeta,
      });
      setEditingId(null);
      setPlantSuccess(saved?.detailsSaved === 'shared' ? 'Saved. These details are now shared with everyone comparing this plant, marked as unverified.'
        : saved?.detailsSaved === 'locked' ? 'Saved for you only. Another user updated the shared details in the last 24 hours.'
        : saved?.detailsSaved === 'private' ? 'Saved for you only. The plant owner has already entered these details.' : 'Plant updated.');
      await onDataChanged(true);
    } catch (err) {
      setPlantError(err.message);
    } finally {
      setSavingPlant(false);
    }
  };

  const handleDelete = async (acc) => {
    const isViewer = acc.canEdit === false;
    const msg = isViewer
      ? `Unlink read-only comparison plant "${acc.name}" from your view? (Does not affect the owner's data.)`
      : `Remove "${acc.name}" from monitored plants?`;
    if (!window.confirm(msg)) return;
    setPlantError('');
    try {
      await deleteAccount(acc.id);
      setPlantSuccess(isViewer ? `Unlinked ${acc.name}.` : `Removed ${acc.name}.`);
      await onDataChanged(true);
    } catch (err) {
      setPlantError(err.message);
    }
  };

  // FoxESS counts a day from 00:00 UTC, which is 05:30 IST.
  const resetsIn = (() => {
    const now = new Date();
    const next = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1);
    const mins = Math.max(1, Math.round((next - now.getTime()) / 60000));
    return `${Math.floor(mins / 60)} h ${String(mins % 60).padStart(2, '0')} m`;
  })();
  const gapsOf = (acc) => {
    const m = acc.siteMeta || {};
    const g = [];
    if (!(Number(m.latitude) || Number(m.longitude))) g.push('location');
    if (!m.panelCount || !m.panelWatts) g.push('panel count');
    if (!Number.isFinite(Number(m.facingDeg)) || !Number.isFinite(Number(m.tiltDeg))) g.push('direction and tilt');
    return g;
  };

  // Called as a plain function, not used as a component: a component defined inside this one is a new type on every
  // render, so React would rebuild the row (and close the phone keyboard) after every keystroke.
  const renderPlantRow = (acc) => {
    const devices = acc.devices || [];
    const online = devices.filter((d) => d.status === 1).length;
    const owner = acc.canEdit !== false;
    const gaps = gapsOf(acc);
    const detectedStrings = devices[0]?.metricMap
      ? Object.keys(devices[0].metricMap).filter((k) => /^pv\d+(Power|Volt|Current)$/.test(k) && Number(devices[0].metricMap[k]?.value) > 0).map((k) => k.match(/^pv\d+/)[0].toUpperCase()).filter((v, i, a) => a.indexOf(v) === i)
      : [];
    if (editingId === acc.id) {
      return (
        <li className="pd-plant pd-plant-edit">
          <div className="pd-fields">
            {owner && <label>Plant name<input type="text" value={editName} onChange={(e) => setEditName(e.target.value)} /></label>}
            {owner && <label>New API key (optional)<input type="password" value={editKey} onChange={(e) => setEditKey(e.target.value)} placeholder="Keep current key" autoComplete="off" /></label>}
            {!owner && <p className="pd-foot">These are your own notes about {acc.name}. They are used only for your comparisons and never change the owner's plant.</p>}
          </div>
          <SiteSetupEditor siteMeta={editSiteMeta} dcCapacityKwp={editDc} detectedStrings={detectedStrings} onChangeMeta={setEditSiteMeta} onChangeDc={setEditDc} defaultMapOpen={editSiteMeta?.latitude == null || editSiteMeta?.longitude == null} />
          <div className="pd-actions">
            <button type="button" className="pd-btn primary" onClick={() => handleSaveEdit(acc.id)} disabled={savingPlant}>{savingPlant ? 'Saving…' : 'Save changes'}</button>
            <button type="button" className="pd-btn" onClick={() => setEditingId(null)}>Cancel</button>
          </div>
        </li>
      );
    }
    return (
      <li className="pd-plant">
        <RoofThumb meta={acc.siteMeta} />
        <div className="pd-plant-main">
          <div className="pd-plant-name">
            <i className="pd-status" data-on={online > 0} aria-hidden="true" />
            <strong>{acc.name}</strong>
            <span className="pd-tag" data-tone={owner ? 'accent' : undefined}>{owner ? 'Yours' : 'Read-only'}</span>
          </div>
          <p>
            {[acc.siteMeta?.locationLabel || acc.plant?.city, acc.siteMeta?.facingCardinal ? `faces ${acc.siteMeta.facingCardinal}` : 'direction not set', acc.dcCapacityKwp && `${acc.dcCapacityKwp} kWp`, `${devices.length} inverter${devices.length === 1 ? '' : 's'}`, acc.error ? 'connection unavailable' : devices.length ? `${online} online` : 'none found'].filter(Boolean).join(' · ')}
          </p>
          {(() => {
            const m = acc.siteMeta;
            if (m?.latitude == null || m?.longitude == null) return <p className="pd-plant-loc">No location pinned yet.</p>;
            const others = accounts.filter((o) => o.id !== acc.id && o.siteMeta?.latitude != null).map((o) => ({ n: o.name, km: distanceKm(acc, o) })).filter((o) => o.km != null).sort((a, b) => a.km - b.km);
            const near = others[0];
            const fmt = (km) => (km < 1 ? `${Math.max(1, Math.round(km * 1000))} m` : `${km.toFixed(km < 10 ? 1 : 0)} km`);
            return (
              <p className="pd-plant-loc"><MapPin size={12} aria-hidden="true" /> {Number(m.latitude).toFixed(5)}, {Number(m.longitude).toFixed(5)}{near ? ` · ${fmt(near.km)} from ${near.n}` : ''}
                {near && near.km < 0.05 && <span className="pd-plant-gap"> · almost the same spot as {near.n}: check the pin is on this plant's roof</span>}
              </p>
            );
          })()}
          {owner && acc.suggestion?.fields?.some((f) => SHOWN_SUGGESTION.includes(f.key)) && (
            <div className="pd-suggest" role="group" aria-label={`Details others suggested for ${acc.name}`}>
              <strong>Someone comparing {acc.name} suggested different details</strong>
              <ul>{acc.suggestion.fields.filter((f) => SHOWN_SUGGESTION.includes(f.key)).map((f) => <li key={f.key}><span>{SUGGESTION_LABEL[f.key]}</span> <s>{showValue(f.key, f.mine)}</s> → <b>{showValue(f.key, f.suggested)}</b></li>)}</ul>
              <p className="pd-foot">If you accept, these become your plant's details for everyone comparing it. If you dismiss, they are thrown away.</p>
              <div className="pd-actions">
                <button type="button" className="pd-btn primary" disabled={reviewing === acc.id} onClick={() => answer(acc, 'accept')}>Use these</button>
                <button type="button" className="pd-btn" disabled={reviewing === acc.id} onClick={() => answer(acc, 'dismiss')}>Keep mine</button>
                <button type="button" className="pd-btn" onClick={() => startEdit(acc)}>Edit first</button>
              </div>
            </div>
          )}
          {gaps.length > 0 && <p className="pd-plant-gap"><TriangleAlert size={13} aria-hidden="true" /> Add {gaps.join(', ')} for {owner ? 'sharper insights' : 'fairer comparisons'}</p>}
        </div>
        <div className="pd-plant-actions">
          <button type="button" className="pd-btn" onClick={() => startEdit(acc)}><Pencil size={14} aria-hidden="true" /> {gaps.length ? 'Add details' : 'Edit'}</button>
          <button type="button" className="pd-btn danger" onClick={() => handleDelete(acc)} aria-label={`${owner ? 'Remove' : 'Unlink'} ${acc.name}`}><Trash2 size={14} aria-hidden="true" /><span>{owner ? 'Remove' : 'Unlink'}</span></button>
        </div>
      </li>
    );
  };

  return (
    <div className="pd pd-settings">
      <header className="pd-header">
        <div>
          <div className="pd-title"><h1>Settings</h1></div>
          <p className="pd-sub"><SlidersHorizontal size={13} aria-hidden="true" />Your plants, comparison plants and data limits</p>
        </div>
      </header>

      {plantError && <p className="pd-alert" data-tone="error" role="alert">{plantError}</p>}
      {plantSuccess && <p className="pd-alert" data-tone="ok" role="status"><CheckCircle2 size={15} aria-hidden="true" /> {plantSuccess}</p>}

      <div className="pd-grid">
        <Card title="Account" icon={LogOut} span="2" subtitle={session?.authRequired ? `Signed in as ${session.username || 'your FoxCloud account'}` : 'Local preview, no sign-in needed'}>
          {session?.authRequired
            ? <button type="button" className="pd-btn danger" onClick={onLogout}><LogOut size={14} aria-hidden="true" /> Sign out</button>
            : <p className="pd-foot">Sign-in is switched off while running locally in preview mode.</p>}
        </Card>

        <Card title="My plants" icon={MapPin} span="2" subtitle={`${ownedPlants.length} from your FoxCloud account`}
          help="These come from the FoxCloud account you signed in with. Add the location, panel count and roof direction so insights can judge shade, dirt and orientation instead of guessing.">
          {ownedPlants.length === 0 ? <p className="pd-empty">No plants from your FoxCloud account are available yet.</p> : <ul className="pd-plants">{ownedPlants.map((a) => <Fragment key={a.id}>{renderPlantRow(a)}</Fragment>)}</ul>}
        </Card>

        <Card title="Comparison plants" icon={Users} span="2" subtitle={comparisonPlants.length ? `${comparisonPlants.length} linked, read-only` : 'Plants you measure yourself against'}>
          {comparisonPlants.length === 0 ? <p className="pd-empty">No comparison plants linked yet.</p> : <ul className="pd-plants">{comparisonPlants.map((a) => <Fragment key={a.id}>{renderPlantRow(a)}</Fragment>)}</ul>}
          <div className="pd-addbox" id="connect-plant">
            <h3 className="pd-sub3"><Plus size={14} aria-hidden="true" /> Add a comparison plant</h3>
            <div className="pd-seg" role="group" aria-label="Connection method">
              <button type="button" aria-selected={method === 'login'} disabled={savingPlant || testing} onClick={() => { setMethod('login'); setTestResult(null); setPlantError(''); }}><LogIn size={14} aria-hidden="true" /> FoxCloud login</button>
              <button type="button" aria-selected={method === 'key'} disabled={savingPlant || testing} onClick={() => { setMethod('key'); setTestResult(null); setPlantError(''); }}><KeyRound size={14} aria-hidden="true" /> API key</button>
            </div>
            {method === 'login' ? (
              <form onSubmit={handleLinkWithLogin} className="pd-form">
                <p className="pd-foot">Use the FoxCloud username and password of the plant to compare with. Its existing API key is reused, nothing on that account changes, access is read-only and the password is not stored.</p>
                <div className="pd-fields">
                  <label>FoxCloud username or email<input value={foxUser} maxLength={120} autoComplete="off" disabled={savingPlant || testing} onChange={(e) => { setFoxUser(e.target.value); setTestResult(null); }} /></label>
                  <label>Password<input type="password" value={foxPass} maxLength={200} autoComplete="new-password" disabled={savingPlant || testing} onChange={(e) => { setFoxPass(e.target.value); setTestResult(null); }} /></label>
                  <label>Label (optional)<input maxLength={80} value={name} onChange={(e) => setName(e.target.value)} /></label>
                </div>
                {needsKey && (
                  <label className="pd-check"><input type="checkbox" checked={allowCreateKey} onChange={(e) => setAllowCreateKey(e.target.checked)} /><span>This account has no API key yet. Create one (existing keys are never changed).</span></label>
                )}
                {method === 'login' && testResult && (
                  <p className="pd-alert" data-tone="ok"><CheckCircle2 size={15} aria-hidden="true" /> Connected · {testResult.deviceCount} inverter{testResult.deviceCount === 1 ? '' : 's'}{testResult.plant?.capacityKwp ? ` · ${testResult.plant.capacityKwp} kWp` : ''}{testResult.plant?.city ? ` · ${testResult.plant.city}` : ''} · {testResult.how}. Nothing was linked yet.</p>
                )}
                <div className="pd-actions">
                  <button type="button" className="pd-btn" onClick={handleTestLogin} disabled={testing || savingPlant || foxUser.trim().length < 2 || !foxPass}><Zap size={14} aria-hidden="true" /> {testing ? 'Testing…' : 'Test connection'}</button>
                  <button type="submit" className="pd-btn primary" disabled={testing || savingPlant || foxUser.trim().length < 2 || !foxPass}><Plus size={14} aria-hidden="true" /> {savingPlant ? 'Linking…' : 'Link plant'}</button>
                </div>
              </form>
            ) : (
              <form onSubmit={handleAddPlant} className="pd-form">
                <p className="pd-foot">Use an Open API key the plant owner shared with you. Access is read-only.</p>
                <div className="pd-fields">
                  <label>Open API key<input type="password" autoComplete="off" value={apiKey} disabled={testing || savingPlant} onChange={(e) => { setApiKey(e.target.value); setTestResult(null); }} /></label>
                  <label>Region
                    <select value={baseUrl} disabled={testing || savingPlant} onChange={(e) => { setBaseUrl(e.target.value); setTestResult(null); }}>
                      <option value="https://www.foxesscloud.com">Global / EU</option>
                      <option value="https://portal.foxesscloud.us">United States</option>
                    </select>
                  </label>
                  <label>Label (optional)<input maxLength={80} value={name} onChange={(e) => setName(e.target.value)} placeholder="Use the FoxCloud plant name" /></label>
                </div>
                {testResult && (
                  <p className="pd-alert" data-tone="ok"><CheckCircle2 size={15} aria-hidden="true" /> Connected · {testResult.deviceCount} inverter{testResult.deviceCount === 1 ? '' : 's'}{testResult.plant?.capacityKwp ? ` · ${testResult.plant.capacityKwp} kWp` : ''}{testResult.plant?.city ? ` · ${testResult.plant.city}` : ''}</p>
                )}
                <div className="pd-actions">
                  <button type="button" className="pd-btn" onClick={handleTestKey} disabled={testing || savingPlant || !apiKey.trim()}><Zap size={14} aria-hidden="true" /> {testing ? 'Testing…' : 'Test connection'}</button>
                  <button type="submit" className="pd-btn primary" disabled={testing || savingPlant || !testResult}><Plus size={14} aria-hidden="true" /> {savingPlant ? 'Linking…' : 'Link plant'}</button>
                </div>
              </form>
            )}
          </div>
        </Card>

        {accounts.length > 0 && <UsageCard accounts={accounts} resetsIn={resetsIn} onRefresh={() => onDataChanged(true)} />}
      </div>
    </div>
  );
}

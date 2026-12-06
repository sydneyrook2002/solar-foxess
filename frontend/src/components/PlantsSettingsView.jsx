import { Fragment, useEffect, useState } from 'react';
import { Activity, CheckCircle2, KeyRound, LogIn, LogOut, MapPin, Pencil, Plus, RefreshCw, SlidersHorizontal, Trash2, TriangleAlert, Users, Zap } from 'lucide-react';
import { Card } from './PlantDashboard';
import './dashboard.css';
import { getUsage, answerSuggestion, createAccount, deleteAccount, loginWithFoxess, testAccountConnection, updateAccount } from '../api';
import { distanceKm } from '../geo';
import SiteSetupEditor, { buildArraySpecSummary } from './SiteSetupEditor';

function UsageCard() {
  const [usage, setUsage] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    getUsage(7).then((u) => { if (live) setUsage(u); }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, []);
  const days = usage?.days || [];
  const today = days[0];
  const labels = { 'today-live': "Today's live readings", 'past-day': 'Finished days (one-time fetch)', metadata: 'Plant details and quota' };
  const meaning = usage?.meaning || {};
  const pastDay = today?.byPurpose?.['past-day'] || 0;
  return (
    <Card title="FoxESS calls made" icon={Activity} span="2" phoneShut
      subtitle={failed ? 'Could not load the call log' : today ? `${today.total} today` : usage ? 'None recorded yet' : 'Loading…'}
      help="Every request this server sends to FoxESS, counted per day and per plant. Only today's live readings should keep growing. Finished days are fetched once, stored, and then cost nothing.">
      {today && (
        <ul className="pd-quotas">
          {Object.keys(labels).map((k) => (
            <li key={k} title={meaning[k]}>
              <strong>{labels[k]}</strong>
              <span> {today.byPurpose?.[k] || 0}</span>
              {k === 'past-day' && pastDay > 0 && <span className="pd-plant-gap"> · fetched once, should drop to 0 once stored</span>}
            </li>
          ))}
          {Object.entries(today.byPlant || {}).map(([plant, n]) => <li key={plant}><strong>{plant}</strong><span> {n}</span></li>)}
        </ul>
      )}
      {usage?.sync?.enabled && (
        <p className="pd-foot">
          Local copy of the database: {usage.sync.pending ? `${usage.sync.pending} change(s) waiting to reach Neon` : 'everything is saved to Neon'}
          {usage.sync.last_error ? ` · last problem: ${usage.sync.last_error}` : ''}
        </p>
      )}
      {(usage?.warnings || []).length > 0 && (
        <ul className="pd-quotas">
          {usage.warnings.map((w) => <li key={w}><TriangleAlert size={14} aria-hidden="true" /> <strong>{w}</strong></li>)}
        </ul>
      )}
      {(usage?.quota || []).length > 0 && (
        <>
          <p className="pd-foot"><strong>Daily allowance used (busiest FoxESS call per plant, limit {usage.quota[0].limit}):</strong></p>
          <ul className="pd-quotas">
            {usage.quota.map((q) => <li key={q.plant}><strong>{q.plant}</strong><span> {q.usedPct}% · {q.busiestCalls} {q.busiestOp}</span></li>)}
          </ul>
        </>
      )}
      {(usage?.byReason || []).length > 0 && (
        <>
          <p className="pd-foot"><strong>Why were FoxESS calls made?</strong> (last 7 days; {meaning.reasons})</p>
          <ul className="pd-quotas">
            {usage.byReason.slice(0, 8).map((r) => (
              <li key={r.reason}><strong>{r.reason}</strong><span> {r.calls} calls{r.skipped ? ` · ${r.skipped} avoided` : ''} · {r.today} today</span></li>
            ))}
          </ul>
        </>
      )}
      {(usage?.db || []).length > 0 && (
        <>
          <p className="pd-foot"><strong>Database cost per screen or job</strong> (queries, time)</p>
          <ul className="pd-quotas">
            {usage.db.slice(0, 8).map((r) => (
              <li key={r.reason}><strong>{r.reason}</strong><span> {r.requests} requests · {r.queries} queries · avg {Math.round(r.ms / Math.max(1, r.requests))} ms · slowest {r.slowestMs} ms</span></li>
            ))}
          </ul>
        </>
      )}
      {Object.keys(usage?.days?.[0]?.weather || {}).length > 0 && (
        <p className="pd-foot">Sunlight data requests today: {Object.entries(usage.days[0].weather).map(([k, n]) => `${k} ${n}`).join(' · ')}</p>
      )}
      {days.length > 1 && <p className="pd-foot">Last days: {days.slice(1).map((d) => `${d.day.slice(5)}: ${d.total}`).join(' · ')}</p>}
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
  const quotaAccounts = accounts.filter((acc) => acc.apiQuota && Number(acc.apiQuota.total) > 0);
  const noQuota = accounts.filter((acc) => !(acc.apiQuota && Number(acc.apiQuota.total) > 0));
  const totalQuotaRemaining = quotaAccounts.reduce((sum, acc) => sum + Number(acc.apiQuota.remaining ?? 0), 0);
  const totalQuotaLimit = quotaAccounts.reduce((sum, acc) => sum + Number(acc.apiQuota.total ?? 0), 0);
  const totalQuotaPct = totalQuotaLimit > 0 ? Math.round((totalQuotaRemaining / totalQuotaLimit) * 100) : null;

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
        <div className="pd-plant-main">
          <div className="pd-plant-name">
            <i className="pd-status" data-on={online > 0} aria-hidden="true" />
            <strong>{acc.name}</strong>
            <span className="pd-tag" data-tone={owner ? 'accent' : undefined}>{owner ? 'Yours' : 'Read-only'}</span>
          </div>
          <p>
            {[acc.siteMeta?.locationLabel || acc.plant?.city, acc.dcCapacityKwp && `${acc.dcCapacityKwp} kWp`, `${devices.length} inverter${devices.length === 1 ? '' : 's'}`, acc.error ? 'connection unavailable' : devices.length ? `${online} online` : 'none found'].filter(Boolean).join(' · ')}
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

        {accounts.length > 0 && <UsageCard />}

        {accounts.length > 0 && (
          <Card title="Data allowance" icon={Activity} span="2" phoneShut
            subtitle={quotaAccounts.length ? `${totalQuotaRemaining.toLocaleString('en-IN')} of ${totalQuotaLimit.toLocaleString('en-IN')} FoxESS calls left today (${totalQuotaPct}%) · resets in ${resetsIn}` : 'Allowance not available right now'}
            help="FoxESS limits how many requests each API key can make per day. The allowance resets at 05:30 IST. When a key runs out, its live readings pause and the last ones are shown. Each plant, yours or a comparison plant, has its own key and its own allowance.">
            <ul className="pd-quotas">
              {quotaAccounts.map((acc) => {
                const total = Number(acc.apiQuota.total || 0);
                const remaining = Math.max(0, Number(acc.apiQuota.remaining ?? 0));
                const pct = total > 0 ? Math.max(0, Math.min(100, Math.round((remaining / total) * 100))) : 0;
                return (
                  <li key={acc.id}>
                    <div><strong>{acc.name}{acc.canEdit === false && <em> · comparison</em>}</strong><span>{pct}% left</span></div>
                    <span className="pd-track" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={`${acc.name} quota left`}><i style={{ width: `${pct}%`, background: pct >= 40 ? undefined : pct >= 15 ? '#f59e0b' : '#ef4444' }} /></span>
                    <small>{remaining.toLocaleString('en-IN')} left · {(total - remaining).toLocaleString('en-IN')} used today · resets 05:30 IST (in {resetsIn})</small>
                    {pct < 15 && <small className="pd-quota-warn">{remaining === 0 ? `Used up. Live readings are paused until it resets in ${resetsIn} (05:30 IST); the last readings are shown.` : `Running low. At zero, live readings pause until it resets in ${resetsIn} (05:30 IST).`}</small>}
                  </li>
                );
              })}
              {noQuota.map((acc) => (
                <li key={acc.id}>
                  <div><strong>{acc.name}{acc.canEdit === false && <em> · comparison</em>}</strong><span>unavailable</span></div>
                  <small>{acc.status === 'error' ? 'This plant could not be reached, so its allowance is unknown.' : 'FoxESS did not report an allowance for this key.'}</small>
                </li>
              ))}
            </ul>
            <button type="button" className="pd-btn" onClick={() => onDataChanged(true)}><RefreshCw size={14} aria-hidden="true" /> Refresh</button>
          </Card>
        )}
      </div>
    </div>
  );
}

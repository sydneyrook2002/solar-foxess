import { useRef, useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Copy,
  Database,
  Download,
  Edit3,
  Lock,
  Plus,
  RefreshCw,
  Save,
  Server,
  ShieldCheck,
  Trash2,
  Upload,
  Zap,
} from 'lucide-react';
import {
  EXPORT_CONFIG_URL,
  createAccount,
  deleteAccount,
  fetchConfigSnapshot,
  importConfigSnapshot,
  loginWithFoxess,
  testAccountConnection,
  updateAccount,
  updateAppSettings,
  updateDashboardCredentials,
} from '../api';
import SiteSetupEditor, { buildArraySpecSummary } from './SiteSetupEditor';

const CURRENCY_PRESETS = [
  { code: 'INR', symbol: '₹', defaultTariff: 8.0, label: 'INR (₹/kWh)' },
  { code: 'USD', symbol: '$', defaultTariff: 0.16, label: 'USD ($/kWh)' },
  { code: 'EUR', symbol: '€', defaultTariff: 0.28, label: 'EUR (€/kWh)' },
  { code: 'GBP', symbol: '£', defaultTariff: 0.25, label: 'GBP (£/kWh)' },
  { code: 'AUD', symbol: 'A$', defaultTariff: 0.3, label: 'AUD (A$/kWh)' },
];

export default function PlantsSettingsView({ accounts, settings, session, onSessionUpdated, onDataChanged, onPlantAdded }) {
  const [name, setName] = useState('');
  const [connectMode, setConnectMode] = useState('login');
  const [foxessUsername, setFoxessUsername] = useState('');
  const [foxessPassword, setFoxessPassword] = useState('');
  const [createIfMissing, setCreateIfMissing] = useState(true);
  const [apiKey, setApiKey] = useState('');
  const [baseUrl, setBaseUrl] = useState('https://www.foxesscloud.com');
  const [dcCapacityKwp, setDcCapacityKwp] = useState('');
  const [siteMeta, setSiteMeta] = useState(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [savingPlant, setSavingPlant] = useState(false);
  const [plantError, setPlantError] = useState('');
  const [plantSuccess, setPlantSuccess] = useState('');

  const [editingId, setEditingId] = useState(null);
  const [editName, setEditName] = useState('');
  const [editDc, setEditDc] = useState('');
  const [editSiteMeta, setEditSiteMeta] = useState(null);
  const [editKey, setEditKey] = useState('');
  const [editFoxUser, setEditFoxUser] = useState('');
  const [editFoxPass, setEditFoxPass] = useState('');
  const [editCreateMissing, setEditCreateMissing] = useState(true);

  const [currencyCode, setCurrencyCode] = useState(settings?.currencyCode || 'INR');
  const [currencySymbol, setCurrencySymbol] = useState(settings?.currencySymbol || '₹');
  const [tariffPerKwh, setTariffPerKwh] = useState(String(settings?.tariffPerKwh ?? 8.0));
  const [co2KgPerKwh, setCo2KgPerKwh] = useState(String(settings?.co2KgPerKwh ?? 0.82));
  const [savingSettings, setSavingSettings] = useState(false);
  const [settingsMsg, setSettingsMsg] = useState('');

  const [importMsg, setImportMsg] = useState('');
  const [copyMsg, setCopyMsg] = useState('');
  const fileInputRef = useRef(null);

  const [curPw, setCurPw] = useState('');
  const [loginUser, setLoginUser] = useState(session?.username && session.username !== 'local' ? session.username : 'solar');
  const [newPw, setNewPw] = useState('');
  const [savingAuth, setSavingAuth] = useState(false);
  const [authMsg, setAuthMsg] = useState('');
  const [authErr, setAuthErr] = useState('');
  const isMember = session?.owner === false;
  const onboarding = isMember && accounts.length === 0;
  const minimumPasswordLength = isMember ? 12 : 4;

  const applyConnectionPreview = (res) => {
    setTestResult(res);
    if (res.apiKey) setApiKey(res.apiKey);
    if (!name.trim() && res.plant?.stationName) {
      setName(res.plant.stationName);
    }
    if (!dcCapacityKwp && res.plant?.capacityKwp) {
      setDcCapacityKwp(String(res.plant.capacityKwp));
    }
  };

  const handleTestKey = async () => {
    setTesting(true);
    setPlantError('');
    setTestResult(null);
    try {
      let res;
      if (connectMode === 'login' && !apiKey.trim()) {
        if (!foxessUsername.trim() || !foxessPassword) {
          setPlantError('Enter your FoxESS username and password first.');
          return;
        }
        res = await loginWithFoxess({
          username: foxessUsername.trim(),
          password: foxessPassword,
          baseUrl: baseUrl.trim(),
          createIfMissing,
        });
      } else {
        if (!apiKey.trim()) {
          setPlantError('Enter a FoxESS API key first.');
          return;
        }
        res = await testAccountConnection(apiKey.trim(), baseUrl.trim());
      }
      if (!res.deviceCount) {
        setPlantError('FoxESS accepted the credentials, but this account has no visible inverters.');
        return;
      }
      applyConnectionPreview(res);
    } catch (err) {
      setPlantError(err.message);
    } finally {
      setTesting(false);
    }
  };

  const handleAddPlant = async (e) => {
    e.preventDefault();
    const hasManualKey = Boolean(apiKey.trim());
    const hasFoxLogin = Boolean(foxessUsername.trim() && foxessPassword);
    if (!hasManualKey && !hasFoxLogin) {
      setPlantError(
        connectMode === 'login'
          ? 'Enter your FoxESS username and password (or switch to Paste API key).'
          : 'FoxESS API key is required.'
      );
      return;
    }
    setSavingPlant(true);
    setPlantError('');
    setPlantSuccess('');
    try {
      let resolvedKey = apiKey.trim();
      let resolvedPreview = testResult;
      if (!resolvedKey) {
        resolvedPreview = await loginWithFoxess({
          username: foxessUsername.trim(),
          password: foxessPassword,
          baseUrl: baseUrl.trim(),
          createIfMissing,
        });
        resolvedKey = resolvedPreview.apiKey;
      } else if (!resolvedPreview) {
        resolvedPreview = await testAccountConnection(resolvedKey, baseUrl.trim());
      }
      if (!resolvedPreview?.deviceCount) throw new Error('This FoxESS account has no visible inverters.');

      const resolvedName = name.trim() || resolvedPreview.plant?.stationName || foxessUsername.trim() || 'FoxESS Plant';
      const dcVal = dcCapacityKwp.trim() ? Number(dcCapacityKwp) : null;
      const specSummary = buildArraySpecSummary(siteMeta);
      const created = await createAccount({
        name: resolvedName,
        apiKey: resolvedKey,
        baseUrl: baseUrl.trim() || 'https://www.foxesscloud.com',
        dcCapacityKwp: dcVal && dcVal > 0 ? dcVal : null,
        arraySpec: specSummary || null,
        siteMeta: siteMeta || null,
      });
      setName('');
      setApiKey('');
      setFoxessUsername('');
      setFoxessPassword('');
      setDcCapacityKwp('');
      setSiteMeta(null);
      setTestResult(null);
      setPlantSuccess(
        resolvedPreview.action === 'created'
          ? 'New FoxESS API key created automatically and plant connected.'
          : resolvedPreview.action === 'revealed'
            ? 'Existing FoxESS API key extracted and plant connected.'
            : 'Plant added and telemetry refreshed.'
      );
      await onDataChanged(true);
      onPlantAdded?.(created.id);
    } catch (err) {
      setPlantError(err.message);
    } finally {
      setSavingPlant(false);
    }
  };

  const startEdit = (acc) => {
    setEditingId(acc.id);
    setEditName(acc.name || '');
    setEditDc(acc.dcCapacityKwp ? String(acc.dcCapacityKwp) : '');
    setEditSiteMeta(acc.siteMeta || null);
    setEditKey('');
    setEditFoxUser('');
    setEditFoxPass('');
    setEditCreateMissing(true);
  };

  const handleSaveEdit = async (accId) => {
    setSavingPlant(true);
    setPlantError('');
    try {
      const dcTrim = editDc.trim();
      const specSummary = buildArraySpecSummary(editSiteMeta);
      await updateAccount(accId, {
        name: editName.trim() || undefined,
        apiKey: editKey.trim() || undefined,
        foxessUsername: !editKey.trim() && editFoxUser.trim() ? editFoxUser.trim() : undefined,
        foxessPassword: !editKey.trim() && editFoxPass ? editFoxPass : undefined,
        createIfMissing: editCreateMissing,
        dcCapacityKwp: dcTrim ? Number(dcTrim) : null,
        clearDcCapacity: !dcTrim,
        arraySpec: specSummary || null,
        clearArraySpec: !specSummary,
        siteMeta: editSiteMeta || null,
        clearSiteMeta: !editSiteMeta,
      });
      setEditingId(null);
      setEditFoxUser('');
      setEditFoxPass('');
      setPlantSuccess('Plant updated.');
      await onDataChanged(true);
    } catch (err) {
      setPlantError(err.message);
    } finally {
      setSavingPlant(false);
    }
  };

  const handleDelete = async (acc) => {
    if (!window.confirm(`Remove "${acc.name}" from monitored plants?`)) return;
    setPlantError('');
    try {
      await deleteAccount(acc.id);
      setPlantSuccess(`Removed ${acc.name}.`);
      await onDataChanged(true);
    } catch (err) {
      setPlantError(err.message);
    }
  };

  const handleSaveSettings = async (e) => {
    e.preventDefault();
    setSavingSettings(true);
    setSettingsMsg('');
    try {
      await updateAppSettings({
        currencyCode,
        currencySymbol,
        tariffPerKwh: Number(tariffPerKwh) || 0,
        co2KgPerKwh: Number(co2KgPerKwh) || 0.82,
      });
      setSettingsMsg('Tariff & savings settings saved.');
      await onDataChanged(true);
    } catch (err) {
      setSettingsMsg(err.message);
    } finally {
      setSavingSettings(false);
    }
  };

  const handleImportFile = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setImportMsg('');
    try {
      const text = await file.text();
      const json = JSON.parse(text);
      const res = await importConfigSnapshot(json);
      setImportMsg(`Imported ${res.added} plant(s). Total configured: ${res.totalAccounts}.`);
      await onDataChanged(true);
    } catch (err) {
      setImportMsg(`Import failed: ${err.message}`);
    } finally {
      e.target.value = '';
    }
  };

  const handleCopyEnvJson = async () => {
    setCopyMsg('');
    try {
      const snap = await fetchConfigSnapshot();
      const compact = JSON.stringify({
        settings: {
          currencySymbol: snap.settings?.currencySymbol,
          currencyCode: snap.settings?.currencyCode,
          tariffPerKwh: snap.settings?.tariffPerKwh,
          co2KgPerKwh: snap.settings?.co2KgPerKwh,
        },
        accounts: snap.accounts || [],
      });
      await navigator.clipboard.writeText(compact);
      setCopyMsg('Copied! Paste as FOXESS_CONFIG_JSON in Render Environment.');
    } catch (err) {
      setCopyMsg(`Could not copy: ${err.message}`);
    }
  };

  const handleSaveAuth = async (e) => {
    e.preventDefault();
    setSavingAuth(true);
    setAuthMsg('');
    setAuthErr('');
    try {
      await updateDashboardCredentials({
        currentPassword: curPw || undefined,
        newUsername: loginUser.trim(),
        newPassword: newPw,
      });
      setCurPw('');
      setNewPw('');
      setAuthMsg('Dashboard username & password updated. Auto-login refreshed for 30 days.');
      if (onSessionUpdated) await onSessionUpdated();
    } catch (err) {
      setAuthErr(err.message);
    } finally {
      setSavingAuth(false);
    }
  };

  const storageMode = settings?.storageMode || 'sqlite';
  const quotaAccounts = accounts.filter((acc) => acc.apiQuota && Number(acc.apiQuota.total) > 0);
  const totalQuotaRemaining = quotaAccounts.reduce((sum, acc) => sum + Number(acc.apiQuota.remaining ?? 0), 0);
  const totalQuotaLimit = quotaAccounts.reduce((sum, acc) => sum + Number(acc.apiQuota.total ?? 0), 0);
  const totalQuotaPct = totalQuotaLimit > 0 ? Math.round((totalQuotaRemaining / totalQuotaLimit) * 100) : null;

  return (
    <div className="solar-view utility-view settings-dashboard">
      <header className="page-heading">
        <div><h1>{onboarding ? 'Connect your first plant' : 'Plant settings'}</h1>
          <p className="page-subtitle">{onboarding ? 'Link your inverter to open its dashboard.' : 'Connect and manage your FoxESS plants.'}</p>
        </div>
        {accounts.length > 0 && <a className="solar-button solar-button-primary" href="#connect-plant"><Plus size={17} aria-hidden="true" /> Connect plant</a>}
      </header>
      {settings?.temporaryStorage && (
        <p className="analysis-note">On Render Free, dashboard changes reset when the service sleeps or restarts. Set plant keys in Render Environment for automatic restoration.</p>
      )}
      <div className={onboarding ? 'settings-columns settings-onboarding' : 'settings-columns'}>
        {/* Add FoxESS Plant Form */}
        <section className="solar-panel settings-connect" id="connect-plant">
          {onboarding ? <h2 className="solar-section-title">Connect with FoxESS</h2> : <h2 className="solar-section-title">Connect a FoxESS plant</h2>}
          <p className="settings-help">
            Sign in with your FoxESS / FoxCloud account to fetch your existing Open API key automatically (or generate one if none exists) — credentials are used once and never stored.
          </p>

          <div className="sp-pill-picker mb-3" role="tablist" aria-label="FoxESS connection method">
            <button
              type="button"
              role="tab"
              aria-selected={connectMode === 'login'}
              aria-pressed={connectMode === 'login'}
              onClick={() => { setConnectMode('login'); setPlantError(''); setTestResult(null); setApiKey(''); }}
            >
              FoxESS login (auto key)
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={connectMode === 'key'}
              aria-pressed={connectMode === 'key'}
              onClick={() => { setConnectMode('key'); setPlantError(''); setTestResult(null); }}
            >
              Paste API key manually
            </button>
          </div>

          <form onSubmit={handleAddPlant} className="space-y-4">
            {connectMode === 'login' ? (
              <div className="space-y-3">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <div>
                    <label htmlFor="add-fox-user" className="mb-1 block text-xs font-medium text-slate-300">
                      FoxESS username / email
                    </label>
                    <input
                      id="add-fox-user"
                      name="foxessUsername"
                      type="text"
                      value={foxessUsername}
                      disabled={testing || savingPlant}
                      onChange={(e) => { setFoxessUsername(e.target.value); setApiKey(''); setTestResult(null); }}
                      placeholder="FoxCloud email or username"
                      autoComplete="off"
                      className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-amber-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label htmlFor="add-fox-pass" className="mb-1 block text-xs font-medium text-slate-300">
                      FoxESS password
                    </label>
                    <input
                      id="add-fox-pass"
                      name="foxessPassword"
                      type="password"
                      value={foxessPassword}
                      disabled={testing || savingPlant}
                      onChange={(e) => { setFoxessPassword(e.target.value); setApiKey(''); setTestResult(null); }}
                      placeholder="Used once to get API key"
                      autoComplete="new-password"
                      className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-amber-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label htmlFor="add-plant-url" className="mb-1 block text-xs font-medium text-slate-300">
                      API region
                    </label>
                    <select
                      id="add-plant-url"
                      name="baseUrl"
                      value={baseUrl}
                      disabled={testing || savingPlant}
                      onChange={(e) => { setBaseUrl(e.target.value); setTestResult(null); }}
                      className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-amber-500 focus:outline-none"
                    >
                      <option value="https://www.foxesscloud.com">Global / EU</option>
                      <option value="https://portal.foxesscloud.us">United States (API key only)</option>
                    </select>
                  </div>
                </div>
                <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={createIfMissing}
                    onChange={(e) => setCreateIfMissing(e.target.checked)}
                    className="rounded border-slate-600"
                  />
                  <span>If no active Open API key exists yet, automatically create one</span>
                </label>
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="sm:col-span-2">
                  <label htmlFor="add-plant-key" className="mb-1 block text-xs font-medium text-slate-300">
                    Open API key
                  </label>
                  <input
                    id="add-plant-key"
                    name="apiKey"
                    type="password"
                    value={apiKey}
                    disabled={testing || savingPlant}
                    onChange={(e) => { setApiKey(e.target.value); setTestResult(null); }}
                    placeholder="Paste your API key"
                    autoComplete="off"
                    className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 placeholder-slate-500 focus:border-amber-500 focus:outline-none"
                  />
                </div>
                <div>
                  <label htmlFor="add-plant-url" className="mb-1 block text-xs font-medium text-slate-300">
                    API region
                  </label>
                  <select
                    id="add-plant-url"
                    name="baseUrl"
                    value={baseUrl}
                    disabled={testing || savingPlant}
                    onChange={(e) => { setBaseUrl(e.target.value); setTestResult(null); }}
                    className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-amber-500 focus:outline-none"
                  >
                    <option value="https://www.foxesscloud.com">Global / EU</option>
                    <option value="https://portal.foxesscloud.us">United States</option>
                  </select>
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="add-plant-name" className="mb-1 block text-xs font-medium text-slate-300">
                  Plant name
                </label>
                <input
                  id="add-plant-name"
                  name="plantName"
                  type="text"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. Home rooftop"
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-amber-500 focus:outline-none"
                />
              </div>
              <div>
                <label htmlFor="add-plant-dc" className="mb-1 block text-xs font-medium text-slate-300">
                  DC array rating (kWp, optional)
                </label>
                <input
                  id="add-plant-dc"
                  name="dcCapacityKwp"
                  type="number"
                  step="0.01"
                  min="0"
                  value={dcCapacityKwp}
                  onChange={(e) => setDcCapacityKwp(e.target.value)}
                  placeholder="Use FoxESS reading"
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 placeholder-slate-500 focus:border-amber-500 focus:outline-none"
                />
              </div>
            </div>

            <details className="solar-disclosure sp-connect-site-box">
              <summary>Map pin, panel count &amp; facing direction (optional)</summary>
              <div className="mt-3">
                <SiteSetupEditor
                  siteMeta={siteMeta}
                  dcCapacityKwp={dcCapacityKwp}
                  onChangeMeta={setSiteMeta}
                  onChangeDc={setDcCapacityKwp}
                />
              </div>
            </details>

            {testResult && (
              <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-200">
                <div className="flex flex-wrap items-center gap-2 font-semibold text-emerald-300">
                  <CheckCircle2 className="h-4 w-4" />
                  Connected · {testResult.deviceCount} inverter{testResult.deviceCount === 1 ? '' : 's'}
                  {testResult.action === 'created' && ` · New key created (${testResult.maskedKey})`}
                  {testResult.action === 'revealed' && ` · Existing key found (${testResult.maskedKey})`}
                  {testResult.plant?.capacityKwp ? ` · ${testResult.plant.capacityKwp} kWp DC` : ''}
                  {testResult.plant?.city ? ` · ${testResult.plant.city}` : ''}
                </div>
                {testResult.devices?.length > 0 && (
                  <ul className="mt-2 space-y-1">
                    {testResult.devices.slice(0, 5).map((device, index) => (
                      <li key={device.deviceSN || index}>
                        {[device.stationName, device.deviceType, device.deviceSN].filter(Boolean).join(' · ') || 'FoxESS inverter'}
                      </li>
                    ))}
                    {testResult.devices.length > 5 && <li>And {testResult.devices.length - 5} more</li>}
                  </ul>
                )}
              </div>
            )}

            {plantError && (
              <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
                {plantError}
              </div>
            )}
            {plantSuccess && (
              <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-300">
                {plantSuccess}
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                onClick={handleTestKey}
                disabled={
                  testing ||
                  savingPlant ||
                  (connectMode === 'login' && !apiKey.trim() ? !foxessUsername.trim() || !foxessPassword : !apiKey.trim())
                }
                className="solar-button"
              >
                <Zap className="h-3.5 w-3.5 text-amber-400" />
                {testing
                  ? (connectMode === 'login' && !apiKey.trim() ? 'Signing in…' : 'Testing…')
                  : (connectMode === 'login' && !apiKey.trim() ? 'Fetch key & test' : 'Test connection')}
              </button>
              <button
                type="submit"
                disabled={
                  savingPlant ||
                  testing ||
                  (!apiKey.trim() && (!foxessUsername.trim() || !foxessPassword)) ||
                  (connectMode === 'key' && !name.trim())
                }
                className="solar-button solar-button-primary"
              >
                <Plus className="h-3.5 w-3.5" />
                {savingPlant ? 'Connecting…' : 'Add plant'}
              </button>
            </div>
          </form>
        </section>

        {/* Tariff & Persistence Settings */}
        {!onboarding && <div className="solar-view">
          <div className="rounded-2xl border border-slate-800 bg-slate-900/75 p-5">
            <div className="mb-3 flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
              <h2 className="text-base font-semibold text-slate-100">Energy value estimates</h2>
            </div>
            <form onSubmit={handleSaveSettings} className="space-y-3">
              <div>
                <label htmlFor="currency-preset" className="mb-1 block text-xs text-slate-400">
                  Currency Preset
                </label>
                <select
                  id="currency-preset"
                  name="currencyCode"
                  value={currencyCode}
                  onChange={(e) => {
                    const p = CURRENCY_PRESETS.find((x) => x.code === e.target.value);
                    if (p) {
                      setCurrencyCode(p.code);
                      setCurrencySymbol(p.symbol);
                      setTariffPerKwh(String(p.defaultTariff));
                    }
                  }}
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
                >
                  {CURRENCY_PRESETS.map((p) => (
                    <option key={p.code} value={p.code}>
                      {p.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label htmlFor="tariff-rate" className="mb-1 block text-xs text-slate-400">
                    Tariff ({currencySymbol}/kWh)
                  </label>
                  <input
                    id="tariff-rate"
                    name="tariffPerKwh"
                    type="number"
                    step="0.01"
                    min="0"
                    value={tariffPerKwh}
                    onChange={(e) => setTariffPerKwh(e.target.value)}
                    className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100"
                  />
                </div>
                <div>
                  <label htmlFor="co2-factor" className="mb-1 block text-xs text-slate-400">
                    CO₂ Factor (kg/kWh)
                  </label>
                  <input
                    id="co2-factor"
                    name="co2KgPerKwh"
                    type="number"
                    step="0.01"
                    min="0"
                    value={co2KgPerKwh}
                    onChange={(e) => setCo2KgPerKwh(e.target.value)}
                    className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100"
                  />
                </div>
              </div>
              {settingsMsg && <p className="text-xs text-emerald-400">{settingsMsg}</p>}
              <button
                type="submit"
                disabled={savingSettings}
                className="solar-button"
              >
                <Save className="h-3.5 w-3.5" />
                {savingSettings ? 'Saving...' : 'Save Tariff Settings'}
              </button>
            </form>
          </div>

          {/* Storage & Render Persistence Info + Backup */}
          <div className="rounded-2xl border border-slate-800 bg-slate-900/75 p-5 text-xs">
            <div className="mb-2 flex items-center justify-between">
              <span className="flex items-center gap-2 font-semibold text-slate-100">
                <Database className="h-4 w-4 text-sky-400" />
                Storage and backup
              </span>
              <span
                className={`rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold ${
                  storageMode === 'postgres'
                    ? 'bg-emerald-500/15 text-emerald-300'
                    : 'bg-amber-500/15 text-amber-300'
                }`}
              >
                  {storageMode === 'postgres' ? 'Persistent storage' : settings?.temporaryStorage ? 'Temporary storage' : 'Local storage'}
              </span>
            </div>
            <p className="text-slate-400 leading-relaxed">
              {isMember ? 'Export a backup of your workspace configuration.' : storageMode === 'postgres'
                ? 'Plant settings and login credentials are stored permanently in PostgreSQL.'
                : settings?.temporaryStorage
                  ? 'Render Free uses temporary local SQLite. Add a permanent $0/mo Neon Postgres DATABASE_URL — or paste FOXESS_CONFIG_JSON below into Render Environment so everything auto-restores on wake.'
                  : 'Plant settings are stored locally in SQLite. For free Render persistence without 30-day expiry, link a free Neon Postgres DATABASE_URL or copy FOXESS_CONFIG_JSON.'}
            </p>
            <p className="mt-2 text-slate-400">Configuration backups contain FoxESS API keys. Keep exported files private.</p>
            <div className="mt-3 flex flex-wrap gap-2">
              {!isMember && <button
                type="button"
                onClick={handleCopyEnvJson}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-medium text-slate-200 hover:border-amber-500/50"
              >
                <Copy className="h-3.5 w-3.5" />
                Copy Render Env (FOXESS_CONFIG_JSON)
              </button>}
              <a
                href={EXPORT_CONFIG_URL}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-medium text-slate-200 hover:border-amber-500/50"
              >
                <Download className="h-3.5 w-3.5" />
                Export JSON
              </a>
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-medium text-slate-200 hover:border-sky-500/50"
              >
                <Upload className="h-3.5 w-3.5" />
                Import JSON
              </button>
              <input
                ref={fileInputRef}
                type="file"
                accept="application/json"
                onChange={handleImportFile}
                className="hidden"
              />
            </div>
            {copyMsg && <p className="mt-2 text-emerald-400">{copyMsg}</p>}
            {importMsg && <p className="mt-2 text-emerald-400">{importMsg}</p>}
          </div>

          {/* Dashboard Login & 30-Day Auto-Login */}
          <div className="rounded-2xl border border-slate-800 bg-slate-900/75 p-5 text-xs">
            <div className="mb-2 flex items-center justify-between">
              <span className="flex items-center gap-2 font-semibold text-slate-100">
                <Lock className="h-4 w-4 text-amber-400" />
                Dashboard sign-in &amp; auto-login
              </span>
              <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                {session?.authRequired ? '30-day session' : 'Local open'}
              </span>
            </div>
            <p className="mb-3 text-slate-400 leading-relaxed">
              {isMember ? 'Change the password for your verified email address.' : 'Change the dashboard owner login.'}
            </p>
            <form onSubmit={handleSaveAuth} className="space-y-2.5">
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div>
                  <label htmlFor="auth-username" className="mb-1 block text-xs text-slate-400">
                    {isMember ? 'Verified email' : 'Dashboard username'}
                  </label>
                  <input
                    id="auth-username"
                    name="loginUsername"
                    type="text"
                    value={loginUser}
                    readOnly={isMember}
                    onChange={(e) => setLoginUser(e.target.value)}
                    placeholder="e.g. pugal or solar"
                    className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
                  />
                </div>
                {session?.authRequired && (
                  <div>
                    <label htmlFor="auth-current-pw" className="mb-1 block text-xs text-slate-400">
                      Current password
                    </label>
                    <input
                      id="auth-current-pw"
                      name="currentPassword"
                      type="password"
                      value={curPw}
                      onChange={(e) => setCurPw(e.target.value)}
                      placeholder="Current password"
                      autoComplete="current-password"
                      className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
                    />
                  </div>
                )}
              </div>
              <div>
                <label htmlFor="auth-new-pw" className="mb-1 block text-xs text-slate-400">
                  New password
                </label>
                <input
                  id="auth-new-pw"
                  name="newPassword"
                  type="password"
                  value={newPw}
                  onChange={(e) => setNewPw(e.target.value)}
                  placeholder={`Minimum ${minimumPasswordLength} characters`}
                  autoComplete="new-password"
                  className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
                />
              </div>
              {authErr && <p className="text-rose-400">{authErr}</p>}
              {authMsg && <p className="text-emerald-400">{authMsg}</p>}
              <button
                type="submit"
                disabled={savingAuth || !loginUser.trim() || newPw.length < minimumPasswordLength}
                className="solar-button"
              >
                <Save className="h-3.5 w-3.5" />
                {savingAuth ? 'Updating…' : 'Save Sign-In Credentials'}
              </button>
            </form>
          </div>
        </div>}
      </div>

      {/* Configured Plants List */}
      {quotaAccounts.length > 0 && (
        <section className="sp-card sp-quota-panel" aria-label="FoxESS Open API daily quota">
          <div className="sp-flow-head">
            <div>
              <h2 className="sp-card-title">
                <Activity size={17} aria-hidden="true" /> FoxESS Open API quota
              </h2>
              <p className="sp-muted-line">
                Live daily API call allowance per key · resets daily at 00:00 UTC (05:30 IST)
              </p>
            </div>
            <div className="sp-flow-badges">
              <span className={`sp-pill ${totalQuotaPct != null && totalQuotaPct >= 40 ? 'sp-pill-emerald' : totalQuotaPct != null && totalQuotaPct >= 15 ? 'sp-pill-accent' : 'sp-pill-warn'}`}>
                {totalQuotaRemaining.toLocaleString('en-IN')} / {totalQuotaLimit.toLocaleString('en-IN')} calls left ({totalQuotaPct}%)
              </span>
              <button
                type="button"
                onClick={() => onDataChanged(true)}
                className="solar-button"
              >
                <RefreshCw size={14} aria-hidden="true" />
                Refresh
              </button>
            </div>
          </div>

          <div className="sp-quota-grid">
            {quotaAccounts.map((acc) => {
              const total = Number(acc.apiQuota.total || 0);
              const remaining = Math.max(0, Number(acc.apiQuota.remaining ?? 0));
              const used = Math.max(0, total - remaining);
              const pct = total > 0 ? Math.max(0, Math.min(100, Math.round((remaining / total) * 100))) : 0;
              const tone = pct >= 40 ? 'is-ok' : pct >= 15 ? 'is-mid' : 'is-low';
              return (
                <div className="sp-quota-item" key={acc.id}>
                  <div className="sp-quota-row">
                    <strong>{acc.name}</strong>
                    <span className={`sp-quota-pct ${tone}`}>{pct}% left</span>
                  </div>
                  <div className="sp-meter-track" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={`${acc.name} API quota remaining`}>
                    <span className={`sp-quota-fill ${tone}`} style={{ width: `${pct}%` }} />
                  </div>
                  <div className="sp-quota-foot">
                    <span><b>{remaining.toLocaleString('en-IN')}</b> / {total.toLocaleString('en-IN')} left</span>
                    <span>{used.toLocaleString('en-IN')} used today</span>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {accounts.length > 0 && <div className="solar-panel settings-plant-list">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Server className="h-4 w-4 text-amber-400" />
            <h3 className="text-sm font-semibold text-slate-100">
              Configured Plants ({accounts.length})
            </h3>
          </div>
          <button
            type="button"
            onClick={() => onDataChanged(true)}
            className="solar-button"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh Telemetry
          </button>
        </div>

        <div className="divide-y divide-slate-800/70">
          {accounts.map((acc) => {
            const devices = acc.devices || [];
            const connected = devices.filter((device) => device.status === 1).length;
            const coverage = devices.some((device) => device.lastUpdateTime);
            const connection = acc.error ? 'Connection unavailable' : devices.length ? `${connected} online · ${coverage ? 'Readings received' : 'Awaiting readings'}` : 'No inverters found';
            const isEditing = editingId === acc.id;

            const detectedStrings = devices[0]?.metricMap
              ? Object.keys(devices[0].metricMap)
                  .filter((k) => /^pv\d+(Power|Volt|Current)$/.test(k) && Number(devices[0].metricMap[k]?.value) > 0)
                  .map((k) => k.match(/^pv\d+/)[0].toUpperCase())
                  .filter((v, i, arr) => arr.indexOf(v) === i)
              : [];

            return (
              <div key={acc.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-xs">
                {isEditing ? (
                  <div className="sp-edit-plant-drawer">
                    <div className="sp-edit-plant-top">
                      <div>
                        <label className="sp-site-sub" htmlFor={`edit-name-${acc.id}`}>Plant name</label>
                        <input
                          id={`edit-name-${acc.id}`}
                          type="text"
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                          placeholder="Plant name"
                          className="sp-site-input"
                        />
                      </div>
                      <div>
                        <label className="sp-site-sub" htmlFor={`edit-key-${acc.id}`}>New API key (optional)</label>
                        <input
                          id={`edit-key-${acc.id}`}
                          type="password"
                          value={editKey}
                          onChange={(e) => setEditKey(e.target.value)}
                          placeholder="Keep current key"
                          autoComplete="off"
                          className="sp-site-input font-mono"
                        />
                      </div>
                    </div>

                    <details className="solar-disclosure sp-connect-site-box">
                      <summary>Re-authenticate API key via FoxESS login (optional)</summary>
                      <div className="mt-2.5 space-y-2">
                        <div className="sp-edit-plant-top">
                          <div>
                            <label className="sp-site-sub" htmlFor={`edit-fox-user-${acc.id}`}>FoxESS username / email</label>
                            <input
                              id={`edit-fox-user-${acc.id}`}
                              type="text"
                              value={editFoxUser}
                              onChange={(e) => setEditFoxUser(e.target.value)}
                              placeholder="FoxCloud account"
                              autoComplete="off"
                              className="sp-site-input"
                            />
                          </div>
                          <div>
                            <label className="sp-site-sub" htmlFor={`edit-fox-pass-${acc.id}`}>FoxESS password</label>
                            <input
                              id={`edit-fox-pass-${acc.id}`}
                              type="password"
                              value={editFoxPass}
                              onChange={(e) => setEditFoxPass(e.target.value)}
                              placeholder="Used once to reveal or create key"
                              autoComplete="new-password"
                              className="sp-site-input"
                            />
                          </div>
                        </div>
                        <label className="flex items-center gap-2 text-[11px] text-slate-300 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={editCreateMissing}
                            onChange={(e) => setEditCreateMissing(e.target.checked)}
                          />
                          <span>Create an Open API key if none exists</span>
                        </label>
                      </div>
                    </details>

                    <SiteSetupEditor
                      siteMeta={editSiteMeta}
                      dcCapacityKwp={editDc}
                      detectedStrings={detectedStrings}
                      onChangeMeta={setEditSiteMeta}
                      onChangeDc={setEditDc}
                      defaultMapOpen
                    />

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => handleSaveEdit(acc.id)}
                        disabled={savingPlant}
                        className="rounded-lg bg-emerald-500 px-3.5 py-1.5 font-semibold text-slate-950"
                      >
                        {savingPlant ? 'Saving…' : 'Save changes'}
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingId(null)}
                        className="rounded-lg border border-slate-700 px-3.5 py-1.5 text-slate-300"
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="space-y-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-slate-100">{acc.name}</span>
                        {(acc.siteMeta?.locationLabel || acc.plant?.city) && (
                          <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
                            {acc.siteMeta?.locationLabel || acc.plant.city}
                          </span>
                        )}
                        {acc.arraySpec && (
                          <span className="rounded bg-slate-800/80 px-2 py-0.5 text-[11px] text-sky-300">
                            {acc.arraySpec}
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-slate-400">
                        {devices.length} {devices.length === 1 ? 'inverter' : 'inverters'}{acc.dcCapacityKwp ? ` · ${acc.dcCapacityKwp} kWp DC` : ''}
                        {' · '}{connection}
                        {acc.apiQuota?.total ? ` · API ${Number(acc.apiQuota.remaining ?? 0).toLocaleString('en-IN')}/${Number(acc.apiQuota.total).toLocaleString('en-IN')} left` : ''}
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => startEdit(acc)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-300 hover:text-white"
                      >
                        <Edit3 className="h-3.5 w-3.5" />
                        Edit
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDelete(acc)}
                        className="inline-flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-rose-300 hover:bg-rose-500/20"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        Remove
                      </button>
                    </div>
                  </>
                )}
              </div>
            );
          })}
        </div>
      </div>}
    </div>
  );
}

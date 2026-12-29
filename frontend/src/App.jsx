import { Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { ErrorBoundary, lazyRetry } from './lazyRetry';
import {
  AlertCircle,
  CircleDot,
  GitCompare,
  House,
  LogOut,
  Moon,
  RefreshCw,
  Settings,
  Sun,
} from 'lucide-react';
import { getSnap, knownSnapshotUser, putSnap, rememberSnapshotUser, setSnapshotUser } from './snapshot';
import { savedTime } from './useSavedFirst';
import { rememberedLogin } from './components/LoginView';
import { getAuthSession, getEncryptedVault, getHistoryFill, getMissingSunlight, getOverview, logoutDashboard, postWeatherContribution, restoreEncryptedVault } from './api';
import { fillSunlight } from './weatherContribute';
import { toSolarDatetimeInput } from './solarTime';
import { ThemeContext } from './theme';
import LoginView from './components/LoginView';

import PageSkeleton from './components/PageSkeleton';
const Overview = lazyRetry(() => import('./components/Overview'));
const ComparisonView = lazyRetry(() => import('./components/ComparisonView'));
const PlantsSettingsView = lazyRetry(() => import('./components/PlantsSettingsView'));

import { isDaylightIST, setDayWindow } from './solarTime';
import { MIN_DIM_MS, plantsBeingRead } from './updating';
const REFRESH_INTERVAL = 5 * 60_000; // FoxESS reports every 5 minutes, so asking more often only spends the daily allowance
const STALE_AFTER = 4 * 60_000; // coming back to the tab after this long refreshes at once

export default function App() {
  const [view, setView] = useState(() => { const v = localStorage.getItem('solar-view-v1'); return ['home', 'compare', 'cleaning', 'settings'].includes(v) ? v : 'home'; });
  // Reloading while on Compare opens straight into it, so it must be mounted from the start, not only after a click.
  const [comparisonOpened, setComparisonOpened] = useState(() => localStorage.getItem('solar-view-v1') === 'compare');
  const [theme, setTheme] = useState(() => localStorage.getItem('solar-theme-v2') === 'light' ? 'light' : 'dark');
  const [session, setSession] = useState(null);
  const [overview, setOverview] = useState(null);
  const [savedAt, setSavedAt] = useState(null); // set while the overview on screen is the saved copy from the last visit
  const savedShown = useRef(false);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [backgroundError, setBackgroundError] = useState('');
  const [fill, setFill] = useState(0); // past days still being fetched from FoxESS behind the screens
  const fillTimer = useRef(null);
  const hasData = useRef(false); // something is already on screen: a failed refresh must keep it, not replace it with an error
  const nextAsk = useRef(null);
  const latest = useRef(null);
  const [updating, setUpdating] = useState(null); // ids of the plants a refresh is reading right now
  const [serverDown, setServerDown] = useState(false); // this browser cannot reach our server (no network here, or the server is down)
  // Remembered across refreshes so reloading the page stays on the plant you were looking at.
  const [selectedAccountId, setSelectedAccountId] = useState(() => localStorage.getItem('solar-plant-v1') || '');
  const [globalTime, setGlobalTime] = useState(() => ({
    preset: 'today',
    focusDate: toSolarDatetimeInput(new Date()).slice(0, 10),
    customRange: null,
  }));
  const pending = useRef(null);
  const sessionGeneration = useRef(0);
  const lastRequest = useRef(0);
  const vaultRestoreTried = useRef(false);

  // Past days a plant has no saved copy of are fetched behind the screens; while any are left this asks every few seconds, and when the
  // last one arrives every screen asks again so its figures cover the whole window.
  const checkFill = useCallback(async () => {
    window.clearTimeout(fillTimer.current);
    try {
      const p = await getHistoryFill();
      setFill((before) => {
        if (before > 0 && p.left === 0) window.dispatchEvent(new Event('history-filled'));
        return p.left;
      });
      if (p.left > 0) fillTimer.current = window.setTimeout(checkFill, 6_000);
    } catch { /* the next overview load looks again */ }
  }, []);

  const loadData = useCallback(
    async (force = false, background = false) => {
      if (pending.current) return;
      const requestId = Symbol();
      const generation = sessionGeneration.current;
      pending.current = requestId;
      lastRequest.current = Date.now();
      const dimFrom = Date.now();
      if (force || background) setUpdating(plantsBeingRead(latest.current?.accounts, force));
      if (force) setRefreshing(true);
      else if (!background && !savedShown.current) setLoading(true);
      if (!background && !savedShown.current) setError('');
      try {
        let data = await getOverview(force);
        if (generation !== sessionGeneration.current) return;
        let accounts = data.accounts || [];

        // Dynamic cron-failure fallback: once on boot if server woke up with 0 plants, auto-restore from encrypted device vault
        if (data.legacyVault && accounts.length === 0 && !vaultRestoreTried.current) {
          vaultRestoreTried.current = true;
          const savedVault = localStorage.getItem('solar-vault-v1');
          if (savedVault) {
            try {
              const restored = await restoreEncryptedVault(savedVault);
              if (restored?.totalAccounts > 0) {
                data = await getOverview(true);
                accounts = data.accounts || [];
              }
            } catch {
              // ignore unverified/expired vault cleanly
            }
          }
        } else if (data.legacyVault && accounts.length > 0) {
          vaultRestoreTried.current = true;
          // Keep encrypted recovery vault fresh whenever accounts are configured
          getEncryptedVault()
            .then((res) => {
              if (generation === sessionGeneration.current && res?.vault) localStorage.setItem('solar-vault-v1', res.vault);
            })
            .catch(() => {});
        } else if (data.legacyVault) {
          localStorage.removeItem('solar-vault-v1');
        }

        if (generation !== sessionGeneration.current) return;
        savedShown.current = false;
        setSavedAt(null);
        setDayWindow(data.dayWindow);
        setOverview(data);
        latest.current = data;
        hasData.current = true;
        putSnap('overview', data);
        fillSunlight(getMissingSunlight, postWeatherContribution).catch(() => {}); // behind the screen: nothing waits for it
        checkFill();
        setError('');
        setBackgroundError('');
        setServerDown(false);
        // Ask again just after the inverters' next report is due, so the page keeps step with FoxESS instead of its own clock.
        window.clearTimeout(nextAsk.current);
        // A saved copy is already being renewed by the server, so look again in a few seconds instead of leaving the old reading up for 15.
        const savedCopy = accounts.some((a) => a.staleReading?.source === 'saved');
        if (data.nextReportAt && isDaylightIST()) {
          nextAsk.current = window.setTimeout(() => {
            if (generation === sessionGeneration.current && !document.hidden) loadData(false, true);
          }, savedCopy ? 5_000 : Math.max(15_000, Date.parse(data.nextReportAt) - Date.now() + 5_000));
        }
        setSelectedAccountId((current) => {
          if (accounts.some((a) => a.id === current)) return current;
          const ownedPrimary = accounts.find((a) => a.isPrimary || a.canEdit);
          return (ownedPrimary || accounts[0])?.id || '';
        });
        setView((current) => accounts.length === 0 && current === 'home' ? 'settings' : current);
      } catch (err) {
        if (generation !== sessionGeneration.current) return;
        if (err.status === 401) {
          setSession((prev) => ({ ...(prev || {}), authRequired: true, authenticated: false }));
          return;
        }
        // No status means the request never got an answer; 5xx means the server could not serve it. Either way nothing on screen is current.
        const unreachable = !err.status || err.status >= 500;
        setServerDown(unreachable);
        if (background || savedShown.current || hasData.current) setBackgroundError(unreachable ? "Can't reach the app server. Check your internet connection. Showing the last readings this device received." : 'Refresh failed. Showing the last available readings.');
        else setError(err.message || 'Failed to load FoxESS overview.');
      } finally {
        if (pending.current === requestId) {
          pending.current = null;
          setLoading(false);
          setRefreshing(false);
          window.setTimeout(() => setUpdating(null), Math.max(0, MIN_DIM_MS - (Date.now() - dimFrom)));
        }
      }
    },
    [checkFill]
  );

  // Open on the overview this device saw last, so there is no empty-card wait while the server answers.
  const showSaved = useCallback(async (user) => {
    setSnapshotUser(user);
    const snap = await getSnap('overview');
    if (!snap?.data?.accounts?.length || latest.current) return;
    savedShown.current = true;
    setSavedAt(snap.at);
    setDayWindow(snap.data.dayWindow);
    setOverview(snap.data);
    setSelectedAccountId((cur) => cur || (snap.data.accounts.find((a) => a.isPrimary || a.canEdit) || snap.data.accounts[0])?.id || '');
    setLoading(false);
  }, []);

  const forgetSaved = useCallback(() => {
    savedShown.current = false;
    setSavedAt(null);
    setOverview(null);
  }, []);

  const refreshSessionAndLoad = useCallback(async () => {
    try {
      const known = knownSnapshotUser();
      if (known) await showSaved(known);
      const s = await getAuthSession();
      setSession(s);
      if (!s.authRequired || s.authenticated) {
        if (known && known !== s.username) { forgetSaved(); setLoading(true); }
        if (known !== s.username) await showSaved(s.username);
        rememberSnapshotUser(rememberedLogin() || !s.authRequired ? s.username : null);
        await loadData(false);
      } else {
        rememberSnapshotUser(null);
        forgetSaved();
        setLoading(false);
      }
    } catch {
      await loadData(false);
    }
  }, [loadData, showSaved, forgetSaved]);

  useEffect(() => {
    refreshSessionAndLoad();
    const refreshVisible = () => {
      // After dark nothing changes, so the timer stops re-fetching (a long-idle tab still refreshes when you return to it).
      const needed = isDaylightIST() ? STALE_AFTER : 30 * 60_000;
      if (!document.hidden && Date.now() - lastRequest.current >= needed) {
        setSession((cur) => {
          if (!cur?.authRequired || cur?.authenticated) loadData(false, true);
          return cur;
        });
      }
    };
    const onUnauthorized = () => {
      sessionGeneration.current += 1;
      pending.current = null;
      setLoading(false);
      setRefreshing(false);
      setSession((prev) => ({ ...(prev || {}), authRequired: true, authenticated: false }));
    };
    window.addEventListener('solar:unauthorized', onUnauthorized);
    const onOffline = () => { setServerDown(true); setBackgroundError("No internet on this device. Showing the last readings it received."); };
    const onOnline = () => loadData(false, true);
    window.addEventListener('offline', onOffline);
    window.addEventListener('online', onOnline);
    const interval = window.setInterval(refreshVisible, REFRESH_INTERVAL);
    document.addEventListener('visibilitychange', refreshVisible);
    return () => {
      window.removeEventListener('solar:unauthorized', onUnauthorized);
      window.removeEventListener('offline', onOffline);
      window.removeEventListener('online', onOnline);
      window.clearInterval(interval);
      window.clearTimeout(nextAsk.current);
      document.removeEventListener('visibilitychange', refreshVisible);
    };
  }, [loadData, refreshSessionAndLoad]);

  // Without the server every reading on screen is old, so each plant is marked as such and no page judges it as live.
  // The same holds for a saved copy more than a quarter hour old, and one from an earlier day has no figures for today.
  const oldCopy = !!savedAt && Date.now() - savedAt > 15 * 60_000;
  const earlierDay = !!savedAt && !!overview?.fetchedAt && overview.fetchedAt.slice(0, 10) !== toSolarDatetimeInput(new Date()).slice(0, 10);
  const read = (overview?.accounts || []).map((a) => (serverDown || oldCopy
    ? {
        ...a,
        totals: earlierDay ? { ...a.totals, todayGeneration: null, generationPower: null, pvPower: null } : a.totals,
        staleReading: { readAt: a.staleReading?.readAt || overview.fetchedAt, source: serverDown ? 'server' : 'saved' },
      }
    : a));
  const accounts = updating?.size ? read.map((a) => (updating.has(a.id) ? { ...a, updating: true } : a)) : read;
  // The newest reading any inverter has sent (not when we last asked), so the label shows how current the data really is.
  const latestReading = accounts.flatMap((a) => (a.devices || []).map((d) => String(d.lastUpdateTime || '').slice(0, 16))).filter((t) => /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(t)).sort().at(-1)?.slice(11) || null;
  const settings = overview?.settings || {
    currencySymbol: '₹',
    currencyCode: 'INR',
    tariffPerKwh: 8.0,
    co2KgPerKwh: 0.82,
    storageMode: 'sqlite',
  };

  const totalDcKwp = Number(
    accounts.reduce((acc, a) => acc + (Number(a.totals?.dcCapacityKwp || a.dcCapacityKwp) || 0), 0).toFixed(2)
  );
  const totalAcKw = Number(
    accounts.reduce((acc, a) => acc + (Number(a.totals?.inverterCapacityKw) || 0), 0).toFixed(2)
  );
  const capLabel = totalDcKwp > 0 ? `${totalDcKwp} kWp DC` : totalAcKw > 0 ? `${totalAcKw} kW AC` : '';
  const subtitleText =
    accounts.length === 0
      ? 'Add your first FoxESS plant in Settings'
      : accounts.length === 1
        ? `${accounts[0].name}${capLabel ? ` · ${capLabel}` : ''}`
        : `${accounts.length} plants`;

  const handleSelectAccount = (accountId) => {
    if (accountId !== selectedAccountId) window.scrollTo(0, 0);
    setSelectedAccountId(accountId);
    try { localStorage.setItem('solar-plant-v1', accountId); } catch { /* storage may be blocked */ }
    openView('account');
  };

  const openView = (rawNext) => {
    const next = rawNext === 'account' ? 'home' : rawNext;
    if (next === 'compare') setComparisonOpened(true);
    setView(next);
    try { localStorage.setItem('solar-view-v1', next); } catch { /* storage may be blocked */ }
    if (view !== next) {
      if (window.location.hash) window.history.replaceState(null, '', window.location.pathname + window.location.search);
      window.scrollTo(0, 0);
    }
  };

  const isLight = theme === 'light';
  const toggleTheme = useCallback(() => setTheme((prev) => (prev === 'light' ? 'dark' : 'light')), []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('solar-theme-v2', theme);
  }, [theme]);

  const handleLogout = async () => {
    await logoutDashboard().catch(() => {});
    // The saved copies stay on this device for this user's next sign-in; nothing shows them until then.
    rememberSnapshotUser(null);
    setSnapshotUser(null);
    latest.current = null;
    savedShown.current = false;
    hasData.current = false;
    setServerDown(false);
    setSavedAt(null);
    sessionGeneration.current += 1;
    pending.current = null;
    vaultRestoreTried.current = false;
    setRefreshing(false);
    setOverview(null);
    setSelectedAccountId('');
    setComparisonOpened(false);
    setView('home');
    const s = await getAuthSession().catch(() => ({ authRequired: true, authenticated: false }));
    setSession({ ...s, authenticated: false });
  };

  if (session?.authRequired && !session?.authenticated) {
    return (
      <ThemeContext.Provider value={{ theme, isLight, toggle: toggleTheme }}>
        <LoginView
          onSuccess={async () => {
            sessionGeneration.current += 1;
            pending.current = null;
            setOverview(null);
            setComparisonOpened(false);
            setView('home');
            await refreshSessionAndLoad();
          }}
        />
      </ThemeContext.Provider>
    );
  }

  const navItems = [
    { id: 'home', label: 'Overview', shortLabel: 'Overview', icon: House },
    ...(accounts.length >= 2 ? [{ id: 'compare', label: 'Compare', icon: GitCompare }] : []),
    { id: 'settings', label: 'Settings', icon: Settings },
  ];
  const brand = (
    <button className="solar-brand" onClick={() => openView('home')} aria-label="Solar Monitor home">
      <span className="solar-brand-mark"><Sun size={21} aria-hidden="true" /></span>
      <span>Solar Monitor</span>
    </button>
  );

  return (
    <ThemeContext.Provider value={{ theme, isLight, toggle: toggleTheme }}>
      <div className="solar-app dashboard-shell">
        <aside className="dashboard-sidebar">
          <div className="desktop-brand">{brand}</div>
          <nav className="solar-nav" aria-label="Main navigation">
            {navItems.map(({ id, label, shortLabel, icon: Icon }) => (
              <button key={id} data-view={id} data-listed={id === 'home' && accounts.length > 0 ? '' : undefined} onClick={() => openView(id)} aria-label={label} aria-current={view === id ? 'page' : undefined}>
                <Icon size={19} aria-hidden="true" />
                <span>{shortLabel || label}</span>
              </button>
            ))}
          </nav>
          {accounts.length > 0 && <section className="dashboard-plants" aria-label="Plant shortcuts">
            <h2>Plants</h2>
            {accounts.map((account) => <button key={account.id} onClick={() => handleSelectAccount(account.id)}
              aria-current={view === 'home' && account.id === selectedAccountId ? 'true' : undefined}>
              <CircleDot size={14} aria-hidden="true" /><span>{account.name}</span>
            </button>)}
          </section>}
        </aside>
        <header className="solar-header">
          <div className="solar-header-inner">
          <div className="mobile-brand">{brand}</div>
          <span className="dashboard-fleet-label">{subtitleText}</span>
          <div className="solar-header-actions">
            {overview?.fetchedAt && <span className="solar-updated" title={`Checked FoxESS at ${overview.fetchedAt.slice(11, 16)} IST. Each inverter reports about every 5 minutes.`}>{latestReading ? `Latest reading ${latestReading} IST` : `Checked ${overview.fetchedAt.slice(11, 16)} IST`}</span>}
            <button className="solar-icon" onClick={toggleTheme} aria-label={isLight ? 'Use dark theme' : 'Use light theme'}>
              {isLight ? <Moon size={18} /> : <Sun size={18} />}
            </button>
            <button className="solar-icon" onClick={() => loadData(true)} disabled={refreshing} aria-label="Refresh telemetry">
              <RefreshCw size={17} className={refreshing ? 'animate-spin' : ''} />
            </button>
            {session?.authRequired && (
              <button
                className="solar-icon"
                onClick={handleLogout}
                title={`Signed in as ${session.username || 'user'} · Sign out`}
                aria-label="Sign out"
              >
                <LogOut size={17} />
              </button>
            )}
          </div>
          </div>
        </header>
        <main className="solar-main" data-saved={savedAt ? '' : undefined}>
          {savedAt && <p className="solar-saved" role="status">Showing what you saw at {savedTime(savedAt)}. {backgroundError ? '' : 'Updating now.'}</p>}
          {backgroundError && <p className="analysis-note mb-3" role="status">{backgroundError}</p>}
          {fill > 0 && <p className="solar-saved" role="status">Loading earlier days from FoxESS in the background: {fill} left. Longer comparisons use the days already loaded and fill in as the rest arrive.</p>}
          {loading ? (
            <PageSkeleton />
          ) : error ? (
            <div className="flex items-center gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-200">
              <AlertCircle className="h-5 w-5 shrink-0 text-rose-400" />
              <div>
                <p className="font-medium">Unable to reach backend API</p>
                <p className="mt-0.5 text-rose-200/80">{error}</p>
              </div>
            </div>
          ) : (
            <ErrorBoundary resetKey={view}><Suspense fallback={<PageSkeleton />}>
              {view === 'home' && (
                <Overview settings={settings} accounts={accounts} selectedAccountId={selectedAccountId} onSelectAccount={handleSelectAccount} onOpenSettings={() => openView('settings')} onOpenCompare={() => openView('compare')} />
              )}
              {comparisonOpened && (
                <div hidden={view !== 'compare'}>
                  <ComparisonView
                    accounts={accounts}
                    settings={settings}
                    active={view === 'compare'}
                    dataVersion={overview?.fetchedAt}
                    selectedAccountId={selectedAccountId}
                    onSelectAccount={handleSelectAccount}
                    onOpenSettings={() => openView('settings')}
                    globalTime={globalTime}
                    onChangeGlobalTime={setGlobalTime}
                  />
                </div>
              )}
              {view === 'settings' && (
                <PlantsSettingsView
                  accounts={accounts}
                  onDataChanged={loadData}
                  session={session}
                  onLogout={handleLogout}
                />
              )}
            </Suspense></ErrorBoundary>
          )}
        </main>

      </div>
    </ThemeContext.Provider>
  );
}

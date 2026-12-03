import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  CircleDot,
  GitCompare,
  LayoutDashboard,
  LogOut,
  Moon,
  RefreshCw,
  Settings,
  Sun,
} from 'lucide-react';
import { getAuthSession, getEncryptedVault, getOverview, logoutDashboard, restoreEncryptedVault } from './api';
import { toSolarDatetimeInput } from './solarTime';
import { ThemeContext } from './theme';
import AccountDetailView from './components/AccountDetailView';
import ComparisonView from './components/ComparisonView';
import LoginView from './components/LoginView';
import PlantsSettingsView from './components/PlantsSettingsView';

const REFRESH_INTERVAL = 5 * 60_000;

export default function App() {
  const [view, setView] = useState('account');
  const [comparisonOpened, setComparisonOpened] = useState(false);
  const [theme, setTheme] = useState(() => localStorage.getItem('solar-theme-v2') === 'light' ? 'light' : 'dark');
  const [session, setSession] = useState(null);
  const [overview, setOverview] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [backgroundError, setBackgroundError] = useState('');
  const [selectedAccountId, setSelectedAccountId] = useState('');
  const [globalTime, setGlobalTime] = useState(() => ({
    preset: 'today',
    focusDate: toSolarDatetimeInput(new Date()).slice(0, 10),
    customRange: null,
  }));
  const pending = useRef(false);
  const lastRequest = useRef(0);
  const vaultRestoreTried = useRef(false);

  const loadData = useCallback(
    async (force = false, background = false) => {
      if (pending.current) return;
      pending.current = true;
      lastRequest.current = Date.now();
      if (force) setRefreshing(true);
      else if (!background) setLoading(true);
      if (!background) setError('');
      try {
        let data = await getOverview(force);
        let accounts = data.accounts || [];

        // Dynamic cron-failure fallback: once on boot if server woke up with 0 plants, auto-restore from encrypted device vault
        if (accounts.length === 0 && !vaultRestoreTried.current) {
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
        } else if (accounts.length > 0) {
          vaultRestoreTried.current = true;
          // Keep encrypted recovery vault fresh whenever accounts are configured
          getEncryptedVault()
            .then((res) => {
              if (res?.vault) localStorage.setItem('solar-vault-v1', res.vault);
            })
            .catch(() => {});
        } else {
          localStorage.removeItem('solar-vault-v1');
        }

        setOverview(data);
        setError('');
        setBackgroundError('');
        setSelectedAccountId((current) =>
          accounts.some((a) => a.id === current) ? current : accounts[0]?.id || ''
        );
        setView((current) => accounts.length === 0 && current === 'account' ? 'settings' : current);
      } catch (err) {
        if (err.status === 401) {
          setSession((prev) => ({ ...(prev || {}), authRequired: true, authenticated: false }));
          return;
        }
        if (background) setBackgroundError('Refresh failed. Showing the last available readings.');
        else setError(err.message || 'Failed to load FoxESS overview.');
      } finally {
        pending.current = false;
        setLoading(false);
        setRefreshing(false);
      }
    },
    []
  );

  const refreshSessionAndLoad = useCallback(async () => {
    try {
      const s = await getAuthSession();
      setSession(s);
      if (!s.authRequired || s.authenticated) {
        await loadData(false);
      } else {
        setLoading(false);
      }
    } catch {
      await loadData(false);
    }
  }, [loadData]);

  useEffect(() => {
    refreshSessionAndLoad();
    const refreshVisible = () => {
      if (!document.hidden && Date.now() - lastRequest.current >= REFRESH_INTERVAL) {
        setSession((cur) => {
          if (!cur?.authRequired || cur?.authenticated) loadData(false, true);
          return cur;
        });
      }
    };
    const interval = window.setInterval(refreshVisible, REFRESH_INTERVAL);
    document.addEventListener('visibilitychange', refreshVisible);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', refreshVisible);
    };
  }, [loadData, refreshSessionAndLoad]);

  const accounts = overview?.accounts || [];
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
        : `${accounts.length}-Plant Fleet${capLabel ? ` · ${capLabel} Total` : ''}`;

  const handleSelectAccount = (accountId) => {
    if (view === 'account' && accountId !== selectedAccountId) window.scrollTo(0, 0);
    setSelectedAccountId(accountId);
    openView('account');
  };

  const openView = (next) => {
    if (next === 'compare') setComparisonOpened(true);
    setView(next);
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
    setOverview(null);
    const s = await getAuthSession().catch(() => ({ authRequired: true, authenticated: false }));
    setSession({ ...s, authenticated: false });
  };

  if (session?.authRequired && !session?.authenticated) {
    return (
      <ThemeContext.Provider value={{ theme, isLight, toggle: toggleTheme }}>
        <LoginView
          session={session}
          onSuccess={async () => {
            await refreshSessionAndLoad();
          }}
        />
      </ThemeContext.Provider>
    );
  }

  const navItems = [
    { id: 'account', label: 'Single Plant', shortLabel: 'Overview', icon: LayoutDashboard },
    { id: 'compare', label: 'Compare', icon: GitCompare },
    { id: 'settings', label: 'Settings', icon: Settings },
  ];
  const brand = (
    <button className="solar-brand" onClick={() => openView('account')} aria-label="Solar Monitor home">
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
              <button key={id} onClick={() => openView(id)} aria-label={label} aria-current={view === id ? 'page' : undefined}>
                <Icon size={19} aria-hidden="true" />
                <span>{shortLabel || label}</span>
              </button>
            ))}
          </nav>
          {accounts.length > 0 && <section className="dashboard-plants" aria-label="Plant shortcuts">
            <h2>Plants</h2>
            {accounts.map((account) => <button key={account.id} onClick={() => handleSelectAccount(account.id)}
              aria-current={view === 'account' && account.id === selectedAccountId ? 'true' : undefined}>
              <CircleDot size={14} aria-hidden="true" /><span>{account.name}</span>
            </button>)}
          </section>}
        </aside>
        <header className="solar-header">
          <div className="solar-header-inner">
          <div className="mobile-brand">{brand}</div>
          <span className="dashboard-fleet-label">{subtitleText}</span>
          <div className="solar-header-actions">
            {overview?.fetchedAt && <span className="solar-updated" title={overview.fetchedAt}>Cloud sync {overview.fetchedAt.slice(11, 16)} IST</span>}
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
        <main className="solar-main">
          {backgroundError && <p className="analysis-note mb-3" role="status">{backgroundError}</p>}
          {loading ? (
            <div className="flex h-64 items-center justify-center rounded-xl border border-slate-800 bg-slate-900/50 text-sm text-slate-400">
              Fetching FoxESS Cloud telemetry...
            </div>
          ) : error ? (
            <div className="flex items-center gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-200">
              <AlertCircle className="h-5 w-5 shrink-0 text-rose-400" />
              <div>
                <p className="font-medium">Unable to reach backend API</p>
                <p className="mt-0.5 text-rose-200/80">{error}</p>
              </div>
            </div>
          ) : (
            <>
              {view === 'account' && (
                <AccountDetailView
                  accounts={accounts}
                  selectedAccountId={selectedAccountId}
                  onSelectAccount={setSelectedAccountId}
                  settings={settings}
                  dataVersion={overview?.fetchedAt}
                  onOpenSettings={() => openView('settings')}
                  globalTime={globalTime}
                  onChangeGlobalTime={setGlobalTime}
                />
              )}
              {comparisonOpened && (
                <div hidden={view !== 'compare'}>
                  <ComparisonView
                    accounts={accounts}
                    settings={settings}
                    active={view === 'compare'}
                    dataVersion={overview?.fetchedAt}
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
                  settings={settings}
                  session={session}
                  onSessionUpdated={refreshSessionAndLoad}
                  onDataChanged={loadData}
                />
              )}
            </>
          )}
        </main>

      </div>
    </ThemeContext.Provider>
  );
}

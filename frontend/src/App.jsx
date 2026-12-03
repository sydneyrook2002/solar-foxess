import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  CircleDot,
  GitCompare,
  LayoutDashboard,
  Moon,
  RefreshCw,
  Settings,
  Sun,
} from 'lucide-react';
import { getOverview } from './api';
import { ThemeContext } from './theme';
import AccountDetailView from './components/AccountDetailView';
import ComparisonView from './components/ComparisonView';
import PlantsSettingsView from './components/PlantsSettingsView';

const REFRESH_INTERVAL = 5 * 60_000;

export default function App() {
  const [view, setView] = useState('account');
  const [comparisonOpened, setComparisonOpened] = useState(false);
  const [theme, setTheme] = useState(() => localStorage.getItem('solar-theme-v2') === 'light' ? 'light' : 'dark');
  const [overview, setOverview] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [backgroundError, setBackgroundError] = useState('');
  const [selectedAccountId, setSelectedAccountId] = useState('');
  const pending = useRef(false);
  const lastRequest = useRef(0);

  const loadData = useCallback(
    async (force = false, background = false) => {
      if (pending.current) return;
      pending.current = true;
      lastRequest.current = Date.now();
      if (force) setRefreshing(true);
      else if (!background) setLoading(true);
      if (!background) setError('');
      try {
        const data = await getOverview(force);
        setOverview(data);
        setError('');
        setBackgroundError('');
        const accounts = data.accounts || [];
        setSelectedAccountId((current) =>
          accounts.some((a) => a.id === current) ? current : accounts[0]?.id || ''
        );
        setView((current) => accounts.length === 0 && current === 'account' ? 'settings' : current);
      } catch (err) {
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

  useEffect(() => {
    loadData(false);
    const refreshVisible = () => {
      if (!document.hidden && Date.now() - lastRequest.current >= REFRESH_INTERVAL) loadData(false, true);
    };
    const interval = window.setInterval(refreshVisible, REFRESH_INTERVAL);
    document.addEventListener('visibilitychange', refreshVisible);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', refreshVisible);
    };
  }, [loadData]);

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

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('solar-theme-v2', theme);
  }, [theme]);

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
    <ThemeContext.Provider value={{ theme, isLight }}>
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
            <button className="solar-icon" onClick={() => setTheme(isLight ? 'dark' : 'light')} aria-label={isLight ? 'Use dark theme' : 'Use light theme'}>
              {isLight ? <Moon size={18} /> : <Sun size={18} />}
            </button>
            <button className="solar-icon" onClick={() => loadData(true)} disabled={refreshing} aria-label="Refresh telemetry">
              <RefreshCw size={17} className={refreshing ? 'animate-spin' : ''} />
            </button>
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
                  />
                </div>
              )}
              {view === 'settings' && (
                <PlantsSettingsView
                  accounts={accounts}
                  settings={settings}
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

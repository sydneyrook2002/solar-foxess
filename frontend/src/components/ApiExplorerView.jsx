import { useEffect, useState } from 'react';
import { BookOpen, Check, Code2, Copy, Database, Search } from 'lucide-react';
import { getVariableCatalog } from '../api';
import { useTheme } from '../theme';
import { categorizeVariable } from '../telemetry';

function normalizeCatalog(varsObj) {
  if (!varsObj) return [];
  if (Array.isArray(varsObj)) {
    return varsObj.flatMap((entry) => {
      if (!entry || typeof entry !== 'object') return [];
      if (entry.variable) return [entry];
      return Object.entries(entry).map(([key, meta]) => ({
        variable: key,
        ...(typeof meta === 'object' && meta !== null ? meta : { name: String(meta) }),
      }));
    });
  }
  return Object.entries(varsObj).map(([key, meta]) => ({
    variable: key,
    ...(typeof meta === 'object' && meta !== null ? meta : { name: String(meta) }),
  }));
}

export default function ApiExplorerView({ accounts }) {
  const { isLight } = useTheme();
  const [tab, setTab] = useState('live');
  const [category, setCategory] = useState('All');
  const [hideZero, setHideZero] = useState(true);
  const [search, setSearch] = useState('');
  const [catalog, setCatalog] = useState([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState('');
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (tab !== 'catalog' || catalog.length > 0) return;
    setCatalogLoading(true);
    setCatalogError('');
    getVariableCatalog()
      .then((res) => {
        setCatalog(normalizeCatalog(res.variables));
      })
      .catch((err) => setCatalogError(err.message))
      .finally(() => setCatalogLoading(false));
  }, [tab, catalog.length]);

  const liveRows = [];
  for (const acc of accounts) {
    for (const dev of acc.devices || []) {
      for (const v of dev.variables || []) {
        liveRows.push({
          accountName: acc.name,
          deviceSN: dev.deviceSN,
          variable: v.variable,
          name: v.name,
          value: v.value,
          unit: v.unit || '',
          category: categorizeVariable(v.variable),
        });
      }
    }
  }

  const categories = ['All', 'PV Strings', 'AC Grid Phases', 'Power & Energy', 'Thermals', 'Health & State'];
  const q = search.trim().toLowerCase();

  const isNonZeroValue = (val) => {
    if (val === null || val === undefined || val === '') return false;
    const num = Number(val);
    if (Number.isFinite(num)) return num !== 0;
    return true;
  };

  const activeLiveCount = liveRows.filter((r) => isNonZeroValue(r.value)).length;

  const filteredLive = liveRows.filter((r) => {
    if (hideZero && !isNonZeroValue(r.value)) return false;
    if (category !== 'All' && r.category !== category) return false;
    if (!q) return true;
    return (
      r.variable?.toLowerCase().includes(q) ||
      r.name?.toLowerCase().includes(q) ||
      r.accountName?.toLowerCase().includes(q) ||
      r.deviceSN?.toLowerCase().includes(q)
    );
  });

  const filteredCatalog = q
    ? catalog.filter(
        (c) =>
          String(c.variable || '').toLowerCase().includes(q) ||
          String(c.name?.en || c.name || '').toLowerCase().includes(q)
      )
    : catalog;

  const handleCopyJson = () => {
    navigator.clipboard.writeText(JSON.stringify(accounts, null, 2));
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="solar-view utility-view">
      <header className="page-heading">
        <div><h1>API Explorer</h1><p className="page-subtitle">FoxESS readings and variable definitions</p></div>
      </header>
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="flex flex-wrap gap-2">
          <button
            onClick={() => setTab('live')}
            className={`inline-flex items-center gap-2 rounded-xl px-3.5 py-2 text-sm font-medium ${
              tab === 'live'
                ? 'bg-amber-500 text-slate-950'
                : 'border border-slate-700 bg-slate-800/70 text-slate-300 hover:bg-slate-800'
            }`}
          >
            <Database className="h-4 w-4" />
            Live Exposed Variables ({hideZero ? `${activeLiveCount} active` : liveRows.length})
          </button>
          <button
            onClick={() => setTab('catalog')}
            className={`inline-flex items-center gap-2 rounded-xl px-3.5 py-2 text-sm font-medium ${
              tab === 'catalog'
                ? 'bg-amber-500 text-slate-950'
                : 'border border-slate-700 bg-slate-800/70 text-slate-300 hover:bg-slate-800'
            }`}
          >
            <BookOpen className="h-4 w-4" />
            FoxESS Variable Dictionary
          </button>
          <button
            onClick={() => setTab('raw')}
            className={`inline-flex items-center gap-2 rounded-xl px-3.5 py-2 text-sm font-medium ${
              tab === 'raw'
                ? 'bg-amber-500 text-slate-950'
                : 'border border-slate-700 bg-slate-800/70 text-slate-300 hover:bg-slate-800'
            }`}
          >
            <Code2 className="h-4 w-4" />
            Raw JSON Payload
          </button>
        </div>

        {tab !== 'raw' && (
          <div className="relative w-full sm:w-72">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
            <input
              id="explorer-search"
              name="search"
              aria-label="Filter variables"
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter by variable, name, account..."
              className="w-full rounded-xl border border-slate-700 bg-slate-950 py-2 pl-9 pr-3 text-sm text-slate-200 placeholder-slate-500 focus:border-amber-500 focus:outline-none"
            />
          </div>
        )}
      </div>

      {tab === 'live' && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-2">
              {categories.map((cat) => (
                <button
                  key={cat}
                  onClick={() => setCategory(cat)}
                  className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                    category === cat
                      ? isLight
                        ? 'bg-slate-900 text-white'
                        : 'bg-slate-100 text-slate-950'
                      : 'border border-slate-800 bg-slate-900 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>
            <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={hideZero}
                onChange={(e) => setHideZero(e.target.checked)}
                className="accent-amber-500"
              />
              Hide zero values ({liveRows.length - activeLiveCount} hidden)
            </label>
          </div>

          <div className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/70">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-slate-800 bg-slate-950/60 text-xs uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="px-4 py-3">Account</th>
                    <th className="px-4 py-3">Category</th>
                    <th className="px-4 py-3">Variable Key</th>
                    <th className="px-4 py-3">Display Name</th>
                    <th className="px-4 py-3 text-right">Value</th>
                    <th className="px-4 py-3">Unit</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {filteredLive.map((row, idx) => (
                    <tr key={`${row.deviceSN}-${row.variable}-${idx}`} className="hover:bg-slate-800/40">
                      <td className="px-4 py-2.5 font-medium text-slate-200">{row.accountName}</td>
                      <td className="px-4 py-2.5">
                        <span className="rounded-md border border-slate-700/80 bg-slate-950 px-2 py-0.5 text-[11px] text-slate-400">
                          {row.category}
                        </span>
                      </td>
                      <td className="px-4 py-2.5 font-mono text-xs text-amber-300">{row.variable}</td>
                      <td className="px-4 py-2.5 text-slate-300">{row.name}</td>
                      <td className="px-4 py-2.5 text-right font-mono text-slate-100 tabular-nums">
                        {row.value === null || row.value === undefined || row.value === ''
                          ? '-'
                          : String(row.value)}
                      </td>
                      <td className="px-4 py-2.5 text-slate-400">{row.unit || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {tab === 'catalog' && (
        <div className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/70">
          {catalogLoading ? (
            <div className="p-8 text-center text-sm text-slate-400">Loading variable dictionary from FoxESS...</div>
          ) : catalogError ? (
            <div className="p-8 text-center text-sm text-rose-400">{catalogError}</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-slate-800 bg-slate-950/60 text-xs uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="px-4 py-3">Variable Key</th>
                    <th className="px-4 py-3">Name</th>
                    <th className="px-4 py-3">Unit</th>
                    <th className="px-4 py-3">Grid Tied</th>
                    <th className="px-4 py-3">Energy Storage</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {filteredCatalog.map((item, idx) => {
                    const gridTied = item.gridTied ?? item['Grid-tied inverter'];
                    const storage = item.energyStorage ?? item['Energy-storage inverter'];
                    return (
                      <tr key={`${item.variable}-${idx}`} className="hover:bg-slate-800/40">
                        <td className="px-4 py-2.5 font-mono text-xs text-amber-300">{item.variable || '-'}</td>
                        <td className="px-4 py-2.5 text-slate-200">
                          {typeof item.name === 'object' ? item.name?.en || JSON.stringify(item.name) : item.name || '-'}
                        </td>
                        <td className="px-4 py-2.5 text-slate-400">{item.unit || '-'}</td>
                        <td className="px-4 py-2.5 font-mono text-xs">
                          {gridTied === true ? (
                            <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-emerald-300">Yes</span>
                          ) : gridTied === false ? (
                            <span className="text-slate-500">No</span>
                          ) : (
                            <span className="text-slate-500">-</span>
                          )}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-xs">
                          {storage === true ? (
                            <span className="rounded bg-sky-500/15 px-2 py-0.5 text-sky-300">Yes</span>
                          ) : storage === false ? (
                            <span className="text-slate-500">No</span>
                          ) : (
                            <span className="text-slate-500">-</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === 'raw' && (
        <div className="rounded-2xl border border-slate-800 bg-slate-900/70">
          <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
            <span className="text-xs font-medium text-slate-400">Full API Snapshot JSON</span>
            <button
              onClick={handleCopyJson}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
            >
              {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
              {copied ? 'Copied' : 'Copy JSON'}
            </button>
          </div>
          <pre className="max-h-[34rem] overflow-auto p-4 font-mono text-xs text-slate-300">
            {JSON.stringify(accounts, null, 2)}
          </pre>
        </div>
      )}
    </div>
  );
}

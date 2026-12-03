import { useState } from 'react';
import { CheckSquare, Plus, Square } from 'lucide-react';
import DiagnosticsView from './DiagnosticsView';

export default function ComparisonView({
  accounts,
  settings,
  active,
  dataVersion,
  onSelectAccount,
  onOpenSettings,
  globalTime,
  onChangeGlobalTime,
}) {
  const [selection, setSelection] = useState(null);
  const selected = selection ? accounts.filter((a) => selection.includes(a.id)) : accounts;

  function togglePlant(id) {
    const ids = selected.map((a) => a.id);
    if (ids.includes(id) && ids.length <= 2) return;
    setSelection(ids.includes(id) ? ids.filter((item) => item !== id) : [...ids, id]);
  }

  const plantControls = (
    <div className="sp-cmp-plants-bar" role="group" aria-label="Included plants for comparison">
      <span className="sp-compare-lbl">Plants ({selected.length}/{accounts.length}):</span>
      <div className="sp-cmp-chips">
        {accounts.map((account) => {
          const checked = selected.some((a) => a.id === account.id);
          const locked = checked && selected.length <= 2;
          return (
            <button
              type="button"
              key={account.id}
              className={`sp-cmp-chip ${checked ? 'is-selected' : ''}`}
              aria-pressed={checked}
              disabled={locked}
              title={locked ? 'At least 2 plants must remain selected' : `Toggle ${account.name}`}
              onClick={() => togglePlant(account.id)}
            >
              {checked ? <CheckSquare size={15} aria-hidden="true" /> : <Square size={15} aria-hidden="true" />}
              <span>{account.name}</span>
              {account.dcCapacityKwp ? <small>{account.dcCapacityKwp} kWp</small> : null}
            </button>
          );
        })}
        {selected.length < accounts.length && (
          <button type="button" className="solar-button" onClick={() => setSelection(null)}>
            Select all ({accounts.length})
          </button>
        )}
      </div>
    </div>
  );

  return (
    <div className="solar-view fleet-analysis-view">
      <header className="page-heading">
        <div>
          <h1>Compare plants</h1>
          <p className="page-subtitle">
            {selected.length} of {accounts.length} plants selected · Synchronized yield, efficiency &amp; fault benchmark
          </p>
        </div>
        {accounts.length < 2 && (
          <button type="button" onClick={onOpenSettings} className="solar-button">
            <Plus size={16} aria-hidden="true" /> Add plant
          </button>
        )}
      </header>
      {selected.length >= 2 ? (
        <DiagnosticsView
          accounts={selected}
          plantControls={plantControls}
          settings={settings}
          active={active}
          dataVersion={dataVersion}
          onSelectAccount={onSelectAccount}
          onOpenSettings={onOpenSettings}
          globalTime={globalTime}
          onChangeGlobalTime={onChangeGlobalTime}
        />
      ) : (
        <section className="sp-card">
          <h2 className="sp-card-title">Comparison needs at least two plants</h2>
          <p className="sp-muted-line">Connect another FoxESS plant to benchmark generation and electrical behavior.</p>
          {accounts[0] && (
            <button
              type="button"
              className="solar-button solar-button-primary"
              style={{ marginTop: 12 }}
              onClick={() => onSelectAccount(accounts[0].id)}
            >
              Open {accounts[0].name} in Overview
            </button>
          )}
        </section>
      )}
    </div>
  );
}


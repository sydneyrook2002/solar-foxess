import CompareDashboard from './CompareDashboard';

export default function ComparisonView({ accounts, active, dataVersion, onOpenSettings, onSelectAccount, selectedAccountId }) {
  return <CompareDashboard accounts={accounts} active={active} dataVersion={dataVersion} onOpenSettings={onOpenSettings} onSelectAccount={onSelectAccount} selectedAccountId={selectedAccountId} />;
}

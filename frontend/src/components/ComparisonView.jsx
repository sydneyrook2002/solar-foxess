import CompareDashboard from './CompareDashboard';

export default function ComparisonView({ accounts, active, dataVersion, onOpenSettings }) {
  return <CompareDashboard accounts={accounts} active={active} dataVersion={dataVersion} onOpenSettings={onOpenSettings} />;
}

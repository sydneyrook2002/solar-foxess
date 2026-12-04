import PlantDashboard from './PlantDashboard';

// The signed-in user's own plant is the page; every other plant is a comparison plant.
export default function Overview({ accounts, selectedAccountId, onOpenSettings, onOpenCompare, settings }) {
  const account = accounts.find((a) => a.id === selectedAccountId && a.canEdit !== false)
    || accounts.find((a) => a.isPrimary) || accounts.find((a) => a.canEdit !== false);
  if (!account) {
    return (
      <section className="home-empty">
        <h1>Connect your plant</h1>
        <p>Sign in with FoxCloud to see your plant here.</p>
        <button className="home-btn" onClick={onOpenSettings}>Manage plants</button>
      </section>
    );
  }
  const others = accounts.filter((a) => a !== account);
  return (
    <PlantDashboard
      key={account.id}
      account={account}
      otherCount={others.length}
      peerIds={others.map((a) => a.id)}
      settings={settings}
      onOpenSettings={onOpenSettings}
      onOpenCompare={others.length > 0 ? onOpenCompare : onOpenSettings}
    />
  );
}

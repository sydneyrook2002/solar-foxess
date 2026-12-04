import './dashboard.css';

const Bone = ({ h = 16, w = '100%', r = 10 }) => <span className="pd-skel pd-bone" style={{ height: h, width: w, borderRadius: r }} />;

// Shaped like the real page so nothing jumps when data arrives.
export default function PageSkeleton() {
  return (
    <div className="pd" role="status" aria-label="Loading your plant">
      <div className="pd-header"><div style={{ display: 'grid', gap: 8, flex: 1 }}><Bone h={30} w="45%" /><Bone h={14} w="65%" /></div></div>
      <div className="pd-grid">
        <section className="pd-card pd-hero" data-span="2"><Bone h={14} w="30%" /><Bone h={64} w="50%" r={16} /><div className="pd-stats">{[...Array(6)].map((_, i) => <Bone key={i} h={38} />)}</div></section>
        <section className="pd-card" data-span="2"><Bone h={20} w="35%" /><div className="pd-flow">{[...Array(3)].map((_, i) => <Bone key={i} h={110} r={18} />)}</div></section>
        <section className="pd-card" data-span="2"><Bone h={20} w="40%" />{[...Array(3)].map((_, i) => <Bone key={i} h={64} r={18} />)}</section>
        <section className="pd-card" data-span="2"><Bone h={20} w="40%" /><Bone h={240} r={18} /></section>
      </div>
    </div>
  );
}

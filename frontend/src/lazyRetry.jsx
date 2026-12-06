import { Component, lazy } from 'react';

// After a deploy the page that is already open asks for code files that no longer exist, which used to leave a blank screen.
// Reload once to pick up the new version; if it still fails, ErrorBoundary shows a message instead of nothing.
export function lazyRetry(load) {
  return lazy(() => load().catch((err) => {
    const key = 'solar-chunk-reload';
    if (!sessionStorage.getItem(key)) {
      sessionStorage.setItem(key, String(Date.now()));
      window.location.reload();
      return new Promise(() => {});
    }
    sessionStorage.removeItem(key);
    throw err;
  }));
}

export class ErrorBoundary extends Component {
  constructor(props) { super(props); this.state = { failed: false }; }
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidUpdate(prev) { if (this.state.failed && prev.resetKey !== this.props.resetKey) this.setState({ failed: false }); }
  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="pd-note" role="alert" style={{ margin: '24px' }}>
        <p>This part of the page could not load. It usually means the app was updated while this page was open.</p>
        <button type="button" className="pd-btn primary" onClick={() => window.location.reload()}>Reload</button>
      </div>
    );
  }
}

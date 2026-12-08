import { Component, lazy } from 'react';

// After a deploy the page that is already open asks for code files that no longer exist, which used to leave a blank screen.
// Reload once to pick up the new version; if it still fails, ErrorBoundary shows a message instead of nothing.
// At most one reload a minute, so a file that is really broken cannot loop, and a later update in the same tab still recovers.
export function retryImport(load) {
  return load().catch((err) => {
    const key = 'solar-chunk-reload';
    if (navigator.onLine !== false && !(Date.now() - Number(sessionStorage.getItem(key)) < 60_000)) {
      sessionStorage.setItem(key, String(Date.now()));
      window.location.reload();
      return new Promise(() => {});
    }
    throw err;
  });
}

export const lazyRetry = (load) => lazy(() => retryImport(load));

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

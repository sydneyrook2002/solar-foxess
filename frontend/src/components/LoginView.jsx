import { useState } from 'react';
import { Eye, EyeOff, Lock, LogIn, Moon, ShieldCheck, Sun, UserCheck } from 'lucide-react';
import { loginDashboard, setupDashboardAccount } from '../api';
import { useTheme } from '../theme';

export default function LoginView({ session, onSuccess }) {
  const { isLight, toggle } = useTheme();
  const isSetup = Boolean(session?.needsSetup);
  const [username, setUsername] = useState(isSetup ? '' : 'solar');
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(true);
  const [showPw, setShowPw] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError('Enter both username and password.');
      return;
    }
    setSubmitting(true);
    setError('');
    try {
      const fn = isSetup ? setupDashboardAccount : loginDashboard;
      const res = await fn(username.trim(), password, remember);
      onSuccess(res);
    } catch (err) {
      setError(err.message || 'Sign in failed.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="sp-login-page">
      <div className="sp-login-topbar">
        <span className="solar-brand">
          <span className="solar-brand-mark" aria-hidden="true">
            <Sun size={18} />
          </span>
          <span>Solar Monitor</span>
        </span>
        <button
          type="button"
          className="solar-icon-button"
          aria-label={isLight ? 'Switch to dark mode' : 'Switch to light mode'}
          onClick={toggle}
        >
          {isLight ? <Moon size={16} aria-hidden="true" /> : <Sun size={16} aria-hidden="true" />}
        </button>
      </div>

      <main className="sp-login-main">
        <section className="sp-card sp-login-card" aria-label="Sign in to Solar Monitor">
          <div className="sp-login-head">
            <div className="sp-login-badge" aria-hidden="true">
              {isSetup ? <UserCheck size={20} /> : <Lock size={20} />}
            </div>
            <h1>{isSetup ? 'Create dashboard login' : 'Sign in to Solar Monitor'}</h1>
            <p className="sp-muted-line">
              {isSetup
                ? 'Choose the username and password for this deployment. Your session stays active across visits.'
                : 'Sign in once on this device to auto-open your FoxESS plants and telemetry.'}
            </p>
          </div>

          <form onSubmit={handleSubmit} className="sp-login-form">
            <label className="solar-field" htmlFor="login-username">
              Username
              <input
                id="login-username"
                name="username"
                type="text"
                autoComplete="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="e.g. pugal or solar"
                required
              />
            </label>

            <label className="solar-field" htmlFor="login-password">
              Password
              <div className="sp-pw-wrap">
                <input
                  id="login-password"
                  name="password"
                  type={showPw ? 'text' : 'password'}
                  autoComplete={isSetup ? 'new-password' : 'current-password'}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Enter your password"
                  required
                />
                <button
                  type="button"
                  className="sp-pw-eye"
                  aria-label={showPw ? 'Hide password' : 'Show password'}
                  onClick={() => setShowPw((v) => !v)}
                >
                  {showPw ? <EyeOff size={15} aria-hidden="true" /> : <Eye size={15} aria-hidden="true" />}
                </button>
              </div>
            </label>

            <label className="sp-remember-row" htmlFor="login-remember">
              <input
                id="login-remember"
                name="remember"
                type="checkbox"
                checked={remember}
                onChange={(e) => setRemember(e.target.checked)}
              />
              <span>Keep me signed in (30-day auto-login)</span>
            </label>

            {error && (
              <p className="sp-login-error" role="alert">
                {error}
              </p>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="solar-button solar-button-primary sp-login-submit"
            >
              <LogIn size={16} aria-hidden="true" />
              {submitting ? 'Signing in…' : isSetup ? 'Create login & open dashboard' : 'Sign in'}
            </button>
          </form>

          <div className="sp-login-foot">
            <ShieldCheck size={14} aria-hidden="true" />
            <span>
              FoxESS inverter data connects securely on the server using your FoxCloud Open API keys (stored via Settings or environment config).
            </span>
          </div>
        </section>
      </main>
    </div>
  );
}

import { useEffect, useState } from 'react';
import { Eye, EyeOff, Lock, LogIn, Moon, ShieldCheck, Sun } from 'lucide-react';
import { loginDashboardWithFoxess } from '../api';
import { useTheme } from '../theme';

const NO_KEY_HINT = 'No active FoxESS API key';
const USER_KEY = 'solar.login.username';
const readSavedUser = () => { try { return localStorage.getItem(USER_KEY) || ''; } catch { return ''; } };
export const rememberedLogin = () => !!readSavedUser();

export default function LoginView({ onSuccess }) {
  const { isLight, toggle } = useTheme();
  const [username, setUsername] = useState(readSavedUser);
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(true);
  // The browser's own password manager fills the password (never stored by this app in plain text).
  useEffect(() => {
    if (!navigator.credentials?.get || !window.PasswordCredential) return;
    navigator.credentials.get({ password: true, mediation: 'optional' }).then((c) => {
      if (c?.password) { setUsername((u) => u || c.id); setPassword((p) => p || c.password); }
    }).catch(() => {});
  }, []);
  const [showPw, setShowPw] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [needsKey, setNeedsKey] = useState(false);
  const [allowCreate, setAllowCreate] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    setError('');
    try {
      await loginDashboardWithFoxess(username.trim(), password, remember, allowCreate);
      try {
        if (remember) {
          localStorage.setItem(USER_KEY, username.trim());
          if (window.PasswordCredential && navigator.credentials?.store) await navigator.credentials.store(new window.PasswordCredential({ id: username.trim(), password, name: username.trim() }));
        } else localStorage.removeItem(USER_KEY);
      } catch { /* saving is a convenience only */ }
      await onSuccess();
    } catch (err) {
      const message = err.message || 'Sign in failed.';
      if (message.includes(NO_KEY_HINT)) setNeedsKey(true);
      setError(message);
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
            <div className="sp-login-badge" aria-hidden="true"><Lock size={20} /></div>
            <h1>Sign in to Solar Monitor</h1>
            <p className="sp-muted-line">Use the FoxCloud account that owns your inverter. Its plants become your plants.</p>
          </div>

          <form onSubmit={handleSubmit} className="sp-login-form">
            <label className="solar-field" htmlFor="login-username">
              FoxCloud username or email
              <input
                id="login-username"
                name="username"
                type="text"
                autoComplete="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                maxLength={120}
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
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Enter your password"
                  maxLength={200}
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
              <span>Remember me: stay signed in for 30 days and keep my username (your browser offers to save the password)</span>
            </label>

            {needsKey && (
              <label className="sp-remember-row" htmlFor="login-create-key">
                <input
                  id="login-create-key"
                  type="checkbox"
                  checked={allowCreate}
                  onChange={(e) => setAllowCreate(e.target.checked)}
                />
                <span>This account has no API key. Create one for Solar Monitor (existing keys are never changed).</span>
              </label>
            )}

            {error && <p className="sp-login-error" role="alert">{error}</p>}

            <button type="submit" disabled={submitting} className="solar-button solar-button-primary sp-login-submit">
              <LogIn size={16} aria-hidden="true" />
              {submitting ? 'Please wait…' : 'Sign in with FoxCloud'}
            </button>
          </form>

          <div className="sp-login-links">
            <a className="solar-button" href="https://www.foxesscloud.com/v2/signUp" target="_blank" rel="noreferrer">
              Create a FoxCloud account
            </a>
          </div>

          <div className="sp-login-foot">
            <ShieldCheck size={14} aria-hidden="true" />
            <span>Your password is only used to sign in to FoxCloud and is not stored in plain text.</span>
          </div>
        </section>
      </main>
    </div>
  );
}

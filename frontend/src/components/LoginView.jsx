import { useState } from 'react';
import { Eye, EyeOff, Lock, LogIn, Moon, ShieldCheck, Sun, UserCheck } from 'lucide-react';
import { completeAccountLink, loginDashboard, loginDashboardWithFoxess, requestAccountLink, setupDashboardAccount } from '../api';
import { useTheme } from '../theme';

export default function LoginView({ session, link, onDismissLink, onSuccess }) {
  const { isLight, toggle } = useTheme();
  const isSetup = Boolean(session?.needsSetup);
  const [mode, setMode] = useState('login');
  const [authProvider, setAuthProvider] = useState('foxess');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(true);
  const [showPw, setShowPw] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const requestingLink = mode !== 'login';
  const settingPassword = Boolean(link || isSetup);
  const usingFoxess = !link && !isSetup && mode === 'login' && authProvider === 'foxess';
  const title = link?.purpose === 'register' ? 'Create your password'
    : link ? 'Reset your password'
    : mode === 'register' ? 'Create an account'
    : mode === 'recover' ? 'Reset your password'
    : isSetup ? 'Create dashboard login' : 'Sign in to Solar Monitor';
  const action = link ? (link.purpose === 'register' ? 'Create account' : 'Save password')
    : requestingLink ? 'Send email link'
    : isSetup ? 'Create login & open dashboard'
    : usingFoxess ? 'Sign in with FoxESS' : 'Sign in';

  const changeMode = (next) => {
    if (link) onDismissLink();
    setMode(next);
    setError('');
    setNotice('');
    setPassword('');
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    setError('');
    setNotice('');
    try {
      if (link) {
        await completeAccountLink(link.purpose, link.token, password);
        await onSuccess();
      } else if (requestingLink) {
        await requestAccountLink(mode, username.trim());
        setNotice('If this address is eligible, check your inbox for a link. It expires after 30 minutes.');
      } else {
        const fn = isSetup ? setupDashboardAccount : usingFoxess ? loginDashboardWithFoxess : loginDashboard;
        await fn(username.trim(), password, remember);
        await onSuccess();
      }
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
            <h1>{title}</h1>
            {link && <p className="sp-muted-line">Use at least 12 characters.</p>}
            {!link && !isSetup && mode === 'login' && (
              <p className="sp-muted-line">
                {usingFoxess
                  ? 'Sign in with your FoxESS account — auto-fetches your inverter & API key on first login.'
                  : 'Use your dashboard owner username or registered email.'}
              </p>
            )}
          </div>

          {!link && !isSetup && mode === 'login' && (
            <div className="sp-pill-picker sp-login-tabs" role="tablist" aria-label="Sign-in method">
              <button
                type="button"
                role="tab"
                aria-selected={authProvider === 'foxess'}
                aria-pressed={authProvider === 'foxess'}
                onClick={() => { setAuthProvider('foxess'); setError(''); }}
              >
                FoxESS Account
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={authProvider === 'classic'}
                aria-pressed={authProvider === 'classic'}
                onClick={() => { setAuthProvider('classic'); setError(''); }}
              >
                Owner / Classic
              </button>
            </div>
          )}

          <form onSubmit={handleSubmit} className="sp-login-form">
            {!link && <label className="solar-field" htmlFor="login-username">
              {requestingLink ? 'Email address' : usingFoxess ? 'FoxESS username or email' : isSetup ? 'Owner username' : 'Email or username'}
              <input
                id="login-username"
                name="username"
                type={requestingLink ? 'email' : 'text'}
                autoComplete={requestingLink ? 'email' : 'username'}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                maxLength={120}
                required
              />
            </label>}

            {(!requestingLink || link) && <label className="solar-field" htmlFor="login-password">
              Password
              <div className="sp-pw-wrap">
                <input
                  id="login-password"
                  name="password"
                  type={showPw ? 'text' : 'password'}
                  autoComplete={settingPassword ? 'new-password' : 'current-password'}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Enter your password"
                  minLength={link ? 12 : isSetup ? 4 : undefined}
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
            </label>}

            {!link && !requestingLink && <label className="sp-remember-row" htmlFor="login-remember">
              <input
                id="login-remember"
                name="remember"
                type="checkbox"
                checked={remember}
                onChange={(e) => setRemember(e.target.checked)}
              />
              <span>Keep me signed in (30-day auto-login)</span>
            </label>}

            {error && (
              <p className="sp-login-error" role="alert">
                {error}
              </p>
            )}
            {notice && <p className="sp-muted-line" role="status">{notice}</p>}

            <button
              type="submit"
              disabled={submitting}
              className="solar-button solar-button-primary sp-login-submit"
            >
              <LogIn size={16} aria-hidden="true" />
              {submitting ? 'Please wait…' : action}
            </button>
          </form>

          {!isSetup && (
            <div className="sp-login-links">
              {link || requestingLink
                ? <button type="button" className="solar-button" onClick={() => changeMode('login')}>Back to sign in</button>
                : <>
                    {session?.registrationEnabled && <button type="button" className="solar-button" onClick={() => changeMode('register')}>Create an account</button>}
                    {session?.recoveryEnabled && <button type="button" className="solar-button" onClick={() => changeMode('recover')}>Forgot password?</button>}
                  </>}
            </div>
          )}

          <div className="sp-login-foot">
            <ShieldCheck size={14} aria-hidden="true" />
            <span>
              Connect your FoxCloud plants after signing in.
            </span>
          </div>
        </section>
      </main>
    </div>
  );
}

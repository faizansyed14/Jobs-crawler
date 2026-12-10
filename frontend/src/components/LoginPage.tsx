import { useEffect, useRef, useState, type FormEvent } from "react";
import { auth } from "../api";

type Props = {
  onSignedIn: (username: string) => void;
  /** Shown above the form, e.g. after a session expired. */
  notice?: string | null;
};

function formatWait(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return m > 0 ? `${m}:${String(s).padStart(2, "0")}` : `${s}s`;
}

export function LoginPage({ onSignedIn, notice }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hint, setHint] = useState<string | null>(null);
  const [lockedUntil, setLockedUntil] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const userRef = useRef<HTMLInputElement>(null);
  const passRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    userRef.current?.focus();
  }, []);

  // Count down a lockout, then allow sign-in again.
  useEffect(() => {
    if (lockedUntil == null) return;
    const id = window.setInterval(() => {
      const t = Date.now();
      setNow(t);
      if (t >= lockedUntil) {
        setLockedUntil(null);
        setError(null);
      }
    }, 1000);
    return () => window.clearInterval(id);
  }, [lockedUntil]);

  const locked = lockedUntil != null && now < lockedUntil;
  const waitLeft = locked ? Math.ceil((lockedUntil! - now) / 1000) : 0;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy || locked) return;
    if (!username.trim() || !password) {
      setError("Enter your username and password.");
      return;
    }
    setBusy(true);
    setError(null);
    setHint(null);
    const result = await auth.login(username.trim(), password);
    setBusy(false);
    if (result.ok) {
      setPassword("");
      onSignedIn(result.username);
      return;
    }
    setError(result.message);
    setPassword("");
    if (result.retryAfter) {
      setNow(Date.now());
      setLockedUntil(Date.now() + result.retryAfter * 1000);
    } else {
      if (result.attemptsLeft != null && result.attemptsLeft <= 3) {
        setHint(
          `${result.attemptsLeft} attempt${result.attemptsLeft === 1 ? "" : "s"} left before sign-in is paused for this device.`
        );
      }
      passRef.current?.focus();
    }
  }

  return (
    <div className="login-shell">
      <div className="login-panel">
        <div className="login-brand">
          <span className="brand-mark lg">GJ</span>
          <div>
            <strong>Gulf Jobs</strong>
            <span>Job market intelligence</span>
          </div>
        </div>

        <form className="login-card" onSubmit={submit} noValidate>
          <div className="login-head">
            <h1>Sign in</h1>
            <p>Use the account set up for this server.</p>
          </div>

          {notice && !error && (
            <div className="login-alert info" role="status">
              {notice}
            </div>
          )}
          {error && (
            <div className="login-alert error" role="alert">
              {error}
              {locked && (
                <span className="login-wait mono"> You can try again in {formatWait(waitLeft)}.</span>
              )}
            </div>
          )}

          <label className="login-field">
            <span>Username</span>
            <input
              ref={userRef}
              type="text"
              name="username"
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              disabled={busy || locked}
              maxLength={200}
            />
          </label>

          <label className="login-field">
            <span>Password</span>
            <div className="password-wrap">
              <input
                ref={passRef}
                type={showPassword ? "text" : "password"}
                name="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                disabled={busy || locked}
                maxLength={500}
              />
              <button
                type="button"
                className="password-toggle"
                onClick={() => setShowPassword((v) => !v)}
                aria-label={showPassword ? "Hide password" : "Show password"}
                tabIndex={-1}
              >
                {showPassword ? "Hide" : "Show"}
              </button>
            </div>
          </label>

          {hint && <p className="login-hint">{hint}</p>}

          <button type="submit" className="btn primary login-submit" disabled={busy || locked}>
            {busy ? "Signing in..." : locked ? `Locked (${formatWait(waitLeft)})` : "Sign in"}
          </button>
        </form>

        <p className="login-foot">
          Authorised users only. Repeated failed attempts pause sign-in for 15 minutes.
        </p>
      </div>
    </div>
  );
}

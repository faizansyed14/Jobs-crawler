import { useCallback, useEffect, useState } from "react";
import App from "./App";
import { AUTH_REQUIRED_EVENT, auth } from "./api";
import { LoginPage } from "./components/LoginPage";

type State =
  | { phase: "checking" }
  | { phase: "signed-out"; notice: string | null }
  | { phase: "signed-in"; username: string };

/** Shows the login page until the API confirms a session, then the app. */
export function AuthGate() {
  const [state, setState] = useState<State>({ phase: "checking" });

  useEffect(() => {
    let cancelled = false;
    void auth.me().then((user) => {
      if (cancelled) return;
      setState(user ? { phase: "signed-in", username: user } : { phase: "signed-out", notice: null });
    });
    return () => {
      cancelled = true;
    };
  }, []);

  // Any API call answered with 401 (session expired, password changed in .env).
  useEffect(() => {
    const onExpired = () =>
      setState((s) =>
        s.phase === "signed-in"
          ? { phase: "signed-out", notice: "Your session has ended. Please sign in again." }
          : s
      );
    window.addEventListener(AUTH_REQUIRED_EVENT, onExpired);
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, onExpired);
  }, []);

  const signOut = useCallback(async () => {
    await auth.logout();
    setState({ phase: "signed-out", notice: "You have been signed out." });
  }, []);

  if (state.phase === "checking") {
    return <div className="login-shell" aria-busy="true" />;
  }
  if (state.phase === "signed-out") {
    return (
      <LoginPage
        notice={state.notice}
        onSignedIn={(username) => setState({ phase: "signed-in", username })}
      />
    );
  }
  return <App username={state.username} onSignOut={signOut} />;
}

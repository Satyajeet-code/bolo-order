import { type FormEvent, useState } from "react";

import { ApiError } from "../api/ApiClient";

type Mode = "login" | "register";

interface Props {
  onLogin: (email: string, password: string) => Promise<void>;
  onRegister: (distributionName: string, email: string, password: string) => Promise<void>;
}

/** The first screen: log in, or register a new distribution (the person who registers becomes its admin). */
export function AuthPage({ onLogin, onRegister }: Props) {
  const [mode, setMode] = useState<Mode>("login");
  const [distributionName, setDistributionName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function switchMode(next: Mode) {
    setMode(next);
    setError(null);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (mode === "login") {
        await onLogin(email, password);
      } else {
        await onRegister(distributionName, email, password);
      }
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Something went wrong. Please try again.");
      setBusy(false);
    }
  }

  return (
    <main className="page page-narrow">
      <h1 className="brand">Bolo Order</h1>
      <form className="card" onSubmit={(event) => void submit(event)}>
        <h2>{mode === "login" ? "Log in" : "Register your distribution"}</h2>

        {mode === "register" && (
          <label className="field">
            <span>Distribution name</span>
            <input
              value={distributionName}
              onChange={(event) => setDistributionName(event.target.value)}
              autoComplete="organization"
              required
              maxLength={120}
            />
          </label>
        )}
        <label className="field">
          <span>Email</span>
          <input
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            autoComplete="email"
            required
          />
        </label>
        <label className="field">
          <span>Password</span>
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete={mode === "login" ? "current-password" : "new-password"}
            required
            minLength={mode === "register" ? 10 : 1}
          />
        </label>
        {mode === "register" && <p className="hint">At least 10 characters. You become the admin of this distribution.</p>}

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}

        <button type="submit" className="primary-button" disabled={busy}>
          {busy ? "Please wait…" : mode === "login" ? "Log in" : "Register"}
        </button>

        {mode === "login" ? (
          <button type="button" className="link-button" onClick={() => switchMode("register")}>
            New here? Register your distribution
          </button>
        ) : (
          <button type="button" className="link-button" onClick={() => switchMode("login")}>
            Already registered? Log in
          </button>
        )}
      </form>
    </main>
  );
}

import { type FormEvent, useCallback, useEffect, useState } from "react";

import { api, ApiError, type CreatedSalesman, type Salesman, type User } from "../api/ApiClient";
import { ApprovalsSection } from "./ApprovalsSection";
import { CostSection } from "./CostSection";
import { DashboardSection } from "./DashboardSection";
import { NicknamesSection } from "./NicknamesSection";
import { ReconciliationSection } from "./ReconciliationSection";

interface Props {
  user: User;
  onLogout: () => void;
}

/**
 * The admin's screen: approve or reject the orders over a shop's credit limit, see how the day is going (the dashboard),
 * and add salesmen.
 */
export function AdminPage({ user, onLogout }: Props) {
  const [salesmen, setSalesmen] = useState<Salesman[]>([]);
  const [email, setEmail] = useState("");
  const [created, setCreated] = useState<CreatedSalesman | null>(null); // shown once: the password cannot be fetched again
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    try {
      setSalesmen(await api.listSalesmen());
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not load the salesmen.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function add(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setCreated(null);
    try {
      setCreated(await api.addSalesman(email));
      setEmail("");
      setCopied(false);
      await load();
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not add the salesman.");
    } finally {
      setBusy(false);
    }
  }

  async function copyLogin() {
    if (created) {
      await navigator.clipboard.writeText(`Email: ${created.email}\nPassword: ${created.password}`);
      setCopied(true);
    }
  }

  return (
    <main className="page">
      <header className="header">
        <div>
          <h1>{user.distributor_name}</h1>
          <p className="hint">Admin · {user.email}</p>
        </div>
        <button type="button" className="link-button" onClick={onLogout}>
          Log out
        </button>
      </header>

      <ApprovalsSection />

      <DashboardSection />

      <CostSection />

      <ReconciliationSection />

      <NicknamesSection />

      <form className="card" onSubmit={(event) => void add(event)}>
        <h2>Add a salesman</h2>
        <label className="field">
          <span>Salesman's email</span>
          <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required />
        </label>
        <button type="submit" className="primary-button" disabled={busy}>
          {busy ? "Adding…" : "Add salesman"}
        </button>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </form>

      {created && (
        <section className="card card-notice" role="status">
          <h2>Give this login to {created.email}</h2>
          <p className="secret">{created.password}</p>
          <p className="hint">This password is shown only now. It cannot be shown again, so copy it before you leave.</p>
          <button type="button" className="primary-button" onClick={() => void copyLogin()}>
            {copied ? "Copied" : "Copy email and password"}
          </button>
        </section>
      )}

      <section className="card">
        <h2>Your salesmen ({salesmen.length})</h2>
        {salesmen.length === 0 ? (
          <p className="empty">No salesmen yet.</p>
        ) : (
          <ul className="people">
            {salesmen.map((salesman) => (
              <li key={salesman.id}>
                <span>{salesman.email}</span>
                {!salesman.active && <span className="chip">switched off</span>}
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}

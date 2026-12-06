import { useCallback, useEffect, useState } from "react";

import { api, ApiError, type ReconciliationStatus } from "../api/ApiClient";
import { checkedAt, duplicateValue, problemLines } from "./reconciliationFormat";

/**
 * The proof that no order went into Tally twice: the owner presses "Check now", the server compares every order it
 * posted with the Sales Orders Tally really holds, and the number of duplicate commits is shown (it must be 0).
 */
export function ReconciliationSection() {
  const [status, setStatus] = useState<ReconciliationStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);

  const load = useCallback(async () => {
    try {
      setStatus(await api.getReconciliation());
      setError(null);
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not load the checks.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function checkNow() {
    setChecking(true);
    setError(null);
    try {
      await api.runReconciliation();
      await load();
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not run the check.");
    } finally {
      setChecking(false);
    }
  }

  const last = status?.last_run ?? null;
  const problems = last ? problemLines(last) : [];

  return (
    <section className="card" aria-labelledby="reconciliation-heading">
      <h2 id="reconciliation-heading">Duplicate check</h2>
      <p className="hint">
        Compares every order posted here with the orders Tally really holds. Tally and the connector must be running.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="tiles">
        <div className="tile">
          <span className="tile-value">{duplicateValue(last)}</span>
          <span className="tile-label">Orders sent to Tally twice</span>
          <span className="hint">{checkedAt(last?.checked_at ?? null)}</span>
        </div>
        <div className="tile">
          <span className="tile-value">{status ? String(status.runs_total) : "–"}</span>
          <span className="tile-label">Checks run</span>
          <span className="hint">{status ? `${status.runs_with_duplicates} found a duplicate` : ""}</span>
        </div>
        <div className="tile">
          <span className="tile-value">{last ? `${last.our_orders} / ${last.tally_orders}` : "–"}</span>
          <span className="tile-label">Orders here / in Tally</span>
        </div>
      </div>
      <button type="button" onClick={() => void checkNow()} disabled={checking}>
        {checking ? "Checking…" : "Check now"}
      </button>
      {last && last.ok && <p className="hint">Everything matches: each order is in Tally exactly once.</p>}
      {problems.length > 0 && (
        <ul className="problems" role="alert">
          {problems.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

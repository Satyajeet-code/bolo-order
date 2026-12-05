import { useCallback, useEffect, useState } from "react";

import { api, ApiError, type Decision, type PendingApproval } from "../api/ApiClient";

/** How often the list looks for new orders. The salesman is on a call, waiting for this decision. */
const REFRESH_MS = 4000;

/** 5400 -> "₹5,400" and 410.5 -> "₹410.5", the way an Indian shop owner reads money. */
export function rupees(amount: number): string {
  return `₹${amount.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

/**
 * The orders that do not fit a shop's credit limit and wait for the owner. Approving sends the order to Tally; the
 * voice agent can ask but never decide. An order he approved that is not in Tally yet (Tally did not answer) stays here
 * with a button to send it again.
 */
export function ApprovalsSection() {
  const [orders, setOrders] = useState<PendingApproval[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setOrders(await api.listApprovals());
      setError(null);
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not load the orders waiting for approval.");
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  async function decide(order: PendingApproval, decision: Decision) {
    setBusyId(order.id);
    setNotice(null);
    setError(null);
    try {
      const result = await api.decideApproval(order.id, decision);
      setNotice(`${order.shop_name}: ${result.message}`);
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not save the decision. Please try again.");
    } finally {
      setBusyId(null);
      await load();
    }
  }

  return (
    <section className="card" aria-labelledby="approvals-heading">
      <h2 id="approvals-heading">Orders waiting for your approval ({orders.length})</h2>
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {loaded && orders.length === 0 && !error && <p className="empty">Nothing is waiting for you.</p>}
      <ul className="approvals">
        {orders.map((order) => (
          <li key={order.id} className="approval">
            <div className="approval-head">
              <strong>{order.shop_name}</strong>
              <span className="hint">asked by {order.salesman_email}</span>
            </div>
            <ul className="approval-lines">
              {order.lines.map((line) => (
                <li key={line.item_name}>
                  <span>
                    {line.item_name} × {line.packets}
                  </span>
                  <span>{rupees(line.line_total)}</span>
                </li>
              ))}
            </ul>
            <p className="approval-total">Order total {rupees(order.order_total)}</p>
            <p className="hint">
              The shop owes {rupees(order.credit_used)} against a limit of {rupees(order.credit_limit)}. This order
              takes it {rupees(order.over_by)} over.
            </p>
            {order.status === "pending" ? (
              <div className="button-row">
                <button
                  type="button"
                  className="primary-button"
                  disabled={busyId !== null}
                  onClick={() => void decide(order, "approve")}
                >
                  Approve
                </button>
                <button
                  type="button"
                  className="secondary-button"
                  disabled={busyId !== null}
                  onClick={() => void decide(order, "reject")}
                >
                  Reject
                </button>
              </div>
            ) : (
              <div className="button-row">
                <p className="hint">Approved, but it is not in Tally yet.</p>
                <button
                  type="button"
                  className="primary-button"
                  disabled={busyId !== null}
                  onClick={() => void decide(order, "approve")}
                >
                  Send to Tally again
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

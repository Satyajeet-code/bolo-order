import { useCallback, useEffect, useState } from "react";

import { api, ApiError, type CostReport } from "../api/ApiClient";
import {
  captureHint,
  captureValue,
  costPerOrder,
  deckEstimate,
  dollars,
  minutesSaved,
  netSaving,
  tokenCount,
  usageNote,
} from "./costFormat";

/**
 * The cost math, worked out in the open: the tokens of every call x Google's price per million = dollars, then rupees at
 * the exchange rate, divided by the orders posted from those calls. Next to it, how long an order took to capture and
 * what that saves against typing it into Tally by hand (the deck's model).
 */
export function CostSection() {
  const [report, setReport] = useState<CostReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setReport(await api.getCost());
      setError(null);
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not load the cost.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="card" aria-labelledby="cost-heading">
      <h2 id="cost-heading">Cost per order</h2>
      <p className="hint">
        What Gemini cost, per order posted, over the last {report?.window_days ?? 30} days. Every call counts, also the
        ones that posted nothing.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="tiles">
        <div className="tile">
          <span className="tile-value">{costPerOrder(report)}</span>
          <span className="tile-label">Gemini cost per order</span>
          {report && <span className="hint">{deckEstimate(report)}</span>}
        </div>
        <div className="tile">
          <span className="tile-value">{captureValue(report)}</span>
          <span className="tile-label">Call time per order</span>
          <span className="hint">{captureHint(report)}</span>
        </div>
        <div className="tile">
          <span className="tile-value">{minutesSaved(report)}</span>
          <span className="tile-label">Minutes saved</span>
          {report && <span className="hint">against {report.manual.minutes_per_order} min typing an order</span>}
        </div>
        <div className="tile">
          <span className="tile-value">{netSaving(report)}</span>
          <span className="tile-label">Saved after Gemini cost</span>
          {report && (
            <span className="hint">
              typing costs ₹{report.manual.inr_per_order} an order ({report.manual.minutes_per_order} min at ₹
              {report.manual.inr_per_hour} an hour)
            </span>
          )}
        </div>
      </div>

      {report && (
        <>
          <h3>How it is worked out</h3>
          <table className="trace">
            <thead>
              <tr>
                <th>Tokens</th>
                <th className="number">Count</th>
                <th className="number">$ per 1M</th>
                <th className="number">Dollars</th>
              </tr>
            </thead>
            <tbody>
              {report.lines.map((line) => (
                <tr key={line.label}>
                  <td>{line.label}</td>
                  <td className="number">{tokenCount(line.tokens)}</td>
                  <td className="number">{line.usd_per_million.toFixed(2)}</td>
                  <td className="number">{dollars(line.usd)}</td>
                </tr>
              ))}
              <tr>
                <td>
                  <strong>All {report.calls} calls</strong>
                </td>
                <td className="number">{tokenCount(report.total_tokens)}</td>
                <td />
                <td className="number">
                  <strong>{dollars(report.gemini_usd)}</strong>
                </td>
              </tr>
            </tbody>
          </table>
          <p className="hint">
            {dollars(report.gemini_usd)} × ₹{report.usd_inr} per dollar = ₹{report.gemini_inr.toFixed(2)}
            {report.orders > 0 && ` ÷ ${report.orders} orders = ${costPerOrder(report)} per order`}. Gemini Live bills the
            whole conversation again every turn; the tokens above already include that.
          </p>
          <p className="hint">{usageNote(report)}</p>
        </>
      )}
    </section>
  );
}

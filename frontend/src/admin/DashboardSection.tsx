import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError, type Dashboard, type Speed } from "../api/ApiClient";
import { rupees } from "./ApprovalsSection";
import { autoPostedPercent, formatMs, traceResult, traceTime } from "./dashboardFormat";

/** How often the dashboard asks again. The trace looks live because it is this short. */
const REFRESH_MS = 3000;

interface TileProps {
  value: string;
  label: string;
  hint?: string;
}

function Tile({ value, label, hint }: TileProps) {
  return (
    <div className="tile">
      <span className="tile-value">{value}</span>
      <span className="tile-label">{label}</span>
      {hint && <span className="hint">{hint}</span>}
    </div>
  );
}

/** "slow end 1.3 s · 5 turns": what a speed tile says under its median. */
function speedHint(speed: Speed, unit: string): string {
  if (speed.count === 0) {
    return `no ${unit} yet`;
  }
  return `slow end ${formatMs(speed.p95_ms)} · ${speed.count} ${unit}`;
}

/**
 * The owner's dashboard: how the day is going, how fast the agent answers, and the latest tool calls. It asks the
 * server every few seconds (and rests while the tab is hidden). Only numbers, tool names and order numbers are shown.
 */
export function DashboardSection() {
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const asking = useRef(false); // a slow answer must not pile up more questions behind it

  const load = useCallback(async () => {
    if (asking.current) {
      return;
    }
    asking.current = true;
    try {
      setDashboard(await api.getDashboard());
      setError(null);
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not load the dashboard.");
    } finally {
      asking.current = false;
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        void load();
      }
    }, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const tiles = dashboard?.tiles;
  const answers = dashboard?.answer_speed;
  const tools = dashboard?.tool_speed;

  return (
    <section className="card" aria-labelledby="dashboard-heading">
      <h2 id="dashboard-heading">Today</h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!dashboard && !error && <p className="empty">Loading…</p>}

      {tiles && answers && tools && (
        <>
          <div className="tiles">
            <Tile value={String(tiles.posted_today)} label="Orders posted" />
            <Tile value={autoPostedPercent(tiles)} label="Went through on their own" />
            <Tile value={String(tiles.needed_approval_today)} label="Needed your approval" />
            <Tile value={String(tiles.held_now)} label="Waiting for you now" />
            <Tile value={String(tiles.cancelled_today)} label="Cancelled" />
            <Tile value={rupees(tiles.value_today)} label="Value of the orders" />
          </div>

          <h3>How fast</h3>
          <div className="tiles">
            <Tile
              value={formatMs(answers.without_tools.p50_ms)}
              label="Agent starts to answer (median)"
              hint={speedHint(answers.without_tools, "turns")}
            />
            <Tile
              value={formatMs(answers.with_tools.p50_ms)}
              label="…when it used a tool first"
              hint={speedHint(answers.with_tools, "turns")}
            />
            <Tile
              value={formatMs(tools.speed.p50_ms)}
              label="A tool answers (median)"
              hint={`${speedHint(tools.speed, "calls")}${tools.tool_errors > 0 ? ` · ${tools.tool_errors} refused` : ""}`}
            />
          </div>
          <p className="hint">
            The last 24 hours. The agent&apos;s speed is measured on the server from the end of the salesman&apos;s
            speech to the first sound, so it is an estimate.
            {answers.turns_late > 0 &&
              ` ${answers.turns_late} of ${answers.turns_total} turns are left out: his words reached us late.`}
            {answers.turns_unmeasurable > 0 &&
              ` ${answers.turns_unmeasurable} turns are left out: the answer came together with the end of his speech, so no waiting time can be told.`}
          </p>

          <h3>Live trace</h3>
          {dashboard.trace.length === 0 ? (
            <p className="empty">No tool has been called yet.</p>
          ) : (
            <table className="trace">
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">Tool</th>
                  <th scope="col">Result</th>
                  <th scope="col" className="number">
                    Took
                  </th>
                  <th scope="col">Order</th>
                </tr>
              </thead>
              <tbody>
                {dashboard.trace.map((row, index) => (
                  <tr key={`${row.created_at}-${index}`} className={row.status === "error" && row.error_message !== "needs_approval" ? "trace-error" : undefined}>
                    <td>{traceTime(row.created_at)}</td>
                    <td>{row.tool}</td>
                    <td>{traceResult(row.status, row.error_message)}</td>
                    <td className="number">{formatMs(row.duration_ms)}</td>
                    <td>{row.order_number ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
    </section>
  );
}

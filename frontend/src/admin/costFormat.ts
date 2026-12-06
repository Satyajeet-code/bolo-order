import type { CostReport } from "../api/ApiClient";

/** The target of the deck: a salesman gets an order into the ERP in about this many seconds. */
export const CAPTURE_TARGET_SECONDS = 90;

function rupeeAmount(amount: number): string {
  return `₹${amount.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** The big number: Gemini's cost of one order in rupees, or "–" until an order was posted. */
export function costPerOrder(report: CostReport | null): string {
  return report?.inr_per_order == null ? "–" : rupeeAmount(report.inr_per_order);
}

/** What the deck estimated, to read beside the measured figure: "deck estimate ₹5.80 – ₹9.60". */
export function deckEstimate(report: CostReport): string {
  return `deck estimate ${rupeeAmount(report.deck_inr_per_order_low)} – ${rupeeAmount(report.deck_inr_per_order_high)}`;
}

/** "62 s / 88 s" (the median and the slow end of the seconds a call took per order), or "–". */
export function captureValue(report: CostReport | null): string {
  const time = report?.capture_time;
  if (!time || time.p50_seconds === null || time.p90_seconds === null) {
    return "–";
  }
  return `${Math.round(time.p50_seconds)} s / ${Math.round(time.p90_seconds)} s`;
}

/** Says whether 9 in 10 calls beat the deck's target, or that there is nothing to judge yet. */
export function captureHint(report: CostReport | null): string {
  const p90 = report?.capture_time.p90_seconds;
  if (p90 == null) {
    return `target ${CAPTURE_TARGET_SECONDS} s · no order posted yet`;
  }
  const verdict = p90 <= CAPTURE_TARGET_SECONDS ? "within" : "over";
  return `median / slow end · ${verdict} the ${CAPTURE_TARGET_SECONDS} s target`;
}

/** "42 min", or "–" before the first order. */
export function minutesSaved(report: CostReport | null): string {
  return report?.minutes_saved == null ? "–" : `${report.minutes_saved.toLocaleString("en-IN", { maximumFractionDigits: 1 })} min`;
}

/** The saving in rupees after the Gemini cost (it can be negative), or "–". */
export function netSaving(report: CostReport | null): string {
  if (report?.inr_saved == null) {
    return "–";
  }
  const amount = rupeeAmount(Math.abs(report.inr_saved));
  return report.inr_saved < 0 ? `−${amount}` : amount;
}

/** The cost in dollars with the precision small amounts need. */
export function dollars(amount: number): string {
  return `$${amount.toLocaleString("en-US", { minimumFractionDigits: 4, maximumFractionDigits: 4 })}`;
}

/** Tokens in the working: whole numbers with thousands separators. */
export function tokenCount(count: number): string {
  return count.toLocaleString("en-IN");
}

/**
 * The honest note under the numbers: how much of the figure Google's own usage report backs. The cost is worked out
 * from the usage the model reports at the end of each turn, so a call without it is counted as zero tokens.
 */
export function usageNote(report: CostReport): string {
  if (report.calls === 0) {
    return "No call in the last " + report.window_days + " days yet.";
  }
  if (report.calls_with_usage === report.calls) {
    return `All ${report.calls} calls reported their usage. This is an estimate: compare it with the Billing report once.`;
  }
  return `${report.calls_with_usage} of ${report.calls} calls reported usage; the other calls are counted as zero tokens, so the cost is at least this much.`;
}

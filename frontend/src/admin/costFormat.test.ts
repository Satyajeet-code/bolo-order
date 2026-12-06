import { describe, expect, it } from "vitest";

import type { CostReport } from "../api/ApiClient";
import {
  captureHint,
  captureValue,
  costPerOrder,
  deckEstimate,
  dollars,
  minutesSaved,
  netSaving,
  usageNote,
} from "./costFormat";

function report(overrides: Partial<CostReport> = {}): CostReport {
  return {
    window_days: 30,
    calls: 4,
    calls_with_usage: 4,
    orders: 10,
    total_tokens: 350000,
    lines: [],
    gemini_usd: 1.05,
    gemini_inr: 105,
    usd_inr: 100,
    inr_per_order: 10.5,
    usd_per_order: 0.105,
    deck_inr_per_order_low: 5.8,
    deck_inr_per_order_high: 9.6,
    capture_time: { calls: 3, p50_seconds: 61.6, p90_seconds: 85.2 },
    manual: { minutes_per_order: 5, inr_per_hour: 150, inr_per_order: 12.5 },
    minutes_saved: 40,
    inr_saved: 20,
    ...overrides,
  };
}

describe("cost display", () => {
  it("shows the cost per order in rupees with paise, and a dash before the first order", () => {
    expect(costPerOrder(report())).toBe("₹10.50");
    expect(costPerOrder(report({ inr_per_order: null }))).toBe("–");
    expect(costPerOrder(null)).toBe("–");
  });

  it("puts the deck's estimate beside the measured figure", () => {
    expect(deckEstimate(report())).toBe("deck estimate ₹5.80 – ₹9.60");
  });

  it("shows the median and slow end of the capture time, and says whether the target of 90 s is met", () => {
    expect(captureValue(report())).toBe("62 s / 85 s");
    expect(captureHint(report())).toContain("within the 90 s target");
    expect(captureHint(report({ capture_time: { calls: 1, p50_seconds: 95, p90_seconds: 120 } }))).toContain(
      "over the 90 s target",
    );
  });

  it("says there is nothing to judge before an order was posted", () => {
    const none = report({ capture_time: { calls: 0, p50_seconds: null, p90_seconds: null } });

    expect(captureValue(none)).toBe("–");
    expect(captureHint(none)).toContain("no order posted yet");
  });

  it("shows minutes saved and a saving that can be negative", () => {
    expect(minutesSaved(report())).toBe("40 min");
    expect(minutesSaved(report({ minutes_saved: null }))).toBe("–");
    expect(netSaving(report())).toBe("₹20.00");
    expect(netSaving(report({ inr_saved: -2387.5 }))).toBe("−₹2,387.50");
    expect(netSaving(report({ inr_saved: null }))).toBe("–");
  });

  it("shows dollars with four decimals, because a call costs fractions of a cent per token", () => {
    expect(dollars(0.105)).toBe("$0.1050");
  });

  it("is plain about how much of the figure the model's own usage report backs", () => {
    expect(usageNote(report())).toContain("All 4 calls reported their usage");
    expect(usageNote(report())).toContain("estimate");
    expect(usageNote(report({ calls_with_usage: 1 }))).toContain("1 of 4 calls reported usage");
    expect(usageNote(report({ calls: 0, calls_with_usage: 0 }))).toContain("No call");
  });
});

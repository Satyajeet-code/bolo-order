import { describe, expect, it } from "vitest";

import type { DashboardTiles } from "../api/ApiClient";
import { autoPostedPercent, formatMs, traceResult, traceTime } from "./dashboardFormat";

function tiles(posted: number, needed: number): DashboardTiles {
  return { posted_today: posted, needed_approval_today: needed, cancelled_today: 0, held_now: 0, value_today: 0 };
}

describe("formatMs", () => {
  it("says milliseconds under a second", () => {
    expect(formatMs(0)).toBe("0 ms");
    expect(formatMs(640)).toBe("640 ms");
    expect(formatMs(999)).toBe("999 ms");
  });

  it("says seconds with one decimal from a second", () => {
    expect(formatMs(1000)).toBe("1.0 s");
    expect(formatMs(1340)).toBe("1.3 s");
    expect(formatMs(12500)).toBe("12.5 s");
  });

  it("says minutes for the owner's wait", () => {
    expect(formatMs(60000)).toBe("1.0 min");
    expect(formatMs(90000)).toBe("1.5 min");
  });

  it("shows a dash when nothing was measured", () => {
    expect(formatMs(null)).toBe("–");
  });
});

describe("autoPostedPercent", () => {
  it("is the share of posted orders that did not need the owner", () => {
    expect(autoPostedPercent(tiles(3, 1))).toBe("67%");
    expect(autoPostedPercent(tiles(4, 1))).toBe("75%");
    expect(autoPostedPercent(tiles(5, 0))).toBe("100%");
    expect(autoPostedPercent(tiles(2, 2))).toBe("0%");
  });

  it("is a dash when nothing was posted, and never negative", () => {
    expect(autoPostedPercent(tiles(0, 0))).toBe("–");
    expect(autoPostedPercent(tiles(1, 3))).toBe("0%");
  });
});

describe("traceTime", () => {
  it("shows hours, minutes and seconds", () => {
    expect(traceTime("2026-12-06T09:15:02")).toBe("09:15:02");
  });

  it("shows a dash for a time it cannot read", () => {
    expect(traceTime("not a time")).toBe("–");
  });
});

describe("traceResult", () => {
  it("says ok for a success and the tool's own code for an error", () => {
    expect(traceResult("success", null)).toBe("ok");
    expect(traceResult("error", "not_read_back")).toBe("not_read_back");
    expect(traceResult("error", null)).toBe("error");
  });
});

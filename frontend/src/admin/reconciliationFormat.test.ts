import { describe, expect, it } from "vitest";

import type { ReconciliationReport } from "../api/ApiClient";
import { checkedAt, duplicateValue, problemLines } from "./reconciliationFormat";

function report(overrides: Partial<ReconciliationReport> = {}): ReconciliationReport {
  return {
    ok: true,
    duplicate_commits: 0,
    duplicate_numbers: [],
    missing_in_tally: [],
    not_in_our_db: [],
    state_mismatches: [],
    stuck_posting: [],
    tally_orders: 3,
    our_orders: 3,
    checked_at: "2026-12-06T12:16:27Z",
    ...overrides,
  };
}

describe("reconciliation display", () => {
  it("says nothing is wrong for a clean check", () => {
    expect(problemLines(report())).toEqual([]);
  });

  it("names every kind of problem with the order numbers", () => {
    const lines = problemLines(
      report({
        ok: false,
        duplicate_commits: 1,
        duplicate_numbers: ["BO-1101"],
        missing_in_tally: ["BO-1102"],
        state_mismatches: [{ number: "BO-1103", ours: "posted", tally: "cancelled" }],
        stuck_posting: ["BO-1104"],
        not_in_our_db: ["BO-1999"],
      }),
    );

    expect(lines).toEqual([
      "Tally holds more than one order under: BO-1101.",
      "Posted here but not in Tally: BO-1102.",
      "BO-1103 is posted here but cancelled in Tally.",
      "In Tally but not marked posted here (post it again to finish): BO-1104.",
      "In Tally but unknown here: BO-1999.",
    ]);
  });

  it("shows a dash before the first check and the real number (even 0) after it", () => {
    expect(duplicateValue(null)).toBe("–");
    expect(duplicateValue(report())).toBe("0");
    expect(duplicateValue(report({ duplicate_commits: 2 }))).toBe("2");
  });

  it("says when the last check was, or that there was none", () => {
    expect(checkedAt(null)).toBe("Not checked yet");
    expect(checkedAt("not a date")).toBe("Not checked yet");
    expect(checkedAt("2026-12-06T12:16:27Z")).toMatch(/^Checked \d\d:\d\d:\d\d$/);
  });
});

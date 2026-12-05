import { describe, expect, it } from "vitest";

import { rupees } from "./ApprovalsSection";

describe("rupees", () => {
  it("writes money with the rupee sign and Indian grouping", () => {
    expect(rupees(5400)).toBe("₹5,400");
    expect(rupees(150000)).toBe("₹1,50,000");
  });

  it("keeps the paise when there are some and never adds any", () => {
    expect(rupees(410.5)).toBe("₹410.5");
    expect(rupees(410)).toBe("₹410");
    expect(rupees(0)).toBe("₹0");
  });
});

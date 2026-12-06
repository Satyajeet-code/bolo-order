import { describe, expect, it } from "vitest";

import { canSendCorrection } from "./HeardLine";

describe("canSendCorrection", () => {
  it("accepts a different, non-empty line", () => {
    expect(canSendCorrection("Parle-G 1 carton", "Marle ji 1 carton")).toBe(true);
  });

  it("refuses an empty line, a line of spaces, and the line that was already heard", () => {
    expect(canSendCorrection("", "Marle ji 1 carton")).toBe(false);
    expect(canSendCorrection("   ", "Marle ji 1 carton")).toBe(false);
    expect(canSendCorrection("Marle ji 1 carton ", "Marle ji 1 carton")).toBe(false);
  });
});

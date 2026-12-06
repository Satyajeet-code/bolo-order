import { describe, expect, it } from "vitest";

import { kindLabel } from "./nicknamesFormat";

describe("nickname display", () => {
  it("names the kind of a nickname", () => {
    expect(kindLabel("shop")).toBe("shop");
    expect(kindLabel("product")).toBe("product");
  });
});

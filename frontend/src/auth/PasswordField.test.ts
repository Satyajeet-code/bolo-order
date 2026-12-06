import { describe, expect, it } from "vitest";

import { passwordToggleLabel } from "./PasswordField";

describe("passwordToggleLabel", () => {
  it("names the action the button will do, not the state it is in", () => {
    expect(passwordToggleLabel(false)).toBe("Show password");
    expect(passwordToggleLabel(true)).toBe("Hide password");
  });
});

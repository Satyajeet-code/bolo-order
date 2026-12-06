import type { AliasKind } from "../api/ApiClient";

/** The word shown next to a nickname. */
export function kindLabel(kind: AliasKind): string {
  return kind === "shop" ? "shop" : "product";
}

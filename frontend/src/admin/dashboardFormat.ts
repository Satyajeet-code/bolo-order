import type { DashboardTiles } from "../api/ApiClient";

/** 640 -> "640 ms", 1340 -> "1.3 s", 90000 -> "1.5 min" (the owner's wait), nothing measured -> "–". */
export function formatMs(ms: number | null): string {
  if (ms === null) {
    return "–";
  }
  if (ms < 1000) {
    return `${ms} ms`;
  }
  return ms < 60000 ? `${(ms / 1000).toFixed(1)} s` : `${(ms / 60000).toFixed(1)} min`;
}

/** The share of today's posted orders that went through without the owner: "100%", "67%", or "–" when none was posted. */
export function autoPostedPercent(tiles: DashboardTiles): string {
  if (tiles.posted_today === 0) {
    return "–";
  }
  const withoutApproval = Math.max(0, tiles.posted_today - tiles.needed_approval_today);
  return `${Math.round((withoutApproval / tiles.posted_today) * 100)}%`;
}

/** The time of a trace row as the owner's clock shows it, to the second: "11:15:02". */
export function traceTime(iso: string): string {
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) {
    return "–";
  }
  return moment.toLocaleTimeString("en-GB", { hour12: false });
}

/** How a trace row's result reads: "ok", or the tool's own short code ("not_read_back"). */
export function traceResult(status: "success" | "error", errorMessage: string | null): string {
  return status === "success" ? "ok" : (errorMessage ?? "error");
}

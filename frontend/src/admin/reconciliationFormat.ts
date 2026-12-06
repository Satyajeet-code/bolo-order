import type { ReconciliationReport } from "../api/ApiClient";

/** The sentences that say what a check found, one per kind of problem. A clean check gives an empty list. */
export function problemLines(report: ReconciliationReport): string[] {
  const lines: string[] = [];
  if (report.duplicate_numbers.length > 0) {
    lines.push(`Tally holds more than one order under: ${report.duplicate_numbers.join(", ")}.`);
  }
  if (report.missing_in_tally.length > 0) {
    lines.push(`Posted here but not in Tally: ${report.missing_in_tally.join(", ")}.`);
  }
  for (const mismatch of report.state_mismatches) {
    lines.push(`${mismatch.number} is ${mismatch.ours} here but ${mismatch.tally} in Tally.`);
  }
  if (report.stuck_posting.length > 0) {
    lines.push(`In Tally but not marked posted here (post it again to finish): ${report.stuck_posting.join(", ")}.`);
  }
  if (report.not_in_our_db.length > 0) {
    lines.push(`In Tally but unknown here: ${report.not_in_our_db.join(", ")}.`);
  }
  return lines;
}

/** "Checked 17:46:27" from the check's time, or "Not checked yet". */
export function checkedAt(iso: string | null): string {
  if (iso === null) {
    return "Not checked yet";
  }
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) {
    return "Not checked yet";
  }
  return `Checked ${moment.toLocaleTimeString("en-GB", { hour12: false })}`;
}

/** The big number: how many extra orders Tally holds, or "–" before the first check. */
export function duplicateValue(report: ReconciliationReport | null): string {
  return report === null ? "–" : String(report.duplicate_commits);
}

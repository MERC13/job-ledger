// The lines every page shows about the data's age (SPEC.md, A34, A59, A80, A81).

import { utcTime } from "./format";
import { isStale, STALE_AFTER_HOURS } from "./schedule";

/**
 * Backups are GitHub Actions artifacts, which this site cannot read: it holds
 * one database address and no GitHub token (A81).
 */
export const BACKUP_LINE =
  "Newest backup: not computed; see the Backup workflow on GitHub's Actions page.";

/** The banner text when the data is stale, or null when it is fresh. */
export function staleBanner(now: Date, lastCompleteFinishedAt: Date | null): string | null {
  if (!isStale(now, lastCompleteFinishedAt)) {
    return null;
  }
  return lastCompleteFinishedAt === null
    ? "Data is stale: no complete run is stored."
    : `Data is stale: no complete run finished in the last ${STALE_AFTER_HOURS} hours; the newest finished ${utcTime(lastCompleteFinishedAt)}.`;
}

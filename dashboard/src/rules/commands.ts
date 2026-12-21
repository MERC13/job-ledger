// The owner's commands for one posting, to copy into Git Bash in the
// repository folder (SPEC.md, A28 and A74). The site itself writes nothing.

import { shellQuote } from "./format";

export const LOAD_ENV = "set -a; . ./.env; set +a";

const TOOL = ".venv/Scripts/python.exe -m job_ledger";

export interface OwnerCommand {
  action: string;
  command: string;
}

/** The commands, with the posting ID single-quoted: an ID may hold any character. */
export function ownerCommands(postingId: string): OwnerCommand[] {
  const id = shellQuote(postingId);
  return [
    { action: "Shortlist", command: `${TOOL} shortlist ${id}` },
    { action: "Mark applied today", command: `${TOOL} applied ${id}` },
    { action: "Mark applied on a day", command: `${TOOL} applied ${id} --on YYYY-MM-DD` },
    { action: "Dismiss", command: `${TOOL} dismiss ${id} --reason 'REASON'` },
    { action: "Take the status away", command: `${TOOL} unmark ${id}` },
    { action: "Show its history", command: `${TOOL} marked ${id}` },
  ];
}

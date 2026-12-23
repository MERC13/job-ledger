import type { Metadata } from "next";
import type { ReactNode } from "react";

import { openSource } from "../data/open";
import { utcTime } from "../rules/format";
import { label } from "../rules/labels";
import { BACKUP_LINE, staleBanner } from "../rules/status";
import Link from "../ui/link";
import "./globals.css";

// Every page is rendered for each request, never at build time (A87).
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "job-ledger",
  robots: { index: false, follow: false },
};

async function statusLine(): Promise<{ banner: string | null; latest: string | null }> {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return { banner: null, latest: null };
  }
  try {
    const freshness = await opened.source.freshness();
    const now = new Date();
    const latest = freshness.latestRun;
    return {
      banner: staleBanner(now, freshness.lastCompleteFinishedAt),
      latest:
        latest === null
          ? "No run is stored."
          : `Latest run: ${latest.runId}, ${label(latest.status)}, started ${utcTime(latest.startedAt)}.`,
    };
  } catch {
    // The page below says what failed; the database's message is never shown.
    return { banner: "The database could not be read.", latest: null };
  }
}

export default async function RootLayout({ children }: { children: ReactNode }) {
  const status = await statusLine();
  return (
    <html lang="en">
      <body>
        <header className="top">
          <span className="brand">job-ledger</span>
          <nav aria-label="Pages">
            <Link href="/">Today</Link>
            <Link href="/listed">Simplify list</Link>
            <Link href="/applications">Applications</Link>
            <Link href="/decisions">Decisions</Link>
            <Link href="/receipts">Receipts</Link>
            <Link href="/companies">Companies</Link>
          </nav>
        </header>
        <div className="status">
          {status.banner !== null ? (
            <p className="banner" role="alert">
              {status.banner}
            </p>
          ) : null}
          <p className="quiet">
            {status.latest !== null ? <>{status.latest} </> : null}
            {BACKUP_LINE}
          </p>
        </div>
        <main>{children}</main>
        <footer>
          <p>
            Times are UTC. This site stores the jobs you track and their stages, and nothing else;
            you send each application yourself. {BACKUP_LINE}
          </p>
        </footer>
      </body>
    </html>
  );
}

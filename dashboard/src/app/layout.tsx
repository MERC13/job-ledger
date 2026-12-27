import type { Metadata } from "next";
import type { ReactNode } from "react";

import { ownerAddress, ownerIsHere } from "../data/access";
import { openSource } from "../data/open";
import { utcTime } from "../rules/format";
import { label } from "../rules/labels";
import { BACKUP_LINE, staleBanner } from "../rules/status";
import Link from "../ui/link";
import { ExternalLink } from "../ui/parts";
import { SavedNotice } from "../ui/saved-notice";
import { SiteNav } from "../ui/site-nav";
// The font is served from this site; nothing is fetched from another host.
import "@fontsource-variable/atkinson-hyperlegible-next";
import "../styles/tokens.css";
import "../styles/base.css";
import "../styles/layout.css";
import "../styles/controls.css";
import "../styles/ledger.css";
import "../styles/records.css";

// Every page is rendered for each request, never at build time (A87).
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: { default: "job-ledger", template: "%s, job-ledger" },
  robots: { index: false, follow: false },
};

const CODE = "https://github.com/MERC13/job-ledger";

/** Says that a visitor sees invented data, and where the owner goes for the real one (A144, A147). */
function VisitorLine() {
  const address = ownerAddress();
  return (
    <p className="visitor">
      <strong>This is a demo: every company, job, score and application here is made up.</strong>{" "}
      The real tool reads about 21,000 job postings a day for its owner&apos;s own search.{" "}
      <ExternalLink href={CODE}>See the code</ExternalLink>
      {address !== null ? (
        <>
          {" "}
          or <a href={address}>sign in to edit</a> (owner only)
        </>
      ) : null}
      .
    </p>
  );
}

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
  const [status, owner] = await Promise.all([statusLine(), ownerIsHere()]);
  return (
    <html lang="en">
      <body>
        <header className="site-header">
          <Link href="/" className="brand">
            job-ledger
          </Link>
          <SiteNav />
        </header>
        {owner ? null : <VisitorLine />}
        {status.banner !== null ? (
          <p className="banner" role="alert">
            {status.banner}
          </p>
        ) : null}
        <SavedNotice>
          <main>{children}</main>
        </SavedNotice>
        <footer className="site-footer">
          <p>
            {status.latest !== null ? <>{status.latest} </> : null}
            {BACKUP_LINE} Times are UTC. This site stores the jobs you track and their stages, and
            nothing else; you send each application yourself.
          </p>
        </footer>
      </body>
    </html>
  );
}

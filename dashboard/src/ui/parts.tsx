// Small server components shared by the pages. Text from the database is
// rendered as text, never as HTML, and links go only to http(s) addresses.

import Link from "next/link";
import type { ReactNode } from "react";

import type { ListedPosting, OwnerStatus, Run } from "../data/types";
import { postingPath, safeHref, utcTime } from "../rules/format";
import { causeLabel, label } from "../rules/labels";

/** The message a page shows instead of data when the address is not usable. */
export function NotReady({ state, reason }: { state: "unset" | "invalid"; reason?: string }) {
  return (
    <section className="notice">
      {state === "unset" ? (
        <p>
          The database address is not set, so there is nothing to show. It is a Vercel
          environment variable of type Secret, added only after the sign-in check (NEXT_STEPS.md,
          item 6).
        </p>
      ) : (
        <p>The database address cannot be used: {reason}.</p>
      )}
    </section>
  );
}

const TRIGGERS: Record<string, string> = {
  schedule: "scheduled",
  workflow_dispatch: "started by hand",
  manual: "run by hand",
};

export function RunLine({ run }: { run: Run }) {
  return (
    <>
      <Link href={`/receipts?run=${run.runId}`}>run {run.runId}</Link>, {label(run.status)},{" "}
      {TRIGGERS[run.triggeredBy] ?? run.triggeredBy}, started {utcTime(run.startedAt)}
      {run.finishedAt !== null ? <>, finished {utcTime(run.finishedAt)}</> : null}
    </>
  );
}

export function Tag({ children, kind = "plain" }: { children: ReactNode; kind?: string }) {
  return <span className={`tag tag-${kind}`}>{children}</span>;
}

export function OwnerBadge({ status }: { status: OwnerStatus | null }) {
  if (status === null || status === "cleared") {
    return null;
  }
  return <Tag kind={status}>{label(status)}</Tag>;
}

export function ExternalLink({ href, children }: { href: string | null; children: ReactNode }) {
  const safe = safeHref(href);
  if (safe === null) {
    return null;
  }
  return (
    <a href={safe} rel="noreferrer noopener" target="_blank">
      {children}
    </a>
  );
}

/** The tags of a listed posting (A12, A15, A36). */
export function ListedTags({ posting }: { posting: ListedPosting }) {
  return (
    <>
      {posting.preferredLocation ? <Tag kind="good">preferred location</Tag> : null}
      {posting.termNotStated ? <Tag kind="warn">term not stated</Tag> : null}
      {posting.notPubliclyListed ? <Tag kind="warn">not publicly listed</Tag> : null}
      <OwnerBadge status={posting.ownerStatus} />
    </>
  );
}

export function PostingTable({
  postings,
  showCause = false,
}: {
  postings: ListedPosting[];
  showCause?: boolean;
}) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>Company</th>
            <th>Title</th>
            <th>Location</th>
            <th>Tags</th>
            <th>{showCause ? "Why not judged" : "Reason"}</th>
            <th>First seen</th>
            <th>Links</th>
          </tr>
        </thead>
        <tbody>
          {postings.map((posting) => (
            <tr key={posting.postingId}>
              <td>{posting.company}</td>
              <td>
                <Link href={postingPath(posting.postingId)}>{posting.title}</Link>
              </td>
              <td>{posting.location ?? ""}</td>
              <td>
                <ListedTags posting={posting} />
              </td>
              <td>{showCause ? causeLabel(posting.notDecidedCause) : (posting.reason ?? "")}</td>
              <td className="nowrap">{utcTime(posting.firstSeenAt)}</td>
              <td className="nowrap">
                <ExternalLink href={posting.url}>posting</ExternalLink>{" "}
                <ExternalLink href={posting.applyUrl}>apply</ExternalLink>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Pager({
  page,
  pages,
  hrefFor,
}: {
  page: number;
  pages: number;
  hrefFor: (page: number) => string;
}) {
  if (pages <= 1) {
    return null;
  }
  return (
    <nav className="pager" aria-label="Pages">
      {page > 1 ? <Link href={hrefFor(page - 1)}>Previous</Link> : <span>Previous</span>}
      <span>
        Page {page} of {pages}
      </span>
      {page < pages ? <Link href={hrefFor(page + 1)}>Next</Link> : <span>Next</span>}
    </nav>
  );
}

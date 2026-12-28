// Small server components shared by the pages. Text from the database is
// rendered as text, never as HTML, and links go only to http(s) addresses.

import type { ReactNode } from "react";

import type { Run } from "../data/runs";
import type { OpenMatch } from "../data/today";
import { safeHref, utcTime } from "../rules/format";
import { label } from "../rules/labels";
import { dollars } from "../rules/pay";
import Link from "./link";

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

export function Tag({
  children,
  kind = "plain",
  title,
}: {
  children: ReactNode;
  kind?: string;
  /** What the tag means, for a pointer that rests on it. */
  title?: string;
}) {
  return (
    <span className={`tag tag-${kind}`} title={title}>
      {children}
    </span>
  );
}

export function ExternalLink({
  href,
  className,
  label,
  children,
}: {
  href: string | null;
  className?: string;
  /** What a screen reader says, when the text alone does not name the job. */
  label?: string;
  children: ReactNode;
}) {
  const safe = safeHref(href);
  if (safe === null) {
    return null;
  }
  return (
    <a
      href={safe}
      className={className}
      aria-label={label}
      rel="noreferrer noopener"
      target="_blank"
    >
      {children}
    </a>
  );
}

/** What to know about a posting before opening it (A12, A15, A36, A148). */
export function JobTags({
  job,
}: {
  job: Pick<OpenMatch, "preferredLocation" | "termNotStated" | "notPubliclyListed" | "topPay">;
}) {
  return (
    <>
      {job.preferredLocation ? <Tag kind="good">preferred place</Tag> : null}
      {job.topPay !== null ? (
        <Tag title="The most the posting says it pays, with a salary counted at 40 hours a week">
          up to {dollars(job.topPay)} an hour
        </Tag>
      ) : null}
      {job.termNotStated ? <Tag kind="warn">season not stated</Tag> : null}
      {job.notPubliclyListed ? <Tag kind="warn">not publicly listed</Tag> : null}
    </>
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
    <nav className="pager" aria-label="Pages of results">
      {page > 1 ? <Link href={hrefFor(page - 1)}>Previous</Link> : <span>Previous</span>}
      <span>
        Page {page} of {pages}
      </span>
      {page < pages ? <Link href={hrefFor(page + 1)}>Next</Link> : <span>Next</span>}
    </nav>
  );
}

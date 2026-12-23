// One job as an entry of the ledger, the same on every page: the margin with
// its date or score, the job, what more there is to say, and its controls.

import type { ReactNode } from "react";

import type { TrackedPosting } from "../data/applications";
import { safeHref, shortDay } from "../rules/format";
import { stageLabel } from "../rules/stages";
import Link from "./link";
import { ExternalLink } from "./parts";

export function JobEntry({
  margin,
  title,
  href,
  company,
  place,
  allPlaces,
  tags,
  notes,
  apply,
  children,
  controls,
}: {
  margin: ReactNode;
  title: string;
  /** The job's page on this site; null when it has none, and its title opens the job itself. */
  href: string | null;
  company: string;
  place: string | null;
  /** Every place, when "place" leaves some out. */
  allPlaces?: string;
  /** Short facts beside the company. */
  tags?: ReactNode;
  /** Lines below the company. */
  notes?: ReactNode;
  apply: { href: string | null; text: string; main: boolean };
  children?: ReactNode;
  controls?: ReactNode;
}) {
  return (
    <>
      <div className="entry-margin">{margin}</div>
      <div className="entry-job">
        <h3 className="entry-title">
          {href !== null ? (
            <Link href={href}>{title}</Link>
          ) : safeHref(apply.href) !== null ? (
            <ExternalLink href={apply.href}>{title}</ExternalLink>
          ) : (
            title
          )}
        </h3>
        <p className="facts">
          <span>
            {company}
            {place !== null && place !== "" ? (
              <span className="quiet" title={allPlaces}>
                , {place}
              </span>
            ) : null}
          </span>
          {tags}
        </p>
        {notes}
      </div>
      {children !== undefined ? <div className="entry-more">{children}</div> : null}
      <div className="entry-controls">
        <ExternalLink
          href={apply.href}
          className={apply.main ? "button main" : "button"}
          label={`${apply.text}: ${title}, ${company} (opens a new tab)`}
        >
          {apply.text}
        </ExternalLink>
        {controls}
      </div>
    </>
  );
}

/** The day in the margin, with what happened then below it. */
export function MarginDay({ day, what }: { day: ReactNode; what: string }) {
  return (
    <>
      <span className="day-of">{day}</span> <span className="what">{what}</span>
    </>
  );
}

/** The owner's other applications to the same company, so none is sent twice by mistake. */
export function AppliedHere({ applications, now }: { applications: TrackedPosting[]; now: Date }) {
  const [latest, ...others] = applications;
  if (latest === undefined) {
    return null;
  }
  const details = [
    latest.appliedOn === null ? null : shortDay(latest.appliedOn, now),
    latest.stage === "applied" ? null : stageLabel(latest.stage),
  ].filter((part) => part !== null);
  return (
    <p>
      <strong>You applied here:</strong> {latest.title}
      {details.length > 0 ? ` (${details.join(", ")})` : ""}
      {others.length > 0 ? (
        <>
          {" "}
          and <Link href="/applications">{others.length} more</Link>
        </>
      ) : null}
    </p>
  );
}

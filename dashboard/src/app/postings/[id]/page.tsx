import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { cache } from "react";

import { ownerIsHere } from "../../../data/access";
import { openSource } from "../../../data/open";
import { count, postingIdFrom, short, usd, utcDate, utcTime } from "../../../rules/format";
import { label } from "../../../rules/labels";
import { stageLabel, TO_APPLY } from "../../../rules/stages";
import { ApplyDay } from "../../../ui/apply-day";
import { Scores } from "../../../ui/job-list";
import Link from "../../../ui/link";
import { NoteOf } from "../../../ui/note";
import { ExternalLink, NotReady, Tag } from "../../../ui/parts";
import { StageOf } from "../../../ui/stage";

export const dynamic = "force-dynamic";

function locationsText(value: unknown): string {
  if (Array.isArray(value)) {
    return value.filter((item) => typeof item === "string").join("; ");
  }
  return "";
}

interface Props {
  params: Promise<{ id: string }>;
}

/** One read for the page and for its title. */
const load = cache(async (written: string) => {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return opened;
  }
  const id = postingIdFrom(written);
  return { state: opened.state, data: id === null ? null : await opened.source.posting(id) };
});

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  // A read that fails is the page's to report; the tab only needs a name.
  const loaded = await load((await params).id).catch(() => null);
  return { title: (loaded?.state === "ready" ? loaded.data?.posting.title : null) ?? "Job" };
}

export default async function PostingPage({ params }: Props) {
  const loaded = await load((await params).id);
  if (loaded.state !== "ready") {
    return <NotReady {...loaded} />;
  }
  const { data } = loaded;
  if (data === null) {
    notFound();
  }
  const { posting, decisions, events, ownerStatuses, appliedOn, rating } = data;
  const current = decisions[0] ?? null;
  const owner = await ownerIsHere();

  const fields: [string, string][] = [
    ["Posting ID", posting.postingId],
    [
      "Board",
      `${posting.ats} ${posting.token}` +
        (posting.boardRevealed ? " (found through the public list)" : "") +
        (posting.boardListed ? "" : " (no longer read)"),
    ],
    ["External ID", posting.externalId],
    ["Group", posting.groupKey ?? ""],
    ["Location", posting.location ?? ""],
    ["Locations", locationsText(posting.locations)],
    ["Country", posting.country ?? ""],
    ["Workplace", posting.workplaceType ?? ""],
    ["Employment type", posting.employmentType ?? ""],
    ["Department", posting.department ?? ""],
    ["Team", posting.team ?? ""],
    ["Compensation", posting.compensation ?? ""],
    ["Status", posting.status],
    ["First seen", `${utcTime(posting.firstSeenAt)} (run ${posting.firstSeenRunId})`],
    ["Last seen", `${utcTime(posting.lastSeenAt)} (run ${posting.lastSeenRunId})`],
    ["Closed", posting.closedAt === null ? "" : utcTime(posting.closedAt)],
    ["Vendor's date", posting.vendorDate === null ? "" : utcTime(posting.vendorDate)],
    ["Content fingerprint", short(posting.contentHash, 20)],
  ];

  const stage = ownerStatuses[0]?.status ?? "cleared";
  const tracked = {
    postingId: posting.postingId,
    title: posting.title,
    company: posting.company,
    stage,
    appliedOn,
  };
  return (
    <>
      <h1>{posting.title}</h1>
      <p>
        {posting.company}
        {posting.location !== null ? <span className="quiet">, {posting.location}</span> : null}
      </p>
      <p>
        {posting.status !== "open" ? <Tag kind="bad">{label(posting.status)}</Tag> : null}
        {current !== null ? (
          <Tag kind={current.outcome}>{label(current.outcome)}</Tag>
        ) : (
          <Tag>no decision yet</Tag>
        )}
        {!posting.isListed ? <Tag kind="warn">not publicly listed</Tag> : null}
        {current?.outcome === "match" && current.tags.includes("term_not_stated") ? (
          <Tag kind="warn">season not stated</Tag>
        ) : null}
        {current?.tags.includes("preferred_location") ? <Tag kind="good">preferred place</Tag> : null}
      </p>
      <div className="job-controls">
        <ExternalLink
          href={posting.applyUrl ?? posting.url}
          className={TO_APPLY.includes(stage) ? "button main" : "button"}
        >
          Apply
        </ExternalLink>
        {posting.applyUrl !== null && posting.applyUrl !== posting.url ? (
          <ExternalLink href={posting.url} className="button">
            Open the posting
          </ExternalLink>
        ) : null}
        <StageOf owner={owner} job={tracked} />
      </div>
      <NoteOf owner={owner} job={{ ...tracked, note: data.note }} />
      {owner && stage === "applied" ? (
        <p>
          Applied: <ApplyDay job={tracked} now={new Date()} />
        </p>
      ) : null}

      {rating !== null ? (
        <section>
          <h2>Claude&apos;s estimate</h2>
          <Scores rating={rating} owner={owner} />
          <p className="quiet">
            Rated {utcTime(rating.ratedAt)}
            {rating.isCurrent ? "" : ", before the posting last changed"}. An estimate from the
            posting and your profile, never a probability.
          </p>
        </section>
      ) : null}

      <section>
        <h2>Description</h2>
        {posting.textClearedAt !== null ? (
          <p>Text removed on {utcDate(posting.textClearedAt)}, as for every old posting.</p>
        ) : posting.descriptionText === "" ? (
          <p>No description was given.</p>
        ) : (
          <div className="text">{posting.descriptionText}</div>
        )}
      </section>

      <section>
        <h2>Stage history</h2>
        {ownerStatuses.length > 0 ? (
          <ul>
            {ownerStatuses.map((status) => (
              <li key={status.ownerStatusId}>
                {utcTime(status.recordedAt)}: {stageLabel(status.status)}
                {status.appliedOn !== null ? ` on ${status.appliedOn}` : ""}
                {owner && status.reason !== null ? `: ${status.reason}` : ""}
              </li>
            ))}
          </ul>
        ) : (
          <p>No stage yet.</p>
        )}
      </section>

      <details>
        <summary>How this job was found and judged</summary>
        <section>
          <h2>Fields</h2>
          <table className="figures fields">
            <tbody>
              {fields
                .filter(([, value]) => value !== "")
                .map(([name, value]) => (
                  <tr key={name}>
                    <th scope="row">{name}</th>
                    <td>{value}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </section>

        <section>
          <h2>Decisions ({count(decisions.length)})</h2>
          {decisions.length > 0 ? (
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Decided</th><th>Outcome</th><th>By</th><th>Reason</th><th>Tags</th>
                    <th>Matcher</th><th>Model call</th><th>Run</th>
                  </tr>
                </thead>
                <tbody>
                  {decisions.map((decision, index) => (
                    <tr key={decision.decisionId} className={index === 0 ? "" : "earlier"}>
                      <td className="nowrap">{utcTime(decision.decidedAt)}</td>
                      <td>
                        {label(decision.outcome)}
                        {index === 0 ? <Tag kind="current">current</Tag> : null}
                      </td>
                      <td>
                        {decision.decidedBy === "rule"
                          ? `rule: ${label(decision.ruleName)}`
                          : label(decision.decidedBy)}
                      </td>
                      <td>
                        {decision.outcome === "not_decided"
                          ? label(decision.notDecidedCause)
                          : `${label(decision.reasonCategory)}: ${decision.reason ?? ""}`}
                      </td>
                      <td>
                        {decision.tags.map((tag) => (
                          <Tag key={tag}>{label(tag)}</Tag>
                        ))}
                      </td>
                      <td>
                        <code>{short(decision.matcherVersion)}</code>
                      </td>
                      <td>
                        {decision.call === null
                          ? "none"
                          : `${decision.call.model}; input ${count(decision.call.inputTokens)}, output ${count(
                              decision.call.outputTokens,
                            )}, cache writes ${count(decision.call.cacheWriteTokens)}, cache reads ${count(
                              decision.call.cacheReadTokens,
                            )}; ${
                              decision.call.costUsd === null
                                ? `open, reserve ${usd(decision.call.reservedUsd)}`
                                : usd(decision.call.costUsd)
                            }; ${
                              decision.call.errorKind !== null
                                ? label(decision.call.errorKind)
                                : `stopped: ${decision.call.stopReason ?? "unknown"}`
                            }`}
                      </td>
                      <td>
                        <Link href={`/receipts?run=${decision.runId}`}>{decision.runId}</Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p>No decision yet.</p>
          )}
        </section>

        <section>
          <h2>Events ({count(events.length)})</h2>
          <ul>
            {events.map((event) => (
              <li key={event.eventId}>
                {utcTime(event.occurredAt)}: {label(event.eventType)}
                {event.backlog ? " (backlog)" : ""}, run{" "}
                <Link href={`/receipts?run=${event.runId}`}>{event.runId}</Link>
              </li>
            ))}
          </ul>
        </section>
      </details>
    </>
  );
}

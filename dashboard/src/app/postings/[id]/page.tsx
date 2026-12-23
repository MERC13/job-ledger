import { notFound } from "next/navigation";

import { openSource } from "../../../data/open";
import { count, postingIdFrom, short, usd, utcDate, utcTime } from "../../../rules/format";
import { label } from "../../../rules/labels";
import { stageLabel } from "../../../rules/stages";
import Link from "../../../ui/link";
import { Score } from "../../../ui/matches";
import { ExternalLink, NotReady, Tag } from "../../../ui/parts";
import { StageSelect } from "../../../ui/stage-select";

export const dynamic = "force-dynamic";

function locationsText(value: unknown): string {
  if (Array.isArray(value)) {
    return value.filter((item) => typeof item === "string").join("; ");
  }
  return "";
}

export default async function PostingPage({ params }: { params: Promise<{ id: string }> }) {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const id = postingIdFrom((await params).id);
  const data = id === null ? null : await opened.source.posting(id);
  if (data === null) {
    notFound();
  }
  const { posting, decisions, events, ownerStatuses, appliedOn, rating } = data;
  const current = decisions[0] ?? null;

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

  return (
    <>
      <h1>{posting.title}</h1>
      <p>
        {posting.company}
        {current !== null ? <Tag kind={current.outcome}>{label(current.outcome)}</Tag> : <Tag>no decision yet</Tag>}
        {!posting.isListed ? <Tag kind="warn">not publicly listed</Tag> : null}
        {current?.outcome === "match" && current.tags.includes("term_not_stated") ? (
          <Tag kind="warn">term not stated</Tag>
        ) : null}
        {current?.tags.includes("preferred_location") ? <Tag kind="good">preferred location</Tag> : null}
      </p>
      <p>
        <ExternalLink href={posting.url}>Open the posting</ExternalLink>{" "}
        <ExternalLink href={posting.applyUrl}>Apply page</ExternalLink>
      </p>

      <section>
        <h2>Stage</h2>
        <StageSelect
          postingId={posting.postingId}
          stage={ownerStatuses[0]?.status ?? "cleared"}
          appliedOn={appliedOn}
          title={posting.title}
        />
      </section>

      {rating !== null ? (
        <section>
          <h2>Claude&apos;s estimate</h2>
          <p>
            Experience: <Score score={rating.experience} reason={rating.experienceReason} />
          </p>
          <p>
            Your chance: <Score score={rating.chance} reason={rating.chanceReason} />
          </p>
          <p className="quiet">
            Rated {utcTime(rating.ratedAt)}
            {rating.isCurrent ? "" : ", before the posting last changed"}. An estimate from the
            posting and your profile, never a probability.
          </p>
        </section>
      ) : null}

      <section>
        <h2>Fields</h2>
        <table className="figures">
          <tbody>
            {fields
              .filter(([, value]) => value !== "")
              .map(([name, value]) => (
                <tr key={name}>
                  <th>{name}</th>
                  <td>{value}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </section>

      <section>
        <h2>Description</h2>
        {posting.textClearedAt !== null ? (
          <p>Text removed on {utcDate(posting.textClearedAt)} (A32).</p>
        ) : posting.descriptionText === "" ? (
          <p>No description was given.</p>
        ) : (
          <div className="text">{posting.descriptionText}</div>
        )}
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

      <section>
        <h2>Stage history ({count(ownerStatuses.length)})</h2>
        {ownerStatuses.length > 0 ? (
          <ul>
            {ownerStatuses.map((status) => (
              <li key={status.ownerStatusId}>
                {utcTime(status.recordedAt)}: {stageLabel(status.status)}
                {status.appliedOn !== null ? ` on ${status.appliedOn}` : ""}
                {status.reason !== null ? `: ${status.reason}` : ""}
              </li>
            ))}
          </ul>
        ) : (
          <p>None.</p>
        )}
      </section>
    </>
  );
}

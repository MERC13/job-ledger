// What a job's row shows, as the server renders it (SPEC.md, A138).
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { TrackedPosting } from "../../src/data/applications";
import { AppliedHere, JobEntry } from "../../src/ui/job-entry";

const NOW = new Date("2027-01-15T20:00:00Z");

function entry(href: string | null, address: string | null): string {
  return renderToStaticMarkup(
    <JobEntry
      margin="today"
      title="Robotics <Intern>"
      href={href}
      company="Example Alpha"
      place="Example City"
      apply={{ href: address, text: "Apply", main: true }}
    />,
  );
}

function application(title: string, more: Partial<TrackedPosting> = {}): TrackedPosting {
  return {
    postingId: `outside:${title}`,
    outside: true,
    company: "Example Alpha",
    title,
    location: null,
    url: null,
    applyUrl: null,
    isOpen: true,
    stage: "applied",
    appliedOn: "2027-01-05",
    note: null,
    updatedAt: NOW,
    ...more,
  };
}

describe("a job's row", () => {
  it("opens the job's page here from its title, and the employer's from the button", () => {
    const html = entry("/postings/x", "https://jobs.example.com/1");
    expect(html).toContain('<a href="/postings/x">Robotics &lt;Intern&gt;</a>');
    expect(html).toContain('href="https://jobs.example.com/1"');
    expect(html).toContain('aria-label="Apply: Robotics &lt;Intern&gt;, Example Alpha (opens a new tab)"');
  });

  it("opens the employer's page from the title of a job without one here", () => {
    expect(entry(null, "https://jobs.example.com/1").match(/href="https:\/\/jobs.example.com\/1"/g)).toHaveLength(2);
  });

  it.each([null, "javascript:alert(1)"])("keeps the title, without a link, when the address is %j", (address) => {
    const html = entry(null, address);
    expect(html).toContain("Robotics &lt;Intern&gt;");
    expect(html).not.toContain("<a");
  });
});

describe("the reminder of an application to the same company", () => {
  const text = (applications: TrackedPosting[]) =>
    renderToStaticMarkup(<AppliedHere applications={applications} now={NOW} />).replace(/<[^>]*>/g, "");

  it("names the latest, with its day and what became of it, and counts the rest", () => {
    expect(text([])).toBe("");
    expect(text([application("Vision Intern")])).toBe("You applied here: Vision Intern (Jan 5)");
    expect(
      text([application("Vision Intern", { stage: "rejected", appliedOn: null }), application("Other")]),
    ).toBe("You applied here: Vision Intern (Rejected) and 1 more");
  });
});

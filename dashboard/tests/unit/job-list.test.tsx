// The rows of Apply next, as the server renders them (SPEC.md, A140 and A141).
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { oneList } from "../../src/rules/one-list";
import { JobList, ListedEntry } from "../../src/ui/job-list";
import { listedJob, openMatch } from "./jobs";

const NOW = new Date("2027-01-15T20:00:00Z");
const ROUGH = { fits: true, experience: 4, chance: 2, reason: "A robotics team." };

const words = (html: string) => html.replace(/<select[\s\S]*?<\/select>/g, "").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");

function list(...args: Parameters<typeof oneList>): string {
  return renderToStaticMarkup(<JobList owner jobs={oneList(...args).jobs} applied={[]} notes={new Map()} now={NOW} />);
}

describe("a listed job on Apply next", () => {
  it("has its two scores with one reason, and says that they are rough", () => {
    const html = list([], [listedJob({ rough: ROUGH })], []);
    expect(words(html)).toContain("Experience 4 of 5 Your chance 2 of 5 Why A robotics team.");
    expect(html).toMatch(/<span class="tag tag-plain" title="[^"]*nobody has read the posting">Rough score<\/span>/);
    // 32 + 16 + 9 for five days, less the 8 of a rough score.
    expect(html).toContain('title="experience 32 + chance 16 + recent 9 + preferred place 0 - rough score 8">49<');
  });

  it("says when it has none yet", () => {
    const html = list([], [listedJob()], []);
    expect(words(html)).toContain("Not scored yet");
    expect(html).not.toContain("Rough score<");
  });

  it("opens the employer's page, or its own page here once it is held as a posting", () => {
    const outside = list([], [listedJob()], []);
    expect(outside.match(/href="https:\/\/jobs\.example\.com\/2"/g)).toHaveLength(2);
    const held = list([], [listedJob({ postingId: "greenhouse:examplesigma:7", held: true })], []);
    expect(held).toContain('<a href="/postings/greenhouse%3Aexamplesigma%3A7">Vision Intern</a>');
  });

  it("names its places briefly, and says how often the list has the role", () => {
    const places = ["Example City", "Farville", "Harbor City", "Hill Town"];
    const twin = listedJob({ postingId: "listed:2", locations: places, preferredLocation: true });
    const html = list([], [listedJob(), twin], []);
    expect(words(html)).toContain("Example City; Farville; Harbor City; and 1 more");
    expect(words(html)).toContain("The list has this role 2 times");
    expect(html).toContain('<a href="/listed?section=all&amp;q=Vision+Intern">2 times</a>');
    expect(words(list([], [listedJob()], []))).not.toContain("The list has this role");
  });

  it("has the same controls as a match, which keeps its own two reasons", () => {
    const rating = {
      experience: 4,
      experienceReason: "Real robots.",
      chance: 3,
      chanceReason: "Close to the resume.",
      ratedAt: NOW,
      isCurrent: true,
    };
    const html = list([openMatch({ rating })], [listedJob({ rough: ROUGH })], []);
    expect(words(html)).toContain("Experience 4 of 5 Real robots. Your chance 3 of 5 Close to the resume.");
    expect(html.match(/>Rough score</g)).toHaveLength(1);
    for (const control of ["Apply: ", "Mark applied: ", "Not interested: ", "Stage of "]) {
      expect(html).toContain(`aria-label="${control}Robotics Intern, Example Alpha`);
      expect(html).toContain(`aria-label="${control}Vision Intern, Example Sigma`);
    }
  });
});

describe("what a visitor sees (A144)", () => {
  const rating = {
    experience: 4,
    experienceReason: "Real robots.",
    chance: 3,
    chanceReason: "The resume shows no Swift.",
    ratedAt: NOW,
    isCurrent: true,
  };
  const jobs = oneList(
    [openMatch({ rating, stage: "interested" })],
    [listedJob({ rough: { ...ROUGH, reason: "The resume shows no robots." } })],
    [],
  ).jobs;
  const notes = new Map(jobs.map((job) => [job.postingId, "My applications: https://portal.example.com/me"]));
  const shown = (owner: boolean) =>
    renderToStaticMarkup(<JobList owner={owner} jobs={jobs} applied={[]} notes={notes} now={NOW} />);
  const html = shown(false);

  it("is the jobs with their scores, and the stage as words", () => {
    expect(words(html)).toContain("Experience 4 of 5 Real robots. Your chance 3 of 5");
    expect(words(html)).toContain("Experience 4 of 5 Your chance 2 of 5");
    expect(html).toContain(">Interested</span>");
    expect(html).toContain('aria-label="Apply: Robotics Intern, Example Alpha');
  });

  it("has no control, and no reason for a chance", () => {
    expect(html).not.toMatch(/<(button|select|input|form)\b/);
    expect(html).not.toContain("The resume shows");
  });

  it("has no note, nor a word that there is one", () => {
    expect(html).not.toMatch(/portal\.example\.com|My applications|note/i);
    // The owner sees it on both jobs, as a link with its name.
    const link = /<a href="https:\/\/portal\.example\.com\/me"[^>]*>My applications<\/a>/g;
    expect(shown(true).match(link)).toHaveLength(2);
  });
});

describe("a listed job on the list's own page", () => {
  it("says when the title is not one of the owner's kinds of role, and why, without the scores", () => {
    const rough = { fits: false, experience: 1, chance: 1, reason: "The title names a sales role." };
    const html = renderToStaticMarkup(<ListedEntry owner job={listedJob({ rough })} margin="today" notes={null} note={null} />);
    expect(words(html)).toContain("Not one of your kinds of role: The title names a sales role.");
    expect(html).not.toContain("of 5");
    expect(html).not.toContain("Rough score<");
  });
});

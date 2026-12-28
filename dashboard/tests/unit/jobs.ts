// Invented jobs for the tests of the rules about them.

import type { ListedJob } from "../../src/data/public-list";
import type { OpenMatch } from "../../src/data/today";
import type { OutsideJob } from "../../src/rules/outside";
import type { Candidate } from "../../src/rules/same-job";

export function job(changes: Partial<OutsideJob> = {}): OutsideJob {
  return {
    key: "https://jobs.example.com/1",
    company: "Example Alpha",
    title: "Robotics Intern",
    location: "Example City",
    url: "https://jobs.example.com/1",
    stage: "applied",
    appliedOn: "2027-01-10",
    ...changes,
  };
}

export function candidate(changes: Partial<Candidate> = {}): Candidate {
  return {
    postingId: "greenhouse:examplealpha:1",
    company: "Example Alpha",
    title: "Robotics Intern",
    stage: "cleared",
    ...changes,
  };
}

export function openMatch(changes: Partial<OpenMatch> = {}): OpenMatch {
  return {
    postingId: "greenhouse:examplealpha:1",
    company: "Example Alpha",
    title: "Robotics Intern",
    location: "Example City",
    url: "https://jobs.example.com/1",
    applyUrl: null,
    preferredLocation: false,
    termNotStated: false,
    notPubliclyListed: false,
    reason: null,
    postedAt: new Date("2027-01-10T00:00:00Z"),
    firstSeenAt: new Date("2027-01-10T00:00:00Z"),
    decidedAt: new Date("2027-01-10T00:00:00Z"),
    stage: "cleared",
    rating: null,
    topPay: null,
    ...changes,
  };
}

export function listedJob(changes: Partial<ListedJob> = {}): ListedJob {
  return {
    postingId: "listed:1",
    held: false,
    company: "Example Sigma",
    title: "Vision Intern",
    locations: ["Example City"],
    url: "https://jobs.example.com/2?utm_source=list",
    kind: "software",
    preferredLocation: false,
    postedAt: new Date("2027-01-10T00:00:00Z"),
    stage: "cleared",
    rough: null,
    ...changes,
  };
}

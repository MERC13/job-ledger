// Invented jobs for the tests of the rules about them.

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

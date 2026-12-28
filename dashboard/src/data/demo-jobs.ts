// The demo's invented companies and jobs (SPEC.md, A147). Nothing here is
// real: no company, no posting, no application and no score. Never copy
// anything from the database or the owner's lists into this file.
import "server-only";

import type { Kind } from "../rules/public-list";
import type { Stage } from "../rules/stages";
import type { RoughScore } from "./public-list";

export type DemoBoard = "greenhouse" | "ashby" | "lever";

export interface DemoCompany {
  name: string;
  /** Null when its job board is on a system the tool cannot read. */
  ats: DemoBoard | null;
}

/** The company whose board fails on some days, so that the receipts have a gap to show. */
export const SHAKY = "Vellumtree Press";

export const COMPANIES: readonly DemoCompany[] = [
  { name: "Ambergrove Climate", ats: "ashby" },
  { name: "Brackenport Systems", ats: "greenhouse" },
  { name: "Caldervane Energy", ats: "greenhouse" },
  { name: "Copperfen Devices", ats: "lever" },
  { name: "Dunmarrow Analytics", ats: "ashby" },
  { name: "Elmsworth Audio", ats: "lever" },
  { name: "Fernwick Health", ats: "greenhouse" },
  { name: "Gullhaven Logistics", ats: "greenhouse" },
  { name: "Halewick Payments", ats: "greenhouse" },
  { name: "Ivorybrook Software", ats: "ashby" },
  { name: "Juniperholt Learning", ats: "ashby" },
  { name: "Kestrelby Semiconductors", ats: null },
  { name: "Mossgate Games", ats: "lever" },
  { name: "Novalith Bio", ats: "greenhouse" },
  { name: "Oakhollow Labs", ats: "ashby" },
  { name: "Pemberwick Cloud", ats: "greenhouse" },
  { name: "Quillmere AI", ats: "ashby" },
  { name: "Ravensbeck Aero", ats: null },
  { name: "Sablecrest Trading", ats: "greenhouse" },
  { name: "Starlingquay Data", ats: "ashby" },
  { name: "Tessaline Robotics", ats: "greenhouse" },
  { name: "Thistledown Maps", ats: "lever" },
  { name: SHAKY, ats: "greenhouse" },
  { name: "Wrenlock Security", ats: "ashby" },
];

/** The invented student's preferred places. */
export const PREFERRED = ["Seattle, WA", "Chicago, IL"];

/** The invented student's lowest pay, in dollars an hour. */
export const LOWEST_PAY = 25;

/** A posting that Claude judged: a match with its scores, or a no-match with its reason. */
export interface DemoJudged {
  company: string;
  title: string;
  location: string;
  /** Days between the posting and the newest run. */
  age: number;
  reason: string;
  /** Null for a no-match. */
  scores: { experience: number; chance: number; why: string } | null;
  category: string;
  /** The stages it went through, the oldest first, with the days before the newest run. */
  stages?: readonly { stage: Stage; age: number }[];
  /** Days before the newest run when its board closed it. */
  closed?: number;
  seasonNotStated?: boolean;
  /** Dollars an hour, where the posting states its pay. */
  pay?: number;
}

function match(
  company: string,
  title: string,
  location: string,
  age: number,
  [experience, chance]: [number, number],
  why: string,
  more: Pick<DemoJudged, "stages" | "closed" | "seasonNotStated" | "pay"> = {},
): DemoJudged {
  const reason = "A summer internship in one of the wanted roles, open to undergraduates.";
  return { company, title, location, age, reason, scores: { experience, chance, why }, category: "fits", ...more };
}

function noMatch(company: string, title: string, location: string, age: number, category: string, reason: string): DemoJudged {
  return { company, title, location, age, reason, scores: null, category };
}

export const JUDGED: readonly DemoJudged[] = [
  match("Quillmere AI", "Machine Learning Engineer Intern", "Seattle, WA", 1, [5, 4], "Trains and ships small language models with a mentor, on a team of eight.", { pay: 52 }),
  match("Tessaline Robotics", "Robotics Software Intern", "Chicago, IL", 3, [5, 4], "Writes the code that plans a warehouse arm's grasps and tests it on the real arm.", { pay: 44 }),
  match("Oakhollow Labs", "Research Engineer Intern", "Seattle, WA", 0, [5, 3], "Builds the evaluation tools for a research group and may co-write a paper."),
  match("Pemberwick Cloud", "Software Engineer Intern, Storage", "Seattle, WA", 5, [4, 4], "Owns one feature of a storage service, from design to release.", { pay: 48 }),
  match("Dunmarrow Analytics", "Data Engineering Intern", "Chicago, IL", 2, [4, 5], "Builds data pipelines that customers use every day.", { pay: 36.5 }),
  match("Wrenlock Security", "Security Engineering Intern", "Austin, TX", 6, [4, 4], "Finds and fixes weaknesses in the company's own services."),
  match("Novalith Bio", "Computational Biology Intern", "Boston, MA", 9, [5, 3], "Models how proteins fold, next to the laboratory that tests the results."),
  match("Thistledown Maps", "Backend Engineer Intern", "Denver, CO", 12, [4, 4], "Speeds up the search behind a map that millions of hikers use."),
  match("Ivorybrook Software", "Software Engineering Intern", "Chicago, IL", 17, [3, 5], "Regular product work with code review and a small project of one's own.", { stages: [{ stage: "interested", age: 4 }] }),
  match("Starlingquay Data", "Applied Scientist Intern", "New York, NY", 21, [5, 2], "Forecasting research with real customers; most interns there are graduate students."),
  match("Ambergrove Climate", "Machine Learning Intern, Forecasting", "Remote (US)", 26, [4, 4], "Predicts wind and sun for power grids."),
  match("Mossgate Games", "Gameplay Engineer Intern", "Austin, TX", 33, [3, 4], "Adds features to a game that is already out.", { pay: 21 }),
  match("Halewick Payments", "Software Engineer Intern, Risk", "Chicago, IL", 38, [4, 3], "Builds the rules that stop fraud.", { seasonNotStated: true, pay: 41 }),
  match("Fernwick Health", "Software Engineer Intern, Patient Tools", "Seattle, WA", 47, [4, 4], "Makes the app that patients use to book visits."),
  match("Elmsworth Audio", "Signal Processing Intern", "Portland, OR", 58, [4, 3], "Cleans up speech for hearing aids.", { pay: 23 }),
  match("Copperfen Devices", "Embedded Software Intern", "San Diego, CA", 74, [3, 2], "Firmware for sensors; asks for microcontroller experience.", { seasonNotStated: true }),
  // Further along.
  match("Brackenport Systems", "Platform Engineer Intern", "Seattle, WA", 41, [4, 4], "Runs the tools that every engineer there builds with.", {
    stages: [{ stage: "applied", age: 30 }, { stage: "oa_todo", age: 2 }],
  }),
  match("Sablecrest Trading", "Quantitative Developer Intern", "Chicago, IL", 52, [5, 3], "Writes fast code next to the traders who use it.", {
    stages: [{ stage: "applied", age: 44 }, { stage: "oa_done", age: 29 }, { stage: "interview_upcoming", age: 1 }],
  }),
  match("Juniperholt Learning", "Full Stack Engineer Intern", "Remote (US)", 45, [3, 4], "Builds lessons for schools.", {
    stages: [{ stage: "applied", age: 39 }, { stage: "interview_1_done", age: 6 }],
  }),
  match("Gullhaven Logistics", "Optimization Engineer Intern", "Chicago, IL", 36, [4, 4], "Plans the routes of delivery trucks.", {
    stages: [{ stage: "applied", age: 14 }],
  }),
  match("Caldervane Energy", "Data Science Intern", "Houston, TX", 63, [3, 4], "Finds faults in turbines from their sensor data.", {
    stages: [{ stage: "applied", age: 55 }, { stage: "rejected", age: 20 }],
    closed: 18,
  }),
  match("Tessaline Robotics", "Simulation Engineer Intern", "Chicago, IL", 29, [4, 3], "Builds the simulated warehouse that new robots learn in.", {
    stages: [{ stage: "applied", age: 11 }],
  }),
  match("Mossgate Games", "Tools Programmer Intern", "Austin, TX", 31, [2, 4], "Small fixes to in-house tools.", {
    stages: [{ stage: "dismissed", age: 9 }],
  }),
  noMatch("Quillmere AI", "Research Scientist Intern (PhD)", "Seattle, WA", 4, "eligibility", "It asks for a student in a PhD program."),
  noMatch("Novalith Bio", "Laboratory Automation Intern", "Boston, MA", 8, "role_type", "The work is running laboratory equipment, with little programming."),
  noMatch("Pemberwick Cloud", "Software Engineer Intern, Winter", "Seattle, WA", 15, "term", "It runs from January to April, outside the wanted seasons."),
  noMatch("Wrenlock Security", "Threat Intelligence Intern", "Austin, TX", 19, "role_type", "The work is writing reports, not software."),
  noMatch("Dunmarrow Analytics", "Data Analyst Co-op", "Chicago, IL", 24, "eligibility", "It is only for students who graduate this spring."),
  noMatch("Halewick Payments", "Product Engineering Intern", "Chicago, IL", 35, "level", "It asks for three years of professional experience."),
  noMatch("Starlingquay Data", "Solutions Engineer Intern", "New York, NY", 50, "role_type", "The work is helping the sales team, not building the product."),
];

/** A posting without a description, which Claude cannot judge. */
export const NOT_JUDGED = { company: "Oakhollow Labs", title: "Engineering Intern", location: "Seattle, WA", age: 0 };

/** Titles that the free rules turn away before Claude is asked, on every board. */
export const TURNED_AWAY: readonly { title: string; rule: string; category: string; reason: string }[] = [
  ...[
    "Senior Software Engineer",
    "Staff Machine Learning Engineer",
    "Engineering Manager",
    "Product Manager",
    "Site Reliability Engineer",
    "Account Executive",
    "Technical Recruiter",
    "Customer Success Manager",
    "Senior Data Scientist",
    "Product Designer",
    "Financial Analyst",
    "Security Engineer II",
    "Office Manager",
  ].map((title) => ({ title, rule: "not_a_student_role", category: "level", reason: "The title is not for an intern or a co-op." })),
  ...["Marketing Intern", "People Operations Intern", "Graphic Design Intern"].map((title) => ({
    title,
    rule: "title_outside_roles",
    category: "role_type",
    reason: "The title is outside the wanted roles.",
  })),
  { title: "Software Engineering Intern (Toronto)", rule: "outside_country", category: "location", reason: "The place is outside the wanted country." },
];

/** A job of the public list that the tool does not hold as a posting. */
export interface DemoListed {
  company: string;
  title: string;
  locations: string[];
  kind: Kind;
  age: number;
  rough: RoughScore | null;
}

function listed(
  company: string,
  title: string,
  place: string,
  kind: Kind,
  age: number,
  scores: [number, number] | null,
  reason = "",
  fits = true,
): DemoListed {
  const rough = scores === null ? null : { fits, experience: scores[0], chance: scores[1], reason };
  return { company, title, locations: place.split("; "), kind, age, rough };
}

export const LISTED: readonly DemoListed[] = [
  listed("Kestrelby Semiconductors", "Software Engineer Intern, Compilers", "Seattle, WA", "software", 2, [4, 3], "Compiler work teaches a lot, and the title is open to undergraduates."),
  listed("Ravensbeck Aero", "Flight Software Intern", "Chicago, IL; Denver, CO", "software", 4, [5, 2], "Rare experience, but many apply."),
  listed("Birchmantle Retail", "Software Development Intern", "Chicago, IL", "software", 7, [3, 4], "A large program that takes many interns."),
  listed("Cloverhythe Insurance", "Data Science Intern", "Hartford, CT", "data", 10, [3, 4], "Standard data work at a large company."),
  listed("Duskwater Robotics", "Perception Intern", "Pittsburgh, PA", "data", 13, [5, 3], "Computer vision on real robots."),
  listed("Eaglesmoor Capital", "Quantitative Research Intern", "New York, NY; Chicago, IL", "quant", 16, [5, 2], "Strong experience with a very low acceptance rate."),
  listed("Foxglove Harbor", "Backend Intern", "Remote (US)", "software", 20, [3, 4], "A small team, so real work is likely."),
  listed("Greywillow Medical", "Machine Learning Intern", "Minneapolis, MN", "data", 28, [4, 3], "Medical images; the title does not name a degree."),
  listed("Hollinbrook Transit", "Software Intern", "Seattle, WA", "software", 39, [3, 4], "Public transport software with few applicants."),
  listed("Inkberry Studios", "Engine Programmer Intern", "Los Angeles, CA", "software", 1, null),
  listed("Kestrelby Semiconductors", "Silicon Validation Intern", "Austin, TX", "hardware", 6, [3, 2], "The work is testing chips in a laboratory.", false),
  listed("Ravensbeck Aero", "Mechanical Engineering Intern", "Denver, CO", "hardware", 11, [2, 1], "A mechanical role.", false),
  listed("Birchmantle Retail", "Product Management Intern", "Chicago, IL", "product", 18, [3, 2], "A product role, not an engineering one.", false),
  listed("Cloverhythe Insurance", "Actuarial Intern", "Hartford, CT", "other", 23, null),
];

/** Jobs the invented student added from elsewhere. */
export const OUTSIDE: readonly { company: string; title: string; location: string; stages: { stage: Stage; age: number }[] }[] = [
  { company: "Larkspurton University", title: "Undergraduate Research Assistant", location: "Chicago, IL", stages: [{ stage: "applied", age: 33 }, { stage: "offer_given", age: 3 }] },
  { company: "Ravensbeck Aero", title: "Ground Systems Intern", location: "Denver, CO", stages: [{ stage: "applied", age: 27 }] },
  { company: "Mapleforge Motors", title: "Autonomy Intern", location: "Detroit, MI", stages: [{ stage: "applied", age: 48 }, { stage: "rejected", age: 13 }] },
  { company: "Nettlecombe Foods", title: "Data Intern", location: "Chicago, IL", stages: [{ stage: "interested", age: 5 }] },
];

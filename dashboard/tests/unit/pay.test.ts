// What a posting says it pays, and which matches pay too little (A148).
import { afterEach, describe, expect, it, vi } from "vitest";

import { readLowestPay } from "../../src/data/settings";
import { dollars, paysTooLittle, topPay } from "../../src/rules/pay";

const inText = (...lines: string[]) => topPay(null, lines);
const inField = (field: string) => topPay(field, []);

describe("the pay a posting states", () => {
  it.each([
    ["The hourly rate is $35 - $45 per hour.", 45],
    ["$35.50/hr", 35.5],
    ["Pay: $30/hour to $38/hour, by year of study", 38],
    ["between $28 and $33 an hour", 33],
    ["US$40–$52 USD hourly", 52],
    ["Undergraduate: $32/hr. Master's: $41/hr. PhD: $55/hr.", 55],
    ["$31.25—$47.75 USD", 47.75],
    ["$8,000 - $9,100 per month", 52.5],
    ["$2,000 a week", 50],
    ["$400 per day", 50],
    ["$104,000 per year", 50],
    ["$90K–$104K annually", 50],
    ["$83,200 - $104,000", 50],
    ["$90-104k", 50],
  ])("reads %j", (line, pay) => {
    expect(inText(line)).toBe(pay);
  });

  it.each([
    ["$22", 22],
    ["$22 per hour", 22],
    ["$22 – $27", 27],
    ["$22 – $27 per hour • Multiple Ranges", 27],
    ["$7.8K – $9.1K per month • Housing Stipend", 52.5],
    ["$104K • Offers Equity", 50],
    ["$88K – $104K • +Housing Stipend", 50],
    ["USD 22 to 27 per-hour-wage; Offers depend on experience.", 27],
    ["USD 9100 to 9100 per-month-salary", 52.5],
  ])("reads the board's own field, %j", (field, pay) => {
    expect(inField(field)).toBe(pay);
  });

  it.each([
    "We raised $30 million last year and manage $50 - $90 billion.",
    "A $20M-$40M business",
    "Backed by $100K from friends",
    "A $2,000/month housing stipend",
    "$1,700 monthly stipend for housing and $500 per week for relocation",
    "$20 lunch every day, and a $75 per month phone plan",
    "A $5,000 signing bonus",
    "Trades of $5 - $9 each",
    "The prize is $25",
    "€35 - €45 per hour",
    "Costs $ and time",
  ])("takes %j for something else", (line) => {
    expect(inText(line)).toBeNull();
  });

  it("is the highest that the field and the text state, and nothing when neither does", () => {
    expect(topPay("$22 per hour", ["Up to $30 per hour for graduate students"])).toBe(30);
    expect(topPay("$32 per hour", ["$30 per hour", "A $3,000 per month housing stipend"])).toBe(32);
    expect(topPay(null, [])).toBeNull();
  });

  it("is shown in dollars, with cents only when there are some", () => {
    expect([dollars(45), dollars(22.5), dollars(52.88)]).toEqual(["$45", "$22.50", "$52.88"]);
  });
});

describe("a match that pays too little", () => {
  const match = (pay: number | null, stage: "cleared" | "interested" = "cleared") =>
    ({ source: "match", topPay: pay, stage }) as const;

  it("states a top below the owner's lowest pay", () => {
    expect(paysTooLittle(match(29.99), 30)).toBe(true);
    expect(paysTooLittle(match(30), 30)).toBe(false);
  });

  it("is never one without stated pay, one the owner marked, or a job of the public list", () => {
    expect(paysTooLittle(match(null), 30)).toBe(false);
    expect(paysTooLittle(match(12, "interested"), 30)).toBe(false);
    expect(paysTooLittle({ source: "list" }, 30)).toBe(false);
  });

  it("is none at all without a lowest pay", () => {
    expect(paysTooLittle(match(12), null)).toBe(false);
  });
});

describe("the owner's lowest pay", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it.each([
    ["30", 30],
    [" 32.5 ", 32.5],
    ["", null],
    ["0", null],
    ["-5", null],
    ["thirty", null],
  ])("is read from %j", (value, pay) => {
    vi.stubEnv("LOWEST_HOURLY_PAY", value);
    expect(readLowestPay()).toBe(pay);
  });

  it("is none when it is not set", () => {
    vi.stubEnv("LOWEST_HOURLY_PAY", undefined);
    expect(readLowestPay()).toBeNull();
  });
});

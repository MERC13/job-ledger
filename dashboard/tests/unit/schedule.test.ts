// The schedule and the staleness rule (SPEC.md, A3, A79 and A80).
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import {
  addDays,
  CUTOFF_HOURS,
  cutoffAt,
  dayStart,
  isStale,
  SCHEDULE_UTC,
  scheduledAt,
  STALE_AFTER_HOURS,
  utcDay,
} from "../../src/rules/schedule";
import { BACKUP_LINE, staleBanner } from "../../src/rules/status";

const DAILY = new URL("../../../.github/workflows/daily.yml", import.meta.url);

describe("the schedule", () => {
  it("agrees with the daily run's cron in daily.yml", () => {
    const text = readFileSync(DAILY, "utf8");
    const crons = [...text.matchAll(/^\s*-\s*cron:\s*["']([^"']+)["']/gm)].map((match) => match[1]);
    expect(crons).toHaveLength(1);
    const [minute, hour, ...rest] = (crons[0] as string).split(/\s+/);
    expect(rest).toEqual(["*", "*", "*"]);
    expect({ hour: Number(hour), minute: Number(minute) }).toEqual(SCHEDULE_UTC);
  });

  it("puts the cutoff 6 hours after the scheduled time: 19:17 UTC", () => {
    expect(CUTOFF_HOURS).toBe(6);
    expect(scheduledAt("2027-01-15").toISOString()).toBe("2027-01-15T13:17:00.000Z");
    expect(cutoffAt("2027-01-15").toISOString()).toBe("2027-01-15T19:17:00.000Z");
  });

  it("counts days in UTC", () => {
    expect(utcDay(new Date("2027-01-15T23:59:59.999Z"))).toBe("2027-01-15");
    expect(utcDay(new Date("2027-01-16T00:00:00Z"))).toBe("2027-01-16");
    expect(addDays("2027-01-01", -1)).toBe("2026-12-31");
    expect(addDays("2028-02-28", 1)).toBe("2028-02-29");
    expect(dayStart("2027-03-01").toISOString()).toBe("2027-03-01T00:00:00.000Z");
  });

  it.each(["2027-02-30", "2027-1-5", "20270105", "", "2027-13-01"])(
    "refuses %j as a day",
    (day) => {
      expect(() => dayStart(day)).toThrow();
    },
  );
});

describe("data is stale", () => {
  const finished = new Date("2027-01-14T17:50:00Z");
  const hours = (count: number) => new Date(finished.getTime() + count * 3_600_000);

  it("is fresh at 29 hours and 59 minutes", () => {
    expect(STALE_AFTER_HOURS).toBe(30);
    expect(isStale(hours(29 + 59 / 60), finished)).toBe(false);
    expect(staleBanner(hours(29 + 59 / 60), finished)).toBeNull();
  });

  it("is stale at 30 hours", () => {
    expect(isStale(hours(30), finished)).toBe(true);
    expect(staleBanner(hours(30), finished)).toBe(
      "Data is stale: no complete run finished in the last 30 hours; the newest finished 2027-01-14 17:50 UTC.",
    );
  });

  it("is stale with no complete run at all", () => {
    expect(isStale(hours(0), null)).toBe(true);
    expect(staleBanner(hours(0), null)).toBe("Data is stale: no complete run is stored.");
  });
});

describe("the backup line", () => {
  it("says the newest backup's age is not computed here (A81)", () => {
    expect(BACKUP_LINE).toBe(
      "Newest backup: not computed; see the Backup workflow on GitHub's Actions page.",
    );
  });
});

// When the daily run is due and how old the data may get (SPEC.md, A3 and
// A76 to A80). Every time here is UTC, and a day is a UTC calendar day.

// The daily run's schedule, as in .github/workflows/daily.yml ("17 13 * * *").
// A unit test reads that file and checks the two agree.
export const SCHEDULE_UTC = { hour: 13, minute: 17 } as const;

// "No complete run today" shows this many hours after the scheduled time
// (A79): GitHub has started the scheduled run about 4.4 hours late.
export const CUTOFF_HOURS = 6;

// "Data is stale" when no complete run finished within this many hours (A80).
export const STALE_AFTER_HOURS = 30;

export const HOUR_MS = 3_600_000;
export const DAY_MS = 24 * HOUR_MS;

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;

/** The UTC calendar day of a moment, as YYYY-MM-DD. */
export function utcDay(at: Date): string {
  return at.toISOString().slice(0, 10);
}

/** 00:00 UTC of a day given as YYYY-MM-DD. */
export function dayStart(day: string): Date {
  const match = DAY.exec(day);
  if (!match) {
    throw new Error(`not a day: ${JSON.stringify(day)}`);
  }
  const start = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  if (utcDay(start) !== day) {
    throw new Error(`not a day: ${JSON.stringify(day)}`);
  }
  return start;
}

/** The day a number of days after (or, when negative, before) another. */
export function addDays(day: string, days: number): string {
  return utcDay(new Date(dayStart(day).getTime() + days * DAY_MS));
}

/** The moment a day's run is due: 13:17 UTC. */
export function scheduledAt(day: string): Date {
  const start = dayStart(day).getTime();
  return new Date(start + SCHEDULE_UTC.hour * HOUR_MS + SCHEDULE_UTC.minute * 60_000);
}

/** The moment "No complete run today" starts to show: 19:17 UTC. */
export function cutoffAt(day: string): Date {
  return new Date(scheduledAt(day).getTime() + CUTOFF_HOURS * HOUR_MS);
}

/**
 * True when no complete run finished in the last 30 hours: the newest one is
 * missing, or finished 30 hours or more before now.
 */
export function isStale(now: Date, lastCompleteFinishedAt: Date | null): boolean {
  if (lastCompleteFinishedAt === null) {
    return true;
  }
  return now.getTime() - lastCompleteFinishedAt.getTime() >= STALE_AFTER_HOURS * HOUR_MS;
}

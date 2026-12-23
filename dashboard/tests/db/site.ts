// The site's source on a throwaway database of invented rows (seed.ts), one per
// test file. A file that stores rows changes what its later tests read, so
// tests that need the rows as seeded have a file of their own.
import type { Client } from "pg";
import { afterAll, beforeAll } from "vitest";

import { closePool } from "../../src/data/db";
import { settingsFrom } from "../../src/data/settings";
import { Source } from "../../src/data/source";
import {
  adminUrl,
  allowDashboardLogin,
  connectAdmin,
  endDashboardLogin,
  migrateFresh,
} from "./database";
import { seed, type Seeded } from "./seed";

const URL_TEXT = adminUrl();

/** Without TEST_DATABASE_URL these tests are skipped. */
export const NO_DATABASE = URL_TEXT === null;

export interface Site {
  admin: Client;
  seeded: Seeded;
  dashboardUrl: string;
  source: Source;
}

/** Makes the site before the file's tests and closes it after them; empty until then. */
export function useSite(): Site {
  const site = {} as Site;
  beforeAll(async () => {
    site.admin = await connectAdmin(URL_TEXT as string);
    await migrateFresh(site.admin);
    site.seeded = await seed(site.admin);
    site.dashboardUrl = await allowDashboardLogin(site.admin, URL_TEXT as string);
    const settings = settingsFrom(site.dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("the test address was not accepted");
    }
    site.source = new Source(settings.key, settings.connection);
  });

  afterAll(async () => {
    await closePool();
    if (site.admin !== undefined) {
      await endDashboardLogin(site.admin);
      await site.admin.end();
    }
  });
  return site;
}

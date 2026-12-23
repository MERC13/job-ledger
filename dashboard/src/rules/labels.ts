// The words the pages use for stored codes. A code without a label is shown
// with its underscores turned into spaces.

const LABELS: Record<string, string> = {
  // Not-decided causes (section 6.5).
  cap_reached: "cap reached",
  monthly_budget_reached: "monthly budget reached",
  matching_share_reached: "matching share reached",
  console_limit_reached: "Console limit reached",
  no_api_credit: "no API credit",
  model_refused: "model refused",
  output_cut_off: "output cut off",
  output_invalid: "output invalid",
  no_description: "no description",
  api_unavailable: "API unavailable",
  time_limit_reached: "time limit reached",
  // Outcomes and who decided.
  match: "match",
  no_match: "no match",
  not_decided: "not decided",
  rule: "rule",
  model: "model",
  // Rules.
  not_a_student_role: "not a student role",
  title_outside_roles: "title outside the roles",
  outside_country: "outside the country",
  // What Claude is called for; the other purposes read well as they are.
  rough_rating: "rough scores",
  // Board outcomes and error kinds (section 6.1).
  ok: "checked",
  ok_empty: "checked, empty",
  recent: "recently read",
  not_found: "not found",
  error: "error",
  skipped: "skipped",
  unsupported: "not covered",
  http_error: "HTTP error",
  network: "network",
  timeout: "timeout",
  rate_limited: "rate limited",
  blocked: "blocked",
  incomplete: "incomplete",
  invalid_response: "invalid response",
  too_large: "too large",
  redirect: "redirect",
  request_cap: "request cap",
  host_paused: "host paused",
  robots: "robots.txt",
  too_soon: "too soon",
  unconfirmed: "unconfirmed",
  internal: "internal",
  // Company coverage (section 2.1).
  covered: "covered",
  partial: "partly covered",
  not_read: "not read",
  not_covered: "not covered",
  // Run statuses.
  running: "running",
  complete: "complete",
  complete_with_errors: "complete with errors",
  failed: "failed",
  // Events and the owner's statuses.
  first_seen: "first seen",
  changed: "changed",
  closed: "closed",
  reopened: "reopened",
  shortlisted: "shortlisted",
  applied: "applied",
  dismissed: "dismissed",
  cleared: "cleared",
  // Claude API failures (section 6.5).
  key_refused: "key refused",
  request_rejected: "request rejected",
  unavailable: "API unavailable",
  // Tags.
  preferred_location: "preferred place",
  term_not_stated: "season not stated",
  eligibility_unclear: "eligibility unclear",
  location_unclear: "location unclear",
};

export function label(code: string | null | undefined): string {
  if (code === null || code === undefined) {
    return "none";
  }
  return LABELS[code] ?? code.replaceAll("_", " ");
}

/** A cause of an open posting without a match or no-match; null is "no decision yet". */
export function causeLabel(cause: string | null): string {
  return cause === null ? "no decision yet" : label(cause);
}

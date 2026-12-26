// Who is looking at the site (SPEC.md, A144). Anyone may open the production
// address and read it. The owner uses the address Vercel generates for each
// deployment, which stays behind Vercel's login: only there are stages
// changed, and the owner's notes and Claude's reasons for the chances shown.

/** Where this copy of the site runs. */
export interface Place {
  /** True on Vercel, where nobody may be taken for the owner by a local address. */
  onVercel: boolean;
  /** The host behind Vercel's login, or null when Vercel names none. */
  ownerHost: string | null;
}

const LOCAL = /^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/;

/** Whether a request for this host is the owner's. Any host not known to be is a visitor's. */
export function isOwnerHost(host: string | null, place: Place): boolean {
  const asked = (host ?? "").trim().toLowerCase();
  if (asked === "") {
    return false;
  }
  if (!place.onVercel) {
    return LOCAL.test(asked);
  }
  return place.ownerHost !== null && asked === place.ownerHost.trim().toLowerCase();
}

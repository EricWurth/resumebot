// How numbers, dollars and times are written on screen: one place, one policy. The app reads United States postings and
// pay in dollars a year (README, "The app"), so figures are written the United States way ("18,881", "$141,000",
// "9:40 AM") whatever the browser's own language. Values sent to the API stay raw; these only touch what is shown.

import { getOwnerZone } from "./dates";

const LOCALE = "en-US";

// The number formats never depend on a zone, so they are built once.
const COUNT = new Intl.NumberFormat(LOCALE);
const CENTS = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** A count with thousands separators ("18,881"). */
export function formatCount(n: number): string {
  return COUNT.format(n);
}

/** A whole number of dollars ("$141,000"). */
export function formatDollars(n: number): string {
  return `$${formatCount(Math.round(n))}`;
}

/** Dollars and cents ("$0.42", "$12.82"): a run's cost, where whole dollars would write a cheap run as "$0". */
export function formatDollarsCents(n: number): string {
  return `$${CENTS.format(n)}`;
}

/** A length of time in plain words: "under a minute", "14 min", "1 h 5 min", "2 h". */
export function formatDuration(seconds: number): string {
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return "under a minute";
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

/** A time of day as "9:40 AM", on the owner's clock (lib/dates.ts `setOwnerZone`). */
export function formatTime(at: Date): string {
  return at.toLocaleTimeString(LOCALE, { hour: "numeric", minute: "2-digit", timeZone: getOwnerZone() });
}

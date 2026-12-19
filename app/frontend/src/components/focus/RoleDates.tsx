import { dateInWords } from "../../lib/dates";
import type { BoardCard } from "../../api/types/pipeline";

/** The two dates a role card shows beside its age (the owner, 2026-12-12): the day it was posted (an employer's date or,
 * with none, a job board's; "not given" when none is known) and the earliest day the app first saw it or found it. */
export function RoleDates({ age }: { age: BoardCard["age"] | undefined }) {
  if (!age) return null;
  return (
    <>
      <span>{age.posted ? `Posted ${dateInWords(age.posted)}` : "Posted: not given"}</span>
      {age.found && <span>Found {dateInWords(age.found)}</span>}
    </>
  );
}

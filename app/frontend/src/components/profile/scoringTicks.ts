// The tick of each row of Prioritization (docs/PRD.md 30.6, the owner, 2026-11-17/18): one checklist where a row that is not
// ticked counts for nothing. The server stores a tick on every ask and every row (`on`) and, on the graded requirements, one
// for the required items and one for the preferred ones (`required_on`, `preferred_on`). A document stored without one loads
// ticked, so a missing field here is read as on. They are added to the shared types here, beside the screen that uses them.

import type { RequirementsGrade } from "../../api/types/profile";
import { ticked } from "./gateTicks";

declare module "../../api/types/profile" {
  interface Ask {
    /** The row's tick; left out: ticked. */
    on?: boolean;
  }
  interface Group {
    on?: boolean;
  }
  interface RequirementsGrade {
    required_on?: boolean;
    preferred_on?: boolean;
  }
}

/** Whether a side of the graded requirements counts: the setting is on and the side's own tick is. */
export const sideOn = (grade: RequirementsGrade, side: "required" | "preferred"): boolean =>
  grade.on && ticked({ on: side === "required" ? grade.required_on : grade.preferred_on });

/** The setting with one side ticked or unticked. Ticking a side while the setting is off turns the setting on with the other
 * side unticked, so nothing else starts to count; unticking changes only that side. */
export function withSide(grade: RequirementsGrade, side: "required" | "preferred", on: boolean): RequirementsGrade {
  const own = side === "required" ? "required_on" : "preferred_on";
  const other = side === "required" ? "preferred_on" : "required_on";
  if (on && !grade.on) return { ...grade, on: true, [own]: true, [other]: false };
  return { ...grade, [own]: on };
}

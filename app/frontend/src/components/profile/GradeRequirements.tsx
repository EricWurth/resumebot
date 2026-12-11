import type { RequirementsGrade } from "../../api/types/profile";
import { InlineNumber } from "./EditParts";

type Side = "required" | "preferred";

/** The weights of one side of the graded requirements, as boxes inside a sentence, as the estimated ask's steps have them
 * (the owner, 2026-11-17/18: the Requirements match is two rows, Required items and Preferred items, each with a tick and
 * its own weights). The analyst rates each required and each preferred item of a posting Proven, Transferable or
 * Unproven; with the row ticked the app gives each the weight set here and never asks Claude. A weight is a whole number
 * from 0: a new or changed one below 0 is not taken, and one stored below 0 shows what is stored, marked, until it is changed.
 * Nothing here saves: the page hands each change on. */
export default function GradeRequirements({ grade, side, onChange }: { grade: RequirementsGrade; side: Side; onChange: (next: RequirementsGrade) => void }) {
  const number = (key: Exclude<keyof RequirementsGrade, "on" | "required_on" | "preferred_on">, label: string) => (
    <span className="fi-ss-numbox">
      <InlineNumber signed min={0} value={grade[key]} label={label} onChange={(next) => next !== null && onChange({ ...grade, [key]: Math.max(0, Math.trunc(next)) })} />
    </span>
  );
  const below = (side === "required" ? [grade.required_proven, grade.required_transferable, grade.required_unproven] : [grade.preferred_proven_or_transferable, grade.preferred_unproven]).some((n) => n < 0);
  return (
    <div className="fi-ss-grade">
      {side === "required" ? (
        <p className="fi-ss-grade-line">
          Required items: each proven {number("required_proven", "Weight for each proven required item")}, each transferable{" "}
          {number("required_transferable", "Weight for each transferable required item")}, each unproven{" "}
          {number("required_unproven", "Weight for each unproven required item")}.
        </p>
      ) : (
        <p className="fi-ss-grade-line">
          Preferred items: each proven or transferable {number("preferred_proven_or_transferable", "Weight for each proven or transferable preferred item")}, each
          unproven {number("preferred_unproven", "Weight for each unproven preferred item")}.
        </p>
      )}
      {below && (
        <p className="fi-ss-quiet" role="note">
          A weight stored below 0 earns nothing. Change it to 0 or more.
        </p>
      )}
    </div>
  );
}

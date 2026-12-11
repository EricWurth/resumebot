// The tick of each row of Hard pass (docs/PRD.md 30.4, the owner, 2026-11-17/18): a role is stopped when any ticked row
// fails. The server stores a tick on every line of `other`, on the work location, on the lowest pay and, for the employers
// gated on their own records, on the whole set (`employers_on`). A document stored without one loads ticked, so a missing
// field here is read as on. They are added to the shared types here, beside the screen that uses them.

import "../../api/types/profile";

declare module "../../api/types/profile" {
  interface Gate {
    /** The row's tick; left out: ticked. */
    on?: boolean;
  }
  interface GateLocation {
    on?: boolean;
  }
  interface GateCompensation {
    on?: boolean;
  }
  interface GateSet {
    /** The tick of the Employers you pass row; left out: ticked. */
    employers_on?: boolean;
  }
}

/** Whether a row is ticked: a document stored without the field is ticked. */
export const ticked = (item: { on?: boolean } | null | undefined): boolean => item?.on !== false;

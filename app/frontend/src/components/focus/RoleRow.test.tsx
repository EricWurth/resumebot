import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { makeCard } from "../../state/rowFixtures";
import { fromCard } from "./model";
import RoleRow from "./RoleRow";

// The number of an unread role is Haiku's listing rank, which the card marks as an estimate (owner, 2026-11-28).
// Everything is made up.

function draw(extra: Parameters<typeof makeCard>[0]) {
  const row = fromCard(makeCard({ status: "first_impression", ...extra }), false);
  render(<ul><RoleRow row={row} current={false} leaving={false} busy={false} mark="" onOpen={() => {}} onStar={() => {}} /></ul>);
  return document.querySelector(".fi-fit")!;
}

describe("RoleRow number", () => {
  it("prints an unread role's rank as an estimate, in the lighter type of the chip", () => {
    const chip = draw({ score: 70, score_estimate: true });
    expect(chip.textContent).toBe("est. 70");
    expect(chip).toHaveClass("is-estimate");
    expect(chip.querySelector(".fi-fit-est")?.textContent).toBe("est. ");
    expect(screen.getByLabelText("Estimated fit 70")).toBe(chip);
  });

  it("prints a read role's number as it is", () => {
    const chip = draw({ score: 70, score_estimate: false });
    expect(chip.textContent).toBe("70");
    expect(chip).not.toHaveClass("is-estimate");
  });

  it("marks no estimate on a role with no score", () => {
    const chip = draw({ score: null, fit_pct: null, score_estimate: true });
    expect(chip.textContent).toBe("–");
    expect(chip).not.toHaveClass("is-estimate");
  });
});

// The count of the posting's duty bullets the analysis left unanswered (accuracy plan go, 2026-12-12).
describe("RoleRow duties not graded", () => {
  it("says how many duties were not graded when it is above zero", () => {
    draw({ duties_not_graded: 3 });
    expect(screen.getByText("duties not graded: 3")).toBeInTheDocument();
  });

  it("says nothing when every duty was graded or the count is unknown", () => {
    draw({ duties_not_graded: 0 });
    expect(screen.queryByText(/duties not graded/)).toBeNull();
  });
});

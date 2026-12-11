import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import type { RequirementsGrade } from "../../api/types/profile";
import GradeRequirements from "./GradeRequirements";
import { GRADE_START } from "./profileSpec";
import { sideOn, withSide } from "./scoringTicks";

// The Requirements match is two rows, Required items and Preferred items, each with its tick in the list and its weights in the
// pane (docs/PRD.md 30.6, the owner, 2026-11-17/18). Edited from the one setting with its own checkbox and five boxes: the
// checkbox is gone (the rows' ticks are required_on and preferred_on), each row shows only its own boxes, and a new or changed
// weight below 0 is not taken. Nobody's real data.

/** Holds the setting the way the page does, so an edit comes back as the next render. */
function Held({ side, start = GRADE_START, seen }: { side: "required" | "preferred"; start?: RequirementsGrade; seen?: (next: RequirementsGrade) => void }) {
  const [grade, setGrade] = useState(start);
  return (
    <GradeRequirements
      grade={grade}
      side={side}
      onChange={(next) => {
        setGrade(next);
        seen?.(next);
      }}
    />
  );
}

/** A sentence as it reads, with each box shown as its number in brackets. */
function said(el: Element): string {
  return Array.from(el.childNodes)
    .map((n) => {
      if (n.nodeType === Node.TEXT_NODE) return n.textContent;
      const box = (n as Element).querySelector("input");
      return box ? `[${box.value}]` : (n as Element).textContent;
    })
    .join("")
    .replace(/\s+/g, " ")
    .trim();
}

const box = (name: string) => screen.getByLabelText(name) as HTMLInputElement;
const REQUIRED = { proven: "Weight for each proven required item", transferable: "Weight for each transferable required item", unproven: "Weight for each unproven required item" };
const PREFERRED = { either: "Weight for each proven or transferable preferred item", unproven: "Weight for each unproven preferred item" };

describe("The Requirements match rows", () => {
  it("starts at the starting numbers: required proven 2, transferable 0, unproven -2; preferred proven or transferable 1, unproven 0", () => {
    expect(GRADE_START).toEqual({
      on: false, required_proven: 2, required_transferable: 0, required_unproven: -2, preferred_proven_or_transferable: 1, preferred_unproven: 0,
    });
  });

  it("says the Required row as a sentence with its three numbers in boxes, and shows no checkbox and no Preferred box", () => {
    const { container } = render(<Held side="required" />);
    expect(Array.from(container.querySelectorAll(".fi-ss-grade-line")).map(said)).toEqual(["Required items: each proven [2], each transferable [0], each unproven [-2]."]);
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByLabelText(PREFERRED.either)).toBeNull();
    for (const input of container.querySelectorAll("input[type=number]")) expect(input.closest(".fi-ss-numbox")).not.toBeNull();
  });

  it("says the Preferred row with its two numbers", () => {
    const { container } = render(<Held side="preferred" />);
    expect(Array.from(container.querySelectorAll(".fi-ss-grade-line")).map(said)).toEqual(["Preferred items: each proven or transferable [1], each unproven [0]."]);
    expect(screen.queryByLabelText(REQUIRED.proven)).toBeNull();
  });

  it("takes whole weights from 0: a fraction is cut to its whole part, a minus is not taken, and an emptied box keeps the number it had", () => {
    const seen = vi.fn();
    render(<Held side="required" seen={seen} />);
    expect(box(REQUIRED.proven)).toHaveAttribute("min", "0");
    fireEvent.change(box(REQUIRED.transferable), { target: { value: "1.8" } });
    expect(seen).toHaveBeenLastCalledWith(expect.objectContaining({ required_transferable: 1 }));
    fireEvent.change(box(REQUIRED.proven), { target: { value: "-5" } });
    expect(seen).toHaveBeenLastCalledWith(expect.objectContaining({ required_proven: 0 }));
    seen.mockClear();
    fireEvent.change(box(REQUIRED.unproven), { target: { value: "" } });
    expect(seen).not.toHaveBeenCalled();
    fireEvent.blur(box(REQUIRED.unproven));
    expect(box(REQUIRED.unproven).value).toBe("-2"); // the number that stands
  });

  it("shows a weight stored below 0 as stored and says it earns nothing", () => {
    render(<Held side="required" />);
    expect(box(REQUIRED.unproven).value).toBe("-2");
    expect(box(REQUIRED.unproven)).toHaveAttribute("data-sign", "minus");
    expect(screen.getByRole("note")).toHaveTextContent("A weight stored below 0 earns nothing");
  });

  it("marks a plus and a zero as the rows' weights are", () => {
    render(<Held side="required" />);
    expect(box(REQUIRED.proven)).toHaveAttribute("data-sign", "plus");
    expect(box(REQUIRED.transferable)).toHaveAttribute("data-sign", "none");
  });
});

describe("the ticks of the two rows", () => {
  const on: RequirementsGrade = { ...GRADE_START, on: true };

  it("counts a side only when the setting is on and the side's own tick is", () => {
    expect(sideOn(GRADE_START, "required")).toBe(false);
    expect(sideOn(on, "required")).toBe(true);
    expect(sideOn({ ...on, preferred_on: false }, "preferred")).toBe(false);
    expect(sideOn({ ...on, preferred_on: false }, "required")).toBe(true);
  });

  it("ticking a side of a setting that is off turns the setting on with the other side unticked, so nothing else starts to count", () => {
    const next = withSide(GRADE_START, "preferred", true);
    expect(next).toMatchObject({ on: true, preferred_on: true, required_on: false });
    expect(sideOn(next, "required")).toBe(false);
  });

  it("unticking changes only its own side, and no number", () => {
    const next = withSide({ ...on, required_on: true, preferred_on: true }, "required", false);
    expect(next).toEqual({ ...on, required_on: false, preferred_on: true });
  });
});

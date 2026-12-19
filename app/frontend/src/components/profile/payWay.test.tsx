import { fireEvent, render, screen } from "@testing-library/react";
import type { Ask } from "../../api/types/profile";
import { paySentence } from "../search/priorityRows";
import { AskFacts } from "./EditParts";

// Made up: no real person's pay.

const TIER: Ask = { id: "t", section: "compensation", says: "x", points: 1, checked_by: "app", amount: 140000, above: true, roles: [] };

describe("a pay line that says at or above", () => {
  it("is worded 'at least' or 'at most' when its op says so, and 'over' or 'under' when it has none", () => {
    expect(paySentence({ ...TIER, op: ">=" })).toBe("The likely ask is at least 140,000 a year.");
    expect(paySentence({ ...TIER, above: false, op: "<=" })).toBe("The likely ask is at most 140,000 a year.");
    expect(paySentence(TIER)).toBe("The likely ask is over 140,000 a year.");
    expect(paySentence({ ...TIER, above: false })).toBe("The likely ask is under 140,000 a year.");
    expect(paySentence({ ...TIER, above: false, op: ">=" })).toBe("The likely ask is under 140,000 a year.");
  });

  it("keeps its op when the amount is edited on the page", () => {
    const seen: Ask[] = [];
    render(<AskFacts ask={{ ...TIER, op: ">=" }} name="Pay" onChange={(next) => seen.push(next)} />);
    expect(screen.getByText(/The likely ask is at least/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Pay a year for Pay"), { target: { value: "150000" } });
    expect(seen.at(-1)).toMatchObject({ amount: 150000, op: ">=" });
  });
});

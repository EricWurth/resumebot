import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ScheduleGrid from "./ScheduleGrid";
import { emptyGrid, NO_MASK, peakMask, type Grid } from "./gridCells";

// One mission's "When it runs" grid on screen (docs/PRD.md 25.10, the owner, 2026-11-28): shaded cells, drag to paint,
// a day and an hour toggle, a line a day, a mark on the hour it is now, and the peak cells hatched and out of reach.
// Made-up grids; a drag is the pointer events a mouse makes.

const cell = (day: string, hour: string) => screen.getByRole("button", { name: new RegExp(`^${day} ${hour}( |$|,)`) });

function setup(grid: Grid = emptyGrid(), extra: Partial<React.ComponentProps<typeof ScheduleGrid>> = {}) {
  const onChange = vi.fn();
  render(<ScheduleGrid name="Scout the boards" grid={grid} masked={NO_MASK} now={null} onChange={onChange} {...extra} />);
  return onChange;
}

describe("painting", () => {
  it("ticks the cells a drag crosses, as one change when the button is let go", () => {
    const onChange = setup();
    fireEvent.pointerDown(cell("Monday", "1 AM"), { button: 0 });
    fireEvent.pointerEnter(cell("Monday", "2 AM"));
    fireEvent.pointerEnter(cell("Monday", "3 AM"));
    expect(onChange).not.toHaveBeenCalled();
    // The cells are shaded as the drag goes, before anything is saved.
    expect(cell("Monday", "3 AM")).toHaveAttribute("aria-pressed", "true");
    fireEvent.pointerUp(window);
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange.mock.calls[0][0].mon).toEqual([1, 2, 3]);
  });

  it("clears when the first cell pressed was ticked, and paints a block across days", () => {
    const start: Grid = { ...emptyGrid(), mon: [1, 2, 3], tue: [1, 2, 3] };
    const onChange = setup(start);
    fireEvent.pointerDown(cell("Monday", "2 AM"), { button: 0 });
    fireEvent.pointerEnter(cell("Tuesday", "3 AM"));
    fireEvent.pointerUp(window);
    expect(onChange.mock.calls[0][0]).toMatchObject({ mon: [1], tue: [1] });
  });

  it("ticks a single cell from the keyboard, where a press has no pointer", () => {
    const onChange = setup();
    fireEvent.click(cell("Sunday", "5 PM")); // detail 0: a key
    expect(onChange.mock.calls[0][0].sun).toEqual([17]);
  });

  it("does not paint on a right-button press, and ends a drag that is cancelled without a change", () => {
    const onChange = setup();
    fireEvent.pointerDown(cell("Monday", "1 AM"), { button: 2 });
    fireEvent.pointerUp(window);
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.pointerDown(cell("Monday", "1 AM"), { button: 0 });
    fireEvent.pointerCancel(window);
    expect(onChange).not.toHaveBeenCalled();
    expect(cell("Monday", "1 AM")).toHaveAttribute("aria-pressed", "false");
  });
});

describe("the day and hour toggles", () => {
  it("take a whole day, then give it back", () => {
    const onChange = setup();
    fireEvent.click(screen.getByRole("button", { name: "Every hour of Wednesday" }));
    expect(onChange.mock.calls[0][0].wed).toHaveLength(24);
    expect(onChange.mock.calls[0][0].thu).toEqual([]);
  });

  it("take one hour of every day", () => {
    const onChange = setup();
    fireEvent.click(screen.getByRole("button", { name: "Every 6 AM" }));
    const g = onChange.mock.calls[0][0] as Grid;
    expect(Object.values(g).map((h) => h.join())).toEqual(Array(7).fill("6"));
  });

  it("show a day pressed when all its hours are ticked", () => {
    setup({ ...emptyGrid(), fri: Array.from({ length: 24 }, (_, h) => h) });
    expect(screen.getByRole("button", { name: "Every hour of Friday" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Every hour of Monday" })).toHaveAttribute("aria-pressed", "false");
  });
});

describe("the summary", () => {
  it("says each day's hours in a line, with how many", () => {
    setup({ ...emptyGrid(), mon: [1, 2, 3, 4, 5, 6], sat: [5, 17] });
    const sum = screen.getByRole("list", { name: "Scout the boards: the hours, day by day" });
    const [mon, , , , , sat, sun] = within(sum).getAllByRole("listitem");
    expect(mon).toHaveTextContent("Monday 1 AM to 7 AM (6 hours)");
    expect(sat).toHaveTextContent("Saturday 5 AM and 5 PM (2 hours)");
    expect(sun).toHaveTextContent("Sunday none");
  });
});

describe("the now marker", () => {
  it("marks the one cell the clock is in", () => {
    setup(emptyGrid(), { now: { day: "wed", hour: 14 } });
    expect(cell("Wednesday", "2 PM")).toHaveAttribute("aria-current", "time");
    expect(screen.getAllByRole("button").filter((b) => b.getAttribute("aria-current") === "time")).toHaveLength(1);
  });
});

describe("Claude's peak hours", () => {
  const PEAK = { mon: [5, 6], tue: [5, 6] };

  it("hatch their cells and cannot be pressed, painted over or toggled in", () => {
    const onChange = setup({ ...emptyGrid(), mon: [6] }, { masked: peakMask(PEAK, true) });
    const peak = cell("Monday", "6 AM");
    expect(peak).toBeDisabled();
    expect(peak).toHaveClass("is-peak");
    expect(peak).toHaveAccessibleName("Monday 6 AM, Claude's peak hours");
    fireEvent.pointerDown(peak, { button: 0 });
    fireEvent.pointerUp(window);
    expect(onChange).not.toHaveBeenCalled();
    // A drag over them paints the free cells only, and the tick that was there stays stored.
    fireEvent.pointerDown(cell("Monday", "4 AM"), { button: 0 });
    fireEvent.pointerEnter(cell("Monday", "7 AM"));
    fireEvent.pointerUp(window);
    expect(onChange.mock.calls[0][0].mon).toEqual([4, 6, 7]);
  });

  it("are not counted in the day's line", () => {
    setup({ ...emptyGrid(), mon: [4, 5, 6, 8] }, { masked: peakMask(PEAK, true) });
    const sum = screen.getByRole("list", { name: "Scout the boards: the hours, day by day" });
    expect(within(sum).getAllByRole("listitem")[0]).toHaveTextContent("Monday 4 AM and 8 AM (2 hours)");
  });

  it("leave every cell free when they are not avoided", () => {
    setup(emptyGrid(), { masked: peakMask(PEAK, false) });
    expect(cell("Monday", "6 AM")).not.toBeDisabled();
  });
});

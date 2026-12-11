import { screen, waitFor } from "@testing-library/react";
import { api } from "../../api/client";
import type { PipelineMeasures } from "../../api/types/measures";
import { render } from "../../test-utils";
import StageMeasure from "./StageMeasure";

function answer(notes: PipelineMeasures["notes"]): PipelineMeasures {
  return { screen: "pipeline", day: "2026-12-02", notes };
}
const note = (o: Partial<NonNullable<PipelineMeasures["notes"]>[string]> = {}) => ({ aged_out: null, waited_over_days: null, days: 7, ...o });

function show(a: PipelineMeasures | Error, stage: string) {
  vi.spyOn(api, "measureLines").mockImplementation(() => (a instanceof Error ? Promise.reject(a) : Promise.resolve(a as never)));
  return render(<StageMeasure stage={stage} />);
}

describe("StageMeasure", () => {
  afterEach(() => vi.restoreAllMocks());

  it("says what aged out before it was read and what has waited, for First Impression", async () => {
    show(answer({ first_impression: note({ aged_out: 6, waited_over_days: 9 }) }), "first_impression");
    const line = await screen.findByText("6 roles aged out today before they were read; 9 roles have waited over 7 days.");
    expect(line).toHaveClass("fi-ss-measure");
  });

  it("says one role in the singular", async () => {
    show(answer({ first_impression: note({ aged_out: 1, waited_over_days: 1 }) }), "first_impression");
    expect(await screen.findByText("1 role aged out today before it was read; 1 role has waited over 7 days.")).toBeInTheDocument();
  });

  it("says only the wait for another stage, with its own days", async () => {
    show(answer({ applied: note({ waited_over_days: 3, days: 5 }) }), "applied");
    expect(await screen.findByText("3 roles have waited over 5 days.")).toBeInTheDocument();
  });

  it("shows nothing for a stage without a note", async () => {
    const { container } = show(answer({ applied: note({ waited_over_days: 3 }) }), "landing_zone");
    await waitFor(() => expect(api.measureLines).toHaveBeenCalledWith("pipeline"));
    expect(container.querySelector(".fi-ss-measure")).toBeNull();
  });

  it("shows nothing when both figures are zero or null, or the read fails", async () => {
    const { container } = show(answer({ applied: note({ aged_out: 0, waited_over_days: 0 }) }), "applied");
    await waitFor(() => expect(api.measureLines).toHaveBeenCalled());
    expect(container.querySelector(".fi-ss-measure")).toBeNull();
    vi.restoreAllMocks();
    const failed = show(new Error("x"), "applied");
    await waitFor(() => expect(api.measureLines).toHaveBeenCalled());
    expect(failed.container.querySelector(".fi-ss-measure")).toBeNull();
  });
});

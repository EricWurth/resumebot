import { fireEvent, screen, waitFor } from "@testing-library/react";
import type { MissionNumber, PeakView } from "../../api/types/agents";
import { render } from "../../test-utils";
import PeakSection from "./PeakSection";

const START: MissionNumber = { name: "peak_start", label: "Peak hours start", help: "A time of day.", kind: "time", low: null, high: null,
  unit: "", optional: false, unlimited: false, value: "05:00" };
const PEAK: PeakView = { avoid: true, window: "8:00 AM to 2:00 PM", start: "05:00", end: "11:00", zone: "America/Los_Angeles",
  now: false, resumes_words: null, numbers: [START] };

describe("PeakSection", () => {
  it("keeps the form open with what was typed when the save is refused, and closes it once a save lands", async () => {
    let landed: unknown = undefined;
    render(<PeakSection peak={PEAK} busy={false} onSave={async () => landed} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Peak hours start"), { target: { value: "06:30" } });
    fireEvent.change(screen.getByLabelText(/^Why/), { target: { value: "a later start" } });
    fireEvent.click(screen.getByRole("button", { name: "Save peak hours" }));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByLabelText("Peak hours start")).toHaveValue("06:30");
    landed = true;
    fireEvent.click(screen.getByRole("button", { name: "Save peak hours" }));
    await waitFor(() => expect(screen.queryByLabelText("Peak hours start")).toBeNull());
  });
});

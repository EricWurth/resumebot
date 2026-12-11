import { render, screen } from "@testing-library/react";
import MeasureLine from "./MeasureLine";

describe("MeasureLine", () => {
  it("renders its text as a paragraph with class fi-measure", () => {
    render(<MeasureLine>3 sessions ran 42 minutes.</MeasureLine>);
    const line = screen.getByText("3 sessions ran 42 minutes.");
    expect(line.tagName).toBe("P");
    expect(line.className).toBe("fi-measure");
  });

  it("takes the one accent only as a note", () => {
    render(<MeasureLine note>Worth a look.</MeasureLine>);
    expect(screen.getByText("Worth a look.").className).toBe("fi-measure is-note");
  });
});

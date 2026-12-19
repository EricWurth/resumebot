import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { RoleDates } from "./RoleDates";

describe("RoleDates", () => {
  it("shows the posted day and the found day, in words", () => {
    render(<RoleDates age={{ days: 3, words: "3 days", from: "posted", posted: "2020-03-09", found: "2020-03-10" }} />);
    expect(screen.getByText("Posted March 9, 2020")).toBeInTheDocument();
    expect(screen.getByText("Found March 10, 2020")).toBeInTheDocument();
  });

  it("says the posted date was not given when none is known, and still shows the found day", () => {
    render(<RoleDates age={{ days: 3, words: "3 days", from: "found", posted: null, found: "2020-03-10" }} />);
    expect(screen.getByText("Posted: not given")).toBeInTheDocument();
    expect(screen.getByText("Found March 10, 2020")).toBeInTheDocument();
  });
});

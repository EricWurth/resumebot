import { screen } from "@testing-library/react";
import { api } from "../../api/client";
import type { LimitsMeasures } from "../../api/types/measures";
import { render } from "../../test-utils";
import AgentHealth from "./AgentHealth";

function answer(over: Partial<LimitsMeasures> = {}): LimitsMeasures {
  return { screen: "limits", day: "2026-12-02", backup: null, silent: null, ...over };
}

function show(a: LimitsMeasures) {
  vi.spyOn(api, "measureLines").mockImplementation(() => Promise.resolve(a as never));
  return render(<AgentHealth />);
}

const backup = { last_at: "2026-12-02T06:41:00", covered: true, failed_last: false, size_mb: 1843, free_gb: 212.4 };

describe("AgentHealth", () => {
  afterEach(() => vi.restoreAllMocks());

  it("words the last backup with its size and the free space", async () => {
    show(answer({ backup }));
    expect(await screen.findByText(/^Last backup \d{1,2}:\d{2} (am|pm), 1\.8 GB; 212 GB free\.$/)).toBeInTheDocument();
  });

  it("says the day's backup has not been made when covered is false", async () => {
    show(answer({ backup: { ...backup, covered: false, last_at: null, size_mb: null } }));
    expect(await screen.findByText("The day's backup has not been made yet.")).toBeInTheDocument();
  });

  it("never says it when covered is null", async () => {
    show(answer({ backup: { ...backup, covered: null } }));
    await screen.findByText(/Last backup/);
    expect(screen.queryByText(/has not been made/)).toBeNull();
  });

  it("shows the failure line with the note class", async () => {
    show(answer({ backup: { ...backup, covered: false, failed_last: true } }));
    expect(await screen.findByText("The last backup failed.")).toHaveClass("is-note");
  });

  it("words the silent work with its top kinds", async () => {
    show(answer({ silent: { total: 14, by_kind: [
      { kind: "stuck_runs_closed", label: "stuck runs closed", n: 9 },
      { kind: "leases_expired", label: "leases expired", n: 5 },
    ] } }));
    expect(await screen.findByText("Quietly fixed overnight: 14 (9 stuck runs closed, 5 leases expired).")).toBeInTheDocument();
  });

  it("renders nothing for null parts", async () => {
    const { container } = show(answer());
    await new Promise((r) => setTimeout(r, 0));
    expect(container.querySelector("p")).toBeNull();
  });
});

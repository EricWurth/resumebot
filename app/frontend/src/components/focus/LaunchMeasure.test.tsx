import { screen, waitFor } from "@testing-library/react";
import { api } from "../../api/client";
import type { LaunchMeasures } from "../../api/types/measures";
import { formatTime } from "../../lib/format";
import { render } from "../../test-utils";
import LaunchMeasure from "./LaunchMeasure";

const AT = "2026-12-02T08:02:00+00:00";
const answer = (o: Partial<LaunchMeasures> = {}): LaunchMeasures => ({ screen: "launch", day: "2026-12-02", last: null, waits: null, ...o });
const last = (o: Partial<NonNullable<LaunchMeasures["last"]>> = {}) => ({ at: AT, tabs: 12, roles: 14, cents_per_tab: 6, closed_at_check: [], ...o });
const waits = (o: Partial<NonNullable<LaunchMeasures["waits"]>> = {}) => ({
  added_job_minutes_to_text: null, added_job_minutes_to_score: null, n: 0, check_click_seconds: null, ...o,
});

function show(a: LaunchMeasures | Error) {
  vi.spyOn(api, "measureLines").mockImplementation(() => (a instanceof Error ? Promise.reject(a) : Promise.resolve(a as never)));
  return render(<LaunchMeasure />);
}

describe("LaunchMeasure", () => {
  afterEach(() => vi.restoreAllMocks());

  it("words the last Launch with its tabs, roles, cents and closed roles", async () => {
    show(answer({ last: last({ closed_at_check: [{ reason: "the posting is gone", n: 2 }] }) }));
    const when = formatTime(new Date(AT));
    const line = await screen.findByText(`Last Launch ${when}: 12 tabs from 14 roles, 6 cents a tab; 2 roles closed at the check (the posting is gone).`);
    expect(line).toHaveClass("fi-ss-measure");
  });

  it("leaves out the cost and the closed clause when there are none", async () => {
    show(answer({ last: last({ tabs: 1, roles: 1, cents_per_tab: null }) }));
    expect(await screen.findByText(`Last Launch ${formatTime(new Date(AT))}: 1 tab from 1 role.`)).toBeInTheDocument();
  });

  it("words what jobs the owner added waited, in minutes", async () => {
    show(answer({ waits: waits({ n: 2, added_job_minutes_to_text: 20, added_job_minutes_to_score: 35 }) }));
    expect(await screen.findByText("Jobs you add took about 20 min to get text and 35 min to be scored today.")).toBeInTheDocument();
  });

  it("words a check only from a minute up, never in seconds", async () => {
    show(answer({ waits: waits({ check_click_seconds: 120 }) }));
    expect(await screen.findByText("A check takes about 2 min.")).toBeInTheDocument();
  });

  it("leaves a quick check out", async () => {
    const { container } = show(answer({ waits: waits({ check_click_seconds: 40 }) }));
    await waitFor(() => expect(api.measureLines).toHaveBeenCalledWith("launch"));
    expect(container.querySelector(".fi-ss-measure")).toBeNull();
  });

  it("shows nothing when every part is null or the read fails", async () => {
    const { container } = show(answer());
    await waitFor(() => expect(api.measureLines).toHaveBeenCalled());
    expect(container.querySelector(".fi-ss-measure")).toBeNull();
    vi.restoreAllMocks();
    const failed = show(new Error("x"));
    await waitFor(() => expect(api.measureLines).toHaveBeenCalled());
    expect(failed.container.querySelector(".fi-ss-measure")).toBeNull();
  });
});

import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { Mission, MissionNumber } from "../../api/types/agents";
import type { Profile, ProfileSaved } from "../../api/types/profile";
import { profileOf } from "../../state/searchFixtures";
import { createSearchStore, SearchStoreProvider, type SearchApi } from "../../state/searchStore";
import { render } from "../../test-utils";
import { ToastProvider } from "../toast/ToastProvider";
import SearchScreen from "./SearchScreen";

// The Schedule tab under Search Settings (docs/PRD.md 25.10, the owner, 2026-11-28 and 2026-11-29): one grid for each
// scheduled mission, its edits saved as the next version of the settings, the peak-hours section beside them with the
// peak cells hatched while the box is on, the empty-grid warning and the big Pause search activity button. Made-up data.

const MISSIONS: [string, string, boolean][] = [
  ["read_boards", "Read the employers' boards", false],
  ["scout_boards", "Scout the boards", true],
  ["read_browser", "Read in your browser", true],
  ["followup", "Follow up", false],
  ["research_employers", "Research employers", true],
  ["analyse_finds", "Analyse the finds", true],
  ["read_mail", "Read the mail", false],
  ["open_apply_tabs", "Open my apply tabs", false],
];
const mission = ([key, name, needs_claude]: [string, string, boolean]): Mission =>
  ({ id: key, key, name, purpose: "", playbook: null, needs_claude, agent: null, runs_elsewhere: key === "read_browser", done_when: null,
    schedule: { kind: "daily", at: "01:00" }, schedule_words: "", settings: {}, state: "on", paused_until: null, checked_at: null,
    next_run_at: null, last_run: null, numbers: [] }) as unknown as Mission;

const num = (name: string, label: string, kind: MissionNumber["kind"], value: MissionNumber["value"]): MissionNumber =>
  ({ name, label, help: "", kind, low: null, high: null, unit: "", optional: false, unlimited: false, value }) as MissionNumber;
const PEAK = { avoid: true, window: "8:00 AM to 2:00 PM", start: "05:00", end: "11:00", zone: "America/Los_Angeles", now: false, resumes_words: null,
  numbers: [num("avoid_peak", "Avoid Claude's peak hours", "flag", true), num("peak_start", "Peak hours start", "time", "05:00")] };
// The week's peak cells, in the owner's hours: 8 AM to 2 PM on weekdays.
const PEAK_CELLS = { mon: [8, 9, 10, 11, 12, 13], tue: [8, 9, 10, 11, 12, 13], wed: [8, 9, 10, 11, 12, 13], thu: [8, 9, 10, 11, 12, 13], fri: [8, 9, 10, 11, 12, 13], sat: [], sun: [] };

function setup({ paused = false, avoid = true, extra = {} }: { paused?: boolean; avoid?: boolean; extra?: Record<string, Partial<Mission>> } = {}) {
  let server = profileOf();
  const api = {
    profile: vi.fn(async () => structuredClone(server)),
    saveProfile: vi.fn(async (part: keyof Profile["versions"], data: unknown): Promise<ProfileSaved> => {
      const version = server.versions[part] + 1;
      server = { ...server, [part]: structuredClone(data), versions: { ...server.versions, [part]: version } };
      return { saved: true, version, profile: structuredClone(server) };
    }),
    profileWhy: vi.fn(),
    profileHistory: vi.fn(async () => ({ kind: "settings", versions: [] })),
    gatesStopped: vi.fn(async () => ({ stopped: {} })),
    roleTrend: vi.fn(async () => ({ total: 0 })),
    agentReady: vi.fn(async () => ({ ready: true, why: null })),
    sites: vi.fn(async () => ({ sites: [], job_systems: [], watch_in_play: false })),
    siteRoles: vi.fn(async () => ({ total: 0, items: [] })),
    fitsNone: vi.fn(async () => ({ pursued: { count: 0, items: [] }, this_week: { count: 0, items: [] } })),
    // What the Schedule tab reads and does besides the settings.
    missions: vi.fn(async () => ({ missions: MISSIONS.map((m) => ({ ...mission(m), ...extra[m[0]] })), peak: { ...PEAK, avoid }, schedule: state })),
    profileSchedule: vi.fn(async () => ({ peak_cells: PEAK_CELLS })),
    pauseSearch: vi.fn(async () => (state = { paused: true, since: "2026-11-29T08:00:00+00:00" })),
    resumeSearch: vi.fn(async () => (state = { paused: false, since: null })),
    saveMissionNumbers: vi.fn(async () => ({ saved: true, version: 2, peak: PEAK })),
  } as unknown as SearchApi;
  let state = { paused, since: paused ? "2026-11-29T03:00:00+00:00" : null };
  const store = createSearchStore({ api, openLive: (_e, onState) => (onState("open"), { close: () => {} }), resiteMs: 0 });
  function Screen() {
    const [s] = useState(store);
    return (
      <ToastProvider>
        <SearchStoreProvider store={s}>
          <SearchScreen />
        </SearchStoreProvider>
      </ToastProvider>
    );
  }
  return { api, Screen };
}

const grid = (name: string) => screen.getByRole("group", { name: `${name}: hours it runs` });
const cell = (name: string, label: string) => within(grid(name)).getByRole("button", { name: new RegExp(`^${label}( |$|,)`) });

describe("the Schedule tab", () => {
  it("is a tab of Search Settings with one grid for each scheduled mission, set to what each does today", async () => {
    const { Screen } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    const rail = await screen.findByRole("navigation", { name: "Search Settings" });
    expect(within(rail).getByRole("button", { name: "Schedule" })).toHaveAttribute("aria-pressed", "true");
    await screen.findByRole("group", { name: "Scout the boards: hours it runs" });
    const names = MISSIONS.map(([, name]) => name);
    for (const name of names) expect(grid(name)).toBeInTheDocument();
    const sum = (name: string) => screen.getByRole("list", { name: `${name}: the hours, day by day` });
    expect(within(sum("Scout the boards")).getAllByRole("listitem")[0]).toHaveTextContent("Monday 1 AM to 7 AM (6 hours)");
    expect(within(sum("Research employers")).getAllByRole("listitem")[2]).toHaveTextContent("Wednesday 12 AM to 8 AM and 2 PM to midnight (18 hours)"); // every hour, less the peak cells (8 AM to 2 PM)
    expect(within(sum("Read the mail")).getAllByRole("listitem")[0]).toHaveTextContent("Monday 5 AM and 5 PM");
    expect(within(sum("Open my apply tabs")).getAllByRole("listitem")[0]).toHaveTextContent("Monday none");
  });

  it("marks the hour the clock is in", async () => {
    const { Screen } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Scout the boards: hours it runs" });
    expect(document.querySelectorAll(".fi-ss-grid-cell.is-now")).toHaveLength(MISSIONS.length);
  });

  it("saves a painted block as the next version of the settings, in that mission's grid alone", async () => {
    const { Screen, api } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Read the mail: hours it runs" });
    fireEvent.pointerDown(cell("Read the mail", "Saturday 8 AM"), { button: 0 });
    fireEvent.pointerEnter(cell("Read the mail", "Saturday 9 AM"));
    fireEvent.pointerUp(window);
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(1));
    const [part, data] = vi.mocked(api.saveProfile).mock.calls[0];
    expect(part).toBe("settings");
    const hours = (data as { run_hours: Record<string, Record<string, number[]>> }).run_hours;
    expect(hours.read_mail.sat).toEqual([5, 8, 9, 17]);
    expect(hours.read_mail.mon).toEqual([5, 17]);
    expect(hours.scout_boards.sat).toEqual([1, 2, 3, 4, 5, 6]);
  });

  it("has a Follow up grid of its own whose edit saves run_hours.followup alone", async () => {
    const { Screen, api } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Follow up: hours it runs" });
    expect(screen.getByText(/each role waiting in Followup needed/)).toBeInTheDocument();
    expect(screen.getByText(/governs the session and browser work only/)).toBeInTheDocument();
    fireEvent.pointerDown(cell("Follow up", "Saturday 8 AM"), { button: 0 });
    fireEvent.pointerEnter(cell("Follow up", "Saturday 9 AM"));
    fireEvent.pointerUp(window);
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(1));
    const hours = (vi.mocked(api.saveProfile).mock.calls[0][1] as { run_hours: Record<string, Record<string, number[]>> }).run_hours;
    expect(hours.followup.sat).toEqual([1, 2, 3, 4, 5, 6, 8, 9]);
    expect(hours.read_browser.sat).toEqual([1, 2, 3, 4, 5, 6]);
  });

  it("takes a whole day and an hour of every day with their names", async () => {
    const { Screen, api } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Open my apply tabs: hours it runs" });
    fireEvent.click(within(grid("Open my apply tabs")).getByRole("button", { name: "Every hour of Friday" }));
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(1));
    const first = (vi.mocked(api.saveProfile).mock.calls[0][1] as { run_hours: Record<string, Record<string, number[]>> }).run_hours.open_apply_tabs;
    expect(first.fri).toHaveLength(24);
    expect(first.thu).toEqual([]);
    fireEvent.click(await within(grid("Open my apply tabs")).findByRole("button", { name: "Every 7 AM" }));
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(2));
    const second = (vi.mocked(api.saveProfile).mock.calls[1][1] as { run_hours: Record<string, Record<string, number[]>> }).run_hours.open_apply_tabs;
    expect(second.mon).toEqual([7]);
    expect(second.fri).toHaveLength(24);
  });

  it("warns on a grid with nothing ticked: the apply tabs are off, any other never runs by itself", async () => {
    const { Screen } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Open my apply tabs: hours it runs" });
    expect(screen.getByText("Nothing is ticked, so this stays off until you tick an hour.")).toBeInTheDocument();
    expect(screen.queryByText(/never runs by itself/)).toBeNull();
    fireEvent.click(within(grid("Read the mail")).getByRole("button", { name: "Every 5 AM" })); // clears its 5 AM
    fireEvent.click(await within(grid("Read the mail")).findByRole("button", { name: "Every 5 PM" }));
    await waitFor(() => expect(screen.getByText("Nothing is ticked, so this never runs by itself. What you start yourself still runs.")).toBeInTheDocument());
  });
});

describe("Claude's peak hours beside the grids", () => {
  it("hatch their cells in the missions that need Claude while the box is on, and leave the mail and the boards alone", async () => {
    const { Screen } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Scout the boards: hours it runs" });
    await waitFor(() => expect(cell("Scout the boards", "Monday 9 AM")).toBeDisabled());
    expect(cell("Scout the boards", "Monday 9 AM")).toHaveClass("is-peak");
    expect(cell("Scout the boards", "Monday 7 AM")).not.toBeDisabled();
    expect(cell("Scout the boards", "Saturday 9 AM")).not.toBeDisabled();
    expect(cell("Analyse the finds", "Friday 1 PM")).toBeDisabled();
    expect(cell("Read the mail", "Monday 9 AM")).not.toBeDisabled();
    expect(cell("Read the employers' boards", "Monday 9 AM")).not.toBeDisabled();
    expect(cell("Open my apply tabs", "Monday 9 AM")).not.toBeDisabled();
  });

  it("are free to tick when the box is off", async () => {
    const { Screen } = setup({ avoid: false });
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Scout the boards: hours it runs" });
    expect(cell("Scout the boards", "Monday 9 AM")).not.toBeDisabled();
  });

  it("have their section here, with the window in the owner's time, and save its settings as the Missions screen did", async () => {
    const { Screen, api } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    const section = (await screen.findByRole("heading", { name: "Claude’s peak hours" })).closest("section") as HTMLElement;
    expect(section).toHaveTextContent("The window, in your time: 8:00 AM to 2:00 PM.");
    fireEvent.click(within(section).getByRole("button", { name: "Edit" }));
    fireEvent.click(within(section).getByLabelText("Avoid Claude's peak hours"));
    fireEvent.click(within(section).getByRole("button", { name: "Save peak hours" }));
    await waitFor(() => expect(api.saveMissionNumbers).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.saveMissionNumbers).mock.calls[0][0]).toMatchObject({ avoid_peak: false });
    // The settings are read again, so the next grid edit is made on the version the peak save made.
    await waitFor(() => expect(vi.mocked(api.profile).mock.calls.length).toBeGreaterThan(1));
  });
});

describe("Pause search activity", () => {
  it("is a big button under the grids that pauses the schedule, and turns into Resume", async () => {
    const { Screen, api } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    // Buttons are found by their text: a role query walks the 1,176 cells of the seven grids and timed out under load.
    const button = await screen.findByText("Pause search activity", { selector: "button" });
    expect(button).toHaveClass("fi-ss-pause");
    // Under the schedule: after the last grid and the peak section in the page.
    const last = grid("Open my apply tabs");
    expect(last.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(button);
    await waitFor(() => expect(api.pauseSearch).toHaveBeenCalledTimes(1));
    const resume = await screen.findByText("Resume search activity", { selector: "button" });
    expect(screen.getByText(/Search activity is paused since/)).toBeInTheDocument();
    expect(screen.queryByText("Pause search activity", { selector: "button" })).toBeNull();
    fireEvent.click(resume);
    await waitFor(() => expect(api.resumeSearch).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("Pause search activity", { selector: "button" })).toBeInTheDocument();
  });

  it("shows a pause that is already in force", async () => {
    const { Screen } = setup({ paused: true });
    render(<Screen />, { hash: "#/profile/schedule" });
    expect(await screen.findByRole("button", { name: "Resume search activity" })).toBeInTheDocument();
    expect(screen.getByText(/Nothing the schedule runs will start until you resume/)).toBeInTheDocument();
  });
});

describe("what each mission last did, under its grid", () => {
  const run = { id: "r1", started_by: "schedule", started_at: "2026-11-29T03:00:00+00:00", ended_at: null, outcome: "done", summary: "", search_run: null,
    instances: [], progress: null, stopped: null, counts: { seconds: 840, items: 20, page_loads: 55, usd: 0.42, idle: false } };

  it("puts a mission's last run, the page browser's day and a missed hour under its own grid and no other", async () => {
    const { Screen } = setup({ extra: {
      read_boards: { last_run: run, today: { page_browser: { looks: 38, found: 12, would_not_load: 3, let_go: 4, seconds_per_look: 61, busy_seconds: 900, waiting_seconds: 4000 },
        skips: [{ at: "2026-11-29T07:00:00+00:00", why: "the page browser was busy" }] } } as unknown as Partial<Mission>,
    } });
    render(<Screen />, { hash: "#/profile/schedule" });
    const sheet = (await screen.findByRole("group", { name: "Read the employers' boards: hours it runs" })).closest("section") as HTMLElement;
    expect(within(sheet).getByText(/ran 14 min, 20 items, \$0\.42\./)).toBeInTheDocument();
    expect(within(sheet).getByText("Page browser today: 38 looks (12 found, 3 would not load, 4 let go).")).toBeInTheDocument();
    expect(within(sheet).getByText(/Did not run at .*: the page browser was busy/)).toHaveClass("is-skip");
    expect(screen.getAllByText(/Last run/)).toHaveLength(1);
    expect(screen.getAllByText(/Page browser today/)).toHaveLength(1);
  });

  it("shows nothing for a mission with no last run, no day and no missed hour", async () => {
    const { Screen } = setup();
    render(<Screen />, { hash: "#/profile/schedule" });
    await screen.findByRole("group", { name: "Scout the boards: hours it runs" });
    expect(screen.queryByText(/Last run|Page browser today|Did not run/)).toBeNull();
  });
});

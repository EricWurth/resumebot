import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { Profile, ProfileSaved } from "../../api/types/profile";
import { profileOf, site } from "../../state/searchFixtures";
import { createSearchStore, SearchStoreProvider, type SearchApi } from "../../state/searchStore";
import { render, settle } from "../../test-utils";
import { ToastProvider } from "../toast/ToastProvider";
import SearchScreen from "./SearchScreen";

// What the search reads and how sites are read, on screen (docs/PRD.md 30.3a and 30.5d, the owner, 2026-11-21): results per
// search and the search focus on What to look for; the reading limits, the switch-off rules and the websites the browser may
// work on under Where to look. Each shows what the code held before, saves as the next version when it is left, and has no
// most. Made-up data.

function setup() {
  let server = profileOf();
  const api = {
    profile: vi.fn(async () => structuredClone(server)),
    saveProfile: vi.fn(async (part: keyof Profile["versions"], data: unknown): Promise<ProfileSaved> => {
      const version = server.versions[part] + 1;
      server = { ...server, [part]: structuredClone(data), versions: { ...server.versions, [part]: version } };
      return { saved: true, version, profile: structuredClone(server) };
    }),
    profileWhy: vi.fn(),
    profileHistory: vi.fn(async () => ({ kind: "criteria", versions: [] })),
    gatesStopped: vi.fn(async () => ({ stopped: {} })),
    roleTrend: vi.fn(async () => ({ total: 0 })),
    agentReady: vi.fn(async () => ({ ready: true, why: null })),
    sites: vi.fn(async () => ({ sites: [site("a")], job_systems: [], watch_in_play: false })),
    siteRoles: vi.fn(async () => ({ total: 0, items: [] })),
    fitsNone: vi.fn(async () => ({ pursued: { count: 0, items: [] }, this_week: { count: 0, items: [] } })),
  } as unknown as SearchApi;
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

/** Types in a box and leaves it. It does not wait: the test waits for the save, or settles, itself. */
function edit(box: HTMLElement, value: string) {
  fireEvent.focus(box);
  fireEvent.change(box, { target: { value } });
  fireEvent.blur(box);
}

describe("Results per search and Search focus", () => {
  it("show the defaults, and save what is typed as the next version of What to look for", async () => {
    const { Screen, api } = setup();
    render(<Screen />, { hash: "#/profile/criteria" });
    fireEvent.click(await screen.findByRole("button", { name: "Company" }));
    const pane = await screen.findByRole("region", { name: "Company" });
    const results = within(pane).getByLabelText("Results per search");
    const focus = within(pane).getByLabelText("Search focus");
    expect(results).toHaveValue(20);
    expect(focus).toHaveValue("all of the profile's target functions");
    edit(results, "35");
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.saveProfile).mock.calls[0]).toEqual(["criteria", expect.objectContaining({ results_per_search: 35 }), expect.anything(), 3]);
    edit(focus, "  the data roles ");
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.saveProfile).mock.calls[1][1]).toMatchObject({ default_focus: "the data roles", results_per_search: 35 });
  });

  it("save no number under one or that is not whole, and name no most", async () => {
    const { Screen, api } = setup();
    render(<Screen />, { hash: "#/profile/criteria" });
    fireEvent.click(await screen.findByRole("button", { name: "Company" }));
    const pane = await screen.findByRole("region", { name: "Company" });
    // A refused number puts the stored one back by remounting the box, so each try finds it again.
    for (const bad of ["0", "-3", "2.5", ""]) edit(within(pane).getByLabelText("Results per search"), bad);
    await settle();
    expect(api.saveProfile).not.toHaveBeenCalled();
    edit(within(pane).getByLabelText("Results per search"), "90000");
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.saveProfile).mock.calls[0][1]).toMatchObject({ results_per_search: 90000 });
  });
});

describe("How sites are read", () => {
  async function open() {
    const made = setup();
    render(<made.Screen />, { hash: "#/profile/where" });
    fireEvent.click(await screen.findByRole("button", { name: /How sites are read/ }));
    const pane = await screen.findByRole("region", { name: "How sites are read" });
    return { ...made, pane };
  }

  it("shows every limit at the value the code held, each with its unit", async () => {
    const { pane } = await open();
    const shown = (label: string) => (within(pane).getByLabelText(label) as HTMLInputElement).value;
    expect([
      shown("Scan a site again after, in hours"),
      shown("Read a filtered board in full every, in days"),
      shown("Detail pages a site is asked for in a day"),
      shown("Most pages one site read takes"),
      shown("Failed learns allowed"),
      shown("Rounds of learning per site"),
      shown("Look again at a switched-off site after, in days"),
      shown("Switched-off sites looked at again in a day"),
    ]).toEqual(["8", "6.5", "400", "400", "2", "15", "30", "10"]);
    expect(within(pane).getByText(/^Hours\. A site read in your browser/)).toBeInTheDocument();
    expect(within(pane).getByText("No limit: the browser may work on every website.")).toBeInTheDocument();
  });

  it("saves each number as the next version of the settings, the others kept", async () => {
    const { pane, api } = await open();
    edit(within(pane).getByLabelText("Scan a site again after, in hours"), "2");
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.saveProfile).mock.calls[0]).toEqual(["settings", expect.objectContaining({ scan_again_hours: 2, site_read_pages: 400 }), expect.anything(), 1]);
    edit(within(pane).getByLabelText("Read a filtered board in full every, in days"), "3.5");
    edit(within(pane).getByLabelText("Most pages one site read takes"), "999");
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(3));
    expect(vi.mocked(api.saveProfile).mock.calls[2][1]).toMatchObject({ scan_again_hours: 2, full_read_every_days: 3.5, site_read_pages: 999 });
  });

  it("takes no number under one, and a fraction only where days allow it", async () => {
    const { pane, api } = await open();
    for (const bad of ["0", "-1", "", "x"]) edit(within(pane).getByLabelText("Failed learns allowed"), bad);
    edit(within(pane).getByLabelText("Most pages one site read takes"), "1.5");
    await settle();
    expect(api.saveProfile).not.toHaveBeenCalled();
  });

  it("is an editable list of websites for the browser: add, remove, and empty means all", async () => {
    const { pane, api } = await open();
    const add = within(pane).getByLabelText("Add to Websites");
    fireEvent.change(add, { target: { value: "  example.test " } });
    fireEvent.click(within(pane).getByRole("button", { name: "Add" }));
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.saveProfile).mock.calls[0][1]).toMatchObject({ browser_domains: ["example.test"] });
    fireEvent.change(add, { target: { value: "other.test" } });
    fireEvent.keyDown(add, { key: "Enter" });
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.saveProfile).mock.calls[1][1]).toMatchObject({ browser_domains: ["example.test", "other.test"] });
    fireEvent.click(await within(pane).findByRole("button", { name: "Remove example.test" }));
    await waitFor(() => expect(api.saveProfile).toHaveBeenCalledTimes(3));
    expect(vi.mocked(api.saveProfile).mock.calls[2][1]).toMatchObject({ browser_domains: ["other.test"] });
  });
});

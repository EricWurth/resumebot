// The three Hard pass settings that sit on the screen (docs/PRD.md 30.4, the owner, 2026-11-19): the way a posting that states none is taken as, the currency pay is read in, and the close when the employer takes a posting down. Made-up data only.
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { GateSet, Profile, ProfileSaved } from "../../api/types/profile";
import { profileOf } from "../../state/searchFixtures";
import { createSearchStore, SearchStoreProvider, type SearchApi } from "../../state/searchStore";
import { render } from "../../test-utils";
import { ToastProvider } from "../toast/ToastProvider";
import SearchScreen from "./SearchScreen";

type Settings = { assumed_way?: string; pay_currency?: string; close_when_posting_gone?: boolean };

function setup(gates: Partial<GateSet> & Settings = {}, stopped: Record<string, number> = {}) {
  const base = profileOf();
  let server: Profile = { ...base, gates: { ...base.gates, ...gates } as GateSet };
  const api = {
    profile: vi.fn(async () => structuredClone(server)),
    saveProfile: vi.fn(async (part: keyof Profile["versions"], data: unknown): Promise<ProfileSaved> => {
      const version = server.versions[part] + 1;
      server = { ...server, [part]: structuredClone(data), versions: { ...server.versions, [part]: version } };
      return { saved: true, version, profile: structuredClone(server) };
    }),
    profileWhy: vi.fn(),
    profileHistory: vi.fn(async () => ({ kind: "gates", versions: [] })),
    gatesStopped: vi.fn(async () => ({ stopped })),
    roleTrend: vi.fn(async () => ({ total: 0 })),
    agentReady: vi.fn(async () => ({ ready: true, why: null })),
    sites: vi.fn(async () => ({ sites: [], job_systems: [], watch_in_play: false })),
    compExample: vi.fn(async () => {
      throw new Error("no example in this test");
    }),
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
  const saved = (n = 1) => vi.mocked(api.saveProfile).mock.calls[n - 1][1] as GateSet;
  return { api, Screen, saved };
}


const open = async (ui: ReturnType<typeof setup>) => {
  render(<ui.Screen />, { hash: "#/profile/gates" });
  await screen.findByRole("button", { name: "Employers you pass are stopped" });
};
const PLACE = { on: true, remote: { on: true, locations: [] }, hybrid: { on: false, locations: [] }, in_person: { on: false, locations: [] } };
const PAY = { on: true, amount: 90000, against: "maximum" as const, wide_band_ratio: 1.5 };
const savedGates = (ui: ReturnType<typeof setup>) => ui.saved() as GateSet & Settings;

describe("Hard pass settings that were fixed in code", () => {
  it("shows what a posting that states no way of working is treated as: on-site until the owner chooses, and saves the choice", async () => {
    const ui = setup({ location: PLACE });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Work must be remote/ }));
    const select = (await screen.findByLabelText("When a posting doesn't say how it is worked, treat it as")) as HTMLSelectElement;
    expect(select.value).toBe("onsite");
    expect(Array.from(select.options).map((o) => o.value)).toEqual(["onsite", "hybrid", "remote", "unknown"]);
    expect(screen.getByText(/Unknown never passes or fails it/)).toBeInTheDocument();
    fireEvent.change(select, { target: { value: "unknown" } });
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(savedGates(ui).assumed_way).toBe("unknown");
  });

  it("shows the way the owner chose", async () => {
    const ui = setup({ location: PLACE, assumed_way: "hybrid" });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Work must be remote/ }));
    expect(((await screen.findByLabelText("When a posting doesn't say how it is worked, treat it as")) as HTMLSelectElement).value).toBe("hybrid");
  });

  it("shows the currency pay is read in: US dollars until the owner chooses, and saves the choice", async () => {
    const ui = setup({ compensation: PAY });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Pay at least/ }));
    const select = (await screen.findByLabelText("Pay is in")) as HTMLSelectElement;
    expect(select.value).toBe("USD");
    expect(screen.getByText(/Pay in another currency stays as it was posted and is not judged/)).toBeInTheDocument();
    fireEvent.change(select, { target: { value: "EUR" } });
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(savedGates(ui).pay_currency).toBe("EUR");
  });

  it("closes a role when the employer takes the posting down until the owner turns it off, and saves the switch", async () => {
    const ui = setup();
    await open(ui);
    const sw = screen.getByRole("switch", { name: "Close a role when the employer takes the posting down" });
    expect(sw).toHaveAttribute("aria-checked", "true");
    fireEvent.click(sw);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(savedGates(ui).close_when_posting_gone).toBe(false);
  });

  it("shows the switch off when the owner turned it off", async () => {
    const ui = setup({ close_when_posting_gone: false });
    await open(ui);
    expect(screen.getByRole("switch", { name: "Close a role when the employer takes the posting down" })).toHaveAttribute("aria-checked", "false");
  });
});

describe("Search from (docs/PRD.md 28.14)", () => {
  it("shows the two fields blank until the owner fills them, and saves each with the settings part", async () => {
    const ui = setup({ location: PLACE });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Work must be remote/ }));
    const file = (await screen.findByLabelText("WireGuard config file")) as HTMLInputElement;
    const country = screen.getByLabelText("Search from") as HTMLInputElement;
    expect(file.value).toBe("");
    expect(country.value).toBe("");
    fireEvent.change(file, { target: { value: "C:/vpn/mine.conf" } });
    fireEvent.blur(file);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(vi.mocked(ui.api.saveProfile).mock.calls[0][0]).toBe("settings");
    expect(vi.mocked(ui.api.saveProfile).mock.calls[0][1]).toMatchObject({ wireguard_config: "C:/vpn/mine.conf" });
    fireEvent.change(country, { target: { value: "DE" } });
    fireEvent.blur(country);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(vi.mocked(ui.api.saveProfile).mock.calls[1][1]).toMatchObject({ wireguard_config: "C:/vpn/mine.conf", search_from: "DE" });
  });

  it("shows the search engine address blank and saves it with the settings part", async () => {
    const ui = setup({ location: PLACE });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Work must be remote/ }));
    const address = (await screen.findByLabelText("Search engine address")) as HTMLInputElement;
    expect(address.value).toBe("");
    fireEvent.change(address, { target: { value: "http://localhost:8080/search" } });
    fireEvent.blur(address);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(vi.mocked(ui.api.saveProfile).mock.calls[0][0]).toBe("settings");
    expect(vi.mocked(ui.api.saveProfile).mock.calls[0][1]).toMatchObject({ search_engine_url: "http://localhost:8080/search" });
  });
});

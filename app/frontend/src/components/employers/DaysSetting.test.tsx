// The two number-of-days settings that share one shape: how far back a layoff counts as recent, on Employers (docs/PRD.md 21.4),
// and the days of mail read, on Notifications (docs/PRD.md 14). Made-up data only.
import { fireEvent, screen, waitFor } from "@testing-library/react";
import type { ComponentType } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { Profile } from "../../api/types/profile";
import { profileOf } from "../../state/searchFixtures";
import { render } from "../../test-utils";
import MailLookback from "../inbox/MailLookback";
import LayoffWindow from "./LayoffWindow";

function stub() {
  let server = profileOf() as Profile;
  vi.spyOn(api, "profile").mockImplementation(async () => structuredClone(server));
  return vi.spyOn(api, "saveProfile").mockImplementation(async (_part, data, _why, base) => {
    server = { ...server, settings: structuredClone(data) as Profile["settings"], versions: { ...server.versions, settings: base + 1 } };
    return { saved: true, version: base + 1, profile: structuredClone(server) };
  });
}

// A server that refuses a stale base version, as the real one does, and whose Settings version can move behind the screen.
function strictServer() {
  let server = profileOf() as Profile;
  vi.spyOn(api, "profile").mockImplementation(async () => structuredClone(server));
  const save = vi.spyOn(api, "saveProfile").mockImplementation(async (_part, data, _why, base) => {
    if (base !== server.versions.settings) throw new Error("409 stale");
    server = { ...server, settings: structuredClone(data) as Profile["settings"], versions: { ...server.versions, settings: base + 1 } };
    return { saved: true, version: base + 1, profile: structuredClone(server) };
  });
  const moveVersion = () => {
    server = { ...server, versions: { ...server.versions, settings: server.versions.settings + 1 } };
  };
  return { save, moveVersion, version: () => server.versions.settings };
}

afterEach(() => vi.restoreAllMocks());

const USES: { name: string; Screen: ComponentType; label: string; held: number; note: RegExp; key: string; changed: number }[] = [
  { name: "Count a layoff as recent for N days", Screen: LayoffWindow, label: "Count a layoff as recent for", held: 730, note: /A dated layoff newer than this counts as recent/, key: "layoff_window_days", changed: 5000 },
  { name: "Read mail from the last N days", Screen: MailLookback, label: "Read mail from the last", held: 60, note: /How far back your mailbox is read/, key: "email_lookback_days", changed: 365 },
];

describe.each(USES)("$name", ({ Screen, label, held, note, key, changed }) => {
  it("shows the days the profile holds, with a plain line on what it does", async () => {
    stub();
    render(<Screen />);
    expect(await screen.findByLabelText(label)).toHaveValue(held);
    expect(screen.getByText(note)).toBeInTheDocument();
  });

  it("saves a changed number as the next Settings version when the field is left, with no most", async () => {
    const save = stub();
    render(<Screen />);
    const box = await screen.findByLabelText(label);
    fireEvent.change(box, { target: { value: String(changed) } });
    fireEvent.blur(box);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ [key]: changed });
  });

  it("refuses less than one day in words and saves nothing", async () => {
    const save = stub();
    render(<Screen />);
    const box = await screen.findByLabelText(label);
    fireEvent.change(box, { target: { value: "0" } });
    fireEvent.blur(box);
    expect(await screen.findByRole("alert")).toHaveTextContent("at least 1");
    expect(save).not.toHaveBeenCalled();
  });
});

describe("Settings moved after the screen opened", () => {
  it("saves from the newest version, not the one read at mount", async () => {
    const s = strictServer();
    render(<LayoffWindow />);
    const box = await screen.findByLabelText("Count a layoff as recent for");
    const base = s.version();
    s.moveVersion();
    fireEvent.change(box, { target: { value: "400" } });
    fireEvent.blur(box);
    await waitFor(() => expect(s.version()).toBe(base + 2));
    expect(s.save.mock.calls[0][3]).toBe(base + 1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

// The mail tabs skipped when the inbox is read, on Notifications (docs/PRD.md 14). Made-up data only.
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { Profile } from "../../api/types/profile";
import { profileOf } from "../../state/searchFixtures";
import { render } from "../../test-utils";
import MailTabs from "./MailTabs";
import MailLookback from "./MailLookback";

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

describe("Skip these mail tabs", () => {
  it("lists the tabs the profile holds, with a plain line on what it does", async () => {
    stub();
    render(<MailTabs />);
    const list = await screen.findByRole("list", { name: "Mail tabs skipped" });
    expect(list).toHaveTextContent("promotions");
    expect(list).toHaveTextContent("social");
    expect(list).toHaveTextContent("forums");
    expect(screen.getByText(/Some recruiter mail lands in them/)).toBeInTheDocument();
  });

  it("saves the list with a tab added as the next Settings version", async () => {
    const save = stub();
    render(<MailTabs />);
    const box = await screen.findByLabelText("Skip these mail tabs");
    fireEvent.change(box, { target: { value: " Updates " } });
    fireEvent.click(screen.getByRole("button", { name: "Add tab" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][0]).toBe("settings");
    expect(save.mock.calls[0][1]).toMatchObject({ mail_leave_out_tabs: ["promotions", "social", "forums", "updates"] });
  });

  it("saves the list with a tab removed, down to none", async () => {
    const save = stub();
    render(<MailTabs />);
    for (const tab of ["promotions", "social", "forums"]) {
      fireEvent.click(await screen.findByRole("button", { name: `Remove ${tab}` }));
      await waitFor(() => expect(screen.queryByRole("button", { name: `Remove ${tab}` })).not.toBeInTheDocument());
    }
    expect(save).toHaveBeenCalledTimes(3);
    expect(save.mock.calls[2][1]).toMatchObject({ mail_leave_out_tabs: [] });
  });

  it("refuses a tab that is not one plain word, and saves nothing", async () => {
    const save = stub();
    render(<MailTabs />);
    fireEvent.change(await screen.findByLabelText("Skip these mail tabs"), { target: { value: "two words" } });
    fireEvent.click(screen.getByRole("button", { name: "Add tab" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("one word");
    expect(save).not.toHaveBeenCalled();
  });
});

describe("Two boxes on one screen", () => {
  it("a second save after the other box saved sends the newest version and succeeds", async () => {
    const s = strictServer();
    render(
      <>
        <MailLookback />
        <MailTabs />
      </>,
    );
    const days = await screen.findByLabelText("Read mail from the last");
    const base = s.version();
    fireEvent.change(days, { target: { value: "14" } });
    fireEvent.blur(days);
    await waitFor(() => expect(s.version()).toBe(base + 1));
    fireEvent.change(screen.getByLabelText("Skip these mail tabs"), { target: { value: "updates" } });
    fireEvent.click(screen.getByRole("button", { name: "Add tab" }));
    await waitFor(() => expect(s.version()).toBe(base + 2));
    expect(s.save.mock.calls[1][3]).toBe(base + 1);
    expect(s.save.mock.calls[1][1]).toMatchObject({ email_lookback_days: 14 });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

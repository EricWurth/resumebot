import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { makeCard } from "../../state/rowFixtures";
import { fromCard, seatedFirst } from "./model";
import RoleList from "./RoleList";

// Roles Launch opened hold no Ready to Launch seat: they sit in their own group below the seated ones (accuracy plan, 2026-12-12).
// Everything is made up.

const row = (id: string, opened: boolean) =>
  fromCard(makeCard({ id, title: id, status: "ready_to_launch", opened_at: opened ? "2026-12-01T10:00:00Z" : null }), false);

describe("Ready to Launch groups", () => {
  it("keeps a starred role that was also opened among the seated ones: the star holds its seat", () => {
    const starred = fromCard(makeCard({ id: "s", status: "ready_to_launch", favorite: true, opened_at: "2026-12-01T10:00:00Z" }), false);
    expect(starred.openedInLaunch).toBeFalsy();
    expect(seatedFirst([row("o1", true), starred]).map((r) => r.id)).toEqual(["s", "o1"]);
  });

  it("puts the roles Launch opened after the seated ones, each group in the server's order", () => {
    const rows = seatedFirst([row("o1", true), row("a", false), row("o2", true), row("b", false)]);
    expect(rows.map((r) => r.id)).toEqual(["a", "b", "o1", "o2"]);
  });

  it("heads the opened roles with one group line, and prints none when nothing was opened", () => {
    const { unmount } = render(
      <RoleList rows={seatedFirst([row("o1", true), row("a", false), row("o2", true)])} listKey="k" currentId={null} busy={{}} mark="" empty="" onOpen={() => {}} onStar={() => {}} />,
    );
    expect(screen.getAllByText("Opened in Launch")).toHaveLength(1);
    unmount();
    render(<RoleList rows={[row("a", false)]} listKey="k" currentId={null} busy={{}} mark="" empty="" onOpen={() => {}} onStar={() => {}} />);
    expect(screen.queryByText("Opened in Launch")).toBeNull();
  });
});

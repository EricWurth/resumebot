import { screen } from "@testing-library/react";
import { api } from "../../api/client";
import type { ProfileMeasures } from "../../api/types/measures";
import { render } from "../../test-utils";
import RescoreLine from "./RescoreLine";

type Re = NonNullable<ProfileMeasures["rescore"]>;
const pass = (o: Partial<Re> = {}): Re => ({ at: "2026-12-02T01:00:00", trigger: "profile edit", roles: 412, moved: 37, minutes: 6, finished: true, ...o });

function show(rescore: Re | null | Error) {
  vi.spyOn(api, "measureLines").mockImplementation(() =>
    rescore instanceof Error ? Promise.reject(rescore) : Promise.resolve({ screen: "profile", day: "2026-12-02", rescore } as never),
  );
  return render(<RescoreLine />);
}

describe("RescoreLine", () => {
  afterEach(() => vi.restoreAllMocks());

  it("words a profile edit's re-score", async () => {
    const { container } = show(pass());
    expect(await screen.findByText("After your last profile edit, 412 roles were re-scored: 37 moved stage, 6 min.")).toBeInTheDocument();
    expect(container.querySelector(".fi-ss-measure")).not.toBeNull();
  });

  it("words a release's and an ask's re-score", async () => {
    show(pass({ trigger: "release" }));
    expect(await screen.findByText(/^After the release, 412 roles were re-scored/)).toBeInTheDocument();
  });

  it("words an asked re-score", async () => {
    show(pass({ trigger: "owner" }));
    expect(await screen.findByText(/^After you asked, 412 roles were re-scored/)).toBeInTheDocument();
  });

  it("says one role in the singular", async () => {
    show(pass({ roles: 1, moved: 0, minutes: 1 }));
    expect(await screen.findByText("After your last profile edit, 1 role was re-scored: 0 moved stage, 1 min.")).toBeInTheDocument();
  });

  it("says it is still re-scoring when the pass is not finished", async () => {
    show(pass({ finished: false, roles: 0, moved: 0, minutes: null }));
    expect(await screen.findByText("Still re-scoring after your last profile edit.")).toBeInTheDocument();
  });

  it("shows nothing when there is no pass, no roles, or the read fails", async () => {
    for (const a of [null, pass({ roles: 0 }), new Error("down")]) {
      const { container, unmount } = show(a);
      await new Promise((r) => setTimeout(r, 0));
      expect(container.querySelector(".fi-ss-measure")).toBeNull();
      unmount();
      vi.restoreAllMocks();
    }
  });
});

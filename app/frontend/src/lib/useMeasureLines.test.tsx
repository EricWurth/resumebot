import { renderHook, waitFor } from "@testing-library/react";
import { api } from "../api/client";
import { useMeasureLines } from "./useMeasureLines";

describe("useMeasureLines", () => {
  afterEach(() => vi.restoreAllMocks());

  it("returns the parsed answer for its screen", async () => {
    const answer = { screen: "cost", day: "2026-12-02", jobs: null, sessions: null, yield: null };
    const ask = vi.spyOn(api, "measureLines").mockResolvedValue(answer as never);
    const { result } = renderHook(() => useMeasureLines("cost"));
    await waitFor(() => expect(result.current).toEqual(answer));
    expect(ask).toHaveBeenCalledWith("cost");
  });

  it("returns null on a failed read, with no error to show", async () => {
    vi.spyOn(api, "measureLines").mockRejectedValue(new Error("down"));
    const { result } = renderHook(() => useMeasureLines("launch"));
    await new Promise((r) => setTimeout(r, 0));
    expect(result.current).toBeNull();
  });
});

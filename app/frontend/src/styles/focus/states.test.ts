import { describe, expect, it } from "vitest";

// The shared states (toast, loading, error banner, empty lines) are drawn only from the Focus Inbox tokens. Nothing here renders: it reads the stylesheets the app ships.

const raw = (glob: Record<string, string>) => Object.values(glob)[0];
const states = raw(import.meta.glob("./states.css", { query: "?raw", import: "default", eager: true }) as Record<string, string>);


describe("the shared states' style", () => {
  it("names only Focus Inbox tokens: no legacy token, no hard-coded colour", () => {
    const body = states.replace(/\/\*[\s\S]*?\*\//g, "");
    const names = [...body.matchAll(/var\(--([\w-]+)/g)].map((m) => m[1]);
    expect(names.length).toBeGreaterThan(0);
    expect(names.filter((n) => !n.startsWith("fi-"))).toEqual([]);
    expect(body).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
  });
});

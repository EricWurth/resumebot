// Finding 60: a lane that fails fast is started again after restartMs the first time, then after twice that, and so on.
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";
import { startLanes } from "./lanes-local.mjs";

describe("lane restart delay", () => {
  it("the first quick failure restarts after restartMs, the next after twice that", async () => {
    const dir = mkdtempSync(join(tmpdir(), "lanes-restart-"));
    const scout = join(dir, "exit.mjs");
    writeFileSync(scout, "process.exit(1);\n");
    const said = [];
    const settings = { basePort: 59000, scout, data: dir, secrets: dir, instructions: dir, appUrl: "http://127.0.0.1:1", platform: process.platform, passed: {} };
    const running = startLanes(settings, { env: process.env, say: (l) => said.push(l), restartMs: 1000, restartMaxMs: 100_000, stableMs: 60_000 });
    try {
      const end = Date.now() + 30_000;
      const again = () => said.filter((l) => /session-1 ended/.test(l));
      while (again().length < 2 && Date.now() < end) await new Promise((r) => setTimeout(r, 50));
      const lines = again();
      assert.match(lines[0], /starting it again in 1s/);
      assert.match(lines[1], /starting it again in 2s/);
    } finally {
      await running.stop();
      rmSync(dir, { recursive: true, force: true });
    }
  });
});

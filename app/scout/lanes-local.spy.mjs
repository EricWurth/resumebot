// The spy a lanes-local test preloads into a runner (data only: it is the text of a small module, kept apart from the test).
export const SPY = `
import { createRequire } from "node:module";
import { syncBuiltinESMExports } from "node:module";
import { appendFileSync } from "node:fs";
const cp = createRequire(import.meta.url)("node:child_process");
for (const name of ["spawn", "spawnSync"]) {
  const original = cp[name];
  cp[name] = function (file, args, options) {
    if (!Array.isArray(args)) {
      options = args;
      args = [];
    }
    appendFileSync(process.env.SPAWN_SPY, JSON.stringify({ name, file, first: String(args[0] ?? ""), windowsHide: options?.windowsHide ?? null, stdio: options?.stdio ?? null, cwd: options?.cwd ?? null }) + "\\n");
    return original.apply(this, arguments);
  };
}
syncBuiltinESMExports();
`;

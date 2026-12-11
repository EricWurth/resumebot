// Tests for scout.mjs, run natively on Linux, macOS and Windows (`node --test` in this folder, or `dev.py check --runner`). Where
// the platforms differ (file modes, signals) a test asserts what the runner does on the one it runs on: see WINDOWS below.
// Starts the real runner with a fake `claude` that records how it was called, and sends it signed wakes.
// Adapted from another project's planner tests (see app/PROVENANCE.md): the planner and Teacher sessions are gone.

import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { execFileSync, spawn } from "node:child_process";
import { chmodSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { createServer as createHttpServer } from "node:http";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { after, before, describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import { killTree } from "./lanes-local.mjs";

export const HERE = dirname(fileURLToPath(import.meta.url));
export const SECRET = "test-wake-secret";
// Windows has no signals and no file modes. There the runner ends a session with `taskkill /T /F` (the session and everything
// it started, at once, with no request to stop first) and limits a file to its own account with icacls, so the tests of those
// two things assert that instead of SIGTERM, SIGKILL and 0o600.
export const WINDOWS = process.platform === "win32";

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function freePort() {
  return await new Promise((resolve) => {
    const s = createServer().listen(0, () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
  });
}

export let dir, port, runner, mainRun, calls;

// Every runner started here. Each is its own process group (detached; on Windows the tree, by `killTree`, the supervisor's
// own way), so it can be ended with the fake `claude` sessions it started in one go. A test ends its runner that way (`stop` in `runnerFor`) as well as teardown:
//  - a session still writing into `dir` while it was removed made the removal fail now and then with ENOTEMPTY;
//  - a plain SIGTERM to the runner alone let a chain's next session start during the 300 ms the runner takes to exit, and
//    that session, left running, wrote its call into `calls.jsonl` during the NEXT test, after the test had counted the
//    calls it started with (the test that followed an endless chain of sessions found one too many).
export const runners = new Set();
// The fake apps' servers of `runnerFor`. A runner that never came up (its start failed the wait) leaves its app listening, and a
// listening server keeps this file's process from ending: the whole `node --test` then hangs. They are closed with the runners.
export const apps = new Set();
export function endRunner(child) {
  if (WINDOWS) {
    killTree(child);
    return;
  }
  try { process.kill(-child.pid, "SIGKILL"); } catch { try { child.kill("SIGKILL"); } catch { /* already gone */ } }
}
export async function endAll() {
  const exits = [];
  for (const child of runners) {
    exits.push(new Promise((resolve) => (child.exitCode !== null || child.signalCode !== null ? resolve() : child.once("exit", resolve))));
    endRunner(child);
  }
  runners.clear();
  for (const app of apps) { app.close(); app.closeAllConnections(); }
  apps.clear();
  await Promise.race([Promise.all(exits), sleep(5000)]);
}

// The calls recorded so far. A session appends its call in one write, but a read that lands in the middle of that write
// (a call's line holds the whole system prompt, several KB) sees the line cut short and JSON.parse throws; a call counts
// from the read that finds its line closed by the newline.
export function readCalls() {
  if (!existsSync(calls)) return [];
  const text = readFileSync(calls, "utf8");
  return text.slice(0, text.lastIndexOf("\n") + 1).split("\n").filter(Boolean).map((l) => JSON.parse(l));
}

// A wait is for an event (a runner listening, a session starting, a call arriving), and how long that takes depends on how busy this
// machine is: a process can take longer than any fixed number to start when others compete for it. The deadline only ends a wait
// that will never finish, so it is never shorter than WAIT_FLOOR_MS, whatever a call asks (found under load: a runner not
// listening after 8 s failed a test, and its app, left listening, hung the run). What a test asserts about timing it measures
// itself, from the times the app recorded.
export const WAIT_FLOOR_MS = 60_000;
export async function waitFor(predicate, ms = 8000) {
  const end = Date.now() + Math.max(ms, WAIT_FLOOR_MS);
  while (Date.now() < end) {
    if (await predicate()) return;
    await sleep(50);
  }
  assert.fail("timed out waiting");
}

export async function wake(payload, { secret = SECRET, at = port } = {}) {
  const body = JSON.stringify(payload);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signature = createHmac("sha256", secret).update(`${timestamp}.`).update(body).digest("hex");
  return await fetch(`http://127.0.0.1:${at}/wake`, {
    method: "POST",
    headers: { Connection: "close", "Content-Type": "application/json", "X-Webhook-Timestamp": timestamp, "X-Webhook-Signature-V2": signature },
    body,
  });
}

export const arg = (call, flag) => call.argv[call.argv.indexOf(flag) + 1];
// What a session was given as its instructions: the text of the file `--append-system-prompt-file` (a seat: `--system-prompt-file`) names, which the fake
// `claude` copies into its record the moment it starts (the runner deletes the file when the session ends).
export const systemOf = (call) => call.system;
// What every fake `claude` does first about the instructions and the MCP config: notes the files it was given, how they are
// readable (the mode; on Windows, which accounts icacls says have access) and what the instructions hold. A session that was
// given no instructions has `system: null`.
export const SYSTEM_PROBE = `
const argAfter = (flag) => { const at = process.argv.indexOf(flag); return at < 0 ? null : process.argv[at + 1]; };
const systemFile = argAfter("--append-system-prompt-file") || argAfter("--system-prompt-file");
const mcpFile = argAfter("--mcp-config");
const attempt = (f, how) => { try { return how(f); } catch { return null; } };
const system = systemFile && attempt(systemFile, (f) => fs.readFileSync(f, "utf8"));
const access = (f) => f && attempt(f, (g) => process.platform === "win32"
  ? { acl: require("child_process").execFileSync("icacls", [g], { encoding: "utf8" }) }
  : { mode: fs.statSync(g).mode & 0o777 });
const systemAccess = access(systemFile);
const mcpAccess = access(mcpFile);
// A seat's prompt arrives on stdin (-p with no text); only a seat's stdin is read, because any other session's is not closed.
const stdin = process.argv.includes("--system-prompt-file") ? attempt(0, (fd) => fs.readFileSync(fd, "utf8")) : null;
`;
export const SYSTEM_NOTES = "system, systemFile, systemAccess, mcpFile, mcpAccess, stdin";

// The accounts that can reach a file, as a fake `claude` saw it (`systemAccess`, `mcpAccess`): on Windows the names icacls
// lists (with the path in front of the first); elsewhere the mode's group and other bits, which must be empty.
export const accountsOf = ({ acl }, file) => acl.split(/\r?\n/).filter((l) => l.includes(":(")).map((l) => l.slice(0, l.indexOf(":(")).replace(file, "").trim().toLowerCase());
// Windows' own whoami: another one (Git's) may come first on the PATH, and says the name without its domain.
export const ownAccount = () => execFileSync(join(process.env.SystemRoot || "C:\\Windows", "System32", "whoami.exe"), { encoding: "utf8" }).trim().toLowerCase();
export function assertOnlyTheRunnerCanRead(access, file, what) {
  assert.ok(access, `${what}: the session could see it`);
  if (WINDOWS) assert.deepEqual(accountsOf(access, file), [ownAccount()], `${what}: nobody but this account can read it`);
  else assert.equal(access.mode & 0o077, 0, `${what}: nobody but the runner can read it`);
}
export const alive = (pid) => { try { process.kill(pid, 0); return true; } catch (e) { return e.code === "EPERM"; } };
// A session of `fakeClaude` has stopped: the session, and what it started, are gone; where signals exist it also noted the
// request to stop in `fake.term` (on Windows there is no request to note).
export const sessionStopped = (fake) => waitFor(() => (WINDOWS || existsSync(fake.term))
  && existsSync(fake.pids) && readFileSync(fake.pids, "utf8").split("\n").filter(Boolean).every((pid) => !alive(Number(pid))));
// The values after `--allowedTools`, up to the next flag.
export const allowed = (call) => {
  const rest = call.argv.slice(call.argv.indexOf("--allowedTools") + 1);
  const end = rest.findIndex((a) => a.startsWith("--"));
  return end < 0 ? rest : rest.slice(0, end);
};

// What the fake app says the sessions run on (Agent Settings, GET /agent/session-settings): the runner asks at the start of each
// session and reads nothing of the kind from its environment. `settingsWith` changes a part of it for one runner.
export const TEST_SETTINGS = {
  kinds: {
    main: { model: "sonnet-test", effort: "medium" }, titles: { model: "claude-haiku-5-5", effort: "low" },
    parser: { model: "claude-haiku-5-5", effort: "low" }, checker: { model: "claude-haiku-5-5", effort: "low" },
    researcher: { model: "claude-haiku-5-5", effort: "low" }, mail: { model: "claude-haiku-5-5", effort: "low" },
    browser_reader: { model: "sonnet-test", effort: "medium" }, pathfinder: { model: "sonnet-test", effort: "medium" },
  },
  longest_session_minutes: 45, most_steps: 80, browser_session_minutes: null,
};
export const settingsWith = (over = {}) => ({ ...TEST_SETTINGS, ...over, kinds: { ...TEST_SETTINGS.kinds, ...(over.kinds || {}) } });
export const SETTINGS_URL = "/api/v1/agent/session-settings";

// A seat the fake app hands out (`seatReply`): the app's own system text and prompt, the model and effort it names.
export const SEAT = { id: "seat-1", model: "opus-test", effort: "high", label: "Resume for a role", system: "Seat system text.", prompt: "Write the resume." };
// The fake app's answer to a session asking for its seat; anything else is left to the default.
export const seatReply = (url) => (url.endsWith("/api/v1/agent/seat/take") ? { json: { seat: SEAT } } : undefined);

export const search = { mode: "scout", reason: "search_started", project_id: "p-search" };
// A request of its own connection (`Connection: close`) each time: one sent down a connection the runner is closing at that moment
// (its idle timeout) is reset, and the pool does not know it until it tries (found under load: ECONNRESET).
export const health = async (at) => (await fetch(`http://127.0.0.1:${at}/health`, { headers: { Connection: "close" } })).json();
export const ended = (runner) => runner.seen.some((s) => s.body?.state === "ended");
// Whether something the app saw (`seen` in `runnerFor`) was the question "which work waits": by its path, whatever its query.
// How far apart two processes' clocks may read on one machine (see the hold test, which compares three of them).
export const CLOCK_SLACK_MS = 100;
export const askedForWork = (s) => new URL(s.url, "http://app.test").pathname.endsWith("/work");

// A wake with the timestamp and secret of the test's choosing (the `wake` above signs it as the app does).
export async function rawWake(at, { timestamp, body = JSON.stringify(search), secret = SECRET }) {
  const signature = createHmac("sha256", secret).update(`${timestamp}.`).update(body).digest("hex");
  return await fetch(`http://127.0.0.1:${at}/wake`, {
    method: "POST",
    headers: { Connection: "close", "Content-Type": "application/json", "X-Webhook-Timestamp": String(timestamp), "X-Webhook-Signature-V2": signature },
    body,
  });
}

// A fake `claude` of another kind than the one made in `before`. It records its call when it starts, and `body`
// says what it then does; it notes in `<bin>.term` the moment it is asked to stop. All of them end by themselves
// after 30 s, so none outlives a test. Each has a folder of its own (made new, whatever its name), so two can never share
// a file: not the program a runner is running, not the `.term` note a test is waiting for.
export function fakeClaude(name, body) {
  // `.cjs`: the runner starts a .js, .mjs or .cjs file under Node on every system (Windows cannot run a script by its name).
  const bin = join(mkdtempSync(join(dir, `${name}-`)), `${name}.cjs`);
  const term = `${bin}.term`;
  const pids = `${bin}.pids`;
  writeFileSync(
    bin,
    `#!/usr/bin/env node
const fs = require("fs");
${SYSTEM_PROBE}
// Its own process id and a process it started (a session's tools): the runner ends both, the whole tree on Windows and the
// session's process group elsewhere.
const pids = [process.pid];
pids.push(require("child_process").spawn(process.execPath, ["-e", "setTimeout(() => {}, 30000)"], { stdio: "ignore", windowsHide: true }).pid);
fs.writeFileSync(${JSON.stringify(pids)}, pids.join("\\n"));
fs.appendFileSync(${JSON.stringify(calls)}, JSON.stringify({ argv: process.argv.slice(2), start: Date.now(), cache: process.env.DISABLE_PROMPT_CACHING || null, ${SYSTEM_NOTES} }) + "\\n");
const noteTerm = () => fs.appendFileSync(${JSON.stringify(term)}, "term\\n");
setTimeout(() => process.exit(0), 30000);
${body}
`,
  );
  chmodSync(bin, 0o755);
  return { bin, term, pids };
}
// Takes its time, and ends when asked to.
export const sleepy = (name) => fakeClaude(name, `process.on("SIGTERM", () => { noteTerm(); process.exit(143); }); setInterval(() => {}, 1000);`);
// Takes its time, and does not end when asked to: only a kill ends it.
export const stubborn = (name) => fakeClaude(name, `process.on("SIGTERM", noteTerm); setInterval(() => {}, 1000);`);
export const failing = (name) => fakeClaude(name, `console.error("boom"); process.exit(1);`);
export const garbling = (name) => fakeClaude(name, `console.log("not what a finished session prints"); process.exit(0);`);
// Ends the moment it starts, as a session that went well: for tests of what the runner does around a session, which need
// no wait for Claude. Made once, on first use.
export let finishingBin;
export const finishing = () => (finishingBin ??= fakeClaude("claude-finishing", `console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "done" })); process.exit(0);`).bin);

// The folders a runner is given. Its working folder is one of its own, made empty; a runner on Windows must be given a working
// folder that is empty and a Claude folder of its own, and refuses to start without them (the owner's own Claude folder is never
// a lane's).
export function folders(own) {
  // A working folder of the runner's own on every system: a runner with a Claude folder moves whatever its working folder
  // holds out of it, and the tests' shared folder holds the fakes, the secrets and the instructions.
  mkdirSync(join(own, "work"));
  if (!WINDOWS) return { SCOUT_WORKDIR: join(own, "work") };
  return { SCOUT_WORKDIR: join(own, "work"), SCOUT_CLAUDE_CONFIG_DIR: join(own, "claude") };
}

// A runner of its own (every runner here is the real scout.mjs): the common settings, with `env` on top, started and
// waited for until it says it is listening (its first line says `scout (lane any) listening`, so the wait is for
// `listening on :`). A setting given as undefined is left out. A runner that is meant to stop at once (a port that is
// taken) is started with `listening: false` and not waited for.
// Its log and its MCP config are in a folder made new for it (`mkdtempSync`), never named by the tag alone: a tag used
// twice would otherwise read the first runner's "listening" line as the second's, and share one config file.
// A port found free by `freePort` can be taken by another process between that and the runner's bind (the machine hands the same
// ports to the outgoing connections of every process on it; found under load: a runner said "cannot listen" and the wait for
// "listening" ran out). With `retryTaken` that one outcome gives null, for the caller to choose another port; without it, it fails
// at once with the runner's own words.
export async function launch(tag, env = {}, { listening = true, retryTaken = false } = {}) {
  const own = mkdtempSync(join(dir, `${tag}-`));
  const logFile = join(own, "runs.log");
  const mcpConfig = join(own, "mcp.json");
  // A runner told no app address would use the live app's default (8430) and send it real heartbeats and settings asks: the
  // tests' default is a port nothing listens on, and the machine's own address settings never reach a runner.
  const base = { ...process.env };
  delete base.RESUMEBOT_API_URL;
  const child = spawn(process.execPath, [join(HERE, "scout.mjs")], {
    env: {
      ...base, RESUMEBOT_MCP_URL: "http://127.0.0.1:9/mcp", SCOUT_CHECK_IN_MIN: "20000",
      SCOUT_SECRETS_DIR: join(dir, "secrets"), SCOUT_INSTRUCTIONS_DIR: join(dir, "instructions"),
      SCOUT_MCP_CONFIG: mcpConfig, SCOUT_CLAUDE_BIN: join(dir, "claude.cjs"), ...folders(own),
      SCOUT_LOG: logFile, SCOUT_ENDED_REPORT_WAIT_SEC: "0.02", ...env,
    },
    stdio: "ignore",
    detached: !WINDOWS,
    windowsHide: true,
  });
  runners.add(child);
  if (listening) {
    const said = () => (existsSync(logFile) ? readFileSync(logFile, "utf8") : "");
    await waitFor(() => /listening on :|cannot listen on/.test(said())).catch((e) => {
      e.message = `${e.message} for ${tag} to listen; its log: ${JSON.stringify(said())}; exit ${child.exitCode}`;
      throw e;
    });
    if (/cannot listen on/.test(said())) {
      if (retryTaken) {
        runners.delete(child);
        endRunner(child);
        return null;
      }
      assert.fail(said());
    }
  }
  return { child, mcpConfig, log: () => (existsSync(logFile) ? readFileSync(logFile, "utf8") : "") };
}

// A runner against a fake app. The app answers the work question from `answers` (an array, then nothing; or a function
// of the question's number), and everything else with {ok: true} unless `reply(url, body)` returns {status?, json}.
// A session takes two answers (one when it starts, one for the chain after it); `delayMs` holds back each work answer.
// `seen` is everything the app was sent, each with the time it arrived (`at`). The work question carries a query
// (the runner asks `?only=any`): it is the path that says it is the work question.
export async function runnerFor(tag, answers, extraEnv = {}, { reply, delayMs = 0, settingsDelayMs = 0, settings = TEST_SETTINGS, workDown = false } = {}) {
  const seen = [];
  const asksForSettings = [];
  let asked = 0;
  const app = createHttpServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", async () => {
      const text = Buffer.concat(chunks).toString("utf8");
      const body = text ? JSON.parse(text) : null;
      if (req.url === SETTINGS_URL) {
        // Asked at the start of every session; kept out of `seen`, which is what the runner told the app.
        asksForSettings.push({ auth: req.headers.authorization });
        if (settingsDelayMs) await sleep(settingsDelayMs);
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify(settings));
        return;
      }
      seen.push({ method: req.method, url: req.url, auth: req.headers.authorization, body, at: Date.now() });
      const isWork = askedForWork({ url: req.url });
      const n = isWork ? asked++ : 0;
      if (isWork && delayMs) await sleep(delayMs);
      if (isWork && workDown) {
        // The app is reachable (it said what the sessions run on) but cannot say what waits.
        res.writeHead(503, { "Content-Type": "application/json" });
        res.end("{}");
        return;
      }
      const answer = isWork
        ? { json: ((a) => (a && typeof a === "object" ? a : { next: a ?? null }))(typeof answers === "function" ? answers(n) : answers[n]) }
        : (reply?.(req.url, body) ?? { json: { ok: true } });
      res.writeHead(answer.status ?? 200, { "Content-Type": "application/json" });
      res.end(JSON.stringify(answer.json ?? {}));
    });
  });
  await new Promise((resolve) => app.listen(0, "127.0.0.1", resolve));
  apps.add(app);
  let at, started;
  for (let attempt = 1; !started; attempt++) {
    at = await freePort();
    started = await launch(tag, {
      SCOUT_PORT: String(at), RESUMEBOT_MCP_URL: `http://127.0.0.1:${app.address().port}/mcp`, ...extraEnv,
    }, { retryTaken: attempt < 10 });
  }
  return {
    seen, asksForSettings, at, child: started.child, log: started.log, mcpConfig: started.mcpConfig,
    works: () => seen.filter(askedForWork).length,
    appPort: app.address().port,
    stop: () => { endRunner(started.child); app.close(); apps.delete(app); },
  };
}

before(async () => {
  dir = mkdtempSync(join(tmpdir(), "scout-test-"));
  calls = join(dir, "calls.jsonl");
  mkdirSync(join(dir, "secrets"));
  for (const [name, value] of [["claude-oauth-token", "tok"], ["agent-token", "ptok"], ["wake-secret", SECRET]]) {
    writeFileSync(join(dir, "secrets", name), value);
  }
  cpSync(join(HERE, "..", "instructions"), join(dir, "instructions"), { recursive: true });
  // A fake `claude`: records its arguments, takes a moment (so overlap would show), and answers like one.
  const fake = join(dir, "claude.cjs");
  writeFileSync(
    fake,
    `#!/usr/bin/env node
const fs = require("fs");
const start = Date.now();
${SYSTEM_PROBE}
setTimeout(() => {
  fs.appendFileSync(${JSON.stringify(calls)}, JSON.stringify({ argv: process.argv.slice(2), start, end: Date.now(),
    ${SYSTEM_NOTES}, hasToken: !!process.env.CLAUDE_CODE_OAUTH_TOKEN, apiKey: process.env.ANTHROPIC_API_KEY || null,
    mcpOutputTokens: process.env.MAX_MCP_OUTPUT_TOKENS || null,
    httpsProxy: process.env.HTTPS_PROXY || null, httpProxy: process.env.HTTP_PROXY || null, noProxy: process.env.NO_PROXY || null,
    otel: Object.fromEntries(["CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_LOGS_EXPORTER", "OTEL_METRICS_EXPORTER", "OTEL_TRACES_EXPORTER",
      "OTEL_EXPORTER_OTLP_PROTOCOL", "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_LOGS_EXPORT_INTERVAL", "OTEL_RESOURCE_ATTRIBUTES", "NO_PROXY",
      "no_proxy", "OTEL_LOG_USER_PROMPTS", "OTEL_EXPORTER_OTLP_HEADERS", "DISABLE_TELEMETRY", "DISABLE_ERROR_REPORTING"]
      .map((k) => [k, process.env[k] ?? null])) }) + "\\n");
  console.log(JSON.stringify({ num_turns: 2, is_error: false, result: "done" }));
}, 400);
`,
  );
  chmodSync(fake, 0o755);
  // An app that answers the session settings (most steps 17, a minute a session) and nothing else: no work, no heartbeat.
  const mainApp = createHttpServer((req, res) => {
    req.resume();
    res.writeHead(req.url === SETTINGS_URL ? 200 : 503, { "Content-Type": "application/json" });
    res.end(JSON.stringify(req.url === SETTINGS_URL ? settingsWith({ most_steps: 17, longest_session_minutes: 1 }) : {}));
  });
  await new Promise((resolve) => mainApp.listen(0, "127.0.0.1", resolve));
  apps.add(mainApp);
  for (let attempt = 1; !mainRun; attempt++) {
    port = await freePort();
    mainRun = await launch("main", {
      ANTHROPIC_API_KEY: "must-not-reach-claude",
      SCOUT_PORT: String(port),
      RESUMEBOT_MCP_URL: `http://127.0.0.1:${mainApp.address().port}/mcp`, // a refused heartbeat must not matter
      SCOUT_CLAUDE_BIN: fake,
    }, { retryTaken: attempt < 10 });
  }
  runner = mainRun.child;
});

after(async () => {
  await endAll();
  // The retries cover a straggler's last write landing as the folder is emptied.
  // Best effort: Windows can hold a just-ended test's files for seconds under load, and a folder left in the temp directory is no
  // reason to fail a file whose tests passed.
  try { rmSync(dir, { recursive: true, force: true, maxRetries: 20, retryDelay: 200 }); } catch (e) { console.warn(`left ${dir}: ${e.message}`); }
});


// A fake `claude` whose session ends as Claude Code 2.1.197 ends one that is out of usage: a result object with
// `is_error` true and Claude's words in `result`, exit 1.
export const limited = (name, text = "You've hit your session limit · resets 3pm (America/Los_Angeles)") =>
  fakeClaude(name, `console.log(JSON.stringify({ type: "result", subtype: "success", is_error: true, api_error_status: 429, num_turns: 1, result: ${JSON.stringify(text)} })); process.exit(1);`);

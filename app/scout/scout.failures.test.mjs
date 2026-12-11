// Tests for scout.mjs, part of what was one file: see scout.test-support.mjs for the runner they share and its helpers.

import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { join } from "node:path";
import { killTree } from "./lanes-local.mjs";
import { describe, it, before, after } from "node:test";
import { WINDOWS, sleep, dir, endRunner, readCalls, waitFor, wake, arg, alive, sessionStopped, settingsWith, search, health, ended, rawWake, fakeClaude, sleepy, stubborn, failing, garbling, finishing, launch, runnerFor, limited, port, runner, calls } from "./scout.test-support.mjs";

describe("a session that goes wrong", () => {
  it("is stopped at the run limit, and starts no chain of more sessions", async () => {
    const fake = sleepy("claude-limit");
    const r = await runnerFor("limit", () => "search", { SCOUT_CLAUDE_BIN: fake.bin }, { settings: settingsWith({ longest_session_minutes: 0.02 }) });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
      assert.equal((await health(r.at)).running, true, "/health says a session is running");
      await waitFor(() => r.log().includes("run timed out after"));
      await sessionStopped(fake);
      await waitFor(() => ended(r));
      assert.match(r.log(), /TIMED OUT/, "the log says why it ended, not only exit=null");
      assert.match(r.log(), /starts no chain/);
      await waitFor(async () => (await health(r.at)).running === false);
      await sleep(300);
      assert.equal(readCalls().length, before + 1);
      assert.equal(r.works(), 1, "the app was not asked for more work after a failed session");
    } finally {
      r.stop();
    }
  });

  it("is killed when it ignores the request to stop (on Windows: killed with all it started, at once), so the runner is not stuck running", async () => {
    const fake = stubborn("claude-stubborn");
    const r = await runnerFor("stubborn", () => "search", { SCOUT_CLAUDE_BIN: fake.bin }, { settings: settingsWith({ longest_session_minutes: 0.01 }) });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
      if (WINDOWS) {
        // No request to stop to ignore: the session and what it started are ended at once, so nothing is left to be killed later.
        await sessionStopped(fake);
        await waitFor(() => ended(r));
        assert.match(r.log(), /exit=1\b/);
        assert.doesNotMatch(r.log(), /did not stop on SIGTERM/);
      } else {
        await waitFor(() => existsSync(fake.term));
        assert.equal((await health(r.at)).running, true, "still running: it ignored SIGTERM");
        await waitFor(() => r.log().includes("did not stop on SIGTERM; killing it"), 15000);
        await waitFor(() => ended(r));
        assert.match(r.log(), /signal=SIGKILL/);
      }
      await waitFor(async () => (await health(r.at)).running === false);
    } finally {
      r.stop();
    }
  });

  // Off Windows a session is a process group of its own, so it no longer hears what the runner hears: the runner must end it.
  // Windows has no signals to send a runner (ending it is outright, and its job object ends the session), so these run elsewhere.
  const NO_SIGNALS = WINDOWS && "Windows has no signals: a runner is ended outright and its job object ends the session";
  const gone = (fake) => existsSync(fake.pids) && readFileSync(fake.pids, "utf8").split("\n").filter(Boolean).every((pid) => !alive(Number(pid)));

  it("ends its session and what it started when it is told to stop, even a session that ignores the request", { skip: NO_SIGNALS }, async () => {
    const fake = stubborn("claude-stubborn-stop");
    const r = await runnerFor("stubborn-stop", () => "search", { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1 && existsSync(fake.pids));
      const over = new Promise((resolve) => r.child.once("exit", resolve));
      r.child.kill("SIGTERM");
      await over;
      // The fake ends by itself only after 30 s: gone within 5 means the runner killed it on its way out.
      await waitFor(() => gone(fake), 5000, "the session and its child to be gone");
    } finally {
      r.stop();
    }
  });

  it("ends its session and what it started on a hang-up (a closed Terminal)", { skip: NO_SIGNALS }, async () => {
    const fake = sleepy("claude-hangup");
    const r = await runnerFor("hangup", () => "search", { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1 && existsSync(fake.pids));
      const over = new Promise((resolve) => r.child.once("exit", resolve));
      r.child.kill("SIGHUP");
      assert.equal(await over, 0, "the runner stopped as it does on SIGTERM, not by the hang-up's default");
      await waitFor(() => existsSync(fake.term) && gone(fake), 5000, "the session asked to stop, and it and its child gone");
    } finally {
      r.stop();
    }
  });

  for (const [what, make] of [["exits with an error", failing], ["prints something that is not a result", garbling]]) {
    it(`that ${what} is logged as failed and starts no chain of more sessions`, async () => {
      const fake = make(`claude-bad-${what.split(" ")[0]}`);
      const r = await runnerFor(`bad-${what.split(" ")[0]}`, () => "search", { SCOUT_CLAUDE_BIN: fake.bin });
      try {
        const before = readCalls().length;
        await wake(search, { at: r.at });
        await waitFor(() => ended(r));
        assert.match(r.log(), /run end .*(exit=1|out_len=)/);
        assert.match(r.log(), /run failed; it starts no chain/);
        await waitFor(async () => (await health(r.at)).running === false);
        await sleep(300);
        assert.equal(readCalls().length, before + 1);
        assert.equal(r.works(), 1);
      } finally {
        r.stop();
      }
    });
  }

  it("does not take the runner down when a session cannot start, and keeps taking wakes", async () => {
    // The scout's instruction file is not in the image (and the app can't give it): that run fails, the runner does not.
    mkdirSync(join(dir, "no-instructions"));
    const r = await runnerFor("noinstr", () => "search", { SCOUT_INSTRUCTIONS_DIR: join(dir, "no-instructions") });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => r.log().includes("run failed:"));
      await waitFor(async () => (await health(r.at)).running === false);
      await wake({ ...search, project_id: "again" }, { at: r.at });
      await waitFor(() => r.log().split("run failed:").length === 3);
      assert.equal((await health(r.at)).ok, true, "still up after two failed runs");
    } finally {
      r.stop();
    }
  });

  it("goes on to the wake that came in during a run that found nothing waiting", async () => {
    // The first answer is slow and says nothing waits; a second wake lands in that time and must not be forgotten.
    const r = await runnerFor("drain", [null, "search", null], {}, { delayMs: 300 });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await wake({ ...search, project_id: "second" }, { at: r.at });
      await waitFor(() => readCalls().length === before + 1, 12000);
      assert.match(arg(readCalls()[before], "-p"), /follow-up: wake search_started project second/);
    } finally {
      r.stop();
    }
  });

  it("keeps the folded follow-up's reason short however many wakes come in during a run", async () => {
    const r = await runnerFor("fold", ["search", "search", null]);
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => r.log().includes("run start"));
      await Promise.all(Array.from({ length: 80 }, (_, i) => wake({ ...search, project_id: `a-project-id-of-some-length-${i}` }, { at: r.at })));
      await waitFor(() => readCalls().length === before + 2, 12000);
      const prompt = arg(readCalls()[before + 1], "-p");
      assert.match(prompt, /follow-up/);
      assert.ok(prompt.length < 1500, `the follow-up's prompt is ${prompt.length} characters`);
    } finally {
      r.stop();
    }
  });

  it("stops the session and exits when told to stop (SIGTERM)", async () => {
    const fake = sleepy("claude-signal");
    const r = await runnerFor("signal", () => "search", { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
      const gone = new Promise((resolve) => r.child.once("exit", resolve));
      killTree(r.child); // how a lane is stopped: SIGTERM; on Windows the runner and all it started
      await Promise.race([gone, sleep(5000).then(() => assert.fail("the runner did not exit"))]);
      await sessionStopped(fake);
    } finally {
      r.stop();
    }
  });
});

// A session that ends at the Claude subscription's usage limit says so to the app, with the time it lifts, so the app can
// wait for it (a research that hits it picks up in the next window, not the next night). The words are Claude Code's own,
// read from the CLI this image pins; the fake `claude` prints them as the CLI does: a result with is_error, exit 1.
describe("a session that ends at Claude's usage limit", () => {
  // A time as the CLI words it (a time of day and the zone's name, or a date and time when it is more than a day off). The
  // zone named has no daylight time, so the words have one reading in every hour of the year: worded in the machine's zone,
  // a time in the hour that repeats when the clocks go back means two instants, and the runner rightly takes the first. Its
  // half-hour offset is no machine's own, so only reading the zone the words name gives the instant.
  const ZONE = "Asia/Kolkata";
  const wording = (at, withDate = false) => {
    const parts = { ...(withDate ? { month: "short", day: "numeric" } : {}), hour: "numeric", minute: "2-digit", hour12: true, timeZone: ZONE };
    const text = at.toLocaleString("en-US", parts).replace(":00", "");
    return `${text.replace(/\s([AP]M)/i, (_d, p) => p.toLowerCase())} (${ZONE})`;
  };
  const inMinutes = (n) => new Date(Math.ceil((Date.now() + n * 60_000) / 60_000) * 60_000);
  const sessionSaying = (name, result, over = {}) => fakeClaude(
    name, `console.log(${JSON.stringify(JSON.stringify({ type: "result", is_error: true, api_error_status: 429, num_turns: 1, result, ...over }))}); process.exit(1);`);

  async function endOf(tag, result, over) {
    const fake = sessionSaying(`claude-limit-${tag}`, result, over);
    const r = await runnerFor(`usage-${tag}`, () => "analysis", { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-1" }, { at: r.at });
      await waitFor(() => ended(r));
      await sleep(300);
      assert.equal(readCalls().length, before + 1, "a session that failed starts no chain");
      assert.equal(r.works(), 1, "and the app is not asked for more work after it");
      return { ended: r.seen.find((s) => s.body?.state === "ended").body, log: r.log() };
    } finally {
      r.stop();
    }
  }

  it("tells the app the limit and the time it lifts, from a time of day", async () => {
    const at = inMinutes(150);
    const { ended: body, log } = await endOf("clock", `You've hit your session limit · resets ${wording(at)}`);
    assert.equal(body.limit.resets_at, at.toISOString());
    assert.match(body.limit.text, /hit your session limit/);
    assert.match(body.session_id, /^analyst-/);
    assert.match(log, /analyst run ended at Claude's usage limit; it lifts at /);
  });

  it("is not a usage limit when the service is only limiting requests for a moment", async () => {
    const moment = await endOf("moment", "Server is temporarily limiting requests (not your usage limit) · try again");
    assert.equal("limit" in moment.ended, false);
  });

});

describe("when the app can't be reached", () => {
  it("a scheduled check-in starts no session, but a wake that says a search started still does", async () => {
    const r = await runnerFor("checkin", () => "search", { SCOUT_CHECK_IN_MIN: "0.01" }, { workDown: true });
    try {
      const before = readCalls().length;
      await waitFor(() => r.log().includes("nothing waiting (scheduled check-in)"));
      assert.match(r.log(), /the app can't be reached; no session for: scheduled check-in/);
      assert.doesNotMatch(r.log(), /run start/);
      assert.equal(readCalls().length, before);
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
    } finally {
      r.stop();
    }
  });
});

describe("who may wake the runner", () => {
  const now = () => Math.floor(Date.now() / 1000);
  const ignored = JSON.stringify({ mode: "other", reason: "x", project_id: "p" });

  it("refuses a wake signed more than five minutes ago, and takes one signed a minute ago", async () => {
    assert.equal((await rawWake(port, { timestamp: now() - 400, body: ignored })).status, 401);
    assert.equal((await rawWake(port, { timestamp: now() + 400, body: ignored })).status, 401);
    assert.equal((await rawWake(port, { timestamp: now() - 60, body: ignored })).status, 202);
  });

  it("refuses a wake whose timestamp is not a number, even when the signature covers it", async () => {
    for (const timestamp of ["NaN", "soon", "0x"]) {
      assert.equal((await rawWake(port, { timestamp, body: ignored })).status, 401, timestamp);
    }
  });

  it("refuses a body over the size limit", async () => {
    const big = JSON.stringify({ mode: "scout", reason: "x".repeat(70 * 1024), project_id: "p" });
    assert.equal((await rawWake(port, { timestamp: now(), body: big })).status, 413);
    assert.equal((await health(port)).ok, true);
  });

  it("answers 401, and stays up, when the wake secret can't be read", async () => {
    mkdirSync(join(dir, "secrets-no-wake"));
    for (const name of ["claude-oauth-token", "agent-token"]) writeFileSync(join(dir, "secrets-no-wake", name), "x");
    const r = await runnerFor("nowake", [], { SCOUT_SECRETS_DIR: join(dir, "secrets-no-wake") });
    try {
      assert.equal((await wake(search, { at: r.at })).status, 401);
      assert.match(r.log(), /wake could not be checked/);
      assert.equal((await health(r.at)).ok, true);
    } finally {
      r.stop();
    }
  });
});

describe("the runner's settings", () => {
  it("listens on 8651 unless told otherwise: the port the app's wake address names", async () => {
    // The test must not need 8651 to be free: on a computer where the app is running its own runner holds it. So the port is held here (when
    // nobody does) and the runner, which then cannot listen, says which port it tried and stops.
    const held = createServer();
    const mine = await new Promise((resolve) => { held.once("error", () => resolve(false)); held.listen({ port: 8651, ...(WINDOWS ? { host: "127.0.0.1" } : {}) }, () => resolve(true)); }); // where the runner listens
    const r = await launch("defaultport", { SCOUT_PORT: undefined, RESUMEBOT_MCP_URL: "http://127.0.0.1:9/mcp" }, { listening: false });
    try {
      const code = await new Promise((resolve) => (r.child.exitCode !== null ? resolve(r.child.exitCode) : r.child.once("exit", resolve)));
      assert.equal(code, 1);
      assert.match(r.log(), /cannot listen on .*:8651: /);
      assert.doesNotMatch(r.log(), /listening on/);
    } finally {
      endRunner(r.child);
      if (mine) held.close();
    }
  });

  it("falls back to its defaults for a setting that is not a number, not to a timer of a millisecond", async () => {
    const r = await runnerFor("nan", [], {
      SCOUT_CHECK_IN_MIN: "soon", SCOUT_PRESENCE_SEC: "often", SCOUT_HEARTBEAT_SEC: "often",
    });
    try {
      assert.match(r.log(), /check-in every 2 min/);
      await sleep(500);
      assert.deepEqual(r.seen.filter((s) => s.body?.state === "idle"), [], "no stream of idle pings");
      assert.equal(r.works(), 0, "no stream of check-ins asking the app for work");
    } finally {
      r.stop();
    }
  });
});

describe("Claude's usage limit", () => {
  it("is told to the app when a session ends on it, in Claude's words, and starts no chain of more sessions", async () => {
    const fake = limited("claude-limit-hit");
    const r = await runnerFor("usage", () => "search", { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      const end = r.seen.find((s) => s.body?.state === "ended");
      assert.equal(end.body.usage_limit, "You've hit your session limit · resets 3pm (America/Los_Angeles)");
      assert.match(end.body.session_id, /^scout-/);
      assert.match(r.log(), /run stopped: Claude's usage limit/);
      assert.match(r.log(), /run failed; it starts no chain/);
      await waitFor(async () => (await health(r.at)).running === false);
      await sleep(300);
      assert.equal(readCalls().length, before + 1);
      assert.equal(r.works(), 1, "the app was not asked for more work");
    } finally {
      r.stop();
    }
  });

  for (const [what, make, expected] of [
    ["the weekly limit", (name) => limited(name, "You've hit your weekly limit · resets Mon 9am"), "You've hit your weekly limit · resets Mon 9am"],
    ["running out of extra usage", (name) => limited(name, "You're out of extra usage · add funds to continue"), "You're out of extra usage · add funds to continue"],
    ["an older version's words, on the error stream", (name) => fakeClaude(name, `console.error("Claude AI usage limit reached|1760346000"); process.exit(1);`), "usage limit reached|1760346000"],
  ]) {
    it(`is told for ${what}`, async () => {
      const fake = make(`claude-limit-${what.split(" ")[0]}`);
      const r = await runnerFor(`usage-${what.split(" ")[0]}`, () => "titles", { SCOUT_CLAUDE_BIN: fake.bin });
      try {
        await wake(search, { at: r.at });
        await waitFor(() => ended(r));
        assert.equal(r.seen.find((s) => s.body?.state === "ended").body.usage_limit, expected);
      } finally {
        r.stop();
      }
    });
  }

  for (const [what, make] of [
    ["fails for another reason", failing],
    ["is an error of another kind", (name) => limited(name, "API Error: 500 Internal server error")],
    ["finishes well and talks about a limit in its answer", (name) => fakeClaude(name, `console.log(JSON.stringify({ is_error: false, num_turns: 3, result: "The posting says: you've hit your quota; usage limit reached is in its text." })); process.exit(0);`)],
  ]) {
    it(`is not told for a session that ${what}`, async () => {
      const fake = make(`claude-nolimit-${what.split(" ").length}`);
      const r = await runnerFor(`nolimit-${what.split(" ").length}`, () => "search", { SCOUT_CLAUDE_BIN: fake.bin });
      try {
        await wake(search, { at: r.at });
        await waitFor(() => ended(r));
        const end = r.seen.find((s) => s.body?.state === "ended");
        assert.equal(end.body.usage_limit, undefined);
        assert.deepEqual(Object.keys(end.body).sort(), ["lane", "runner", "session_id", "state"]);
        if (what.startsWith("finishes well")) assert.doesNotMatch(r.log(), /usage limit/, "and says nothing of a limit in its log");
      } finally {
        r.stop();
      }
    });
  }
});

describe("a night that takes hundreds of sessions", () => {
  it("goes on to the next session at once while the app names work: no pause", async () => {
    // A session takes two answers (one when it starts, one for the chain after it): four sessions, then nothing waits.
    // A wake starts the first, and no check-in comes (a check-in landing mid-chain would be folded in as a follow-up,
    // and under load the chain takes longer than any interval short enough to start it).
    const r = await runnerFor("chain", (n) => (n < 7 ? "analysis" : null), { SCOUT_CLAUDE_BIN: finishing(), SCOUT_CHECK_IN_MIN: "20000" });
    try {
      const before = readCalls().length;
      assert.equal((await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-1" }, { at: r.at })).status, 202);
      await waitFor(() => readCalls().length === before + 4, 15000);
      await waitFor(() => r.seen.filter((s) => s.body?.state === "ended").length === 4);
      const calls = readCalls().slice(before);
      assert.match(arg(calls[0], "-p"), /started by: wake analysis_asked project role-1/);
      for (const call of calls.slice(1)) assert.match(arg(call, "-p"), /started by: more work: analysis/);
      assert.doesNotMatch(r.log(), /sessions in a row/, "no pace to keep");
    } finally {
      r.stop();
    }
  });
});

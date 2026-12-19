// Tests for scout.mjs, part of what was one file: see scout.test-support.mjs for the runner they share and its helpers.

import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it, before, after } from "node:test";
import { HERE, SECRET, sleep, dir, runners, endRunner, readCalls, waitFor, wake, arg, systemOf, alive, allowed, settingsWith, seatReply, search, health, ended, CLOCK_SLACK_MS, askedForWork, fakeClaude, sleepy, failing, finishing, launch, runnerFor, limited, port, runner, mainRun, calls } from "./scout.test-support.mjs";

// The runner is a session of the app's pool (its one lane, `any`): it takes every kind of work, asks the app for it with
// `?only=any`, looks on its check-in (every 2 minutes unless it is told otherwise), says it is up between sessions, names
// itself and its lane in every heartbeat, and is held at Claude's usage limit. Every runner of this file is one.
describe("the runner, a session of the pool", () => {
  // The runner looks for work on its check-in. Here it does so every 0.3 s (2 minutes unless it is told otherwise).
  const quick = { SCOUT_CHECK_IN_MIN: "0.005" };
  const asks = (r) => r.seen.filter(askedForWork);

  it("asks the app for the pool's work (?only=any), with the scout's token, and a runner named session-<n> says which", async () => {
    const r = await runnerFor("pool-ask", [], quick);
    const named = await runnerFor("pool-ask-named", [null], { SCOUT_RUNNER: "session-3" });
    try {
      await waitFor(() => r.works() >= 1);
      const [ask] = asks(r);
      assert.equal(ask.method, "GET");
      assert.equal(ask.url, "/api/v1/agent/work?only=any");
      assert.equal(ask.auth, "Bearer ptok");
      await wake(search, { at: named.at });
      await waitFor(() => named.works() >= 1);
      assert.equal(asks(named)[0].url, "/api/v1/agent/work?only=any&runner=session-3", "the app counts the session's own limit by its name");
    } finally {
      r.stop();
      named.stop();
    }
  });

  it("says there is nothing waiting once, not on every check-in, until there is work again", async () => {
    const r = await runnerFor("pool-quiet", [], quick);
    try {
      await waitFor(() => r.works() >= 4);
      assert.equal(r.log().split("nothing waiting (scheduled check-in)").length, 2, "said once in four check-ins");
    } finally {
      r.stop();
    }
  });

  it("starts an analysis session when the app says analysis: the analyst's own session, instructions, tools and prompt", async () => {
    // The app says analysis for the first ask (the check-in's) and nothing after it (the chain's, and the later check-ins).
    const r = await runnerFor("pool-run", (n) => (n === 0 ? "analysis" : null), { SCOUT_CHECK_IN_MIN: "0.01" });
    try {
      const before = readCalls().length;
      await waitFor(() => readCalls().length === before + 1, 12000);
      const call = readCalls()[before];
      assert.match(systemOf(call), /You are the analyst/);
      assert.deepEqual(allowed(call), ["mcp__jobsearch__jobs_analysis", "mcp__jobsearch__jobs_analysis_submit", "WebSearch", "WebFetch"]);
      assert.equal(
        arg(call, "-p"),
        "This run was started by: scheduled check-in. Call jobs.analysis for the role waiting for research, research it, and send what you found with jobs.analysis_submit. Then stop.",
        "the analyst's prompt: no role id",
      );
      await waitFor(() => ended(r));
      const session = r.seen.find((s) => s.body?.state === "started").body.session_id;
      assert.match(session, /^analyst-[0-9a-f]{12}$/);
      assert.equal(r.seen.find((s) => s.body?.state === "ended").body.session_id, session, "the heartbeats are the session's own");
      for (const state of ["started", "ended"]) {
        assert.equal(r.seen.find((s) => s.body?.state === state).body.lane, "any", `${state}: says which lane, so the app knows it is not the scout's own session`);
      }
    } finally {
      r.stop();
    }
  });

  it("takes a reply naming a kind it has no session for as nothing waiting, and says so once", async () => {
    const r = await runnerFor("pool-other", () => "dragons", quick);
    try {
      const before = readCalls().length;
      await waitFor(() => r.works() >= 3);
      assert.equal(readCalls().length, before, "no session started");
      assert.equal(r.log().split("the app named dragons work for the any lane").length - 1, 1, "said once, not at every check-in");
    } finally {
      r.stop();
    }
  });

  it("names itself in every heartbeat of a session: SCOUT_RUNNER, so two runners are two runners", async () => {
    // A session of half a second, with a heartbeat every tenth of one: started, alive, ended.
    const fake = fakeClaude("claude-lane-field", `setTimeout(() => { console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "done" })); process.exit(0); }, 450);`);
    const r = await runnerFor("pool-named", (n) => (n === 0 ? "analysis" : null), {
      SCOUT_RUNNER: "analysis-2", SCOUT_CHECK_IN_MIN: "0.01", SCOUT_PRESENCE_SEC: "0.1", SCOUT_CLAUDE_BIN: fake.bin, SCOUT_HEARTBEAT_SEC: "0.1",
    });
    try {
      await waitFor(() => ended(r));
      // A session's own words; the runner's idle word and its report of its start (a named runner says it once) are not.
      const own = r.seen.filter((s) => s.body?.session_id && !["runner-idle", "runner-start"].includes(s.body.session_id));
      assert.ok(own.length >= 2, "started and ended at least");
      const states = new Set(own.map((s) => s.body.state));
      assert.ok(["started", "alive", "ended"].every((state) => states.has(state)), `every state was reported: ${[...states]}`);
      for (const beat of own) assert.deepEqual([beat.body.lane, beat.body.runner], ["any", "analysis-2"], beat.body.state);
      for (const ping of r.seen.filter((s) => s.body?.state === "idle")) assert.equal(ping.body.runner, "analysis-2");
    } finally {
      r.stop();
    }
  });

  it("starts no chain after a session that failed: the next check-in asks again", async () => {
    const fake = failing("claude-pool-failing");
    const r = await runnerFor("pool-fail", () => "analysis", { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_CHECK_IN_MIN: "0.02" });
    try {
      await waitFor(() => asks(r).length >= 2, 12000);
      assert.match(r.log(), /run failed; it starts no chain/);
      const [first, second] = asks(r);
      assert.ok(second.at - first.at >= 1000, `the second ask came with the next check-in, not at once: ${second.at - first.at}ms`);
    } finally {
      r.stop();
    }
  });

  // A session that ends at Claude's usage limit, which lifts a second or two on: the app is told, and the runner then asks
  // it for nothing until the limit lifts. The app names analysis for the first ask (the check-in's, every 0.3 s here) and
  // nothing after that.
  it("is held by Claude's usage limit: it asks for nothing until the limit lifts, then asks again on a check-in", async () => {
    // The older words of the limit: a time after a bar.
    const fake = fakeClaude("claude-pool-hold", `
const lifts = Math.floor(Date.now() / 1000) + 2;
console.log(JSON.stringify({ type: "result", is_error: true, api_error_status: 429, num_turns: 1, result: "Claude AI usage limit reached|" + lifts }));
process.exit(1);`);
    const r = await runnerFor("pool-hold", (n) => (n === 0 ? "analysis" : null), { ...quick, SCOUT_CLAUDE_BIN: fake.bin });
    try {
      await waitFor(() => ended(r));
      const started = r.seen.find((s) => s.body?.state === "started");
      const end = r.seen.find((s) => s.body?.state === "ended");
      const lifts = Date.parse(end.body.limit.resets_at);
      assert.ok(lifts > started.at, "the limit had not lifted when the session started");
      assert.match(end.body.usage_limit, /usage limit reached/, "the app is told");
      // Check-ins keep coming every 0.3 s; the first ask after the session's own is the one after the limit lifts.
      await waitFor(() => r.seen.filter(askedForWork).some((a) => a.at >= lifts), 10000);
      // Three clocks meet here: the fake Claude's (it named the instant), the runner's (it holds until then) and the app's (it
      // stamps each ask). Processes on one machine read the clock a few milliseconds apart (V8 keeps its own on Windows), so the
      // first ask after the hold lifts can be stamped just before `lifts`. A runner that was not held asks a check-in (0.3 s)
      // after it ended, a second or more before `lifts`; only an ask earlier than the slack by that much counts as one.
      assert.deepEqual(r.seen.filter(askedForWork).filter((a) => a.at > started.at && a.at < lifts - CLOCK_SLACK_MS), [], "no ask while the runner was held");
      assert.equal(r.log().split("usage limit: holding until").length - 1, 1, "said once");
      assert.ok(r.log().includes(`usage limit: holding until ${new Date(lifts).toISOString()}`));
    } finally {
      r.stop();
    }
  });

  it("holds the runner for half an hour when the limit's words give no time", async () => {
    const fake = fakeClaude("claude-pool-limit-notime", `console.log(JSON.stringify({ type: "result", is_error: true, api_error_status: 429, num_turns: 1, result: "You've hit your weekly limit" })); process.exit(1);`);
    const r = await runnerFor("pool-hold-notime", () => "analysis", { ...quick, SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await waitFor(() => ended(r));
      const end = r.seen.find((s) => s.body?.state === "ended");
      assert.equal(end.body.limit.resets_at, null);
      const until = Date.parse(/usage limit: holding until (\S+)/.exec(r.log())[1]);
      assert.ok(Math.abs(until - (end.at + 30 * 60_000)) < 5000, `held for half an hour: until ${new Date(until).toISOString()}`);
      await sleep(700); // two check-ins and more
      assert.equal(r.works(), 1, "no ask while held");
      assert.equal(readCalls().length, before + 1);
    } finally {
      r.stop();
    }
  });

  it("takes a wake as it takes a check-in: it asks the app with its filter, starts nothing when nothing waits, and the session when the app names analysis", async () => {
    // The first wake finds nothing waiting; the second finds analysis (and the chain after its session, nothing).
    const r = await runnerFor("pool-wake", (n) => (n === 1 ? "analysis" : null));
    try {
      const before = readCalls().length;
      assert.equal((await wake(search, { at: r.at })).status, 202);
      await waitFor(() => r.works() === 1);
      assert.equal(asks(r)[0].url, "/api/v1/agent/work?only=any", "the wake makes it ask, with its filter");
      await waitFor(async () => (await health(r.at)).running === false);
      assert.match(r.log(), /nothing waiting \(wake search_started project p-search\)/);
      assert.equal(readCalls().length, before, "nothing waited for it: no session");
      assert.equal((await wake(search, { at: r.at, secret: "wrong" })).status, 401, "a bad signature is refused as ever");
      await sleep(200);
      assert.equal(r.works(), 1, "and asks nothing");
      assert.equal((await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-1" }, { at: r.at })).status, 202);
      await waitFor(() => readCalls().length === before + 1, 12000);
      const call = readCalls()[before];
      assert.match(systemOf(call), /You are the analyst/);
      assert.match(arg(call, "-p"), /wake analysis_asked project role-1/);
      assert.ok(asks(r).every((a) => a.url === "/api/v1/agent/work?only=any"), "every ask carries its filter");
      assert.doesNotMatch(r.log(), /wake ignored/);
    } finally {
      r.stop();
    }
  });

  it("says its lane on /health and in its first log line, and checks in every 2 minutes unless told otherwise", async () => {
    const r = await runnerFor("pool-health", [], { SCOUT_CHECK_IN_MIN: undefined });
    const own = await runnerFor("pool-health-own", [], { SCOUT_CHECK_IN_MIN: "5" });
    try {
      assert.deepEqual(await health(r.at), { ok: true, running: false, lane: "any" });
      assert.match(r.log(), /scout \(lane any\) listening on :\d+, check-in every 2 min/, "every 2 minutes, the length of a claim lease: a lost command never strands work longer");
      assert.match(own.log(), /check-in every 5 min/);
      assert.equal((await health(port)).lane, "any", "the shared runner of this file too");
      assert.match(mainRun.log(), /scout \(lane any\) listening on :\d+, check-in every 20000 min/);
    } finally {
      r.stop();
      own.stop();
    }
  });
});

// A runner that names itself (SCOUT_RUNNER, a container of its own: `analysis-1`): the app takes back the role a killed
// session was researching as soon as it knows, so every call a session makes says whose it is, and the runner says once
// that it has started (fix/lanes-stalls).
describe("a runner that names itself", () => {
  const named = { SCOUT_RUNNER: "analysis-1", SCOUT_CHECK_IN_MIN: "0.01" };
  const starts = (r) => r.seen.filter((s) => s.body?.state === "boot");

  it("reports its start once, and names itself and the session in the calls the session makes", async () => {
    const r = await runnerFor("named", (n) => (n === 0 ? "analysis" : null), { ...named, SCOUT_CLAUDE_BIN: finishing() });
    try {
      // Until the session has ended, not only started: the runner reports "started" and only then writes the session's MCP
      // config, so a read that followed the report at once could find the file missing or half written.
      await waitFor(() => starts(r).length === 1 && ended(r));
      const [boot] = starts(r);
      assert.equal(boot.method, "POST");
      assert.equal(boot.url, "/api/v1/agent/heartbeat");
      assert.equal(boot.auth, "Bearer ptok");
      assert.equal(boot.body.runner, "analysis-1");
      assert.match(boot.body.boot, /^[0-9a-f]{8}$/, "a number new on every start, so a session of this start is never taken for an earlier one's");
      assert.ok(!("browser_mode" in boot.body), "no Chrome is named: the browser jobs work in the app's page browser alone");
      const session = r.seen.find((s) => s.body?.state === "started").body.session_id;
      const headers = JSON.parse(readFileSync(r.mcpConfig, "utf8")).mcpServers.jobsearch.headers;
      assert.equal(headers["X-Session-Id"], session, "the id the heartbeats carry");
      assert.equal(headers["X-Runner"], `analysis-1/${boot.body.boot}`);
      assert.equal(starts(r).length, 1, "said once");
    } finally {
      r.stop();
    }
  });

  it("asks again, a few times, when the app is not up yet", async () => {
    let refused = 0;
    const reply = (_url, body) => (body?.state === "boot" && refused++ < 2 ? { status: 503, json: {} } : undefined);
    const r = await runnerFor("named-retry", [], { ...named, SCOUT_START_REPORT_WAIT_SEC: "0.1" }, { reply });
    try {
      await waitFor(() => starts(r).length === 3);
      await sleep(400);
      assert.equal(starts(r).length, 3, "refused twice, then taken: no more");
      assert.match(r.log(), /start report refused: 503/);
    } finally {
      r.stop();
    }
  });

  it("sends neither a start report nor a runner header when it has no name", async () => {
    const r = await runnerFor("unnamed", (n) => (n === 0 ? "analysis" : null),
      { SCOUT_CHECK_IN_MIN: "0.01", SCOUT_CLAUDE_BIN: finishing() });
    try {
      await waitFor(() => r.seen.some((s) => s.body?.state === "ended"));
      assert.equal(starts(r).length, 0);
      const headers = JSON.parse(readFileSync(r.mcpConfig, "utf8")).mcpServers.jobsearch.headers;
      assert.equal(headers["X-Runner"], undefined);
      assert.match(headers["X-Session-Id"], /^analyst-[0-9a-f]{12}$/);
    } finally {
      r.stop();
    }
  });
});

// A hand-out that carries a claim (docs/PRD.md 47, step 1): the app claimed the exact item for this runner with its answer,
// so the session started for it names the claim in its door's headers and in its start report, and its first prompt names
// the item. An answer with no claim (an older app) starts the session as before.
describe("a session started for a claimed item", () => {
  const lane = { SCOUT_CHECK_IN_MIN: "0.01" };

  it("names the claim to its door and in its start report, and the item in its first prompt", async () => {
    const claimed = { next: "analysis", claim: "0d7a1e2c-1111-4222-8333-444455556666", item: { id: "role-1", ids: ["role-1"] } };
    const r = await runnerFor("claimed", (n) => (n === 0 ? claimed : null), lane);
    try {
      await waitFor(() => r.seen.some((s) => s.body?.state === "ended"));
      const started = r.seen.find((s) => s.body?.state === "started");
      assert.equal(started.body.claim, claimed.claim, "the start report names the claim");
      const headers = JSON.parse(readFileSync(r.mcpConfig, "utf8")).mcpServers.jobsearch.headers;
      assert.equal(headers["X-Claim"], claimed.claim, "every call the session makes names it, so its take-next gets that item");
      assert.ok(readCalls().some((c) => /claimed this for you: role-1/.test(arg(c, "-p"))), "the first prompt names the item");
    } finally {
      r.stop();
    }
  });

  it("names no id for a claim that is a summary, which the first call for work may answer with a research", async () => {
    const claimed = { next: "analysis", claim: "0d7a1e2c-1111-4222-8333-444455556666", item: { id: "summary", ids: ["summary"] } };
    const r = await runnerFor("claimed-summary", (n) => (n === 0 ? claimed : null), lane);
    try {
      await waitFor(() => r.seen.some((s) => s.body?.state === "ended"));
      const prompt = readCalls().map((c) => arg(c, "-p")).find((p) => /first call for work returns it/.test(p));
      assert.ok(prompt, "the first prompt still says the first call returns the claim");
      assert.ok(!/claimed this for you: summary/.test(prompt), "no id is named for a claim that is no id");
    } finally {
      r.stop();
    }
  });

  it("starts as before when the answer carries no claim", async () => {
    const r = await runnerFor("unclaimed", (n) => (n === 0 ? "analysis" : null), lane);
    try {
      await waitFor(() => r.seen.some((s) => s.body?.state === "ended"));
      assert.equal(r.seen.find((s) => s.body?.state === "started").body.claim, undefined);
      const headers = JSON.parse(readFileSync(r.mcpConfig, "utf8")).mcpServers.jobsearch.headers;
      assert.equal(headers["X-Claim"], undefined);
    } finally {
      r.stop();
    }
  });
});

// The dispatcher's command (docs/PRD.md 47.1 to 47.3): a signed wake carrying the claim the app made for this runner. The
// runner starts that session without asking the app which work waits; a runner that cannot (a session is going) says 409, so
// the app gives the claim back.
describe("a command from the app's dispatcher", () => {
  const lane = { SCOUT_CHECK_IN_MIN: "20000", SCOUT_RUNNER: "session-1" };
  const command = { mode: "scout", reason: "dispatch", project_id: "0d7a1e2c-1111-4222-8333-444455556666",
    claim: "0d7a1e2c-1111-4222-8333-444455556666", kind: "analysis", item: { id: "role-1", ids: ["role-1"] } };

  it("starts the claimed session without asking the app for work", async () => {
    const r = await runnerFor("command", () => null, lane);
    try {
      assert.equal((await wake(command, { at: r.at })).status, 202);
      await waitFor(() => ended(r));
      const started = r.seen.find((s) => s.body?.state === "started");
      assert.equal(started.body.claim, command.claim, "its start report names the claim");
      assert.equal(JSON.parse(readFileSync(r.mcpConfig, "utf8")).mcpServers.jobsearch.headers["X-Claim"], command.claim);
      assert.ok(readCalls().some((c) => /claimed this for you: role-1/.test(arg(c, "-p"))), "its first prompt names the item");
      const firstAsk = r.seen.findIndex(askedForWork);
      assert.ok(firstAsk === -1 || firstAsk > r.seen.indexOf(started), "no ask for work came before the session started");
    } finally {
      r.stop();
    }
  });

  it("answers 409 while a session is going, so the app takes the claim back, and the session goes on", async () => {
    const r = await runnerFor("command-busy", () => null, lane);
    try {
      assert.equal((await wake(command, { at: r.at })).status, 202);
      await waitFor(() => r.seen.some((s) => s.body?.state === "started"));
      const busy = await wake({ ...command, claim: "11111111-1111-4222-8333-444455556666" }, { at: r.at });
      assert.equal(busy.status, 409);
      assert.deepEqual(await busy.json(), { accepted: false, busy: true });
      await waitFor(() => ended(r));
    } finally {
      r.stop();
    }
  });

  it("refuses one with a wrong signature, as any wake", async () => {
    const r = await runnerFor("command-signed", () => null, lane);
    try {
      assert.equal((await wake(command, { at: r.at, secret: "wrong" })).status, 401);
    } finally {
      r.stop();
    }
  });
});

// The kinds of work the pool takes: every one the runner has a session for. The table is the contract written out again
// here, not read from the runner.
// The name a session of each kind gives itself (its id starts with it).
const SESSION_NAMED = {
  parser: "parser", checker: "checker", gaps: "gaps", search: "scout", titles: "titles",
  analysis: "analyst", researcher: "researcher", coach: "coach", seat: "writer", site: "site",
};
const ALL_KINDS = Object.keys(SESSION_NAMED);
// The ids of the sessions a runner has started, as the app was told.
const startedBy = (r) => r.seen.filter((s) => s.body?.state === "started").map((s) => s.body.session_id);

describe("the pool's kinds of work", () => {
  it("starts a session for each kind of work the app names, and none for a kind it has no session for, whatever the app names", async () => {
    // The app names one kind of work at a time, once: the chain's ask after a session, and the next wake's, find the next.
    const app = { naming: null };
    const r = await runnerFor("kinds", () => { const kind = app.naming; app.naming = null; return kind; }, { SCOUT_CLAUDE_BIN: finishing() }, { reply: seatReply });
    try {
      for (const kind of [...ALL_KINDS, "dragons"]) {
        const asked = r.works();
        const sessions = startedBy(r).length;
        app.naming = kind;
        assert.equal((await wake(search, { at: r.at })).status, 202);
        await waitFor(() => r.works() > asked);
        await waitFor(async () => (await health(r.at)).running === false);
        const started = startedBy(r).slice(sessions);
        if (kind === "dragons") {
          assert.deepEqual(started, [], `${kind}: no session`);
        } else {
          assert.equal(started.length, 1, `${kind}: a session starts`);
          assert.match(started[0], new RegExp(`^${SESSION_NAMED[kind]}-[0-9a-f]{12}$`), `${kind}: and it is that kind's`);
          // After a session that went well comes the chain's ask, which finds nothing: wait for it, so that it does not
          // take the next kind.
          await waitFor(() => r.works() === asked + 2);
        }
      }
      assert.equal(r.log().split("the app named ").length - 1, 1, "a kind it has no session for is said once, not each time");
    } finally {
      r.stop();
    }
  });

  it("goes by a wake's reason, with the app out of reach, for each kind of work", async () => {
    const named = {
      parse_asked: "parser", check_asked: "checker", gaps_asked: "gaps", packet_asked: "seat", analysis_asked: "analysis",
      employers_asked: "researcher", coach_asked: "coach", site_project: "site", tag_roles: "titles",
      search_started: "search",
    };
    const r = await runnerFor("down", [], { SCOUT_CLAUDE_BIN: finishing() }, { workDown: true });
    // What a wake of this reason is called in the log, for the project it names.
    const said = (reason) => `wake ${reason} project down-${reason}`;
    try {
      for (const reason of Object.keys(named)) {
        assert.equal((await wake({ mode: "scout", reason, project_id: `down-${reason}` }, { at: r.at })).status, 202);
        await waitFor(async () => (await health(r.at)).running === false && r.log().includes(`run start (${said(reason)})`));
      }
      for (const [reason, kind] of Object.entries(named)) {
        assert.match(r.log(), new RegExp(`${SESSION_NAMED[kind]} run start \\(${said(reason)}\\)`), `${reason}: starts a ${kind} session`);
      }
    } finally {
      r.stop();
    }
  });

});

// What a runner calls itself in its heartbeats (`runner`), which the app tells runners apart by, and the `lane` that says
// its word is the lane's: the idle ping carries both, so the Agents page can list every runner that is up.
describe("a runner naming itself to the app", () => {
  const idles = (r) => r.seen.filter((s) => s.body?.state === "idle");

  for (const [i, [env, expected]] of [
    [{}, { lane: "any", runner: "any" }],
    [{ SCOUT_RUNNER: " scout-a " }, { lane: "any", runner: "scout-a" }],
    [{ SCOUT_RUNNER: "session-2" }, { lane: "any", runner: "session-2" }],
  ].entries()) {
    it(`${env.SCOUT_RUNNER ? `SCOUT_RUNNER=${JSON.stringify(env.SCOUT_RUNNER)}` : "no SCOUT_RUNNER"} says ${JSON.stringify(expected)} when it is up`, async () => {
      const r = await runnerFor(`named-${i}`, [], { SCOUT_PRESENCE_SEC: "0.1", ...env });
      try {
        await waitFor(() => idles(r).length >= 1);
        assert.deepEqual(idles(r)[0].body, { session_id: "runner-idle", state: "idle", ...expected });
      } finally {
        r.stop();
      }
    });
  }
});

describe("the browser's sessions in the pool", () => {
  // The browser worker and the Pathfinder (the owner, 2026-10-15): the app's browser door alone, its page tools, and no turn cap.
  // The owner, 2026-11-24: "Remove anything about chrome. we aren't using it." No DevTools server, no bridge, no Chrome setting.
  // They work the app's queue one item at a time (the browser work spec).
  const browserCalls = (t0) => readCalls().filter((c) => c.start >= t0 && allowed(c).includes("mcp__resumebot-browser__browser_next_item"));
  const browserEnv = () => ({ SCOUT_CLAUDE_BIN: finishing() });
  before(() => {
    writeFileSync(join(dir, "secrets", "browser-token"), "btok");
  });

  it("names the claim to the browser door too, so the item claimed for the session is the one it is handed first", async () => {
    const claimed = { next: "browser_reader", claim: "0d7a1e2c-1111-4222-8333-444455556666", item: { id: "item-1", ids: ["item-1"] } };
    const r = await runnerFor("browser-claim", (n) => (n === 0 ? claimed : null), browserEnv());
    try {
      assert.equal((await wake(search, { at: r.at })).status, 202);
      await waitFor(() => ended(r));
      const door = JSON.parse(readFileSync(r.mcpConfig, "utf8")).mcpServers["resumebot-browser"];
      assert.equal(door.headers["X-Claim"], claimed.claim);
      assert.match(door.headers["X-Session-Id"], /^browser/);
    } finally {
      r.stop();
    }
  });

  // The owner, 2026-12-06: a one-item session paid its whole start-up in cache writes. Its instructions and response template
  // are now its system prompt (the app's owner-context text for the worker) and its first message names no reason and no claim.
  const READER_CONTEXT = { text: ["# Owner context", "", "## instructions", "", "The reader's own words."].join("\n"), digest: "rd1234" };
  const contextReply = (kinds) => (url) => {
    const kind = new URL(url, "http://app.test").searchParams.get("kind");
    return url.startsWith("/api/v1/agent/context") ? (kinds[kind] ? { status: 200, json: kinds[kind] } : { status: 200, json: { text: "", digest: "" } }) : undefined;
  };
  async function browserSession(tag, claim, why, kinds, work = "browser_reader") {
    const t0 = Date.now();
    const claimed = claim ? { next: work, claim, item: { id: "item-1", ids: ["item-1"] } } : work;
    const r = await runnerFor(tag, (n) => (n === 0 ? claimed : null), browserEnv(), { reply: contextReply(kinds) });
    try {
      assert.equal((await wake({ ...search, reason: `search_started ${why}` }, { at: r.at })).status, 202);
      await waitFor(() => browserCalls(t0).length === 1 && ended(r));
      const call = browserCalls(t0)[0];
      const door = JSON.parse(readFileSync(r.mcpConfig, "utf8")).mcpServers["resumebot-browser"];
      return { prompt: arg(call, "-p"), system: systemOf(call), door, seen: r.seen.map((x) => x.url) };
    } finally {
      r.stop();
    }
  }

  it("sends the same first message to every session of a worker: no reason, no claim, so the first message is cached too", async () => {
    const one = await browserSession("browser-first-a", "0d7a1e2c-1111-4222-8333-444455556666", "morning pass", { browser_reader: READER_CONTEXT });
    const two = await browserSession("browser-first-b", "9f8e7d6c-aaaa-4bbb-8ccc-ddddeeeeffff", "run now by the owner", { browser_reader: READER_CONTEXT });
    assert.equal(one.prompt, two.prompt, "byte for byte");
    assert.doesNotMatch(one.prompt, /started by|claimed this for you|0d7a1e2c|morning pass/);
    assert.equal(one.door.headers["X-Claim"], "0d7a1e2c-1111-4222-8333-444455556666", "the claim reaches the app by the header, as before");
    assert.equal(two.door.headers["X-Claim"], "9f8e7d6c-aaaa-4bbb-8ccc-ddddeeeeffff");
  });

  it("puts the worker's instructions in its system prompt and names their digest to the door", async () => {
    const got = await browserSession("browser-system", null, "x", { browser_reader: READER_CONTEXT });
    assert.equal(got.system, READER_CONTEXT.text);
    assert.equal(got.door.headers["X-Context"], "rd1234");
    assert.ok(got.seen.some((u) => u.startsWith("/api/v1/agent/context?kind=browser_reader")));
  });

  it("gives the Pathfinder its own text, and a session the app could not give its text to names no digest, so next_item sends it", async () => {
    const pathText = ["# Owner context", "", "Map."].join("\n");
    const path = await browserSession("browser-system-path", null, "x", { pathfinder: { text: pathText, digest: "pf99" }, browser_reader: READER_CONTEXT }, "pathfinder");
    assert.equal(path.system, pathText);
    assert.equal(path.door.headers["X-Context"], "pf99");
    assert.match(path.prompt, /^Map the owner's job sites/);
    const none = await browserSession("browser-system-none", null, "x", {});
    assert.equal(none.system.trim(), "");
    assert.equal(none.door.headers["X-Context"], undefined);
  });

  const PAGE_NAMES = ["page_open", "page_snapshot", "page_click", "page_type", "page_pick", "page_select", "page_scroll", "page_text", "page_network", "page_close"];

  it("runs a browser read with the browser door alone: its page tools by default, no DevTools server, no setting needed", async () => {
    const t0 = Date.now();
    const r = await runnerFor("browser-read", ["browser_reader"], browserEnv());
    try {
      assert.equal((await wake(search, { at: r.at })).status, 202);
      await waitFor(() => browserCalls(t0).length === 1 && ended(r));
      const call = browserCalls(t0)[0];
      assert.equal(arg(call, "--tools"), "", "no web tools, no shell, no files");
      assert.deepEqual(allowed(call), [
        "mcp__resumebot-browser__browser_next_item", "mcp__resumebot-browser__browser_hand_back",
        "mcp__resumebot-browser__browser_heartbeat", "mcp__resumebot-browser__browser_page_digest",
        "mcp__resumebot-browser__browser_postings", ...PAGE_NAMES.map((n) => `mcp__resumebot-browser__browser_${n}`),
      ], "the item loop's tools and the page tools, and no DevTools tool");
      assert.equal(arg(call, "--model"), "sonnet-test", "Sonnet, as the main model: browser work is judgement on unfamiliar pages");
      assert.ok(!call.argv.includes("--max-turns"), "no turn cap: the app boxes each item's time instead");
      assert.ok(call.argv.includes("--strict-mcp-config"));
      const prompt = arg(call, "-p");
      for (const words of ["browser.next_item", "one at a time", "browser.hand_back", "until it says stop", "browser.heartbeat", "browser.page_digest",
        "never judge whether a posting fits", "Never apply", "browser.page_*",
        "a cookie notice is accepted once with its accept option, or closed or read past when it has none, never a block"]) {
        assert.ok(prompt.includes(words), words);
      }
      assert.ok(!/chrome|devtools/i.test(prompt), "the prompt names no Chrome");
      const { mcpServers } = JSON.parse(readFileSync(r.mcpConfig, "utf8"));
      assert.deepEqual(Object.keys(mcpServers), ["resumebot-browser"], "the door alone");
      const door = mcpServers["resumebot-browser"];
      assert.match(door.url, /^http:\/\/127\.0\.0\.1:\d+\/mcp-browser\/$/, "the app's browser door");
      assert.equal(door.headers.Authorization, "Bearer btok", "the browser door's own token, never the scout's");
      const offered = new Set(door.headers["X-Tools"].split(","));
      const mayCall = new Set(allowed(call).map((t) => t.replace("mcp__resumebot-browser__", "")));
      assert.deepEqual(offered, mayCall, "the door lists the session what it may call and no more");
      const started = r.seen.find((s) => s.body?.state === "started");
      assert.match(started.body.session_id, /^browser_reader-[0-9a-f]{12}$/, "the app knows the kind by the session's id");
      assert.equal(door.headers["X-Session-Id"], started.body.session_id, "the door keeps each session's run apart by it");
      assert.ok(!("browser" in r.seen.find((s) => s.body?.state === "ended").body), "no word about a browser's availability is sent with the end");
    } finally {
      r.stop();
    }
  });

  it("runs the Pathfinder on the main model with the learning tools", async () => {
    const t0 = Date.now();
    const r = await runnerFor("pathfinder", ["pathfinder"], browserEnv());
    try {
      assert.equal((await wake(search, { at: r.at })).status, 202);
      await waitFor(() => browserCalls(t0).length === 1 && ended(r));
      const call = browserCalls(t0)[0];
      assert.equal(arg(call, "--model"), "sonnet-test");
      assert.ok(allowed(call).includes("mcp__resumebot-browser__browser_skill"));
      assert.ok(allowed(call).includes("mcp__resumebot-browser__browser_hand_back"));
      assert.ok(allowed(call).includes("mcp__resumebot-browser__browser_page_digest"));
      assert.ok(allowed(call).includes("mcp__resumebot-browser__browser_page_open") && !allowed(call).includes("mcp__chrome-devtools__*"));
      assert.ok(!call.argv.includes("--max-turns"), "no turn cap: a map takes as long as a site needs");
      assert.match(arg(call, "-p"), /one site at a time/);
    } finally {
      r.stop();
    }
  });

  it("stops a browser session at the wall clock the app sets", async () => {
    const t0 = Date.now();
    const slow = fakeClaude("claude-browser-limit", `setTimeout(() => process.exit(0), 20000);`);
    const r = await runnerFor("browser-limit", ["browser_reader"], { ...browserEnv(), SCOUT_CLAUDE_BIN: slow.bin },
      { settings: settingsWith({ browser_session_minutes: 0.02 }) });
    try {
      assert.equal((await wake(search, { at: r.at })).status, 202);
      await waitFor(() => /browser_reader run timed out after 1s; stopping it/.test(r.log()), 15000);
    } finally {
      r.stop();
    }
    assert.ok(Date.now() - t0 < 30000);
  });

  it("no wall clock stops a browser session when the app sets none", async () => {
    const t0 = Date.now();
    const slow = fakeClaude("claude-browser-slow", `setTimeout(() => { console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "done" })); process.exit(0); }, 1500);`);
    const r = await runnerFor("browser-default", ["browser_reader"], { ...browserEnv(), SCOUT_CLAUDE_BIN: slow.bin },
      { settings: settingsWith({ longest_session_minutes: 0.01 }) });
    try {
      assert.equal((await wake(search, { at: r.at })).status, 202);
      await waitFor(() => browserCalls(t0).length === 1 && ended(r));
      assert.doesNotMatch(r.log(), /timed out/, "the other kinds' run timeout does not apply");
    } finally {
      r.stop();
    }
  });
});

describe("a session's cost when it did not end cleanly, and an ended word the app did not take (2026-12-01 code review, pool-spend-01, -02)", () => {
  // A fake `claude` that writes the transcript Claude Code would (assistant messages with usage, one of them written twice as
  // it streams) under the Claude folder it was given, in the file named by its --session-id, then does `after`.
  const withTranscript = (name, folder, after) => fakeClaude(name, `
const id = process.argv[process.argv.indexOf("--session-id") + 1];
const dirOfProject = ${JSON.stringify(join(folder, "projects", "some-folder"))};
fs.mkdirSync(dirOfProject, { recursive: true });
const line = (messageId, input, cacheRead, output) => JSON.stringify({ type: "assistant", message: { id: messageId, usage: {
  input_tokens: input, cache_creation_input_tokens: 0, cache_read_input_tokens: cacheRead, output_tokens: output } } });
fs.writeFileSync(dirOfProject + "/" + id + ".jsonl", [line("m1", 100, 400, 5), line("m1", 100, 400, 50), line("m2", 10, 990, 20), "not json"].join(String.fromCharCode(10)));
${after}`);

  it("tells the app what a session used before it was stopped at the run limit, flagged partial and killed", async () => {
    const folder = mkdtempSync(join(dir, "claude-folder-"));
    const fake = withTranscript("claude-partial", folder, `process.on("SIGTERM", () => process.exit(143)); setInterval(() => {}, 1000);`);
    const r = await runnerFor("partial", () => "search", { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_CLAUDE_CONFIG_DIR: folder },
      { settings: settingsWith({ longest_session_minutes: 0.02 }) });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      const word = r.seen.find((x) => x.body?.state === "ended").body;
      assert.deepEqual(word.spend, { cost_usd: null, input_tokens: 100 + 400 + 10 + 990, output_tokens: 50 + 20, partial: true, killed: true });
    } finally {
      r.stop();
    }
  });

  it("sends the cost from Claude's own result, with no partial flag, when the session ended cleanly", async () => {
    const folder = mkdtempSync(join(dir, "claude-folder-"));
    const fake = withTranscript("claude-clean", folder, `console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "done", total_cost_usd: 1.5, usage: { input_tokens: 7, output_tokens: 3 } })); process.exit(0);`);
    const r = await runnerFor("clean-cost", ["search", null], { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_CLAUDE_CONFIG_DIR: folder });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      assert.deepEqual(r.seen.find((x) => x.body?.state === "ended").body.spend, { cost_usd: 1.5, input_tokens: 7, output_tokens: 3 });
    } finally {
      r.stop();
    }
  });

  it("sends an ended word again when the app refuses it, and holds the lane until it is taken", async () => {
    let refused = 0;
    const r = await runnerFor("ended-retry", ["search", null], { SCOUT_CLAUDE_BIN: finishing() }, {
      reply: (_url, body) => (body?.state === "ended" && refused++ < 2 ? { status: 503, json: {} } : undefined),
    });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => r.seen.filter((x) => x.body?.state === "ended").length === 3);
      assert.equal(refused, 3, "refused twice, taken the third time");
      // The fake app records the word before its answer reaches the runner, which clears the file only on that answer.
      await waitFor(() => !existsSync(`${r.mcpConfig.replace(/\.json$/, "")}.unsent.json`));
    } finally {
      r.stop();
    }
  });

  it("keeps an ended word the app never took and sends it at the next start of the runner", async () => {
    const own = mkdtempSync(join(dir, "restart-"));
    const mcp = join(own, "mcp.json");
    const down = await runnerFor("ended-kept", ["search", null], { SCOUT_CLAUDE_BIN: finishing(), SCOUT_MCP_CONFIG: mcp, SCOUT_ENDED_REPORT_TRIES: "2" },
      { reply: (_url, body) => (body?.state === "ended" ? { status: 503, json: {} } : undefined) });
    try {
      await wake(search, { at: down.at });
      await waitFor(() => down.seen.filter((x) => x.body?.state === "ended").length === 2);
      await waitFor(() => /kept for the next start/.test(down.log()));
      const kept = JSON.parse(readFileSync(join(own, "mcp.unsent.json"), "utf8"));
      assert.equal(kept.length, 1);
      assert.match(kept[0].sessionId, /^scout-/);
    } finally {
      down.stop();
    }
    const up = await runnerFor("ended-resent", [null], { SCOUT_MCP_CONFIG: mcp });
    try {
      await waitFor(() => ended(up));
      assert.match(up.seen.find((x) => x.body?.state === "ended").body.session_id, /^scout-/);
      await waitFor(() => !existsSync(join(own, "mcp.unsent.json")));
    } finally {
      up.stop();
    }
  });

  it("tells a session killed with its runner at the next start, from its transcript", async () => {
    const own = mkdtempSync(join(dir, "killed-"));
    const folder = mkdtempSync(join(dir, "claude-folder-"));
    const mcp = join(own, "mcp.json");
    mkdirSync(join(folder, "projects", "p"), { recursive: true });
    writeFileSync(join(folder, "projects", "p", "11111111-1111-4111-8111-111111111111.jsonl"),
      JSON.stringify({ type: "assistant", message: { id: "m1", usage: { input_tokens: 5, output_tokens: 9 } } }) + "\n");
    writeFileSync(join(own, "mcp.live.json"), JSON.stringify({ sessionId: "analyst-dead", claudeId: "11111111-1111-4111-8111-111111111111", folder }));
    const up = await runnerFor("killed-start", [null], { SCOUT_MCP_CONFIG: mcp });
    try {
      await waitFor(() => ended(up));
      const word = up.seen.find((x) => x.body?.state === "ended").body;
      assert.equal(word.session_id, "analyst-dead");
      assert.deepEqual(word.spend, { cost_usd: null, input_tokens: 5, output_tokens: 9, partial: true, killed: true });
      assert.equal(existsSync(join(own, "mcp.live.json")), false);
    } finally {
      up.stop();
    }
  });
});

// The runs log's two lines (docs/PRD.md 28.1 logging): a start line that says what the session is for and how it runs, an end
// line that says how it ended and what it cost, and a log that never grows without bound. No wire change, no new lines.
describe("the runs log", () => {
  const lane = { SCOUT_CHECK_IN_MIN: "0.01" };
  const claim = "0d7a1e2c-1111-4222-8333-444455556666";
  const ids = Array.from({ length: 40 }, (_x, i) => `1b2c3d4e-0000-4000-8000-${String(i).padStart(12, "0")}`);
  const result = { type: "result", is_error: false, num_turns: 3, result: "SECRET WORDS OF THE SESSION", total_cost_usd: 0.1234, usage: { input_tokens: 10, cache_read_input_tokens: 5, output_tokens: 7 } };

  async function run(tag, answer) {
    const fake = fakeClaude(`claude-log-${tag}`, `console.log(${JSON.stringify(JSON.stringify(result))}); process.exit(0);`);
    const r = await runnerFor(`log-${tag}`, (n) => (n === 0 ? answer : null), { ...lane, SCOUT_CLAUDE_BIN: fake.bin });
    try {
      await waitFor(() => r.seen.some((s) => s.body?.state === "ended"));
      await waitFor(() => /run end/.test(r.log()));
      return r.log().split("\n");
    } finally {
      r.stop();
    }
  }

  it("start line has claim, model, effort and no long uuid list", async () => {
    const lines = await run("start", { next: "analysis", claim, item: { id: ids[0], ids } });
    const start = lines.find((l) => / run start /.test(l));
    assert.match(start, /model=sonnet-test effort=medium claim=0d7a1e2c-1111-4222-8333-444455556666 items=40$/);
    assert.ok(!start.includes(ids[1]), start);
  });

  it("start line says claim=none when the app claimed nothing", async () => {
    const lines = await run("noclaim", "analysis");
    assert.match(lines.find((l) => / run start /.test(l)), /claim=none$/);
  });

  it("end line has outcome, cost, tokens, session uuid and no result text", async () => {
    const lines = await run("end", "analysis");
    const end = lines.find((l) => / run end /.test(l));
    assert.match(end, /outcome=ok cost=\$0\.1234 tokens_in=15 tokens_out=7 claude=[0-9a-f-]{36} exit=0/);
    assert.ok(!end.includes("SECRET"), end);
  });

  it("rotation caps runs*.log", async () => {
    const big = join(dir, `runs-rotate-${process.pid}.log`);
    writeFileSync(big, "x".repeat(6 * 1024 * 1024));
    const r = await launch("log-rotate", { SCOUT_LOG: big }, { listening: false });
    try {
      await waitFor(() => existsSync(`${big}.1`) && existsSync(big) && statSync(big).size > 0);
      assert.ok(statSync(big).size < 1024 * 1024, "the live log started again");
      assert.equal(statSync(`${big}.1`).size, 6 * 1024 * 1024, "the old one is kept once");
    } finally {
      endRunner(r.child);
    }
  });
});

// The stronger agent's review of a site project (docs/PRD.md 29, `oversight`): the app names a model with its answer about
// work, and the site session starts on it, with the main model's effort and a prompt of its own.
describe("a site project's review by a stronger agent", () => {
  const CLAIM = "0d7a1e2c-1111-4222-8333-444455556666";
  const review = (model = "claude-opus-5-5") => ({ next: "site", model, claim: CLAIM, item: { id: "p1", ids: ["p1"] } });
  const modelOf = (call) => arg(call, "--model");
  // A fake `claude` that cannot start the stronger model: it says so as the CLI does, with no turn taken, and runs the rest.
  const without = (name, says, code = 1) => fakeClaude(name, `
const model = process.argv[process.argv.indexOf("--model") + 1];
if (model === "claude-opus-5-5") {
  ${says}
  process.exit(${code});
}
console.log(JSON.stringify({ num_turns: 4, is_error: false, result: "done" })); process.exit(0);`);
  const result = (text, over = {}) => `console.log(JSON.stringify({ type: "result", is_error: true, num_turns: 0, result: ${JSON.stringify(text)}, ...${JSON.stringify(over)} }));`;

  it("starts the review on the model the app names, with the main model's effort and its own prompt", async () => {
    const r = await runnerFor("review", [review(), null], { SCOUT_CLAUDE_BIN: finishing() });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "site_project", project_id: "p1" }, { at: r.at });
      await waitFor(() => readCalls().length >= before + 1 && ended(r));
      const call = readCalls()[before];
      assert.equal(modelOf(call), "claude-opus-5-5");
      assert.equal(arg(call, "--effort"), "medium", "main's effort");
      assert.match(arg(call, "-p"), /^Review one site project: .*act\.complete/);
      assert.match(arg(call, "-p"), new RegExp(`claimed this for you: p1`));
      assert.match(r.log(), /site run start .* model=claude-opus-5-5 effort=medium claim=0d7a1e2c/);
    } finally {
      r.stop();
    }
  });

  it("starts an ordinary site session on the main model with the usual prompt, and ignores a model it does not know", async () => {
    const r = await runnerFor("review-plain", [{ next: "site" }, "site", { next: "site", model: "claude opus; rm -rf" }, null], { SCOUT_CLAUDE_BIN: finishing() });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "site_project", project_id: "p1" }, { at: r.at });
      await waitFor(() => readCalls().length >= before + 2);
      for (const call of readCalls().slice(before, before + 2)) {
        assert.equal(modelOf(call), "sonnet-test");
        assert.match(arg(call, "-p"), /^This run was started by: /);
      }
    } finally {
      r.stop();
    }
  });

  it("tries a refused model once more on the main model, and skips the attempt for the reviews after it", async () => {
    const fake = without("claude-refused", result("There's an issue with the selected model (claude-opus-5-5). It may not exist or you may not have access to it."));
    // (a session that went well asks the app once for work to chain, and the next session asks again for its own)
    const r = await runnerFor("review-refused", [review(), review(), review(), null], { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "site_project", project_id: "p1" }, { at: r.at });
      await waitFor(() => readCalls().length >= before + 3 && r.seen.filter((s) => s.body?.state === "ended").length >= 2);
      await sleep(300);
      const made = readCalls().slice(before);
      assert.deepEqual(made.map(modelOf), ["claude-opus-5-5", "sonnet-test", "sonnet-test"], "one refused attempt, then the main model each time");
      assert.equal(arg(made[0], "-p"), arg(made[1], "-p"), "the same instruction");
      assert.match(r.log(), /the stronger model claude-opus-5-5 gave no turn; trying again on sonnet-test \(and for the reviews after this\)/);
      const starts = r.seen.filter((s) => s.body?.state === "started");
      assert.ok(starts.every((s) => s.body.claim === CLAIM), "the same claim");
    } finally {
      r.stop();
    }
  });

  it("tries again on the main model after any failure with no turn, but keeps the stronger model for the next review unless the CLI refused it", async () => {
    const fake = without("claude-boom", "console.error('boom');");
    const r = await runnerFor("review-boom", [review(), review(), review(), null], { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "site_project", project_id: "p1" }, { at: r.at });
      await waitFor(() => readCalls().length >= before + 4);
      assert.deepEqual(readCalls().slice(before, before + 4).map(modelOf), ["claude-opus-5-5", "sonnet-test", "claude-opus-5-5", "sonnet-test"]);
      assert.doesNotMatch(r.log(), /and for the reviews after this/);
    } finally {
      r.stop();
    }
  });

  it("does not try again when the session ended at the usage limit", async () => {
    const fake = without("claude-review-limit", result("You've hit your session limit · resets 3pm (America/Los_Angeles)", { api_error_status: 429 }));
    const r = await runnerFor("review-limit", [review(), null], { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "site_project", project_id: "p1" }, { at: r.at });
      await waitFor(() => ended(r));
      await sleep(400);
      assert.deepEqual(readCalls().slice(before).map(modelOf), ["claude-opus-5-5"], "no second attempt at a limit");
    } finally {
      r.stop();
    }
  });

  it("does not try again when the review timed out", async () => {
    const fake = sleepy("claude-review-slow");
    const r = await runnerFor("review-slow", [review(), null], { SCOUT_CLAUDE_BIN: fake.bin }, { settings: settingsWith({ longest_session_minutes: 0.02 }) });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "site_project", project_id: "p1" }, { at: r.at });
      await waitFor(() => ended(r), 20000);
      await sleep(400);
      assert.deepEqual(readCalls().slice(before).map(modelOf), ["claude-opus-5-5"], "no second attempt after the run limit");
      assert.match(r.log(), /TIMED OUT/);
    } finally {
      r.stop();
    }
  });
});

// The 2.49.0 hunt fixes in the runner (scout-r1-1, r2-1, r2-2, r2-3, r3-1, r3-3).
describe("the runner's hunt fixes", () => {
  const endedCount = (r) => r.seen.filter((s) => s.body?.state === "ended").length;

  it("ends a Coach session on its submit: the hook's matcher names the coach's submit tool", async () => {
    const folder = mkdtempSync(join(dir, "claude-folder-"));
    const noted = join(dir, "coach-hook.json");
    const fake = fakeClaude("claude-coach-hook", `
let settings = null;
try { settings = JSON.parse(fs.readFileSync(${JSON.stringify(join(folder, "settings.json"))}, "utf8")); } catch {}
fs.writeFileSync(${JSON.stringify(noted)}, JSON.stringify(settings));
console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "done" })); process.exit(0);`);
    const r = await runnerFor("coach-hook", ["analysis", null], { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_CLAUDE_CONFIG_DIR: folder });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => endedCount(r) >= 1);
      const ours = JSON.parse(readFileSync(noted, "utf8")).hooks.PostToolUse.find((e) => JSON.stringify(e).includes("end-session.mjs"));
      assert.ok(ours.matcher.split("|").includes("mcp__jobsearch__jobs_coach_submit"));
    } finally {
      r.stop();
    }
  });

  const limitedNoTime = (name) => limited(name, "You've hit your weekly limit");
  const heldFor = (log) => {
    const at = /usage limit: holding until (\S+)/.exec(log);
    return at ? Date.parse(at[1]) - Date.now() : null;
  };

  it("holds for the owner's usage-limit retry minutes when the limit's words give no time", async () => {
    const fake = limitedNoTime("claude-limit-retry");
    const r = await runnerFor("limit-retry", () => "search", { SCOUT_CLAUDE_BIN: fake.bin },
      { settings: settingsWith({ usage_limit_retry_minutes: 5 }) });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      await waitFor(() => heldFor(r.log()) !== null);
      const ms = heldFor(r.log());
      assert.ok(ms > 4 * 60_000 && ms <= 5 * 60_000, `held ${ms} ms`);
    } finally {
      r.stop();
    }
  });

  it("holds for 30 minutes when the app named no retry minutes", async () => {
    const fake = limitedNoTime("claude-limit-retry-default");
    const r = await runnerFor("limit-retry-default", () => "search", { SCOUT_CLAUDE_BIN: fake.bin });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      await waitFor(() => heldFor(r.log()) !== null);
      const ms = heldFor(r.log());
      assert.ok(ms > 29 * 60_000 && ms <= 30 * 60_000, `held ${ms} ms`);
    } finally {
      r.stop();
    }
  });

  it("starts a dispatcher-commanded run with its claim even when the chain ask of the run before it answers later", async () => {
    const claim = "0d7a1e2c-1111-4222-8333-444455556666";
    const command = { mode: "scout", reason: "dispatch", project_id: claim, claim, kind: "analysis", item: { id: "role-1", ids: ["role-1"] } };
    const r = await runnerFor("claim-race", (n) => (n < 2 ? "analysis" : null), { SCOUT_CLAUDE_BIN: finishing(), SCOUT_CHECK_IN_MIN: "20000" },
      { delayMs: 300, settingsDelayMs: 700 });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => r.works() >= 2, 20000); // the first run is over and its chain ask is in flight
      assert.equal((await wake(command, { at: r.at })).status, 202);
      await waitFor(() => r.seen.some((s) => s.body?.state === "started" && s.body.claim === claim), 20000);
    } finally {
      r.stop();
    }
  });

  it("kills a session still running when the runner exits by any path (the exit handler)", () => {
    const source = readFileSync(join(HERE, "scout.mjs"), "utf8");
    assert.match(source, /process\.on\("exit", \(\) => \{\s*if \(current\) killChild\(current, "SIGKILL"\);\s*\}\);/);
  });

  it("says no_try with a seat's answer when the session ended at the usage limit, and not otherwise", async () => {
    const lim = await runnerFor("seat-limit", ["seat", null], { SCOUT_CLAUDE_BIN: limited("claude-seat-limit").bin }, { reply: seatReply });
    const bad = await runnerFor("seat-bad", ["seat", null], { SCOUT_CLAUDE_BIN: limited("claude-seat-bad", "API Error: 500 Internal server error").bin }, { reply: seatReply });
    try {
      await wake(search, { at: lim.at });
      await wake(search, { at: bad.at });
      await waitFor(() => ended(lim) && ended(bad));
      const answer = (r) => r.seen.find((s) => s.url.endsWith("/seat/seat-1/answer")).body;
      assert.equal(answer(lim).no_try, true);
      assert.ok(answer(lim).error);
      assert.equal("no_try" in answer(bad), false, "an ordinary failure stays a counted try");
    } finally {
      lim.stop();
      bad.stop();
    }
  });
});

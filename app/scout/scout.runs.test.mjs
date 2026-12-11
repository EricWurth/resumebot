// Tests for scout.mjs, part of what was one file: see scout.test-support.mjs for the runner they share and its helpers.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it, before, after } from "node:test";
import { WINDOWS, sleep, dir, readCalls, waitFor, wake, arg, systemOf, alive, sessionStopped, allowed, settingsWith, search, health, ended, sleepy, finishing, runnerFor, runner, mainRun } from "./scout.test-support.mjs";

describe("the scout runner", () => {
  it("runs a scout session on a scout wake: the scout instructions alone, its four tools and the web", async () => {
    const res = await wake({ mode: "scout", reason: "search_started", project_id: "run-1" });
    assert.equal(res.status, 202);
    await waitFor(() => readCalls().length === 1);
    const call = readCalls()[0];
    const system = systemOf(call);
    assert.match(system, /You are the scout/);
    assert.doesNotMatch(system, /Scoring: answer the owner's asks/, "the scout judges no posting: the scoring paragraph is the analyst's");
    assert.equal(arg(call, "--tools"), "WebSearch,WebFetch", "no shell and no files");
    assert.deepEqual(allowed(call), [
      "mcp__jobsearch__jobs_profile", "mcp__jobsearch__jobs_boards", "mcp__jobsearch__jobs_board_found",
      "mcp__jobsearch__jobs_report", "WebSearch", "WebFetch",
    ]);
    assert.ok(!allowed(call).some((t) => /titles|candidates/.test(t)), "the scout judges no title and no listing");
    assert.ok(!allowed(call).includes("mcp__jobsearch__jobs_seen"), "the scout no longer searches for roles");
    assert.match(arg(call, "-p"), /wake search_started project run-1/);
    assert.equal(arg(call, "--model"), "sonnet-test");
    assert.equal(arg(call, "--effort"), "medium");
    assert.equal(arg(call, "--max-turns"), "17");
    assert.ok(call.argv.includes("--strict-mcp-config"));
    assert.equal(call.hasToken, true);
    assert.equal(call.apiKey, null, "subscription only, never the API");
    assert.equal(call.mcpOutputTokens, "100000", "a reply up to the app's ceiling reaches the session whole");
    const config = JSON.parse(readFileSync(mainRun.mcpConfig, "utf8"));
    assert.deepEqual(Object.keys(config.mcpServers), ["jobsearch"]);
    assert.equal(config.mcpServers.jobsearch.headers.Authorization, "Bearer ptok");
    assert.match(config.mcpServers.jobsearch.headers["X-Session-Id"], /^[a-z]+-[0-9a-f]{12}$/, "the call names its session");
    assert.equal(config.mcpServers.jobsearch.headers["X-Runner"], undefined, "a runner with no name sends none");
  });

  it("sends a session's web fetches through the tunnel's proxy, and the app's own doors and Claude's hosts around it", async () => {
    const r = await runnerFor("tunnel", (n) => (n < 1 ? "search" : null), { JOBSEARCH_EGRESS_PROXY: "http://127.0.0.1:8630", JOBSEARCH_EGRESS_WANTED: "1" });
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "search_started", project_id: "run-v" }, { at: r.at })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    r.stop();
    assert.equal(call.httpsProxy, "http://127.0.0.1:8630");
    assert.equal(call.httpProxy, "http://127.0.0.1:8630");
    for (const host of ["127.0.0.1", "localhost", "::1", ".anthropic.com", ".claude.ai"]) assert.ok(call.noProxy.split(",").includes(host), host);
    assert.equal(arg(call, "--tools"), "WebSearch,WebFetch");
  });

  describe("Claude Code's own telemetry (the owner, 2026-12-01: meter Claude's traffic per lane and kind)", () => {
    const run = async (tag, env) => {
      const r = await runnerFor(tag, (n) => (n < 1 ? "search" : null), env);
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "search_started", project_id: `run-${tag}` }, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
      const call = readCalls()[before];
      r.stop();
      return { call, otel: call.otel, base: `http://127.0.0.1:${r.appPort}` };
    };

    it("sends the session's logs to the app's own door, tagged with its lane and kind", async () => {
      const { otel, base } = await run("otel-a", { SCOUT_RUNNER: "session-3", SCOUT_CLAUDE_CONFIG_DIR: join(dir, "otel-a-claude") });
      assert.equal(otel.CLAUDE_CODE_ENABLE_TELEMETRY, "1");
      assert.equal(otel.OTEL_LOGS_EXPORTER, "otlp");
      assert.equal(otel.OTEL_METRICS_EXPORTER, "none");
      assert.equal(otel.OTEL_TRACES_EXPORTER, "none");
      assert.equal(otel.OTEL_EXPORTER_OTLP_PROTOCOL, "http/json");
      assert.equal(otel.OTEL_LOGS_EXPORT_INTERVAL, "1000");
      assert.equal(otel.OTEL_EXPORTER_OTLP_ENDPOINT, `${base}/otlp`);
      assert.match(otel.OTEL_RESOURCE_ATTRIBUTES, /^resumebot\.lane=3,resumebot\.kind=[A-Za-z0-9_.-]+$/);
    });

    it("gives a runner in the default mode (no Claude folder of its own) the same variables, lane 0 for any", async () => {
      const { otel } = await run("otel-b", {});
      assert.equal(otel.CLAUDE_CODE_ENABLE_TELEMETRY, "1");
      assert.match(otel.OTEL_RESOURCE_ATTRIBUTES, /^resumebot\.lane=0,/);
    });

    it("drops the host's content flags, headers and endpoint, and turns telemetry on over a host's 0", async () => {
      const { otel, base } = await run("otel-c", {
        OTEL_LOG_USER_PROMPTS: "1", OTEL_EXPORTER_OTLP_HEADERS: "x", OTEL_EXPORTER_OTLP_ENDPOINT: "http://elsewhere", CLAUDE_CODE_ENABLE_TELEMETRY: "0",
      });
      assert.equal(otel.OTEL_LOG_USER_PROMPTS, null);
      assert.equal(otel.OTEL_EXPORTER_OTLP_HEADERS, null);
      assert.equal(otel.OTEL_EXPORTER_OTLP_ENDPOINT, `${base}/otlp`);
      assert.equal(otel.CLAUDE_CODE_ENABLE_TELEMETRY, "1");
    });

    it("never sets DISABLE_TELEMETRY or DISABLE_ERROR_REPORTING, and leaves an inherited one alone", async () => {
      const clean = await run("otel-d", {});
      assert.equal(clean.otel.DISABLE_TELEMETRY, process.env.DISABLE_TELEMETRY ?? null);
      assert.equal(clean.otel.DISABLE_ERROR_REPORTING, process.env.DISABLE_ERROR_REPORTING ?? null);
      const inherited = await run("otel-e", { DISABLE_TELEMETRY: "1" });
      assert.equal(inherited.otel.DISABLE_TELEMETRY, "1", "not ours to remove");
    });

    it("keeps the loopback off the tunnel, with a tunnel proxy set and with none, and the existing entries", async () => {
      const tunnel = await run("otel-f", { JOBSEARCH_EGRESS_PROXY: "http://127.0.0.1:8630", JOBSEARCH_EGRESS_WANTED: "1" });
      const hosts = tunnel.otel.NO_PROXY.split(",");
      for (const h of ["127.0.0.1", "localhost", "::1", ".anthropic.com", ".claude.ai"]) assert.ok(hosts.includes(h), h);
      assert.equal(hosts.filter((h) => h === "127.0.0.1").length, 1, "listed once");
      const none = await run("otel-g", { NO_PROXY: "example.internal" });
      const kept = none.otel.NO_PROXY.split(",");
      assert.ok(kept.includes("example.internal") && kept.includes("127.0.0.1"));
    });
  });

  it("gives a session no proxy when no tunnel runs and a VPN is not wanted", async () => {
    // (the shared main runner is started with neither variable)
    const before = readCalls().length;
    await wake({ mode: "scout", reason: "search_started", project_id: "run-n" });
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.equal(call.httpsProxy, process.env.HTTPS_PROXY || null);
    // The telemetry door is on this PC, so 127.0.0.1 is always off any proxy (was: NO_PROXY exactly as inherited).
    assert.deepEqual(call.noProxy.split(","), [...new Set([...(process.env.NO_PROXY || "").split(",").filter(Boolean), "127.0.0.1"])]);
    assert.equal(arg(call, "--tools"), "WebSearch,WebFetch");
  });

  it("starts a session without WebFetch when a VPN is wanted and no tunnel is up", async () => {
    const r = await runnerFor("tunneldown", (n) => (n < 1 ? "search" : null), { JOBSEARCH_EGRESS_WANTED: "1", JOBSEARCH_EGRESS_PROXY: "" });
    const before = readCalls().length;
    await wake({ mode: "scout", reason: "search_started", project_id: "run-d" }, { at: r.at });
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    r.stop();
    assert.equal(arg(call, "--tools"), "WebSearch", "no fetch that would leave from this PC directly");
    assert.equal(call.httpsProxy, process.env.HTTPS_PROXY || null);
  });

  it("runs the analyst in a session of its own, with only its own tools", async () => {
    const before = readCalls().length;
    await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-1" });
    await waitFor(() => readCalls().length === before + 1);
    const [analyst] = readCalls().slice(before);
    assert.match(systemOf(analyst), /You are the analyst/);
    assert.match(systemOf(analyst), /Scoring: answer the owner's asks/);
    assert.deepEqual(allowed(analyst), ["mcp__jobsearch__jobs_analysis", "mcp__jobsearch__jobs_analysis_submit", "WebSearch", "WebFetch"]);
    assert.equal(arg(analyst, "--model"), "sonnet-test", "only the title pass runs on the small model");
    assert.equal(arg(analyst, "--effort"), "medium");
  });

  it("runs a title session on a tag_roles wake when the app can't be asked: the roles to tag are the title pass's", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "tag_roles", project_id: "job-1" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.match(systemOf(call), /You judge titles/);
    assert.deepEqual(allowed(call), ["mcp__jobsearch__jobs_titles_next", "mcp__jobsearch__jobs_titles_report"]);
    assert.match(arg(call, "-p"), /wake tag_roles project job-1/);
  });

  it("runs a site session on a site_project wake: the scout's role text, the site tools and the web, no browser", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "site_project", project_id: "site-1" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    const system = systemOf(call);
    assert.match(system, /learning to read the owner's sites/);
    assert.doesNotMatch(system, /You are the analyst/);
    assert.equal(arg(call, "--tools"), "WebSearch,WebFetch", "no shell, no files and no browser");
    const names = allowed(call).filter((t) => t.startsWith("mcp__jobsearch__")).map((t) => t.slice("mcp__jobsearch__".length));
    assert.deepEqual(names.sort(), [
      "act_complete", "doc_read", "item_lookup", "lesson_list", "lesson_record", "lesson_retire", "plan_propose",
      "plan_revise", "review_read", "skill_try", "task_complete", "task_escalate", "task_next", "work_next",
    ]);
    assert.deepEqual(allowed(call).slice(-2), ["WebSearch", "WebFetch"]);
    assert.ok(!names.includes("project_create"), "a session starts no project of its own");
    assert.ok(!names.some((n) => /check/.test(n)), "no tool writes a check result");
    assert.ok(!names.some((n) => n.startsWith("jobs_")), "none of the search tools");
    assert.match(arg(call, "-p"), /wake site_project project site-1/);
    assert.match(arg(call, "-p"), /work\.next/);
  });

  it("ignores a wake for anyone else's mode and a wake with a bad signature", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "other", reason: "x", project_id: "p3" })).status, 202);
    assert.equal((await wake({ mode: "another", reason: "y", project_id: "p3" })).status, 202);
    assert.equal((await wake({ mode: "scout", reason: "x", project_id: "p3" }, { secret: "wrong" })).status, 401);
    await sleep(900);
    assert.equal(readCalls().length, before);
  });

  it("never overlaps sessions: a wake and two more mid-run make one session, then one folded follow-up", async () => {
    const before = readCalls().length;
    await wake({ mode: "scout", reason: "search_started", project_id: "p4" });
    await wake({ mode: "scout", reason: "search_started", project_id: "p5" });
    await wake({ mode: "scout", reason: "search_started", project_id: "p6" });
    await waitFor(() => readCalls().length === before + 2, 12000);
    await sleep(1200);
    const [first, second, ...extra] = readCalls().slice(before);
    assert.equal(extra.length, 0, "the two wakes during the first run folded into one follow-up");
    assert.match(arg(second, "-p"), /follow-up/);
    assert.ok(second.start >= first.end - 20, "the sessions overlapped");
  });
});

describe("Claude's peak hours, blacked out", () => {
  const stopOnAlive = (_url, body) => ({ json: body?.state === "alive" ? { ok: true, stop: true } : { ok: true } });

  it("starts no session when the app says stop", async () => {
    const r = await runnerFor("peak", () => "search", {}, { reply: () => ({ json: { ok: true, stop: true } }) });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => r.log().includes("peak hours are blacked out"));
      await waitFor(() => ended(r));
      assert.equal(readCalls().length, before, "no Claude session started");
    } finally {
      r.stop();
    }
  });

  it("stops a session that is running when a later heartbeat says stop, and starts no chain after it", async () => {
    const fake = sleepy("claude-blackout");
    const before = readCalls().length;
    // The app says stop only once the session has recorded that it started. Saying it on the first beat would end a session
    // that a loaded machine had not yet got as far as writing its call (node's start-up outlasts a 0.2 s beat), and the
    // test would wait for a call that never comes.
    const stopOnceStarted = (url, body) => (readCalls().length > before ? stopOnAlive(url, body) : { json: { ok: true } });
    const r = await runnerFor("blackout", () => "search", { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_HEARTBEAT_SEC: "0.2" }, { reply: stopOnceStarted });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
      await waitFor(() => r.log().includes("run stopped: Claude's peak hours are blacked out"));
      await sessionStopped(fake);
      await waitFor(() => ended(r));
      assert.match(r.log(), WINDOWS ? /exit=1\b/ : /signal=SIGTERM|exit=143/, "ended by the tree kill (Windows) or by the request to stop");
      await waitFor(async () => (await health(r.at)).running === false);
      await sleep(300);
      assert.equal(readCalls().length, before + 1, "a stopped session is not followed by another");
      assert.equal(r.works(), 1);
    } finally {
      r.stop();
    }
  });
});

describe("site work, as the app says", () => {
  it("starts a site session when the app's work answer is site, as its own kind of session, then asks again", async () => {
    // Three answers are site work (before the first session, after it, before the second), then nothing is waiting.
    const r = await runnerFor("site", (n) => (n < 3 ? "site" : null));
    try {
      const before = readCalls().length;
      // Even a search wake goes by the app's word on what waits.
      await wake({ mode: "scout", reason: "search_started", project_id: "p10" }, { at: r.at });
      await waitFor(() => readCalls().length === before + 2, 12000);
      await waitFor(() => r.seen.filter((s) => s.body?.state === "ended").length === 2);
      const [first, second, ...extra] = readCalls().slice(before);
      assert.equal(extra.length, 0, "the app said nothing waits after the second session");
      for (const call of [first, second]) assert.match(systemOf(call), /learning to read the owner's sites/);
      assert.match(arg(second, "-p"), /more work: site/);
      const started = r.seen.filter((s) => s.body && s.body.state === "started").map((s) => s.body.session_id);
      assert.equal(started.length, 2);
      assert.ok(started.every((id) => /^site-[0-9a-f]{12}$/.test(id)), `site sessions are named site-...: ${started}`);
      assert.ok(r.seen.filter((s) => s.body?.session_id).every((s) => s.body.lane === "any"), "the runner names the pool's lane");
    } finally {
      r.stop();
    }
  });
});

describe("the posting parser (Fill from a posting)", () => {
  it("starts a parser session on a parse_asked wake even when the app can't be asked: Haiku 5.5 at low effort, two tools, no web", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "parse_asked", project_id: "job-1" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.equal(arg(call, "--model"), "claude-haiku-5-5", "the parser is a Haiku 5.5 session");
    assert.equal(arg(call, "--effort"), "low");
    const system = systemOf(call);
    assert.match(system, /You split a posting into a role/);
    assert.doesNotMatch(system, /You are the scout|You judge titles|You are the analyst/);
    assert.equal(arg(call, "--tools"), "", "no built-in tools at all: no web, no shell, no files");
    assert.deepEqual(allowed(call), ["mcp__jobsearch__jobs_parse_next", "mcp__jobsearch__jobs_parse_report"]);
    assert.match(arg(call, "-p"), /wake parse_asked project job-1/);
    assert.match(arg(call, "-p"), /jobs\.parse_next/);
    assert.equal(arg(call, "--max-turns"), "17");
  });

  it("gives the same session the resume mode's instructions after the posting's, with the same two tools", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "parse_asked", project_id: "job-resume" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const system = systemOf(readCalls()[before]);
    const posting = system.indexOf("You split a posting into a role");
    const resume = system.indexOf("When the text is a resume");
    assert.ok(posting >= 0 && resume > posting, "the posting parser's instructions first, then the resume mode's");
    assert.match(system, /`kind` is `resume`/);
    assert.match(system, /Copy the person's words exactly/);
    assert.doesNotMatch(system, /<!--/, "the instruction files' header comments are not sent");
    assert.deepEqual(allowed(readCalls()[before]), ["mcp__jobsearch__jobs_parse_next", "mcp__jobsearch__jobs_parse_report"]);
    assert.equal(arg(readCalls()[before], "--tools"), "", "still no web, no shell, no files");
  });

  it("starts parser sessions while the app says parser, ahead of the scout, each named parser-...", async () => {
    // A session takes two answers (one when it starts, one for the chain after it): parser, parser, then the scout.
    const runner = await runnerFor("parser", ["parser", "parser", "parser", "search", "search", null]);
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "search_started", project_id: "run-p" }, { at: runner.at });
      await waitFor(() => readCalls().length === before + 3, 15000);
      const [first, second, third] = readCalls().slice(before);
      for (const call of [first, second]) {
        assert.equal(arg(call, "--model"), "claude-haiku-5-5");
        assert.equal(arg(call, "--effort"), "low");
        assert.match(systemOf(call), /You split a posting into a role/);
        assert.deepEqual(allowed(call), ["mcp__jobsearch__jobs_parse_next", "mcp__jobsearch__jobs_parse_report"]);
      }
      assert.match(arg(second, "-p"), /more work: parser/, "while a posting waits, the next session is the parser again");
      assert.match(systemOf(third), /You are the scout/);
      assert.equal(arg(third, "--model"), "sonnet-test", "the scout's own session is on the main model");
      const started = runner.seen.filter((s) => s.body && s.body.state === "started").map((s) => s.body.session_id);
      assert.deepEqual(started.map((id) => id.split("-")[0]), ["parser", "parser", "scout"]);
      assert.ok(started.slice(0, 2).every((id) => /^parser-[0-9a-f]{12}$/.test(id)), `parser sessions are named parser-...: ${started}`);
    } finally {
      runner.stop();
    }
  });

});

describe("each kind's own model and effort", () => {
  it("takes each kind's model and effort from its own settings", async () => {
    const kinds = ["parser", "checker", "titles", "researcher"];
    const settings = settingsWith({ kinds: Object.fromEntries(kinds.map((k) => [k, { model: `${k}-test`, effort: "medium" }])) });
    // The app names one kind of work at a time, once: the chain's ask after a session finds nothing.
    const app = { naming: null };
    const r = await runnerFor("kind-models", () => { const kind = app.naming; app.naming = null; return kind; }, { SCOUT_CLAUDE_BIN: finishing() }, { settings });
    try {
      for (const kind of kinds) {
        const before = readCalls().length;
        const asked = r.works();
        app.naming = kind;
        assert.equal((await wake({ mode: "scout", reason: "search_started", project_id: `run-${kind}` }, { at: r.at })).status, 202);
        await waitFor(() => readCalls().length === before + 1, 15000);
        const call = readCalls()[before];
        assert.equal(arg(call, "--model"), `${kind}-test`, `${kind}: its own model`);
        assert.equal(arg(call, "--effort"), "medium", `${kind}: its own effort`);
        // After a session that went well comes the chain's ask, which finds nothing: wait for it, so that it does not
        // take the next kind.
        await waitFor(() => r.works() === asked + 2);
        await waitFor(async () => (await health(r.at)).running === false);
      }
    } finally {
      r.stop();
    }
  });
});

describe("the role check (Check my roles)", () => {
  it("starts a checker session on a check_asked wake even when the app can't be asked: Haiku 5.5 at low effort, two tools, no web", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "check_asked", project_id: "check-1" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.equal(arg(call, "--model"), "claude-haiku-5-5", "the checker is a Haiku 5.5 session");
    assert.equal(arg(call, "--effort"), "low");
    const system = systemOf(call);
    assert.match(system, /You check the owner's role tabs/);
    assert.doesNotMatch(system, /You are the scout|You judge titles|You split a posting/);
    assert.equal(arg(call, "--tools"), "", "no built-in tools at all: no web, no shell, no files");
    assert.deepEqual(allowed(call), ["mcp__jobsearch__jobs_match_next", "mcp__jobsearch__jobs_match_report"]);
    assert.match(arg(call, "-p"), /wake check_asked project check-1/);
    assert.match(arg(call, "-p"), /jobs\.match_next/);
  });

});

describe("the runner saying it is up", () => {
  it("says idle to the app between sessions, with the scout's token, and not while a session runs", async () => {
    // A session takes two answers: the wake's own, then the chain's (nothing waits).
    const runner = await runnerFor("presence", ["search", null], { SCOUT_PRESENCE_SEC: "0.2" });
    const idles = () => runner.seen.filter((s) => s.body && s.body.state === "idle");
    try {
      await waitFor(() => idles().length > 0);
      const [ping] = idles();
      assert.equal(ping.url, "/api/v1/agent/heartbeat");
      assert.match(ping.body.session_id, /^runner-/);
      // Right after one, so the next is a fifth of a second away: the session starts before it.
      await wake({ mode: "scout", reason: "search_started", project_id: "run-i" }, { at: runner.at });
      await waitFor(() => runner.seen.some((s) => s.body && s.body.state === "ended"), 12000);
      const states = runner.seen.filter((s) => s.body && s.body.state).map((s) => s.body.state);
      const from = states.indexOf("started");
      const to = states.indexOf("ended");
      assert.ok(from >= 0 && to > from, `a session started and ended: ${states}`);
      assert.deepEqual(states.slice(from, to + 1).filter((s) => s === "idle"), [], "no idle ping while a session runs");
      const after = idles().length;
      await waitFor(() => idles().length > after, 5000); // and it goes on afterwards
    } finally {
      runner.stop();
    }
  });

  // The pool checks in every 2 minutes and says it is up every 2 minutes, on the same beat. The check-in
  // is already asking the app for work when the presence beat lands a millisecond later, so `running` was true and the
  // beat was skipped, every time: the app heard no idle word from the pool and its Agents page said Offline.
  it("says idle on a check-in that finds nothing, though its own beat lands while that check-in is asking", async () => {
    const runner = await runnerFor("presence-on-the-beat", [], {
      SCOUT_CHECK_IN_MIN: "0.025", SCOUT_PRESENCE_SEC: "1.5",
    }, { delayMs: 400 }); // each ask for work takes 400 ms, so the beat always lands in the middle of one
    const idles = () => runner.seen.filter((s) => s.body && s.body.state === "idle");
    try {
      await waitFor(() => runner.works() >= 3); // it is asking for work all the while, and nothing waits
      await waitFor(() => idles().length >= 2);
      for (const ping of idles()) assert.equal(ping.body.session_id, "runner-idle");
    } finally {
      runner.stop();
    }
  });
});

describe("the title pass (docs/PRD.md 30.1)", () => {
  it("starts a title session when the app says titles: Haiku 5.5 at low effort, its own instructions, two tools and no web", async () => {
    // A session takes two answers (one when it starts, one for the chain after it): titles, titles, then the search.
    const runner = await runnerFor("titles", ["titles", "titles", "titles", "search", "search", null]);
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "search_started", project_id: "run-t" }, { at: runner.at });
      await waitFor(() => readCalls().length === before + 3, 15000);
      const [first, second, third] = readCalls().slice(before);
      for (const call of [first, second]) {
        assert.equal(arg(call, "--model"), "claude-haiku-5-5", "the title pass is a Haiku 5.5 session");
        assert.equal(arg(call, "--effort"), "low");
        const system = systemOf(call);
        assert.match(system, /You judge titles/);
        assert.doesNotMatch(system, /You are the scout|You are the analyst/);
        assert.equal(arg(call, "--tools"), "", "no built-in tools at all: no web, no shell, no files");
        assert.deepEqual(allowed(call), ["mcp__jobsearch__jobs_titles_next", "mcp__jobsearch__jobs_titles_report"]);
        assert.match(arg(call, "-p"), /jobs\.titles_next/);
      }
      assert.match(arg(second, "-p"), /more work: titles/, "while titles wait, the next session is the title pass again");
      assert.match(systemOf(third), /You are the scout/, "then the scout's turn");
      const started = runner.seen.filter((s) => s.body && s.body.state === "started").map((s) => s.body.session_id);
      assert.deepEqual(started.map((id) => id.split("-")[0]), ["titles", "titles", "scout"]);
      assert.ok(started.slice(0, 2).every((id) => /^titles-[0-9a-f]{12}$/.test(id)), `title sessions are named titles-...: ${started}`);
    } finally {
      runner.stop();
    }
  });

});

describe("the employer researcher (docs/PRD.md path 36)", () => {
  it("starts a researcher session on an employers_asked wake even when the app can't be asked: Haiku 5.5 at low effort, its two tools and the public web", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "employers_asked", project_id: "employer-1" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.equal(arg(call, "--model"), "claude-haiku-5-5", "the researcher is a small Haiku 5.5 session");
    assert.equal(arg(call, "--effort"), "low");
    const system = systemOf(call);
    assert.match(system, /# Researching an employer/);
    assert.doesNotMatch(system, /You are the scout|You judge titles|You split a posting|# Researching a role/);
    assert.equal(arg(call, "--tools"), "WebSearch,WebFetch", "the public web, read-only: no shell and no files");
    assert.deepEqual(allowed(call), [
      "mcp__jobsearch__jobs_employer", "mcp__jobsearch__jobs_employer_report", "WebSearch", "WebFetch",
    ]);
    assert.match(arg(call, "-p"), /wake employers_asked project employer-1/);
    assert.match(arg(call, "-p"), /jobs\.employer/);
  });

});

describe("the mail reader (docs/PRD.md path 14)", () => {
  it("starts a mail session on a mail_asked wake: Haiku 5.5 at low effort, its two tools and no web at all", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "mail_asked", project_id: "mail-1" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.equal(arg(call, "--model"), "claude-haiku-5-5", "the mail reader is a small Haiku 5.5 session");
    assert.equal(arg(call, "--effort"), "low");
    const system = systemOf(call);
    assert.match(system, /# Reading the owner's job mail/);
    assert.doesNotMatch(system, /You are the scout|# Researching an employer|# Researching a role/);
    assert.deepEqual(allowed(call), ["mcp__jobsearch__jobs_mail", "mcp__jobsearch__jobs_mail_report"],
      "nothing in a message is opened: no web tools, no shell and no files");
    assert.match(arg(call, "-p"), /wake mail_asked project mail-1/);
    assert.match(arg(call, "-p"), /jobs\.mail/);
  });
});

describe("Find Gaps", () => {
  it("starts a gaps session on a gaps_asked wake even when the app can't be asked: the main model, its three tools and the public web", async () => {
    const before = readCalls().length;
    assert.equal((await wake({ mode: "scout", reason: "gaps_asked", project_id: "gaps-1" })).status, 202);
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.equal(arg(call, "--model"), "sonnet-test", "Find Gaps grades against the whole master: the main model");
    const system = systemOf(call);
    assert.match(system, /Finding the gaps between a kind of job and the master resume/);
    assert.doesNotMatch(system, /You are the scout|You judge titles|You split a posting/);
    assert.equal(arg(call, "--tools"), "WebSearch,WebFetch", "the public web, read-only: no shell and no files");
    assert.deepEqual(allowed(call), [
      "mcp__jobsearch__jobs_gaps", "mcp__jobsearch__jobs_gaps_progress", "mcp__jobsearch__jobs_gaps_report",
      "WebSearch", "WebFetch",
    ]);
    assert.match(arg(call, "-p"), /wake gaps_asked project gaps-1/);
    assert.match(arg(call, "-p"), /jobs\.gaps/);
  });

});

describe("a recipe to write", () => {
  it("starts a parser session on the main model when the app's answer names sonnet, and an ordinary one on the parser's Haiku", async () => {
    const r = await runnerFor("parser-sonnet", [{ next: "parser", model: "sonnet" }, { next: "parser" }, { next: "parser" }, null]);
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "search_started", project_id: "run-ps" }, { at: r.at });
      await waitFor(() => readCalls().length >= before + 2, 15000);
      const [recipe, ordinary] = readCalls().slice(before);
      assert.equal(arg(recipe, "--model"), "sonnet-test", "the recipe's session runs on the main model");
      assert.equal(arg(ordinary, "--model"), "claude-haiku-5-5", "any other parse job keeps the parser's Haiku");
      assert.match(systemOf(recipe), /site's recorded traffic/, "the recipe mode's instructions are in its prompt");
    } finally {
      r.stop();
    }
  });
});

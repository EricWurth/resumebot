// Tests for scout.mjs, part of what was one file: see scout.test-support.mjs for the runner they share and its helpers.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, it, before, after } from "node:test";
import { WINDOWS, sleep, dir, readCalls, waitFor, wake, arg, systemOf, assertOnlyTheRunnerCanRead, alive, settingsWith, SEAT, seatReply, search, health, ended, fakeClaude, sleepy, failing, garbling, finishing, runnerFor, runner } from "./scout.test-support.mjs";

describe("what the scout declares about itself", () => {
  it("states the machine, runtime, model, engine and that it takes one task at a time, once, on start", async () => {
    const r = await runnerFor("declare", [], { SCOUT_HOST: "test-host", SCOUT_ENGINE: "A test subscription" });
    try {
      await waitFor(() => r.seen.length > 0);
      const [call] = r.seen;
      assert.equal(call.method, "POST");
      assert.equal(call.url, "/api/v1/agent/capabilities");
      assert.equal(call.auth, "Bearer ptok");
      assert.equal(call.body.host, "test-host");
      assert.equal(call.body.runtime, "Claude Code");
      assert.equal(call.body.engine, "A test subscription");
      assert.equal(call.body.model_name, "sonnet-test", "the main model the app says");
      assert.equal(call.body.hosting, "hosted");
      assert.equal(call.body.concurrency, 1);
      assert.match(call.body.usage_limit, /usage limit/);
      assert.equal("context_window_tokens" in call.body, false, "no window is invented");
      await sleep(300);
      assert.equal(r.seen.length, 1, "declared once, not on every check-in");
    } finally {
      r.stop();
    }
  });

  it("runs on the model the app says (Agent Settings), declared and passed to the main sessions, whatever its environment holds", async () => {
    const chosen = { model: "claude-opus-5-5", effort: "high" };
    const r = await runnerFor("default-model", ["analysis", null], {
      SCOUT_MODEL: "from-the-environment", SCOUT_EFFORT: "low", SCOUT_MAX_TURNS: "3", SCOUT_RUN_TIMEOUT_MIN: "9",
    }, { settings: settingsWith({ kinds: { main: chosen }, most_steps: 123 }) });
    try {
      const before = readCalls().length;
      await waitFor(() => r.seen.length > 0);
      assert.equal(r.seen[0].url, "/api/v1/agent/capabilities");
      assert.equal(r.seen[0].body.model_name, "claude-opus-5-5");
      assert.equal(r.asksForSettings[0].auth, "Bearer ptok", "it asks with the agent token");
      await wake({ mode: "scout", reason: "search_started", project_id: "run-dm" }, { at: r.at });
      await waitFor(() => readCalls().length === before + 1, 15000);
      const call = readCalls()[before];
      assert.equal(arg(call, "--model"), "claude-opus-5-5", "the app's choice, not the environment's");
      assert.equal(arg(call, "--effort"), "high");
      assert.equal(arg(call, "--max-turns"), "123", "the app's most steps, not SCOUT_MAX_TURNS");
      assert.ok(r.asksForSettings.length >= 2, "asked again for the session, so a change on the screen reaches the next one");
    } finally {
      r.stop();
    }
  });

  it("starts no session while the app has never said what the sessions run on", async () => {
    const r = await runnerFor("no-settings", ["analysis", null], {}, { settings: {} });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "search_started", project_id: "run-ns" }, { at: r.at });
      await waitFor(() => /can't be asked what a session runs on/.test(r.log()), 15000);
      assert.equal(readCalls().length, before, "no Claude was started");
    } finally {
      r.stop();
    }
  });

});

describe("the instructions a session starts with (docs/PRD.md 16.1)", () => {
  // A runner against a fake app whose instruction answer is `instructions` (or a refusal when null); one search waits.
  async function sessionWith(tag, instructions) {
    const reply = (url) => (url.startsWith("/api/v1/agent/instructions")
      ? { status: instructions ? 200 : 503, json: instructions ?? {} }
      : undefined);
    const r = await runnerFor(tag, ["search"], {}, { reply });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "search_started", project_id: "p-edit" }, { at: r.at });
      await waitFor(() => readCalls().length === before + 1, 12000);
      return { system: systemOf(readCalls()[before]), seen: r.seen.map((s) => s.url) };
    } finally {
      r.stop();
    }
  }

  it("sends the version the owner saved in the app, not the image's file", async () => {
    const { system, seen } = await sessionWith("edited", {
      files: { "jobsearch.scout.instructions.md": { text: "You are the owner's edited scout.", version: 3 } },
    });
    assert.ok(seen.some((u) => u.startsWith("/api/v1/agent/instructions?names=jobsearch.scout.instructions.md")));
    assert.equal(system, "You are the owner's edited scout.");
  });

  // The owner's stable material (the analyst's resume, scoring and response shape) goes at the end of the system prompt,
  // and the session names its digest, so the app's tools leave it out of their replies for this session alone.
  async function analystWith(tag, context) {
    const reply = (url) => (url.startsWith("/api/v1/agent/context")
      ? { status: context ? 200 : 503, json: context ?? {} }
      : undefined);
    const r = await runnerFor(tag, ["analysis"], {}, { reply });
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-ctx" }, { at: r.at });
      await waitFor(() => readCalls().length === before + 1, 12000);
      const config = JSON.parse(readFileSync(r.mcpConfig, "utf8"));
      return { system: systemOf(readCalls()[before]), header: config.mcpServers.jobsearch.headers["X-Context"],
        seen: r.seen.map((s) => s.url) };
    } finally {
      r.stop();
    }
  }

  it("puts the owner's stable material at the end of the analyst's system prompt and names its digest", async () => {
    const { system, header, seen } = await analystWith("owner-context", {
      text: "# Owner context\n\n## master_resume\n\nThe resume.", digest: "abc123",
    });
    assert.ok(seen.some((u) => u.startsWith("/api/v1/agent/context?kind=analysis")));
    assert.match(system, /You are the analyst/);
    assert.ok(system.endsWith("# Owner context\n\n## master_resume\n\nThe resume."), "after the instructions, the cached prefix");
    assert.equal(header, "abc123");
  });

  it("names no digest when the app can't give the material, so its tools send it in their replies", async () => {
    const { system, header } = await analystWith("no-owner-context", null);
    assert.match(system, /You are the analyst/);
    assert.doesNotMatch(system, /Owner context/);
    assert.equal(header, undefined);
  });

  it("falls back to the image's file for a file the app has no text for, and when the app refuses", async () => {
    const missing = await sessionWith("missing", { files: {} });
    assert.match(missing.system, /You are the scout/);
    const refused = await sessionWith("refused", null);
    assert.match(refused.system, /You are the scout/);
    assert.doesNotMatch(refused.system, /edited scout/);
  });
});

// Instruction files have no limit on their size. The kernel refuses one
// command-line argument over 131,072 bytes (E2BIG), so the instructions reach Claude as a file, never as an argument.
describe("the instructions reach Claude as a file, never on the command line", () => {
  // The file the runner writes for a session lies beside its MCP config (`SYSTEM_FILE` in scout.mjs).
  const systemFileOf = (r) => r.mcpConfig.replace(/\.json$/, ".system.md");
  const stripped = (name) => readFileSync(join(dir, "instructions", name), "utf8").replace(/^\s*<!--[\s\S]*?-->\s*/, "").trim();

  it("starts a session with --append-system-prompt-file and no --append-system-prompt; the file holds the joined instructions", async () => {
    const before = readCalls().length;
    await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-by-file" });
    await waitFor(() => readCalls().length === before + 1);
    const call = readCalls()[before];
    assert.ok(call.argv.includes("--append-system-prompt-file"), "the instructions are named by file");
    assert.ok(!call.argv.includes("--append-system-prompt"), "and never given on the command line");
    assert.equal(arg(call, "--append-system-prompt-file"), call.systemFile);
    assert.ok(!call.argv.some((a) => a.includes("You are the analyst")), "no argument holds the instructions themselves");
    assert.equal(
      call.system,
      [stripped("jobsearch.analyst.instructions.md"), stripped("jobsearch.scoring.instructions.md")].join("\n\n"),
      "the kind's own file, then the shared one, joined as they always were",
    );
  });

  it("writes the file for its owner alone, and removes it once the session ended", async () => {
    const r = await runnerFor("system-file-ended", ["analysis"]);
    try {
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-ended" }, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
      const call = readCalls()[before];
      assert.equal(call.systemFile, systemFileOf(r), "the file lies beside the runner's MCP config");
      assertOnlyTheRunnerCanRead(call.systemAccess, call.systemFile, "the instructions file");
      assertOnlyTheRunnerCanRead(call.mcpAccess, call.mcpFile, "the MCP config, which holds the app's token");
      await waitFor(() => ended(r));
      assert.equal(existsSync(call.systemFile), false, "gone once the session ended");
    } finally {
      r.stop();
    }
  });

  it("replaces a file a killed runner left behind, and still writes it for its owner alone", async () => {
    const r = await runnerFor("system-file-left", ["analysis"]);
    try {
      // A file that already exists keeps the access it was made with, so the runner must not write over it.
      writeFileSync(systemFileOf(r), "Text left by a runner that was killed.");
      if (WINDOWS) execFileSync("icacls", [systemFileOf(r), "/grant", "*S-1-1-0:R"], { stdio: "ignore" }); // Everyone, read
      else chmodSync(systemFileOf(r), 0o644);
      const before = readCalls().length;
      await wake({ mode: "scout", reason: "analysis_asked", project_id: "role-left" }, { at: r.at });
      await waitFor(() => readCalls().length === before + 1);
      const call = readCalls()[before];
      assert.match(call.system, /You are the analyst/);
      assert.doesNotMatch(call.system, /left by a runner that was killed/);
      assertOnlyTheRunnerCanRead(call.systemAccess, call.systemFile, "the new file, though the old one was open to all");
      await waitFor(() => ended(r));
      assert.equal(existsSync(call.systemFile), false);
    } finally {
      r.stop();
    }
  });

  it("removes the file when the session failed, when it was stopped at the run limit, and when it could not start", async () => {
    // A session that exits with an error.
    const failed = await runnerFor("system-file-failed", ["search"], { SCOUT_CLAUDE_BIN: failing("claude-file-failed").bin });
    // A session stopped at the run limit.
    const stopped = await runnerFor("system-file-stopped", ["search"], { SCOUT_CLAUDE_BIN: sleepy("claude-file-stopped").bin }, {
      settings: settingsWith({ longest_session_minutes: 0.02 }),
    });
    // A claude that is not there at all.
    const missing = await runnerFor("system-file-missing", ["search"], { SCOUT_CLAUDE_BIN: join(dir, "no-such-claude") });
    try {
      const before = readCalls().length;
      await wake(search, { at: failed.at });
      await wake(search, { at: stopped.at });
      await wake(search, { at: missing.at });
      await waitFor(() => readCalls().length === before + 2);
      for (const r of [failed, stopped, missing]) await waitFor(() => ended(r), 12000);
      assert.match(failed.log(), /run failed; it starts no chain/);
      assert.match(stopped.log(), /TIMED OUT/);
      assert.match(missing.log(), /run end .*exit=-1/);
      for (const r of [failed, stopped, missing]) assert.equal(existsSync(systemFileOf(r)), false, r.log());
      for (const call of readCalls().slice(before)) assert.match(call.system, /You are the scout/);
    } finally {
      failed.stop();
      stopped.stop();
      missing.stop();
    }
  });

  it("starts a session whose joined instructions are 300,000 bytes, far over a command line's one-argument limit", async () => {
    const big = `You are the owner's long scout. ${"One more sentence the owner wrote. ".repeat(8600)}`;
    assert.ok(Buffer.byteLength(big) > 300_000 && Buffer.byteLength(big) > 131_072);
    const reply = (url) => (url.startsWith("/api/v1/agent/instructions")
      ? { json: { files: { "jobsearch.scout.instructions.md": { text: big, version: 2 } } } }
      : undefined);
    const r = await runnerFor("system-file-big", ["search"], {}, { reply });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => readCalls().length === before + 1, 12000);
      const call = readCalls()[before];
      assert.equal(call.system, big.trim(), "the whole text reached the session");
      assert.doesNotMatch(r.log(), /E2BIG|Argument list too long|run failed/);
    } finally {
      r.stop();
    }
  });
});

describe("what a session is sent, per kind of session (the token efficiency plan spec, step 1)", () => {
  const configFolder = () => mkdtempSync(join(dir, "claude-folder-"));
  // A fake `claude` that notes what the settings and the environment it was started with said (the tools are named as Claude Code writes them).
  const noting = (name, folder, after = `console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "done" })); process.exit(0);`) => {
    const noted = join(dir, `${name}.env.json`);
    const fake = fakeClaude(name, `
let settings = null;
try { settings = JSON.parse(fs.readFileSync(${JSON.stringify(join(folder, "settings.json"))}, "utf8")); } catch {}
fs.writeFileSync(${JSON.stringify(noted)}, JSON.stringify({ ttl: process.env.CLAUDE_CODE_PROMPT_CACHE_TTL || null,
  mark: process.env.SCOUT_END_MARK || null, settings }));
${after}`);
    return { ...fake, noted: () => JSON.parse(readFileSync(noted, "utf8")) };
  };
  const endedCount = (r) => r.seen.filter((s) => s.body?.state === "ended").length;

  it("keeps a lane's prompt cache for 5 minutes and puts the end-of-work hook in its Claude folder, keeping what was there", async () => {
    const folder = configFolder();
    writeFileSync(join(folder, "settings.json"), JSON.stringify({
      theme: "dark", hooks: { PostToolUse: [{ matcher: "Bash", hooks: [{ type: "command", command: "echo mine" }] }] },
    }));
    const fake = noting("claude-settings", folder);
    const r = await runnerFor("settings", ["analysis", null, "analysis"], { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_CLAUDE_CONFIG_DIR: folder });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => endedCount(r) >= 1);
      const { settings } = fake.noted();
      assert.equal(settings.promptCacheTtl, "5m");
      assert.equal(settings.theme, "dark", "what the folder held stays");
      const [mine, ours] = settings.hooks.PostToolUse;
      assert.equal(mine.hooks[0].command, "echo mine");
      assert.match(ours.matcher, /mcp__jobsearch__jobs_analysis_submit/);
      assert.doesNotMatch(ours.matcher, /jobs_packet/, "no packet tool ends a session any more");
      assert.doesNotMatch(ours.matcher, /jobs_read_next/, "no reader tool ends a session any more");
      assert.match(ours.matcher, /mcp__resumebot-browser__browser_next_item/);
      assert.match(ours.hooks[0].command, /end-session\.mjs"$/);
      assert.ok(!ours.hooks[0].command.includes("\\"), "forward slashes: Claude Code runs the command in a Unix shell");
      // Each session writes it again over the folder's own: one copy of the hook, never two.
      await wake(search, { at: r.at });
      await waitFor(() => endedCount(r) >= 2);
      const again = JSON.parse(readFileSync(join(folder, "settings.json"), "utf8"));
      assert.equal(again.hooks.PostToolUse.filter((e) => JSON.stringify(e).includes("end-session.mjs")).length, 1);
    } finally {
      r.stop();
    }
  });

  it("treats a session its hook ended as a finished one: no failure", async () => {
    const folder = configFolder();
    // What a session whose hook stopped it may leave: a failing exit and an error result. The hook's note says it was a finish.
    const fake = noting("claude-hook-ended", folder, `
fs.writeFileSync(process.env.SCOUT_END_MARK, "mcp__jobsearch__jobs_analysis_submit\\n");
console.log(JSON.stringify({ num_turns: 3, is_error: true, result: "" })); process.exit(1);`);
    const r = await runnerFor("hook-ended", ["analysis"], { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_CLAUDE_CONFIG_DIR: folder });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => endedCount(r) >= 1);
      assert.match(r.log(), /ended by the hook after mcp__jobsearch__jobs_analysis_submit/);
      assert.doesNotMatch(r.log(), /run failed/);
      assert.ok(!existsSync(fake.noted().mark), "the note is removed with the session");
    } finally {
      r.stop();
    }
  });

  it("a session that failed with no note from the hook is still a failure", async () => {
    const folder = configFolder();
    const fake = noting("claude-no-note", folder, `console.error("boom"); process.exit(1);`);
    const r = await runnerFor("no-note", ["analysis"], { SCOUT_CLAUDE_BIN: fake.bin, SCOUT_CLAUDE_CONFIG_DIR: folder });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => /run failed/.test(r.log()));
    } finally {
      r.stop();
    }
  });

  it("names each kind's own tools to the app's door, which lists a session no others", async () => {
    for (const [work, tools] of [
      ["analysis", "jobs_analysis,jobs_analysis_submit"],
      ["titles", "jobs_titles_next,jobs_titles_report"],
    ]) {
      const r = await runnerFor(`x-tools-${work}`, [work], { SCOUT_CLAUDE_BIN: finishing() });
      try {
        await wake(search, { at: r.at });
        await waitFor(() => endedCount(r) >= 1);
        const config = JSON.parse(readFileSync(r.mcpConfig, "utf8"));
        assert.equal(config.mcpServers.jobsearch.headers["X-Tools"], tools, work);
      } finally {
        r.stop();
      }
    }
  });

  it("runs a seat as one turn: the app's own system text, its prompt on stdin, its model and effort, no tools, no MCP door, caching on", async () => {
    const r = await runnerFor("seat-turn", ["seat"], { SCOUT_CLAUDE_BIN: finishing() }, { reply: seatReply });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => endedCount(r) >= 1);
      const call = readCalls()[before];
      assert.equal(systemOf(call), "Seat system text.");
      assert.ok(call.argv.includes("--system-prompt-file"));
      assert.ok(!call.argv.includes("--append-system-prompt-file"), "the app's text is the whole system prompt");
      assert.equal(call.stdin, "Write the resume.", "the prompt is sent on stdin");
      assert.equal(arg(call, "-p"), "--model", "-p has no text after it: the command line holds no prompt");
      assert.ok(!call.argv.includes("Write the resume."));
      assert.equal(arg(call, "--model"), "opus-test");
      assert.equal(arg(call, "--effort"), "high");
      assert.equal(arg(call, "--tools"), "", "no tools at all");
      assert.ok(call.argv.includes("--strict-mcp-config"));
      assert.ok(!call.argv.includes("--mcp-config") && !call.argv.includes("--allowedTools"), "no door to the app");
      assert.equal(arg(call, "--output-format"), "json");
      assert.equal(call.cache, null, "prompt caching is not switched off for a seat (2026-12-01: its stable text is read from the cache)");
      assert.equal(call.mcpFile, null);
      assert.equal(existsSync(r.mcpConfig), false, "no MCP config was written for it");
    } finally {
      r.stop();
    }
  });

  it("runs a seat on the model the app names, and one with no effort without --effort", async () => {
    const plain = { ...SEAT, id: "seat-2", model: "seat-sonnet-test", effort: null };
    const r = await runnerFor("seat-sonnet", ["seat"], { SCOUT_CLAUDE_BIN: finishing() }, {
      reply: (url) => (url.endsWith("/seat/take") ? { json: { seat: plain } } : undefined),
    });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => endedCount(r) >= 1);
      const call = readCalls()[before];
      assert.equal(arg(call, "--model"), "seat-sonnet-test");
      assert.ok(!call.argv.includes("--effort"));
    } finally {
      r.stop();
    }
  });

  it("takes the seat after saying it started, answers it with Claude's text and its spend, and reports the writer", async () => {
    const fake = fakeClaude("claude-seat-answer", `console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "The resume.", total_cost_usd: 0.5, usage: { input_tokens: 10, output_tokens: 20 } })); process.exit(0);`);
    const r = await runnerFor("seat-answer", ["seat", null], { SCOUT_CLAUDE_BIN: fake.bin }, { reply: seatReply });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      const paths = r.seen.filter((s) => s.body && !s.url.endsWith("/capabilities")).map((s) => `${s.body.state || ""}${s.url.replace(/^\/api\/v1\/agent\/heartbeat$/, "")}`);
      assert.deepEqual(paths.filter((p) => p !== "alive"), ["started", "/api/v1/agent/seat/take", "/api/v1/agent/seat/seat-1/answer", "ended"]);
      const sessionId = r.seen.find((s) => s.body?.state === "started").body.session_id;
      assert.match(sessionId, /^writer-[0-9a-f]{12}$/);
      const take = r.seen.find((s) => s.url.endsWith("/seat/take"));
      assert.equal(take.method, "POST");
      assert.equal(take.auth, "Bearer ptok");
      assert.deepEqual(take.body, { session: sessionId });
      const answer = r.seen.find((s) => s.url.endsWith("/seat/seat-1/answer"));
      assert.equal(answer.auth, "Bearer ptok");
      assert.deepEqual(answer.body, { session: sessionId, text: "The resume.", spend: { cost_usd: 0.5, input_tokens: 10, output_tokens: 20 } });
      const end = r.seen.find((s) => s.body?.state === "ended");
      assert.deepEqual(end.body.spend, { cost_usd: 0.5, input_tokens: 10, output_tokens: 20 }, "the end carries the spend, as any session's does");
    } finally {
      r.stop();
    }
  });

  it("sends a long seat prompt whole on stdin, past the Windows command line's cap", async () => {
    const long = "A role's posting. ".repeat(6000); // over 100,000 characters
    const r = await runnerFor("seat-long", ["seat"], { SCOUT_CLAUDE_BIN: finishing() }, {
      reply: (url) => (url.endsWith("/seat/take") ? { json: { seat: { ...SEAT, prompt: long } } } : undefined),
    });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => endedCount(r) >= 1);
      assert.equal(readCalls()[before].stdin, long);
    } finally {
      r.stop();
    }
  });

  it("answers and ends a seat with the cache's read and written tokens beside the token counts", async () => {
    const fake = fakeClaude("claude-seat-cache", `console.log(JSON.stringify({ num_turns: 1, is_error: false, result: "The resume.", total_cost_usd: 0.5, usage: { input_tokens: 10, cache_read_input_tokens: 300, cache_creation_input_tokens: 40, output_tokens: 20 } })); process.exit(0);`);
    const r = await runnerFor("seat-cache", ["seat", null], { SCOUT_CLAUDE_BIN: fake.bin }, { reply: seatReply });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      const spend = { cost_usd: 0.5, input_tokens: 350, output_tokens: 20, cache_read_tokens: 300, cache_write_tokens: 40 };
      assert.deepEqual(r.seen.find((s) => s.url.endsWith("/seat/seat-1/answer")).body.spend, spend);
      assert.deepEqual(r.seen.find((s) => s.body?.state === "ended").body.spend, spend);
    } finally {
      r.stop();
    }
  });

  it("answers a seat with the reason when Claude failed or printed no result, and chains no more sessions", async () => {
    for (const [name, fake, reason] of [
      ["error", fakeClaude("claude-seat-error", `console.log(JSON.stringify({ is_error: true, result: "Overloaded" })); process.exit(1);`), /Overloaded/],
      ["garbled", garbling("claude-seat-garbled"), /printed no result/],
    ]) {
      const r = await runnerFor(`seat-${name}`, ["seat", "seat"], { SCOUT_CLAUDE_BIN: fake.bin }, { reply: seatReply });
      try {
        await wake(search, { at: r.at });
        await waitFor(() => ended(r));
        const answer = r.seen.find((s) => s.url.endsWith("/seat/seat-1/answer"));
        assert.ok(answer, name);
        assert.match(answer.body.error, reason, name);
        assert.equal(typeof answer.body.text, "string");
        assert.match(r.log(), /run failed; it starts no chain/);
        assert.equal(r.works(), 1, `${name}: the app was not asked for more work`);
      } finally {
        r.stop();
      }
    }
  });

  it("ends quietly, still saying it ended, when no seat is waiting", async () => {
    const r = await runnerFor("seat-none", ["seat", "seat"], { SCOUT_CLAUDE_BIN: finishing() }, {
      reply: (url) => (url.endsWith("/seat/take") ? { json: { seat: null } } : undefined),
    });
    try {
      const before = readCalls().length;
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      await waitFor(async () => (await health(r.at)).running === false);
      assert.equal(readCalls().length, before, "Claude was not started");
      assert.match(r.log(), /no seat is waiting/);
      assert.ok(!r.seen.some((s) => /\/answer$/.test(s.url)));
      assert.equal(r.works(), 1, "no chain: nothing came of the session");
    } finally {
      r.stop();
    }
  });

  it("does not fail the run when the seat's answer is refused", async () => {
    const r = await runnerFor("seat-refused", ["seat", null], { SCOUT_CLAUDE_BIN: finishing() }, {
      reply: (url) => (url.endsWith("/answer") ? { status: 409, json: {} } : seatReply(url)),
    });
    try {
      await wake(search, { at: r.at });
      await waitFor(() => ended(r));
      assert.match(r.log(), /the answer to seat seat-1 was refused: 409/);
      assert.doesNotMatch(r.log(), /run failed/);
    } finally {
      r.stop();
    }
  });
});

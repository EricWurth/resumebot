# Architecture

How the app in `app/` is built, in a page. It names the parts and what each is responsible for, not every file: the code
moves, and these responsibilities do not. The app's words (role, gate, mission, packet and the rest) are in
[`../GLOSSARY.md`](../GLOSSARY.md).

## The parts

```
 your browser
      |
 page program (FastAPI, :8430)      the page, every read and click, the live stream, the owner door
      ^      |
      |      |  one small datagram "look" up, a bell down: hints, never the record
      |      v
 engine program (FastAPI, :8530)    the schedule, the work queue, the fetchers, the process engine,
      |        \                    the doors the agents use (scout and browser)
 SQLite file    five lanes (Node)   each starts headless Claude Code sessions on your own subscription
 (WAL, local)                       and talks to the app only through the engine's doors
```

Everything runs on your PC, bound to `127.0.0.1`, started and stopped by one launcher, `app/scripts/local/stack.py`. No
database server and no container is involved.

- **The page.** React, Vite and TypeScript (`app/frontend/`), built once at install and served by the page program. It
  holds no rules: it shows what the API sends and sends back what you changed. One screen each for My Resume, Search
  Settings, Pipeline, Employers, Notifications and Agent Settings.
- **The page program** (`app/backend/app/jobsearch/page.py`). Serves the page, every read, every click of yours, the live
  stream and the owner door. It runs no schedule and no work, so the page keeps answering while the engine is busy,
  stopped or restarting.
- **The engine program** (`engine.py`, the page's port plus 100). Runs the schedule, the work queue, the fetchers that
  read public job pages, and the doors the agents use. When it commits something you can see, it sends the page one small
  datagram (ids, never row data), and the page reads the rows and pushes them to the open screens. A hint can be lost, so
  nothing that matters travels only by hint: the record is a row first, and one `resync` makes the screens read again.
  What starts when: the start-up fix-ups (each timed in the log) run before the port binds and re-gate nothing; once the
  engine serves, one background task (`research/keep_current.py`) resumes the re-gate of stops under an older Hard pass
  (closed postings and roles are never read) and ends between slices when the engine is told to stop.
  The engine also keeps a per-day tally (`work/day_tally.py`, 2.51.0): the day's running numbers (plain reads and bytes,
  page loads, the hosts reached, the page browser's use by caller, the hours a mission was held, what a read owed and did)
  are added in memory and flushed once a minute and once at stop into one engine fact a day, `tally:<yyyy-mm-dd>` (the
  owner's calendar day), so a restart loses none of them. The page program never flushes it, and the fact is kept, one
  row a day (docs/PRD.md 28.8c).
  Inside the Research employers ticked hours the catch-up's job-system look is one more background task of the engine
  (`missions/catch_up.py`, 2.51.0): one loop that takes the next chunk of 20 employers the moment the last is stored, ends
  when none is left, the hour ends, activity is paused or the page browser or our own line is unavailable, and is
  stopped at the engine's end before the tunnel meter and the tally's last flush (docs/PRD.md 25.14). The schedule pass
  starts it and never waits for it. Each look keeps the domain's natural gap and logs one `employer.look` line.
  The owner's measures are read, never written, by the page's side: `GET /missions` gives each mission a `today`
  (hours ticked, ran and not run, idle runs, what the read left, the page browser summed over its callers, up to three
  did-not-run lines) and the owner door's `night.summary` carries the run counts, the totals by mission, the page
  browser's use by caller, the held hours and what the night left (`missions/measures.py`; docs/PRD.md 25.14, 50.5). The
  Schedule tab shows a short part of it under each grid and leaves the machine counters to the door.
  **Figures** (2.52.0, `app/backend/app/jobsearch/figures/`): one registry (`Figure`, `register`, `SECTIONS`, `door`) that every
  night measure plugs into, one module each (by_job, sessions, site_learning, refusals, funnel, launch, backlog, silent,
  storage, rescore, claude_yield, owner_waits), in the order of the measures report. `night.summary` returns what `door`
  collects under `measures`: a section runs on a reader session, takes no turn, writes nothing, says nothing (None) for a day that
  recorded nothing, and one that raises is logged and left out. A recording is a `day_tally` add at the place the event
  happens (host_stops, session_lifecycle, the re-gate, the backup, the housekeeping ticks), never a new column. In 2.52.0 the figures
  were door only. **Measure lines** (2.53.0, `figures/lines/`, `routes/measure_lines.py`): one builder for each screen (cost, limits,
  where, pipeline, launch, profile) maps a few figures, read with `figures.door_of(names)`, to the plain numbers a screen words, and
  `GET /api/v1/measures/{screen}` is the page program's one read of them: a reader (`ReadSession`), no writer's turn, no call to the
  engine (a part that is null today is taken from the last finished night). The frontend's `useMeasureLines` and `MeasureLine`
  render them; a failed read or a null part leaves the line out (docs/PRD.md 50.5b). `night.verdict`
  (`owner_actions/night_verdict.py`) is a read-only owner action over the same day's records, and the `sys` window of the memory
  sampler adds `outside_top5`, the five largest programs outside the app at the window's peak (`night.sys`, logging only).
- **The database.** One SQLite file in your data folder, in WAL mode. Each program writes one transaction at a time, and a
  transaction is held only for its database work, never across a network read. The schema is Alembic's
  (`app/backend/migrations/`), applied at start; migrations only go forward. One engine runs on a file at a time: a second
  start on the same data folder is refused. Backups are made with SQLite's online backup, compressed, in the data folder's `backups/`: by the engine after each night's run (`app/backend/app/jobsearch/work/night_backup.py`, the process `nightly_backup.bpmn`) and before an update (`scripts/backup_local.py`), through one implementation (`scripts/lib/backupfile.py`); 7 days are kept (PRD 17.11).
- **The five lanes** (`app/scout/`). Node runners that each wait for work and start a headless Claude Code session when the
  app has some: one for searching, two for analysis, one for the owner's own asks and one for writing. A session gets only
  the app's door and its instructions (`app/instructions/`), no files and no shell.
- **The doors.** MCP servers on the app. The scout door and the browser door are the agents'. The owner door is yours: four
  tools, `actions.list`, `act.read`, `act.do` and `act.job`, through which your own Claude runs the app's actions, among them the reads `launch.kpis` and `packets.outcomes` (what became of the applications each writer variant sent, PRD 10.6, 50.5). See
  [`connect-claude.md`](connect-claude.md) and [`agent-guide.md`](agent-guide.md).
- **The page browser** (Camoufox, `browser/camoufox.py`) is the app's one browser (the owner, 2026-11-24: "Remove anything about
  chrome. we aren't using it."). There is no app Chrome, no browser bridge and no tab register. Code reads, page recipes,
  recordings and every browser session's page tools go through it, one launch at a time, and its tabs are handed out one
  caller at a time. A board of a page recipe is read in one visit (`browser/recipes/visit.py`, PRD 28.20): the listing's
  rows are screened by title, the survivors without text are opened in background tabs in memory-capped batches, read and
  closed, and the board is written once.
- **The day** (2026-11-24; the grid, 2.44.0). A read of the boards runs in the ticked hours of its mission's grid
  (`work/hours.py`: `in_ticked`, `block_ends`; 1 to 7 AM every day by default) and ends with its block; a read cut
  there goes on in the day's next block (`groups.Night.new_block`, `boards_night.read_ends`). The day is one calendar
  day (`hours.day_of`). There is no limit in minutes for one site or for the day: `Night.seconds_for` gives each site
  still to be read the day's ticked time still to come, in proportion to the requests the last day's read of its group made. The order of the
  read groups, of the sites in a group and of the browser queue's reads is seeded by the night (`Night.sequence`,
  `Night.order`, `takeable._order`): random from day to day, fixed within one. Maps and recordings go in the ticked
  hours of Read in your browser.
- **What a read writes.** A read stamps nothing as seen and closes nothing it no longer lists; a posting that says
  nothing new is not written (`postings/index.py`). A role's posting is looked at again when the role goes to apply.
- **The title screen** (`gating/title_screen.py`). A pure function of a board's listing row title and the meaningful
  words of the user's target titles (less a generic English list kept in code). It is one more line of the gate check
  (`check.results`): a screened row is stored stopped with its reason and owed no text, so no tab read or detail fetch is
  made for it. It never reads the blurb. Since 2.44.4 the owner action `followup.title_screen`
  (`gating/followup_titles.py`) applies it once to the stored Followup needed roles and closes those that fail as Gated out;
  the chase over Followup needed goes best title first (`browser/takeable.py`, `matches_of`), and no Followup needed item
  goes to a session (PRD 30.3a, 32.6).
  Its place twin is `gating/place_screen.py` (`PlaceScreen.of(profile)`, `fails(location, work_mode)`): true only when the
  work location gate's own location line fails (`check.location_lines`), never for remote, several, unreadable or no place.
  The row screen asks it in the one-visit reads (`person_read.row_place`); `Adapter.link_place(url)` (default None; a job
  system's reader may implement it, `ats.place_of_link` guards it) gives a row with no place the one its link's path names,
  used by `check.posting_subject`, `role_subject` and `report_subject` for the gate subject only. The code worker reads a
  posting page's place at its top (`browser/top_of_page.py`, run inside `code._in_tab` before the dwell scroll; the screen
  rides a contextvar) and returns the code-only result `place_out`, which handback settles as Gated out. The owner action
  `followup.place_screen` (`gating/followup_places.py`) is the one-time pass. No site-side filter is built (PRD 30.3a).
  Since 2.45.0 a role made from an employer-side scan posting is Sourced at make time (`pipeline/from_posting.py`) and held
  in Landing Zone by `lifecycle.reading_ids` while its page is read, and a board row's own `apply_url` is judged by
  `browser/code.original_at_hand`, so Followup needed holds only what needs follow-up (PRD 32.6a).
- **Each board is saved as it ends; the check before the night.** The night read notes each board's counts and site
  note, with the night's request counts, the moment the board ends (`finished_first`'s `after` note; the board feed
  stores each search as it ends), so a kill loses only the board in hand (docs/PRD.md 28.17). `work/pre_night.py` is
  started by the minute tick 15 minutes before the first ticked hour of each day of the reading missions' grids: it only reads that the browser starts, the tunnel's local
  proxy answers, the night has work and each runner answers `/health`, then writes one Activity line (28.17).
- **Stall watchdog (found 2026-12-03).** When the page and engine programs stopped answering `/health`, the stall recorder named only itself, because it ran on the loop after the stall ended. `work/resources.py` now starts a daemon thread (`StallWatchdog`) in both programs that, when the 1 s ticker is over 2 s late, logs the loop thread's stack once per stall; the loop exception handler also logs an OSError's winerror and errno.
- **Bounded health probe (found 2026-12-03).** `db.ping` runs its query as a task, waits at most its timeout, and cancels the task without waiting for its cleanup, so a stuck lifeline connection can no longer hold `/health` past 3 s; it answers 503 degraded at once.
- **Listener re-arms after any accept error (found 2026-12-03).** `log_setup.install_accept_guard` re-accepted only after WinError 64 and 1236; any other OSError (1450, 10055, 121, 995) closed the listening socket for good and left the program deaf. It now logs the error (winerror, errno), waits 0.2 to 1 s and accepts again for any OSError while the socket is open; a closed socket still ends it.
- **Launch's notes.** `go_notes.py` words what Launch says on a role it passed over or did not reach, kept in `go_skip` as
  a note that holds no seat (docs/PRD.md 24.23).
- **Cookies and the light check.** `accept_consent` (`browser/recipes/interact.py`) is the one consent path.
  The page browser keeps its cookies across nights (2.43.0; nothing clears them when a night begins). After a failed
  page read the fetcher pings the host (`fetch/light_check.py`, `Fetcher.ping`): it opens one connection to the site's web
  port through the same tunnel and closes it at once, sending nothing and counting as no request, to tell a site that is
  down from our own connection being down (docs/PRD.md 28.5e).
  One host's pace and its one open request are held once for the process (`polite._HostPace`), not per `Fetcher`.
- **Whose fault a failed read was is decided in one place** (2.49.0, `fetch/fault.py`, docs/PRD.md 28.5 and 29.4).
  `judge(evidence)` answers with a `Verdict`: who is at fault (`Whose`: the site, the app's own line, the app's own
  busy state, the app's own code, Claude, the owner) and the consequences callers decide by (counts as a refusal,
  breaks the site's skill, the kind of failed read, charges a check's round, uses a try). Its evidence is an exception,
  a `Status` (an answer's HTTP status; the status table lives here), an `Ended` (why Claude's read did not run) or a
  `Note` (the words a browser session handed back, and the ping). The hand-back's ladder, the board save, the site
  check, `skill.try`, the probe, Go's posting check and the night's tally all read it; `refusals.py` stays the learned
  per-site table of what a refusal looks like. The night's numbers carry `fault_tally`, a count of the failed reads of
  the run by `Whose`, so the summary says a late read was late and calls only a real 429 a rest.
- **Plain requests and page tabs of one site take turns** (2.49.0, `fetch/host_clock.py`, docs/PRD.md 28.5b). The
  fetcher and the page browser each pace their own doors; `host_clock.turn` is the one thing they share, keyed by the
  calm job system's group or else the host's registrable domain, kept in memory per process. Its two chokepoints are
  `Fetcher._turn` (a plain request enters it after the host's own pace wait, before the platform's place) and
  `SharedBrowser.tab` (the tab enters it after its host's tab lock and the browser-wide gap, and holds it for the tab's
  whole life). The order of locks is: the job system's queue and in-flight lease, the host's lock, the host's own pace,
  the cross-door turn, then the platform's place and rate (plain) or the opened tab (page). A wait is a `time_box`
  pace wait; a plain request still waiting at its deadline is a `TurnLate`, which is no refusal.
- **A board is no longer guessed by name** (2.54.2; the guard of 2.53.0, `fetch/probe_guard.py`, is removed with the guess: docs/PRD.md 28.5m, 32.3e1). Research finds an employer's board with one search of the owner's engine (`resolve.find_by_search`).
- **The owner's own search engine** (2.53.0, `fetch/engine_search.py`, `postings/card_lookup.py`, docs/PRD.md 28.14, 32.3i): the one
  read that does not go through the tunnel. `engine_search` is a plain client of its own (one request a second, no robots.txt, a
  redirect only on the engine's host; None on any failure, never a refusal or a stop); `card_lookup.lookup_cards` is started from
  `postings/sourced._own_board_lookup_safely` after `lookup_own_boards`, behind `own_lookup_open` (the Follow up grid's hours).
- **Lease waits are one counted line for each group** (2.53.0, `fetch/groups.py`, docs/PRD.md 28.5m): `lease.waiting` says
  `waiting=N oldest=S` and the holder once an interval, a WARNING only past 900 s, and timeouts are one `lease.wait.timeouts` line
  (count, longest) when the group's queue empties or the tally is an interval old. Logging only. The group's order of boards is a weighted
  draw (`Night.order`, the weight 1 plus the days unread, `NIGHTS_CAP` 30), and the plan is sized to the boards owed (`Night.expect`,
  `js_read_groups.last_boards`, migration 0207; docs/PRD.md 25.14b, 28.17).
- **A job system's items go before its next board turn** (2.52.0, `fetch/groups.py`, `browser/takeable.py`, docs/PRD.md 28.5k).
  The group lease hands on among SINGLE, BATCH, TURN and LEARN takers. `takeable` reports per read group, through
  `groups.set_ready`, the items a full ask could hand out now (pace and stops counted, a held group's too; `READY_TTL` 60 s so
  a taker that stopped asking holds nothing back). A TURN neither takes a free lease nor is handed one while
  `ready_for(group)` is non-zero and no SINGLE or BATCH waits; the lease stays free for the item's request, re-checked by
  `set_ready` and a 5-second timer, for at most `YIELD_SECONDS` (120). A turn keeps its own deadline (`TurnTimeUp`, nothing read);
  a board in flight is never cut. `takeable.held_groups` no longer hides a group because a turn holds it.
- **Follow up is a mission** (2.52.0, `missions/kinds/followup.py`, `profile/schema` `RUN_MISSIONS` and `NETWORK_MISSIONS`, migration
  0205). Its grid (`Settings.run_hours.followup`) gates the code-only part of the browser queue at the door: `takeable.follows_up`
  and `Taker.follow_open` take a follow-up item when its grid is ticked and every other non-owner item when Read in your browser's
  is; owner and added items and the order are unchanged. The own-site board lookup (`postings/sourced.own_lookup_open`) and the card
  lookup wait for it as well; the research step's careers-page look (`research/employer.page_browser_hours_open`) is on the Research
  employers grid again (2.53.0, docs/PRD.md 25.14b). The skip of a role that
  would age out before the queue reaches it (`postings/chase.reachable`, `settled_rates`), the read-only count
  (`postings/followup_audit`) and the merge (`postings/followup_merge`) are door and queue code, with no screen.
- **The night layer** (2.49.0, `app/backend/tests/night`, docs/qa.md). The composition test of the engine: it plays
  the schedule, the fetcher, the page browser's edge, the queue and the restarts together on a virtual clock and checks
  the whole trace against the owner's rules, so a bug that only shows when parts run together or over time is found
  without a night of real traffic. It is test code only and adds nothing to the app.
  The write-turn warning (`db.py`) names the code that took the turn, with the taker's stack.
- **The process engine** (`app/packages/process-engine`, configured in `app/backend/app/jobsearch/process.py`). Runs the
  BPMN files in `app/playbooks/`: finding roles, analysing one, building a packet, reading mail and the rest. Building a packet runs Gather (which stamps the instruction files that will write it into `js_packets.writer`; the stage-move hook links a role's first Applied move to its newest Ready packet in `js_opportunities.applied_packet_id`, PRD 10.6), Plan, Compose, then the code fact checks, the facts gate, the fix and arbitrator seats and the filing
  (`build_packet.bpmn`); the Plan seat is one Opus turn whose notes only the composer sees (docs/PRD.md path 43). The order of
  the work lives in those files. Agents do the judgement (finding, scoring, writing); everything else (de-duplicating,
  gating, ordering, exporting) is plain code. **Stored versions of a process** (`proc_versions`, `versions.py` in the engine): a version that
  no longer loads is archived at start-up (`archive_dead`, `archived_at`, migration 0206) when a newer one of its process loads, or kept
  and warned once when every row fails; `refresh`, `running`, `latest` and rollback read unarchived rows only, the history lists all, and
  nothing is deleted (docs/PRD.md 16.2). **Turns:** the mail steps and `jobs.mail_report` (docs/PRD.md 14.5) and the scout door's
  `jobs.profile` read on a reader and write in short turns of their own; the writer's turn is for the write alone.

## How a role moves

1. **Found.** The search lane's agent, and the fetchers reading employers' public feeds and career pages, report postings.
   The app de-duplicates them against what it already holds (the log of every posting it has read).
2. **Gated.** One check applies your hard gates (where you will work, the pay you need, employers and sites you avoid) to
   what is stored for the posting. A role a gate stops is kept as Closed, with the gate that stopped it.
3. **Ranked.** A role that passes is read and scored against your profile in stages: a first impression, then a closer
   second one for the best, as the Pipeline's columns show (Landing Zone, Cleansed Data, First Impression, Second
   Impression).
4. **Ready to Launch.** The best few, in the number you set, wait here. The Launch button takes the roles one at a time, top of
   the queue first: it checks your mail and the posting, and if the role is still open opens its posting in your browser
   (the first in a new window, the rest as tabs of it) and builds its packet, a tailored resume and cover letter
   written from your master resume and checked, before the next role. A role whose posting has closed leaves the queue as
   Gone Quiet. You apply.
5. **After.** You, or your mail (read-only, if you connect it), move a role to Applied and on to Active Discussion; a role
   ends as Rejected, Gone Quiet or Withdrew, each with its reason.

**One queue.** The roles that could reach Second Impression, the challengers, are one list with one bar (`pipeline/deck.py`: `bar_of`, `_decide`, the ledger of one reason per challenger). Its consumers read that list and no other: the marks that say which role is looked up or read next, the analyst's line (`research/analysis.py`), the browser's items (`browser/queue.py` makes sure every challenger has the item for its missing step; `browser/takeable.py` hands them out best number first, below the owner's asks) and the card's one line (`pipeline/row.py`). A held challenger is skipped, never waited on. The walk, the card, the list and the sourcing read one bar (hand-placed on-deck roles included) and one definition of waiting for the ranking (`_waiting_for_ranking`); the card has no second implementation. See PRD 24.15b.

Standing work, such as scouting the boards, reading the employers' boards, reading mail and researching employers, is a
**mission** on the Agent Settings screen, with a schedule you can pause, change or run now.

## Where a posting's text lives

A posting's text is stored twice (PRD 58). The **raw** layer (`js_raw_postings`) is the record of what a read brought, kept
while a whole cleaned copy needs it. The **cleaned** layer (`js_cleansed_postings.text_clean`, made by `postings/cleanse.py`
from the raw rows) is the one working copy: a posting names its current copy (`current_cleansed_id`), a role names the
posting its text comes from (`text_posting_id`) and reads that copy, and every reader (the gates, the stated-place check,
the classifier, the analyst, the writer, the coach) reads the cleaned text. `js_postings.text` and the role's duplicate
`description` are on their way out: release A moves the readers and clears them in the background, release B drops the
column.

**One door for a role's text** (`postings/text.py`: `has_text(role)`, `role_texts(session, roles)` and the SQL
`role_has_text_sql()` / `role_thin_sql()`): the role's own description when it has one, else the cleaned text of the
posting it names. No reader outside the door and the writers reads `Opportunity.description` or `JobPosting.text`; the
ratchet test `tests/jobsearch/test_role_text_has_one_door.py` fails on a new direct read and its allowlist only shrinks.
**The invariant:** a role with `text_posting_id` set has, at that posting, a current copy that is whole (not empty, not
thin by `cleansed.MIN_TEXT`, not `partial`) and made from raw rows at that posting's own address; a sweep heals a
violation by writing the text back into the role's description. **The keep set** (`work/housekeeping.py`): housekeeping
never clears, for any posting, its newest raw row whose copy is whole, that copy, or the rows in the copy's `from_raw`,
and the pointer is sticky (a thin or empty newer read moves it only when no whole copy exists). A role keeps its own
description when no posting can hold its text (a mail, a text typed by hand), when it differs from every posting's, or
when the per-role test (gates, reader questions, facts, pay, stated place unchanged on the cleaned text) says reading the
cleaned copy would change what is read of it. A posting's deletion first moves the roles that name it. The clear runs in
the engine behind a verified post-migration backup, in short batches, with no page write lock. The cleaner never removes a line with a dollar figure, and pay written another way is not protected.
Compare raw with raw (did the page change), never with the cleaned text. Spec and figures:
`docs/spec/backlog/database-plan.md`, Wave 3.

## The layers of the backend

`app/backend/app/` holds the code. Under `jobsearch/`:

| Folder | What it does |
|---|---|
| `routes/`, `page.py`, `engine.py` | the API, split between the two programs |
| `missions/` | the schedule and each kind of mission, one file each |
| `gating/`, `fit/`, `pipeline/` | the gates, the scoring and the board's columns and moves |
| `postings/`, `employers/`, `adapters/`, `fetch/`, `sites/` | what is read, from where, and how politely |
| `browser/` | the browser queue, the page browser (Camoufox) and the one-visit board read |
| `resume/`, `writing/`, `profile/` | the master resume, the packets and your settings as saved versions |
| `owner_actions/` | the owner door's actions |
| `work/`, `pool/` | handing work out to the lanes' sessions |
| `research/line.py` | where a role stands in the analyst's line, and the one way it leaves it (a named cause) |
| `mail/`, `imports/` | the mailbox reader (a mail moves a role, or makes one the app did not have: `mail/create.py`, PRD path 57) and the tracker and employer-list imports |

Which way imports run (intended; a module imports from a row below it, not from one above):

1. `routes/`, `page.py`, `engine.py`
2. `missions/`, `owner_actions/`, `pool/`, `work/`
3. `pipeline/`, `research/`, `employers/`, `browser/`, `writing/`, `resume/`, `mail/`, `imports/`
4. `gating/`, `fit/`, `postings/`, `adapters/`, `fetch/`, `sites/`, `profile/`
5. the models, `db.py`, `settings.py`, `timeutil.py`, `trail.py`

A function-local import is the known way round this, and it is a debt, not a pattern. Four cycles between top-level imports
are known (a scan of 2026-12-13), and about 180 top-level imports run upward (most of them from `browser/`, `research/`,
`postings/` and `sites/`); both are debts to pay down, not examples. The cycles: `pipeline/quiet.py`, `postings/text.py` and
`postings/unbuilt.py`; `gating/employer_screen.py`, `postings/site_reads.py`, `sites/job_systems.py` and `sites/read_set.py`;
`pipeline/deck.py`, `pipeline/favorites.py` and `pipeline/snapshot.py`; and fourteen modules of `figures/` with
`owner_actions/launch_kpis.py`, `owner_actions/writers_check.py` and `pool/cost_report.py`.

Rules the structure follows:

- A route owns its request and commits; services flush and never commit.
- The profile (criteria, gates, scoring, settings) lives in the database as saved versions, so any change can be restored.
- Deterministic work is code and judgement is the agents'. Do not move one into the other.
- Nothing in the app signs in to a site, applies, fills a form or solves a CAPTCHA. The one thing it types is the user's own
  title and place into the text fields of a site's own job-search form, picks the site's own matching suggestion and sets its
  filters and sort (such as how recent), never a sign-in, apply or post field.

## Sites are data, and the problem has the name

No site is named in code, comments, settings, API fields, tests, agent text or documents (the owner, 2026-11-15); each
says what the problem is: "a board whose roles must be followed to the employer's own site, its copy standing in until
then" (`follow_to_employer`), "a read even though robots.txt asks automated readers not to" (`robots`).

- **A runbook is one JSON per site** (`app/backend/app/sites/runbooks/`): its hosts, address rules, how to read it, its
  pace and stops, its mail senders. `app/backend/app/sites/registry.py` loads the folder once at start into an immutable
  registry and answers every question about a site (pace, stop, address, mail kind, verdict). Loading writes no row, and a
  runbook that fails to load never leaves a host at the generic pace: reads of it refuse with a plain reason.
- **A site is named in one place for its terms** (`app/backend/app/sites/site_terms.json`: name, hosts, terms address, date
  read, verdict `allows`, `silent` or `forbids`) **and in its own runbook**; nowhere else.
- **A site the user adds is read, by the app's own overlay** (the owner, 2026-11-17; PRD 55.12). `app/backend/app/sites/added.py`
  keeps, in the engine program, a host-to-asks map built from the rows the user added (on the search list, switched on, no
  registry runbook covering the host) and rebuilt on the engine's datagram. The polite fetcher asks it through one door,
  `Fetcher.read_added`: a robots.txt Disallow does not stop an added host (its Crawl-delay is still read, as a pace); the
  pace is the strictest of the site's own ask (its terms, read once into `js_sites.polite` by `sites/terms_read.py`), the
  Crawl-delay and the default, held to 600 seconds with no 30-second floor; and a refusal stops the host only until the
  owner's next ticked hour after 24 hours (`registry.ends_with_the_night`, a name kept). It never touches `read_exempt`, `read_robots_exempt` or
  `PUT /sites/robots-exempt`, which stay the owner's own, for the restricted runbook only.
- **robots.txt is for plain reads only** (the owner, 2026-11-30, PRD 28.5g, 28.5j): the fetcher reads, keeps and honours it for a plain or API read; a read in the page browser neither loads nor consults it, and a job system read only in the page browser gets no plain request of any kind (every board is a person read, opened by clicks from the site's own results). The page browser matches the tunnel as far as built: WebRTC off; its time zone stays the PC's (the exit's zone with no lookup was not built, 2.44.3, pending the owner's decision on a location-database download). A blocked click gets one Escape and one retry, then the row is left for another night; nothing is written into the page and no script click is made on the listing, posting and Apply paths.
- **The learner is generic code** (PRD 37.16): a site the user adds is recorded in the page browser with the user's own
  title and place typed once, code diffs the requests to find the `{phrase}` and `{place}` blanks, and a recipe is kept by
  the cheapest stage that reads the site: a request recipe, an html recipe (`search_url`, or `fragment_url` for a script call
  that answers with a small piece of HTML), a page recipe, then the browser session's runbook. No stage names a site, a host
  or a selector; a board that wants a place id has place unsupported, with a note; pay is a gate after the read, not part of
  a search. Since 2.7.0 (PRD 37.17) a learned board also carries: a `{since}` date window, a third blank found by changing the
  site's own recency filter once and filled each night from the last good read (`sites/search_fill.py`); a refusal table
  as data, which tells a refused page from an empty one and can only make the read more careful (`sites/refusals.py`); a
  same-roles check, offline against the recorded cards and live on the first read with a second title
  (`sites/same_roles.py`); an `apply` field on request, html and page recipes, read and never opened, which the existing
  follow flow takes to the employer's site; and one status line in Where to look, made by code from the recipe, the
  polite record and the recordings (`sites/learned_line.py`).
- **The one restricted folder** (`app/backend/restricted_runbooks/`) holds every runbook whose site forbids automated
  reading (`runbooks/`), the runbooks of hosts with no terms entry yet (`pending/`), the reader hooks and the board
  package (`code/`) and their tests (`tests/`). It is the only place the fields `robots`, `reader`, `signed_in` and `extras`
  are accepted, it never ships, and nothing in `app/backend/tests/` imports from it.
- **The guard** is `scripts/check_no_one.py` (rule `site-name`, inside `dev.py check`): it builds its names at run time
  from `site_terms.json` and the runbooks, scans file contents and paths, and fails only on a hit that is not in the
  shrinking baseline `scripts/site-names-baseline.txt` (a small permanent list, `scripts/site-names-allow.txt`, holds
  proven false positives). `--exported` mode allows nothing but `site_terms.json` and a shipped runbook for its own site.
- **The public copy** (`scripts/export_public.py`) drops the restricted folder, keeps only runbooks whose verdict is
  `allows` or `silent`, and installs from `db.create_schema` on SQLite: its migration chain starts at a no-op root revision
  (the newest migration whose code names a site) followed by every later migration unchanged.
- **One release.** The change that made all this was released once, as 2.3.0, with no intermediate cut points. The owner's
  install behaves as before; what changed is the names.

## Where things are

```
app/backend/    the app: routes, services, models, migrations, tests
app/frontend/   the page and its tests
app/scout/      the lanes' Node runner and its tests
app/playbooks/  the BPMN files
app/instructions/, app/templates/   what the agents are told, and the documents they fill in
app/packages/   the vendored process engine and process view
app/scripts/    stack.py (start, stop, smoke), dev.py (the checks), the helpers
plugins/resumebot-setup/   the install and onboarding skills
scripts/        backup, restore, and the repository's own checks
```

[`../CONTRIBUTING.md`](../CONTRIBUTING.md) says how to run the checks.

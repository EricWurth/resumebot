# Vocabulary

Shared terms for the app in `app/`. The point is that a human and an agent mean the same thing by the same word. Most of
the entries below exist because a specific misunderstanding cost real work.

## Session kind, agent kind, hand-out, claim and runner word

A **session kind** is one of the thirteen things a session of the runner can be started for (`parser`, `checker`,
`gaps`, `search`, `titles`, `analysis`, `researcher`, `site`, `seat`, `coach`, `mail`, `browser_reader`, `pathfinder`):
the name an ask for work is answered with. An **agent kind** is one of the seven the owner pauses, runs and sees listed
on the Agents page (`learner`, `pathfinder`, `researcher`, `writer`, `browser_reader`, `title_checker`, `search`); a
session kind belongs to one of them (a seat is the writer's, a mail session the researcher's), except the owner's asks
at the screen (a posting to split, a check of their roles, Find Gaps), which nothing pauses. The **runner word** is what
a session says it is in its heartbeat and starts its id with (`analyst` for the `analysis` kind, `writer` for `seat`,
`scout` for `search`): a different vocabulary from the session kind's name, which is why `kind(name)` and
`of_runner(word)` are two lookups. A **hand-out** is the app's answer to a free session's ask: the kind, and the exact
items claimed for it. A **claim** is that answer's row (`js_hand_outs`: the kind, the item ids, the runner, a two-minute
lease): until the session takes it, no other ask is handed those items. Both tables are in
`app/backend/app/jobsearch/work/session_kinds.py`, with the one order the kinds are handed out in. Spec:
`docs/architecture.md`.
The `titles` session kind (agent kind `title_checker`, "Title checker") no longer checks titles: it reads a role's header lines for the gate facts (place, pay, way of working) and tags a role with a target role, and the cost page counts it by the roles it read ("role read", shown as "Gate facts and role tags").

**Barred** (`work/availability.py`) is why Claude may not work now: the restart's drain, the global pause, Claude's peak
hours, Claude's usage limit, or no agent checked in. It is not "held", which is a role code (see below), and not a gate,
which is a hard gate on a role. `availability.barred(session, owner, question)` answers None when Claude may work;
`availability.standing` lists every reason that stands, for a caller with a rule of its own.

## Day tally

The engine's per-day record of what the day's work counted (`tally:<date>`, `work/day_tally.py`): requests and bytes, page loads, the hosts reached, the **page browser's use by caller** (night read, catch-up, research, board visit, launch, session), the hours a mission was **held** and why, and what a read **owed** and **did** (boards and posting texts). It is flushed once a minute and at stop, so an engine restart loses none of it. A figure the day never recorded is unknown, not zero (`counters_measured`, `counters_from`). docs/PRD.md 28.8c.

## Mission, and mission kind

A **mission** is a piece of the standing work the owner sees on Missions, one row each (`js_missions`): Read the employers'
boards, Read the mail, Research employers, Read in your browser, Scout the boards, Analyse the finds, Sweep up stuck runs and
Open my apply tabs. It has a schedule (every N hours, daily at a time, after another mission, only when run, or outside the
app's own for the browser), is on or paused, and keeps its **runs** (`js_mission_runs`) and its history of changes. A
**run** is one start of it: who started it (the schedule, you, Claude through the door, the browser's session, or the
import for the catch-up beside Analyse the finds' night), how it ended, and a JSON bag of what it kept (`started`). A
**day** (stored keys and older paragraphs still say **night**) is one calendar day of the owner's zone, worked in the hours ticked on the missions' grids. A Claude mission's **done conditions** (number of matches, most searches, roles or
employers to research, a finish time) say when it is over. A sentence names a mission by the work it does ("the scouting
mission"), never by its title.

The **grid** ("When it runs", the Schedule tab of Search Settings) is a 7 x 24 table of hour cells, one for each scheduled mission: Read the employers' boards, Scout the boards, Read in your browser, Research employers, Analyse the finds, Read the mail and Open my apply tabs. A **ticked hour** is a cell the owner shaded: a real clock hour of a weekday in the owner's zone, and "a block is an hour"; a **block** is a run of ticked hours joined, across midnight and from Sunday into Monday. Nothing scheduled runs outside the ticked hours of its mission's grid; what the owner starts himself runs at any time. **Pause search activity** is the big button under the grids that holds everything the schedule runs until Resume, which is not Agent Settings' **Pause all** (the Claude session kinds only) and not a mission's own pause. A pause "for a day" is the time of the refusal plus 24 hours (48 for a site the user added), then the first ticked hour of the grid at or after it (docs/PRD.md 25.14).

A **mission kind** is one file in `app/backend/app/jobsearch/missions/kinds/` (one class, one instance, `KIND`): a
mission's **facts** (its name and the word a sentence uses, whether Claude's work and so held by peak hours, the robot
whose work it is, the hand-out the owner's Run now makes theirs, whether the app never starts it, its done conditions at
first) and its **procedures**: how it starts, what it does when a due start must wait or be skipped, how a running run
is brought up to date (**settle**), what the schedule pass does for a run that is still going (**tend**), what it gives
back when the finish time comes or Claude's usage runs out (**stop**), and what a restart cut short (**recover**).
`core.py` is the one interface: the schedule, pause, run now, the schedule pass and what the page reads; it reads only
the **common keys** of a run's bag (`record.COMMON_KEYS`) and every other key is its kind's own. A new mission is one
kind file, its key in `record.py`, one line in `core._wired()` and its wording. Spec: `docs/architecture.md`.

## Posting link

The address stored for a posting (its `url`, `apply_url` and the `links` it appeared under, and a role's `url`,
`apply_url` and `board_url`). It keeps its path and only the query parameters that **name the posting** (an id the job
system or the employer's page reads: `jobId`, `gh_jid`, a runbook's `address.keep_query`); its fragment, its tracking
(`utm_*`, `source`, `gh_src`) and its view parameters (`sort`, `page`, `lang`) are never stored (`posting_link.clean`,
docs/PRD.md 32.7). A link that is a search or a listing keeps its filters. Two links that differ only in what is dropped
are one posting.

## Site to avoid, and a site read in your browser

In the app (`app/`), Where to look has two lists. A **site to avoid** is never read, and a posting whose link goes to
its host (or a subdomain of it) is stopped by the filter with the reason "a site you avoid". A site is never on both
lists. A site marked **read in your browser** (`read_by` = `browser`) is one a server cannot read (a page that needs a
sign-in, a bot block, or, for a site the owner did not add, robots rules): the night never fetches it and it gets no site project; the owner's own browser
reads it, in the app's one browser window, as items of the **browser queue**: small items (`source`, `read`, `scan`,
`map`) that a worker **leases** for 10 minutes, one at a time, with the app keeping each domain's pace and the tries
(the browser work spec, `docs/browser-reader.md`). Some careers pages list no jobs and hand off to the employer's own
listing on a job system: that listing is the site's **portal** (`js_sites.portal_url`).
The browser learns the site there, and what it reads there is the site's postings, filed under the site.

## A site the user added, its search template and its terms read

A site the user adds under Where to look is read after the terms warning, with no switch (docs/PRD.md 55.12): a
robots.txt Disallow and a terms clause do not stop it, a refusal pauses its host for two days (48 hours, then the first ticked hour of the grid), and its
pace is the strictest of its own ask, its Crawl-delay and the app's default (never over 600 seconds).

A **location to search** is a place the owner lists under Locations to search on What to look for (`criteria.search_locations`): every typed search that takes a place uses these and only these, each title in each place ("Remote" asks a board's remote-only filter; none listed: titles are searched with no place). The Work location gate never supplies a search place; it only decides which roles pass (PRD 30.5a).

**Posted within** is how many days back every search looks (What to look for, `criteria.posted_within_days`, two unless the owner sets it): the job board searches, the browser's search item, a site's recency filter and the look-back of a read between full reads all use it (PRD 30.5c). **Most roles one search run keeps** (`criteria.max_roles_per_run`, 400) is how many of the scout's reported roles a search run holds; the rest are left out and the run's report says how many. **Most searches a night** (`settings.board_searches_a_night`, 60, on the Read mission) is how many searches the night's job board read makes. Target roles, example titles and a resume's entries have no most.

A **search template** is what the app learns of a job board's own search when the site is added: the address or request a
search makes, with a `{phrase}` blank where the owner's title goes and, when the page's own request shows the typed place,
a `{place}` blank, filled from Search settings on every run. It is found by code from a recording that types the owner's
own titles and place once into the board's own job-search form (never a sign-in, apply or post field), and no typed word is
kept in it. A board whose request holds no place has **place unsupported**, with a note on its status. A template is kept as
the cheapest stage that reads the board: a request recipe, an html recipe, a page recipe, then the browser session's runbook
(the **chain**). Pay is never part of a search; it is a gate after the read. Spec: docs/PRD.md 37.16.

A **since window** is the `{since}` blank of a search template: the board's own recency filter, found by changing it once
in the recording, and filled each night from when the board was last read well (less a day's margin), with the smallest
choice that covers it, the widest on a first read. A board with no recency filter has none. Spec: docs/PRD.md 37.17.

A **refusal table** is the small closed table, kept as data with a learned recipe and the site's polite record, that says
what a refusal is: an HTTP status to `rest`, `skip` or `stop`, and the words of a sign-in page, a bot check and an empty
results page. It tells a page that says there is nothing (a good night) from a refusal (the site rests or stops), and a
learned entry can only make the read more careful. Spec: docs/PRD.md 37.17.

**Two refusals** is the rule for a host that refuses the app (a 403 from a listing or search page, or a bot-check page; a bare 403 on one posting's own page is no refusal, the posting is gone, the owner, 2026-11-23: "only the first two. Two postings being removed isn't a sign the site is blocking us."; the owner, 2026-11-19: "make it
two refusals"): the first refusal **pauses** the host for a day (24 hours, then the first ticked hour of the grid), its items wait and no
try is used, and a refusal after that pause is the second and **stops it for good**. A refusal while a stop is in
force counts nothing, a successful read of the host forgets the count, and a site that is down or in maintenance (a
5xx, a closed connection, a timeout) is never a refusal. A site whose runbook says it stops until the next off hours is
stopped for a day at every refusal and never counted. Spec: docs/PRD.md 28.5.

The **terms read** is the one reading, once, of an added site's terms page, which reports four things as data: the seconds
between requests it asks for (1 to 600), the hours it asks not to be read in, what it asks a reader to say about itself and a
preferred feed address. Only the first two change what the app does, and only by slowing it; the result is kept on the site's
row (`js_sites.polite`, docs/PRD.md 55.12).

## A watched employer

An employer is **watched** when the switch on its own site is on ("Watch its job board" on its page); the night's read
reads only watched employers. The owner switches it, and with the setting "Watch the job board of every employer with a
role in play" (top of Employers, off until the owner switches it on) the app does too, for an employer with a role in
play (Found through Active Discussion). The app keeps who set a watch, so it unwatches only the ones it watched, once
none of the employer's roles is in play, and never switches back on one the owner switched off. A site is also switched
on the moment it holds a runbook (a reader for its job system, a learned skill or recipe), when nobody has decided about
it yet; no watch is kept for that.

## The log, and Not checked

The **log** is the posting index: every posting the app has read, from a board, a site or the owner's browser, and a
posting of every role (a tracker role's, whose system is `import`; a role the scout reported's, `scout`), each with the
role it became. A posting is **open** while its board still lists it and the app still reads that board, **closed** when
a browser read of its page finds it gone (a board's read no longer closes a posting, 2026-11-24), and **Not checked** when the app no longer reads its board (the owner switched the
employer, the site or its job system off, the app turned the site off, or the employer is gated). A Not checked posting
is not closed, since nothing says the employer took it down: no stage works it and
the log counts it as open nowhere. Reading its board again opens the ones that board lists.

## Gone Quiet, "No word came back", and "Still worth it?"

**Noise** (end reason `noise`, "Noise" on the Pipeline, `postings/noise.py`) is a role in Followup needed whose original
posting the app's code could not get: a role in Followup needed is sourced by code only, and after its tries the role is
closed (Gone Quiet), kept with the reason and a history line. The owner's own roles (starred, placed by hand, applied to,
with a packet, or from their tracker) are never closed as noise. Not the `noise` of `migrate/noise.py`, which is the raw
copy a migration drops.

Two rules end or question idle roles, in code, with the reason kept (`quiet.py`, `still_worth.py`). **The posting
went** is no rule of the night since 2026-11-24 (the owner: "We don't care if a posting is 'seen' until we go to
apply"): a role ends for it only where its posting was looked at (a text read, a browser read of its page, the check
when it goes to apply). **No word came back** (end reason `no_reply`) moves an Applied role to Gone Quiet when it has had no word for
the owner's number of days ("Applied roles go quiet after" on Read the employers' boards), counted from the later of the
day it became Applied and its last matched mail (no mail is read yet, so for now from the Applied day). A rule never
moves a role the owner moved by hand since the evidence it acts on, and never moves one back out of Gone Quiet: the
owner does that. **Still worth it?** moves nothing by itself: a band on the Pipeline, above the rows of Ready to Apply,
asks about a role with nothing done on it for the owner's number of days ("Still worth it? after" on Forge the night's
packets). **Keep** leaves the role there and asks again after the same number of days; **Set aside** moves it to
Withdrew with the reason "Not known", which teaches the classifier nothing about the kind of job.

## Starter style rules, and the integrity checks

A **starter style rule** is one of five rules that ship with the app about how a packet reads: no em dash, no markup, no
year beside a degree, no phrase that concedes a gap first, no weak or inflated words (`style_rules.py`). Each starts on,
and the owner switches one off under Settings for QA of documentation (My Resume, Document Creation Rules); the packet
check holds the ones that are on against the words the writer prints. The **integrity checks** are three that are not a
setting: no certification or licence the master does not hold, no work that did not ship written as delivered, and no
line the master marks never in writing (`integrity.py`). A new install's Rules for ATS screening start with four plain
starter rules, saved once as version 1 of the writing rules; an install that already has writing rules is not given
them.

## Stop and re-gate

In the app (`app/`), a **stop** is a posting or a role a gate stopped, kept with its reason: the sentence the owner
reads, and as data the **step** that made it (a code gate, the title check, an agent's answer to a sentence, or the old
tracker's own screening), **which gate** and **which line** of Hard pass it was, and the **versions** of Hard pass and
What to look for it was judged under. A **re-gate** is the whole log and every role checked against the gates again, in
code, in the request that changed them: a new Hard pass, an employer gated or ungated, a site to avoid added or removed.
What a gate no longer stops goes back to where it would have been; what it now stops is stopped. A role at Applied or
later, a role the owner **moved by hand** (a move on the board; an ask for a packet is not one) and a role the old
tracker's own screening put in Gated out are never moved by one. Every such save says in one line what it changed
("Re-checked 2,500 postings and 100 roles: 30 now pass, 5 newly stopped."). The one gate check is `gating/check.py`;
the re-gate is `gating/regate.py`. (No sentence rule is saved or read since 2026-10-26; this stands for the answers on
record.) An agent's answer to a sentence rule is kept under the rule's **id and words**: a rule reworded since is a new
question, so the old answer stays on record, unused, and the rule passes until an agent answers it again, which only the
roles it reaches (read, in play, the rule applies, no answer in its words now) are sent back for, in the next night's
reading. Saving What to look for judges nothing again: it changes only what future searches look for. The app also runs
the re-gate and the re-score by itself, at every start and at the start of the night's read, when a release left stops
under an older Hard pass or scores under an older Prioritization (`keep_current.py`).

**Title screen.** The one code gate for a board's listing row alone (2026-11-24): a row whose title holds none of the
meaningful words of the owner's search words (each target role's titles and name and the search plan, less the generic
ones, such as manager, senior, lead, director, I/II/III, and with the short forms a built-in list gives, such as ePMO) is stopped with the line "no word of your target titles in the title", so its page is never opened
and no detail is fetched. One shared word passes it; the later gates catch the false hits. It reads the title only, and
with no titles, or only generic ones, it passes every row, except that (2.53.0, the owner, 2026-12-03) a target title or search phrase of two or more words that are all generic, such as "chief of staff", is matched as a whole phrase: a title passes it when its words hold the phrase in a row (one generic word alone never counts). The rows are all stored. `gating/title_screen.py`.

**Place screen.** The question "is this place a clear mismatch with the owner's own place rule?" (2026-12-02): yes only when the work location gate's own location line fails for it; remote, several places, an unreadable place and no place are never a mismatch. Asked of a listed row, a link's place, a posting page's top and the waiting roles; a mismatch is kept as Gated out with the place reason.

**Row screen.** The place screen applied to a board's results row beside the title screen: a clear mismatch is never opened.

**Link place.** The place a job link's path clearly names (one place only), taken by the gate when the row states none, so the check runs before a read is queued.

**Employer screen.** (2026-11-25) A posting a job board brought, of an employer whose own board the night reads (by name
or alias), is stored and stopped with the line "its employer's own board is read": its page is not opened and no role is
made of it, since the employer's own board gives the same posting. `gating/employer_screen.py`; PRD 30.1, step 3b.

## Settled

A role is **settled** when its ask, then its score, then its gates have been worked out, in that one order, from what it
holds now (`research/settle.py`, `settle.roles`). The order is a data dependency, not a process order: the pay gate and
the score both read the worked **ask**, and the score and the gates never read each other. Whoever changes a role's
research, or a fact one of the three reads (a place or way of working filled, an employer's record, a corrected class),
settles the role with a cause and does nothing else. The ask is worked out again only when the research or the method
(`comp.METHOD_VERSION`) changed, never for a saved change to the ask's settings; the gates keep their own exclusions (a
role at Applied or later, one moved by hand, or one the old tracker or the employer limit stopped keeps its stage).
**`keep_gated_out`** is the one choice a caller makes: research taken on request and an employer split leave a role in
Gated out where it is, its ask and score worked out all the same. A save of Hard pass or Prioritization is not this: it
works the whole log out again, in a pass of its own (`regate.run`, `prioritize.rescore`).

## Placed, moved by hand, and held

A role the owner **moved by hand** is one they moved on the board (`board.move`, a `role_moved` line by the owner); an
ask for a packet is not one. That fact is never spent, and only the gates read it: no re-run of them moves such a role
from where the owner put it. A role is **placed** when it was moved by hand and is still where the owner put it, its
status unchanged since their last move. Once code has moved the role on (a migration, the stages since) the move is
spent: the stage rule and the queue treat the role like any other, though the gates still leave it alone. **Held** is
the wider word: a role code leaves where it is, whatever the reason. It is placed, or Go opened it, or the owner starred
it and it is read, or Go skipped it, or the owner's own data placed it, or a read of it is under way. One table says
which of those each question honours, and at which statuses (`pipeline/placement.py`, `HONOURED`); the questions are the
stage rule, the queue, an out-of-date read, the drop for a Must that waits, the employer limit and the gates.

## The Coach and interview prep

An **interview** is a record on a role in Active Discussion: when, the round (recruiter screen, hiring manager, panel,
executive or other, with the name the employer gives it), who is in it (a name and a title each) and the owner's notes.
There is no Interviewing status: Active Discussion stays the stage. Adding an interview whose time is ahead puts its
**prep** in front of the **Coach**, a session of the `coach` kind that researches the company and the interviewers on
public pages and writes a **report** in the owner's voice: the **Quick Sheet** (made by code), Open gaps, Core need,
What good looks like, a card for each interviewer (each with a "don't"), the Staples (opener, why here, why leaving,
pay), likely questions each with a story from the master resume or the story library, Problem to solve, Questions to ask
and Reference. **Code checks the report** (a claim about the owner cites the master or a story, no banned phrase, every
time-sensitive fact has a dated source, no job carries more than two answers) and sends it back until it passes; a
second session then reads it as the interviewer (the **red-team read**), and the report is filed. Each Prepare again is
a new **version**. The owner's **Rules for interviews** (My Resume, Document Creation Rules) are read only by the Coach.
There is no mock interview, download or Notion page.

## The employer researcher

The **employer researcher** is a small session that reads public pages for one employer at a time and reports its facts
(website, careers site, industry, size, ownership, headquarters, offices, founded, each with where it came from), its
**job board**, whether it is the same company as another record, and whether some of its roles belong to another
company. It is the analyst's role with an instruction file of its own, and the **Research employers** mission, nightly
after the boards are read, puts a batch of employers in front of it: those with a role in play first, then the most open
roles, then the never researched, none researched in the last so many days. **Code checks what it reports**, fact by
fact (a fact with no source, a careers link on a job board or a word for employees is refused and the rest stands), and
**decides what to do**: two records that share a website, or a job board beside names that look the same, merge by
themselves; any pair the app's checks do not show to be one employer stays two employers, and a split moves only the roles whose own postings show the other employer; nobody is asked. When an
employer's facts land, the gates and scores of its roles are worked out again. There is **no research bar**: every role
that passes the gates is researched.

## A role row

A **role row** is what the Pipeline list shows for one role: its title, company, stage, score, pay, age and a note only
when something is wrong or waits on the owner (`role_row.Row`; the page's `BoardCard`). It is made in one place
(`app/backend/app/jobsearch/pipeline/row.py`), so a column's card, a role's own page, the answer to a move and the
answer to a star are the same row for the same role, and the screen draws it without rewording it. It is not a **row**
of Prioritization (an ask with points: see the next entry), which the screens also call a row.

*Planned (release 2.10.0, PRD 30.12; the owner, 2026-11-17/18):* a **row** is also one line of the Hard pass or Prioritization checklist: a sentence built from a field, a condition and a value, with a tick; a Prioritization row also has a **weight** (the screens' word for what the entries below call points) toward a role's place in the queue. The screens then say "row" for "ask" and "weight" for "points". A role is stopped when any ticked Hard pass row fails, and that row is its reason. Until built, the entries below use ask and points.

**Fits no role** is the What to look for list of the roles the owner pursued, and of this week's postings, that none of their target roles claims (PRD 31.3). Each row has **Add this role to search** (a new target role made from its title: it gets its own tab, its titles are searched and roles like it are matched to it) and **Gate this role** (its title is added, as one whole phrase, to the Title words line of Hard pass as a new version, and the role is gated out by it if still open; the owner can remove the phrase on Hard pass). The old "Fine" mark is no longer offered.

**Stop reason order:** when a role fails more than one Hard pass gate, the reason it shows is the one whose part of the posting comes first in the seven (Company, Job posting, Description, Responsibilities, Qualifications, Preferred, Benefits / Compensation), then the first row within that part. Only the reason shown depends on it, never whether the role is stopped (PRD 30.12).

## The Ranked list, and Work in progress

The **Ranked list** is the Pipeline's one list of the roles First Impression, Second Impression and Ready to Launch
hold, sorted by each role's one number; every row says its stage. **Work in progress** is the roles still being got
ready (Followup needed, Landing Zone and Cleansed Data), which have no number yet. Each is a rail entry with its stages
under it, and the server gives each as one column (`GET /api/v1/board?column=ranked`, `?column=work`). A role's
**number** is the one the card prints: 0 until the role is ranked, Haiku's rank as written, then Sonnet's score once
read, with the first hours' bonus and less the stale penalty.

## The role's text, held and taken

A role's **text** is its posting's own words, whole and verbatim, from a source: a job system's own answer, the app's
own read of the role's source, or the owner's browser's capture of it. A listing's snippet is not one (under 300
characters from a job system, under 500 from a page or a capture), and neither is a page read whole (its markup and
menus), a scout's or a reader's report, the tracker's, or the analyst's summary of a page. What a role **holds**
(`posting_text.held`) is its own description when that is a text, else the fullest text a posting of the role holds,
else its own snippet, which the role page shows and nothing counts as a text (`whole.thin`). A text reaches a role that
exists in one way only, **taken** (`posting_text.take`): from the role's source, from what a posting of the role already
holds, or from a capture; taking it also keeps the raw copy, the posted day and what follows (research queued again, the
gate facts), so no caller says them. A role is made holding a posting's own whole text, and the readers write a
posting's text with its raw copy: those are not taking, nor are the three bridges that stay until nothing needs them
(`postings/text.py` says which they are). What counts as a text is one rule (`postings/whole.py`: `whole.why_not`,
`whole.of_posting`, `whole.thin` and, for a text handed in whole, `whole.refusal`).

## A posting's text: raw and cleaned

A posting's text is stored twice. **Raw** is the record of what a read brought (`js_raw_postings`): replayable, never
edited, not an archive (a raw row goes seven days after a newer one replaces it, unless a whole cleaned copy was made
from it). **Cleaned** is the one working copy (`js_cleansed_postings.text_clean`, made by `postings/cleanse.py`): what
the gates, the classifier, the analyst, the writer and the role page read. The cleaner takes out the equal-opportunity
statement, benefit runs, how-to-apply lines and embedded data, and never a line with a dollar figure; pay written
without one is not protected. The posting names its **current copy** (`current_cleansed_id`) and a role names the
posting its text comes from (`text_posting_id`). A copy is **whole** when it is not empty, not `partial` and has 300 or
more characters (`cleansed.MIN_TEXT`). `js_postings.text` and a role's duplicate `description` are the two copies PRD 58
removes: not "the text", and not a place to read from once the layers hold it. Spec: `docs/spec/backlog/database-plan.md`,
Wave 3.

## A posting's parts

A posting's text is cut by code (`research/posting_parts.cut`) into the outline's text parts: **Description** (the whole text), **Responsibilities**, **Qualifications**, **Preferred** and **Benefits / Compensation**. A part is the posting's own lines, verbatim, or **not found** (None); a gate that searches a part it cannot find passes the role with a note and never reads the whole text instead. No model cuts a part and none is stored.

A **terms gate** is a Hard pass line (kind `posting_terms`) that searches one of those text parts for the terms the user lists (whole words, any case) and stops a role whose part holds one; the stop reason names the part, the sentence and the term. A posting without the part passes with a note. With its **Claude check** on, only the matching sentences go to the short Claude read, which must quote the line it rests on (PRD 30.12). **Leads business development** and **Main work** are terms gates too (release 2.13.0): each says which part it searches (the whole posting for now) and shows its terms, with the Claude check on, and the Claude read is given only the matching sentences. Leads business development's terms are the user's, an empty list on a new install (the read is off until one exists); Main work's are its words (PRD 30.12, 46.4). Hard pass lists its rows in four stages, in the order the app checks them (When the job is found; When the posting is read; After the employer is researched or the role analysed; All the time), and the reason a role shows follows that order, then the row; a terms gate's pane says the part it searches, its terms and the Claude check (PRD 30.12).

## A row, a first match, an any of, graded requirements, decided

On Prioritization every ask is a **row**, and all rows add up (that sum is the "and"). Two kinds of row hold several
**statements**: a **first match** (an ordered list, each statement with its own points; the first one true of the
posting from the top decides, and the row's most is its largest positive statement) and an **any of** (one set of points
earned once when any one statement is true). The screens say "first match", "any of", "statement" and "row", and never
"group", "all of" or "ranked list" (on Prioritization; the Pipeline's Ranked list is another thing, defined above; in
the code a first match is kind `best`, an any of kind `any`). **Graded requirements** is the checkbox "Let the app grade
the requirements": the app gives each requirement the analyst rated Proven, Transferable or Unproven the points the
owner set (five numbers), decides it itself and never asks an agent. A row is **decided** when it can be settled from an
answer, the employer's record or the classes; **coverage** is the share of the points a role could earn that are
decided, and a fit is the points earned as a percent of the points a role could earn. There is **no partial credit**: a
met row earns its full points, and one that is not met, partly met, unknown or unanswered earns nothing, so a role whose
asks have not been checked scores low. A **suggestion** is a note left for the owner (put these asks in one row, or
remove asks the grading counts again); it changes nothing until the owner uses it and saves.

## The app's pages

The top bar of the app (`app/`) has two groups. At the left: **My Resume** (was Me; five tabs: Master resume, Find Gaps,
Resume Rules, Cover Letter Rules and Document Creation Rules), **Search Settings** (Where to look, What to look for,
Hard pass, Prioritization, About; was Profile), **Pipeline** and **Employers**. At the right end: **Notifications**
(what needs the owner, what the app has to tell them, what the agents have open and finished, past decisions; was Inbox,
and now holds what was the Tasks page) and **Agent Settings** (Your agents, How they work and Missions; was Agents, with
Missions moved in). The addresses keep the old names (`#/me`, `#/profile`, `#/inbox`, `#/agents` and `#/missions`). "The
profile" with a small p is still the match profile, the stored documents; Search Settings is the page that edits them.

## Catch-up

In the app (`app/`), the **catch-up** is what follows a tracker import that leaves roles to research: every role the
tracker has brought in that is still in play (Found, Needs Drafted, Ready to Apply, Applied, Active Discussion; not
Rejected, Gone Quiet, Withdrew or Gated out) and was never researched is researched by the analyst one after another,
straight away: applications first (Applied and Active Discussion, the most recent first), then Ready to Apply, then the
rest, the likeliest first. It is not the nightly Analyse the finds: it has no number for a night and no research bar
(there is none now, and an imported role has no score yet), and it shows on Missions as its own run, "the catch-up after
an import", in Analyse the finds' history. It is held by Claude's peak hours (when the owner avoids them) and by
Claude's **usage limit**, and picks up in the next window, not the next night. A role it researches keeps the stage it
is in; only a Found role moves. It also looks for the job system of each employer of those roles that has none
(`resolve.py`).

## Find Gaps, a theme, a sample

**Find Gaps** (the second tab of My Resume) reads a **sample** of postings for one role and says what they ask that the
master resume does not yet show. The sample is up to 10 stored postings, at most one from each employer (at least 5),
or, for a title that is not a target role, about 10 an agent finds on the public web. A **theme** is one ask as several
postings put it in different words; it has a kind (required, preferred or responsibility), how many of the sample ask it
("7 of 10") and a grade, **Proven, Transferable or Unproven**, in the analyst's own rules, against the whole master
resume. A target role keeps its latest run; the run goes stale when the resume changes (Check again grades the same
postings again; New sample draws others). **Not relevant** hides a theme for that role and touches nothing else; the
owner alone adds what is true, with **Add to resume**.

## Fresh read, and the Reviewer

A **fresh read** is a read of a document by a session that did not write it and was not given the writer's notes or
citations. The **Reviewer** is the runner role that makes one: of a packet, of the master resume and of an interview
prep report. The writer checking its own draft, or a linter passing, is not a fresh read. "Lint passed" means the
mechanical rules held; it says nothing about whether a claim is true, or the right claim for this posting.

## Proposal

An agent's suggested change to one of the owner's documents (the master resume, the profile, the writing rules), shown
as before and after for the owner to accept or reject. It is not an edit: a document changes only when the owner
accepts, and the version history says who suggested it. The coach, the reviewer and the resume passes all speak in
proposals.

## Standing variant

A saved cut of the master resume for one target role (a What to look for tab): which jobs lead, which bullets stay,
which summary opens. A packet is that variant tailored to one posting. It is not a second master: it only subtracts from
the master, so it can never hold a claim the master does not.

## Crib sheet, and the apply kit

The **crib sheet** is a one-page summary kept for each packet: the problem the employer is hiring to
solve, the pay line, the posting's hard gates and the form notes. In the app it is not a file. It is shown on the role
page as the **apply kit**, together with everything else the owner needs beside the form: the resume and letter to
upload, the references to attach, and the answers ready to paste. Neither the crib sheet nor the estimated ask is made
as a separate document: the ask is the role's Starting expectation tab. The interview prep report reads the same part
and does not copy it. No browser extension is part of this.

## Conversation

A turn-by-turn talk between the owner and the Coach: the build interview, the mock interview and the career coach. Each
of the owner's turns starts a short session and the transcript is kept. It is not a live chat session: nothing stays
open between turns.

## A to-do

A **to-do** is a small row the code writes in the same save as a change, saying "look at this" (never "do this"):
a topic (`role.settle`, `deck.dirty`) and a key (a role's id, empty for the whole owner, `*` for anything of the topic).
It lives in `js_todos` and belongs to the change-driven work queue (the work queue spec). It is internal and
never shown: it is not an **Inbox task** (a thing for the owner to do or decide, `Task`) and not a **plan task**
(`PlanTask`, a step of a site project). Since phase 2 a dispatcher takes some of them (the cheap filter, the making of
roles, the read of descriptions and two **ticks**: to-dos with a due time that post themselves again, a minute tick and
an hour tick); the hour's janitor deletes the old ones nothing takes.

## Page program, engine program, notice and bell

The app runs as two programs on one SQLite file. The **page program** (`app/backend/app/jobsearch/page.py`) is the one at the owner's address (port 8430): it serves the built page, every read, every click of the owner, the live stream and the owner's action door, and it runs no schedule and no work. The **engine program** (`engine.py`, the page's port plus 100) runs the schedule, the work queue, the fetchers and the doors the lanes use (`/mcp`, `/mcp-browser` and the runner's routes under `/api/v1/agent/`). Say "the engine program" for this process: "the engine" alone in older text can also mean the **process engine** (the vendored BPMN runner, `app/packages/process-engine`), which runs inside the engine program. The **notice** (`app/notice.py`) is the one small datagram the engine program sends the page program after it commits something the owner can see (ids and tags, never row data); the page reads the rows and pushes them to the open screens. A page that missed one, or an engine that restarted, is caught up by one **resync**, which makes the screens read again. The **bell** is the same kind of datagram the other way: a hint to the engine that there is work, never the only record of it (the work is a row first).

## Challenger and held

A **challenger** is a ranked, unread First Impression role (one whose posting text the app holds; a role without it has no number and is no challenger, PRD 24.24) whose number is above the weakest Second Impression number (the bar); while Second Impression has open seats there is no bar and only as many of the best unread roles as there are open seats are challengers (PRD 24.15b). Every challenger is worked best number first until it is read, or the bar rises above it, or it is gated out or closed. A challenger is **held** when it cannot be worked now (its board is stopped, its host is resting, the employer gap, no way to read it, waiting for ranking, waiting for off hours, given up): it carries one reason and a time on its card, takes no read or lookup place, and never stops the next challenger being taken.

**First Impression** holds only roles whose posting's own text the app holds and Haiku has ranked against it; a rank made from a title, a listing blurb or a search snippet places nothing there (PRD 24.24, 2.44.3).

**Followup needed** also holds every role without its posting's text, with no number and no scout fit, chased best title first (the most words of the owner's target titles, then youngest first) until the text comes; a stored role whose title the title screen fails is closed as Gated out, once, by the owner's `followup.title_screen` (PRD 30.3a, 39.14, 2.44.4); then it goes the normal way (PRD 24.24). Since 2.45.0 it holds only job-board data that truly needs follow-up (a board row with no way yet to the original posting, pasted or scout data): a posting from an employer's own site, or a board row whose own data gives the original address, is Sourced at once and waits in Landing Zone, never here (the owner, 2026-11-30, PRD 32.6a).

The **employer gap** holds every further role at an employer once two applications there began within the days set (60); an actively rejected application (Rejected, or closed as "they said no") no longer counts, so a rejection frees a spot; Withdrawn and Gone Quiet still count. The card says the day a spot is next expected (PRD 24.24, 2.44.3).

## Follow up, the Kanban rule and figures (2.52.0)

**Follow up** (mission key `followup`, "Follow up" on the Schedule tab) is the scheduled mission for the code-only part of the browser queue: the source, read and listing items of the roles in Followup needed. It has its own 7 x 24 grid (default: Read in your browser's cells at migration, else 1 to 7 AM), joins the missions that search, has no Claude and nothing of its own to start, and also holds the lookup of a board's own site and, since 2.53.0, the card lookup on the owner's search engine; the research step's careers-page loads are in the Research employers grid's hours. **Read in your browser** is now the session and browser work only. (PRD 25.14, 32.6.)

**The Kanban rule** (the owner, 2026-12-03: "the card more to the right goes first before starting new work") says that in a job system's group, the item reads and sources for roles the app already holds go before the next board read. A board turn starts only when no waiting item of that group can run now; a board in flight is never cut; the yield is bounded; no pace, rest, refusal or stop rule changes. (PRD 28.5k.)

**A figure** (`app/backend/app/jobsearch/figures/`) is one measure of the day, registered by name, returning a door part under `night.summary`'s `measures`, or nothing when the day recorded nothing (never an invented zero). Figures are read on a reader and take no writer's turn; since 2.53.0 some also feed a measure line on a screen. (PRD 50.5a, 50.5b.)

**A duplicate role** (Followup needed) is one that shares an employer and a posting address with a kept role; the merge closes it as Gone Quiet with the reason Duplicate and names the kept role. Nothing is deleted. (PRD 32.6b.)

## Measure lines, archived versions and the watch task (2.53.0)

**A measure line** is one quiet line of plain words on a screen (the Schedule tab's backlog, Agents' cost and backup, Where to look, a Pipeline stage, Ready to Launch, the profile's History sheet), built from a figure by `GET /api/v1/measures/{screen}` on a reader. It shows minutes, cents and counts, never seconds, and is left out when the day recorded nothing. (PRD 50.5b.)

**An archived version** is a stored version of a process (`proc_versions.archived_at` set) that no longer loads and has a newer one that does: the engine skips it, the history still lists it, and nothing is deleted. (PRD 16.2.)

**The card lookup** finds the employer's own site for a role that has a title and a company but no link, by asking the owner's own search engine ("<company> careers"), in the Follow up grid's hours. (PRD 28.14, 32.3i.)

**The watch task** (`resumebot-start-watch`) was removed in 2.54.0: the owner ruled a watcher of the watcher circular (2026-12-04), so the install registers none, `stack.py revive` is gone, and setup removes one a 2.53.0 install left. (docs/local-instance.md, docs/install.md.)

## Posting ask

A sentence planted in a posting that asks its reader for a specific word, phrase or marker. Two kinds: `person`, addressed to the human reader to show they read it, and `ai`, about AI use or addressed to an AI, LLM, agent, assistant or model. The analyst lists them (`posting_asks`, each with the quote, the kind, the word asked for and where it goes); one is never followed by a model. A `person` ask is added by code as one standard line at the end of the document, `Adding per instructions: <ask>`; an `ai` ask is added only when the owner says yes on that role. (docs/PRD.md 43.11.)

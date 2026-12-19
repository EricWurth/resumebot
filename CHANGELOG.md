# What changed

The newest release is first. Each public release adds its section here.

## 3.6.4

- **A posting's text being read when a block ends is finished and kept.** It used to be thrown away and fetched from
  the site again by the step that reads what is left. Now it is read once, and nothing new starts after the block's
  end.
- **A Gated out role shows why it is still stopped on today's facts.** When an edited listing still fails the same
  rule but on new pay or a new place, the role now shows the new reason and place, with a line in its history.

## 3.6.3

Gated out roles get a second look, and the day's read loses less time.

- **A Gated out role is judged again when its posting changes.** When the employer puts up a newer listing that the
  app links to the role, or edits the listing (its date, place, way of working or pay), the role is checked against
  your gates once more and moves on if it now passes. A role that still stops at the same gate gets no new line in its
  history. Roles whose postings are all closed are left alone, and if one role's check fails, it is named and the
  others are still checked.
- **Fewer failed reads through the VPN.** A board read through the tunnel could fail with "Server disconnected without
  sending a response", because a connection was reused after the other side had closed it. The tunnel now lets idle
  connections go as quickly as direct reads do.
- **A job system read only in the page browser starts on time.** It no longer waits about an hour into a block before
  its first read, and now begins within the first ten minutes.

## 3.6.2

Installing and updating are safer and say more, and the day's read loses less time.

- **The day's read fails less and waits less.** A job system's boards no longer fail with "Server disconnected"
  because the app kept an idle connection open a moment longer than the server did; it now lets one go after 3
  seconds. A board's turn also no longer waits two minutes for work that cannot run in that hour.
- **The install times itself.** Each step's seconds are kept in the install's status file and log, a long step says it is
  still working about every ten seconds, and the last lines give the total, the slowest steps, the browser the page runs
  in and, on an update, how long the app was down. `resumebot doctor` names the browser too.
- **Checks before anything changes.** The install looks for about 3 GB of free disk space (1 GB for an update, and room for the backup of
  your database) and for another program holding the app's page or engine port, and stops with one sentence if so.
  Nothing has been replaced at that point; on an update the port check comes after the old app is stopped.
- **Clearer failures.** A download or build that fails now names its likely cause (a full disk, a file name too long, a
  proxy, the network) instead of always saying to check the internet connection.
- **The page browser download is tried three times** before the app falls back to Firefox, and the install says which
  browser it ended on.
- **An update keeps your older backup until the new version works.** The older installer backup is deleted only after the
  new version has passed its check.
- **Going back after an update** is described correctly: put the database back with the restore tool, since the
  installer's backup is compressed.
- **A failed update puts the old version back even when an earlier failed copy is in the way.** Read-only git files in
  that copy no longer stop the swap, and the install's status file now carries the lines that say what was put back.
- **The install's lines show up as they happen**, not all at the end, when something reads them through a pipe.
- **A start that crashes tells you at once.** If the page or the engine keeps ending as the app starts,
  `resumebot start` stops waiting after the third time and names the program and the log to read, instead of
  waiting five minutes.
- Missing programs are named with the exact command that installs them, and the install plan says what it will do.
- **On Windows the install fetches Node and uv itself.** Each comes as a download whose checksum the install checks
  against the one the publisher lists, and is unpacked into a folder of its own under your user folder (no installer, no
  permission prompt, no change to your PATH or registry). A download that fails or does not match leaves nothing behind
  and the install says so and tries winget instead.
- **Git is no longer needed to install from GitHub.** The newest release comes as one zip, fetched once (not twice), and
  an install made that way knows its version without git. Every download is tried three times. Another repository
  address is still read with git.
- **A failed update puts the old version back by itself when that is safe.** If the new version cannot be set up or
  started, and your database still says what it said before the update, the old version is put back and started again
  (the failed one is kept beside it for a look). A port still held after the old app was stopped no longer leaves the app
  down. If the database changed, nothing is put back by itself: the app is stopped and the install prints the exact command
  that restores your backup. Your database is never restored or overwritten automatically, and the backup stays.
  If the database cannot be read, that counts as changed. A Ctrl-C during an update is handled the same way, and an update
  that cannot stop the app starts it again.
- **Setup is faster.** The app's packages are installed with uv when it is found (pip otherwise, with the same checksums),
  and the page is built at the same time. If one of them fails, the other is stopped and the real cause is shown.
- **On Windows the install starts with one command and runs outside the Claude desktop app.** The desktop app gives
  what it starts a private copy of your user folder, so an install run inside it landed where the real app never looks.
  The install skill now asks one question (your name), then starts the install as a one-off Windows task of your own,
  which sees the real folders and removes itself when it ends. Its progress is a small file that holds only fixed text,
  and a new session shows it while the install is running, waiting for you or failed. If this PC does not allow the
  task, the skill runs the same install in a terminal instead. A Mac keeps its own route.
  The status is shown for two hours at most, a second start while the first waits for your sign-in no longer starts a
  second install, and a name or address that could split the command is refused. Downloads redirected to a plain http
  address are refused.
- **A program the install found is the one it starts.** On Windows a program found after the install rebuilt its list
  of folders was started by name from the old list, and the install then blamed an old Node version. A missing program is
  now reported as not found, and the Python the install adds is no longer linked into your own folders.
- **A door or shortcut that cannot be made no longer fails the install.** The app is installed and running by then, so the
  install says what to redo (`resumebot connect` or `resumebot shortcut`) and ends with a note.
- **The sign-in is the last step, and waiting for it is not a failure.** If you have not approved it within ten minutes
  the install ends as waiting for you, with the one command that finishes it.
- **The install keeps a small status file** (`--status-file`) that is renewed every two seconds, so whatever watches it is
  never left in silence, and it keeps the PC from falling asleep while it runs.

## 3.6.1

- **One board that stops answering no longer holds up the rest.** A board that never answers is given up on after a set
  time and the other boards are read as planned.
- **Checking every job against your rules as a preview no longer makes the app stop answering.** The check runs in
  small steps, so the page and the rest of the app keep working while it runs.

## 3.6.0

- **Remote jobs that won't hire in your state:** a remote job whose posting lists the states it hires in, or the states
  it doesn't, is stopped when yours is left out. The reason lists the states as the posting does. Your state is the one
  in your home place.
- **Hybrid and remote as technology words:** "hybrid cloud", "agile and hybrid delivery" or "remote monitoring" no longer
  counts as the posting saying how the job is worked. Roles already read are checked again once.
- **The employer's own industry:** a new employer fact for How to prioritize and the other lists of facts. It reads only
  the industry the employer itself is in, not the industries its customers are in.

## 3.5.5

- **Finding an employer's job board:** a careers page that stops answering while it is scrolled is read as it is after
  10 seconds. It used to hold the app's browser for five minutes, and the page was then thrown away unread.
- **Speed:** making a role from a new posting, from mail or while it is researched looks up only that employer's roles
  instead of going through every role. The count of the day's analyses and the wait shown for the browser's work read
  less too.
- Starting or closing a browser that never answers ends after a set time instead of waiting for good.
- Two sites under the same country ending (such as `.co.uk`) are no longer taken for one site.

## 3.5.4

Fixes to how the app reads a posting, found by checking 177 roles line by line. Roles already researched keep their
grades.

- **Qualifications and duties:** more headings are recognised, so fewer are missed. Benefits, pay and company text after
  the qualifications are no longer counted as requirements. A line the posting calls preferred counts as preferred, and
  a requirement printed twice counts once.
- **Text:** a long posting read in the app's browser keeps its lines instead of being stored as one long line.
- **Place:** a town on the line under "Location" is read, and a whole sentence is never stored as a place. The analyst
  can now say a posting names a town but not how the job is worked, instead of guessing.
- **Pay:** a range with the currency after the figures is read. When a posting lists pay by place, the range for the
  role's own place is used.
- **Titles:** a job title taken from a listing no longer has the place and work type stuck to its end.
- **Employer names:** a new posting is filed under the employer, not under the name of the job system it was posted on,
  when its link says who the employer is.
- "Travel is required" followed by a percentage is read, and two more ways of writing a date are understood.

## 3.5.3

- A role's graded research is never replaced by an answer that grades nothing. The role keeps its research, its fit and
  its place, and its history says so.
- The few low-ranked roles read each day to test the cut-off line are taken from those ranked 25 or more.
- Duties a posting lists as plain lines, with no bullet marks, are now counted and graded. Roles already researched keep
  their grades.
- A job added by link keeps the posting date its job system gives.
- A section heading written between stars is no longer counted as a duty.
- A broken address in a redirect no longer stops a read partway.
- Reading the mail yourself with a working login clears the "mailbox refused the login" notice and starts the mail
  again, unless you paused it.

## 3.5.2

- When your mailbox refuses the login, the app says so once in your Inbox and pauses reading the mail, instead of trying
  again every hour. "Check it" with a working login, or connecting again, starts it again.
- A page or engine that has stopped answering is really ended and started again once. It could stay stuck for minutes
  before.
- The install asks for Node 22.12 or newer (it accepted versions the app could not start with), and it finds Claude
  Code installed with WinGet.
- The settings file is read the same way everywhere, so a comment after a value is never taken as part of it.
- An install still on the old Postgres database can no longer be updated straight to this version. Update it to 1.188.0,
  run `resumebot copy-to-sqlite` there, then update to this version. The app says this and changes nothing.

## 3.5.1

- A role outside your places is stopped sooner. When the app's short read finds the town in a posting, the town now
  goes on the role at once, so the place rule can stop it before an analysis is spent. Roles still waiting that were
  read before are checked again once.
- A posting read in the app's browser keeps the date it says it was posted. Those dates used to be dropped, so the
  role showed "Posted: not given". Postings already read stay undated.
- A role's research is never replaced by an empty one when a session sends only a summary.
- The duties of a posting are counted better: a bullet mark on a line of its own belongs to the words under it, and
  a long heading such as "You may be a good fit if you have:" ends the duties.
- A number a setting refuses (a fraction, zero or nothing) goes back to the saved one instead of staying in the box.
- An apply link that lands on the same job board with or without "www." counts as the board's own form.
- The page and the engine do less work: only the open role is read again when something changes, the browser's queue
  reads only its open items, mail is matched once per message, and starting up holds the database less.

## 3.5.0

- A role's card shows both dates: when the posting says it was posted ("Posted: not given" when it says nothing), and
  when the app first found it.
- The bonus for a new role is given only when the posting says when it was posted. A role whose age is counted from
  when the app first found it gets no bonus.
- The morning's live-data check no longer reports a false failure just after an update, while the queue's stored
  numbers are still being refreshed.

## 3.4.0

The match is graded more carefully, and you can correct any grade.

- A Proven grade must quote your resume: the analyst copies the words from the resume line it cites and says what
  the posting asks that the line does not show. A grade whose quote is not in the line, or that leaves something
  missing, is lowered by the app, and the role says why.
- Each duty in a posting is numbered and answered once. A role whose duties were not all graded says how many on
  its card and its page, and is never held for it.
- You can change the grade of a duty or a preferred item, not only a required one, and your corrections now carry
  over when a role is researched again.
- The app finds more of a posting's requirement sections: headings in bold, capitals or after a separator, a short
  line over a list of qualifications, and sections the first ranking points out.
- The bonus for a new role fades over its first days instead of ending at once.
- Roles you opened in Launch get their own group in Ready to Launch, and their seats go to the next best roles.
- A small share of each day's analyses goes to roles below the line, so a role ranked low by mistake can come up.
- A posting with too little text is no longer ranked.
- Each move and open of a role keeps what the matcher said at the time, for later checks of the match.

## 3.3.1

- A job system read in the page browser no longer gives up on a board when its search box draws slowly: the app
  waits a little longer, and a page that draws nothing is treated like a site that is down (no try spent, read on a
  later day) instead of as a changed site. A board with a drawn page and no search box is still reported as changed.
- A recording of a posting no longer waits on its own open tab, which had held it untried all night.
- The morning check (night.verdict) now sees every long database hold, counts only the nightly backup, flags an item
  held over and over by the app's own reader, and says when the day is not finished yet.
- Recording what was handed to a session holds the database's write turn only for the write itself.

## 3.3.0

The queue now orders roles the way a hiring manager reads a posting: can you do the work?

- Duties count most. A role's match follows how much of the posting's duties your resume shows you have done; the
  required qualifications are the baseline (a missing one holds a role back, a met one adds little), and preferred
  items are a bonus only.
- A posting with no duty list is scored from its qualifications with an assumed duty match taken from your own
  roles, so such postings no longer crowd the top of the queue.
- Years of experience are graded on a curve when the analyst can count them: a little short costs a little, more
  years than asked never cost anything, and years never lift a role the analyst did not rate Proven.
- Every researched role is re-scored from its stored analysis when the app starts, with no new model calls. The fit
  percent you see on a role is unchanged; only the order of the queue moves.
- Updated page build and lint tools.

## 3.2.1

Fixes from a review of the roles in Ready to Launch and a bug hunt across the app.

- A "Position Summary" or "Role Overview" heading no longer opens the required list: its bullets are graded as duties.
- A posting whose text says "Date: Nov 25, 2026" is aged from that date, not from the day the app found it.
- A role on a hosted careers page shows its employer, not the hosting job board's name.
- A rejection or interview email for a longer title ("Senior Designer") no longer closes or moves a tracked role with
  a shorter one ("Designer"), and mail left after a failed read is acted on without waiting for new mail.
- The follow-up duplicate merge no longer closes different roles at one employer that share only a careers address.
- A page browser that died no longer stalls the night until the app restarts, and a refusal from an embedded frame is
  no longer taken as the page's own.
- A session's click to a stopped or resting site is refused, a page that will not load no longer spends a try, and
  the page digest answers within its time limit.
- A paused mission's items no longer hold the board reads back; boards read in one hour are not counted twice.
- The employer rule for a role posted through another company's job board is the same in every check, and a term
  deep in a long duty is still seen by the terms check.
- A planted sentence the posting does not hold is never printed, and a revised packet is not handed the earlier
  packet's added line.
- Smaller fixes: a slow page selector, a malformed pay figure, a scheduled scout lost to skipped passes, the morning
  checks after a day with no Claude session, link fixes that merge and edit in one batch, a blank employer name, and
  four screens (Follow up's setup box, Agents after a failed refresh, two forms that closed before a refused save, and
  a silent failure on the include-an-ask switch).

## 3.2.0

- Camoufox on a Mac: setup now downloads the Camoufox build for Apple silicon or Intel Macs, the same version as on
  Windows, and checks it against its published checksum.
- A Firefox fallback for the page browser: when Camoufox is missing, fails its checksum or will not start, on a Mac or
  on Windows, the page browser runs on Firefox (Playwright's own build, which setup downloads) instead of stopping.
  It keeps every rule: a visible window with a profile of its own, your VPN, WebRTC off and muted tabs. Setup and the
  log say which browser is in use and why. A Camoufox that would not start is not tried again until the app restarts.

## resumebot 3 (3.1.6)

Everything since 2.9.2, the last public release.

### What's new in resumebot 3: a hardened search

resumebot 3 is about the nightly search holding up. It reads sites the way a person does, one bad answer no longer shuts down a
whole job system, and the night's time goes to roles that can still go somewhere.

**It reads like a person**
- Pages are opened by clicking the row in the site's own results, read at a person's pace with breaks, and closed. A board
  is read in one visit: only the rows whose titles match your title words are opened, a few at a time.
- When you have set a VPN, every read of the job search goes through it, or nothing is read.

**One bad answer doesn't stop the search**
- A refusal pauses only the employer's board that refused, not every employer on the same job system, and a site needs two
  refusals, a day or more apart, before it is stopped.
- A first refusal is forgotten 14 days after its pause ended, so one refusal weeks ago and one today no longer stop a site
  for good.
- A site that is down, your own connection dropping, or a crash in the app's own browser is never counted as a site
  refusing. A careers page that crashes the browser's tab twice is set aside, instead of coming back every pass.
- A click that a pop-up keeps off its target, or a tab that closes under a reader, is answered plainly and the reader goes on.

**The night's time goes where it counts**
- Posting texts are read only for roles that are still live. A posting that gives no text on two reads in a row (it was
  most likely taken down) waits 14 days before it is tried again, with a note on its role. Nothing is closed for it.
- Texts that arrive during the night are read beside the boards, and they hand the job system back to its boards at short
  intervals instead of holding it for hours.
- A very large board that lists its newest postings first is read only down to your age limit between full reads, its
  pace is planned from its own size, and a read that runs out of time keeps what it already read.
- Leads you already hold are worked before a job system's next board read, and the boards unread the longest are the most
  likely to go first. Each board read is now recorded, and the morning check says whether that order held.

**Each job keeps to its own schedule**
- Follow up's own switch decides whether its reads run; switching off Read in your browser no longer stops them.
- A scheduled scout that finds a search already running is not counted as the day's run, and analysis you start yourself
  counts toward its ticked hour. Two messages that looked like faults now say the read ran out of its time.

**Smaller fixes**
- A link you add on a job system that is read from its feed is named from the feed, not left untitled.
- The engine's pauses during a night are shorter (copying your profile now costs about a quarter of what it did), and
  starting it no longer prints hundreds of warnings about old process versions.

### New browsers: Camoufox, Firefox and a VPN

- **Camoufox reads the sites.** Every page resumebot reads in a browser is now read in Camoufox, a privacy-focused
  build of Firefox, in a window of its own that is never hidden. It replaces resumebot's own Chrome and its Chrome
  setting. Camoufox is not bundled with resumebot: setup downloads a pinned release and checks it by hash, and the
  install guide says where to get it by hand. Its tabs are muted, it keeps its cookies from night to night, and it
  switches WebRTC off.
- **Launch can use Firefox.** Launch in Browser opens your apply tabs in your own Chrome (the default) or your own
  Firefox: Agent Settings, Missions, "Browser Launch opens its tabs in".
- **A VPN for the job search.** In Search Settings, "Search from" takes the path of a WireGuard config file you already
  have and the country your reads must come out of. Every read of the job search (boards, employers' sites, research
  and the page browser) then goes through that tunnel, with no change to your computer's own network. If the tunnel is
  down, nothing is read, rather than reading from your own address. Launch and mail use it when it is up. The one read
  outside it is the lookup on a search engine you run yourself. It takes effect when the app next starts.

### Faster and lighter

- The night reads all the boards it owes: a job system's reading pace counts every board it has to read that night,
  and a night cut short (by a restart, say) no longer slows the next night down. Follow-up reads of roles at those job
  systems are no longer starved by that pace.
- The night's work uses much less CPU: the pipeline, the duplicate check, the browser queue and the new-postings filter
  read only the roles they need, and passes with nothing to do no longer hold the database. Fewer "database busy"
  stalls during the night's reading.
- Pages open faster: the board, a role's history, the pipeline's measures and an employer's page read through new
  indexes and no longer read data they don't show. An open board or Agents tab gathers a burst of activity into one
  reload.
- Looking for employers' careers pages stops when its hour ends, and no new look starts after the night's reading block
  has ended.
- The morning summary says "not recorded" for a day whose session figures are not written yet, instead of zeros.
- After a restart, the app starts once when you sign in to Windows. Boards read through a site recipe show in the
  board-read record.

### Instructions planted in a posting

- When a posting asks applicants to include a word to show they read it, the app adds one line at the end of your
  resume or cover letter: "Adding per instructions: <the word>". It is never worked into the text.
- Sentences in a posting aimed at AI tools (asking an AI to add a word, or asking whether you used AI) are shown on the
  role and ignored. Each has an "Include it" button if you want it added.

### Everything else since 2.9.2

**Your schedule**
- Search Settings has a new Schedule tab with a "When it runs" grid for each scheduled job: reading the employers' boards, the scout, reading in your browser, Follow up, researching employers, analysing the finds, reading your mail and opening your apply tabs. You tick the hours of each weekday a job may run (drag to paint, or use a day or hour toggle). Nothing the app starts by itself runs outside its ticked hours, including mail, research and the ranking of roles; what you start yourself still runs any time. This replaces the single window of off hours and the days to search.
- Your existing settings carry over: the reading jobs keep exactly the hours searching ran in, mail runs at 5 AM and 5 PM, research and analysis run every hour, and opening your apply tabs is off until you tick a cell. A notice tells you once. A new install reads from 1 to 7 AM.
- Follow up (the code-only reading for roles in Followup needed) has its own grid, so it no longer shares hours with Read in your browser. The Schedule tab also shows what each job last did, the browser queue's backlog, and why a job did not run.
- A big "Pause search activity" button under the grids holds everything the schedule runs until you press Resume. Work in progress stops after the item in hand, a read of the boards stops after the request in hand, and the browser is left open.
- A "night" is now one calendar day. The day's order of sites, counts, cost and summary cover the day, and a read cut off at the end of your ticked hours carries on in the next ticked hour of the same day. A read cut off by its own time share starts nothing new and is not counted as read.
- "Avoid Claude's peak hours" moved next to the grids and is off for a new install. While it is on, its hours are hatched and cannot be ticked for jobs that use Claude.
- A short check runs about 15 minutes before the first hour you have ticked each day. It only looks at your computer (the page browser starts, the tunnel answers if you use one, there is work to do, each session runner is up) and contacts no site. A failure is reported once in your notifications; a pass says nothing.
- A site or job you add waits for the next ticked hour, unless you ask for it now (Run now, Wake up).
- Quiet one-line measures now sit where they matter: the Schedule tab (the browser queue's backlog), Agents (the day's cost and limits), Where to look, Pipeline, Ready to Launch and the profile's History sheet. They add no setting.

**Finding jobs**
- Boards are read the way you read one: resumebot takes the list, skips rows whose title has none of your title words, and opens only the rest, a few at a time in background tabs that it reads for 30 to 60 seconds and closes. It holds back when the browser or the computer is short of memory, so it never opens hundreds of tabs. A board's roles are stored once, after the last tab.
- A role whose title has none of your target-title words is never opened. It is kept, marked as screened out with its reason, and returns if you change your titles. The screen uses all your search words and common short forms; generic words like "manager" or "senior" do not count as a match.
- A role whose place is a clear mismatch with your work-location rule is never opened either, and is kept as screened out with the place reason. A listing's place is taken from its link when the row shows none, and a posting's page is read at its top first, so a clear mismatch ends the read at once. A place that says remote is never a mismatch, and the country list for remote-abroad roles is wider.
- A role found on a job board is now matched, by employer and whole job title, to one open posting on the employer's own job system, so it no longer needs the board. A role with a title and company but no link can be looked up on a search engine you run yourself (Search Settings; blank means off). An employer's board is found with one search, not by guessing names, and a board belongs to an employer only by its whole name.
- A role from a board whose employer's careers page names no job system resumebot reads gets that page learned, the way a site you add is learned.
- A posting's text is read from the job system's public list or feed where one exists, and a role with no text has no score and no First Impression: it waits in Followup needed, best title first, until its text comes. A number for an unread role shows as "est. 70" in lighter type.
- Followup needed now holds only job-board roles that truly need a follow-up. A posting from an employer's own site is sourced at once, and a board role whose data gives the employer's address follows it at once. A board role not found on the employer's own site is closed ("Not found on the employer's site"), and roles waiting to reach Second Impression are worked as one queue, best number first, each saying why it waits and until when.
- Roles that a job board relays without naming the hiring company are skipped, with the reason shown.
- Followup needed roles that share a posting are closed as duplicates (the kept role is named). Roles that would age out before the queue reaches them are left, with a note.
- A job system's boards are read in an order that favours boards unread the longest, and leads you already hold are worked before new board reads start.
- A posting whose stored link is a saved search is found through the board's own search.
- A posting's "no longer available" perk line no longer closes the role.

**Reading sites politely**
- Everything about job searching goes through your VPN when you have set one, all the time: if the tunnel is wanted and not up, nothing is read. (Launch and mail use it when it is up.)
- Pages are read like a person's browsing. The page browser waits 45 to 150 seconds between pages on a site, takes a break after every few pages, scrolls a posting before reading it, opens postings by clicking the row in the site's own results, and its tabs are muted. A site's own slower pace is never undercut. A site's recipe may set a brisker pace for its own pages.
- The page browser keeps its cookies from night to night, accepts a cookie banner once, switches WebRTC off, looks nothing up when it launches, and claims the real operating system of the machine it runs on.
- A refusal from a site pauses it for 24 hours and then until your next ticked hour (48 hours for a site you added), as do a rest, a soft limit and a repeated rate limit. A second refusal stops a site. A refusal can no longer use up both tries in one night. One refused employer on a shared job system pauses only that employer's board. A bare 403 on a single posting, a bot check that clears by itself, and a page that would not load are no refusal.
- A request turned away because an earlier request was refused, because the app's own record says the site is resting, or because the app's own turn did not come is no longer counted as the site refusing, and it no longer retires a working reader. Trouble on your own connection or in the app never blames a site.
- A site's robots.txt is read once, when the site is first learned or a board found, and kept with its date; plain reads follow the kept copy. One that cannot be read at all is treated as no rules for the day.
- A job system's boards are read through its feed gently: one request at a time across the system, spread through the day, no retry after a refusal, and a rest for the day after three boards in a row refuse. A job system that answers "too many requests" is backed off for longer and its pace doubles for the day.
- A board you mark, or a system read only in the page browser, is read the way a person reads a career site: its page opens, your title words are typed in its own search box, a few new matching postings are opened, read, and left. No other request is made.
- A plain read and a page load of one site take turns, and neither starts closer than the site's own pace to the other.
- After a failed page read, the app opens a connection to the site and closes it at once, sending nothing, to tell a site that is down from your own connection being down. If your connection is down, reading pauses until it is back.
- Where to look says "Behind Cloudflare" on a site whose pages come through Cloudflare.
- Clicking Apply on a board's listing only reads where it leads. A dead link is let go, an employer's careers page is added for the next read, and a link to another job board is skipped. Nothing is signed into or filled in.

**Roles and stages**
- Employer gap: two applications at one employer within the days you set hold the third. A rejection frees a spot, while withdrawn and gone-quiet roles still count. A held role says why and the day its next spot is expected.
- Mail: the search for job mail asks in whole words and also for mail from your roles' employers, and on a Gmail-style server it finds mail with a calendar invite whatever its subject. An interview, confirmation or offer acts on the one role whose title holds every word the mail read, whoever sent it, and its move is dated to the mail's day. An interview request that names an employer but no title raises an Inbox notice; recruiter outreach that makes no role leaves a note; a mail that places on no role leaves a line in Activity. Cancellations, replies and your own mail are skipped.
- Notifications you could do nothing with are gone: a site found by the app that needs a sign-in, a mail it could not tell apart, and a search that could not finish now appear only in Activity. No notice asks you to sign in to a job board; its roles are looked for on the employer's own site and the card says so.
- A site the app found no longer asks you questions: it takes its recommended answer or is switched off with the reason on Where to look.
- A role held back in Ready to Launch says why and when.

**Launch and packets**
- Launch first checks every role (your mail, then whether the posting is still open), asks for the packets of the open ones together, then opens one new window with every role as a tab in queue order. A closed posting opens no tab, gets no packet and leaves Ready to Launch with its reason. Launch no longer closes a role because another listing on the same page says it is closed, and a Launch step retried after a busy moment neither skips a role nor opens a tab twice. A stopped Launch says it stopped.
- The packet writer plans before it writes. The cover letter is in your own words: it does not quote the posting, it ends on a first step, it cuts the employer's name by your library's rule, and it may speak to an employer's stated mission and values only when research found them. Filing re-checks your own rules and page limit. Two roles never share a packet folder.
- Roles get a packet check by writer variant, so you can see which writer's applications went further.

**Install and backups**
- A backup is made at the end of each day's last ticked hour, compressed, kept for 7 days (changeable in Agent Settings, with a switch to turn it off). A backup an update makes before changing anything is kept separately, one at a time. An overdue nightly backup covers the days it missed, and scheduled research and analysis hold from 23:30 so the backup is not blocked.
- The database is smaller: a posting's text is kept twice (as read and cleaned) instead of four times, the database is compacted once by the update, and a role's page shows the cleaned text (boilerplate left out; a line with a dollar figure is never removed). The update checks every posting's text is held whole before it drops the old copy.
- resumebot's own Chrome is gone, with its Chrome setting. Every page is read in the page browser (Camoufox), and Launch in Browser still opens your own Chrome or Firefox. Camoufox is fetched at setup from its upstream release by a pinned version and checked by hash.
- A comment after a value in the data folder's `.env` (`KEY="value" # note`) no longer ends up in the value. Debug logging (crash dumps, stall logger) is a setting in the settings file and off by default.
- The engine stops within seconds during a night's reading, handing back what was in flight. A read that dies on a busy database is written again, a restart keeps the night's plan and counts, and the program checks and restarts what has stopped.
- The Schedule, Agents, Pipeline and Where to look screens read from a measures source, and the night keeps a scorecard (reads, sites, Claude items, bytes and memory); the night log is more detailed in debug mode.
- The wait after Claude's usage limit follows the wait you chose (Agent Settings), and a packet step that hit the limit no longer counts as a failed try.

**Fixes**
- The nightly read saves each board as it is read, so a crash or the end of the day loses at most the board in hand. It no longer waits on boards that are resting or stopped, and one stuck careers page no longer holds up the rest.
- The Excel export drops characters Excel cannot store instead of failing. A Word import reads a merged cell once and keeps text in content controls and tracked insertions. Saving an import keeps a role with only bullets. Claims of an older master version are no longer served after the master is edited, and a resume line not in the resume's text is refused (hyphen-broken words are accepted).
- The browser queue no longer sits idle while work waits: a read that waits too long for its turn goes back, its site is set aside, and the next read is taken. A session is started only for an item it can take now, and a browser session's heartbeat waits out a busy app.
- Readers: "Sept" dates are read, a posting page whose title carries a tag is still the role's, a host's root with an id query is no one posting, and a posting page's title is unescaped before it is compared.
- Pages: a refused Done keeps what the stream added, Show more pages by what is held, Split confirms only the previewed choice, a cleared number box in Change done conditions is sent as empty rather than 0, the open agent's panel refreshes, and a database lock stuck by a cancelled write is healed.
- A role whose posting was closed as noise only because its page could not load is reopened.
- The stuck-work sweep every fifteen minutes finishes, an employer's research is not repeated when finding its board takes too long, and an employer merge no longer holds the database for 100 ms or more.

## 2.9.2

Everything since 2.5.8.

**Sites**
- A site you add is read after you accept the terms warning. resumebot reads that site's terms and sets its pace and hours from them, and learns a slower pace if the site pushes back.
- resumebot learns how a board's search works: the words and place you type are filled into the search, steps that chain are followed, and the search is checked to return the same roles the site showed.
- A learned board searches only roles posted since the last read, reads its refusals and empty pages from what it learned, and says in one line under "Where to look" what it learned.
- When a site offers a matching place suggestion, resumebot picks it, so boards that search by place id now work.
- Roles found on a board are followed to the employer's own site.
- When a board's own browser is signed out, resumebot reads that board's public pages instead and leaves the rest waiting quietly, without trying it again every few minutes; it carries on by itself once you sign in again.

**Mac**
- resumebot runs on macOS, with community testing: launcher, live notices, Chrome lookup and a shortcut. A stopped session now ends what it started, and a start can follow a stop.

**Install**
- One install script installs, finishes a half-made install, or updates, and looks before every step. The install skill now only calls it.
- A second install no longer takes over another install's start task or desktop shortcut.
- A start that Task Scheduler refuses says at once why.
- An install rehearsal in the repository tests a from-scratch install before a release.

**Finding roles and writing**
- A posting that says it has "now closed" or "already closed" is closed.
- The cover letter writer cuts self-grading, claims about the employer and lists, and keeps details only you could give.
- The profile draft carries the rest of the old plugin's profile skill.

**Fixes**
- Launch counts a writer session dead only when it drops its step.
- A site with a recording open is given no project that night.
- A role that waits for its employer's own posting to be found now says what it waits for on its card: its board's browser needs signing in again, or its board is stopped until a time, so a high-scoring role that is not moving no longer looks broken.

**Licence**
- resumebot is now licensed under AGPL-3.0-only (it was MIT).

## 2.5.8

Everything since 2.5.1.

**Starting resumebot**
- A desktop shortcut starts resumebot and opens its page. It replaces starting at sign-in, and an install that started at sign-in has that switched off. Pin the shortcut wherever you like.
- Starting resumebot, from the shortcut or from Claude, no longer opens console windows.
- The shortcut shows resumebot's own icon.

**Setup and updates**
- Every setup step looks before it acts. A step that is already done and working is skipped, a broken piece is repaired on its own, and a missing one is done.
- Connecting Claude keeps a connection that already works, and puts the old one back if a new one fails.
- A setup that stopped halfway is finished on the next run.
- A start that cannot come up says why within about 30 seconds, and writes the reason to `logs/start.log`.
- `resumebot doctor` names each missing piece, which Claude Code it found, and which Claude Code settings file it read.
- No setup command prints a sign-in token, or any part of one.
- Setup no longer crashes on characters Windows' console cannot show.

**Finding roles**
- A posting placed only in a state ("Indiana, United States") is held as a place to check, not screened out by your work location.
- A posting that lists several cities is judged by all of them, not only the first one an employer's job list shows.
- A role is no longer closed because one read of the employer's page came back empty or half loaded. It is checked again later.
- A role is no longer closed because another listing on the same page said it was no longer taking applications.

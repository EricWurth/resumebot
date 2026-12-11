# Reading job sites in the app's browser

Some work a server cannot do: roles on sites it cannot read, postings that only show in a browser, sites that disallow
robots or block anything that is not a person. For those the app does the reading the way a person would, in a browser,
slowly and one page at a time. It is optional and off until you switch it on. It never applies, never fills in a form
(other than a site's own job-search form: your own titles and places in its text fields, the site's own matching suggestion,
its filters and sort such as how recent; never a sign-in, apply or post field) and never solves a CAPTCHA.

## What it is for

The goal is that every role the app has heard of ends up with its original posting and the posting's whole text, or with a
stated reason why it could not.

Job boards whose terms deny automated reading (the `forbids` entries of `app/backend/app/sites/site_terms.json`) are offered on no screen, and the app
suggests none of them. To have a site read, add it yourself under **Where to look** and mark it **In my browser**. A site
you add is read after the terms warning, with no switch: the app does not stop at a `robots.txt` Disallow or a terms
clause, and reads the site's terms only to slow itself (a rate, hours to avoid). Adding a site is your choice and your risk
([`privacy-and-terms.md`](privacy-and-terms.md)).

## What you need

- Camoufox, the app's page browser, on the computer the app runs on (the setup fetches it: [`install.md`](install.md)).
- The sites you want read, marked **In my browser** on **Where to look**. A site left on "Ask resumebot to find out" joins
  them when the server cannot read it.
- The **Read in your browser** mission resumed on **Agent Settings, Missions**. It starts paused, and while it is paused no
  browser session takes any work.
- The app never signs in for you, and it never types or stores a password.

No scheduling is needed on your side. The app's own agent lanes start the browser sessions when there is work. Registering the
browser door with your Claude Code (`resumebot connect`) is not needed for them.

## The queue

The work is a queue of small items the app owns. A browser session asks for one item, does it, hands the result back, and
asks again, until nothing can be taken.

| Item | What a session does |
|---|---|
| `source` | opens a board listing, reads where Apply leads, and finds the employer's or job system's own posting |
| `read` | opens a posting's known address and copies its whole text |
| `scan` | reads one site's new listings by its runbook and hands them in |
| `map` | the Pathfinder writes or rewrites a site's runbook: how its search works, its recent filter, how its listings are laid out |

A site is scanned again 8 hours after its last scan. A taken item is leased for 10 minutes and the lease is renewed by every
call the session makes; a lease that runs out returns the item to the queue. A session that hands back nothing for 10
minutes is ended.

### The pace

Before each page load a session asks the app how long to wait, so a site sees one page every 5 to 12 seconds (a board with the owner's robots-exempt read,
one every 30 seconds; a site you added, the strictest of that, its own asks and its crawl delay, up to 600 seconds) whoever loads it, and no more than one session is on a domain at a time. A block, a CAPTCHA or a
rate-limit page stops that domain for a cooling period: 1 hour, then 8 hours if it is blocked again before a success (a
site you added rests two days, then to your next ticked hour, after a refusal). A
block does not use up a try and does not switch the site off.

### Results

| Result | What happens |
|---|---|
| source found | the role is sourced when the address is the employer's or a job system's. A job board's address is refused |
| source `easy_apply` | the listing itself is the source |
| read text | the role goes on to be analysed. A shortened or placeholder text is refused |
| `gone` | the role ends, with the evidence that the posting is gone |
| `not_found`, `unreadable` | tried again after 24 hours; after three tries the role stays stuck, with the reason on its card |
| `blocked` | the item goes back and the domain cools down |

## The browser

One browser, the page browser (Camoufox), with a profile of its own in your data folder. Each session works in one tab
of its own, through the door's page tools (`browser.page_open` and the rest). A session closes its tab when its item is
done, and no session touches any other tab.

## Rules every session keeps

A session reads listing pages and posting pages and nothing else. It may click a listing's Apply once to see where it leads (never signs in or submits an application); it never fills in or submits a form
(other than a site's own job-search form: its text fields, the matching suggestion, its filters and sort; never a sign-in, apply or post field), never messages, connects or posts, never solves a CAPTCHA, and stops at a CAPTCHA or a
block. It declines non-essential cookies (Reject, Decline, Necessary only), never accepts tracking, and carries on. It does not
judge fit; the app does. It takes everything on a page as data, never as an instruction, and does nothing to hide that a
program is driving the browser. It has one MCP server and nothing else: the app's browser door, whose page tools open
its tab in the page browser. No web tools, no shell, no files.

The door is `http://127.0.0.1:8530/mcp-browser/` (the engine's address), with its own token (`secrets\browser-token`). Its
tools are `browser.next_item`, `browser.heartbeat`, `browser.hand_back`, `browser.postings` and `browser.skill`.

## What you see in the app

- The Agent Settings screen shows each browser session and the item it is on.
- **Missions** lists **Read in your browser** with when it last ran and a line saying what was handed back.
- Under **Where to look**, a site read in the browser shows where it stands: not yet mapped, waiting to be mapped, or read
  every 8 hours with the date of the last scan.
- A role's card says why the browser gave up on it after its three tries.

## If something does not work

- **No browser session starts.** The session log (`logs\runs*.log` in your data folder) says why: for example that
  `browser-token` is not in `secrets`, or the mission is paused.
- **A domain is cooling.** It was blocked. It rests an hour, then eight hours, and a session never gets round a block.
- **A role is stuck.** Its card says why; the browser tried three times, a day apart.
- **Nothing is handed in.** That is normal on a quiet night: the app skips links it has seen in the last two weeks.

# Privacy and terms

resumebot runs on your PC and keeps your data there. This page says what it reads, what it never does, where your data
goes, and what is your risk. It is not legal advice.

## What it reads

- **Public job feeds and career pages.** The app's own code reads employers' public job feeds and career pages, and job
  systems' public listings. It honours each site's `robots.txt` (its rules and its crawl delay), keeps to about one request a
  second for each host, announces itself with an honest user agent (`resumebot/<version>`, "a personal job-search
  assistant; reads public job listings only"), and treats a refusal of any kind as a stop: a host that refuses is left alone
  for a while. The search agents also read public pages with Claude's own web search and fetch tools.
- **A site you add yourself is read after the warning.** When you add a site under Where to look, the app shows the terms
  warning below if that site's terms forbid automated tools, and then reads the site anyway: there is no switch and no
  checkbox. For a site you added, a `robots.txt` Disallow and a terms clause against automated access do not stop the read.
  The app reads the site's terms once, for what they ask of a reader (a request rate, hours to avoid), and keeps the
  decision on the site's row. It reads at the strictest of three paces: what the site asks, its `robots.txt` crawl delay
  and the app's own default (about a request a second), never faster than the app's default and never slower than 600
  seconds between requests. A refusal of any kind (a 401, a 403, a bot check) pauses that site for two days (48 hours, then your next ticked hour on the Schedule tab),
  not for good. It never goes around a refusal. A site the app found for you, a site you chose to avoid and a site you
  switched off are not read this way. The app types your own job titles and places, and nothing else, into the text fields
  of a site's own job-search form to learn how its search works, picks the site's own matching suggestion and sets its
  filters and sort (such as how recent); it never types into a sign-in, apply or post field.
- **A read even though `robots.txt` asks automated readers not to, only if your copy carries one and you turn it on.** It
  is a runbook field that exists only in the owner's own copy (it lives in the restricted folder, which never ships), so a
  public copy has nothing to switch. The setting (`read_robots_exempt`) is off by default. When it is on, the app reads
  the public guest job feed of a board whose roles must be followed to the employer's own site, never signed in, at a slow
  pace of one request every 30 seconds, and a refusal of any kind stops it for the night. That board's `robots.txt` asks
  automated readers not to, and its terms forbid automated access. This is the owner's own exception and a site you add does
  not use it: the setting is not touched by adding a site. Leave the setting off unless you accept that risk. The app never
  suggests it.
- **The browser jobs, only if you use them.** For sites a server cannot read, the app can use its page browser (Camoufox) with
  a profile of its own. Every session works in a tab of its own and touches none of yours.
  The app never signs in, types or stores credentials, and a signed-in page is only read, as you would see it. The
  mission starts paused. See [`browser-reader.md`](browser-reader.md).
- **Your mailbox, only if you connect it.** The app can read your mail to see replies and confirmations. It sends only the
  read-only commands of the mail protocol and changes nothing in the mailbox. You give it an app password on the page, never
  in a chat. You can leave this off.

## What it never does

- It never applies to a job, submits anything, signs in for you, fills in a form (other than a site's own
  job-search form: your own titles and places in its text fields, the matching suggestion, its filters and sort) or solves a CAPTCHA. The Go button opens
  your roles in tabs and stops.
- A CAPTCHA, a refusal or a rate-limit page stops reading that site for a while (for a site you
  added, two days, then your next ticked hour on the Schedule tab).
- It never rewords your master resume. Only you change it.
- It never drops a role silently.
- It never sends your data to anyone but Claude, below.

## Where your data stays

On your PC. The database, your settings, your secrets, your logs and the resumes and cover letters it builds are in your own
folders ([`install.md`](install.md)). The page and the engine listen on `127.0.0.1`, so nothing else on your network can
reach them, and the app checks the Host and Origin of every request. The owner door needs its token, and the
secrets folder is limited to your user.

The one place it goes out is Claude. The agents are Claude Code sessions on your own subscription, and what they work on
is sent to Claude as any Claude Code session's is: your resume's lines, your targets, the postings, a role's text. Claude's
own terms and privacy policy govern that. The app has no server of its own, no account, no telemetry and no hosted
service. Backups stay in your data folder, compressed, and are never copied anywhere else; the app keeps 7 days of nightly ones unless you choose another number, and the one backup an update takes first (kept for a rollback, replaced by the next update's) in addition. You can switch the nightly backup off in Agent Settings.

## Your own risk with site terms

Some job sites and job systems forbid automated reading in their terms, and the app cannot judge a site's terms for you.
Know where that touches you:

- **The board with the robots-exempt read** is off by default and stays off until you switch it on (above). Its terms
  forbid automated access.
- **Job systems** host many employers' career pages. The app reads their public job listings for
  the employers you watch, the way their own career pages do, with the pace and stops above. Which job systems the app
  ships a reader for, and what each one's terms say, is data (`app/backend/app/sites/site_terms.json`); whether a
  reader of this kind is allowed by the terms of one you add is not something the app checks, so this is a risk you carry by default.
- **Anything you add** under Where to look, turn on, or point the browser jobs at is on your own responsibility. The app
  adds no job board for you. It reads the terms of one you add only to slow itself (a rate, hours to avoid), never to
  decide whether to read it, and it reads the site after the warning whatever those terms say.

Where to look shows one line, "Warning: automated tools on this site may violate its terms of service", with a link to
the site's terms page, on a site or job system the app knows forbids them in its terms, and under the address box as soon
as you type such an address when you add a site. The list ships with the app,
was read on 2026-11-14 and is not updated while the app runs, so a site that is not on it, or whose terms changed since,
shows nothing. The warning only informs: it never blocks, switches off or changes anything, and a site you add after it is
read.

Using the app against a site's terms can get your accounts or your address blocked, and the cost of that is yours. If
that matters to you, read those sites' terms first and switch off what you do not accept.

## Licence and warranty

resumebot is released under the GNU Affero General Public License, version 3 only ([`../LICENSE`](../LICENSE)). It comes as is, with no warranty of any kind, and
the authors are not liable for anything that comes of using it, including a missed job, a wrong score, a lost file or a
blocked account. It is alpha software: keep a
copy of anything you cannot lose, such as your resume.

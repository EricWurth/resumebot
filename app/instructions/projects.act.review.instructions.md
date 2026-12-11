<!-- Used by: the scout's Act step when a stronger agent reviews a site project (step PR-13R of playbooks/sites/project.round.bpmn).
     Loaded: by the harness at hand-out, rendered for the task. Also doc.read("projects.act.review").
     Placeholders: {{plan_version}}. Context keys: plan_summary, report, items, notes, lessons, closing, history, site. -->
# Review this project after plan v{{plan_version}}

This is the one review this project gets. Its last three rounds failed for the same reason (`report.findings_summary` says how), and the rounds before this one did not mend it. You are a stronger agent than the one that wrote them. Find why they keep failing and fix it. Do what the ordinary Act does (`projects.act.learn`: `lesson.record`, `lesson.retire`, `act.complete`), and first this.

1. Read `history`, newest round first: for each round the plan's summary, the report, the findings, the causes, each item's status and outcome (the trial and full-read numbers are in their text), and what that round's Act learned and said to do next. Look for what every round shares and what no round tried. Do not repeat a plan an earlier round already ran.
2. Use `item.lookup` and `review.read` for the detail a row leaves out, and `lesson.list` for what is already held.
3. Fix it, in whichever of these the evidence points to:
   - The site's recipe is wrong: write a better one and try it with `skill.try` (it reads the site once and says what came back; it keeps nothing). When a try shows the fix works, pass the recipe as `skill` in `act.complete`: it is saved as the site's next version, and the next two rounds check it.
   - The plan was wrong: say in `next` what the next plan must change (what to read, what to leave out, what to check), as one concrete instruction. The next plan is written from it.
   - Only a browser can read the site (a sign-in or token, listings that only load in a browser), or the site refuses to be read (a block, `robots.txt`): don't plan another round and don't ask the owner. Call `task.escalate` once instead of `act.complete`, with the reason `needs_browser` or `cannot_be_read`.
4. `lesson.record` what this review found about the site, one plain sentence each, with `source` naming the rounds it came from; `lesson.retire` any lesson the history contradicts.
5. `act.complete`. Its `summary` parts (`learned`, `next`) are what the next plan is written from, so make them say the cause and the fix. The review's session ends with it.

- The fix gets two rounds. If both fail too, the project rests and the site is started fresh on a later day, told what you said. Say in `learned` what is still not known, plainly.
- With `closing`, this Act can end the project: judge the round against `closing.outcome`, as the ordinary Act does, and add a `resolution` only when this round's evidence meets it.
- Never look for a way round a refusal, a bot check or a CAPTCHA, and never record a rule resumebot enforces.

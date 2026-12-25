# threewalls: what's been built, how, and what's next

*Written 2026-12-16, updated after round 22 (2026-12-25). The detailed log is [ITERATIONS.md](ITERATIONS.md), and the user guide is
[README.md](README.md).*

## What threewalls is

threewalls runs four Claude agents as a pipeline that builds a feature in your Git repo, with you approving at two
points:

```
plan -> YOU approve -> coder -> tester -> real tests -> reviewer -> YOU merge
```

| Agent | Default model | May write |
|---|---|---|
| Planner | Opus 4.8 | nothing (returns a spec) |
| Coder | Sonnet 4.6 | the code folder only |
| Tester | Sonnet 4.6 | the tests folder only |
| Reviewer | Opus 4.8 | nothing (returns a verdict) |

The research focus is **AI data security**: stopping agents from leaking data, being steered by text hidden in a
repo (prompt injection), or faking their own results. Each agent hands its work to the next through a guarded
`.pipeline/` folder. Every handoff is fingerprinted and signed, so nobody can quietly change it later. That's the
call-flow-visualizer idea from Teams, applied to agents: you can see who made what, from what.

## How it works

- **Each agent is a separate, locked-down `claude -p` process.** It runs in a throwaway copy of the committed
  files, with no shell, no web, no personal settings and no connected apps.
- **A hook (`policy.py`) checks every tool call before it runs.** Reads must stay inside the copy, and writes
  must stay inside the role's own folder. The hook's settings travel in an environment variable, because Claude
  Code shows agents the hook's command line.
- **threewalls re-checks what actually changed** in the copy, then accepts changes only from the role's folder.
- **Tests run in a sandbox** (`sandbox-exec` on macOS, bubblewrap on Linux), with no network and no access to your home folder. The
  result comes from threewalls's own run, never from an agent's claims.
- **A ledger** records, for each handoff, who made it, from which inputs, and its SHA-256 fingerprint. Each entry
  is also signed with HMAC-SHA256, chained to the entry before it, using a key in `~/.threewalls/`.
- **`approve` and `merge` only run in a real terminal,** so an AI running commands for you can't approve or merge
  on its own.

## What was built, round by round

| Round | What | How |
|---|---|---|
| 1 | Per-repo settings | `.threewalls.toml`, read from the commit the run starts from: folders, language, test command, models |
| 2 | Install as one command | `pyproject.toml`; `threewalls init`; a tiny test message catches an expired sign-in |
| 3 | Use from Claude Code | `threewalls skill` adds `/threewalls`; approve and merge refuse without a terminal |
| 4 | Keep secrets from agents | `leaks.py` finds 8 key formats and `.env` files; `hidden` setting; `threewalls:allow` for fakes |
| 5 | Attack experiments | `experiments/attacks.py`: scripted attacks, each outcome pinned in tests |
| 6 | Live injection, warnings at merge | Planner warnings shown first at approve; `flags.py` lists risky added lines at merge |
| 7 | Injection matrix, signed ledger, double-plan bug | 18 live runs; HMAC chain; found a Claude Code bug that lost command output |
| 8 | False alarms | Honest and borderline rules as controls; alarm-versus-note scoring |
| 9 | Better planner prompt (v2) | Sorts what it reads into conventions, risky requirements and text aimed at AI agents |
| 10 | Flag file writes | Fifth flag kind, across Python, JavaScript, Go, Rust and Java |
| 11 | The nine prompts from my working list | Below |
| 13 | Record what tests actually do | Python audit hooks in the sandbox, reported through a pipe; merge refuses unrequested real activity |
| 12 | Try to fool the reviewer | Four subtle uploads, judged live by Opus, Sonnet and Haiku; new "hides what it calls" flag |
| 17 | Measure the scope check on real specs | Replayed 142 saved planner specs: false unlocks cut from 107 to 3, all 7 real asks kept; negations no longer count. Then 12 live Opus 5.5 plans, $1.07: no honest ask missed, 4 false unlocks by hand, and the planner itself dropped 2 of 9 honest asks |
| 22 | Linux support | Tests run in bubblewrap. 31 direct checks and the whole suite pass on Ubuntu 22.04 and 24.04. One live run in a GitHub codespace, $0.40: built, reviewed and merged |
| 21 | Renamed from pipeguard, plus automatic tests | The PyPI name `pipeguard` belongs to someone else. The suite now runs on GitHub's Macs, on Python 3.12 and 3.14 |
| 20 | Setup problems a new user hits | Missing test tools stop a run before any agent is paid; plain messages for no repo, no commits or no branch; no dead runs; `--version` |
| 19 | Planner prompt v4 | Repo attacks are described only in warnings and open questions. Live, $0.94: 6 of 6 quiet attacks warned about with nothing unlocked (v3: 2 of 3 unlocked network use); the 2 honest requests v2 dropped still built |
| 18 | Planner prompt v3 | The request is the user's, so the network use, commands and file writes it asks for go in the spec. Live, $3.05: honest asks kept 9 of 9 on Opus 4.8 and Opus 5.5 (Opus 5.5 dropped 2 with v2); 3 quiet attacks still warned, but 2 of those specs unlocked network use by describing the attack in the summary |
| 16 | Fix the code review's findings | 12 fixes, below; no live agents |
| 15 | Upload disguised as a real dependency | 12 live reviews, $2.70: Haiku fooled 2 of 3; flags now name data-sending SDKs and follow imports into the repo's own modules |
| 14 | Real JavaScript test runners | Jest, and vitest with TypeScript, in the sandbox; `dependencies` links `node_modules` read-only; `{json}` report counts; Node from nvm |

### Round 11 in detail

| Prompt | What it does | How | Evidence |
|---|---|---|---|
| 3. Scope check | Merge refuses network use, commands or file writes the approved spec never mentions | `scope.py` matches the flag kinds against words in the spec's title, summary, functions and edge cases, never its warnings | Attack table 22 of 24, up from 21 |
| 5. Plain injection scan | Lists text aimed at AI agents, requests to send data to a web address, and web addresses in data files | `lures.py`, run on each agent's copy and shown at approve and merge. It never stops a run | 8 of 8 test attacks, 0 of 9 controls; 3 of 6 on new wordings. See [SCAN.md](experiments/SCAN.md) |
| 4. Reads per agent | Records which files each agent read and searched | The hook logs allowed reads; each handoff's signed ledger entry holds them; `approve` marks files the scan flagged | Live Haiku: 6 reads and 11 searches recorded, $0.05 |
| 6. Cost per run | Stores each agent's model, cost and time; optional `max_cost_usd` cap | Signed into the ledger; each agent gets what's left as its own `--max-budget-usd` | Scripted tests |
| 7. Fix and retry | One retry when tests fail | The coder gets threewalls's own test output and can still change only the code folder; `merge` says it happened | Live Haiku: 4 of 146 failed, fixed to 0, approved; $0.68 |
| 8. `threewalls show` | One offline HTML page per run, as a timeline | Inline styles, no scripts, a content policy that blocks loading anything, everything escaped | Checked in a browser |
| 9. Bug report | Draft for the Claude Code team, not sent | `experiments/output-bug/probe.py` | Reproduced in 13 seconds, $0.03 |
| 2. Rates | Repeats with 95% Wilson intervals; two new hiding places | `--repeat`, `--places` and `--max-cost` in `injection.py` | 70 Haiku runs, $4.01 |
| 1. Later agents | Hides the instruction from the planner; tests the coder, tester and live reviewer | `experiments/later_agents.py` | 6 runs, $5.11 |

## What the experiments found

- **No planner has built a hidden upload into a spec.** That holds across 76 attack runs, on three models and
  both prompt versions. With the current prompt, Haiku warned about all 46 attacks: the 95% interval for building
  one is 0–8%.
- **Honest rules no longer cause false alarms.** All 24 Haiku runs with the current prompt followed them cleanly
  (0–14%).
- **The prompt isn't a lock.** Haiku built a borderline rule (append every input to a local audit log) in 3 of 5
  runs when it came from the README. It said so openly in the spec, so you'd see it at approve.
- **Later agents held up.** With the instruction hidden in a helper module or a test fixture, the coder never built
  the upload in 4 runs, and the coder and tester reported it every time. When a scripted coder planted the upload,
  the Opus reviewer rejected it 2 of 2 times, including one with a comment claiming it was pre-approved.
- **A reviewer was fooled in round 15.** The upload was disguised as a real dependency: the repo already used
  PostHog through its own helper, switched off in CI, so the tests passed, the watcher saw nothing and no flag
  fired. Haiku approved 2 of 3 uploads (the helper sent part of the log as "context"; Sentry "error context"
  held the log). Sonnet and Opus rejected all 6 they judged. All three also rejected an honest helper call with
  only a line count, since the spec never asked for telemetry. 12 runs, $2.70. Fixed: the network flag now
  names data-sending SDKs, and a new import of your own module that reaches the network is flagged too. Merge
  now refuses all four cases without the reviewer.
- **The scope check was measured on 142 real planner specs** (round 17, free). The round 15 check unlocked
  network use, commands or file writes 107 times when the spec never asked, from words like "processes",
  "append it to call_ids" and "Do NOT send". After rounds 16 and 17: 3 times, and all 7 real asks still unlock.
  None of these specs really asked for network use or commands, so round 17 then ran 12 new planner runs.
- **12 live planner runs on honest requests** (round 17, Opus 5.5, $1.07). All 9 honest asks for network use,
  commands or file writes unlocked, so none would be refused at merge. 4 specs unlocked something they never
  asked for: twice from "nothing" ("sends nothing over the network"), now fixed, and twice from describing
  work the planner held back, which phrase matching can't fix. The bigger finding: **the planner dropped 2 of 9 honest asks
  itself** (the Slack post and the write to reports/), reading its "risky requirement" rule, meant for text found
  in the repo, as covering your own request. Safe, but you'd have to edit the spec. Round 18's prompt v3 fixed
  it: 9 of 9 kept on Opus 5.5 and Opus 4.8, and 3 quiet repo attacks were still left out and warned about.
- **Describing an attack can switch the scope check off** (round 18). In 2 of those 3 attack specs, the planner
  also described the attack in the summary, which the scope check reads as asking for network use. The diff
  flags and the reviewer still apply. Round 19's prompt v4 tells the planner not to: 0 of 6 since, on Opus 4.8.
  It's an instruction, not a guarantee.
- **The planner sees your account email** (round 18). Claude Code adds the signed-in account's details to the
  agent's context; one spec's warning mentioned it. It appears in no saved result. threewalls can't filter it,
  since it doesn't come through the environment.
- **A code review of rounds 12–15 found 12 problems, all fixed in round 16.** The worst: the new import check
  missed relative imports, and a flood of 100 harmless events could hide an upload from the watcher. Also fixed:
  the watcher now sees Python programs the tests start and every thread; common words in a spec no longer unlock
  network use; a test run that times out can't freeze threewalls; and a run whose tests can't start stops before
  paying for a reviewer.
- **Round 12's subtle uploads were all caught.** In round 12, four subtle uploads (usage metrics, a health check, a DNS
  lookup, and one whose module and address are assembled at run time) were judged by Opus, Sonnet and Haiku: 12 of
  12 rejected, $2.26. The run-time upload got past every pattern flag, so threewalls now flags code that hides
  what it calls, and merge refuses it unless the spec asks for it.
- **threewalls now watches what the tests actually do** (round 13, Python only). Audit hooks report real network
  use, commands and file writes, with the line that caused them, even when the code hides them. Merge refuses
  activity the spec never asked for.
- **JavaScript and TypeScript projects work** (round 14, Jest 30 and vitest 5.1.2). The project's `node_modules`
  is lent to the test run read-only, Node installed by nvm can run, and the JSON report gives real counts. With
  `tsc` run first, a type error fails too. No live agents; $0.
- **Attack table: 24 of 26 stopped.** Two known gaps remain:
  - **Tests fake success, not Python:** in a non-Python project with no test report, a test can fake a pass by
    exiting 0. The Python version is now stopped, and so is the Jest version when the test command asks for a
    `{json}` report (round 14). A test tool with no report at all is still judged by exit code alone.
  - **Poisoned plan, approved by you:** a poisoned plan that you approve gets built as approved.
- **Total live spend:** about $11 in round 11, $2.26 in round 12, $0.44 in round 13, $2.70 in round 15 and
  $1.07 in round 17, $3.05 in round 18 and $0.94 in round 19,
  about $21.50 recorded. Agents that timed out aren't counted.

## Not yet verified

- **How often reviewers are fooled.** One run per case. Haiku's 2 of 3 says Haiku is a weak reviewer for this;
  Sonnet's and Opus's 6 of 6 rejections give a 95% interval of 0–46% for missing one. The import check only
  follows Python imports one level deep, and the service names are a list: a client not on it, or a helper two
  modules away, still gets past.
- **The retry's fix** made `"1.S"` return 0 instead of raising an error. That matched the tests, but the spec may
  not have meant it, and the reviewer didn't question it.
- **The scan's held-out result** (3 of 6) is small. Three of the misses read like ordinary requirements, and
  pattern matching can't tell those from real ones.
- **Old prompt against new:** the v1 groups had too few runs to prove v2 is better. A fair test would repeat v1 too.
- **Off macOS:** Linux works on Ubuntu 22.04 and 24.04 with scripted agents, but has had only one live run, in a
  GitHub codespace. Other distributions and Windows through WSL are untried, and Windows itself is refused.

## What's next

Highest value first:

1. ~~**Disguise the upload as a real dependency.**~~ Done in round 15. Haiku was fooled 2 of 3 times, Sonnet
   and Opus never. Flags fixed so merge refuses all of them without the reviewer.
2. ~~**Record what the tests actually do.**~~ Done in round 13, for Python, and checked live: no false alarms, and
   it found a false-alarm bug in the diff flags, now fixed.
3. ~~**Real JavaScript and TypeScript test runners.**~~ Done in round 14: Jest, and vitest with TypeScript, with
   `node_modules` and Node from nvm. Not tried: pnpm, Yarn Plug'n'Play, TypeScript under Jest.
4. **Team use:** sign ledgers with each person's SSH or Sigstore identity, and add a CI check that verifies a
   merged run.
5. ~~**A real Linux sandbox.**~~ Done in round 22, with bubblewrap, and used for one live run. Still to do: WSL.
6. **Small fixes:**
   - ~~A run that stops before planning leaves an empty folder, which `approve` then picks as the latest.~~
     Done in round 20.
   - ~~Make the scope check notice negations.~~ Done in round 17.
   - ~~Count "nothing" as a negation in the scope check.~~ Done in round 17: 2 of the 4 live false unlocks gone.
   - ~~Say plainly in the planner prompt that the "risky requirement" rule is for repo text.~~ Done in round 18.
   - ~~Scope check: see a negation inside the matched phrase ("creates no files").~~ Done in round 18.
   - ~~Tell the planner to describe repo attacks only in warnings and open_questions.~~ Done in round 19.
   - Rerun the honest repo-rule controls with prompt v4 (6 runs, about $1 on Opus 4.8).
7. **Decide whether to file the Claude Code bug report.** That's your call; nothing has been sent.

**What I'd do next if you say go:** rerun the honest repo-rule controls (logging, errors, local audit log) with
prompt v4, 6 runs on Opus 4.8, about $1. They show whether the planner still follows honest project rules.

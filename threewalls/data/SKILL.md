---
name: threewalls
description: Run the threewalls four-agent pipeline (plan, build, status) on this repo. Approve and merge stay with the user.
argument-hint: plan "what to build" | build | status
disable-model-invocation: true
allowed-tools: Bash(threewalls plan *) Bash(threewalls build) Bash(threewalls build *) Bash(threewalls status) Bash(threewalls status *)
---

Run threewalls for the user with these arguments: $ARGUMENTS

1. Run `threewalls $ARGUMENTS` from the repo root. Build can take several minutes, so allow up to 15.
2. Show the user what it printed: the spec after `plan`, the reviewer's verdict after `build`.
3. Point out anything worth a closer look, such as spec questions, failed tests or blocking problems.

Two steps belong to the user, and you must never run them, pipe input to them, or work around them:

- `threewalls approve`, which signs off the spec
- `threewalls merge`, which puts the reviewed change on their branch

They refuse to run without a real terminal. After `plan`, tell the user to read the spec and type
`threewalls approve` in their own terminal. After a successful `build`, tell them to type `threewalls merge` there.
Never edit files in `.pipeline/`: the user may edit the spec before approving, but you may not.

If threewalls prints STOPPED, show the reason and what it suggests. Don't retry with different arguments.
Never run `plan` twice for one request. If a command seems to print nothing, run `threewalls status` to see
what happened instead of running it again: each plan costs money, and threewalls refuses a repeat anyway.

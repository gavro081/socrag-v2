# Work log

Short reports on what each of us did, so whoever picks the project up next (a person or
their coding agent) knows where things stand without asking.

## Reading

Before you start, read the newest 3–5 entries (`ls docs/worklog | sort | tail`), and every entry
since you last worked on the project.

## Writing

Add one file when you finish a working session that changed something: code, AWS, documents,
or a decision.

- **Name:** `YYYY-MM-DD-<name>-<topic>.md`, for example `2026-12-04-filip-real-answers.md`.
  One file per session, so two people never edit the same file and there are no merge conflicts.
- **Length:** as short as it can be without losing anything the next person needs. Most
  entries fit in 20–60 lines. Never drop a key fact to save lines. If an entry passes about 80
  lines, split it into one entry per topic. Link to files, commits and PRs instead of repeating them.
- **Never change someone else's entry.** If it's out of date, say so in your own.
- No secrets, keys or email addresses (the same rule as the code).

Copy this:

```markdown
# <topic>

**Who / when:** <name>, <date> · **Branch:** <branch> (and sandbox, if any)

## Done
- <what changed, and where: file, stack, AWS resource>

## State now
- <what is deployed where, what works, what doesn't>

## Next / open
- <what the next person should pick up, and anything waiting on someone>

## Watch out
- <surprises, traps, things that cost you time>
```

Leave out a section that would be empty.

## Handoffs

Work that has to be continued later (blocked, waiting on someone, stopped halfway) gets a
handoff in `docs/worklog/handoffs/<topic>.md`, with the exact next steps. Handoffs are temporary:
whoever finishes the steps deletes the handoff and notes it in their entry.

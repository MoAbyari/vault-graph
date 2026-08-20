# DEVELOPMENT.md

How work is planned, verified, and closed in this repository. This applies to
feature development, bug fixes, and issue work alike. It is maintained from
lessons learned — see the last section for the rule that keeps it honest.

---

## The hierarchy

```
Milestone ─▶ Phase ─▶ Task
                │
                └─▶ Gap ─▶ Sub-gap     (created only by phase verification)
```

- A **milestone** is a shippable state of the project, made of phases.
- A **phase** is a coherent unit of work with one human verification pass (UAT).
- A **task** is one implementable change inside a phase.
- A **gap** is a defect or shortfall found while verifying a phase. Gaps may
  have sub-gaps. Gaps are *discovered*, never planned.

Plans live in `docs/dev/M<n>-<slug>/` — one `MILESTONE.md` plus one file per
phase (`P<n>-<slug>.md`). Gaps are recorded in the **Gaps** section of the
phase file that discovered them.

IDs are hierarchical and stable: `M1`, `M1.P2`, `M1.P2.T1`, `M1.P2.G1`,
`M1.P2.G1.1`. Never renumber; retired items keep their ID with status
`dropped`.

## The four required sections

Every container — milestone, phase, task, and gap — carries exactly these
four sections. If you cannot write all four, the item is not ready to exist.

| Section | Meaning |
|---------|---------|
| **Background** | The pre-existing context: what already exists, what happened before, why this item came to be. |
| **Goal** | The objective — what this item achieves, stated as an outcome. |
| **Context** | The scope for *this* container: what is in, what is out, what it touches, what constrains it. |
| **Definition of Done** | What finished means — concrete, checkable statements. For a task this is behaviour; for a phase it includes the UAT passing; for a milestone it includes all phase DoDs and zero open gaps. |

Each container also carries a one-line `Status:` — `planned | in-progress |
uat | done | dropped`.

## Verification: UAT at the phase level, nowhere else

- **There is no per-task UAT and no per-change test script.** Adding them
  dilutes verification into ceremony. A task's DoD states the behaviour; the
  machine gate for every change is the existing verification ladder in
  `CLAUDE.md` (ruff → pytest → parity → fixture checks → HTTP), which already
  exists and does not grow per change.
- **Each phase has exactly one UAT**: a human pass that exercises the DoDs of
  all its tasks *together, as the phase's higher goal* — not task by task.
  A phase UAT that would only restate one task's DoD is a sign the phase is
  cut wrong.
- New automated tests are written only when a task's DoD describes behaviour
  the existing suite cannot express — they join the permanent suite; they are
  never one-off scripts.

## Gaps

- Gaps are created **only during phase verification** (UAT or the ladder).
  Anything known before verification is a task, not a gap.
- Every gap links explicitly to what it blocks: its phase, and the task or
  parent goal it falls short of. A gap nobody can trace to a goal is noise —
  close it or re-anchor it.
- A gap carries the same four sections as everything else. Sub-gaps are
  allowed when closing a gap uncovers a smaller one.
- A phase is not `done` while it has open gaps. A milestone is not `done`
  while any phase has open gaps.

### The ref-update rule (crucial)

When any item changes — status, scope, DoD, or closure — **update every
document that references it before starting work on a new goal**, in this
order: sub-gap → gap → task → phase → milestone. That means: the phase file's
task table and Gaps section, `MILESTONE.md`'s phase table, and any pointers in
`CONTEXT.md` / `README.md` that the change invalidates. Stale references are
how plans rot; the rule is cheap when applied immediately and unpayable later.

## Templates

### Milestone (`MILESTONE.md`)

```markdown
# M<n> — <name>
Status: planned

## Background
## Goal
## Context
## Definition of Done

## Phases
| ID | Phase | Status |
|----|-------|--------|
```

### Phase (`P<n>-<slug>.md`)

```markdown
# M<n>.P<n> — <name>
Status: planned
Milestone: [M<n>](MILESTONE.md)

## Background
## Goal
## Context
## Definition of Done

## Tasks
### M<n>.P<n>.T1 — <name>
Status: planned
(Background / Goal / Context / Definition of Done)

## Phase UAT
One numbered walkthrough exercising every task DoD as a whole.
Result recorded here with date.

## Gaps
### M<n>.P<n>.G1 — <name>   (created <date>, blocks <task-or-goal ref>)
Status: open
(Background / Goal / Context / Definition of Done)
```

## Lessons learned

The rule: **after every phase UAT and every closed gap, ask what the process
missed.** If the answer changes how we should work, edit the rules above in
the same commit and record the lesson here with a date. This file is only
authoritative because it is maintained; an unmaintained methodology document
is worse than none.

| Date | Lesson | Rule it changed |
|------|--------|-----------------|
| 2026-08-07 | The 3D view shipped with guessed camera framing and was wrong on first real render. Anything user-visible must be *seen* by a human before its phase closes. | Phase UAT is mandatory and human. |
| 2026-08-07 | The repo arrived as a flat dump missing `adapters/__init__.py` — it had never been run from a clean checkout. | Every task DoD implicitly includes "runs from a clean checkout via the documented commands". |
| 2026-08-07 | pathspec's `gitwildmatch` deprecation surfaced as 32 pytest warnings, nearly ignored. | New warnings in the test run are signal, not noise — investigate before closing the task that introduced them. |
| 2026-08-07 | Per-change mini-UATs and one-off test scripts were explicitly rejected as plan corruption. | Verification lives at the phase level only; the ladder is the only machine gate. |

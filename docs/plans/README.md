# Implementation plans

Keep MegaLogin implementation plans in this folder. [ROADMAP.md](../ROADMAP.md) tracks phase order, milestones, and phase status. Each implementation plan tracks the work and evidence for a specific deliverable within a phase.

## Using this folder

1. Copy the template below into `YYYY-MM-DD-<deliverable>.md`, using the plan creation date and a clear name such as `YYYY-MM-DD-app-scaffold.md`. Link the file from its phase in the roadmap when the plan exists.
2. Reference the roadmap phase, relevant feature IDs in [FEATURES.md](../FEATURES.md), and applicable requirements in [PILLAR.md](../PILLAR.md), [TECH.md](../TECH.md), and [VALIDATION.md](../VALIDATION.md). Put any unresolved decision that could stop the work under **Dependencies and blockers**.
3. Break the work into checkable tasks. Give each task a concrete deliverable, the files or paths involved, and a check that proves it works. For example, a scaffold task can finish when a fresh checkout starts the application and passes a smoke check.
4. Update the plan as work progresses. Mark a task complete only alongside the result of its verification. If a check fails or cannot run, record the outcome and leave the affected task open.
5. Mark the plan **Done** when its acceptance criteria are verified. Update the linked roadmap phase and add a dated progress entry when a milestone is completed or a blocker changes. A phase can contain several plans.

Use **Not started**, **In progress**, **Blocked**, **Done**, or **Deferred** for plan status. Keep completed plans here so the record of what shipped and how it was checked stays easy to find.

## Plan template

Copy the contents of this block and replace the bracketed instructions with project details.

````markdown
# [Deliverable] Implementation Plan

- **Roadmap phase** [Phase name and link to `../ROADMAP.md#phase-timeline`]
- **Status** Not started
- **Created** [YYYY-MM-DD]
- **Last updated** [YYYY-MM-DD]
- **Completed** [YYYY-MM-DD when verified]

**Goal** [Describe the result this plan delivers in one sentence.]

**Architecture** [Describe where the change belongs and how it connects to existing behavior.]

**Tech stack** [List only the tools or dependencies relevant to this plan.]

**Spec and evidence** [Link the relevant feature IDs, technical decisions, and validation gates.]

## Scope and constraints

- [Behavior or deliverable covered by this plan.]
- [Scope boundary or project constraint that applies to the work.]
- [Relevant security, cost, or provider requirement.]

## Dependencies and blockers

- [Link the existing work, prerequisite check, or decision. Record how to tell when it is resolved.]

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `[path]` | [Create or modify] | [What this file owns.] |

## Review focus

- [Name a likely edge case or failure and the expected behavior. Include its check in the task that owns it.]

## Tasks

### Task 1 · [Independently checkable deliverable]

**Files** [Exact paths to change and verify.]

**Interfaces** [Name the inputs, outputs, or entry points this task relies on or provides, if applicable.]

- [ ] [Define the check or test and what it must prove. For behavior changes, confirm it fails before the change where practical.]
- [ ] [Make the specific implementation, setup, or documentation change.]
- [ ] [Run the exact verification command or check. Record the expected result here and the actual result below.]

**Evidence** [Date, command or check, actual result, and a link to the relevant code or evidence.]

## Acceptance criteria

- [ ] [The deliverable works through its intended entry point.]
- [ ] [The required checks passed and their results are recorded.]
- [ ] [Relevant validation gates are met, or any remaining gate is explicitly assigned to a later phase and stays enforced.]

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| [YYYY-MM-DD] | [What changed] | [What was verified or remains open] | [Next action] |
````

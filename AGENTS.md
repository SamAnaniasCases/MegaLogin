# MegaLogin

MegaLogin is a private project for protecting the owner's MEGA account activity. The approved scope covers one private website owner with one or more personally owned eligible MEGA accounts (per-account live eligibility still subject to MEGA's terms) and targets zero required subscriptions.

## Read before working

- Read [PILLAR.md](docs/PILLAR.md) and [ROADMAP.md](docs/ROADMAP.md) before starting project work. Get the owner's explicit approval before implementing a change that conflicts with the foundation.
- Read [FEATURES.md](docs/FEATURES.md) before changing owner-facing behavior or account scope. Friend invitations (P-02) remain a proposal until approved.
- Read [TECH.md](docs/TECH.md) before choosing a stack, changing architecture, or planning deployment. Read [VALIDATION.md](docs/VALIDATION.md) before making claims about MEGA behavior, cloud reliability, or cost.
- Put implementation plans in `docs/plans/` using the [plan template](docs/plans/README.md). Link each plan from its roadmap phase. Record task verification in the plan, validation evidence in `docs/VALIDATION.md`, and phase changes in `docs/ROADMAP.md`.

## Project boundaries

- Use simulated MEGA and synthetic data for development and automated tests. Keep live MEGA access disabled throughout Phase 5. On 7 December 2026 the owner explicitly waived the V-03 MEGA Support confirmation gate for personal single-owner use (accepting Terms/ban and unconfirmed-inactivity-credit risk; recorded in `docs/VALIDATION.md` and `docs/PILLAR.md`); Phase 6 live integration may proceed under that waiver while still stating clearly that inactivity credit is unverified and updating immediately if MEGA replies.
- Limit MEGA access to authenticating the intended account and closing the session MegaLogin opened. Leave stored files, account settings, and other sessions alone.
- Keep credentials, session identifiers, and private keys out of source control, logs, test data, and client-side storage. Use placeholders in shared configuration examples.
- Confirm the owner's accepted billing exposure before provisioning a billing-enabled cloud dry run or production service. Free-tier estimates and budget alerts do not guarantee a zero bill.
- Mark tasks and phases done only when their acceptance checks have recorded evidence. Report the checks run and any remaining gaps.

## Skill selection

- Follow the user's explicit skill choice. Otherwise, prefer Superpowers for planning, implementation, debugging, and verification when workflows overlap. Use one primary workflow per task.
- Keep skill usage lean: invoke skills only when they add clear value, skip heavy ceremony on straightforward tasks, and treat skills as guardrails rather than rigid templates that stifle creativity.
- Check `.agents/skills/` for a project skill that fits the task. For module boundaries or terminology, read [codebase-design](.agents/skills/codebase-design/SKILL.md) or [domain-modeling](.agents/skills/domain-modeling/SKILL.md). For a throwaway experiment, use [prototype](.agents/skills/prototype/SKILL.md). For issue tracking or documentation, use the matching project skill when applicable.
- Use `impeccable` for conventional frontend design when available. Use [openui](.agents/skills/openui/SKILL.md) only for OpenUI integration or model-generated interfaces.
- Use [ask-matt](.agents/skills/ask-matt/SKILL.md) when the user asks for help choosing a Matt Pocock workflow. If an ignored project skill is missing from a checkout, consult [skills-lock.json](skills-lock.json) for its recorded source and use available skills to continue.

# MegaLogin Project Foundation

## Project overview

MegaLogin is a personal website intended to reduce the risk that inactivity on the owner's free MEGA account leads to the loss of irreplaceable photos and memories.

## Background and motivation

The owner keeps photos of loved ones in a free MEGA account. Remembering to sign in periodically creates a recurring obligation, and missing it could put those memories at risk. The project aims to lighten that burden and give the owner a clear basis for knowing when to act.

## Problem statement

MEGA advises free users to sign in at least once every three months. The owner may forget, miss an inactivity notice, or assume the account is active without a recent confirmed sign-in. The project needs to address missed activity without exposing the account or handling the files it is meant to help preserve. [MEGA Help Centre on data deletion](https://help.mega.io/files-folders/data-deletion/data-deleted-by-mega)

## Core vision

Once a month, MegaLogin would sign in to the owner's MEGA account, verify successful authentication, and immediately sign out of the session it opened. This is the preferred approach if MEGA permits the unattended method and recognizes the sign-in as activity for its inactivity policy.

## Project objectives

- Reduce reliance on the owner remembering to sign in.
- Reduce the likelihood of an inactivity-related loss by maintaining qualifying account activity.
- Give the owner a clear account of the last confirmed sign-in and timely notice when a sign-in is missed or needs their attention.

## Fundamental principles

- **Preservation.** Protect the owner's irreplaceable memories.
- **Security and privacy.** Protect credentials and personal information. Respect existing account security controls.
- **Reliability.** Carry out the monthly check consistently and surface interruptions promptly.
- **Simplicity.** Keep the project focused on the account inactivity problem.
- **Affordability.** Keep the personal project usable without a required subscription. Account for the equipment, electricity, connectivity, and time needed to run it.
- **Transparency.** Verify sign-in and sign-out before reporting a completed cycle. Show failures and unknown outcomes clearly.
- **Compliance.** Respect MEGA's current terms and policies. Confirm that the proposed access is permitted before relying on it.
- **Accuracy.** Distinguish verified authentication from evidence that MEGA counted it as activity. Make no guarantees about file retention.
- **Minimal intervention.** Leave stored files and account settings untouched during each cycle.

## Project scope

The project covers one or more eligible MEGA accounts owned by the single website owner (expanded from the original single-account baseline by explicit owner approval on 6 December 2026 to support broader simulated testing and personal multi-account management), their monthly account-activity checks, and enough status information for the owner to respond when a check is missed or unverified. For live MEGA operation, each linked account still requires independent policy eligibility under MEGA's terms, which restrict multiple free accounts per person.

An invite to a trusted friend is a possible extension to private use. Their MEGA account must remain under their control, with explicit, revocable consent and a method MEGA permits. The extension remains proposed until its scope and access method are approved.

## Non-goals

- Replacing MEGA or operating a cloud storage service.
- Browsing, uploading, downloading, moving, modifying, sharing, or deleting the owner's files.
- Providing backup, sync, file recovery, or protection against causes of data loss unrelated to inactivity.
- Public registration, accepting another person's MEGA password, or weakening account security to complete a sign-in.

## Success criteria

- MEGA's policy or guidance confirms that the exact access method is permitted and counts as activity when followed by immediate sign-out.
- During normal operation, each monthly cycle produces a confirmed sign-in and immediate sign-out for the intended account without handling stored files or changing account settings.
- The owner can see when the last sign-in was confirmed and learns about missed, failed, or unverified cycles in time to sign in personally before the inactivity window is reached.
- The owner no longer needs to remember routine sign-ins while the verified automation is working. A completed cycle carries no promise of continued file retention.

## Feasibility, known assumptions, and limitations

Policy reviewed on 5 December 2026. The Help Centre articles were read through a public mirror and the Terms of Service through an archived copy of MEGA's 2026 text.

### Verified facts

- **MEGA applies an inactivity policy to free accounts.** Its terms reserve the right to suspend or terminate access or remove data after more than three months of inactivity and notice to act. The Help Centre separately describes its usual inactivity deletion process as taking at least ten months from the last activity, with repeated warning emails. Under that process, MEGA says it removes the data and leaves the account accessible. Use the three-month guidance for prevention. [MEGA Terms of Service](https://mega.io/terms) · [Archived terms, section 38.4](https://archive.li/2026.05.31-024628/https%3A/mega.io/es/terms) · [MEGA Help Centre on account expiry](https://help.mega.io/accounts/create-account/account-expiry)
- **Ordinary sign-in is enough under MEGA's published guidance.** MEGA advises signing in through its website or apps at least once every three months. It says a sign-in stops the inactivity process before deletion. It calls for no file activity as part of that sign-in. [MEGA Help Centre on account expiry](https://help.mega.io/accounts/create-account/account-expiry) · [MEGA Help Centre on data deletion](https://help.mega.io/files-folders/data-deletion/data-deleted-by-mega)
- **Permission depends on the access method.** MEGA documents some scriptable account access, and its terms restrict robots, similar software, and activity that may hinder the service. The documentation reviewed gives no explicit permission for MegaLogin's proposed unattended sign-in to maintain free-account activity. [MEGA's scriptable access documentation](https://github.com/meganz/MEGAcmd) · [Archived terms, sections 20.8.7 and 20.8.10](https://archive.li/2026.05.31-024628/https%3A/mega.io/es/terms)

### Assessment and open questions

- **Monthly is a reasonable target.** One qualifying sign-in per month leaves room to notice and respond to a missed cycle before the three-month window. This is the project's chosen cadence.
- **Risk reduction is plausible and conditional.** Confirm with MEGA whether the exact unattended method is permitted, whether signing out immediately still counts, and how qualifying activity can be confirmed. A successful authentication on its own establishes account access. It gives no independent evidence that MEGA recorded activity for this policy. Sign-in challenges, missed cycles, and policy changes can still interrupt coverage.

### Alternatives aligned with preservation

- Use a recurring reminder to sign in manually through MEGA while the unattended approach is unverified. This keeps credentials with the owner and still requires their attention.
- Use MEGA's documented desktop or mobile app activity if it fits the owner's normal habits. MEGA also says an active Pro plan is exempt from its inactivity policy. [MEGA Help Centre on account expiry](https://help.mega.io/accounts/create-account/account-expiry)
- Keep a separate copy of irreplaceable photos outside MegaLogin so their preservation does not depend solely on MEGA access.

## Project governance

This document is the source of truth for MegaLogin's purpose, scope, and principles. Future documentation and development decisions must align with it. Discuss any proposal that conflicts with this foundation and obtain the project owner's explicit approval before implementing it.

**Recorded owner governance decisions:**
- **6 December 2026:** Approved expanding Phase 5 personal scope to multiple personally owned MEGA accounts for broader simulated testing and independent management (per-account live eligibility still applies).
- **7 December 2026:** Explicitly waived the pre-implementation MEGA Support confirmation gate ([V-03](VALIDATION.md#v-03--mega-permission-and-inactivity-credit)) for the owner's own personal account after receiving no reply, accepting account-ban and unconfirmed-inactivity-credit risk. Accuracy still applies: MegaLogin must never claim MEGA confirmed permission or inactivity credit unless a written response is later recorded.

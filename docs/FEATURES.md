# MegaLogin functional scope

[PILLAR.md](PILLAR.md) governs this document. MegaLogin is a private website designed to run without a required subscription. The approved scope covers one private website owner and one or more personally owned eligible MEGA accounts (expanded from a single account by explicit owner approval on 6 December 2026; live use of each account remains subject to MEGA's eligibility rules, including its one-free-account-per-person restriction). Private invitations for friends (P-02) remain proposed until explicitly approved. Public registration is outside scope.

**Priority.** Core means required for the personal release. Supporting means included in the brief and secondary to safe, reliable monthly activity. Proposed means outside the approved baseline until explicitly approved. Priorities express product importance.

## MEGA policy and feasibility

| Status | What this means for MegaLogin |
| --- | --- |
| Verified guidance | Signing in through MEGA's website or apps is sufficient under MEGA's published inactivity guidance. MEGA advises signing in at least once every three months. Monthly is MegaLogin's target. [Account expiry](https://help.mega.io/accounts/create-account/account-expiry) · [Data deletion](https://help.mega.io/files-folders/data-deletion/data-deleted-by-mega) |
| Verified capabilities | MEGA documents scriptable account access and distinct sign-in and sign-out operations. Closing a client or retaining its session gives no evidence that the session ended. [MEGAcmd](https://github.com/meganz/MEGAcmd#usage) · [Sign-in reference](https://github.com/meganz/MEGAcmd/blob/master/contrib/docs/commands/login.md) · [Sign-out reference](https://github.com/meganz/MEGAcmd/blob/master/contrib/docs/commands/logout.md) |
| Policy constraint | MEGA restricts multiple free accounts per person. Ownership alone does not establish eligibility. MEGA also restricts certain automation, including robots and similar software. [MEGA Terms of Service](https://mega.io/terms) · [Archived 2026 terms, sections 20.5 and 20.8](https://archive.li/2026.05.31-024628/https%3A/mega.io/es/terms) · [MEGA-published installer terms](https://github.com/meganz/MEGAsync/blob/master/installer/terms.txt) |
| Unverified | The exact website-initiated access method, including any owner-initiated verification or test that uses it, must be permitted by MEGA. Before enabling scheduled runs, confirm that unattended sign-in followed by immediate sign-out counts as qualifying activity and establish how to verify session closure. Authentication success alone provides no proof that MEGA credited activity. [Foundation feasibility review](PILLAR.md#feasibility-known-assumptions-and-limitations) |

Treat policy eligibility, credential verification, automation state, and run outcomes as separate facts. While the access method is unresolved, explain the limitation and direct the owner to sign in manually through [MEGA](https://mega.nz/login). Preserve the owner's security controls and avoid handling stored files in every flow.

## F-01 · Private website account

- **Purpose and description.** Give the owner a private place to manage MegaLogin and see account activity. The website account and the MEGA account have independent credentials and sessions.
- **Owner interactions.** Set up the single owner account, sign in, sign out, and manage its sign-in details.
- **Expected behavior and business rules.** Only the owner can access settings, linked MEGA account details, or history. Website sign-out ends access to MegaLogin. Enabled MEGA schedules continue independently of the owner's website session. Public sign-up and additional website users are excluded.
- **Validation.** Confirm that the requester is the owner before setup or access to private information. Require proof of current owner access before changing sensitive sign-in details. Avoid displaying credentials in status or error messages.
- **Edge cases and failures.** Reject another setup attempt once the owner account exists. On invalid sign-in or expired website access, show a clear path back to sign-in. An owner-access recovery method remains a decision for later discussion.
- **Limitations and dependencies.** One website account. No dependency on MEGA or other features.
- **Acceptance criteria.** The owner can set up the account, sign in, change sign-in details, and sign out. An unauthenticated visitor cannot view or change private data, and a second website account cannot be created.
- **Priority.** Core.

## F-02 · Linked MEGA account management

- **Purpose and description.** Let the owner control which eligible personal MEGA accounts the website can act on and when it may do so.
- **Owner interactions.** Add a linked account, view all linked accounts and their independent eligibility, verification, and automation states, update credentials for a specific link, remove a specific link, and enable or disable automation per link.
- **Expected behavior and business rules.** Each new link starts unverified and disabled. Credential changes on a link invalidate its verification and suspend its future runs until the owner reverifies and explicitly enables automation, without affecting other linked accounts. Disabling stops future scheduled runs for that link while allowing any session already opened to be closed. Removing a link ends MegaLogin access for that link, cancels its future runs, and removes its credentials from MegaLogin without affecting other links. The actual MEGA account and its files stay intact.
- **Validation.** Require an owner-owned eligible account confirmation on each link. Reject a duplicate link for the same normalized MEGA account identifier. Present credential fields for input and update only. Eligibility and F-03 verification are both required to enable automation on any link.
- **Edge cases and failures.** If an edit, disable, or removal occurs during a run, prevent further authentication and close any session the run already opened. Show any unconfirmed closure. A failed change reports the failure and shows the actual link state.
- **Limitations and dependencies.** Single private website owner; supports multiple personally owned links (approved 6 December 2026 for simulated testing and personal management). Live MEGA operation still requires per-account eligibility under MEGA's terms (which restrict multiple free accounts per person). Depends on F-01. Enabling also depends on F-03, F-06, and policy confirmation.
- **Acceptance criteria.** The owner can add multiple distinct links, reject duplicates, view each link's state independently, update credentials on one link without affecting others, and remove a link cleanly. Updating credentials requires reverification before scheduling resumes. Removing a link deletes its stored credentials, prevents future runs, and leaves the MEGA account intact.
- **Priority.** Core.

## F-03 · MEGA account verification

**Local verification deadline.** A verification request that has never been claimed expires exactly 15 minutes after submission. The dashboard and history use server time to show **Request expired before it started**, the expiry timestamp and both stages as **Not attempted**, even while the worker sleeps. Viewing the page leaves the queue untouched. The owner can submit a fresh request. Previous verification evidence and running claims remain intact. See [manual work deadlines](superpowers/specs/2026-12-14-hosting-architecture-design.md#owner-decision-on-manual-work).

- **Purpose and description.** Check that MEGA accepts the current credentials for the intended account before the owner can enable automation.
- **Owner interactions.** Start verification or reverification and review the result and any action required.
- **Expected behavior and business rules.** Confirm authentication for the intended account through a MEGA-permitted method. Immediately close the verification session and confirm closure. Mark the link verified only when both steps are confirmed. Keep the authentication result visible separately. Never access stored files as part of verification.
- **Validation.** Use the most recent credentials and confirm account identity. Distinguish invalid credentials, additional authentication, service errors, and unknown outcomes where the evidence allows. Keep credentials and challenge codes out of messages and history.
- **Edge cases and failures.** If MEGA requests two-factor authentication or another challenge, show **Authentication required** and explain what is needed. If a supported owner-assisted path is unavailable, direct the owner to MEGA. When sign-out is unconfirmed, show that the session may still be open. An interrupted or unverified attempt leaves automation unavailable.
- **Limitations and dependencies.** Verification alone establishes neither unattended feasibility nor inactivity credit. Depends on F-01, F-02, and permission for the verification method.
- **Acceptance criteria.** Confirmed sign-in and closure mark the current credentials verified. Invalid credentials, an unresolved challenge, or an unconfirmed closure block enablement and produce a distinct, understandable result. The owner can update credentials and try again.
- **Priority.** Core.

## F-04 · Scheduled MEGA sign-in and sign-out

**Local simulation, 12 December 2026.** Use [one shared monthly day](#f-06--monthly-schedule). The batch runs in the background, so the owner can close the website. Process eligible accounts **one at a time**. Record each account’s outcome, including any uncertainty about sign-out, before starting the next. A failure on one account remains visible and does not prevent the others from being checked. Once every account has a recorded outcome or reason for skipping it, request [one monthly backup](#megalogin-backups).

- **Purpose and description.** Reduce missed account activity through a monthly confirmed sign-in followed by immediate sign-out.
- **Owner interactions.** Enable or disable the schedule, see whether the run is in progress, and review the result and next scheduled date.
- **Expected behavior and business rules.** When due, run only for an eligible, enabled, verified account and a permitted method confirmed to qualify. Confirm authentication, immediately sign out of the session opened for that run, and verify closure. Record and display the separate outcomes and calculate the next date under F-06. Leave the owner's other sessions, MEGA settings, and files untouched.
- **Validation.** Check eligibility, current verification, enablement, and schedule before attempting authentication. Report a completed cycle only when both stages are confirmed. Avoid simultaneous sign-in attempts for the same account.
- **Edge cases and failures.** A rejected sign-in means sign-out was unnecessary if no session opened. If a session may have opened, show any uncertainty about closure. Confirmed sign-in with failed or unconfirmed sign-out is a partial result. An authentication challenge requires owner attention. A missed run appears in history and requires timely notice under F-07.
- **Limitations and dependencies.** Unattended operation is conditional on MEGA confirmation. The run makes no file-retention guarantee. Depends on F-02, F-03, F-06, and F-07.
- **Acceptance criteria.** A due, eligible run confirms both stages and shows the next date. Disabled, unverified, and ineligible accounts do not run. A failure in either stage never appears as a completed cycle.
- **Priority.** Core, pending MEGA validation.

## F-05 · Manual sign-in and sign-out test

**Local manual test deadline.** The [same 15-minute deadline](superpowers/specs/2026-12-14-hosting-architecture-design.md#owner-decision-on-manual-work) applies to a never-claimed manual test. A wake retry cannot extend it. The owner can see the expiry time and submit a new test. Expiry releases the old request from blocking monthly work. It preserves eligibility, the next monthly date and pause state, and creates no missed monthly outcome. Claimed requests follow the existing interruption rules.

- **Purpose and description.** Let the owner check the workflow without waiting for the scheduled date.
- **Owner interactions.** Select **Test now** and review the separate sign-in and sign-out outcomes, including any action required.
- **Expected behavior and business rules.** For a verified, eligible link, use the permitted access method, confirm sign-in, and immediately sign out. Show the outcome as a manual test in history. The recommended default is to leave the next scheduled date unchanged. Testing answers whether the flow worked at that moment, and keeping the calendar date predictable avoids a test silently postponing the scheduled run.
- **Validation.** Require owner access and current verification. Respect the policy requirements for the selected test method and block overlapping runs on the same link. Testing remains available while scheduling is disabled if the other requirements are met.
- **Edge cases and failures.** If a scheduled run is already in progress, let it finish and explain why a test cannot start. Distinguish a challenge, failed sign-in, and failed or unconfirmed sign-out. Record only the results that can be confirmed.
- **Limitations and dependencies.** A test cannot establish policy credit, future reliability, or permission for unattended operation. Depends on F-01 through F-03, F-07, and the shared sign-in and sign-out behavior of F-04.
- **Acceptance criteria.** A test produces a separate history entry and the two stage outcomes. It leaves the schedule and last successful scheduled run as they were. An overlapping test cannot start.
- **Priority.** Supporting.

## F-06 · Monthly schedule

**Local simulation, 12 December 2026.** The shared batch starts on the **23rd of every month at 1:00 AM**. The owner confirmed `Asia/Manila`. Show the next shared date, time and zone before saving. This is the batch start time. Later accounts wait their turn. Each account keeps its own eligibility, verification, enablement, pause state and history. A disabled account skips the batch without changing the calendar for others. Manual tests and verification remain on demand and never move the shared date.

**Owner-confirmed transition.** The 23rd exists in every month. If this month’s shared date has passed, start next month. Show the impact of replacing different existing schedules and ask the owner to confirm the shared date before migration. Preserve previous attempts and prevent a second scheduled run in the same month.

**Participation and expiry.** The first shared opportunity is strictly after activation. Existing participants have until local midnight. A late worker records Missed and retains the next monthly date. A previous attempt, including an interrupted one, blocks a second opportunity. Unconverted schedules stay on hold. A preview requires confirmation again after a conflicting edit.

<details>
<summary>Historical Phase 5 calendar, superseded for local simulation</summary>

- **Purpose and description.** Give the owner a predictable opportunity for qualifying activity every calendar month while automation is enabled.
- **Owner interactions.** Choose a calendar day from 1 to 31 and a time zone, review the effective date, change the schedule, and enable or disable it. View the next planned run and last successful scheduled run.
- **Expected behavior and business rules.** Schedule one planned run per enabled calendar month. Use the last day in shorter months and return to the preferred day when available. Calculate dates in the selected time zone and display that zone with the next run. A date or zone change applies to future runs. If the proposed date already passed and there has been no scheduled attempt this month, use the next available day this month. If a scheduled attempt already occurred that month or is in progress, apply the change to the next month. Show the date before confirming an edit or re-enabling.
- **Validation.** Require a valid day, a named time zone, and eligibility and verification before enablement. Re-evaluate future dates when the schedule changes. Confirmed runs keep their original date and time in history.
- **Edge cases and failures.** A failed run is an attempt, never a success. A service interruption that prevents the run appears as **Missed**. The recommended initial behavior is to retain the next monthly date and prompt for a timely manual action after either case, with no automatic catch-up or repeated authentication. If service resumes after the planned date, show the missed outcome and the upcoming date. Changes to a device's time zone do not affect the chosen schedule. If a credential or policy issue pauses automation, explain why and label the next date as unavailable until it can run again.
- **Limitations and dependencies.** Monthly describes the planned cadence. Failures and interruptions can prevent a successful cycle. The default execution time within the scheduled local day remains open. Depends on F-02 and F-03. F-04 uses this schedule, and F-07 shows its state.
- **Acceptance criteria.** A schedule set for the 31st shows the last day of February and March 31 thereafter. Edits show the next effective date without creating a second scheduled attempt in the same month. Failed and missed runs remain visible and do not advance the last successful run. Disabling clears the next execution date while keeping the preferred day and time zone.
- **Priority.** Core.

</details>

## F-07 · Status, activity history, and attention notices

- **Purpose and description.** Help the owner understand what happened and intervene before missed activity becomes a preservation risk.
- **Owner interactions.** View current verification and schedule states, the latest attempt, last confirmed sign-in, last completed scheduled cycle, next scheduled date, and dated results for verification, manual tests, and scheduled runs. Review an attention notice and take the suggested action.
- **Expected behavior and business rules.** Show verification separately as **Pending verification**, **Verified**, or **Authentication required** when applicable. Show automation as **Disabled**, **Scheduled**, **In progress**, or **Paused**, with a reason when paused. Record execution outcome separately as **Successful**, **Partial**, **Failed**, **Missed**, or **Unconfirmed**. Show the sign-in and sign-out stages independently, including **Not attempted** where appropriate. Notify the owner promptly of missed, failed, partial, or unconfirmed scheduled runs and explain when to sign in through MEGA. Provide notice the owner can receive without having to remember to open MegaLogin.
- **Validation.** A completed cycle requires confirmed sign-in and confirmed session closure. A confirmed sign-in can update the last confirmed sign-in while an unconfirmed closure leaves the last completed cycle unchanged. Manual results never replace the last successful scheduled result. Keep secrets out of records and user-facing failure reasons.
- **Edge cases and failures.** Before the first run, show that no attempt has occurred. If MEGA gives no clear reason or the outcome is uncertain, state what is known and what needs attention. If notice delivery cannot be confirmed, keep the issue visible and avoid implying delivery. After a link is removed, do not expose its credentials or start another run.
- **Limitations and dependencies.** History reports what MegaLogin observed. MEGA's internal inactivity state and file retention are outside that evidence. The notice channel and history retention after unlinking remain open. Depends on F-01 for access and uses outcomes from F-02 through F-06.
- **Acceptance criteria.** The owner can tell a manual test from a scheduled run, and a successful sign-in with unconfirmed sign-out displays as partial. A missed cycle produces an attention notice and leaves the previous confirmed dates accurate. An unauthenticated visitor sees no history.
- **Priority.** Core.

### Proposed email alerts for recovery

An independent monitor should email the owner if the monthly batch or its backup misses its deadline, even when MegaLogin never starts. A completed batch can still contain an account that needs attention. Preserve the separate F-07 notices for those outcomes. A failure email should identify the affected task, time and next action without revealing account identifiers or credentials. The owner reviews the recorded outcome before intervening. An alert never starts a new sign-in.

## MegaLogin backups

**Local simulation, 12 December 2026.** Back up MegaLogin configuration and activity history only. Never access or copy files stored in MEGA. Use the [recovery safeguards](TECH.md#4-database-design-and-data-management) for all three triggers.

| Backup | When it runs | Expected result |
| --- | --- | --- |
| Automatic after changes | After each saved change to recoverable data, except results produced by the monthly batch itself. Owner edits during a batch still count. Examples include linking or removing an account, changing a schedule, enabling or pausing a link, and saving a verification or manual test result. | The backup reflects the committed change. Reads, rejected edits, rolled-back writes and backup bookkeeping trigger nothing. |
| Manual | The authenticated owner selects **Back up now**. | Request a fresh backup without starting a sign-in or changing the schedule. |
| Monthly | After the final account’s sign-out outcome and all batch results are saved, even if some accounts failed or were skipped. | One backup for the whole month’s batch. Individual batch results do not each trigger an export. A failed last account must not suppress the backup. |

**Retention chosen on 12 December 2026.** Count verified backups separately in each category. Keep up to nine verified snapshots in total once rotation finishes.

| Category | Copies retained | Expiry |
| --- | --- | --- |
| Automatic after changes | Latest three | Each expires 60 days after creation, even when fewer than three remain. |
| Manual | Latest three | Same 60-day limit, independent of automatic backups. |
| Monthly | Latest three | No age limit. Replace the oldest only after verifying a newer monthly backup. |

A failed export never displaces a verified copy. The 60-day limit still applies to automatic and manual backups. Three consecutive monthly snapshots can span 62 days. The monthly exception protects that recovery history through a missed month. Backup retention is separate from the activity history shown in the app.

**Recovery scope, 14 December 2026.** The owner deferred application recovery work for this milestone. Keep all three encrypted backup categories and their independent retention. [Loss of application state](superpowers/specs/2026-12-14-hosting-architecture-design.md#scope-of-the-recovery-decision) can include verification, activity history and records that prevent duplicate runs. A stored copy has no tested restore guarantee.

**Local safeguards.** Show the trigger, request time, state and last verified backup time. Distinguish pending, completed and failed backups. A backup failure keeps the previous good copy and account outcomes intact. Retry only the backup. An interrupted batch stays incomplete until reconciled. A manual or change-triggered copy cannot stand in for the final monthly copy. Keep expired and removed account access disabled on restore.

## Proposed features

### P-01 · Additional personally owned MEGA accounts

- **Purpose and description.** Give the same owner one place to manage more than one eligible personal MEGA account, if there is a preservation reason for each one.
- **Owner interactions.** Link, select, verify, enable, test or remove each eligible account independently. See its status and history.
- **Expected behavior and business rules.** Keep a single private website owner. Each personally owned MEGA link has independent verification, participation and results under the shared calendar. Changing or removing one link leaves the others intact. MEGA's one-free-account restriction applies. Friend-owned links follow P-02.
- **Validation.** Confirm that each account is personally owned and that the account combination and intended use are permitted by MEGA. A successful sign-in does not establish eligibility.
- **Edge cases and failures.** A duplicate, ineligible, or uncertain link cannot be enabled. A challenge or failed run on one account leaves the others' results and schedules intact.
- **Limitations and dependencies.** Requires explicit approval to expand PILLAR.md, MEGA policy confirmation, and F-01 through F-07. MEGA says active Pro accounts are exempt from inactivity, so linking a paid account needs its own preservation justification. [MEGA Help Centre on account expiry](https://help.mega.io/accounts/create-account/account-expiry)
- **Acceptance criteria.** After approval, eligible links have independent settings and history, and a second free account for the same person cannot be enabled under the published restriction.
- **Priority.** Approved for personal owner scope on 6 December 2026 and folded into F-02 (simulated Phase 5). Live MEGA multi-account eligibility still requires MEGA policy confirmation before Phase 6.

### P-02 · Invite a friend to link their MEGA account

- **Purpose and description.** Let the owner add a trusted friend's eligible MEGA account to the private project by inviting the friend to authorize it themselves. Each friend keeps control of their own MEGA account.
- **Interactions.** The owner creates or cancels a private invite. The friend accepts it, authorizes their account through a MEGA-permitted method, reviews their own schedule and outcomes, and can pause or revoke access. The owner sees the minimum status needed to supervise the link and can disable or remove it.
- **Expected behavior and business rules.** An invitation alone gives no access to MEGA. Require the friend's explicit, revocable consent before linking and confirmation that MEGA permits the method before use. Require separate verification and enablement before automated runs. Each account has independent scheduling, status, notices, and history. The friend receives notices for their own link. The owner cannot ask for, enter, or view the friend's MEGA password, recovery key, or MFA code.
- **Validation.** Use an invite restricted to its intended recipient that expires and can be used once. Verify that the friend owns the account, that it is eligible, and that the authorized account is the one linked. Enforce MEGA's free-account limit per person. Require a supported means to revoke access. Friend consent alone cannot establish provider permission. [MEGA Terms of Service](https://mega.io/terms) · [MEGA-published installer terms](https://github.com/meganz/MEGAsync/blob/master/installer/terms.txt)
- **Edge cases and failures.** Declined, expired, reused, or canceled invitations grant no access. If consent or the grant is revoked, stop future runs and close only the session this site opened, if one is in progress and closure is permitted. If closure cannot be confirmed, tell the friend what remains uncertain. Removing the link leaves the actual MEGA account and files intact.
- **Limitations and dependencies.** Depends on the applicable behaviors in F-01 through F-07, dedicated access controls between people, and a MEGA-permitted delegated or account-owner authorization flow. No suitable delegated flow has been verified. Until one is confirmed, the friend can use their own reminder to sign in directly through MEGA. Public sign-up remains excluded.
- **Acceptance criteria.** Only the intended person can accept an invitation. Neither person can obtain the other's credentials or private history. Revocation blocks future runs for that link without affecting other accounts. The feature cannot enable automation without verified eligibility, consent, and provider permission.
- **Priority.** Proposed, pending MEGA validation and approval of the private sharing scope.

## Decisions to confirm

| Decision | Recommended starting point | Alternative for discussion |
| --- | --- | --- |
| Manual test and next run | Keep the scheduled date fixed for predictability. | Let the owner explicitly reschedule after a successful test if that simplifies their routine. |
| Missed or failed execution | Keep the next monthly date and prompt for a manual sign-in so an interruption stays visible. | Allow a limited catch-up for eligible service interruptions once MEGA permission and safe conditions are clear. |
| Owner notices | Choose a channel the owner already checks and show the same issue in the website. | If no suitable channel is available, use a separate reminder until timely notification is possible. |
| Additional accounts | **Approved (6 Dec 2026):** Support multiple personally owned links for the single owner starting in F-02 (for broad simulated testing and independent link management), while enforcing per-account MEGA eligibility before live use. | Keep a single linked account in the app. |
| Friend's account | Keep the friend's link as an invite-only extension. Enable it only when the friend can authorize and revoke a method MEGA permits. | The friend can keep using their own reminder and sign in directly while delegation is unresolved. |
| Account setup and recovery | Keep setup private and choose an owner recovery process before release. | Use a simpler owner-controlled recovery process if it protects access without public registration. |

# 0034: Personal workspaces, report revision requests and the admin console

- **Status:** Accepted
- **Date:** 2026-11-20
- **Amends:** [ADR 0021](0021-access-model.md) (workspace creation), [ADR 0006](0006-workflow-and-contracts.md)
  (report gate)
- **Requirements:** owner's report that a second Google account, allowed to sign in, stopped at
  "you're not part of a workspace yet" with nothing to do; requests for a workspace switcher, an
  admin console, a live agent pipeline, a claim/evidence verifier, revision requests at the
  report gate, copy-to-clipboard export and an architecture overview

## Context

- **The dead end.** In production, workspace creation was limited to platform admins
  (`AOS_WORKSPACE_CREATION` defaulted to `platform_admins` with `AOS_ENV=prod`). Someone admitted
  by the access list but not invited to a workspace could only wait for an invitation.
- **The report gate had two outcomes.** A reviewer could approve, or reject, which ends the run
  as needing attention. Asking for a change meant starting a new run.
- **Most of the rest existed already.** The pieces below were built before this ADR:
  - retries from the last checkpoint;
  - an event timeline replayed over server-sent events;
  - Markdown export with the approval record;
  - a workspace switcher, shown once someone belongs to two workspaces;
  - the access administration page.

## Decision

1. **Personal workspace at first sign-in.**
   - Everyone admitted by the access model who belongs to no workspace gets
     "<first name>'s Research Workspace" as its admin.
   - This happens once: at sign-in, or on the next `/auth/me` for people who signed in before
     this change. It is recorded in `users.personal_workspace_at` (migration 0013). Existing
     members are marked as already provisioned.
   - People invited before their first sign-in join their team instead.
   - Someone who later leaves every workspace is not given a new one; the welcome page offers
     "Create my workspace".
   - Concurrent requests are safe: the user row is locked while the workspace is created.
   - Settings: `AOS_PERSONAL_WORKSPACES` (default on).
2. **Self-serve workspaces.**
   - `AOS_WORKSPACE_CREATION` now defaults to `everyone`, with `AOS_MAX_WORKSPACES_PER_USER`
     (default 5) workspaces administered per person. Platform admins are not limited.
   - The switcher in the top bar always shows the current workspace and offers
     "+ New workspace".
3. **Sample briefs, not sample results.**
   - A new personal workspace gets two sample briefs, queued as ordinary runs started by the
     owner: circuit breakers and rate limiting, and Raft. Setting: `AOS_SAMPLE_RUNS`.
   - The planner proposes their plans and the runs wait at plan approval, so the first thing a
     newcomer does is the human-in-the-loop step itself.
   - They are labelled "Sample" in the run list (`RunSummary.sample`, from the brief's
     idempotency key).
4. **Revision requests at the report gate.**
   - A new decision value, `revise`, for reports only, which requires a comment.
   - The writer revises with the comment as a major finding, the automatic review runs again,
     and the run returns to report approval.
   - At most two requests per run (`MAX_HUMAN_REVISIONS`): each costs a writer call and a review.
   - Transition `AWAITING_REPORT_APPROVAL → WRITING`. The approvals check constraint allows
     `revise` (migration 0013).
   - Follow-up research task ids include the report version after a revision request, so
     earlier checkpointed tasks are not mistaken for done.
5. **Admin console** (`GET /api/v1/admin/overview`, page `/admin`), for platform admins only (404
   otherwise). It shows:
   - people, with their last sign-in and number of workspaces;
   - workspaces, with members and roles, run counts and last run;
   - runs by state and jobs by state;
   - the last ten runs that failed or need attention;
   - model calls in the last seven days: calls, errors, average and p95 latency, tokens.

   Metadata only. Run topics, reports and documents stay with members, as ADR 0021 requires.
   Roles are still changed by each workspace's admins.
6. **Call latency** is recorded in each model call's usage record (`latency_ms`, no migration).
   The run's usage lines sum it per step.
7. **Run page.**
   - An agent pipeline graph: planner, plan approval, researchers (one chip per task), writer,
     reviewer, report approval. Each node shows its status, wall-clock time (from state
     changes), model calls, tokens and model time. Selecting a node shows its part of the
     timeline.
   - A claim-and-evidence pane. Figures and dates in claims are highlighted, and the pane
     reports how many of them appear in the cited passage.
   - The share of claims without reviewer findings in the latest round.
   - "Copy Markdown": the same export, recorded like a download.
8. **Architecture dialog** from the footer: the workflow states and loops, the role matrix and
   the reliability guarantees, all matching the code.

**Declined or changed:**
- **A pre-approved sample run with a report.** Seeding a "completed and approved" run would
  record approvals nobody made and evidence nobody collected. The samples wait for a real
  approval instead. A newcomer reaches an approved report in a few minutes by approving the
  plan and the report.
- **New role names (owner, editor, viewer).** The existing roles stay, since they are enforced
  everywhere and documented: admin (the owner), analyst and reviewer.
- **Platform admins editing roles in any workspace.** This would cross the isolation boundary
  of ADR 0021. Platform admins see members and roles; workspace admins change them.
- **"Critic fidelity score".** The page shows a defined measure instead: the share of claims
  with no reviewer findings, and the figures found in the cited passage.
- **"Agent reasoning logs".** Prompts and raw model outputs are not stored, so the pipeline
  shows each step's recorded events.
- **Hard-coding the owner's email as super admin.** Platform admins remain
  `AOS_PLATFORM_ADMIN_EMAILS` in the deployment's environment.

## Consequences

- Every admitted person reaches a working workspace on first sign-in.
- Each new person's sample plans cost one planner call each on the deployment's model.
  Sign-in itself is still gated by the access model, so only approved people cause this.
- The report gate has three outcomes. Exports and the audit log record `report.revise`.
- Tests:
  - `tests/test_personal_workspaces.py`:
    - provisioning once, with sample runs and no approvals;
    - invited people join their team;
    - existing users are provisioned on their next visit;
    - the workspace limit and the platform-admin exemption;
    - revision requests through the real workflow, including the limit;
    - the admin overview, including the 404 and model latency.
  - Vitest tests cover the pipeline facts, anchors, the admin console, the dialogs and the
    revision request.

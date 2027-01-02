# Parallel Git worktrees in Codex DevCoveer

Use a **managed worktree only when concurrent changes genuinely need isolation**.
Normal sequential work continues in the selected checkout. This replaces the
previous unconditional "do not create a worktree" instruction for native Codex
write tasks. Read-only tasks cannot create or integrate managed worktrees.

The existing `direct_ops_v2` gateway provides a typed action without a new
connector schema: project `street-story` (or the canonical repository project),
`plane=project_action`, `operation=managed_worktree`.

## Short path for the agent

1. **Reuse or adopt before creating.** If a dedicated Git worktree
   already exists, bind it without moving, copying, checking out or editing it:
   `payload={"mode":"adopt","task_ref":"<native thread UUID or exact bound work_id>",
   "worktree":"<exact absolute existing path>",
   "expected_branch":"chatgpt/<exact branch>","expected_head":"<40-char SHA>"}`.
   Set the top-level Direct Ops project to the original canonical repository
   (not the temporary checkout's project alias). A verified Git registration,
   branch, commit, shared ancestry and task ownership are mandatory.
   `adopt` is idempotent for the same receipt and refuses worktrees bound to
   another task. **Never create a second copy after an adoption failure.**

   Otherwise **create once** with `mode=create`. For a Codex Native task,
   `task_ref` is the exact native thread UUID and must resolve through the native
   session store with recorded `cwd` equal to the canonical project root. For a
   ChatGPT Launcher/Direct Ops task, `task_ref` is the exact bound DevCoveer
   `work_id` (format `work_<24 lowercase hex>`); the same `work_id` must be
   carried as top-level Direct Ops metadata. The gateway validates that the
   checkpoint belongs to this physical project, and the managed-worktree
   lifecycle requires `task_ref == bound work_id`. Per-window Launcher job IDs
   and ChatGPT chat IDs are never task identities. Both modes fail before a
   receipt or worktree is created when identity/project binding is invalid.
   Each receipt also binds to the durable DevCoveer `work_id`; `create`,
   `adopt`, `status`, `finish` and `remote_finish` require the same work ID. A different
   work ID cannot reuse or finish that receipt. The native session store and
   work ID validate task/project binding, but do not cryptographically
   authenticate the MCP caller: use the current bridge-injected native UUID
   or exact gateway-bound work ID, never an identity copied from another task
   or inferred from a worktree name. Use a stable `request_key` for create retries.
   `create` accepts `task_ref` only. It discovers `origin`'s advertised default
   branch with `git ls-remote --symref origin HEAD`, fetches that branch into its
   remote-tracking ref, verifies the fetched SHA against the remote HEAD, and
   creates from that exact commit. The canonical checkout is not switched or
   reset. It never checks out a supplied branch, commit or PR; passing either
   expectation field to `create` is invalid.
   Use `adopt` for an already registered worktree with its exact path,
   branch and HEAD.
   The response supplies an isolated worktree path, feature branch, canonical
   target branch and exact base SHA under
   `/home/dev/.codex/worktrees/devcoveer-managed/`; the original checkout and
   its uncommitted work remain untouched. A retry with the same task UUID and
   work ID reuses only that exact receipt. Legacy receipts without `owner_work_id`
   fail closed instead of being adopted as a create result. `remote_finish` is the production completion path after the PR is merged: it
   fetches `origin/<target_branch>`, verifies the exact tested feature SHA is an
   ancestor, then retires only that owned clean/inactive task worktree and branch.
   It does not switch, reset, merge into or require a clean canonical checkout.
   Legacy `finish` remains a local-only merge helper and is not proof of remote
   `main` integration.
2. Work and test **inside that worktree**; do not edit another agent's checkout.
   Commit the intended, verified changes on the temporary branch.
3. **Publish and integrate** the task branch after tests. Push only the exact task
   branch with `git_push_existing` and its feature SHA; create or reuse a PR to
   `target_branch` with `github_pr_create`. Inspect `github_status(pr=<number>)` and
   wait until all check-runs for that exact head SHA are completed successfully.
   Then merge with `github_pr_merge(method=merge, expected_head_sha=<same SHA>,
   expected_base=<target_branch>)`. The merge-commit method preserves the tested
   feature commit as an ancestor. After GitHub confirms the PR is merged, call
   `managed_worktree mode=remote_finish` with the same task_ref and exact feature
   SHA. It verifies ancestry on `origin/<target_branch>` before local cleanup,
   even when the canonical checkout is dirty or on another branch.
4. If PR checks fail, the PR conflicts with a newer `main`, the remote merge is
   not yet visible, the task worktree is dirty, or a process is using it, the tool
   **does not force-delete**. It preserves the branch, commits and receipt and
   reports the exact blocker. Refresh/rebase only this task branch, rerun affected
   tests, push its new exact SHA and update/reuse the PR. Use `mode=status` for
   readback. Do not start another worktree to evade the blocker; never call work
   "merged/cleaned" until `remote_finish` succeeds.

Do not use unmanaged clones, arbitrary worktree paths, blanket
`git worktree prune`, `git clean -fdx`, or `git worktree remove --force`.
Old unrelated worktrees and active agents are outside this lifecycle.
Remote PR integration does not write into or switch the original checkout, so
another agent's uncommitted local work does not block the remote merge. Only the
short update of `origin/<target_branch>` is serialized by GitHub; each task's edits,
tests and branch preparation remain parallel.

The lifecycle is scoped to either an exact native task UUID or an exact
gateway-bound DevCoveer `work_id`, with an on-disk receipt so interrupted tasks
can resume. Native session existence/project `cwd` is checked for native tasks;
for Launcher/Direct Ops tasks, the gateway validates the checkpoint against the
resolved physical project and the lifecycle compares `task_ref` with that bound
work ID. The session store does not expose an authenticated caller identity to
Direct Ops, so a native `task_ref` remains a bridge-injected identity assertion,
not an authorization credential; the work ID is an additional cross-operation
binding, not a cryptographic token. Legacy receipts without that binding fail
closed. No new daemon, queue, scheduled GC or mandatory per-task approval is
introduced.

Configured checkout roots may have a symlinked parent, such as the host's
`.codex` home alias. Git registration and process-use checks compare physical
paths; existing receipts retain their original path. Adoption still requires
the exact physical path, approved root, branch, commit and task ownership.
Symlinked worktree directories themselves remain rejected.

## Recovery from old erroneous unknown outcomes

Older `managed_worktree(mode=status)` calls without a binding sometimes
recorded `outcome_unknown/not_found` even though no Git action had begun.
The one-time receipt migration corrects **only** this exact combination to
`failed/not_found`. Other unknown outcomes remain unknown and must be
investigated. A known failure does not authorize replaying a different
mutation with the same request key.

After checking `operation_get`, use the task's exact native UUID (Codex
Native) or exact gateway-bound `work_id` (Launcher/Direct Ops), plus registered
existing worktree metadata with `mode=adopt` and a **new** descriptive request
key. Read it back with `mode=status`; do not create a fresh checkout if the
existing one is sound. Production integration via `remote_finish` requires the exact feature commit to
be present in `origin/<target_branch>`, but it does not require the original
checkout to be clean or switched to the target branch. The local-only `finish`
helper still requires a clean checked-out target and must not be used as evidence
that remote `main` advanced. The owner must not be told that a merge or cleanup
succeeded when it was blocked.

## Parallel ownership and self-integration

A repository-wide single-writer reservation is not required. Each independent
implementation task owns its own managed worktree and branch; tasks may write,
run focused tests and prepare commits concurrently. The current safety ceiling is
32 active managed worktrees per repository; it is a resource bound, not a writer
lock or a serialized task queue. The executor identity is
either the verified native thread UUID or the exact gateway-bound DevCoveer
`work_id` for Launcher/Direct Ops work. The latter is accepted only when it
matches the checkpoint bound to this physical repository.

The task owner integrates its own branch; no dedicated integrator is required.
If the base advances, update/rebase only that task branch, inspect its exact diff,
rerun affected tests, push its exact SHA and create/update its PR. `github_pr_merge`
refuses to merge until GitHub check-runs for that exact SHA are all completed
successfully. Merge with method `merge`, then call `remote_finish` to prove the
exact feature commit is an ancestor of `origin/<target_branch>` and retire only
that task's checkout. The target update is serialized only for the short GitHub
merge; all source edits, tests and preparation continue independently. A dedicated
integrator is optional, never a project-wide source-writer lock. Never bypass
checks or force-push over a concurrent update.

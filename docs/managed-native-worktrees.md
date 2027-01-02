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
   `adopt`, `status` and `finish` require the same work ID. A different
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
   fail closed instead of being adopted as a create result. `finish` integrates only when the canonical
   target branch is checked out and clean; a root left on a feature branch is
   preserved and the finish operation blocks rather than merging into it.
2. Work and test **inside that worktree**; do not edit another agent's checkout.
   Commit the intended, verified changes on the temporary branch.
3. **Integrate and retire** with `mode=finish`, the same task_ref and
   `expected_head=<exact feature SHA>`. The tool verifies the repository,
   branch and commit, a clean isolated checkout and target, and ancestry.
   It performs a fast-forward when possible or a standard conflict-free merge
   after concurrent target updates. It then removes only its own clean
   worktree and safely deletes the merged temporary branch.
4. If integration conflicts, the target is dirty, there are uncommitted files
   or a process is still using the worktree, the tool **does not force-delete**.
   It aborts any conflicted merge, leaves the worktree and commits intact,
   and reports the exact blocker. Reuse the same task and resolve the blocker;
   call `mode=status` for a readback. Do not start another worktree just to
   evade it. A successful answer must not call this work "merged/cleaned"
   while it remains blocked.

Do not use unmanaged clones, arbitrary worktree paths, blanket
`git worktree prune`, `git clean -fdx`, or `git worktree remove --force`.
Old unrelated worktrees and active agents are outside this lifecycle.
When the original checkout is actively modified by another agent, worktree
integration waits until that checkout is clean rather than overwriting it.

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
existing one is sound. Integration via `finish`
requires a clean original target checkout; when another agent has uncommitted
changes, the adopted copy and all its commits are preserved. The owner must
not be told that a merge or cleanup succeeded when it was blocked.

## Parallel ownership and self-integration

A repository-wide single-writer reservation is not required. Each independent
implementation task owns its own managed worktree and branch; tasks may write,
run focused tests and prepare commits concurrently. The executor identity is
either the verified native thread UUID or the exact gateway-bound DevCoveer
`work_id` for Launcher/Direct Ops work. The latter is accepted only when it
matches the checkpoint bound to this physical repository.

The task owner is also allowed to integrate its own branch. Before integration,
fetch the current default branch, rebase or otherwise update the isolated branch,
inspect the exact diff, rerun affected tests, then push and create/update a PR.
When CI and branch protection allow, that same task can merge its own PR. The
target-branch update is serialized by GitHub/Git; source edits and tests are not.
A dedicated integrator or merge queue can be added when throughput or policy
requires it, but it is not a mandatory role and must not become a global
source-writer lock. Never let a task bypass review/CI or force-push over a
concurrent update.

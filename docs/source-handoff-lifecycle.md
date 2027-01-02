# Source Handoff lifecycle

## Goal

Source Handoff is temporary transport, not a parallel workspace-management system. Normal work should stay in the already selected checkout and use Direct Ops. A managed handoff exists only when an exact ChatGPT-authored patch needs isolation.

The lifecycle must reduce operator work, not add mandatory bookkeeping.

## Fast path

- Identical `project + base SHA + patch SHA-256` reuses the same managed handoff.
- `stage_source_handoff` remains one call and does not require a prior inventory or cleanup step.
- When the managed-handoff pool grows, staging performs a bounded opportunistic sweep of stale handoffs that are already proven safe to reclaim.
- Dirty state is never automatically deleted because it is old, even when its files appear to match the current default branch.
- No cron, background daemon, per-task approval, archive, or extra virtualenv is introduced.

## Task-keyed revision migration

A stable Launcher/Direct Ops task key is stored only as a SHA-256 binding in handoff metadata. When the task's base moves, do not invent a second task key or overwrite the old handoff. Use the typed `migrate_source_handoff` action from the canonical repository:

- Supply the exact source handoff ID, same task key, exact original source HEAD, freshly fetched default-ref HEAD, exact changed-path whitelist, and SHA-256 for every whitelisted file.
- The migration refuses active or unreadable source worktrees, path-set drift, symlinks, file-hash drift, a target SHA that is not the current default-ref HEAD, and patches that do not apply cleanly.
- It captures only the declared paths, stages them on the exact new base, and creates a successor revision bound to the same opaque task-key hash. The predecessor remains intact and records the successor ID.
- Repeating the same migration is idempotent. Ordinary `stage_source_handoff` calls with the same task key resolve to the latest linked revision. A different successor cannot be created from a predecessor that already has one; continue from the current successor instead.

This is a transfer of an exact patch, not a rebase of the old worktree and not a cleanup operation. Old dirty candidates remain available as rollback evidence until independently reviewed.

## Independent task integration

There is no requirement for one permanent repository-wide writer or a dedicated integrator. Each task owns its isolated handoff/worktree, writes and tests independently, fetches the latest default branch before integration, then rebases or migrates its own exact change set and reruns the affected tests. The task owner can push its branch, open/update its PR, and merge it when repository protection and CI allow. Only the short update/merge of the target branch is serialized by Git/GitHub; source implementation work remains parallel. A dedicated merge worker is an optional operational choice, not a prerequisite or a global source-write lock.

## Direct lifecycle operations

`direct_ops_v2 -> project_probe -> source_handoff_list` is a bounded, read-only repository-wide inventory. It reports activity, age, current change count, default-ref subsumption and `cleanupSafe`.

`direct_ops_v2 -> project_action -> source_handoff_gc` removes only handoffs already classified `cleanupSafe`. It has no force mode. Explicit GC defaults to considering all cleanup-safe handoffs immediately; `older_than_seconds` may narrow the sweep and `limit` bounds it.

These operations are for diagnostics and explicit maintenance when useful; they are not required on every task.

## Conservative cleanup proof

A managed handoff is automatically cleanup-safe only when it is not observed as active and one of these is true:

1. its worktree is clean and its HEAD is reachable from a local or remote Git ref;
2. the worktree is already missing and only managed metadata remains.

Dirty worktrees remain review-only. The inventory may report `changesSubsumed=true` when current dirty files match the default ref, but this is evidence for review, not authority for automatic deletion.

`lastUsedAt` is refreshed on handoff resolution. Opportunistic staging cleanup only considers cleanup-safe handoffs stale for at least one hour, and removes at most a bounded number per staging call.

## Repository identity

Lifecycle ownership follows the Git common directory rather than a single physical checkout path. This lets the same repository inspect and clean managed handoffs even when the checkout that originally staged them has been removed.

Explicit `cleanup_source_handoff` also resolves a surviving worktree of the same repository when the original `projectRoot` no longer exists.

## Observability

Missing optional resource roots are reported as absent/empty metadata rather than surfacing an internal `FileNotFoundError`.

The canonical lifecycle view for Source Handoff is `source_handoff_list`; native Codex worktree diagnostics remain a separate resource profile.

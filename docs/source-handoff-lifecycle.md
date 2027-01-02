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

## Task identity and attempt workspaces

A logical `task` key and a physical `workspace_key` have different jobs:

- `task` is the stable logical task identity, such as the canonical RKB Task ID. Keep it unchanged across retries and fresh starts.
- `workspace_key` identifies one physical attempt/branch lineage. Reuse it only while continuing that same attempt. Do not bind one permanent task key to one forever-workspace.
- When a predecessor is stale, drifted, dirty or simply more expensive to recover than starting from the latest default-ref commit, stage a new attempt with the same `task` and a new `workspace_key`. The new attempt starts from the exact current default-ref SHA; the predecessor remains intact and does not need migration, release, inventory or cleanup first.
- This uses the existing deterministic `stage_source_handoff` mechanism. A different workspace key creates a separate handoff while preserving the logical task identity. A same-key retry with changed base/patch remains a collision by design: that key still identifies the original attempt.
- `migrate_source_handoff` is an optional exact-patch transfer for the case where preserving the predecessor's specific changes is demonstrably cheaper than a clean implementation. It is not the normal retry path or a prerequisite for progress.
- Never delete, reset, overwrite or silently abandon the predecessor. Preserve its dirty/untracked changes as evidence; clean up only that exact handoff after its own changes have been accepted and its cleanup proof passes.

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

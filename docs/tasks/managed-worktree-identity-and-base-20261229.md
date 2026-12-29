# Executor prompt: fix managed native worktree identity and canonical base

**Canonical project/repository:** `codex-devcoveer-mcp` / `onedayonemasterpiece/codex-devcoveer-mcp`  
**Canonical branch:** `main`  
**Verified main SHA when this prompt was prepared:** `0795241cdcacd3cb81bae49be507e85d5e554ed4`  
**Outcome:** fix the DevCoveer managed-worktree blocker that prevented RKB-PG-006 from obtaining a safe task-owned workspace; merge, deploy, and verify the actual production runtime.

This is an implementation and release task. Do not stop at an explanation, a proposed patch, a PR, or green CI.

## 1. User-visible goal and observed failure

An executor for RKB-PG-006 must be able to obtain an isolated Git worktree that belongs to its exact native task and starts from the intended canonical project base. It must not be sent into a historical worktree or silently branch from an unrelated feature checkout.

Observed incident:
- Launcher job: `b022079f-000d-4758-a4c4-18f38b07d8c2` (Маяк / `desktop`).
- DevCoveer operation: `op_dbc3894c5b49296a124f2a0a`.
- Requested operation: `managed_worktree(create)`.
- Returned: `status=ok, reused=true`.
- Returned historical RKB worktree:
  `/home/dev/.codex/worktrees/devcoveer-managed/rkb-comment-b59dbfc42e5140b3b795a7c19ce70208`.
- Branch:
  `chatgpt/devcoveer-rkb-comment-b59dbfc42e5140b3b795a7c19ce70208`.
- HEAD/base: `fade449786267f5f3a89d6b2dc627755f3076991` (RKB Main-004 feature commit).
- A read-only comparison reported all 29 tracked files equal to that existing tree's HEAD; the historical worktree was not modified by the blocked attempt. Do not reuse or alter it.

RKB repository context observed at the time:
- Its canonical checkout was on `chatgpt/rkb-main004-opencode-fixture-backed-adapter-20261229`, HEAD `fade449786267f5f3a89d6b2dc627755f3076991`.
- Fresh RKB `origin/main` was `8507b6a0ca815168188b0d3ccbc3cd28c7fc8c31`; local tracking ref was stale.
- PR #6 was open/draft and not merged at that snapshot. Its integration actions were not run.
- These facts are evidence for why using the RKB checkout's current HEAD is unsafe for this task; refresh all repository facts before any new action.

**Identity caveat — do not overstate the evidence:** the original `task_ref` passed to operation `op_dbc3894c5b49296a124f2a0a` was not recoverable from the operation receipt. An inferred UUID derived from the returned worktree token did not resolve through `read_native_thread`. Therefore the previous observation does **not yet prove** that the tool attached a different native thread's worktree. It proves that create returned a historical active registration and the caller could not safely proceed. Determine whether the mismatch originated in caller-supplied task identity, persisted registration lookup, or the worktree manager's validation. Never claim cross-task reuse unless the exact request identity and ownership are established.

## 2. What PR #193 fixed — and what it did not

The latest worktree-related DevCoveer change before this task:
- PR #193: `Fail closed when managed_worktree create receives branch/HEAD expectations`.
- Merge commit on `main`: `0795241cdcacd3cb81bae49be507e85d5e554ed4`.
- Runtime module SHA-256 observed after installation:
  `6606053ddd2872bf6a944b4b499bf60dec8feb21252e24abf5759dc69801a309`.

PR #193 added a guard rejecting `expected_branch` / `expected_head` on `create` and directs exact existing worktrees through `adopt`. The guard is present in the installed production runtime.

However, current code/docs still describe these semantics:
- `create` accepts `task_ref` only and derives the deterministic worktree identity from it;
- an active/creating registration at that identity may be returned as `reused=true` when its Git registration and branch checks pass;
- a new create takes target branch from the current canonical checkout via `_branch(root)` and base SHA via `_head(root)`.

Thus PR #193 does not itself establish that the reused registration belongs to the exact current native task, nor that a new worktree is based on the project's intended fresh canonical base rather than the root checkout's currently checked-out feature branch.

Relevant existing tests include:
- `test_create_rejects_adoption_expectations_before_side_effects`;
- `test_creating_receipt_retries_same_existing_worktree`.

Read their current names/locations and assertions from fresh `origin/main`; do not infer test behavior from names alone.

## 3. Mandatory preflight and workspace safety

1. Read `/home/dev/AGENTS.md`, the current remote `main` guidance, and:
   `https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/blob/main/skills/devserver-simplicity/SKILL.md`.
   Follow it before design, before implementation, and during PR review.
2. Read current `docs/managed-native-worktrees.md`, `runtime/native_managed_worktrees.py`, every caller of `managed_worktree`, its receipt/storage code, and all relevant tests. Refresh `origin/main` without resetting or changing any dirty checkout.
3. The known local DevCoveer root at prompt preparation was dirty:
   - `/home/dev/projects/codex-devcoveer-mcp`;
   - branch `chatgpt/native-thread-cursor-fix-20261010`;
   - HEAD `ccd5d9ebe9c12125640b5deb9a1ef2ca999828f4`;
   - modified `runtime/direct_probe_config.json` plus untracked files under scripts/docs/skills.
   Do not switch, reset, clean, overwrite, or use this checkout as the implementation workspace.
4. Use a task-owned isolated workspace with the **exact native UUID of this executor task**, obtained from the native task context — not a UUID inferred from a slug, branch suffix, task title, Launcher job ID, or guessed token.
5. The managed-worktree lifecycle is the subject of this task. Before invoking `create`, understand how the exact current native task identity reaches the tool and how it is checked against an existing receipt. If create returns `reused=true`, verify the full receipt ownership and exact path/branch/HEAD against this native task. Do not edit the returned historical RKB b59 tree. If ownership cannot be proven, fail closed and fix the identity contract/lifecycle through the supported DevCoveer mechanisms. Do not silently adopt it, create an unmanaged clone, or force-delete/prune any worktree.
6. If the task cannot obtain its own safe workspace because the very lifecycle under repair blocks creation, use only a documented, task-owned DevCoveer recovery/implementation route. Record the exact operation and receipt. Do not ask the owner to supply a ready-made workspace as a substitute for fixing the blocker.

## 4. Root-cause requirements

Investigate and correct both parts of the unsafe contract, while keeping them distinct:

### A. Task identity and reuse

- Establish the authoritative native task identity available to the direct operation and the precise code path by which it becomes `task_ref`.
- Determine whether the tool can independently bind the caller to its current native thread/task, or whether the bridge currently trusts an arbitrary client-supplied UUID. Do not invent a second identity registry if the native session store or existing bridge context is already authoritative.
- A retry by the same native task must remain idempotent and may return its own previously created worktree.
- A different native task must never receive a prior task's workspace merely because a stale, malformed, or caller-reused `task_ref` matches a receipt key. Resolve this at the earliest trustworthy boundary. If the current architecture cannot verify the caller identity, explicitly establish a fail-closed contract rather than claiming stronger ownership than the system can prove.
- Preserve the existing `adopt` rule: adopting an existing tree must verify exact owner binding, approved physical path, Git registration, repository, branch, HEAD, and clean/lifecycle requirements. Do not weaken `finish` or ownership checks.

### B. Canonical base selection for create

- Stop deriving a new task branch blindly from whichever branch/HEAD happens to be checked out in the canonical root.
- Resolve the project's actual configured canonical target/default branch using an existing authoritative project/repository source. For this repository that is `main`; keep the implementation generic for projects that declare another default branch.
- Use a fresh, verified remote-tracking target after fetching the configured remote ref (or the existing supported fresh-ref resolver). Do not trust a stale local `origin/main` ref. Do not mutate the dirty root checkout while refreshing the ref.
- If the configured canonical base cannot be resolved/fetched/verified, fail closed with a precise reason. Do not silently fall back to the current feature branch or a stale tracking ref.
- Record/report the actual base branch and SHA returned for the newly created tree so downstream integration is inspectable.
- Preserve the current `create` API contract unless code evidence shows it must change. PR #193 explicitly rejects `expected_branch` and `expected_head` on create; do not reintroduce those caller overrides as a shortcut.

Do not turn this into a general branch-management framework. Reuse existing repo metadata, Git operations, and current task receipts.

## 5. One distinguishing regression test and line budget

Add the smallest meaningful regression test that fails on the current main implementation and passes after the fix. Prefer one focused test (or one parametrized test) that establishes both invariants:
- a repeat by the same verified native task remains idempotent;
- a different/unverified task cannot reuse that registration;
- creating a fresh task from a root checkout on a feature branch uses the configured canonical default branch's freshly resolved SHA, not the feature HEAD or stale local tracking ref.

Use real Git repositories/receipts in the existing test harness where available; do not mock away the actual ownership/base-selection decision.

Retain the PR #193 guard tests and the existing valid same-task retry test, updating their assertions only as required by the corrected contract. Do not add a speculative matrix.

**Line budget:** target at most **50 net added production lines**. Tests and documentation do not count toward that net production-line budget. If the proven safe fix cannot fit, report the exact additional lines and why before exceeding the budget; do not silently grow the implementation.

Do not add new registries, databases, daemon/services, queues, timers, background refresh loops, arbitrary modes, feature flags, broad retries, or manual approval gates. Every added mechanism must correspond to this observed failure and explain why the current mechanism is insufficient.

## 6. Required devserver-simplicity self-check

Include this table in the implementation plan and final PR description, one row per added mechanism:

| added element | observed failure it handles | existing mechanism checked (file:line) and why insufficient | kept / deleted |
|---|---|---|---|

Also state:
- net production LOC and the 50-line budget;
- what was deliberately not added;
- what was deleted or simplified;
- how the owner will observe the changed behavior live.

The person-level problem is that an executor is blocked at workspace creation and cannot safely start its implementation; this occurs on every attempt that returns an unrelated/unverified historical registration or creates from a feature checkout.

## 7. Verification

- Add the one distinguishing regression test above and prove it fails against the old behavior and passes with the fix.
- Run the focused worktree tests, then the relevant full project test suite, linters/type checks, and any CI checks required by the repository.
- Inspect the final diff for unrelated files, secrets, generated artifacts, prompt/config leakage, weakened ownership/path/branch/HEAD checks, and unintended changes to `adopt`/`finish`.
- Re-read the current docs and update the contract for create/adopt/status/finish to match the code.

## 8. Merge, deploy and live production proof

Do not stop at a PR or green CI.

1. Open a PR in `onedayonemasterpiece/codex-devcoveer-mcp` against `main`, wait for all required checks, fix red checks, and merge only through the supported protected path.
2. Deploy/install/restart only via the repository's documented production procedure. Identify the actual `codex-devserver-tunnel.service` process and loaded module path; do not assume the runtime is updated merely because `main` moved.
3. Verify after deployment:
   - merged main/release SHA;
   - actual service PID, health and restart timestamp;
   - loaded `runtime/native_managed_worktrees.py` path and SHA-256;
   - one safe live smoke check of the new ownership/base contract, using only this task's own disposable identity/resource. Do not touch the old RKB worktree.
4. Confirm the new create cannot silently reuse the old RKB b59 registration and that new RKB tasks resolve their base to fresh RKB `origin/main` (at prompt preparation this was `8507b6a0ca815168188b0d3ccbc3cd28c7fc8c31`, but refresh it before testing).
5. Only after the production behavior is verified may the owner retry RKB-PG-006. Do not perform PG-006 itself or alter PR #6 in this task.

Keep states distinct: implemented, tests green, PR merged, production deployed, and live behavior verified.

## 9. Explicit prohibitions

- Do not modify `onedayonemasterpiece/rkb-comment`, PR #6, Main-004, PG-001, any RKB data, or any book ingestion.
- Do not edit, adopt, finish, delete, prune, clean, or otherwise mutate the historical `rkb-comment-b59dbfc42e5140b3b795a7c19ce70208` worktree.
- Do not change the dirty local DevCoveer root or another agent's workspace.
- No `git clean -fdx`, forced worktree removal, blanket prune, unmanaged clone, or parallel second checkout.
- Do not infer native-task ownership from a generated worktree slug or branch name.
- Do not claim that cross-task reuse was proven unless the exact original `task_ref` and native owner have been established.
- Do not claim merge/deploy/runtime verification without receipts.

## 10. Final report

Report the exact native task UUID; worktree path/branch/base SHA; root-cause evidence; changed files and net production lines; distinguishing test name and before/after result; PR and CI IDs; merge SHA; production service/restart/runtime SHA; live smoke receipt; and whether the PG-006 workspace-creation blocker is actually removed.

Final state must be one of:
- `FIXED_AND_LIVE_VERIFIED`;
- `PARTIALLY_DEPLOYED/BLOCKED` with the exact remaining blocker;
- `FAILED` with evidence.

If this request was delivered as a Launcher task, acknowledge it immediately using the exact supplied job ID and report progress at meaningful milestones.

Required simplicity policy: https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/blob/main/skills/devserver-simplicity/SKILL.md

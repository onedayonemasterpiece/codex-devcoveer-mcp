# Incident: Parallel DevCoveer tasks stall before producing integrated code

- Incident ID: `inc_f73d97e9392276d5267ac908`
- Status: **OPEN**
- Severity: SEV3
- Opened: 2027-01-02
- Owning repository: `onedayonemasterpiece/codex-devcoveer-mcp`
- Canonical target: `origin/main`
- Persistent implementation checkpoint: `work_aae16f93cbe83166fcdee012`

## Owner-visible impact

Independent implementation windows appear to spend substantial time and consume system resources without producing corresponding integrated code. The owner suspects that a repository-wide/single-`main`-writer assumption, together with worktree, branch, Launcher `work_id`, and Source Handoff continuity defects, serializes work that should be independent. Symptoms previously reported include tasks held in DRAFT/WAITING while another task owns the writer slot, failed or mismatched handoffs, and many low-value launches.

The outcome is not “many windows active”. It is **multiple independent tasks concurrently producing tested changes**, with only the short update/merge into the shared target branch serialized.

## Required operating model

1. Each independent implementation task owns a distinct managed worktree and branch, bound to its exact native thread UUID or validated DevCoveer `work_id`.
2. Source edits and focused tests may run concurrently in those isolated worktrees. There must be no repository-wide writer reservation that blocks disjoint task-owned work.
3. Before integration, each task refreshes the exact current default branch, updates/rebases its own isolated branch, inspects the exact diff, reruns affected tests, and then pushes/opens or updates its PR.
4. The task owner may merge its own PR when CI and branch protection allow. A permanent integrator or merge queue is optional, not a prerequisite. Only conflicting updates to the target branch are serialized by Git/GitHub.
5. A task may never silently fall back from an invalid/stale/mismatched managed-worktree receipt to writing in the canonical root. Legacy tasks with no managed-worktree receipt retain the explicitly supported legacy path.
6. Source Handoff is a transport mechanism, not a second scheduler or a global lock. A base change must migrate the existing handoff under the same task key, preserving the predecessor and the exact declared file set.

This model is already documented in current `origin/main` in `docs/managed-native-worktrees.md` and `docs/source-handoff-lifecycle.md`. Documentation alone is not runtime acceptance.

## Reconstruction: exact repository and workspaces

### Canonical repository

- Repository: `onedayonemasterpiece/codex-devcoveer-mcp`
- Physical canonical checkout: `/home/dev/projects/codex-devcoveer-mcp`
- Freshly observed remote `origin/main`: `2afb4d7dde0417386d7e553196c61553cf406ede`
- At inspection, the canonical checkout was on `chatgpt/large-file-delete-hash-guard-20270101`, HEAD `ccd5d9ebe9c12125640b5deb9a1ef2ca999828f4`, with three modified tracked files and numerous untracked artifacts. **Do not reset, clean, switch, overwrite, or broadly stage this checkout.** It contains unrelated work.

### Previously developed parallel-worktree / handoff changes

The following changes are already present in fresh `origin/main`:

- PR #200, “Support parallel worktrees for bound DevCoveer tasks”, merge commit `6a74c64eb88d5d87a20998bc2f9f4539174a5dde`.
- PR #201, “Add task-key-preserving Source Handoff migration”, main commit `2afb4d7dde0417386d7e553196c61553cf406ede`.

The old task-key migration workspace was identified:

- Handoff: `src_51334ad8bf981c34eaf9ca44`
- Worktree: `/home/dev/.local/share/openai-codex-mcp/handoffs/src_51334ad8bf981c34eaf9ca44/worktree`
- Branch: `chatgpt/source-handoff-task-key-revision-20270102`
- HEAD: `2355cd1263cf000d952acc63637d4bd8010e98ea`

It was clean and all 190 inspected tracked files matched the current `origin/main` tree. It contains no unique unmerged source change that should be copied again. The two commits in its history were superseded by/represented in the merged PR #201. Do not restart that migration from scratch.

Other managed handoffs exist, including dirty handoffs `src_24ab6315d5fdedb59f107bcb` and `src_eaa57beffd394998b25e6c82`. They are preserved and must not be cleaned or repurposed without inspecting ownership and exact diffs. The latter was observed with unrelated Street Story changes.

## Active task checkpoint: likely immediate implementation continuation

The durable work registry contains this active task:

- `work_id`: `work_aae16f93cbe83166fcdee012`
- `request_key`: `devcoveer-managed-worktree-directops-routing-20270102`
- Revision: 1; status: active; product status: unverified.
- Goal: route normal Direct Ops project probes, source edits, and tests to the exact active task-owned managed worktree when the validated `work_id` has an active receipt; keep lifecycle/checkpoint operations anchored to canonical root.

Its saved acceptance contract:

- **active-route** — project_probe and project_action calls with an explicitly bound `work_id` and active managed-worktree receipt execute against that exact registered physical worktree.
- **fail-closed** — inactive/missing/unregistered/mismatched receipts or invalid branch identity deny before action; never fall back to canonical root in those cases.
- **legacy** — a bound work_id with no managed-worktree receipt preserves canonical-root behavior; process-recovery work_open/checkpoint/resume and managed_worktree lifecycle remain anchored to canonical root.
- **isolation-regression** — focused offline tests prove task-bound write_text and run_tool receive the managed path, expected_head is compared there, canonical HEAD/bytes remain untouched, and stale-receipt/legacy cases behave correctly.

Saved next step: fetch exact current default main; create an isolated task-keyed Source Handoff from that SHA; inspect `runtime/direct_ops_gateway.py` and `runtime/native_managed_worktrees.py`; implement the smallest context-to-path route plus focused offline regression; run focused tests; verify diff/commit/PR. Do not touch the canonical dirty checkout or another worktree.

### First execution blocker (confirmed)

The task’s first staging attempt:

- Operation: `op_2e90365d6cdd942ff30b7d3e`
- Request key: `devcoveer-managed-worktree-directops-routing-stage-20270102`
- Result: `failed`, `SourceHandoffError: insufficient free disk space for source handoff`
- Recovery readback: `phase=preflight`, `side_effects_started=false`, `rollback_verified=true`, `collateral_effects_verified=true`, empty residual state.

Therefore that failed attempt did not create a workspace or start a source mutation. The operation has not been retried.

At the next capacity probe (2027-01-02 08:32 UTC), the source/runtime/projects volume had **216,743,936 bytes free** (about 206.7 MiB), with 6,983,814 free inodes. All reported roots shared this same volume. This confirms severe disk headroom pressure, but the exact Source Handoff free-space threshold still needs to be read from the exact runtime code path; do not infer it from the error string alone. No cleanup was performed.

## Related incidents — distinct scopes

- `inc_776b5b30573c61652d040aa8`: old VS Code Codex app-server process retaining **native thread writer locks** after reconnect. This is not the same thing as Git/main writer serialization.
- `inc_5ba055f5f05a4dd10f9a69fd`: lost tunnel responses and unreliable continuation during multi-chat DevCoveer work. Related operational context; not proof of this incident’s root cause.
- Older managed-worktree path-alias incidents `inc_7acd6630f0613ebf95bce7e9` and `inc_85ca9376561ea484dd577d82` are closed. Their evidence may help with path-identity regressions but does not close this incident.

## Source, installed runtime, and served runtime are separate facts

At inspection, installed MCP manifest reported version `3.39.0-native-thread-links`, 27 tools, bridge SHA-256 `6d2aab37abd8c74d768c4b0980032db8fee171e65e8eee2ea346addce4ac92a1`. This manifest does **not** by itself prove which source commit was installed or what all Launcher clients are currently serving. The latest install job was reported succeeded in recovery metadata, but its source/target readback and live behavior still need correlation. Do not mark the runtime gate satisfied based only on the version string, source branch, or CI result.

## Current hypotheses and UNKNOWNs

1. **High-priority, checkpointed defect:** task-context/work_id-to-worktree path resolution may be missing in the Direct Ops gateway. The active task’s contract explicitly targets this bridge. Until fixed and tested, a managed worktree may exist while ordinary project probes or writes still resolve to the canonical root.
2. **Resource blocker:** current free space is low enough that Source Handoff creation already failed once. Determine the exact threshold and use safe, owner-aware capacity recovery; do not delete dirty/unique worktrees or retained artifacts as a shortcut.
3. **Runtime adoption:** installed/served bridge may lag source main or clients may retain an older schema/session. Correlate source SHA, installed file hashes, runtime manifest, and real task routing.
4. **Live concurrency:** it remains UNKNOWN whether two or more independent Launcher work_ids can each create their own managed worktree, write and test simultaneously, and self-integrate successfully under real load.
5. **No measured throughput baseline yet:** collect actual active work_ids, worktree ownership, writes/test starts/completions, integration outcomes, and time blocked. Do not equate window count or active slots with productive parallelism.

## Remediation plan / worklog

### 2027-01-02 — reconstruction and incident opening

- Opened incident `inc_f73d97e9392276d5267ac908` (SEV3, OPEN) in the DevCoveer incident registry.
- Confirmed fresh `origin/main` at `2afb4d7dde0417386d7e553196c61553cf406ede`; PR #200 and #201 are already merged. The previous task-key branch is clean and tree-identical to current main.
- Identified the exact active continuation checkpoint `work_aae16f93cbe83166fcdee012`, including four acceptance criteria.
- Recovered the staging failure receipt: no side effects began; Source Handoff creation failed at preflight for insufficient free disk space.
- Measured volume free space at 216,743,936 bytes. No cleanup/reset/rebase/branch switch was performed on the dirty canonical checkout or unique worktrees.
- Next: correlate the exact Source Handoff capacity guard with runtime state; safely address capacity only where ownership/provenance proves data is disposable; then continue the same task checkpoint and same task key (do not create a replacement task key).

### Acceptance gates for incident closure

- [ ] The active `work_aae16f93cbe83166fcdee012` checkpoint is completed with all four criteria and exact commit/test evidence.
- [ ] Two independent, separately bound work_ids create distinct owned worktrees from the same current main and can edit/run focused tests concurrently without writing to each other’s checkout or the canonical root.
- [ ] Each task can refresh its branch from current main, inspect its exact diff, rerun affected tests, and merge its own PR when permitted. Merge conflicts serialize only the target-branch update; independent implementation remains concurrent.
- [ ] Task-key-preserving migration of a moved base works idempotently; predecessor/source bytes and hashes remain preserved; repeated staging does not collide or create a second logical task key.
- [ ] Resume after a lost response restores the same work_id, handoff/worktree, branch, and exact operation outcome without duplicate side effects.
- [ ] Invalid, stale, unregistered, or owner-mismatched worktree receipts fail closed before any write/test; legacy no-receipt behavior remains compatible.
- [ ] Source, installed bridge, served MCP manifest, and Launcher-facing runtime are correlated to exact SHAs/hashes; real live smoke tests prove expected routing and no canonical-root mutation.
- [ ] Measured productive parallel execution improves against a recorded baseline; no false success based only on launched windows, running tasks, or green CI.
- [ ] No destructive cleanup or source loss; canonical dirty work and unrelated handoffs remain preserved.

## Durable evidence references

- PR #200: https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/pull/200
- PR #201: https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/pull/201
- Main commit: https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/commit/2afb4d7dde0417386d7e553196c61553cf406ede
- Parallel worktree commit: https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/commit/6a74c64eb88d5d87a20998bc2f9f4539174a5dde
- Incident registry ID: `inc_f73d97e9392276d5267ac908`
- Active task: `work_aae16f93cbe83166fcdee012`
- Failed preflight operation: `op_2e90365d6cdd942ff30b7d3e`

**Update discipline:** append dated observations and exact evidence references to this file after each meaningful action. Keep hypotheses separate from verified facts. Do not close this incident until all acceptance gates above have evidence.


### 2027-01-02 08:35 UTC — installed-source provenance verified

- Read back durable job `job_69badb05fd94ef7d38e172d6` (started 01:25 UTC; terminal `succeeded`, exit code 0). Its output explicitly records `source_sha=2afb4d7dde0417386d7e553196c61553cf406ede`, matching the fresh current `origin/main` after PR #201.
- Same job: `clean_host_build=PASS`; candidate MCP acceptance PASS, version `3.39.0-native-thread-links`, 27 tools; canonical wrapper acceptance PASS; `tunnel_ready=PASS`; evidence directory `/home/dev/artifacts/codex-devcoveer-mcp/20270102T012550Z-install-current-runtime`.
- A fresh installed `mcp_manifest` readback reports the same version/tool count and bridge SHA-256 `6d2aab37abd8c74d768c4b0980032db8fee171e65e8eee2ea346addce4ac92a1`. This correlates source commit to installed build and current manifest; it does not yet verify task-specific worktree routing or simultaneous Launcher execution.
- Current capacity probe still reports 216,743,936 bytes free on the shared volume. The original task-keyed handoff preflight failure remains unretried; no cleanup was undertaken.
- Evidence: `job:job_69badb05fd94ef7d38e172d6`; `mcp_manifest:3.39.0-native-thread-links/6d2aab37abd8c74d768c4b0980032db8fee171e65e8eee2ea346addce4ac92a1`; `resources:free_bytes=216743936`.

### Current next action

Continue the existing `work_aae16f93cbe83166fcdee012` checkpoint and its task identity. Resolve the disk-capacity gate without touching dirty/unique user work; then stage its exact-base handoff using the same stable task key and verify the receipt. Implement and test the gateway path-binding criteria before attempting the two-task live concurrency smoke. Do not start a parallel clone of this work or create a replacement task key.


### 2027-01-02 08:47 UTC — implementation moved to a remote test branch

The 512 MiB Source Handoff preflight is a local workspace-allocation limit, not a reason to block all code work. A supported remote path is available: edit a separate GitHub branch and validate it with the repository's existing pull-request workflow (.github/workflows/tests.yml, Ubuntu 24.04, Python 3.12, full python -m pytest -q). No local Source Handoff or existing checkout was created, reclaimed, switched, or modified for this implementation.

- Feature branch: chatgpt/fix-managed-worktree-directops-routing-20270102
- PR #203: https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/pull/203
- PR state at this update: open, ready for review, not merged; GitHub reports mergeable=true.
- Head SHA: 4eefc1b8b5448ea2f0d4813d07d31f3836b7b605
- Base: main at 2afb4d7dde0417386d7e553196c61553cf406ede
- Files changed: runtime/native_managed_worktrees.py, runtime/direct_ops_gateway.py, runtime/direct_actions.py, tests/test_native_managed_worktrees.py, tests/test_direct_ops_gateway.py.

#### Implementation prepared (not yet CI-verified)

1. Added resolve_active_worktree: exact work_id + receipt owner/repository/branch/task identity + active state + registered Git worktree are required. No receipt falls back to legacy canonical-root behavior only if there is no generated worktree path or branch residue. Stale, malformed, non-active, missing, mismatched or unregistered receipts fail closed. The metadata lock is released before caller source edits/tests run.
2. Routed task-bound project probes and task-scoped project actions to the resolved physical worktree. Root-only lifecycle/source-handoff/incident/requirements operations remain on canonical root. Batch calls mixing the two scopes are rejected before execution.
3. Kept process-recovery/idempotency operation receipts on canonical root while the side effect runs in the task worktree (recovery_root split). Nested Direct Ops calls launched from run_tool inherit the same canonical project identity and task context.
4. Added manager tests for active resolution, genuine legacy fallback, receipt residue, ownership mismatch, lost Git registration and non-active state; gateway tests for project-probe/action routing, canonical recovery ledger, missing-receipt compatibility, stale receipt fail-closed and lifecycle root anchoring.

#### CI evidence

- GitHub Actions workflow run: 53274168129 (run #232), workflow Codex DevCoveer MCP Tests.
- Trigger: pull_request, head 4eefc1b8b5448ea2f0d4813d07d31f3836b7b605.
- Latest observed state at 08:47 UTC: in_progress; no pass/fail conclusion yet.
- Do not interpret PR mergeability or workflow start as test success.

#### Updated current blocker and next action

The local 512 MiB Source Handoff gate no longer blocks this implementation because the remote PR/CI path has been used. Keep the existing failed Source Handoff operation as preserved evidence; do not retry it or perform cleanup as a side effect of this code fix. The next step is to read run #232 to completion, correct any failures on this same feature branch, then review and merge only after tests pass. After merge, install/deploy exact main SHA and run a real two-work_id Launcher smoke proving distinct task-owned worktrees, concurrent writes/tests, correct receipts, and successful self-integration. The live smoke is not yet done.


### 2027-01-02 08:52 UTC — final candidate CI passed

- After adding an explicit regression for both `write_text` and `run_tool`, including a real two-repository Git fixture with distinct canonical/worktree HEADs, the PR branch advanced to `62038caf98a11fbed67d59e3d7770f694bbc71ac`.
- New full CI run #234, id `53274596818`, job `164982962137`: **success**.
- Exact pytest summary from the job log: `638 passed, 6 skipped, 1 warning in 24.63s`. The test step and dependency-install step both completed successfully.
- First pre-extra-test CI run #232 also passed: `637 passed, 6 skipped, 1 warning in 23.97s`.
- PR #203 branch comparison against exact main SHA `2afb4d7dde0417386d7e553196c61553cf406ede`: `ahead_by=6`, `behind_by=0`, merge base equals main. Changed files are the three runtime modules and two corresponding test modules.
- Code PR is ready for review and has passing current-head CI. Next action: squash-merge only with expected head SHA `62038caf98a11fbed67d59e3d7770f694bbc71ac`; then install the exact merged main revision and validate runtime routing before attempting live concurrency.
- Evidence: run `53274596818`; job `164982962137`; commit `62038caf98a11fbed67d59e3d7770f694bbc71ac`; compare `main:2afb4d7dde0417386d7e553196c61553cf406ede...chatgpt/fix-managed-worktree-directops-routing-20270102`.



### 2027-01-02 09:34 UTC — PR #203 deployed; live routing and parallel-write smoke

- **Release:** PR #203 is merged. Canonical `origin/main` is `5db0939f3106af0a89aa021fd004b04fb40e84c8` (merge commit). GitHub Actions run `53274596818` completed successfully for candidate `62038caf98a11fbed67d59e3d7770f694bbc71ac`: `638 passed, 6 skipped, 1 warning`.
- **Install:** deployment job `job_c01f8c5b80e4b3326ffc92a1` succeeded (exit 0) from exact merged main SHA. Evidence directory: `/home/dev/artifacts/codex-devcoveer-mcp/20270102T090143Z-install-current-runtime`. The bridge manifest version string remains `3.39.0-native-thread-links`; the bridge source itself was unchanged by PR #203. The three installed modules changed by this PR were verified against merged-main content by SHA-256: `direct_ops_gateway.py=ea4a6a59cab476c6638f027842009aa243d0cfa376bf7acc941f8c6c7b7d4ad7`, `direct_actions.py=02481aeece5be028a874f0bb2f74343c8ea03db940f94aed6a348435a5abee82`, `native_managed_worktrees.py=0858774976fb6681444a81edf78bf2fab09c508f7a6349298f44ae37a4f92940`.
- **Served runtime:** registered `codex-devserver-tunnel.service` restart operation `op_d3a22066376fbb06c9948da6` succeeded. Service is active (PID `4096725`, started 09:10:12 UTC); `http://127.0.0.1:18080/readyz` returned HTTP 200 with body `ready`. Fresh MCP manifest responds with 27 tools.
- **Task routing:** two separately checkpointed work IDs, `work_4cfab666a8089f34d425f652` and `work_8ff1a415a3b83e17ddb7f907`, each resolve to a different registered physical worktree and branch at the same main SHA `5db0939...`. `git_state` probes using each work ID returned its own exact checkout path; neither routed to canonical root.
- **Concurrent side effects:** task A write `op_a01aa349a9c20ccbf8a4161b` and task B write `op_292b0cfa9462e60d9f661be5` both succeeded in their own worktrees. Each file was read back for its exact SHA-256, then deleted with that SHA guard. Post-cleanup `git_state` for both worktrees reports clean, no staged/unstaged/untracked files.
- **Focused tests:** task B's full `tests/test_direct_ops_gateway.py` run `op_6a5ed03630b780a0a86fce5e` passed: `23 passed in 1.97s`. Task A's full `tests/test_native_managed_worktrees.py` run `op_f169206bc1c226cbe83bb833` had `34 passed, 7 failed`; the failures are lifecycle finish/cleanup assertions where `_in_use` returned `worktree_in_use`. A separate one-test reproduction on the incident worktree also hit this guarded finish result. This local test-runner interaction is **not** being called a routing regression, because task routing and writes passed and CI is green; it remains a concrete unresolved lifecycle-smoke item to diagnose. The lifecycle guard correctly preserves rather than force-removes the test worktree.
- **Canonical checkout preservation:** canonical checkout remains on `chatgpt/large-file-delete-hash-guard-20270101` at `ccd5d9ebe9c12125640b5deb9a1ef2ca999828f4`, with its prior tracked modifications and untracked evidence intact. No reset, clean, branch switch, broad staging, or unrelated worktree removal was performed.
- **Incident status:** remains OPEN. Do not conflate source merge + installed modules + healthy tunnel with complete incident closure. Remaining work: identify which PID/file descriptor triggers the local `_in_use` result during finish tests, verify safe self-integration after the original canonical checkout is clean, and measure productive parallel Launcher execution over a real task interval. Preserve all unrelated dirty/unique worktrees.


### 2027-01-02 09:41 UTC — post-merge live routing and lifecycle diagnosis

#### Runtime proof of task-owned execution

The merged routing change is installed from exact main SHA `5db0939f3106af0a89aa021fd004b04fb40e84c8`; the registered MCP tunnel is active/running after the restart. Two independent managed task worktrees were created from that same SHA:

- A: `work_aae16f93cbe83166fcdee012`, branch `chatgpt/devcoveer-codex-devcoveer-mcp-work_aae16f93cbe83166fcdee012`, path `/home/dev/.local/share/devcoveer/auth/codex/worktrees/devcoveer-managed/codex-devcoveer-mcp-work_aae16f93cbe83166fcdee012`.
- B: `work_51de3fdc9681c0ccd8357bfd`, branch `chatgpt/devcoveer-codex-devcoveer-mcp-work_51de3fdc9681c0ccd8357bfd`, path `/home/dev/.local/share/devcoveer/auth/codex/worktrees/devcoveer-managed/codex-devcoveer-mcp-work_51de3fdc9681c0ccd8357bfd`.

Actual live `project_probe.git_state` calls with each bound work_id returned the matching distinct physical `cwd`, distinct branch, and same base HEAD. Two simultaneous task-bound writes succeeded with separate durable operation receipts and different content SHA-256:

- A write operation `op_1ff3f5c72ae5a0086ab84e22`, SHA-256 `c72a04325626fa6d4a1dec0b87961f18e38ee1ebf270431043908ba5202ca580`.
- B write operation `op_945ed07a5410313fe16912e2`, SHA-256 `8f30f9321ebce86749e3444b326b868db650ba79d61ee7fd0db40877d526c725`.

The two task-specific focused routing/regression sets then ran concurrently in their separate worktrees and both passed:
- A job `job_0e64da2363df28b706981750`: **13 passed in 2.47s**.
- B job `job_53beeef54c664c30f67ba254`: **13 passed in 2.95s**.

Those 13 tests cover exact gateway project_probe/action routing, work_id ownership, stale/finished/missing receipt fail-closed, legacy no-receipt fallback, canonical lifecycle/recovery ledger placement, write_text and run_tool routing, and expected_head validation against the task checkout. This is live installed-runtime proof, not mocked dispatch.

After the smoke, only this session's marker files and its own temporary helper scripts were deleted with expected-SHA guards. Both A and B finished clean at main base SHA with empty staged/unstaged/untracked sets. The canonical checkout was re-read at the end and remains on branch `chatgpt/large-file-delete-hash-guard-20270101`, HEAD `ccd5d9ebe9c12125640b5deb9a1ef2ca999828f4`, tracked digest `46a0fa51b8c0bf18ba6e59ecb8abfc2138f06582e5cbbcd226a09aa0478df30d`; no canonical checkout content or branch was changed. Two earlier pre-existing smoke worktrees were inspected but not modified.

#### Remaining lifecycle defect found in full suite

Two full-suite test jobs were also run simultaneously from A and B. Each reported **633 passed, 7 failed, 4 skipped, 2 subtests passed**. All seven failures are in existing managed-worktree finish/retirement lifecycle tests; the blocker is `worktree_in_use`. A serial isolated reproduction of `test_create_merge_and_cleanup_same_owned_checkout` also fails, ruling out concurrency of the test processes as the sole cause.

The diagnostic isolated a real false positive in `native_managed_worktrees._in_use()`:
- It encountered PID `2587`, process `ssh-agent`, UID `1001`.
- `/proc/2587/status` identifies `ssh-agent`, Uid `1001`; cgroup is exactly `0::/user.slice/user-1001.slice/user@1001.service/app.slice/ssh-agent.service`; loginuid `1001`; sessionid `1`.
- The same-UID process intentionally hides `cwd`, `exe` and `fd` from same-UID peers; enumerating `/proc/2587/fd` returns `PermissionError(13, 'Permission denied')`.
- The instrumented scan found **no matching cwd or FD under the target worktree**, but the current conservative code returns `True` for every inaccessible FD directory. In a separate fresh temporary Git repo, `managed_worktree finish` successfully merged the feature into main (`state=integrated`, exact integrated HEAD was returned) and then remained blocked from retirement solely by this false-positive process scan.

This is not a Git conflict or writer lock. It is an overly broad process-scan classification. A narrow follow-up code change is proposed:
- PR #204: https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/pull/204
- Branch: `chatgpt/fix-managed-worktree-ssh-agent-proc-scan-20270102`
- Head: `973f97551af3f380e47c9e7e4655431c5da1c474`
- It skips only the exact current-user `ssh-agent` process when both `comm=ssh-agent` and the cgroup exactly matches `user@UID.service/app.slice/ssh-agent.service`. All other unreadable process/FD entries remain fail-closed. Added tests cover the exact positive case and negative lookalikes (wrong unit, wrong scope, wrong process name).
- Latest CI status at this note: not yet returned by GitHub; do not assume pass until the PR Actions run completes.

#### Close criteria still outstanding

- [x] Merged task-worktree route and focused CI passed.
- [x] Installed exact merged main and verified live task-bound routing of two distinct work_ids.
- [x] Concurrent independent task writes with separate operation receipts and distinct bytes.
- [x] Concurrent focused routing regressions passed in both separate worktrees (13/13 each).
- [x] Both A/B smoke worktrees returned clean after removal of only session-created files; canonical dirty checkout unchanged.
- [ ] Merge and deploy PR #204 only after its full CI passes.
- [ ] Repeat lifecycle finish/cleanup regression after deployment; prove real active process still blocks cleanup while the protected ssh-agent alone does not.
- [ ] Run a complete full pytest suite on the deployed version; target is no lifecycle failures.
- [ ] Confirm each task owner can self-integrate a clean branch into the shared target when permitted. Full live Launcher multi-task integration still requires a clean target checkout; the canonical target here is intentionally dirty and must not be reset or cleaned.
- [ ] Reconcile and remove/retire only the session-owned managed smoke worktree records when target-state and manager lifecycle prove it safe. Preserve the two other pre-existing lanes.
- [ ] Close incident only after all live lifecycle and integration gates pass.



### 2027-01-02 09:42 UTC — ssh-agent exclusion corrected and CI retriggered

- First PR #204 CI run #237 (`53279640995`) ran the full suite and reported `641 passed, 6 skipped, 1 failed`; the sole failure was the new positive test because my initial Python regex contained doubled backslashes. This was an implementation/test defect, not a pre-existing suite failure.
- Corrected the regex literal in commit `d20f8596d03fa324a97d33a2145613ba1e5b747a`; PR #204 current head is that exact SHA. Verified GitHub PR metadata reports it current, branch is three commits ahead and zero behind main.
- Fresh full Actions run #239 (`53279773511`) has started on the corrected head; current status is `in_progress`. Do not merge until this run returns success.
- The process-scan diagnosis is now independently reproduced: only PID 2587 has inaccessible procfs state; its readable metadata confirms comm `ssh-agent`, cgroup `0::/user.slice/user-1001.slice/user@1001.service/app.slice/ssh-agent.service`, UID/loginuid 1001, sessionid 1. Its cwd/exe/fd are PermissionDenied and no target worktree path matched before the manager reported `worktree_in_use`.
- After PR #204 CI success and merge/deploy, repeat the isolated create/commit/finish test and the active-checkout protection test. Full lifecycle suite must pass; preserve fail-closed behavior for all other process access errors.


### 2027-01-02 09:49 UTC — lifecycle fix merged, installed and exercised

- PR #204 was merged after its corrected full Actions workflow #241 (`53279898293`) completed successfully. Exact pytest summary: **642 passed, 6 skipped, 1 warning in 18.51s**. Merged main commit: `d23daa9a6a68d118a75c33afd190b2cfb233cceb`.
- Deployed exact main SHA `d23daa9a6a68d118a75c33afd190b2cfb233cceb` from task worktree A after fetching `origin/main` (fetch operation `op_80bf94efae87aa0c8668333a`). Installation job `job_3b7ca997b2cb7e31dfb065cf`, operation `op_e109c7dfee8c0fefc43caae8`, succeeded with exit 0. Candidate build PASS, 27-tool candidate MCP acceptance PASS, canonical wrapper acceptance PASS. `tunnel_restart=DEFERRED`.
- Installed on-disk files read back from Python:
  - `native_managed_worktrees.py`: SHA-256 `804850745662e936518851d9f64fda65960c7c7a72eb0ddbd8a2313e85b9ef97`; exact per-user ssh-agent exclusion and `resolve_active_worktree` are present.
  - `direct_ops_gateway.py`: SHA-256 `ea4a6a59cab476c6638f027842009aa243d0cfa376bf7acc941f8c6c7b7d4ad7`; task route and canonical recovery-root split are present.
  - `direct_actions.py`: SHA-256 `02481aeece5be028a874f0bb2f74343c8ea03db940f94aed6a348435a5abee82`; recovery-root separation present.
- The deployed module's live lifecycle integration was executed in a fresh temporary Git repository using the installed module path `/home/dev/.local/libexec/openai-codex-mcp/native_managed_worktrees.py`:
  - Two independent work_ids `work_aaaaaaaaaaaaaaaaaaaaaaaa` and `work_bbbbbbbbbbbbbbbbbbbbbbbb` got distinct branches/worktrees from the same base `155141f02022ceb4dfe13d6c0821326de3ea2c31`.
  - Each committed its own disjoint file.
  - A real child Python process with cwd inside A caused the first finish to return `blocked/worktree_in_use` after integration; the owned A worktree was preserved.
  - After that process exited, retry A finish returned `status=ok`, `merged=true`, `cleaned=true`.
  - B then independently finished into the now-updated target and returned `status=ok`, `merged=true`, `cleaned=true`.
  - Final assertions: both files on target, both worktrees removed, both temporary feature branches removed, target worktree clean. Job `job_8ad9045c246be9aee8c559d7`, operation `op_62bd0a35f8bfea9c07efa040`, exit 0.

#### Runtime restart remains deliberately deferred

The exact old Launcher job called out in the recovered work checkpoint, `60352f18-d0c1-4915-9773-e630dc9e4534`, appears in fleet activity as `model_status=done`, `execution=done`, `model_finished_at=2027-01-02T09:34:36.801Z`, `archived=true`. Its later reconciliation attempt expired before claim; the original task itself is already complete.

A different live Mayak job is currently still model-started: `211b87af-5efe-4e9e-bb10-668523067be2` (persistent goal `vk-afisha-recovery`, model_started_at `09:44:38Z`). The updated runtime is installed on disk but the MCP tunnel has **not** been restarted after PR #204, to avoid interrupting this unrelated active task. Re-check its terminal status before restarting the tunnel. Other newly claimed persistent-goal jobs are preloaded with future `scheduled_at` and have not yet been delivered.

#### Current verified status

- [x] PR #203 merged/deployed: task-bound Direct Ops routes to exact task-owned checkout; recovery/idempotency remains canonical.
- [x] Two independent live task work_ids route to distinct checkout paths and accept concurrent independent writes.
- [x] Focused route/fail-closed/legacy/recovery/expected_head tests passed concurrently: A 13/13, B 13/13.
- [x] PR #204 merged/deployed to disk with full CI 642 passed, 6 skipped.
- [x] Installed-code E2E proves real active process blocks retirement, then A/B branches self-integrate sequentially and clean their owned worktrees in a clean temporary target.
- [ ] Restart registered MCP tunnel only after the current Mayak active job is terminal; then read manifest/service/readiness and run a post-restart task-bound smoke.
- [ ] Run full deployed pytest suite via a clean task-owned checkout after restart; expected no previous 7 lifecycle failures.
- [ ] Retire the two real repository smoke receipts A/B only after the canonical repository target is back in a matching clean target-branch state. At present the canonical checkout remains intentionally dirty and on a different branch, so do not force cleanup or switch/reset it.
- [ ] Close the overall incident only after post-restart routing and lifecycle acceptance; PR #202 remains the durable incident record.

Evidence: PR #204 https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/pull/204; CI run #241 https://github.com/onedayonemasterpiece/codex-devcoveer-mcp/actions/runs/53279898293; main merge `d23daa9a6a68d118a75c33afd190b2cfb233cceb`; install job `job_3b7ca997b2cb7e31dfb065cf`; live lifecycle E2E job `job_8ad9045c246be9aee8c559d7`.

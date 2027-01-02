"""Managed parallel native worktrees: real local Git integration/retirement tests."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
import direct_actions as actions
import native_managed_worktrees as manager
from process_recovery import CONTEXT

REF_1 = "01a13f72-3423-7170-95c5-bee77e6a870d"
REF_2 = "01a13f73-3423-7170-95c5-bee77e6a870d"
WORK_REF_1 = "work_" + "a" * 24
WORK_REF_2 = "work_" + "b" * 24


def git(root: Path, *args: str, check: bool = True) -> str:
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    })
    result = subprocess.run(
        ["/usr/bin/git", "-C", str(root), *args],
        capture_output=True, text=True, env=env, timeout=30,
    )
    if check:
        assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch, request):
    worktrees = tmp_path / "managed-worktrees"
    metadata = tmp_path / "managed-records"
    monkeypatch.setattr(manager, "WORKTREE_ROOT", worktrees)
    monkeypatch.setattr(manager, "RECORD_ROOT", metadata)
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    (root / "a.txt").write_text("initial\n")
    git(root, "add", "a.txt")
    git(root, "commit", "-m", "Initial")
    remote = root.parent / "origin.git"
    subprocess.run(["/usr/bin/git", "init", "--bare", "--initial-branch=main", str(remote)],
                   check=True, capture_output=True, text=True)
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-u", "origin", "main")
    monkeypatch.setattr(manager, "read_native_thread", lambda ref, **_kwargs: {
        "status": "ok", "threadId": ref, "task": {"cwd": str(root)},
    })
    token = CONTEXT.set({"work_id": "work_" + hashlib.sha256(REF_1.encode()).hexdigest()[:24]})
    request.addfinalizer(lambda: CONTEXT.reset(token))
    return root


def perform(root: Path, mode: str, ref: str = REF_1, *, owner_work_id: str | None = None, **opts):
    owner = owner_work_id or (ref if ref.startswith("work_")
                              else "work_" + hashlib.sha256(ref.encode()).hexdigest()[:24])
    token = CONTEXT.set({"work_id": owner})
    try:
        return manager.managed_worktree(root, root.name,
                                        {"kind": "managed_worktree", "mode": mode,
                                         "task_ref": ref, **opts})
    finally:
        CONTEXT.reset(token)


def commit_change(worktree: Path, file: str, content: str) -> str:
    (worktree / file).write_text(content)
    git(worktree, "add", file)
    git(worktree, "commit", "-m", f"Test {file}")
    return git(worktree, "rev-parse", "HEAD")


def test_create_merge_and_cleanup_same_owned_checkout(repo):
    created = perform(repo, "create")
    assert created["status"] == "ok"
    worktree = Path(created["worktree"])
    assert worktree.is_dir()
    assert created["target_branch"] == "main"
    assert git(repo, "rev-parse", "HEAD") == created["base_sha"]
    assert perform(repo, "create")["reused"] is True
    head = commit_change(worktree, "added.txt", "new functionality\n")
    assert perform(repo, "status")["head"] == head
    done = perform(repo, "finish", expected_head=head)
    assert done["status"] == "ok"
    assert done["merged"] and done["cleaned"]
    assert (repo / "added.txt").read_text() == "new functionality\n"
    assert not worktree.exists()
    assert git(repo, "branch", "--list", created["branch"]) == ""
    assert perform(repo, "finish", expected_head=head)["already_finished"]



def test_remote_finish_requires_origin_main_ancestry_and_preserves_canonical_checkout(repo):
    created = perform(repo, "create", WORK_REF_1)
    worktree = Path(created["worktree"])
    feature_head = commit_change(worktree, "remote-landed.txt", "landed on remote main\\n")

    not_published = perform(repo, "remote_finish", WORK_REF_1, expected_head=feature_head)
    assert not_published["status"] == "blocked"
    assert not_published["blocker"] == "remote_not_integrated"
    assert worktree.is_dir()
    assert git(worktree, "rev-parse", "HEAD") == feature_head

    git(worktree, "push", "origin", f"HEAD:refs/heads/{created['branch']}")
    publisher = repo.parent / "publisher"
    subprocess.run(["/usr/bin/git", "clone", str(repo.parent / "origin.git"), str(publisher)],
                   check=True, capture_output=True, text=True)
    git(publisher, "config", "user.name", "Publisher")
    git(publisher, "config", "user.email", "publisher@example.invalid")
    git(publisher, "fetch", "origin")
    git(publisher, "merge", "--no-ff", f"origin/{created['branch']}",
        "-m", "Merge tested task branch")
    git(publisher, "push", "origin", "main")

    git(repo, "checkout", "-b", "unrelated-local-worker")
    (repo / "unrelated-local-edit.txt").write_text("preserve canonical work\\n")
    local_head = git(repo, "rev-parse", "HEAD")

    finished = perform(repo, "remote_finish", WORK_REF_1, expected_head=feature_head)
    assert finished["status"] == "ok" and finished["cleaned"] and finished["merged"], finished
    assert finished["integrated_head"] == git(publisher, "rev-parse", "origin/main")
    assert git(publisher, "merge-base", "--is-ancestor", feature_head, "origin/main") == ""
    assert git(repo, "rev-parse", "HEAD") == local_head
    assert git(repo, "branch", "--show-current") == "unrelated-local-worker"
    assert (repo / "unrelated-local-edit.txt").read_text() == "preserve canonical work\\n"
    assert not (repo / "remote-landed.txt").exists()
    assert not worktree.exists()
    assert git(repo, "branch", "--list", created["branch"]) == ""


def test_managed_worktree_schema_accepts_native_and_bound_work_ids():
    variant = next(
        item for item in actions._PROJECT_ACTION_SCHEMA["oneOf"]
        if item.get("properties", {}).get("kind", {}).get("const") == "managed_worktree"
    )
    validator = Draft202012Validator(variant)
    for ref in (REF_1, WORK_REF_1):
        validator.validate({"kind": "managed_worktree", "mode": "create", "task_ref": ref})
        validator.validate({"kind": "managed_worktree", "mode": "remote_finish",
                            "task_ref": ref, "expected_head": "a" * 40})


def test_bound_work_ids_support_parallel_task_branches(repo, monkeypatch):
    def native_session_must_not_be_used(*_args, **_kwargs):
        pytest.fail("a verified DevCoveer work_id must not require a Codex Native session")
    monkeypatch.setattr(manager, "read_native_thread", native_session_must_not_be_used)
    # The /proc scan is an environmental cleanup safeguard; keep this Git lifecycle regression deterministic.
    monkeypatch.setattr(manager, "_in_use", lambda _path: False)

    first = perform(repo, "create", WORK_REF_1)
    second = perform(repo, "create", WORK_REF_2)
    first_path, second_path = Path(first["worktree"]), Path(second["worktree"])
    assert first["branch"] != second["branch"]
    head1 = commit_change(first_path, "first-independent.txt", "first\n")
    head2 = commit_change(second_path, "second-independent.txt", "second\n")

    # Each task writes independently; only the short integration step is serialized.
    done1 = perform(repo, "finish", WORK_REF_1, expected_head=head1)
    done2 = perform(repo, "finish", WORK_REF_2, expected_head=head2)
    assert done1.get("merged") and done1.get("cleaned"), done1
    assert done2.get("merged") and done2.get("cleaned"), done2
    assert (repo / "first-independent.txt").read_text() == "first\n"
    assert (repo / "second-independent.txt").read_text() == "second\n"
    assert not first_path.exists() and not second_path.exists()


def test_bound_work_id_cannot_be_replaced_by_another_checkpoint(repo):
    with pytest.raises(actions.ProbeError, match="match the bound DevCoveer work_id"):
        perform(repo, "create", WORK_REF_1, owner_work_id=WORK_REF_2)
    assert not manager.WORKTREE_ROOT.exists() or not list(manager.WORKTREE_ROOT.iterdir())
    assert not manager.RECORD_ROOT.exists() or not list(manager.RECORD_ROOT.glob("*.json"))


def test_create_uses_fresh_remote_default_branch_not_feature_head(repo, tmp_path: Path):
    remote = repo.parent / "origin.git"
    publisher = repo.parent / "publisher"
    subprocess.run(["/usr/bin/git", "clone", str(remote), str(publisher)],
                   check=True, capture_output=True, text=True)
    git(publisher, "config", "user.name", "Publisher")
    git(publisher, "config", "user.email", "publisher@example.invalid")
    (publisher / "remote-only.txt").write_text("fresh canonical main\\n")
    git(publisher, "add", "remote-only.txt")
    git(publisher, "commit", "-m", "Advance canonical main")
    git(publisher, "push", "origin", "main")
    latest_main = git(publisher, "rev-parse", "HEAD")
    assert git(repo, "rev-parse", "refs/remotes/origin/main") != latest_main

    git(repo, "checkout", "-b", "feature/unrelated")
    feature_head = commit_change(repo, "feature-only.txt", "keep this branch\\n")
    (repo / "uncommitted.txt").write_text("preserve canonical checkout\\n")

    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    assert created["target_branch"] == "main"
    assert created["base_sha"] == latest_main
    assert git(worktree, "rev-parse", "HEAD") == latest_main
    assert git(repo, "rev-parse", "HEAD") == feature_head
    assert (repo / "uncommitted.txt").read_text() == "preserve canonical checkout\\n"
    assert perform(repo, "create")["reused"] is True


def test_create_rejects_unverified_or_cross_project_native_task(repo, monkeypatch):
    def missing_session(*_args, **_kwargs):
        raise ValueError("native session missing")
    monkeypatch.setattr(manager, "read_native_thread", missing_session)
    with pytest.raises(actions.ProbeError, match="native thread in this canonical project"):
        perform(repo, "create")
    assert not manager.WORKTREE_ROOT.exists() or not list(manager.WORKTREE_ROOT.iterdir())
    assert not manager.RECORD_ROOT.exists() or not list(manager.RECORD_ROOT.glob("*.json"))

    monkeypatch.setattr(manager, "read_native_thread", lambda ref, **_kwargs: {
        "status": "ok", "threadId": ref, "task": {"cwd": str(repo.parent / "another-project")},
    })
    with pytest.raises(actions.ProbeError, match="native thread in this canonical project"):
        perform(repo, "create")
    assert not manager.WORKTREE_ROOT.exists() or not list(manager.WORKTREE_ROOT.iterdir())



def test_receipt_cannot_be_reused_from_a_different_work_context(repo):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    other_owner = "work_" + "f" * 24
    token = CONTEXT.set({"work_id": other_owner})
    try:
        with pytest.raises(actions.ProbeError, match="ownership mismatch"):
            manager.managed_worktree(repo, repo.name, {
                "kind": "managed_worktree", "mode": "create", "task_ref": REF_1,
            })
    finally:
        CONTEXT.reset(token)
    assert worktree.is_dir()
    assert git(worktree, "rev-parse", "HEAD") == created["base_sha"]


def test_uncommitted_and_untracked_work_is_never_discarded(repo):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = git(worktree, "rev-parse", "HEAD")
    (worktree / "unfinished.txt").write_text("keep me")
    result = perform(repo, "finish", expected_head=head)
    assert result["status"] == "blocked"
    assert result["blocker"] == "uncommitted_or_untracked_work"
    assert worktree.joinpath("unfinished.txt").read_text() == "keep me"


def test_dirty_canonical_target_is_never_overwritten(repo):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = commit_change(worktree, "feature.txt", "parallel\n")
    (repo / "a.txt").write_text("current worker edits\n")
    result = perform(repo, "finish", expected_head=head)
    assert result["blocker"] == "target_checkout_dirty"
    assert worktree.exists()
    assert (repo / "a.txt").read_text() == "current worker edits\n"
    assert not (repo / "feature.txt").exists()


def test_diverged_nonconflicting_branches_merge_both_then_cleanup(repo):
    first = perform(repo, "create", REF_1)
    second = perform(repo, "create", REF_2)
    first_path, second_path = Path(first["worktree"]), Path(second["worktree"])
    head1 = commit_change(first_path, "first.txt", "first\n")
    head2 = commit_change(second_path, "second.txt", "second\n")
    assert perform(repo, "finish", REF_1, expected_head=head1)["cleaned"]
    second_done = perform(repo, "finish", REF_2, expected_head=head2)
    assert second_done["cleaned"] and second_done["merged"]
    assert (repo / "first.txt").is_file()
    assert (repo / "second.txt").is_file()
    assert not first_path.exists() and not second_path.exists()


def test_conflicting_merge_aborts_without_discarding_branch(repo):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = commit_change(worktree, "a.txt", "feature version\n")
    (repo / "a.txt").write_text("other author's version\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-m", "Parallel canonical update")
    old_target = git(repo, "rev-parse", "HEAD")
    result = perform(repo, "finish", expected_head=head)
    assert result["blocker"] == "merge_conflict_or_failure"
    assert worktree.exists()
    assert git(repo, "rev-parse", "HEAD") == old_target
    assert (repo / "a.txt").read_text() == "other author's version\n"
    assert git(repo, "status", "--porcelain") == ""
    assert git(worktree, "rev-parse", "HEAD") == head


def test_busy_worktree_retained_after_integration_until_safe(repo, monkeypatch):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = commit_change(worktree, "busy.txt", "owned\n")
    monkeypatch.setattr(manager, "_in_use", lambda _path: True)
    result = perform(repo, "finish", expected_head=head)
    assert result["blocker"] == "worktree_in_use"
    assert result["integrated"] is True
    assert worktree.exists()
    assert (repo / "busy.txt").exists()
    monkeypatch.setattr(manager, "_in_use", lambda _path: False)
    again = perform(repo, "finish", expected_head=head)
    assert again["cleaned"]
    assert not worktree.exists()


def test_head_drift_and_target_switch_protected(repo):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = commit_change(worktree, "drift.txt", "x\n")
    assert perform(repo, "finish", expected_head=created["base_sha"])["blocker"] == "expected_head_mismatch"
    git(repo, "checkout", "-b", "unrelated")
    assert perform(repo, "finish", expected_head=head)["blocker"] == "target_branch_changed"
    assert worktree.exists()


def test_unowned_worktree_remains_untouched(repo):
    outside = repo.parent / "another-existing-worktree"
    git(repo, "worktree", "add", "-b", "another", str(outside), "HEAD")
    created = perform(repo, "create")
    head = commit_change(Path(created["worktree"]), "done.txt", "ready\n")
    assert perform(repo, "finish", expected_head=head)["cleaned"]
    assert outside.is_dir()
    assert git(outside, "branch", "--show-current") == "another"


def test_task_id_validation_and_readonly_policy(repo):
    for ref in ("../other", "bad", "x" * 36):
        with pytest.raises(actions.ProbeError):
            perform(repo, "create", ref)
    assert manager.policy_prompt("read", REF_1) == ""
    instructions = manager.policy_prompt("write", REF_1)
    assert REF_1 in instructions
    assert "mode=remote_finish" in instructions
    assert "github_pr_create" in instructions and "github_pr_merge" in instructions
    assert "No force deletion" in instructions


def test_direct_project_action_schema_includes_typed_managed_operation():
    schema = Draft202012Validator(actions.PROJECT_ACTION_INPUT_SCHEMA)
    good = {"project": "street-story",
            "action": {"kind": "managed_worktree", "mode": "create", "task_ref": REF_1}}
    assert not list(schema.iter_errors(good))
    assert list(schema.iter_errors({"project": "street-story",
        "action": {**good["action"], "path": "/home/dev/projects/other"}}))
    assert list(schema.iter_errors({"project": "street-story",
        "action": {**good["action"], "task_ref": "../etc"}}))


def test_canonical_builder_emits_policy_and_runtime(tmp_path: Path):
    builder = ROOT / "scripts" / "build-clean-host-runtime.py"
    target = tmp_path / "bundle"
    result = subprocess.run([sys.executable, str(builder), str(target)],
                            capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stderr
    bridge = (target / "codex-chatgpt-bridge.py").read_text()
    assert (target / "native_managed_worktrees.py").is_file()
    assert "_managed_worktree_policy_prompt(access, thread_id)" in bridge
    assert "_managed_worktree_policy_prompt(resume_metadata.get" in bridge
    assert "do not create a clone, checkout copy" not in bridge
    assert "task-managed worktree" in bridge
    assert (target / "direct_actions.py").read_text().count("managed_worktree") >= 2


def test_ignored_untracked_database_blocks_removal(repo):
    (repo / ".gitignore").write_text("*.sqlite3\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-m", "Preserve ignored databases")
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = commit_change(worktree, "feature.txt", "ready\n")
    (worktree / "important.sqlite3").write_bytes(b"not reproducible")
    result = perform(repo, "finish", expected_head=head)
    assert result["blocker"] == "uncommitted_or_untracked_work"
    assert worktree.joinpath("important.sqlite3").read_bytes() == b"not reproducible"
    assert not (repo / "feature.txt").exists()


def test_integrated_cleanup_is_resumable_after_original_checkout_changes(repo, monkeypatch):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = commit_change(worktree, "landed.txt", "merged\n")
    monkeypatch.setattr(manager, "_in_use", lambda _path: True)
    first = perform(repo, "finish", expected_head=head)
    assert first["status"] == "blocked" and first["integrated"]
    (repo / "ongoing.txt").write_text("unrelated post-merge worker edit\n")
    monkeypatch.setattr(manager, "_in_use", lambda _path: False)
    finished = perform(repo, "finish", expected_head=head)
    assert finished["cleaned"]
    assert not worktree.exists()
    assert (repo / "ongoing.txt").read_text() == "unrelated post-merge worker edit\n"


def test_interrupted_after_worktree_removal_finishes_branch_retirement(repo, monkeypatch):
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = commit_change(worktree, "landed.txt", "merged\n")
    monkeypatch.setattr(manager, "_in_use", lambda _path: True)
    assert perform(repo, "finish", expected_head=head)["blocker"] == "worktree_in_use"
    git(repo, "worktree", "remove", str(worktree))
    assert not worktree.exists()
    monkeypatch.setattr(manager, "_in_use", lambda _path: False)
    finished = perform(repo, "finish", expected_head=head)
    assert finished["cleaned"] and finished["merged"]
    assert git(repo, "branch", "--list", created["branch"]) == ""


def test_creating_receipt_retries_same_existing_worktree(repo):
    created = perform(repo, "create")
    marker = next(manager.RECORD_ROOT.glob("*.json"))
    import json
    data = json.loads(marker.read_text())
    data["state"] = "creating"
    marker.write_text(json.dumps(data))
    reused = perform(repo, "create")
    assert reused["reused"] is True and reused["state"] == "active"
    assert len(list(manager.WORKTREE_ROOT.iterdir())) == 1


def test_create_rejects_adoption_expectations_before_side_effects(repo):
    for expectations in (
        {"expected_branch": "chatgpt/existing"},
        {"expected_head": "a" * 40},
    ):
        with pytest.raises(actions.ProbeError, match="create accepts task_ref only") as exc:
            perform(repo, "create", **expectations)
        assert exc.value.category == "invalid_input"
        assert exc.value.status == "denied"
        assert not manager.RECORD_ROOT.exists()
        assert not manager.WORKTREE_ROOT.exists()
        assert git(repo, "branch", "--list", "chatgpt/devcoveer-*") == ""
        registered = [
            line for line in git(repo, "worktree", "list", "--porcelain").splitlines()
            if line.startswith("worktree ")
        ]
        assert registered == [f"worktree {repo}"]


def test_secondary_agent_checkout_cannot_spawn_nested_owned_worktree(repo):
    other = repo.parent / "existing-agent"
    git(repo, "worktree", "add", "-b", "existing-agent-branch", str(other), "HEAD")
    assert other.is_dir()
    with pytest.raises(actions.ProbeError, match="secondary worktree"):
        manager.managed_worktree(other, other.name, {
            "kind": "managed_worktree", "mode": "create", "task_ref": REF_1,
        })
    assert other.is_dir()
    assert not manager.WORKTREE_ROOT.exists() or not list(manager.WORKTREE_ROOT.glob("*"))


@pytest.fixture
def preexisting_copy(repo, monkeypatch):
    """Simulate a Dot task that created its isolated checkout before binding."""
    parent = repo.parent / "projects"
    parent.mkdir()
    monkeypatch.setattr(manager, "ADOPT_ROOTS", (parent,))
    worktree = parent / "project-orphan-recovery-20261015"
    branch = "chatgpt/research-orphan-recovery-20261015"
    git(repo, "worktree", "add", "-b", branch, str(worktree), "HEAD")
    head = git(worktree, "rev-parse", "HEAD")
    return worktree, branch, head


def test_adopt_existing_clean_worktree_without_second_copy(repo, preexisting_copy):
    worktree, branch, head = preexisting_copy
    before = git(repo, "rev-parse", "HEAD")
    adopted = perform(repo, "adopt", worktree=str(worktree),
                      expected_branch=branch, expected_head=head)
    assert adopted["status"] == "ok" and adopted["adopted"] is True
    assert adopted["worktree"] == str(worktree)
    assert adopted["branch"] == branch
    assert adopted["head"] == head
    assert git(repo, "rev-parse", "HEAD") == before
    assert perform(repo, "status")["head"] == head
    assert perform(repo, "adopt", worktree=str(worktree),
                   expected_branch=branch, expected_head=head)["reused"]
    assert not any(manager.WORKTREE_ROOT.iterdir())
    assert git(worktree, "status", "--porcelain") == ""


def test_owned_lifecycle_with_symlinked_parent(repo, monkeypatch):
    physical = repo.parent / "physical-home"
    physical.mkdir()
    alias = repo.parent / "home-alias"
    alias.symlink_to(physical, target_is_directory=True)
    monkeypatch.setattr(manager, "WORKTREE_ROOT", alias / "worktrees" / "managed")
    monkeypatch.setattr(manager, "ADOPT_ROOTS", (alias / "worktrees",))
    created = perform(repo, "create")
    worktree = Path(created["worktree"])
    head = git(worktree, "rev-parse", "HEAD")
    assert perform(repo, "status")["head"] == head
    assert perform(repo, "adopt", worktree=str(worktree.resolve()),
                   expected_branch=created["branch"], expected_head=head)["reused"]
    assert len(git(repo, "worktree", "list", "--porcelain").split("worktree ")) == 3
    (worktree / "draft.txt").write_text("keep this draft")
    assert perform(repo, "finish", expected_head=head)["blocker"] == "uncommitted_or_untracked_work"
    updated = commit_change(worktree, "draft.txt", "finished draft")
    monkeypatch.chdir(worktree)
    assert manager._in_use(worktree)  # /proc stores the physical cwd, not the alias.
    monkeypatch.chdir(repo)
    assert perform(repo, "finish", expected_head=updated)["cleaned"]
    assert (repo / "draft.txt").read_text() == "finished draft"
    assert not worktree.exists()


def test_adopt_root_with_symlinked_parent(repo, preexisting_copy, monkeypatch):
    worktree, branch, head = preexisting_copy
    alias = repo.parent / "home-alias"
    alias.symlink_to(repo.parent, target_is_directory=True)
    monkeypatch.setattr(manager, "ADOPT_ROOTS", (alias / "projects",))
    assert perform(repo, "adopt", worktree=str(worktree),
                   expected_branch=branch, expected_head=head)["adopted"]
    assert perform(repo, "status")["head"] == head


def test_adopt_existing_dirty_worktree_preserves_data_until_commit(repo, preexisting_copy):
    worktree, branch, head = preexisting_copy
    (worktree / "unsaved-draft.txt").write_text("preserve changes")
    adopted = perform(repo, "adopt", worktree=str(worktree),
                      expected_branch=branch, expected_head=head)
    assert adopted["adopted"]
    fail = perform(repo, "finish", expected_head=head)
    assert fail["blocker"] == "uncommitted_or_untracked_work"
    assert worktree.joinpath("unsaved-draft.txt").read_text() == "preserve changes"
    committed_head = git(worktree, "rev-parse", "HEAD")
    assert committed_head == head


def test_adopted_worktree_integrates_and_retires_original_without_force(repo, preexisting_copy):
    worktree, branch, head = preexisting_copy
    perform(repo, "adopt", worktree=str(worktree),
            expected_branch=branch, expected_head=head)
    updated = commit_change(worktree, "recovered.txt", "recovered product source\\n")
    before = git(repo, "rev-parse", "HEAD")
    assert before == head
    result = perform(repo, "finish", expected_head=updated)
    assert result["status"] == "ok" and result["cleaned"]
    assert (repo / "recovered.txt").read_text() == "recovered product source\\n"
    assert not worktree.exists()
    assert git(repo, "branch", "--list", branch) == ""
    assert perform(repo, "finish", expected_head=updated)["already_finished"]


def test_adopt_does_not_merge_into_dirty_original(repo, preexisting_copy):
    worktree, branch, head = preexisting_copy
    (repo / "a.txt").write_text("other agent is editing\\n")
    result = perform(repo, "adopt", worktree=str(worktree),
                     expected_branch=branch, expected_head=head)
    assert result["adopted"] and result["target_dirty"]
    commit = commit_change(worktree, "feature.txt", "feature\\n")
    blocked = perform(repo, "finish", expected_head=commit)
    assert blocked["blocker"] == "target_checkout_dirty"
    assert (repo / "a.txt").read_text() == "other agent is editing\\n"
    assert worktree.exists() and not (repo / "feature.txt").exists()


def test_adopt_rejects_wrong_branch_head_or_unregistered_path(repo, preexisting_copy):
    worktree, branch, head = preexisting_copy
    for args in (
        {"worktree": str(worktree), "expected_branch": branch, "expected_head": "a"*40},
        {"worktree": str(worktree), "expected_branch": "chatgpt/other", "expected_head": head},
        {"worktree": str(repo), "expected_branch": branch, "expected_head": head},
        {"worktree": str(repo.parent / "another"), "expected_branch": branch, "expected_head": head},
        {"worktree": "/tmp/nope", "expected_branch": branch, "expected_head": head},
    ):
        with pytest.raises(actions.ProbeError):
            perform(repo, "adopt", **args)
    assert not any(manager.RECORD_ROOT.glob("*.json"))
    assert worktree.is_dir()


def test_adopt_is_bound_to_one_exact_native_task(repo, preexisting_copy):
    worktree, branch, head = preexisting_copy
    perform(repo, "adopt", REF_1, worktree=str(worktree),
            expected_branch=branch, expected_head=head)
    with pytest.raises(actions.ProbeError, match="another task"):
        perform(repo, "adopt", REF_2, worktree=str(worktree),
                expected_branch=branch, expected_head=head)
    assert worktree.exists()
    assert perform(repo, "status", REF_1)["worktree"] == str(worktree)


def test_adopted_worktree_waits_for_running_process_before_merge(repo, preexisting_copy, monkeypatch):
    worktree, branch, head = preexisting_copy
    perform(repo, "adopt", worktree=str(worktree),
            expected_branch=branch, expected_head=head)
    commit = commit_change(worktree, "feature.txt", "ready\\n")
    monkeypatch.setattr(manager, "_in_use", lambda _path: True)
    blocked = perform(repo, "finish", expected_head=commit)
    assert blocked["blocker"] == "worktree_in_use"
    assert not (repo / "feature.txt").exists()
    assert worktree.exists()
    monkeypatch.setattr(manager, "_in_use", lambda _path: False)
    assert perform(repo, "finish", expected_head=commit)["cleaned"]


def test_schema_advertises_adopt_without_broad_shell_surface():
    validator = Draft202012Validator(actions.PROJECT_ACTION_INPUT_SCHEMA)
    valid = {"project": "street-story", "action": {
        "kind": "managed_worktree", "mode": "adopt", "task_ref": REF_1,
        "worktree": "/home/dev/projects/street-story-research-orphan-recovery-20261015",
        "expected_branch": "chatgpt/research-orphan-recovery-20261015",
        "expected_head": "a"*40,
    }}
    assert not list(validator.iter_errors(valid))
    assert list(validator.iter_errors({"project": "street-story", "action": {
        **valid["action"], "command": "rm -rf /"}}))


def test_typed_gateway_adopts_and_finishes_feature_sha_distinct_from_original(repo, preexisting_copy, monkeypatch):
    """Regression: canonical HEAD and the feature checkout's expected_head differ."""
    import json
    # This test covers typed gateway routing and cleanup; real process liveness is
    # covered by the dedicated busy-worktree tests and live lifecycle smoke.
    monkeypatch.setattr(manager, "_in_use", lambda _path: False)
    worktree, branch, baseline = preexisting_copy
    feature_sha = commit_change(worktree, "isolation.txt", "kept separate\\n")
    assert feature_sha != git(repo, "rev-parse", "HEAD")
    cfg = repo.parent / "direct-config.json"
    cfg.write_text(json.dumps({
        "version": 1,
        "projects": {repo.name: {
            "github_repo": "test/repo", "remotes": {"origin": "test/repo"},
            "services": {}, "logs": {}, "roots": {"source": str(repo)},
            "health": {}, "runtimes": {}, "runtime_files": {},
            "config_presence": {}, "project_actions": {},
        }}
    }))
    adopt = asyncio.run(actions._run_project_action_inner(
        str(repo), repo.name,
        {"kind": "managed_worktree", "mode": "adopt",
         "task_ref": REF_1, "worktree": str(worktree),
         "expected_branch": branch, "expected_head": feature_sha},
        config_path=cfg,
    ))
    assert adopt["status"] == "ok" and adopt["adopted"]
    assert adopt["head"] == feature_sha
    assert not (repo / "isolation.txt").exists()
    finished = asyncio.run(actions._run_project_action_inner(
        str(repo), repo.name,
        {"kind": "managed_worktree", "mode": "finish",
         "task_ref": REF_1, "expected_head": feature_sha},
        config_path=cfg,
    ))
    assert finished["status"] == "ok" and finished["cleaned"], finished
    assert (repo / "isolation.txt").is_file()
    assert not worktree.exists()


def test_other_typed_actions_still_guard_canonical_head(repo):
    other_head = "a" * 40
    with pytest.raises(actions.ProbeError, match="does not match expected checkpoint"):
        asyncio.run(actions._guard_expected_head(
            repo, {"kind": "write_text", "expected_head": other_head}
        ))
    assert asyncio.run(actions._guard_expected_head(
        repo, {"kind": "managed_worktree", "mode": "finish",
               "expected_head": other_head}
    )) is None


def test_resolve_active_worktree_returns_exact_owned_checkout(repo):
    created = perform(repo, "create", WORK_REF_1)
    resolved = manager.resolve_active_worktree(repo, repo.name, WORK_REF_1)
    assert resolved == str(Path(created["worktree"]).resolve())
    assert Path(resolved).is_dir()
    assert git(resolved, "branch", "--show-current") == created["branch"]
    assert git(repo, "rev-parse", "HEAD") == created["base_sha"]


def test_resolve_active_worktree_uses_legacy_root_only_without_receipt(repo):
    assert manager.resolve_active_worktree(repo, repo.name, WORK_REF_1) is None


def test_resolve_active_worktree_fails_closed_when_receipt_is_missing_but_path_remains(repo):
    created = perform(repo, "create", WORK_REF_1)
    marker = next(manager.RECORD_ROOT.glob("*.json"))
    marker.unlink()
    with pytest.raises(actions.ProbeError, match="without its ownership receipt"):
        manager.resolve_active_worktree(repo, repo.name, WORK_REF_1)
    assert Path(created["worktree"]).is_dir()


def test_resolve_active_worktree_fails_closed_on_owner_mismatch(repo):
    perform(repo, "create", WORK_REF_1)
    marker = next(manager.RECORD_ROOT.glob("*.json"))
    record = manager._load(marker)
    record["owner_work_id"] = WORK_REF_2
    manager._save(marker, record)
    with pytest.raises(actions.ProbeError, match="ownership mismatch"):
        manager.resolve_active_worktree(repo, repo.name, WORK_REF_1)


def test_resolve_active_worktree_fails_closed_when_git_registration_is_lost(repo, monkeypatch):
    perform(repo, "create", WORK_REF_1)
    monkeypatch.setattr(manager, "_registered", lambda _root, _worktree: False)
    with pytest.raises(actions.ProbeError, match="no longer registered"):
        manager.resolve_active_worktree(repo, repo.name, WORK_REF_1)


def test_resolve_active_worktree_fails_closed_for_nonactive_receipt(repo):
    perform(repo, "create", WORK_REF_1)
    marker = next(manager.RECORD_ROOT.glob("*.json"))
    record = manager._load(marker)
    record["state"] = "finished"
    manager._save(marker, record)
    with pytest.raises(actions.ProbeError, match="not in the active state"):
        manager.resolve_active_worktree(repo, repo.name, WORK_REF_1)


def test_transport_process_skips_only_exact_per_user_ssh_agent_unit(tmp_path: Path):
    proc = tmp_path / "2587"
    proc.mkdir()
    (proc / "comm").write_text("ssh-agent\n", encoding="utf-8")
    (proc / "cgroup").write_text(
        f"0::/user.slice/user-{os.getuid()}.slice/"
        f"user@{os.getuid()}.service/app.slice/ssh-agent.service\n",
        encoding="utf-8",
    )
    assert manager._transport_process(proc, os.getuid()) is True


@pytest.mark.parametrize(
    "name,group",
    [
        (
            "ssh-agent",
            "0::/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/other.service",
        ),
        (
            "ssh-agent",
            "0::/user.slice/user-{uid}.slice/session-1.scope",
        ),
        (
            "python",
            "0::/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/ssh-agent.service",
        ),
    ],
)
def test_transport_process_does_not_skip_other_processes_or_units(
    tmp_path: Path, name: str, group: str,
):
    proc = tmp_path / "2588"
    proc.mkdir()
    (proc / "comm").write_text(name + "\n", encoding="utf-8")
    (proc / "cgroup").write_text(
        group.format(uid=os.getuid()) + "\n", encoding="utf-8",
    )
    assert manager._transport_process(proc, os.getuid()) is False

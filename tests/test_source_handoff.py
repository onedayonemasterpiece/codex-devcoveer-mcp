from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from runtime.source_handoff import (
    SourceHandoffError,
    cleanup_source_handoff,
    gc_source_handoffs,
    list_source_handoffs,
    migrate_source_handoff,
    resolve_source_handoff,
    stage_source_handoff,
)


def git(cwd: Path, *args: str, input_bytes: bytes | None = None, check: bool = True) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and completed.returncode != 0:
        raise AssertionError(completed.stderr.decode("utf-8", errors="replace"))
    return completed.stdout


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.email", "tests@example.invalid")
    git(repo, "config", "user.name", "Source Handoff Tests")
    (repo / "keep.txt").write_text("keep\n", encoding="utf-8")
    (repo / "change.txt").write_text("old\n", encoding="utf-8")
    (repo / "delete.txt").write_text("remove me\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    return repo, base


def build_patch(repo: Path, base: str) -> bytes:
    (repo / "change.txt").write_text("new\n", encoding="utf-8")
    (repo / "added.txt").write_text("added\n", encoding="utf-8")
    (repo / "delete.txt").unlink()
    git(repo, "add", "-A")
    patch = git(repo, "diff", "--cached", "--binary", base)
    git(repo, "reset", "--hard", base)
    return patch


def stage(repo: Path, base: str, patch: bytes, root: Path):
    return stage_source_handoff(
        repo,
        "example-project",
        base,
        patch,
        hashlib.sha256(patch).hexdigest(),
        root=root,
    )


def test_stage_materializes_patch_without_touching_canonical_or_persisting_patch(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    patch = build_patch(repo, base)
    root = tmp_path / "handoffs"

    result = stage(repo, base, patch, root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)

    assert (repo / "change.txt").read_text() == "old\n"
    assert not (repo / "added.txt").exists()
    assert (repo / "delete.txt").exists()

    assert (workspace / "change.txt").read_text() == "new\n"
    assert (workspace / "added.txt").read_text() == "added\n"
    assert not (workspace / "delete.txt").exists()
    assert sorted(result["changedFiles"]) == ["added.txt", "change.txt", "delete.txt"]
    quiet = subprocess.run(["git", "-C", str(workspace), "diff", "--cached", "--quiet", base])
    assert quiet.returncode == 1

    handoff_dir = root / result["handoffId"]
    assert not (handoff_dir / ".venv").exists()
    assert sorted(p.name for p in handoff_dir.iterdir()) == ["meta.json", "worktree"]
    assert not any(p.suffix in {".patch", ".zip", ".tar", ".gz"} for p in handoff_dir.rglob("*"))

    meta = json.loads((handoff_dir / "meta.json").read_text())
    assert meta["baseSha"] == base
    assert meta["patchSha256"] == hashlib.sha256(patch).hexdigest()


def test_checksum_mismatch_fails_without_leak(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    patch = build_patch(repo, base)
    root = tmp_path / "handoffs"
    with pytest.raises(SourceHandoffError, match="sha256 mismatch"):
        stage_source_handoff(repo, "example-project", base, patch, "0" * 64, root=root)
    assert not root.exists() or list(root.iterdir()) == []
    assert len(git(repo, "worktree", "list", "--porcelain").split(b"worktree ")) == 2


def test_unknown_base_fails(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    patch = build_patch(repo, base)
    root = tmp_path / "handoffs"
    with pytest.raises(SourceHandoffError, match="base commit"):
        stage_source_handoff(
            repo,
            "example-project",
            "f" * 40,
            patch,
            hashlib.sha256(patch).hexdigest(),
            root=root,
        )


def test_malformed_patch_is_cleaned_up(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    patch = b"not a git patch\n"
    with pytest.raises(SourceHandoffError):
        stage(repo, base, patch, root)
    assert list(root.iterdir()) == []
    listing = git(repo, "worktree", "list", "--porcelain").decode()
    assert str(root) not in listing


def test_same_input_is_idempotent_and_keeps_existing_workspace(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    patch = build_patch(repo, base)
    root = tmp_path / "handoffs"
    first = stage(repo, base, patch, root)
    workspace = resolve_source_handoff(first["handoffId"], root=root)
    (workspace / "opencode-note.txt").write_text("keep this\n", encoding="utf-8")

    second = stage(repo, base, patch, root)
    assert second["handoffId"] == first["handoffId"]
    assert second["reused"] is True
    assert (workspace / "opencode-note.txt").read_text() == "keep this\n"


def test_launcher_workspace_key_scopes_empty_handoffs_and_replays_dirty_state(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    empty_sha = hashlib.sha256(b"").hexdigest()

    first = stage_source_handoff(
        repo, "example-project", base, "", empty_sha,
        root=root, workspace_key="launcher-request-A",
    )
    second = stage_source_handoff(
        repo, "example-project", base, "", empty_sha,
        root=root, workspace_key="launcher-request-B",
    )
    assert first["handoffId"] != second["handoffId"]
    assert first["project"] != second["project"]

    workspace_a = resolve_source_handoff(first["handoffId"], root=root)
    workspace_b = resolve_source_handoff(second["handoffId"], root=root)
    assert git(workspace_a, "rev-parse", "HEAD").decode().strip() == base
    assert git(workspace_b, "rev-parse", "HEAD").decode().strip() == base
    assert git(workspace_a, "status", "--porcelain", "--untracked-files=all") == b""
    assert git(workspace_b, "status", "--porcelain", "--untracked-files=all") == b""

    meta = json.loads((root / first["handoffId"] / "meta.json").read_text())
    assert meta["workspaceKeySha256"] == hashlib.sha256(b"launcher-request-A").hexdigest()
    assert "workspaceKey" not in meta
    assert "launcher-request-A" not in json.dumps(meta)

    (workspace_a / "in-progress.txt").write_text("preserve this edit\n", encoding="utf-8")
    replay = stage_source_handoff(
        repo, "example-project", base, "", empty_sha,
        root=root, workspace_key="launcher-request-A",
    )
    assert replay["handoffId"] == first["handoffId"]
    assert replay["project"] == first["project"]
    assert replay["reused"] is True
    assert (workspace_a / "in-progress.txt").read_text(encoding="utf-8") == "preserve this edit\n"
    assert git(workspace_b, "status", "--porcelain", "--untracked-files=all") == b""

    git(repo, "commit", "--allow-empty", "-m", "different base")
    different_base = git(repo, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(SourceHandoffError, match="workspace key collision: base SHA mismatch"):
        stage_source_handoff(
            repo, "example-project", different_base, "", empty_sha,
            root=root, workspace_key="launcher-request-A",
        )

    other_patch = b"different patch bytes"
    with pytest.raises(SourceHandoffError, match="workspace key collision: patch SHA mismatch"):
        stage_source_handoff(
            repo, "example-project", base, other_patch,
            hashlib.sha256(other_patch).hexdigest(),
            root=root, workspace_key="launcher-request-A",
        )
    assert (workspace_a / "in-progress.txt").read_text(encoding="utf-8") == "preserve this edit\n"
    assert git(workspace_b, "status", "--porcelain", "--untracked-files=all") == b""

    for invalid_key in ("", "   ", "x" * 129, "\x00"):
        with pytest.raises(SourceHandoffError, match="invalid workspace key"):
            stage_source_handoff(
                repo, "example-project", base, "", empty_sha,
                root=root, workspace_key=invalid_key,
            )


def test_omitting_workspace_key_preserves_legacy_deterministic_identity(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    empty_sha = hashlib.sha256(b"").hexdigest()
    result = stage_source_handoff(repo, "example-project", base, "", empty_sha, root=root)

    expected = hashlib.sha256(
        f"example-project\0{base}\0{empty_sha}".encode("utf-8")
    ).hexdigest()
    assert result["handoffId"] == f"src_{expected[:24]}"
    meta = json.loads((root / result["handoffId"] / "meta.json").read_text())
    assert "workspaceKeySha256" not in meta


def test_cleanup_removes_only_clean_referenced_worktree_without_force(tmp_path: Path, monkeypatch) -> None:
    import runtime.source_handoff as sh

    repo, base = make_repo(tmp_path)
    patch = build_patch(repo, base)
    root = tmp_path / "handoffs"
    result = stage(repo, base, patch, root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)

    git(workspace, "config", "user.email", "tests@example.invalid")
    git(workspace, "config", "user.name", "Source Handoff Tests")
    git(workspace, "commit", "-m", "accept patch")
    git(workspace, "branch", "accepted-handoff", "HEAD")

    inventory = list_source_handoffs(repo, root=root)
    row = next(item for item in inventory["handoffs"] if item["handoffId"] == result["handoffId"])
    assert row["cleanupSafe"] is True

    original_remove = sh._remove_worktree
    force_values = []

    def record_remove(project_root: Path, target: Path, *, force: bool = True):
        force_values.append(force)
        return original_remove(project_root, target, force=force)

    monkeypatch.setattr(sh, "_remove_worktree", record_remove)
    removed = cleanup_source_handoff(
        result["handoffId"], root=root, project_root=repo, project_id="example-project"
    )
    assert removed == {"handoffId": result["handoffId"], "removed": True}
    assert force_values == [False]
    assert not workspace.exists()
    assert not (root / result["handoffId"]).exists()
    assert str(workspace) not in git(repo, "worktree", "list", "--porcelain").decode()

    again = cleanup_source_handoff(
        result["handoffId"], root=root, project_root=repo, project_id="example-project"
    )
    assert again["removed"] is False


def test_cleanup_refuses_dirty_handoff_and_preserves_unique_changes(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    empty_sha = hashlib.sha256(b"").hexdigest()
    result = stage_source_handoff(repo, "example-project", base, "", empty_sha, root=root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)
    note = workspace / "untracked-work.txt"
    note.write_text("keep this work\n", encoding="utf-8")

    with pytest.raises(SourceHandoffError, match="cleanup refused: unique_changes") as caught:
        cleanup_source_handoff(result["handoffId"], root=root)

    assert caught.value.recovery_details["phase"] == "cleanup_preflight"
    assert caught.value.recovery_details["side_effects_started"] is False
    assert caught.value.recovery_details["outcome"] == "failed"
    assert note.read_text(encoding="utf-8") == "keep this work\n"
    assert workspace.is_dir()
    assert str(workspace) in git(repo, "worktree", "list", "--porcelain").decode()


def test_cleanup_refuses_active_handoff(tmp_path: Path, monkeypatch) -> None:
    import runtime.source_handoff as sh

    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    empty_sha = hashlib.sha256(b"").hexdigest()
    result = stage_source_handoff(repo, "example-project", base, "", empty_sha, root=root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)
    monkeypatch.setattr(sh, "_process_targets", lambda: ([str(workspace)], True))

    with pytest.raises(SourceHandoffError, match="cleanup refused: active") as caught:
        cleanup_source_handoff(result["handoffId"], root=root)

    assert caught.value.recovery_details["side_effects_started"] is False
    assert workspace.is_dir()
    assert git(workspace, "status", "--porcelain", "--untracked-files=all") == b""


def test_cleanup_refuses_when_process_scan_is_incomplete(tmp_path: Path, monkeypatch) -> None:
    import runtime.source_handoff as sh

    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    empty_sha = hashlib.sha256(b"").hexdigest()
    result = stage_source_handoff(repo, "example-project", base, "", empty_sha, root=root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)
    monkeypatch.setattr(sh, "_process_targets", lambda: ([], False))

    with pytest.raises(SourceHandoffError, match="cleanup refused: process_scan_incomplete"):
        cleanup_source_handoff(result["handoffId"], root=root)

    assert workspace.is_dir()
    assert git(workspace, "status", "--porcelain", "--untracked-files=all") == b""


def test_cleanup_refuses_handoff_from_another_project(tmp_path: Path) -> None:
    owner_root = tmp_path / "owner"
    other_root = tmp_path / "other"
    owner_root.mkdir()
    other_root.mkdir()
    owner_repo, base = make_repo(owner_root)
    other_repo, _ = make_repo(other_root)
    root = tmp_path / "handoffs"
    empty_sha = hashlib.sha256(b"").hexdigest()
    result = stage_source_handoff(owner_repo, "owner-project", base, "", empty_sha, root=root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)

    with pytest.raises(SourceHandoffError, match="belongs to a different project or repository") as caught:
        cleanup_source_handoff(
            result["handoffId"], root=root, project_root=other_repo, project_id="other-project"
        )

    assert caught.value.recovery_details["side_effects_started"] is False
    assert workspace.is_dir()
    assert git(workspace, "status", "--porcelain", "--untracked-files=all") == b""


def test_invalid_handoff_id_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "handoffs"
    with pytest.raises(SourceHandoffError, match="invalid source handoff id"):
        resolve_source_handoff("../escape", root=root)
    with pytest.raises(SourceHandoffError, match="invalid source handoff id"):
        cleanup_source_handoff("/tmp/anything", root=root)



def test_lifecycle_inventory_keeps_dirty_subsumed_as_review_only(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    patch = build_patch(repo, base)
    result = stage(repo, base, patch, root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)

    before = list_source_handoffs(repo, root=root)
    row = next(item for item in before["handoffs"] if item["handoffId"] == result["handoffId"])
    assert row["cleanupSafe"] is False
    assert row["cleanupReason"] == "unique_changes"

    git(repo, "apply", "--index", "-", input_bytes=patch)
    git(repo, "commit", "-m", "accept patch")
    after = list_source_handoffs(repo, root=root)
    row = next(item for item in after["handoffs"] if item["handoffId"] == result["handoffId"])
    assert row["changesSubsumed"] is True
    assert row["cleanupSafe"] is False
    assert row["cleanupReason"] == "changes_subsumed_review"

    swept = gc_source_handoffs(repo, root=root, older_than_seconds=0, max_remove=8)
    assert result["handoffId"] not in swept["removed"]
    assert workspace.exists()


def test_lifecycle_clean_referenced_head_is_safe(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    patch = build_patch(repo, base)
    result = stage(repo, base, patch, root)
    workspace = resolve_source_handoff(result["handoffId"], root=root)
    git(workspace, "commit", "-m", "handoff commit")
    head = git(workspace, "rev-parse", "HEAD").decode().strip()
    git(repo, "branch", "saved-handoff", head)

    inventory = list_source_handoffs(repo, root=root)
    row = next(item for item in inventory["handoffs"] if item["handoffId"] == result["handoffId"])
    assert row["clean"] is True
    assert row["headReferenced"] is True
    assert row["cleanupSafe"] is True
    assert row["cleanupReason"] == "clean_head_referenced"


def test_cleanup_survives_original_staging_worktree_removal(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "--detach", str(linked), base)
    root = tmp_path / "handoffs"
    patch = build_patch(repo, base)
    digest = hashlib.sha256(patch).hexdigest()
    result = stage_source_handoff(
        linked, "proj", base, patch.decode("utf-8"), digest, root=root
    )
    workspace = resolve_source_handoff(result["handoffId"], root=root)
    git(repo, "worktree", "remove", "--force", str(linked))

    git(workspace, "config", "user.name", "Source Handoff Tests")
    git(workspace, "config", "user.email", "tests@example.invalid")
    git(workspace, "commit", "-m", "accept handoff changes")
    accepted_head = git(workspace, "rev-parse", "HEAD").decode().strip()
    git(repo, "branch", "accepted-after-source-removal", accepted_head)

    removed = cleanup_source_handoff(
        result["handoffId"], root=root, project_root=repo, project_id="proj"
    )
    assert removed["removed"] is True
    assert not workspace.exists()


def test_stage_opportunistically_sweeps_only_safe_handoffs(tmp_path: Path, monkeypatch) -> None:
    import runtime.source_handoff as sh

    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    first_patch = build_patch(repo, base)
    first = stage(repo, base, first_patch, root)
    first_workspace = resolve_source_handoff(first["handoffId"], root=root)
    git(first_workspace, "commit", "-m", "accept first")
    first_head = git(first_workspace, "rev-parse", "HEAD").decode().strip()
    git(repo, "branch", "saved-first", first_head)

    monkeypatch.setattr(sh, "AUTO_GC_TRIGGER_COUNT", 1)
    monkeypatch.setattr(sh, "AUTO_GC_STALE_SECONDS", 0)

    current = base
    (repo / "change.txt").write_text("second\n", encoding="utf-8")
    second_patch = git(repo, "diff", "--binary", current)
    git(repo, "checkout", "--", "change.txt")
    second = stage(repo, current, second_patch, root)
    assert first["handoffId"] in second["autoCleanup"]["removed"]
    assert (root / second["handoffId"]).is_dir()



def test_requirements_contract_cannot_be_staged_through_source_handoff(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    contract = repo / ".devcoveer" / "requirements.json"
    contract.parent.mkdir()
    contract.write_text('{"schema_version":1,"project":"demo","requirements":[{"id":"CORE-001","statement":"preserve"}]}\n', encoding="utf-8")
    git(repo, "add", ".devcoveer/requirements.json")
    patch = git(repo, "diff", "--cached", "--binary", base)
    git(repo, "reset", "--hard", base)

    with pytest.raises(SourceHandoffError, match="requirements contract changes are not accepted"):
        stage(repo, base, patch, tmp_path / "handoffs")


def test_preflight_failure_reports_no_side_effects(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    patch = b"invalid-but-hash-pinned"
    with pytest.raises(SourceHandoffError, match="patch sha256 mismatch") as caught:
        stage_source_handoff(repo, "example-project", base, patch, "0" * 64, root=root)

    assert caught.value.recovery_details == {
        "phase": "preflight",
        "side_effects_started": False,
        "rollback_verified": True,
        "collateral_effects_verified": True,
        "residual_state": {},
        "outcome": "failed",
    }
    assert not root.exists()
    assert len(git(repo, "worktree", "list", "--porcelain").split(b"worktree ")) == 2


def test_partial_stage_failure_is_failed_only_after_verified_rollback(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    patch = b"not a git patch\n"

    with pytest.raises(SourceHandoffError, match="patch") as caught:
        stage(repo, base, patch, root)

    details = caught.value.recovery_details
    assert details["phase"] == "rollback"
    assert details["side_effects_started"] is True
    assert details["rollback_verified"] is True
    assert details["collateral_effects_verified"] is True
    assert details["residual_state"] == {}
    assert details["outcome"] == "failed"
    assert len(git(repo, "worktree", "list", "--porcelain").split(b"worktree ")) == 2
    assert list(root.iterdir()) == []


def test_failed_stage_rollback_preserves_residual_worktree(tmp_path: Path, monkeypatch) -> None:
    import runtime.source_handoff as sh

    repo, base = make_repo(tmp_path)
    root = tmp_path / "handoffs"
    patch = b"not a git patch\n"
    cleanup_calls = []

    def refuse_cleanup(project_root: Path, workspace: Path):
        cleanup_calls.append(workspace)
        return {
            "rollback_verified": False,
            "workspace_exists": workspace.exists(),
            "worktree_registered": True,
            "worktree": str(workspace),
            "remove_exit_code": 1,
        }

    monkeypatch.setattr(sh, "_remove_worktree", refuse_cleanup)
    with pytest.raises(SourceHandoffError) as caught:
        stage(repo, base, patch, root)

    assert len(cleanup_calls) == 1
    workspace = cleanup_calls[0]
    assert workspace.exists()
    assert (workspace / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    details = caught.value.recovery_details
    assert details["rollback_verified"] is False
    assert details["outcome"] == "outcome_unknown"
    assert details["residual_state"]["workspace_exists"] is True
    assert details["residual_state"]["worktree_registered"] is True
    assert (workspace.parent / "meta.json").exists() is False


def test_existing_handoff_metadata_write_error_is_not_claimed_as_no_effect(tmp_path: Path, monkeypatch) -> None:
    import runtime.source_handoff as sh

    repo, base = make_repo(tmp_path)
    patch = build_patch(repo, base)
    root = tmp_path / "handoffs"
    created = stage(repo, base, patch, root)
    handoff_dir = root / created["handoffId"]
    workspace = handoff_dir / "worktree"
    original_atomic_json = sh._atomic_json

    def fail_existing_metadata(path: Path, payload: dict[str, object]) -> None:
        if path == handoff_dir / "meta.json":
            raise OSError("metadata write failed")
        original_atomic_json(path, payload)

    monkeypatch.setattr(sh, "_atomic_json", fail_existing_metadata)
    with pytest.raises(OSError, match="metadata write failed") as caught:
        stage(repo, base, patch, root)

    # No no-effect proof is attached: the existing metadata update was attempted.
    assert getattr(caught.value, "recovery_details", None) is None
    assert workspace.is_dir()
    assert json.loads((handoff_dir / "meta.json").read_text())["id"] == created["handoffId"]
    assert (workspace / "change.txt").read_text() == "new\n"


def test_metadata_directory_removal_failure_is_reported_as_unknown(tmp_path: Path, monkeypatch) -> None:
    repo, base = make_repo(tmp_path)
    patch = build_patch(repo, base)
    root = tmp_path / "handoffs"
    created = stage(repo, base, patch, root)
    handoff_dir = root / created["handoffId"]
    workspace = resolve_source_handoff(created["handoffId"], root=root)
    git(workspace, "config", "user.name", "Source Handoff Tests")
    git(workspace, "config", "user.email", "tests@example.invalid")
    git(workspace, "commit", "-m", "accept handoff changes")
    accepted_head = git(workspace, "rev-parse", "HEAD").decode().strip()
    git(repo, "branch", "accepted-before-metadata-failure", accepted_head)
    original_rmdir = Path.rmdir

    def fail_handoff_dir(path: Path) -> None:
        if path == handoff_dir:
            raise PermissionError("metadata directory busy")
        original_rmdir(path)

    monkeypatch.setattr(Path, "rmdir", fail_handoff_dir)
    with pytest.raises(OSError, match="metadata directory busy") as caught:
        cleanup_source_handoff(created["handoffId"], root=root)

    details = caught.value.recovery_details
    assert details["phase"] == "cleanup_metadata"
    assert details["rollback_verified"] is True
    assert details["collateral_effects_verified"] is False
    assert details["outcome"] == "outcome_unknown"
    assert details["residual_state"] == {
        "handoff_directory": created["handoffId"],
        "entries": [],
        "worktree_removed": True,
    }
    assert not workspace.exists()
    assert handoff_dir.is_dir()
    listing = git(repo, "worktree", "list", "--porcelain").decode()
    assert str(workspace.resolve()) not in listing



def test_task_keyed_handoff_migrates_exact_changes_to_new_base_and_keeps_lineage(tmp_path: Path) -> None:
    repo, _ = make_repo(tmp_path)
    (repo / "notebook.ipynb").write_text('{"cells":[{"source":"base"}]}\n', encoding="utf-8")
    git(repo, "add", "notebook.ipynb")
    git(repo, "commit", "-m", "add notebook baseline")
    source_base = git(repo, "rev-parse", "HEAD").decode().strip()

    root = tmp_path / "handoffs"
    task_key = "RKB-FIOO-020"
    empty_sha = hashlib.sha256(b"").hexdigest()
    original = stage_source_handoff(
        repo, "example-project", source_base, "", empty_sha,
        root=root, workspace_key=task_key,
    )
    source = resolve_source_handoff(original["handoffId"], root=root)

    notebook_content = '{"cells":[{"source":"candidate"}]}\n'
    test_content = "def test_history_contract():\n    assert True\n"
    (source / "notebook.ipynb").write_text(notebook_content, encoding="utf-8")
    (source / "tests").mkdir()
    (source / "tests" / "test_history.py").write_text(test_content, encoding="utf-8")

    # Advance canonical main independently. The candidate must be applied on top
    # of this fresh commit, not by moving or resetting its original worktree.
    (repo / "keep.txt").write_text("fresh main base\n", encoding="utf-8")
    git(repo, "add", "keep.txt")
    git(repo, "commit", "-m", "advance canonical main")
    target_base = git(repo, "rev-parse", "HEAD").decode().strip()

    paths = ["notebook.ipynb", "tests/test_history.py"]
    file_hashes = {
        "notebook.ipynb": hashlib.sha256(notebook_content.encode()).hexdigest(),
        "tests/test_history.py": hashlib.sha256(test_content.encode()).hexdigest(),
    }
    with pytest.raises(SourceHandoffError, match="must equal the exact fetched default-ref HEAD"):
        migrate_source_handoff(
            repo,
            "example-project",
            original["handoffId"],
            task_key,
            source_base,
            source_base,
            paths,
            file_hashes,
            root=root,
        )

    migrated = migrate_source_handoff(
        repo,
        "example-project",
        original["handoffId"],
        task_key,
        target_base,
        source_base,
        paths,
        file_hashes,
        root=root,
    )

    assert migrated["status"] == "ok"
    assert migrated["sourceHandoffId"] == original["handoffId"]
    assert migrated["successorHandoffId"] != original["handoffId"]
    assert migrated["baseSha"] == target_base
    assert migrated["sourcePreserved"] is True

    successor = resolve_source_handoff(migrated["successorHandoffId"], root=root)
    assert git(successor, "rev-parse", "HEAD").decode().strip() == target_base
    assert (successor / "notebook.ipynb").read_text(encoding="utf-8") == notebook_content
    assert (successor / "tests" / "test_history.py").read_text(encoding="utf-8") == test_content
    assert (successor / "keep.txt").read_text(encoding="utf-8") == "fresh main base\n"

    # The stale predecessor is evidence/rollback material and remains unchanged.
    assert git(source, "rev-parse", "HEAD").decode().strip() == source_base
    assert (source / "notebook.ipynb").read_text(encoding="utf-8") == notebook_content
    assert (source / "tests" / "test_history.py").read_text(encoding="utf-8") == test_content
    predecessor_meta = json.loads((root / original["handoffId"] / "meta.json").read_text())
    successor_meta = json.loads((root / migrated["successorHandoffId"] / "meta.json").read_text())
    assert predecessor_meta["successorHandoffId"] == migrated["successorHandoffId"]
    assert successor_meta["revisionParentId"] == original["handoffId"]
    assert successor_meta["workspaceKeySha256"] == hashlib.sha256(task_key.encode()).hexdigest()
    assert task_key not in json.dumps(successor_meta)

    # Repeating the migration is idempotent and does not create a fork.
    retried = migrate_source_handoff(
        repo,
        "example-project",
        original["handoffId"],
        task_key,
        target_base,
        source_base,
        paths,
        file_hashes,
        root=root,
    )
    assert retried["successorHandoffId"] == migrated["successorHandoffId"]
    assert retried["reused"] is True

    # Ordinary task-key staging now resolves to the current successor revision.
    tracked_patch = git(source, "diff", "--binary", source_base, "--", "notebook.ipynb")
    untracked = subprocess.run(
        [
            "git", "-C", str(source), "diff", "--no-index", "--binary",
            "--", "/dev/null", "tests/test_history.py",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    assert untracked.returncode == 1
    complete_patch = tracked_patch + untracked.stdout
    replayed = stage_source_handoff(
        repo,
        "example-project",
        target_base,
        complete_patch,
        hashlib.sha256(complete_patch).hexdigest(),
        root=root,
        workspace_key=task_key,
    )
    assert replayed["handoffId"] == migrated["successorHandoffId"]
    assert replayed["reused"] is True


def test_task_keyed_handoff_migration_rejects_wrong_file_hash_and_unexpected_paths(tmp_path: Path) -> None:
    repo, _ = make_repo(tmp_path)
    (repo / "notebook.ipynb").write_text("base notebook\n", encoding="utf-8")
    git(repo, "add", "notebook.ipynb")
    git(repo, "commit", "-m", "notebook baseline")
    source_base = git(repo, "rev-parse", "HEAD").decode().strip()
    root = tmp_path / "handoffs"
    task_key = "RKB-FIOO-020"
    empty_sha = hashlib.sha256(b"").hexdigest()
    original = stage_source_handoff(
        repo, "example-project", source_base, "", empty_sha,
        root=root, workspace_key=task_key,
    )
    source = resolve_source_handoff(original["handoffId"], root=root)
    (source / "notebook.ipynb").write_text("candidate notebook\n", encoding="utf-8")
    (source / "extra.txt").write_text("unexpected\n", encoding="utf-8")
    git(repo, "commit", "--allow-empty", "-m", "fresh target base")
    target_base = git(repo, "rev-parse", "HEAD").decode().strip()

    with pytest.raises(SourceHandoffError, match="changed-path set does not exactly match"):
        migrate_source_handoff(
            repo,
            "example-project",
            original["handoffId"],
            task_key,
            target_base,
            source_base,
            ["notebook.ipynb"],
            {"notebook.ipynb": hashlib.sha256(b"candidate notebook\n").hexdigest()},
            root=root,
        )

    (source / "extra.txt").unlink()
    with pytest.raises(SourceHandoffError, match="source file SHA-256 changed"):
        migrate_source_handoff(
            repo,
            "example-project",
            original["handoffId"],
            task_key,
            target_base,
            source_base,
            ["notebook.ipynb"],
            {"notebook.ipynb": "0" * 64},
            root=root,
        )

    meta = json.loads((root / original["handoffId"] / "meta.json").read_text())
    assert "successorHandoffId" not in meta
    assert git(source, "rev-parse", "HEAD").decode().strip() == source_base
    assert (source / "notebook.ipynb").read_text(encoding="utf-8") == "candidate notebook\n"

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
sys.path.insert(0, str(RUNTIME))

import direct_actions as da  # noqa: E402
import direct_ops2 as ops  # noqa: E402
import requirements_guard as rg  # noqa: E402


def git(cwd: Path, *args: str) -> str:
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    })
    return subprocess.check_output(
        ["/usr/bin/git", "-C", str(cwd), *args],
        env=env, text=True,
    ).strip()


def run(coro):
    return asyncio.run(coro)


def write_cfg(path: Path, root: Path, *, project_actions=None, services=None) -> Path:
    payload = {
        "version": 1,
        "projects": {
            "p": {
                "github_repo": "o/r",
                "remotes": {"origin": "o/r"},
                "services": services or {},
                "logs": {},
                "roots": {"source": str(root)},
                "health": {},
                "runtimes": {},
                "runtime_files": {},
                "config_presence": {},
                "project_actions": project_actions or {},
            }
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.check_call(["/usr/bin/git", "init", "-q", "-b", "main", str(path)])
    git(path, "config", "user.name", "T")
    git(path, "config", "user.email", "t@example.invalid")
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    git(path, "add", "a.txt")
    git(path, "commit", "-q", "-m", "base")
    return path


def test_action_schemas_are_typed_and_do_not_expose_shell_surface():
    p = Draft202012Validator(da.PROJECT_ACTION_INPUT_SCHEMA)
    h = Draft202012Validator(da.HOST_ACTION_INPUT_SCHEMA)
    assert list(p.iter_errors({
        "project": "p",
        "action": {"kind": "run_profile", "profile": "tests", "command": "rm -rf /"},
    }))
    assert list(p.iter_errors({
        "project": "p",
        "action": {"kind": "run_tool", "tool": "pytest", "executable": "/bin/sh"},
    }))
    assert list(p.iter_errors({
        "project": "p",
        "action": {"kind": "run_tool", "tool": "pytest", "env": {"TOKEN": "x"}},
    }))
    assert list(p.iter_errors({
        "project": "p",
        "action": {"kind": "sync_ff", "remote": "origin", "branch": "main",
                   "expected_sha": "0" * 40, "cwd": "/tmp"},
    }))
    assert list(h.iter_errors({
        "project": "p",
        "action": {"kind": "restart_service", "service": "browser", "unit": "evil.service"},
    }))


def test_stage_source_handoff_separates_task_identity_from_attempt_workspace_key(tmp_path: Path, monkeypatch):
    repo = init_repo(tmp_path / "repo")
    seen = []

    monkeypatch.setattr(da, "_handoff_binding", lambda _root, project_id: (project_id, False, None))

    async def binding_for_root(_config, binding_id, _root):
        return binding_id, {}, False

    monkeypatch.setattr(da, "_binding_for_root", binding_for_root)
    monkeypatch.setattr(da, "_load_config", lambda _path: {})

    def fake_stage(_root, _project_id, base_sha, _patch, _patch_sha, *, workspace_key=None):
        seen.append(workspace_key)
        return {"handoffId": "src_" + "a" * 24, "baseSha": base_sha}

    monkeypatch.setattr(da, "stage_source_handoff", fake_stage)
    cleanup_calls = []

    def fake_cleanup(handoff_id, *, project_root=None, project_id=None):
        cleanup_calls.append((handoff_id, Path(project_root), project_id))
        return {"handoffId": handoff_id, "removed": True}

    monkeypatch.setattr(da, "cleanup_source_handoff", fake_cleanup)
    base_action = {
        "kind": "stage_source_handoff",
        "base_sha": "0" * 40,
        "patch": "",
        "patch_sha256": hashlib.sha256(b"").hexdigest(),
    }
    validator = Draft202012Validator(da.PROJECT_ACTION_INPUT_SCHEMA)

    # Legacy first attempt: task alone remains a valid default workspace key.
    task_action = {
        "project": "p",
        "action": {**base_action, "task": "RKB-MAIN-009", "request_key": "attempt-window-a"},
    }
    assert list(validator.iter_errors(task_action)) == []
    result = run(da._run_project_action_inner(str(repo), "p", task_action["action"]))
    assert result["status"] == "ok"
    assert result["task"] == "RKB-MAIN-009"
    assert seen == ["RKB-MAIN-009"]

    # A clean retry keeps the logical task stable and gets a new physical key.
    fresh_attempt = {
        "project": "p",
        "action": {
            **base_action,
            "task": "RKB-MAIN-009",
            "workspace_key": "RKB-MAIN-009/attempt-002",
            "request_key": "attempt-window-b",
        },
    }
    assert list(validator.iter_errors(fresh_attempt)) == []
    result = run(da._run_project_action_inner(str(repo), "p", fresh_attempt["action"]))
    assert result["status"] == "ok"
    assert result["task"] == "RKB-MAIN-009"
    assert seen == ["RKB-MAIN-009", "RKB-MAIN-009/attempt-002"]

    # Legacy callers that supplied only workspace_key remain supported.
    legacy_action = {**base_action, "workspace_key": "legacy-request-key"}
    result = run(da._run_project_action_inner(str(repo), "p", legacy_action))
    assert result["status"] == "ok"
    assert seen == ["RKB-MAIN-009", "RKB-MAIN-009/attempt-002", "legacy-request-key"]

    handoff_id = "src_" + "b" * 24
    cleanup_action = {
        "project": "p",
        "action": {"kind": "cleanup_source_handoff", "handoff_id": handoff_id,
                   "request_key": "cleanup-attempt-a"},
    }
    assert list(validator.iter_errors(cleanup_action)) == []
    cleanup_result = run(da._run_project_action_inner(str(repo), "p", cleanup_action["action"]))
    assert cleanup_result == {
        "status": "ok", "action": "cleanup_source_handoff",
        "handoffId": handoff_id, "removed": True,
    }
    assert cleanup_calls == [(handoff_id, repo.resolve(), "p")]

def test_migrate_source_handoff_action_schema_and_dispatch_are_task_keyed(tmp_path: Path, monkeypatch):
    repo = init_repo(tmp_path / "repo")
    monkeypatch.setattr(da, "_handoff_binding", lambda _root, project_id: (project_id, False, None))

    async def binding_for_root(_config, binding_id, _root):
        return binding_id, {}, False

    monkeypatch.setattr(da, "_binding_for_root", binding_for_root)
    monkeypatch.setattr(da, "_load_config", lambda _path: {})
    observed = {}

    def fake_migrate(
        root, project_id, source_handoff_id, workspace_key, base_sha,
        expected_source_head, paths, expected_file_sha256, *, expected_patch_sha256=None,
    ):
        observed.update({
            "root": Path(root).resolve(),
            "project_id": project_id,
            "source_handoff_id": source_handoff_id,
            "workspace_key": workspace_key,
            "base_sha": base_sha,
            "expected_source_head": expected_source_head,
            "paths": paths,
            "expected_file_sha256": expected_file_sha256,
            "expected_patch_sha256": expected_patch_sha256,
        })
        return {"status": "ok", "action": "migrate_source_handoff", "successorHandoffId": "src_" + "b" * 24}

    monkeypatch.setattr(da, "migrate_source_handoff", fake_migrate)

    action = {
        "kind": "migrate_source_handoff",
        "source_handoff_id": "src_" + "a" * 24,
        "task": "RKB-FIOO-020",
        "base_sha": "1" * 40,
        "expected_source_head": "2" * 40,
        "paths": ["notebooks/main/rkb-vk-comments-monitor.ipynb", "tests/test_history.py"],
        "expected_file_sha256": {
            "notebooks/main/rkb-vk-comments-monitor.ipynb": "3" * 64,
            "tests/test_history.py": "4" * 64,
        },
        "expected_patch_sha256": "5" * 64,
        "request_key": "fioo020-migrate-20270102",
    }
    validator = Draft202012Validator(da.PROJECT_ACTION_INPUT_SCHEMA)
    envelope = {"project": "p", "action": action}
    assert list(validator.iter_errors(envelope)) == []
    result = run(da._run_project_action_inner(str(repo), "p", action))
    assert result == {
        "status": "ok",
        "action": "migrate_source_handoff",
        "successorHandoffId": "src_" + "b" * 24,
    }
    assert observed == {
        "root": repo.resolve(),
        "project_id": "p",
        "source_handoff_id": "src_" + "a" * 24,
        "workspace_key": "RKB-FIOO-020",
        "base_sha": "1" * 40,
        "expected_source_head": "2" * 40,
        "paths": action["paths"],
        "expected_file_sha256": action["expected_file_sha256"],
        "expected_patch_sha256": "5" * 64,
    }

    invalid = {**envelope, "action": {k: v for k, v in action.items() if k != "expected_file_sha256"}}
    assert list(validator.iter_errors(invalid))


def test_run_tool_is_project_scoped_and_has_fixed_executable(tmp_path: Path, monkeypatch):
    repo = init_repo(tmp_path / "repo")
    cfg = write_cfg(tmp_path / "cfg.json", repo)
    observed = {}

    async def fake_run(argv, **kwargs):
        observed["argv"] = argv
        observed["cwd"] = kwargs.get("cwd")
        return SimpleNamespace(
            stdout=b"TOOL_OK\n", stderr=b"", exit_code=0,
            truncated=False, duration_ms=2,
        )

    monkeypatch.setattr(da, "_run_process", fake_run)
    result = run(da.run_project_action(
        str(repo), "p",
        {"kind": "run_tool", "tool": "pytest",
         "args": ["-q", "tests/test_example.py"], "timeout_seconds": 30},
        config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert observed["argv"][:3] == ["/usr/bin/python3", "-m", "pytest"]
    assert observed["argv"][3:] == ["-q", "tests/test_example.py"]
    assert observed["cwd"] == repo.resolve()

    script = repo / "scripts" / "check.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    result = run(da.run_project_action(
        str(repo), "p",
        {"kind": "run_tool", "tool": "bash_script", "path": "scripts/check.sh"},
        config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert observed["argv"][:2] == ["/usr/bin/bash", str(script.resolve())]

    with pytest.raises(da.ProbeError):
        run(da.run_project_action(
            str(repo), "p",
            {"kind": "run_tool", "tool": "bash_script", "path": "../escape.sh"},
            config_path=cfg,
        ))


def test_run_profile_executes_only_registered_argv(tmp_path: Path):
    repo = init_repo(tmp_path / "repo")
    cfg = write_cfg(tmp_path / "cfg.json", repo, project_actions={
        "tests": {
            "argv": [sys.executable, "-c", "print('PROFILE_OK')"],
            "cwd": ".",
            "timeout_seconds": 10,
            "output_bytes": 4096,
            "allow_handoff": True,
        }
    })
    result = run(da.run_project_action(
        str(repo), "p", {"kind": "run_profile", "profile": "tests"}, config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert result["exit_code"] == 0
    assert "PROFILE_OK" in result["stdout"]
    with pytest.raises(da.ProbeError, match="not registered"):
        run(da.run_project_action(
            str(repo), "p", {"kind": "run_profile", "profile": "other"}, config_path=cfg,
        ))


def test_sync_ff_preserves_untracked_and_requires_expected_remote_sha(tmp_path: Path, monkeypatch):
    seed = init_repo(tmp_path / "seed")
    bare = tmp_path / "remote.git"
    subprocess.check_call(["/usr/bin/git", "init", "-q", "--bare", str(bare)])
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "-q", "-u", "origin", "main")

    work = tmp_path / "work"
    subprocess.check_call(["/usr/bin/git", "clone", "-q", "--branch", "main", str(bare), str(work)])
    git(work, "config", "user.name", "T")
    git(work, "config", "user.email", "t@example.invalid")
    old = git(work, "rev-parse", "HEAD")
    (work / "keep.untracked").write_text("keep\n", encoding="utf-8")

    (seed / "a.txt").write_text("two\n", encoding="utf-8")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-q", "-m", "next")
    expected = git(seed, "rev-parse", "HEAD")
    git(seed, "push", "-q", "origin", "main")

    cfg = write_cfg(tmp_path / "cfg.json", work)
    monkeypatch.setattr(da, "_remote_repo", lambda _url: "o/r")
    result = run(da.run_project_action(
        str(work), "p",
        {"kind": "sync_ff", "remote": "origin", "branch": "main", "expected_sha": expected},
        config_path=cfg,
    ))
    assert result["status"] == "ok" and result["changed"] is True
    assert result["old_sha"] == old and result["new_sha"] == expected
    assert git(work, "rev-parse", "HEAD") == expected
    assert (work / "keep.untracked").read_text() == "keep\n"

    with pytest.raises(da.ProbeError, match="differs from expected"):
        run(da.run_project_action(
            str(work), "p",
            {"kind": "sync_ff", "remote": "origin", "branch": "main", "expected_sha": "f" * 40},
            config_path=cfg,
        ))


def test_handoff_profile_and_commit_push_need_no_agent(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    handoff_id = "src_" + "1" * 24
    handoff_dir = tmp_path / ".local" / "share" / "openai-codex-mcp" / "handoffs" / handoff_id
    work = init_repo(handoff_dir / "worktree")
    base = git(work, "rev-parse", "HEAD")

    bare = tmp_path / "remote.git"
    subprocess.check_call(["/usr/bin/git", "init", "-q", "--bare", str(bare)])
    git(work, "remote", "add", "origin", str(bare))
    git(work, "push", "-q", "origin", "main")
    git(work, "checkout", "--detach", base)

    meta = {
        "id": handoff_id,
        "projectId": "p",
        "projectRoot": str(tmp_path / "canonical"),
        "baseSha": base,
        "patchSha256": "2" * 64,
        "worktree": str(work.resolve()),
    }
    (handoff_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    cfg = write_cfg(tmp_path / "cfg.json", work, project_actions={
        "tests": {
            "argv": [sys.executable, "-c", "print('HANDOFF_TEST_OK')"],
            "cwd": ".",
            "timeout_seconds": 10,
            "output_bytes": 4096,
            "allow_handoff": True,
        }
    })

    tested = run(da.run_project_action(
        str(work), f"handoff:{handoff_id}",
        {"kind": "run_profile", "profile": "tests"}, config_path=cfg,
    ))
    assert tested["status"] == "ok" and "HANDOFF_TEST_OK" in tested["stdout"]

    (work / "a.txt").write_text("patched\n", encoding="utf-8")
    git(work, "add", "a.txt")
    monkeypatch.setattr(da, "_remote_repo", lambda _url: "o/r")
    pushed = run(da.run_project_action(
        str(work), f"handoff:{handoff_id}",
        {"kind": "handoff_commit_push", "remote": "origin",
         "branch": "chatgpt/direct-test", "commit_message": "Direct handoff commit"},
        config_path=cfg,
    ))
    assert pushed["status"] == "ok"
    remote_sha = subprocess.check_output(
        ["/usr/bin/git", "--git-dir", str(bare), "rev-parse", "refs/heads/chatgpt/direct-test"],
        text=True,
    ).strip()
    assert remote_sha == pushed["commit_sha"]



def test_handoff_commit_push_when_target_branch_is_checked_out_elsewhere(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = init_repo(tmp_path / "canonical")
    bare = tmp_path / "remote.git"
    subprocess.check_call(["/usr/bin/git", "init", "-q", "--bare", str(bare)])
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    base = git(repo, "rev-parse", "HEAD")

    branch = "chatgpt/shared-target"
    git(repo, "branch", branch, base)
    git(repo, "push", "-q", "origin", branch)
    branch_worktree = tmp_path / "branch-worktree"
    git(repo, "worktree", "add", str(branch_worktree), branch)

    handoff_id = "src_" + "3" * 24
    handoff_dir = tmp_path / ".local" / "share" / "openai-codex-mcp" / "handoffs" / handoff_id
    handoff_dir.mkdir(parents=True)
    work = handoff_dir / "worktree"
    git(repo, "worktree", "add", "--detach", str(work), base)
    meta = {
        "id": handoff_id,
        "projectId": "p",
        "projectRoot": str(repo),
        "baseSha": base,
        "patchSha256": "3" * 64,
        "worktree": str(work.resolve()),
    }
    (handoff_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    cfg = write_cfg(tmp_path / "cfg.json", work)

    (work / "a.txt").write_text("published from detached handoff\n", encoding="utf-8")
    git(work, "add", "a.txt")
    monkeypatch.setattr(da, "_remote_repo", lambda _url: "o/r")
    action = {
        "kind": "handoff_commit_push",
        "remote": "origin",
        "branch": branch,
        "commit_message": "Publish detached handoff",
    }

    pushed = run(da.run_project_action(
        str(work), f"handoff:{handoff_id}", action, config_path=cfg,
    ))
    remote_sha = subprocess.check_output(
        ["/usr/bin/git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{branch}"],
        text=True,
    ).strip()
    assert pushed["status"] == "ok"
    assert pushed["commit_sha"] == remote_sha
    assert pushed["changed_paths"] == ["a.txt"]
    assert git(branch_worktree, "rev-parse", "HEAD") == base

    replay = run(da.run_project_action(
        str(work), f"handoff:{handoff_id}", action, config_path=cfg,
    ))
    assert replay["status"] == "ok" and replay["reused_commit"] is True
    assert replay["commit_sha"] == remote_sha


def test_restart_service_is_deferred_and_allowlisted(tmp_path: Path, monkeypatch):
    repo = init_repo(tmp_path / "repo")
    cfg = write_cfg(tmp_path / "cfg.json", repo, services={
        "mcp_tunnel": {"unit": "codex-devserver-tunnel.service", "scope": "user"}
    })
    observed = {}

    async def fake_run(argv, **kwargs):
        observed["argv"] = argv
        return SimpleNamespace(stdout=b"", stderr=b"", exit_code=0, truncated=False, duration_ms=1)

    monkeypatch.setattr(da, "_run_process", fake_run)
    result = run(da.run_host_action(
        str(repo), "p", {"kind": "restart_service", "service": "mcp_tunnel"},
        config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert result["scheduled_after_seconds"] == 1
    assert "/usr/bin/systemd-run" == observed["argv"][0]
    assert "codex-devserver-tunnel.service" in observed["argv"]
    with pytest.raises(da.ProbeError, match="not registered"):
        run(da.run_host_action(
            str(repo), "p", {"kind": "restart_service", "service": "other"},
            config_path=cfg,
        ))


def test_liberal_fast_paths_preserve_existing_shell_capability():
    variants = {item["properties"]["kind"]["const"]: item for item in da.PROJECT_ACTION_INPUT_SCHEMA["properties"]["action"]["oneOf"]}
    for legacy in {
        "sync_ff", "run_tool", "run_profile", "write_text", "mkdir", "move_path", "delete_file",
        "chmod_executable", "git_create_branch", "git_stage", "git_commit_push", "git_push_existing", "capture_handoff",
        "worktree_capture_handoff", "worktree_reconcile", "owned_service_action", "github_pr_create",
        "github_pr_update", "github_pr_merge", "github_branch_delete", "job_start", "job_status",
        "job_cancel", "job_cleanup", "job_list", "git_fetch", "github_workflow_dispatch",
        "github_run_cancel", "batch", "handoff_commit_push",
    }:
        assert legacy in variants
    assert {"git_switch_ff", "apply_source_patch", "artifact_fetch"} <= set(variants)
    run_tool = variants["run_tool"]
    assert "bash_script" in run_tool["properties"]["tool"]["enum"]
    assert "python_script" in run_tool["properties"]["tool"]["enum"]


def test_git_push_existing_pushes_clean_exact_head_without_new_commit(tmp_path: Path, monkeypatch):
    seed = init_repo(tmp_path / "seed")
    bare = tmp_path / "remote.git"
    subprocess.check_call(["/usr/bin/git", "init", "-q", "--bare", str(bare)])
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "-q", "-u", "origin", "main")
    git(seed, "checkout", "-q", "-b", "chatgpt/existing")
    (seed / "a.txt").write_text("two\n")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-q", "-m", "existing candidate")
    head = git(seed, "rev-parse", "HEAD")
    cfg = write_cfg(tmp_path / "cfg.json", seed)

    async def fake_remote(_root, _binding, _alias):
        return "o/r", str(bare)

    monkeypatch.setattr(ops, "resolve_github_remote", fake_remote)

    result = run(
        da.run_project_action(
            str(seed),
            "p",
            {
                "kind": "git_push_existing",
                "remote": "origin",
                "expected_sha": head,
            },
            config_path=cfg,
        )
    )
    assert result["status"] == "ok"
    assert result["action"] == "git_push_existing"
    assert result["commit_sha"] == head
    assert git(seed, "rev-parse", "HEAD") == head
    remote_head = subprocess.check_output(
        ["/usr/bin/git", "--git-dir", str(bare), "rev-parse", "refs/heads/chatgpt/existing"],
        text=True,
    ).strip()
    assert remote_head == head

    (seed / "a.txt").write_text("dirty\n")
    with pytest.raises(da.ProbeError, match="no staged or unstaged tracked changes"):
        run(
            da.run_project_action(
                str(seed),
                "p",
                {
                    "kind": "git_push_existing",
                    "remote": "origin",
                    "expected_sha": head,
                },
                config_path=cfg,
            )
        )


def test_git_push_existing_can_publish_noncurrent_exact_local_branch(tmp_path: Path, monkeypatch):
    seed = init_repo(tmp_path / "seed")
    bare = tmp_path / "remote.git"
    subprocess.check_call(["/usr/bin/git", "init", "-q", "--bare", str(bare)])
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "-q", "-u", "origin", "main")

    git(seed, "checkout", "-q", "-b", "chatgpt/candidate")
    (seed / "a.txt").write_text("candidate\n")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-q", "-m", "candidate")
    candidate_sha = git(seed, "rev-parse", "HEAD")
    git(seed, "checkout", "-q", "main")
    (seed / "a.txt").write_text("dirty main worktree\n")

    cfg = write_cfg(tmp_path / "cfg.json", seed)

    async def fake_remote(_root, _binding, _alias):
        return "o/r", str(bare)

    monkeypatch.setattr(ops, "resolve_github_remote", fake_remote)

    result = run(
        da.run_project_action(
            str(seed),
            "p",
            {
                "kind": "git_push_existing",
                "branch": "chatgpt/candidate",
                "remote": "origin",
                "expected_sha": candidate_sha,
            },
            config_path=cfg,
        )
    )
    assert result["status"] == "ok"
    assert result["branch"] == "chatgpt/candidate"
    assert result["commit_sha"] == candidate_sha
    assert git(seed, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    remote_head = subprocess.check_output(
        ["/usr/bin/git", "--git-dir", str(bare), "rev-parse", "refs/heads/chatgpt/candidate"],
        text=True,
    ).strip()
    assert remote_head == candidate_sha

    with pytest.raises(da.ProbeError, match="does not match expected_sha"):
        run(
            da.run_project_action(
                str(seed),
                "p",
                {
                    "kind": "git_push_existing",
                    "branch": "chatgpt/candidate",
                    "remote": "origin",
                    "expected_sha": "0" * 40,
                },
                config_path=cfg,
            )
        )


def test_apply_source_patch_treats_executable_looking_text_as_inert_source(tmp_path: Path):
    repo = init_repo(tmp_path / "repo")
    cfg = write_cfg(tmp_path / "cfg.json", repo)
    base = git(repo, "rev-parse", "HEAD")
    patch = (
        "diff --git a/a.txt b/a.txt\n"
        "--- a/a.txt\n"
        "+++ b/a.txt\n"
        "@@ -1 +1 @@\n"
        "-one\n"
        "+subprocess.run(['echo', 'still source data'])\n"
    )
    digest = hashlib.sha256(patch.encode()).hexdigest()
    result = run(da.run_project_action(
        str(repo), "p",
        {"kind": "apply_source_patch", "base_sha": base, "patch": patch, "patch_sha256": digest,
         "expected_head": base},
        config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert result["note"].startswith("patch contents were treated as inert source data")
    assert (repo / "a.txt").read_text() == "subprocess.run(['echo', 'still source data'])\n"


def test_git_switch_ff_switches_existing_branch_and_preserves_untracked(tmp_path: Path, monkeypatch):
    seed = init_repo(tmp_path / "seed")
    bare = tmp_path / "remote.git"
    subprocess.check_call(["/usr/bin/git", "init", "-q", "--bare", str(bare)])
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "-q", "-u", "origin", "main")
    git(seed, "checkout", "-q", "-b", "feature")
    (seed / "a.txt").write_text("feature-one\n")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-q", "-m", "feature")
    git(seed, "push", "-q", "-u", "origin", "feature")
    git(seed, "checkout", "-q", "main")

    work = tmp_path / "work"
    subprocess.check_call(["/usr/bin/git", "clone", "-q", "--branch", "main", str(bare), str(work)])
    git(work, "config", "user.name", "T")
    git(work, "config", "user.email", "t@example.invalid")
    git(work, "branch", "feature", "origin/feature")
    old_head = git(work, "rev-parse", "HEAD")
    (work / "keep.untracked").write_text("keep\n")

    git(seed, "checkout", "-q", "feature")
    (seed / "a.txt").write_text("feature-two\n")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-q", "-m", "feature two")
    expected = git(seed, "rev-parse", "HEAD")
    git(seed, "push", "-q", "origin", "feature")

    cfg = write_cfg(tmp_path / "cfg.json", work)
    monkeypatch.setattr(da, "_remote_repo", lambda _url: "o/r")
    result = run(da.run_project_action(
        str(work), "p",
        {"kind": "git_switch_ff", "remote": "origin", "branch": "feature",
         "expected_sha": expected, "expected_head": old_head},
        config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert result["old_branch"] == "main"
    assert git(work, "branch", "--show-current") == "feature"
    assert git(work, "rev-parse", "HEAD") == expected
    assert (work / "keep.untracked").read_text() == "keep\n"


def test_artifact_fetch_streams_https_without_returning_query_credentials(tmp_path: Path, monkeypatch):
    repo = init_repo(tmp_path / "repo")
    cfg = write_cfg(tmp_path / "cfg.json", repo)
    payload = b"model-bytes"
    class FakeResponse:
        status = 200
        headers = {"Content-Length": str(len(payload)), "Content-Type": "application/octet-stream"}
        def __init__(self): self.offset = 0
        def read(self, size):
            if self.offset >= len(payload): return b""
            chunk = payload[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk
        def geturl(self): return "https://cdn.example.invalid/model.bin?signature=secret"
        def __enter__(self): return self
        def __exit__(self, *_args): return False
    class FakeOpener:
        def open(self, _request, timeout):  # noqa: ARG002
            return FakeResponse()
    monkeypatch.setattr(da.urllib.request, "build_opener", lambda *_args: FakeOpener())
    expected = hashlib.sha256(payload).hexdigest()
    result = run(da.run_project_action(
        str(repo), "p",
        {"kind": "artifact_fetch", "url": "https://example.invalid/model.bin?signature=secret",
         "path": "vendor/model.bin", "expected_sha256": expected, "create_parents": True},
        config_path=cfg,
    ))
    assert result["status"] == "ok" and result["sha256"] == expected
    assert (repo / "vendor" / "model.bin").read_bytes() == payload
    assert "signature" not in json.dumps(result)
    with pytest.raises(da.ProbeError, match="HTTPS"):
        run(da.run_project_action(
            str(repo), "p", {"kind": "artifact_fetch", "url": "http://example.invalid/x",
            "path": "vendor/x"}, config_path=cfg,
        ))



def test_source_handoff_gc_action_is_typed_safe_sweep(tmp_path: Path, monkeypatch):
    repo = init_repo(tmp_path / "repo")
    cfg = write_cfg(tmp_path / "cfg.json", repo)
    observed = {}

    def fake_gc(root, *, older_than_seconds, max_remove):
        observed.update(root=root, older=older_than_seconds, limit=max_remove)
        return {"status":"ok","action":"source_handoff_gc","removed":["src_" + "a" * 24]}

    monkeypatch.setattr(da, "gc_source_handoffs", fake_gc)
    result = run(da.run_project_action(
        str(repo), "p",
        {"kind":"source_handoff_gc","older_than_seconds":0,"limit":4},
        config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert result["action"] == "source_handoff_gc"
    assert observed["root"] == repo.resolve()
    assert observed["older"] == 0
    assert observed["limit"] == 4



def test_requirements_contract_is_protected_through_project_action(tmp_path: Path, monkeypatch):
    repo = init_repo(tmp_path / "requirements-project")
    cfg = write_cfg(tmp_path / "requirements-config.json", repo)
    monkeypatch.setattr(rg, "STATE_ROOT", tmp_path / "requirements-state")

    with pytest.raises(da.ProbeError) as exc:
        run(da.run_project_action(
            str(repo), "p",
            {"kind": "write_text", "path": rg.MANIFEST_PATH, "content": "{}"},
            config_path=cfg,
        ))
    assert exc.value.category == "requirements_change_required"

    content = json.dumps({
        "schema_version": 1,
        "project": "demo",
        "requirements": [{
            "id": "CORE-001",
            "statement": "Preserve the primary product flow.",
            "critical": True,
            "acceptance": ["Primary flow remains available."],
        }],
    })
    out = run(da.run_project_action(
        str(repo), "p",
        {
            "kind": "requirements_update",
            "content": content,
            "reason": "Explicit owner requirement.",
            "authorization_ref": "task:owner-approved-requirement",
        },
        config_path=cfg,
    ))
    assert out["status"] == "ok"
    assert out["action"] == "requirements_update"
    assert out["authorizationRef"] == "task:owner-approved-requirement"
    assert (repo / rg.MANIFEST_PATH).is_file()

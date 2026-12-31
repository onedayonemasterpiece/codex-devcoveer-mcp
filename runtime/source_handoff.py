from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from requirements_guard import patch_touches_requirements

DEFAULT_HANDOFF_ROOT = Path.home() / ".local" / "share" / "openai-codex-mcp" / "handoffs"
MAX_PATCH_BYTES = 16 * 1024 * 1024
MIN_FREE_BYTES = 512 * 1024 * 1024
AUTO_GC_TRIGGER_COUNT = 8
AUTO_GC_STALE_SECONDS = 60 * 60
AUTO_GC_MAX_REMOVE = 8
MAX_HANDOFF_SCAN = 256
HANDOFF_ID_RE = re.compile(r"^src_[0-9a-f]{24}$")
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
EMPTY_PATCH_SHA256 = hashlib.sha256(b"").hexdigest()


class SourceHandoffError(RuntimeError):
    """Raised when a source handoff cannot be staged or resolved safely."""

    category = "source_handoff"

    def __init__(self, message: str, *, recovery_details: dict[str, Any] | None = None):
        super().__init__(message)
        self.recovery_details = recovery_details


def _now() -> int:
    return int(time.time())


def _patch_bytes(patch: str | bytes) -> bytes:
    data = patch.encode("utf-8") if isinstance(patch, str) else bytes(patch)
    # An explicitly SHA-pinned empty patch creates a read-only exact-base
    # release checkout. A mismatched SHA still fails before any worktree exists.
    if len(data) > MAX_PATCH_BYTES:
        raise SourceHandoffError(f"patch exceeds {MAX_PATCH_BYTES} byte limit")
    return data


def _root(root: str | Path | None) -> Path:
    path = Path(root) if root is not None else DEFAULT_HANDOFF_ROOT
    path = path.expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def _run_git(
    cwd: Path,
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = 30,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=timeout,
    )
    if check and completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()[:1000]
        raise SourceHandoffError(detail or f"git {' '.join(args)} failed")
    return completed


def _project_root(project_root: str | Path) -> Path:
    candidate = Path(project_root).expanduser().resolve(strict=True)
    if not candidate.is_dir():
        raise SourceHandoffError("project root is not a directory")
    top = _run_git(candidate, ["rev-parse", "--show-toplevel"]).stdout.decode(
        "utf-8", errors="strict"
    ).strip()
    resolved_top = Path(top).resolve(strict=True)
    if candidate != resolved_top:
        raise SourceHandoffError("project root must be the git worktree root")
    return candidate


def _validate_sha(value: str, pattern: re.Pattern[str], label: str) -> str:
    normalized = value.strip().lower()
    if pattern.fullmatch(normalized) is None:
        raise SourceHandoffError(f"invalid {label}")
    return normalized


def _workspace_key_sha256(workspace_key: str | None) -> str | None:
    if workspace_key is None:
        return None
    if (
        not isinstance(workspace_key, str)
        or not workspace_key
        or len(workspace_key) > 128
        or not workspace_key.strip()
        or "\x00" in workspace_key
    ):
        raise SourceHandoffError("invalid workspace key")
    try:
        raw = workspace_key.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SourceHandoffError("invalid workspace key") from exc
    return hashlib.sha256(raw).hexdigest()


def _handoff_id(
    project_id: str,
    base_sha: str,
    patch_sha256: str,
    workspace_key_sha256: str | None = None,
) -> str:
    if not project_id or "\x00" in project_id:
        raise SourceHandoffError("invalid project id")
    if workspace_key_sha256 is None:
        identity = f"{project_id}\0{base_sha}\0{patch_sha256}"
    else:
        identity = f"{project_id}\0workspace-key\0{workspace_key_sha256}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"src_{digest[:24]}"


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".meta-", suffix=".json", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def _read_meta(handoff_dir: Path) -> dict[str, Any]:
    meta_path = handoff_dir / "meta.json"
    if not meta_path.is_file() or meta_path.is_symlink() or meta_path.stat().st_size > 1_000_000:
        raise SourceHandoffError("handoff metadata is missing or unsafe")
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise SourceHandoffError("handoff metadata is invalid") from exc
    if not isinstance(payload, dict):
        raise SourceHandoffError("handoff metadata is invalid")
    return payload


def _git_common_dir(cwd: Path) -> Path | None:
    completed = _run_git(cwd, ["rev-parse", "--git-common-dir"], check=False)
    if completed.returncode != 0:
        return None
    raw = completed.stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = cwd / path
    return path.resolve()


def _same_repository(first: Path, second: Path) -> bool:
    left = _git_common_dir(first)
    right = _git_common_dir(second)
    return left is not None and right is not None and left == right


def _managed_handoff_dirs(root: Path) -> list[Path]:
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    return sorted(
        entry for entry in entries
        if entry.is_dir() and not entry.is_symlink() and HANDOFF_ID_RE.fullmatch(entry.name)
    )


def _process_targets() -> tuple[list[str], bool]:
    proc = Path("/proc")
    try:
        entries = list(proc.iterdir())
    except OSError:
        return [], False
    uid = os.getuid()
    targets: list[str] = []
    complete = True
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
        except OSError:
            continue
        try:
            targets.append(os.readlink(entry / "cwd").removesuffix(" (deleted)"))
        except OSError:
            pass
        try:
            fds = list((entry / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                targets.append(os.readlink(fd).removesuffix(" (deleted)"))
            except OSError:
                continue
    return targets, complete


def _active_under(workspace: Path, targets: list[str]) -> bool:
    root = str(workspace.resolve())
    prefix = root + os.sep
    return any(target == root or target.startswith(prefix) for target in targets)


def _change_sets(workspace: Path) -> tuple[list[str], list[str]]:
    tracked_raw = _run_git(
        workspace, ["diff", "HEAD", "--name-only", "-z"], check=False
    ).stdout
    untracked_raw = _run_git(
        workspace, ["ls-files", "--others", "--exclude-standard", "-z"], check=False
    ).stdout
    tracked = sorted({
        item.decode("utf-8", errors="replace")
        for item in tracked_raw.split(b"\0") if item
    })
    untracked = sorted({
        item.decode("utf-8", errors="replace")
        for item in untracked_raw.split(b"\0") if item
    })
    return tracked, untracked


def _default_ref(project: Path) -> str | None:
    symbolic = _run_git(
        project, ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], check=False
    )
    if symbolic.returncode == 0:
        value = symbolic.stdout.decode("utf-8", errors="replace").strip()
        if value:
            return value
    for candidate in ("refs/remotes/origin/main", "refs/remotes/origin/master", "refs/heads/main", "refs/heads/master"):
        if _run_git(project, ["show-ref", "--verify", "--quiet", candidate], check=False).returncode == 0:
            return candidate
    return None


def _head_referenced(workspace: Path) -> bool:
    result = _run_git(
        workspace,
        ["for-each-ref", "--format=%(refname)", "--contains", "HEAD", "refs/heads", "refs/remotes"],
        check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def _untracked_matches_ref(project: Path, workspace: Path, ref: str, rel: str) -> bool:
    target = _run_git(project, ["show", f"{ref}:{rel}"], check=False)
    if target.returncode != 0:
        return False
    path = workspace / rel
    try:
        if path.is_symlink():
            current = os.readlink(path).encode("utf-8")
        elif path.is_file():
            current = path.read_bytes()
        else:
            return False
    except OSError:
        return False
    return current == target.stdout


def _changes_subsumed_by_ref(
    project: Path, workspace: Path, ref: str, tracked: list[str], untracked: list[str]
) -> bool:
    if not tracked and not untracked:
        return False
    if tracked:
        result = _run_git(workspace, ["diff", "--quiet", ref, "--", *tracked], check=False)
        if result.returncode != 0:
            return False
    return all(_untracked_matches_ref(project, workspace, ref, rel) for rel in untracked)


def _cleanup_project(meta: dict[str, Any], workspace: Path) -> Path:
    raw = str(meta.get("projectRoot", ""))
    if raw:
        try:
            return _project_root(raw)
        except (OSError, SourceHandoffError):
            pass
    if workspace.is_dir():
        listed = _run_git(workspace, ["worktree", "list", "--porcelain", "-z"], check=False)
        if listed.returncode == 0:
            for chunk in listed.stdout.decode("utf-8", errors="replace").split("\0\0"):
                for line in chunk.split("\0"):
                    if line.startswith("worktree "):
                        candidate = Path(line[9:])
                        if candidate != workspace and candidate.is_dir():
                            try:
                                return _project_root(candidate)
                            except (OSError, SourceHandoffError):
                                continue
    raise SourceHandoffError("source handoff repository root is unavailable")


def _belongs_to_repository(project: Path, meta: dict[str, Any], workspace: Path) -> bool:
    project_common = _git_common_dir(project)
    if project_common is None:
        return False
    if workspace.is_dir() and _git_common_dir(workspace) == project_common:
        return True
    raw = str(meta.get("projectRoot", ""))
    if raw:
        candidate = Path(raw)
        if candidate.is_dir() and _git_common_dir(candidate) == project_common:
            return True
    return False


def _handoff_row(
    project: Path,
    handoff_dir: Path,
    meta: dict[str, Any],
    process_targets: list[str],
    process_scan_complete: bool,
    now: int,
) -> dict[str, Any]:
    workspace = Path(str(meta.get("worktree", "")))
    exists = workspace.is_dir()
    last_used = int(meta.get("lastUsedAt") or meta.get("createdAt") or 0)
    row: dict[str, Any] = {
        "handoffId": handoff_dir.name,
        "projectId": str(meta.get("projectId") or ""),
        "projectRoot": str(meta.get("projectRoot") or ""),
        "worktree": str(workspace),
        "createdAt": int(meta.get("createdAt") or 0),
        "lastUsedAt": last_used,
        "ageSeconds": max(0, now - last_used) if last_used else None,
        "changedFiles": list(meta.get("changedFiles") or [])[:64],
        "workspaceExists": exists,
        "active": False,
        "processScanComplete": process_scan_complete,
        "clean": False,
        "headReferenced": False,
        "defaultRef": None,
        "changesSubsumed": False,
        "currentChangeCount": None,
        "cleanupSafe": False,
        "cleanupReason": "review_required",
    }
    if not exists:
        row["cleanupSafe"] = process_scan_complete
        row["cleanupReason"] = "workspace_missing" if process_scan_complete else "process_scan_incomplete"
        return row

    row["active"] = _active_under(workspace, process_targets)
    status = _run_git(workspace, ["status", "--porcelain=v1", "--untracked-files=all"], check=False)
    if status.returncode != 0:
        row["cleanupReason"] = "git_status_unavailable"
        return row
    row["clean"] = not bool(status.stdout.strip())
    tracked, untracked = _change_sets(workspace)
    row["currentChangeCount"] = len(set(tracked) | set(untracked))
    row["headReferenced"] = _head_referenced(workspace)
    ref = _default_ref(project)
    row["defaultRef"] = ref
    if not row["clean"] and ref is not None:
        row["changesSubsumed"] = _changes_subsumed_by_ref(
            project, workspace, ref, tracked, untracked
        )

    if not process_scan_complete:
        row["cleanupReason"] = "process_scan_incomplete"
    elif row["active"]:
        row["cleanupReason"] = "active"
    elif row["clean"] and row["headReferenced"]:
        row["cleanupSafe"] = True
        row["cleanupReason"] = "clean_head_referenced"
    elif row["changesSubsumed"]:
        row["cleanupReason"] = "changes_subsumed_review"
    elif row["clean"]:
        row["cleanupReason"] = "clean_but_unreferenced"
    else:
        row["cleanupReason"] = "unique_changes"
    return row


def list_source_handoffs(
    project_root: str | Path,
    *,
    root: str | Path | None = None,
    limit: int = 50,
    safe_only: bool = False,
) -> dict[str, Any]:
    project = _project_root(project_root)
    handoff_root = _root(root)
    process_targets, process_scan_complete = _process_targets()
    now = _now()
    rows: list[dict[str, Any]] = []
    complete = True
    dirs = _managed_handoff_dirs(handoff_root)
    if len(dirs) > MAX_HANDOFF_SCAN:
        complete = False
    for handoff_dir in dirs[:MAX_HANDOFF_SCAN]:
        try:
            meta = _read_meta(handoff_dir)
            workspace = Path(str(meta.get("worktree", "")))
            if not _belongs_to_repository(project, meta, workspace):
                continue
            rows.append(
                _handoff_row(
                    project, handoff_dir, meta, process_targets, process_scan_complete, now
                )
            )
        except (OSError, SourceHandoffError, TypeError, ValueError):
            complete = False
    rows.sort(key=lambda row: (int(row.get("lastUsedAt") or 0), row["handoffId"]), reverse=True)
    safe_count = sum(bool(row["cleanupSafe"]) for row in rows)
    selected = [row for row in rows if row["cleanupSafe"]] if safe_only else rows
    bounded = selected[: max(1, min(int(limit), 100))]
    return {
        "status": "ok",
        "handoffs": bounded,
        "count": len(rows),
        "cleanupSafeCount": safe_count,
        "hasMore": len(selected) > len(bounded),
        "complete": complete and process_scan_complete and len(selected) <= len(bounded),
        "processScanComplete": process_scan_complete,
        "note": (
            "cleanupSafe is conservative: only inactive clean workspaces whose HEAD is preserved "
            "by a Git ref, or missing workspaces with only metadata left, qualify automatically."
        ),
    }


def gc_source_handoffs(
    project_root: str | Path,
    *,
    root: str | Path | None = None,
    older_than_seconds: int = AUTO_GC_STALE_SECONDS,
    max_remove: int = AUTO_GC_MAX_REMOVE,
) -> dict[str, Any]:
    older = max(0, int(older_than_seconds))
    cap = max(1, min(int(max_remove), 64))
    inventory = list_source_handoffs(
        project_root, root=root, limit=100, safe_only=True
    )
    candidates = [
        row for row in inventory["handoffs"]
        if row.get("cleanupSafe")
        and isinstance(row.get("ageSeconds"), int)
        and row["ageSeconds"] >= older
    ]
    candidates.sort(key=lambda row: (int(row.get("lastUsedAt") or 0), row["handoffId"]))
    removed: list[str] = []
    failed: list[str] = []
    for row in candidates[:cap]:
        try:
            result = cleanup_source_handoff(row["handoffId"], root=root)
            if result.get("removed"):
                removed.append(row["handoffId"])
        except (OSError, SourceHandoffError):
            failed.append(row["handoffId"])
    return {
        "status": "ok" if not failed else "partial",
        "action": "source_handoff_gc",
        "olderThanSeconds": older,
        "candidateCount": len(candidates),
        "removed": removed,
        "failed": failed,
        "remainingSafeEstimate": max(0, len(candidates) - len(removed)),
        "complete": bool(inventory.get("complete")) and not failed and len(candidates) <= cap,
    }


def _changed_files(workspace: Path, base_sha: str) -> list[str]:
    raw = _run_git(workspace, ["diff", "--cached", "--name-only", "-z", base_sha]).stdout
    return [item.decode("utf-8", errors="replace") for item in raw.split(b"\0") if item]


def _reject_gitlinks(workspace: Path, base_sha: str) -> None:
    raw = _run_git(
        workspace,
        ["diff", "--cached", "--raw", "--no-abbrev", "-z", base_sha],
    ).stdout
    if re.search(rb":(?:160000 [0-9]{6}|[0-9]{6} 160000) ", raw):
        raise SourceHandoffError("submodule/gitlink changes are not supported by source handoff")


def _remove_worktree(
    project_root: Path, workspace: Path, *, force: bool = True
) -> dict[str, Any]:
    """Remove one exact worktree and verify both disk and Git state."""
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(workspace))
    removal = _run_git(
        project_root,
        args,
        timeout=60,
        check=False,
    )
    # Inspect the complete worktree registry; do not run a repository-wide
    # prune here because it could remove unrelated stale worktree metadata.
    listing = _run_git(project_root, ["worktree", "list", "--porcelain"], timeout=30)
    expected = os.path.normcase(os.path.abspath(str(workspace)))
    registered = False
    for line in listing.stdout.decode("utf-8", errors="replace").splitlines():
        if line.startswith("worktree "):
            candidate = os.path.normcase(os.path.abspath(line[len("worktree "):]))
            if candidate == expected:
                registered = True
                break
    workspace_exists = workspace.exists() or workspace.is_symlink()
    return {
        "rollback_verified": not registered and not workspace_exists,
        "remove_exit_code": removal.returncode,
        "workspace_exists": workspace_exists,
        "worktree_registered": registered,
        "worktree": f"{workspace.parent.name}/{workspace.name}",
    }


def _existing_result(
    handoff_dir: Path,
    *,
    project_root: Path,
    project_id: str,
    base_sha: str,
    patch_sha256: str,
    workspace_key_sha256: str | None,
) -> dict[str, Any] | None:
    if not handoff_dir.exists():
        return None
    meta = _read_meta(handoff_dir)
    if workspace_key_sha256 is None:
        expected = {
            "projectId": project_id,
            "baseSha": base_sha,
            "patchSha256": patch_sha256,
        }
        for key, value in expected.items():
            if meta.get(key) != value:
                raise SourceHandoffError("handoff id collision or metadata mismatch")
    else:
        if meta.get("projectId") != project_id:
            raise SourceHandoffError("workspace key collision: project identity mismatch")
        if meta.get("workspaceKeySha256") != workspace_key_sha256:
            raise SourceHandoffError("workspace key collision: key hash mismatch")
        if meta.get("baseSha") != base_sha:
            raise SourceHandoffError("workspace key collision: base SHA mismatch")
        if meta.get("patchSha256") != patch_sha256:
            raise SourceHandoffError("workspace key collision: patch SHA mismatch")
    workspace = Path(str(meta.get("worktree", "")))
    expected_workspace = (handoff_dir / "worktree").resolve()
    if workspace.resolve() != expected_workspace or not workspace.is_dir():
        raise SourceHandoffError("existing handoff worktree is missing or unsafe")
    inside = _run_git(workspace, ["rev-parse", "--is-inside-work-tree"]).stdout.strip()
    if inside != b"true":
        raise SourceHandoffError("existing handoff is not a git worktree")
    if not _same_repository(project_root, workspace):
        raise SourceHandoffError("existing handoff belongs to another repository")
    if patch_sha256 == EMPTY_PATCH_SHA256 and workspace_key_sha256 is None:
        # Preserve the legacy base-only reuse guard for callers without an executor key.
        head = _run_git(workspace, ["rev-parse", "HEAD"]).stdout.decode().strip()
        state = _run_git(workspace, ["status", "--porcelain", "--untracked-files=all"]).stdout
        if head != base_sha or state:
            raise SourceHandoffError("base-only handoff is no longer exact and clean")
    meta["lastUsedAt"] = _now()
    _atomic_json(handoff_dir / "meta.json", meta)
    return {
        "handoffId": meta["id"],
        "project": f"handoff:{meta['id']}",
        "baseSha": base_sha,
        "patchSha256": patch_sha256,
        "changedFiles": list(meta.get("changedFiles") or []),
        "baseOnly": patch_sha256 == EMPTY_PATCH_SHA256,
        "reused": True,
    }


def stage_source_handoff(
    project_root: str | Path,
    project_id: str,
    base_sha: str,
    patch: str | bytes,
    patch_sha256: str,
    *,
    root: str | Path | None = None,
    workspace_key: str | None = None,
) -> dict[str, Any]:
    """Materialize a Git patch in an isolated detached worktree.

    `project_root` must already have been resolved by the DevCoveer project resolver;
    it is deliberately not an arbitrary path accepted from the MCP caller. The patch
    is consumed through stdin and is never written to disk. A workspace key scopes
    stable replay to one external executor without being persisted in metadata.
    """

    try:
        workspace_key_digest = _workspace_key_sha256(workspace_key)
        project = _project_root(project_root)
        base = _validate_sha(base_sha, SHA1_RE, "base sha")
        expected_patch_sha = _validate_sha(patch_sha256, SHA256_RE, "patch sha256")
        patch_bytes = _patch_bytes(patch)
        actual_patch_sha = hashlib.sha256(patch_bytes).hexdigest()
        if actual_patch_sha != expected_patch_sha:
            raise SourceHandoffError("patch sha256 mismatch")
        if patch_bytes and patch_touches_requirements(patch_bytes):
            raise SourceHandoffError(
                "requirements contract changes are not accepted through Source Handoff; "
                "use requirements_update after explicit user requirement-change intent"
            )

        exists = _run_git(project, ["cat-file", "-e", f"{base}^{{commit}}"], check=False)
        if exists.returncode != 0:
            raise SourceHandoffError("base commit is not available in the project repository")
    except SourceHandoffError as exc:
        exc.recovery_details = {
            "phase": "preflight",
            "side_effects_started": False,
            "rollback_verified": True,
            "collateral_effects_verified": True,
            "residual_state": {},
            "outcome": "failed",
        }
        raise

    handoff_root = _root(root)
    handoff_id = _handoff_id(project_id, base, expected_patch_sha, workspace_key_digest)
    handoff_dir = handoff_root / handoff_id
    workspace = handoff_dir / "worktree"

    try:
        reused = _existing_result(
            handoff_dir,
            project_root=project,
            project_id=project_id,
            base_sha=base,
            patch_sha256=expected_patch_sha,
            workspace_key_sha256=workspace_key_digest,
        )
    except SourceHandoffError as exc:
        # Explicit handoff validation errors occur before lastUsedAt is written.
        # Filesystem/runtime errors remain unknown because metadata I/O may have
        # partially succeeded; do not claim a no-effect result without proof.
        try:
            setattr(exc, "recovery_details", {
                "phase": "existing_handoff_validation",
                "side_effects_started": False,
                "rollback_verified": True,
                "collateral_effects_verified": True,
                "residual_state": {},
                "outcome": "failed",
                "next_safe_action": f"Inspect existing handoff {handoff_id}; this invocation created no workspace and changed no existing files.",
            })
        except Exception:
            pass
        raise
    if reused is not None:
        return reused

    auto_cleanup: dict[str, Any] | None = None
    if shutil.disk_usage(handoff_root).free < MIN_FREE_BYTES:
        raise SourceHandoffError(
            "insufficient free disk space for source handoff",
            recovery_details={
                "phase": "preflight",
                "side_effects_started": False,
                "rollback_verified": True,
                "collateral_effects_verified": True,
                "residual_state": {},
                "outcome": "failed",
            },
        )

    handoff_dir_created = False
    try:
        try:
            handoff_dir.mkdir(mode=0o700)
        except FileExistsError as exc:
            raise SourceHandoffError(
                "handoff identity appeared during staging; existing directory preserved",
                recovery_details={
                    "phase": "handoff_identity_collision",
                    "side_effects_started": False,
                    "rollback_verified": True,
                    "collateral_effects_verified": True,
                    "residual_state": {},
                    "outcome": "failed",
                    "next_safe_action": f"Inspect existing handoff {handoff_id}; this invocation did not modify it.",
                },
            ) from exc
        handoff_dir_created = True
        _run_git(project, ["worktree", "add", "--detach", str(workspace), base], timeout=60)
        created_worktree = True
        if patch_bytes:
            _run_git(
                workspace,
                ["apply", "--check", "--index", "--whitespace=nowarn", "-"],
                input_bytes=patch_bytes,
                timeout=60,
            )
            _run_git(
                workspace,
                ["apply", "--index", "--whitespace=nowarn", "-"],
                input_bytes=patch_bytes,
                timeout=60,
            )
            _reject_gitlinks(workspace, base)
            changed = _changed_files(workspace, base)
            if not changed:
                raise SourceHandoffError("patch produced no staged source changes")
        else:
            # No patch means no source mutation: verify detached exact-base
            # HEAD and a clean index/worktree before exposing it to operators.
            head = _run_git(workspace, ["rev-parse", "HEAD"]).stdout.decode().strip()
            state = _run_git(workspace, ["status", "--porcelain", "--untracked-files=all"]).stdout
            if head != base or state:
                raise SourceHandoffError("base-only checkout failed exact HEAD/clean verification")
            changed = []
        now = _now()
        meta = {
            "id": handoff_id,
            "projectId": project_id,
            "projectRoot": str(project),
            "baseSha": base,
            "patchSha256": expected_patch_sha,
            "worktree": str(workspace.resolve()),
            "createdAt": now,
            "lastUsedAt": now,
            "changedFiles": changed,
        }
        if workspace_key_digest is not None:
            meta["workspaceKeySha256"] = workspace_key_digest
        _atomic_json(handoff_dir / "meta.json", meta)
        result = {
            "handoffId": handoff_id,
            "project": f"handoff:{handoff_id}",
            "baseSha": base,
            "patchSha256": expected_patch_sha,
            "changedFiles": changed,
            "baseOnly": not bool(patch_bytes),
            "reused": False,
        }
        # Reclaim older safe handoffs only after this handoff is fully staged.
        # A failed new handoff must never delete unrelated existing workspaces.
        if len(_managed_handoff_dirs(handoff_root)) >= AUTO_GC_TRIGGER_COUNT:
            try:
                auto_cleanup = gc_source_handoffs(
                    project,
                    root=handoff_root,
                    older_than_seconds=AUTO_GC_STALE_SECONDS,
                    max_remove=AUTO_GC_MAX_REMOVE,
                )
            except (OSError, SourceHandoffError, TypeError, ValueError):
                auto_cleanup = {
                    "status": "unavailable",
                    "action": "source_handoff_gc",
                    "removed": [],
                    "complete": False,
                }
        if auto_cleanup is not None:
            result["autoCleanup"] = auto_cleanup
        return result
    except BaseException as exc:
        existing_recovery = getattr(exc, "recovery_details", None)
        if (
            isinstance(existing_recovery, dict)
            and existing_recovery.get("side_effects_started") is False
            and existing_recovery.get("rollback_verified") is True
            and existing_recovery.get("collateral_effects_verified") is True
            and not existing_recovery.get("residual_state")
        ):
            raise
        rollback: dict[str, Any] = {
            "rollback_verified": not handoff_dir_created,
            "workspace_exists": workspace.exists() or workspace.is_symlink(),
            "worktree_registered": False,
            "worktree": f"{workspace.parent.name}/{workspace.name}",
        }
        if handoff_dir_created:
            try:
                rollback = _remove_worktree(project, workspace)
            except BaseException as rollback_error:
                rollback = {
                    "rollback_verified": False,
                    "workspace_exists": workspace.exists() or workspace.is_symlink(),
                    "worktree_registered": None,
                    "worktree": f"{workspace.parent.name}/{workspace.name}",
                    "rollback_error_category": type(rollback_error).__name__,
                }
            if rollback.get("rollback_verified"):
                try:
                    # Remove only the exact empty directory created by this call.
                    # Never recursively delete residual or unrecognized data.
                    handoff_dir.rmdir()
                except OSError:
                    pass
        residual_entries: list[str] = []
        if handoff_dir.exists():
            try:
                residual_entries = sorted(child.name for child in handoff_dir.iterdir())[:32]
            except OSError:
                residual_entries = ["<directory_unreadable>"]
        residual_state = {}
        if rollback.get("workspace_exists") or rollback.get("worktree_registered") or residual_entries:
            residual_state = {
                "worktree": rollback.get("worktree", f"{workspace.parent.name}/{workspace.name}"),
                "workspace_exists": rollback.get("workspace_exists"),
                "worktree_registered": rollback.get("worktree_registered"),
                "handoff_directory_exists": handoff_dir.exists(),
                "handoff_directory_entries": residual_entries,
            }
        rollback_verified = bool(rollback.get("rollback_verified")) and not residual_state
        details = {
            "phase": "rollback",
            "side_effects_started": bool(handoff_dir_created),
            "rollback_verified": rollback_verified,
            "collateral_effects_verified": True,
            "residual_state": residual_state,
            "rollback": rollback,
            "outcome": "failed" if rollback_verified else "outcome_unknown",
            "next_safe_action": (
                "No residual handoff state remains; a new request may be considered."
                if rollback_verified else
                "Inspect the exact residual path and Git worktree registration before any cleanup; preserve all remaining files."
            ),
        }
        try:
            setattr(exc, "recovery_details", details)
        except Exception:
            pass
        raise


def resolve_source_handoff(
    handoff_id: str,
    *,
    root: str | Path | None = None,
) -> Path:
    """Resolve a managed handoff id to its worktree and refresh last-used time."""
    if HANDOFF_ID_RE.fullmatch(handoff_id) is None:
        raise SourceHandoffError("invalid source handoff id")
    handoff_root = _root(root)
    handoff_dir = handoff_root / handoff_id
    meta = _read_meta(handoff_dir)
    if meta.get("id") != handoff_id:
        raise SourceHandoffError("source handoff metadata id mismatch")
    workspace = Path(str(meta.get("worktree", "")))
    expected_workspace = (handoff_dir / "worktree").resolve()
    if workspace.resolve() != expected_workspace or not workspace.is_dir():
        raise SourceHandoffError("source handoff worktree is missing or unsafe")
    if _run_git(workspace, ["rev-parse", "--is-inside-work-tree"]).stdout.strip() != b"true":
        raise SourceHandoffError("source handoff is not a git worktree")
    meta["lastUsedAt"] = _now()
    _atomic_json(handoff_dir / "meta.json", meta)
    return workspace


def cleanup_source_handoff(
    handoff_id: str,
    *,
    root: str | Path | None = None,
    project_root: str | Path | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Remove one proven-safe handoff, scoped to its owning project when supplied."""
    if HANDOFF_ID_RE.fullmatch(handoff_id) is None:
        raise SourceHandoffError("invalid source handoff id")
    if (project_root is None) != (project_id is None):
        raise SourceHandoffError(
            "project_root and project_id must be supplied together",
            recovery_details={
                "phase": "cleanup_preflight",
                "side_effects_started": False,
                "rollback_verified": True,
                "collateral_effects_verified": True,
                "residual_state": {},
                "outcome": "failed",
                "next_safe_action": "Supply the canonical owning project and its project ID; no files were changed.",
            },
        )
    handoff_root = _root(root)
    handoff_dir = handoff_root / handoff_id
    if not handoff_dir.exists():
        return {"handoffId": handoff_id, "removed": False, "reason": "not_found"}
    meta = _read_meta(handoff_dir)
    if meta.get("id") != handoff_id:
        raise SourceHandoffError("source handoff metadata id mismatch")
    workspace = Path(str(meta.get("worktree", "")))
    metadata_project = _cleanup_project(meta, workspace)
    if project_root is not None:
        requested_project = _project_root(project_root)
        if meta.get("projectId") != project_id or not _same_repository(requested_project, metadata_project):
            raise SourceHandoffError(
                "source handoff belongs to a different project or repository",
                recovery_details={
                    "phase": "cleanup_preflight",
                    "side_effects_started": False,
                    "rollback_verified": True,
                    "collateral_effects_verified": True,
                    "residual_state": {},
                    "outcome": "failed",
                    "next_safe_action": "Use the exact owning project for this handoff; no files were changed.",
                },
            )
        project = requested_project
    else:
        project = metadata_project
    expected_workspace = (handoff_dir / "worktree").resolve()
    if workspace.resolve() != expected_workspace:
        raise SourceHandoffError("source handoff worktree path is unsafe")

    inventory = list_source_handoffs(
        project, root=handoff_root, limit=100, safe_only=False
    )
    handoff_row = next(
        (row for row in inventory["handoffs"] if row.get("handoffId") == handoff_id),
        None,
    )
    reason = None
    if not inventory.get("processScanComplete"):
        reason = "process_scan_incomplete"
    elif handoff_row is None:
        reason = "handoff_not_in_complete_inventory"
    elif not handoff_row.get("cleanupSafe"):
        reason = str(handoff_row.get("cleanupReason") or "cleanup_not_safe")
    if reason is not None:
        raise SourceHandoffError(
            f"source handoff cleanup refused: {reason}",
            recovery_details={
                "phase": "cleanup_preflight",
                "side_effects_started": False,
                "rollback_verified": True,
                "collateral_effects_verified": True,
                "residual_state": {},
                "outcome": "failed",
                "next_safe_action": "No files were changed. Resume or preserve this handoff; retry cleanup only after its exact inventory row reports cleanupSafe=true.",
            },
        )

    # The inventory is the preflight; Git's non-forced removal is the final
    # guard against a file becoming dirty between inspection and deletion.
    removal = _remove_worktree(project, workspace, force=False)
    if not removal.get("rollback_verified"):
        raise SourceHandoffError(
            "source handoff worktree removal could not be verified",
            recovery_details={
                "phase": "cleanup",
                "side_effects_started": True,
                "rollback_verified": False,
                "collateral_effects_verified": False,
                "residual_state": removal,
                "outcome": "outcome_unknown",
                "next_safe_action": "Inspect the exact worktree path and Git registration; preserve residual data.",
            },
        )
    entries = {child.name for child in handoff_dir.iterdir()}
    unexpected = entries - {"meta.json"}
    if unexpected:
        raise SourceHandoffError(
            "source handoff metadata directory contains unrecognized files",
            recovery_details={
                "phase": "cleanup",
                "side_effects_started": True,
                "rollback_verified": True,
                "collateral_effects_verified": False,
                "residual_state": {"handoff_directory": handoff_dir.name, "entries": sorted(unexpected)[:32]},
                "outcome": "outcome_unknown",
                "next_safe_action": "Review unrecognized files and remove only explicitly identified generated metadata.",
            },
        )
    try:
        (handoff_dir / "meta.json").unlink(missing_ok=True)
        handoff_dir.rmdir()
    except OSError as exc:
        try:
            residual_entries = sorted(child.name for child in handoff_dir.iterdir())[:32]
        except OSError:
            residual_entries = ["<directory_unreadable>"]
        details = {
            "phase": "cleanup_metadata",
            "side_effects_started": True,
            "rollback_verified": True,
            "collateral_effects_verified": False,
            "residual_state": {
                "handoff_directory": handoff_id,
                "entries": residual_entries,
                "worktree_removed": True,
            },
            "outcome": "outcome_unknown",
            "next_safe_action": "Inspect the exact handoff metadata directory; remove only known generated metadata after confirming the worktree is absent.",
        }
        try:
            setattr(exc, "recovery_details", details)
        except Exception:
            pass
        raise
    return {"handoffId": handoff_id, "removed": True}

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

import pytest
from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]
RUNTIME=ROOT/"runtime"
sys.path.insert(0,str(RUNTIME))

import direct_ops_gateway as gateway
import direct_actions as actions
import direct_ops2
import incident_registry


def run(coro): return asyncio.run(coro)


def test_gateway_schema_is_future_operation_stable():
    validator=Draft202012Validator(gateway.DIRECT_OPS_V2_INPUT_SCHEMA)
    payload={
        "project":"p",
        "plane":"project_action",
        "operation":"future_server_operation",
        "payload":{"future":True},
    }
    assert list(validator.iter_errors(payload)) == []
    op_schema=gateway.DIRECT_OPS_V2_INPUT_SCHEMA["properties"]["operation"]
    assert "enum" not in op_schema


def test_gateway_project_probe_validates_and_dispatches(monkeypatch,tmp_path:Path):
    seen={}
    async def fake(root,project,checks,receipt_surface="typed"):
        seen.update(root=root,project=project,checks=checks,receipt_surface=receipt_surface)
        return {"execution":"direct","results":[{"id":"direct_ops_v2","status":"ok"}]}
    monkeypatch.setattr(gateway,"run_project_probe",fake)
    out=run(gateway.run_direct_ops_v2(
        str(tmp_path),"p","project_probe","capabilities",{}
    ))
    assert out["execution"]=="direct"
    assert seen["checks"]==[{"id":"direct_ops_v2","kind":"capabilities"}]
    assert seen["receipt_surface"]=="direct_ops_v2"


def test_gateway_project_action_rejects_arbitrary_command_before_dispatch(monkeypatch,tmp_path:Path):
    called=False
    async def fake(*_args,**_kwargs):
        nonlocal called
        called=True
        return {}
    monkeypatch.setattr(gateway,"run_project_action",fake)
    with pytest.raises(gateway.ProbeError) as exc:
        run(gateway.run_direct_ops_v2(
            str(tmp_path),"p","project_action","write_text",
            {"path":"x.txt","content":"x","command":"rm -rf /"},
        ))
    assert exc.value.category=="invalid_input"
    assert called is False


def test_gateway_rejects_reserved_envelope_override(tmp_path:Path):
    with pytest.raises(gateway.ProbeError):
        run(gateway.run_direct_ops_v2(
            str(tmp_path),"p","project_probe","git_state",{"kind":"other"}
        ))


def test_cached_run_tool_schema_can_carry_direct_ops_v2(monkeypatch,tmp_path:Path):
    cfg=tmp_path/"config.json"
    cfg.write_text(json.dumps({"version":1,"projects":{"p":{}}}),encoding="utf-8")
    action={
        "kind":"run_tool",
        "tool":"python_script",
        "path":"@direct_ops_v2",
        "args":["project_probe","capabilities","{}"],
    }
    validator=Draft202012Validator(actions.PROJECT_ACTION_INPUT_SCHEMA)
    assert list(validator.iter_errors({"project":"p","action":action})) == []

    seen={}
    async def fake(root,project,plane,operation,payload):
        seen.update(root=root,project=project,plane=plane,operation=operation,payload=payload)
        return {"execution":"direct","results":[]}
    monkeypatch.setattr(gateway,"run_direct_ops_v2",fake)
    out=run(actions.run_project_action(str(tmp_path),"p",action,config_path=cfg))
    assert out["status"]=="ok"
    assert out["action"]=="direct_ops_v2_compat"
    assert out["result"]=={"execution":"direct","results":[]}
    assert seen["plane"]=="project_probe"
    assert seen["operation"]=="capabilities"
    assert seen["payload"]=={}


def test_cached_run_tool_compat_rejects_bad_json(tmp_path:Path):
    cfg=tmp_path/"config.json"
    cfg.write_text(json.dumps({"version":1,"projects":{"p":{}}}),encoding="utf-8")
    action={
        "kind":"run_tool","tool":"python_script","path":"@direct_ops_v2",
        "args":["project_probe","capabilities","{"],
    }
    with pytest.raises(actions.ProbeError) as exc:
        run(actions.run_project_action(str(tmp_path),"p",action,config_path=cfg))
    assert exc.value.category=="invalid_input"

def test_cached_run_tool_compat_normalizes_successful_lifecycle_statuses(monkeypatch,tmp_path:Path):
    cfg=tmp_path/"config.json"
    cfg.write_text(json.dumps({"version":1,"projects":{"p":{}}}),encoding="utf-8")

    async def fake(root,project,plane,operation,payload):
        return {"status":payload["status"],"job_id":"job_"+"a"*24}

    monkeypatch.setattr(gateway,"run_direct_ops_v2",fake)
    for inner in ("running","succeeded","cancelled","terminal","scheduled"):
        out=run(actions.run_project_action(str(tmp_path),"p",{
            "kind":"run_tool","tool":"python_script","path":"@direct_ops_v2",
            "args":["project_action","job_status",json.dumps({"status":inner})],
        },config_path=cfg))
        assert out["status"]=="ok"
        assert out["result"]["status"]==inner

    out=run(actions.run_project_action(str(tmp_path),"p",{
        "kind":"run_tool","tool":"python_script","path":"@direct_ops_v2",
        "args":["project_action","job_status",json.dumps({"status":"failed"})],
    },config_path=cfg))
    assert out["status"]=="failed"
    assert out["result"]["status"]=="failed"

def test_cached_run_tool_compat_preserves_handoff_project_id(monkeypatch,tmp_path:Path):
    cfg=tmp_path/"config.json"
    cfg.write_text(json.dumps({"version":1,"projects":{"p":{}}}),encoding="utf-8")
    handoff_id="src_"+"a"*24
    project_id="handoff:"+handoff_id
    seen={}

    def fake_binding(root,raw_project_id):
        assert raw_project_id==project_id
        return "p",True,{"id":handoff_id}

    async def fake_compat(root,raw_project_id,action):
        seen["project_id"]=raw_project_id
        return {"status":"ok","action":"direct_ops_v2_compat","result":{"status":"ok"}}

    monkeypatch.setattr(actions,"_handoff_binding",fake_binding)
    monkeypatch.setattr(actions,"_run_direct_ops_compat",fake_compat)
    out=run(actions.run_project_action(str(tmp_path),project_id,{
        "kind":"run_tool","tool":"python_script","path":"@direct_ops_v2",
        "args":["project_action","write_text","{}"],
    },config_path=cfg))
    assert out["status"]=="ok"
    assert seen["project_id"]==project_id


def test_recent_direct_ops_is_discoverable():
    described = gateway.describe_plane("project_probe", "recent_direct_ops")
    schema = described["payload_schema"]
    assert schema["properties"]["limit"]["maximum"] == 100
    assert "expected_workspace_digest" in described["operator_guidance"]["workspace"]


def test_capabilities_workspace_guidance_mentions_workspace_digest(monkeypatch, tmp_path):
    async def remotes(_root):
        return {}
    monkeypatch.setattr(direct_ops2, "discover_github_remotes", remotes)
    caps = run(direct_ops2.project_capabilities(tmp_path, {}))
    workspace_help = caps["operator_help"]["workspace"]
    assert "expected_head" in workspace_help
    assert "expected_workspace_digest" in workspace_help
    assert "stage_source_handoff(workspace_key=<chatgpt_start.request_id>)" in workspace_help
    assert "returned handoff:<id>" in workspace_help
    assert "managed_worktree only with a verified native task_ref and bound work_id" in workspace_help


def test_liberal_direct_ops_add_capabilities_without_removing_escape_hatch():
    described = gateway.describe_plane("project_action")
    operations = set(described["operations"])
    assert {"git_switch_ff", "apply_source_patch", "artifact_fetch", "requirements_update"} <= operations
    assert {"run_tool", "run_profile", "write_text", "job_start", "git_fetch"} <= operations
    probe_operations = set(gateway.describe_plane("project_probe")["operations"])
    assert "requirements_context" in probe_operations
    run_tool = gateway.describe_plane("project_action", "run_tool")["payload_schema"]
    assert "bash_script" in run_tool["properties"]["tool"]["enum"]
    guidance = described["operator_guidance"]
    assert "not a capability boundary" in guidance["escape_hatch"]
    assert "arbitrary HTTPS" in guidance["artifacts"]
    assert "inert source" in guidance["source"]
    assert "requirements_update" in guidance["requirements"]
    assert "semantic typed operation" in guidance["efficiency"]


def _allow_incident_lookup(monkeypatch, incident_id):
    monkeypatch.setattr(
        incident_registry, "incident_project_scope",
        lambda _project, _root: "test-scope",
    )
    monkeypatch.setattr(
        incident_registry, "get_incident",
        lambda _scope, requested: {"incident_id": requested}
        if requested == incident_id else None,
    )


def test_native_incident_note_preserves_intrinsic_incident_id(monkeypatch,tmp_path:Path):
    incident_id="inc_"+"a"*24
    _allow_incident_lookup(monkeypatch,incident_id)
    seen={}
    async def fake(root,project,action,receipt_surface="typed"):
        seen.update(root=root,project=project,action=action,receipt_surface=receipt_surface)
        return {"status":"ok","incident":{"incident_id":action["incident_id"]}}
    monkeypatch.setattr(gateway,"run_project_action",fake)
    out=run(gateway.run_direct_ops_v2(
        str(tmp_path),"p","project_action","incident_note",
        {"incident_id":incident_id,"note":"verified","note_kind":"verification"},
    ))
    assert out["status"]=="ok"
    assert seen["action"]["incident_id"]==incident_id
    assert seen["action"]["kind"]=="incident_note"
    assert seen["receipt_surface"]=="direct_ops_v2"


def test_native_incident_get_preserves_intrinsic_incident_id(monkeypatch,tmp_path:Path):
    incident_id="inc_"+"b"*24
    _allow_incident_lookup(monkeypatch,incident_id)
    seen={}
    async def fake(root,project,checks,receipt_surface="typed"):
        seen.update(root=root,project=project,checks=checks,receipt_surface=receipt_surface)
        return {"execution":"direct","results":[{"id":"direct_ops_v2","status":"ok"}]}
    monkeypatch.setattr(gateway,"run_project_probe",fake)
    out=run(gateway.run_direct_ops_v2(
        str(tmp_path),"p","project_probe","incident_get",
        {"incident_id":incident_id},
    ))
    assert out["execution"]=="direct"
    assert seen["checks"][0]["incident_id"]==incident_id
    assert seen["checks"][0]["kind"]=="incident_get"
    assert seen["receipt_surface"]=="direct_ops_v2"


def test_context_incident_id_is_stripped_from_nonincident_native_action(monkeypatch,tmp_path:Path):
    incident_id="inc_"+"c"*24
    _allow_incident_lookup(monkeypatch,incident_id)
    seen={}
    async def fake(root,project,action,receipt_surface="typed"):
        seen.update(action=action,receipt_surface=receipt_surface)
        return {"status":"ok"}
    monkeypatch.setattr(gateway,"run_project_action",fake)
    out=run(gateway.run_direct_ops_v2(
        str(tmp_path),"p","project_action","write_text",
        {"path":"x.txt","content":"x","incident_id":incident_id},
    ))
    assert out["status"]=="ok"
    assert "incident_id" not in seen["action"]
    assert seen["action"]=={"kind":"write_text","path":"x.txt","content":"x"}


def test_cache_stable_stage_exact_base_accepts_pinned_empty_payload(monkeypatch, tmp_path: Path):
    # The old stand-alone MCP action has cached minLength=1 in older clients;
    # this direct_ops_v2 path validates the CURRENT server schema.
    import hashlib
    from types import SimpleNamespace
    repo = tmp_path / "repo"
    repo.mkdir()
    import subprocess
    subprocess.run(["/usr/bin/git", "init", "-q", str(repo)], check=True)
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "version": 1,
        "projects": {"p": {
            "github_repo": "o/r", "remotes": {"origin": "o/r"},
            "services": {}, "logs": {},
            "roots": {"source": str(repo)}, "health": {},
            "runtimes": {}, "runtime_files": {},
            "config_presence": {}, "project_actions": {},
        }},
    }))
    digest = hashlib.sha256(b"").hexdigest()
    staged = {}

    def stage(root, project, base, patch, patch_sha256, *, workspace_key=None):
        staged.update(root=root, project=project, base=base,
                      patch=patch, sha=patch_sha256, workspace_key=workspace_key)
        return {"handoffId": "src_" + "a" * 24,
                "baseSha": base, "patchSha256": patch_sha256,
                "changedFiles": [], "baseOnly": True, "reused": False}

    monkeypatch.setattr(actions, "stage_source_handoff", stage)
    payload = {"base_sha": "b" * 40, "patch": "", "patch_sha256": digest,
               "workspace_key": "launcher-request-1"}
    validator = Draft202012Validator(actions.PROJECT_ACTION_INPUT_SCHEMA)
    assert not list(validator.iter_errors({
        "project": "p", "action": {"kind": "stage_source_handoff", **payload},
    }))
    assert list(validator.iter_errors({
        "project": "p", "action": {"kind": "stage_source_handoff",
            **payload, "workspace_key": " "},
    }))
    assert list(validator.iter_errors({
        "project": "p", "action": {"kind": "stage_source_handoff",
            **payload, "workspace_key": "x" * 129},
    }))
    assert list(validator.iter_errors({
        "project": "p", "action": {"kind": "stage_source_handoff",
            **payload, "source_path": "/etc/shadow"},
    }))

    result = run(actions.run_project_action(
        str(repo), "p", {"kind": "stage_source_handoff", **payload},
        config_path=cfg,
    ))
    assert result["status"] == "ok"
    assert result["baseOnly"] is True
    assert staged["project"] == "p"
    assert staged["patch"] == ""
    assert staged["sha"] == digest
    assert staged["workspace_key"] == "launcher-request-1"
    assert staged["root"] == repo.resolve()


def test_cache_stable_gateway_maps_stage_exact_base_to_typed_operation(monkeypatch, tmp_path: Path):
    seen = {}

    async def fake_action(root, project, action, **kwargs):
        seen.update(root=root, project=project, action=action)
        return {"status": "ok", "handoffId": "src_" + "b" * 24}

    monkeypatch.setattr(gateway, "run_project_action", fake_action)
    result = run(gateway.run_direct_ops_v2(
        str(tmp_path), "p", "project_action", "stage_source_handoff",
        {"base_sha": "f" * 40, "patch": "",
         "patch_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
         "workspace_key": "launcher-request-1"},
    ))
    assert result["status"] == "ok"
    assert seen["action"]["kind"] == "stage_source_handoff"
    assert seen["action"]["patch"] == ""
    assert seen["action"]["workspace_key"] == "launcher-request-1"


TASK_WORK_ID = "work_" + "d" * 24


def _bind_task_context(monkeypatch, work_id=TASK_WORK_ID):
    import process_recovery

    monkeypatch.setattr(
        process_recovery, "resolve_context",
        lambda _root, _metadata: {"work_id": work_id},
    )
    return process_recovery


def test_gateway_routes_task_project_probe_to_owned_worktree(monkeypatch, tmp_path: Path):
    canonical = tmp_path / "canonical"
    worktree = tmp_path / "task-worktree"
    canonical.mkdir()
    worktree.mkdir()
    _bind_task_context(monkeypatch)
    seen = {}

    def resolve(root, project, work_id):
        seen["resolver"] = (root, project, work_id)
        return str(worktree)

    async def fake(root, project, checks, receipt_surface="typed"):
        seen.update(root=root, project=project, checks=checks, receipt_surface=receipt_surface)
        return {"execution": "direct", "results": [{"id": "direct_ops_v2", "status": "ok"}]}

    monkeypatch.setattr(gateway, "resolve_active_worktree", resolve)
    monkeypatch.setattr(gateway, "run_project_probe", fake)
    out = run(gateway.run_direct_ops_v2(
        str(canonical), "p", "project_probe", "capabilities",
        {"work_id": TASK_WORK_ID},
    ))
    assert out["execution"] == "direct"
    assert seen["resolver"] == (str(canonical), "p", TASK_WORK_ID)
    assert seen["root"] == str(worktree)
    assert seen["checks"] == [{"id": "direct_ops_v2", "kind": "capabilities"}]


def test_gateway_routes_task_project_action_but_keeps_recovery_on_canonical_root(
    monkeypatch, tmp_path: Path,
):
    canonical = tmp_path / "canonical"
    worktree = tmp_path / "task-worktree"
    canonical.mkdir()
    worktree.mkdir()
    _bind_task_context(monkeypatch)
    seen = {}

    monkeypatch.setattr(
        gateway, "resolve_active_worktree",
        lambda root, project, work_id: str(worktree),
    )

    async def fake(root, project, action, receipt_surface="typed", recovery_root=None):
        seen.update(
            root=root, project=project, action=action,
            receipt_surface=receipt_surface, recovery_root=recovery_root,
        )
        return {"status": "ok"}

    monkeypatch.setattr(gateway, "run_project_action", fake)
    out = run(gateway.run_direct_ops_v2(
        str(canonical), "p", "project_action", "write_text",
        {"work_id": TASK_WORK_ID, "path": "feature.py", "content": "pass\n"},
    ))
    assert out["status"] == "ok"
    assert seen["root"] == str(worktree)
    assert seen["recovery_root"] == str(canonical)
    assert seen["action"] == {
        "kind": "write_text", "path": "feature.py", "content": "pass\n"
    }


def test_gateway_preserves_legacy_canonical_root_when_no_worktree_receipt(
    monkeypatch, tmp_path: Path,
):
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    _bind_task_context(monkeypatch)
    seen = {}

    monkeypatch.setattr(gateway, "resolve_active_worktree", lambda *_args: None)

    async def fake(root, project, checks, receipt_surface="typed"):
        seen["root"] = root
        return {"execution": "direct", "results": []}

    monkeypatch.setattr(gateway, "run_project_probe", fake)
    run(gateway.run_direct_ops_v2(
        str(canonical), "p", "project_probe", "capabilities",
        {"work_id": TASK_WORK_ID},
    ))
    assert seen["root"] == str(canonical)


def test_gateway_rejects_stale_worktree_receipt_before_any_project_action(
    monkeypatch, tmp_path: Path,
):
    from direct_probe_core import ProbeError

    canonical = tmp_path / "canonical"
    canonical.mkdir()
    _bind_task_context(monkeypatch)
    called = False

    def stale(*_args):
        raise ProbeError("worktree_unregistered", "stale managed worktree receipt", status="denied")

    async def fake(*_args, **_kwargs):
        nonlocal called
        called = True
        return {"status": "ok"}

    monkeypatch.setattr(gateway, "resolve_active_worktree", stale)
    monkeypatch.setattr(gateway, "run_project_action", fake)
    with pytest.raises(ProbeError, match="stale managed worktree receipt"):
        run(gateway.run_direct_ops_v2(
            str(canonical), "p", "project_action", "write_text",
            {"work_id": TASK_WORK_ID, "path": "feature.py", "content": "pass\n"},
        ))
    assert called is False


def test_gateway_keeps_managed_worktree_lifecycle_on_canonical_root(
    monkeypatch, tmp_path: Path,
):
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    _bind_task_context(monkeypatch)
    seen = {}

    def unexpected_resolver(*_args):
        pytest.fail("lifecycle actions must stay anchored at canonical root")

    async def fake(root, project, action, receipt_surface="typed"):
        seen.update(root=root, project=project, action=action)
        return {"status": "ok"}

    monkeypatch.setattr(gateway, "resolve_active_worktree", unexpected_resolver)
    monkeypatch.setattr(gateway, "run_project_action", fake)
    out = run(gateway.run_direct_ops_v2(
        str(canonical), "p", "project_action", "managed_worktree",
        {"work_id": TASK_WORK_ID, "mode": "status", "task_ref": TASK_WORK_ID},
    ))
    assert out["status"] == "ok"
    assert seen["root"] == str(canonical)
    assert seen["action"]["kind"] == "managed_worktree"


def test_project_action_recovery_root_separates_ledger_from_execution_root(
    monkeypatch, tmp_path: Path,
):
    import process_recovery

    canonical = tmp_path / "canonical"
    worktree = tmp_path / "task-worktree"
    canonical.mkdir()
    worktree.mkdir()
    seen = {}

    async def fake_recorded_call(root, project, plane, action, call):
        seen["ledger_root"] = root
        seen["plane"] = plane
        return await call()

    async def fake_legacy(root, project, action, **_kwargs):
        seen["execution_root"] = root
        return {"status": "ok"}

    monkeypatch.setattr(process_recovery, "recorded_call", fake_recorded_call)
    monkeypatch.setattr(actions, "_legacy_run_project_action", fake_legacy)
    out = run(actions.run_project_action(
        str(worktree), "p", {"kind": "write_text"},
        recovery_root=str(canonical),
    ))
    assert out["status"] == "ok"
    assert seen == {
        "ledger_root": str(canonical),
        "plane": "project_action",
        "execution_root": str(worktree),
    }


def test_gateway_routes_write_and_run_tool_to_worktree_and_checks_expected_head_there(
    monkeypatch, tmp_path: Path,
):
    import subprocess

    canonical = tmp_path / "canonical"
    worktree = tmp_path / "task-worktree"

    def init_repo(root: Path, filename: str, content: str) -> str:
        root.mkdir()
        subprocess.run(["/usr/bin/git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(root), "config", "user.name", "Fixture"], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(root), "config", "user.email", "fixture@example.invalid"], check=True)
        (root / filename).write_text(content, encoding="utf-8")
        subprocess.run(["/usr/bin/git", "-C", str(root), "add", filename], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(root), "commit", "-qm", "Initial"], check=True)
        return subprocess.run(
            ["/usr/bin/git", "-C", str(root), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    canonical_head = init_repo(canonical, "canonical.txt", "canonical bytes\n")
    worktree_head = init_repo(worktree, "task.txt", "task bytes\n")
    assert canonical_head != worktree_head

    _bind_task_context(monkeypatch)
    monkeypatch.setattr(
        gateway, "resolve_active_worktree",
        lambda root, project, work_id: str(worktree),
    )
    seen = []

    async def verify_expected_head_on_execution_root(
        root, project, action, receipt_surface="typed", recovery_root=None,
    ):
        await actions._guard_expected_head(Path(root), action)
        seen.append({
            "root": root,
            "project": project,
            "action": action,
            "recovery_root": recovery_root,
        })
        return {"status": "ok"}

    monkeypatch.setattr(gateway, "run_project_action", verify_expected_head_on_execution_root)

    for operation, payload in (
        ("write_text", {
            "path": "new-feature.py", "content": "pass\n",
            "expected_head": worktree_head,
        }),
        ("run_tool", {
            "tool": "pytest", "path": "tests/test_feature.py",
            "args": ["-q"], "timeout_seconds": 30,
            "expected_head": worktree_head,
        }),
    ):
        result = run(gateway.run_direct_ops_v2(
            str(canonical), "p", "project_action", operation,
            {"work_id": TASK_WORK_ID, **payload},
        ))
        assert result["status"] == "ok"

    assert [item["root"] for item in seen] == [str(worktree), str(worktree)]
    assert [item["recovery_root"] for item in seen] == [str(canonical), str(canonical)]
    assert [item["action"]["kind"] for item in seen] == ["write_text", "run_tool"]
    assert subprocess.run(
        ["/usr/bin/git", "-C", str(canonical), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip() == canonical_head
    assert (canonical / "canonical.txt").read_text(encoding="utf-8") == "canonical bytes\n"
    assert (canonical / "new-feature.py").exists() is False
    assert (worktree / "new-feature.py").exists() is False

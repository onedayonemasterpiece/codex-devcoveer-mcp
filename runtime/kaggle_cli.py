from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import tempfile
from pathlib import Path
from typing import Any

HOME = Path("/home/dev")
PROJECTS_ROOT = HOME / "projects"
KAGGLE_EXECUTABLE = HOME / ".local/bin/kaggle"
PROFILE_SOURCES: dict[str, dict[str, str]] = {
    "richss777": {
        "source": "env",
        "path": str(HOME / ".env"),
        "alias": "rich",
    },
    "zigomaro": {
        "source": "env",
        "path": str(HOME / ".env"),
        "alias": "zigomaro",
        "username_key": "KAGGLE_RKB_USERNAME",
        "key_key": "KAGGLE_RKB_KEY",
        "api_token_key": "KAGGLE_RKB_API_TOKEN",
    },
}
PROFILE_ALIASES = {"rich": "richss777", "richss777": "richss777", "zigomaro": "zigomaro"}
PROJECT_PROFILE_PREFIXES = (("events-bot", "richss777"),)
DEFAULT_PROFILE = "zigomaro"
_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")


class KaggleCLIError(RuntimeError):
    def __init__(self, category: str, message: str, *, status: str = "error") -> None:
        super().__init__(message)
        self.category = category
        self.status = status


KAGGLE_PROFILES_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

KAGGLE_CLI_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "project": {
            "type": "string",
            "minLength": 1,
            "maxLength": 128,
            "description": (
                "DevCoveer project id. The server routes events-bot* projects to richss777 "
                "and all other projects to zigomaro, and runs the CLI in that project directory."
            ),
        },
        "profile": {
            "type": "string",
            "enum": ["rich", "richss777", "zigomaro"],
            "description": "Optional explicit Kaggle profile; overrides project routing.",
        },
        "argv": {
            "type": "array",
            "minItems": 1,
            "maxItems": 128,
            "items": {"type": "string", "maxLength": 8192},
            "description": (
                "Arguments passed unchanged to the installed kaggle executable, excluding the "
                "executable name. No shell is involved."
            ),
        },
        "timeout_seconds": {
            "type": "integer",
            "minimum": 1,
            "maximum": 3600,
            "default": 300,
        },
    },
    "required": ["argv"],
    "additionalProperties": False,
}


def _canonical_profile(profile: str) -> str:
    value = PROFILE_ALIASES.get(profile.strip().lower())
    if value is None:
        raise KaggleCLIError("unknown_profile", f"Unknown Kaggle profile: {profile!r}", status="denied")
    return value


def _normalise_legacy_value(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    result = value.strip()
    # The canonical legacy kaggle.json currently stores JSON-encoded strings
    # inside JSON strings. Decode at most twice; never include the value in errors.
    for _ in range(2):
        if len(result) >= 2 and result[0] == result[-1] and result[0] in {"'", '"'}:
            try:
                decoded = json.loads(result) if result[0] == '"' else result[1:-1]
            except (json.JSONDecodeError, TypeError):
                decoded = result[1:-1]
            if not isinstance(decoded, str) or decoded == result:
                break
            result = decoded.strip()
        else:
            break
    return result


def _read_env_file(path: Path, allowed_keys: set[str] | None = None) -> dict[str, str]:
    values: dict[str, str] = {}
    allowed = allowed_keys or {"KAGGLE_USERNAME", "KAGGLE_KEY", "KAGGLE_API_TOKEN"}
    if not path.is_file():
        return values
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, separator, raw_value = line.partition("=")
        if not separator or name.strip() not in allowed:
            continue
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[name.strip()] = value
    return values


def _load_credentials(profile: str) -> tuple[str, str, str]:
    canonical = _canonical_profile(profile)
    config = PROFILE_SOURCES[canonical]
    path = Path(config["path"])
    credential_type = "legacy_key"
    secret = ""
    try:
        if config["source"] == "env":
            username_key = config.get("username_key", "KAGGLE_USERNAME")
            key_key = config.get("key_key", "KAGGLE_KEY")
            api_token_key = config.get("api_token_key", "KAGGLE_API_TOKEN")
            values = _read_env_file(path, {username_key, key_key, api_token_key})
            username = _normalise_legacy_value(values.get(username_key, ""))
            api_token = _normalise_legacy_value(values.get(api_token_key, ""))
            legacy_key = _normalise_legacy_value(values.get(key_key, ""))
            if api_token:
                credential_type, secret = "api_token", api_token
            else:
                secret = legacy_key
        elif config["source"] == "json":
            if not path.is_file():
                raise KaggleCLIError(
                    "profile_unavailable",
                    f"Kaggle profile {canonical!r} is not configured (credential file missing).",
                    status="unavailable",
                )
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("credential document is not an object")
            username = _normalise_legacy_value(data.get("username"))
            token_path = Path(config.get("api_token_path") or (path.parent / "access_token"))
            if token_path.is_file():
                api_token = _normalise_legacy_value(token_path.read_text(encoding="utf-8"))
            else:
                api_token = ""
            if api_token:
                credential_type, secret = "api_token", api_token
            else:
                secret = _normalise_legacy_value(data.get("key"))
        else:
            raise KaggleCLIError("profile_config", f"Unsupported source for Kaggle profile {canonical!r}.")
    except KaggleCLIError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise KaggleCLIError(
            "profile_unavailable",
            f"Kaggle profile {canonical!r} could not be read.",
            status="unavailable",
        ) from None

    if not username or not secret or not _USERNAME_RE.fullmatch(username):
        raise KaggleCLIError(
            "profile_unavailable",
            f"Kaggle profile {canonical!r} does not contain usable credentials.",
            status="unavailable",
        )
    if username.casefold() != canonical.casefold():
        raise KaggleCLIError(
            "profile_identity_mismatch",
            f"Kaggle profile {canonical!r} resolved to a different username; refusing to route it.",
            status="denied",
        )
    return username, credential_type, secret


def _profile_for_project(project: str) -> str:
    name = project.strip()
    for prefix, profile in PROJECT_PROFILE_PREFIXES:
        if name == prefix or name.startswith(prefix + "-"):
            return profile
    return DEFAULT_PROFILE


def _project_cwd(project: str | None) -> Path:
    if not project:
        return HOME
    if not _PROJECT_RE.fullmatch(project):
        raise KaggleCLIError("invalid_project", "project must be a single DevCoveer project id, not a path.", status="denied")
    root = PROJECTS_ROOT.resolve(strict=True)
    candidate = PROJECTS_ROOT / project
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        raise KaggleCLIError(
            "project_not_found",
            f"DevCoveer project directory does not exist: {project!r}.",
            status="not_found",
        ) from None
    if resolved.parent != root or not resolved.is_dir():
        raise KaggleCLIError(
            "project_path_denied",
            f"Project does not resolve to a direct child of {root}.",
            status="denied",
        )
    return resolved


def get_kaggle_profiles() -> dict[str, Any]:
    profiles: list[dict[str, Any]] = []
    for profile, config in PROFILE_SOURCES.items():
        try:
            username, credential_type, _secret = _load_credentials(profile)
            configured = True
            identity = username
            error = None
        except KaggleCLIError as exc:
            configured = False
            identity = None
            error = {"category": exc.category, "message": str(exc)}
        profiles.append({
            "id": profile,
            "username": identity,
            "aliases": [config["alias"]] if config.get("alias") != profile else [],
            "source": config["source"],
            "credential_type": credential_type if configured else None,
            "configured": configured,
            "error": error,
        })
    return {
        "status": "ok",
        "profiles": profiles,
        "project_routing": [
            {"project_prefix": prefix, "profile": profile}
            for prefix, profile in PROJECT_PROFILE_PREFIXES
        ],
        "default_profile": DEFAULT_PROFILE,
        "note": "configured means credentials are present; live Kaggle API access is tested by kaggle_cli.",
    }


async def run_kaggle_cli(arguments: dict[str, Any]) -> dict[str, Any]:
    argv = arguments.get("argv")
    if not isinstance(argv, list) or not argv or any(not isinstance(item, str) or "\x00" in item for item in argv):
        raise KaggleCLIError("invalid_argv", "argv must be a non-empty array of strings.", status="denied")
    if not argv[0].strip():
        raise KaggleCLIError("invalid_argv", "argv[0] must not be empty.", status="denied")
    if argv[0].strip().lower() == "auth":
        raise KaggleCLIError(
            "authentication_managed",
            "Kaggle authentication commands are intentionally not exposed; use a configured profile.",
            status="denied",
        )
    if "profile" in arguments and arguments.get("profile"):
        selected = _canonical_profile(str(arguments["profile"]))
    elif arguments.get("project"):
        selected = _profile_for_project(str(arguments["project"]))
    else:
        raise KaggleCLIError(
            "profile_required",
            "Pass either project for automatic routing or profile for explicit profile selection.",
            status="denied",
        )

    username, credential_type, secret = _load_credentials(selected)
    cwd = _project_cwd(arguments.get("project"))
    timeout_seconds = int(arguments.get("timeout_seconds", 300))
    if timeout_seconds < 1 or timeout_seconds > 3600:
        raise KaggleCLIError("invalid_timeout", "timeout_seconds must be between 1 and 3600.", status="denied")

    executable = str(KAGGLE_EXECUTABLE)
    if not Path(executable).is_file() or not os.access(executable, os.X_OK):
        found = shutil.which("kaggle", path="/home/dev/.local/bin:/usr/local/bin:/usr/bin:/bin")
        if not found:
            raise KaggleCLIError("cli_not_found", "Kaggle CLI executable is not installed.", status="unavailable")
        executable = found

    env = os.environ.copy()
    for name in tuple(env):
        if name.startswith("KAGGLE_"):
            env.pop(name, None)
    env.update({
        "HOME": str(HOME),
        "PATH": "/home/dev/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "PYTHONUNBUFFERED": "1",
    })
    if credential_type == "api_token":
        env["KAGGLE_API_TOKEN"] = secret
    else:
        env["KAGGLE_USERNAME"] = username
        env["KAGGLE_KEY"] = secret

    command = [executable, *argv]
    with tempfile.TemporaryDirectory(prefix="devcoveer-kaggle-profile-") as config_dir:
        env["KAGGLE_CONFIG_DIR"] = config_dir
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(cwd),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise KaggleCLIError("process_start_failed", f"Could not start Kaggle CLI: {type(exc).__name__}.") from None

        timed_out = False
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError:
            timed_out = True
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(process.communicate(), timeout=3)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                stdout_bytes, stderr_bytes = await process.communicate()

    return {
        "status": "timeout" if timed_out else "completed",
        "profile": selected,
        "username": username,
        "project": arguments.get("project"),
        "argv": list(argv),
        "executable": executable,
        "cwd": str(cwd),
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "stdout": stdout_bytes.decode("utf-8", errors="replace"),
        "stderr": stderr_bytes.decode("utf-8", errors="replace"),
    }

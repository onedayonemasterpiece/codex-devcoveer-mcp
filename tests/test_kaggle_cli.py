from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import kaggle_cli


def test_kaggle_cli_exposes_one_tool_schema_and_two_credential_mappings() -> None:
    assert set(kaggle_cli.KAGGLE_CLI_INPUT_SCHEMA["properties"]) == {
        "project", "argv", "timeout_seconds"
    }
    assert kaggle_cli.KAGGLE_CLI_INPUT_SCHEMA["required"] == ["argv"]
    assert kaggle_cli._credential_keys("richss777") == (
        "KAGGLE_USERNAME", "KAGGLE_KEY", "KAGGLE_API_TOKEN"
    )
    assert kaggle_cli._credential_keys("zigomaro") == (
        "KAGGLE_RKB_USERNAME", "KAGGLE_RKB_KEY", "KAGGLE_RKB_API_TOKEN"
    )


def test_project_routing_uses_events_bot_account_only_for_events_bot_family() -> None:
    assert kaggle_cli._profile_for_project("events-bot-new") == "richss777"
    assert kaggle_cli._profile_for_project("events-bot") == "richss777"
    assert kaggle_cli._profile_for_project("regional-knowledge-base") == "zigomaro"
    assert kaggle_cli._profile_for_project("wonderful-lections") == "zigomaro"


def test_rkb_credentials_use_the_dedicated_env_pair(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join([
            "KAGGLE_USERNAME=some-other-account",
            "KAGGLE_KEY=unrelated-key",
            "KAGGLE_API_TOKEN=unrelated-token",
            "KAGGLE_RKB_USERNAME=zigomaro",
            "KAGGLE_RKB_KEY=rkb-private-value",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(kaggle_cli, "ENV_FILE", env_path)
    assert kaggle_cli._load_credentials("zigomaro") == (
        "zigomaro", "legacy_key", "rkb-private-value"
    )


def test_legacy_values_and_rich_api_token_are_supported(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join([
            'KAGGLE_USERNAME="richss777"',
            'KAGGLE_KEY="legacy-value"',
            'KAGGLE_API_TOKEN="api-token-value"',
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(kaggle_cli, "ENV_FILE", env_path)
    assert kaggle_cli._normalise_legacy_value('"zigomaro"') == "zigomaro"
    assert kaggle_cli._load_credentials("richss777") == (
        "richss777", "api_token", "api-token-value"
    )


def test_cli_forwards_argv_and_uses_only_selected_profile_env(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "KAGGLE_USERNAME=richss777\nKAGGLE_KEY=very-private-value\n",
        encoding="utf-8",
    )
    project_dir = tmp_path / "projects" / "events-bot-new"
    project_dir.mkdir(parents=True)
    monkeypatch.setattr(kaggle_cli, "ENV_FILE", env_path)
    monkeypatch.setattr(kaggle_cli, "PROJECTS_ROOT", tmp_path / "projects")
    monkeypatch.setattr(kaggle_cli, "KAGGLE_EXECUTABLE", Path(sys.executable))
    monkeypatch.setenv("KAGGLE_KEY", "inherited-wrong-value")
    script = (
        "import json,os,sys;"
        "print(json.dumps({'argv':sys.argv[1:],'username':os.environ.get('KAGGLE_USERNAME'),"
        "'selected_key':len(os.environ.get('KAGGLE_KEY',''))==18,"
        "'config_dir_exists':os.path.isdir(os.environ.get('KAGGLE_CONFIG_DIR',''))}))"
    )
    forwarded = ["kernels", "list", "--mine", "--page-size", "1"]
    result = asyncio.run(kaggle_cli.run_kaggle_cli({
        "project": "events-bot-new",
        "argv": ["-c", script, *forwarded],
    }))
    payload = json.loads(result["stdout"])
    assert result["exit_code"] == 0
    assert result["profile"] == "richss777"
    assert payload["argv"] == forwarded
    assert payload["username"] == "richss777"
    assert payload["selected_key"] is True
    assert payload["config_dir_exists"] is True
    assert "very-private-value" not in json.dumps(result)



def test_cli_defaults_to_rkb_account_without_project(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join([
            "KAGGLE_RKB_USERNAME=zigomaro",
            "KAGGLE_RKB_KEY=x",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(kaggle_cli, "ENV_FILE", env_path)
    monkeypatch.setattr(kaggle_cli, "HOME", tmp_path)
    monkeypatch.setattr(kaggle_cli, "KAGGLE_EXECUTABLE", Path(sys.executable))
    script = (
        "import json,os; "
        "print(json.dumps({'username':os.environ.get('KAGGLE_USERNAME'),"
        "'key_present':bool(os.environ.get('KAGGLE_KEY'))}))"
    )
    result = asyncio.run(kaggle_cli.run_kaggle_cli({"argv": ["-c", script]}))
    payload = json.loads(result["stdout"])
    assert result["exit_code"] == 0
    assert result["profile"] == "zigomaro"
    assert result["username"] == "zigomaro"
    assert result["cwd"] == str(tmp_path)
    assert payload == {"username": "zigomaro", "key_present": True}

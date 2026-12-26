from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import kaggle_cli


def test_project_routing_uses_events_bot_account_only_for_events_bot_family() -> None:
    assert kaggle_cli._profile_for_project("events-bot-new") == "richss777"
    assert kaggle_cli._profile_for_project("events-bot") == "richss777"
    assert kaggle_cli._profile_for_project("regional-knowledge-base") == "zigomaro"
    assert kaggle_cli._profile_for_project("my-data-hub") == "zigomaro"
    assert kaggle_cli._profile_for_project("wonderful-lections") == "zigomaro"


def test_double_encoded_legacy_json_values_are_normalised() -> None:
    assert kaggle_cli._normalise_legacy_value('"zigomaro"') == "zigomaro"
    assert kaggle_cli._normalise_legacy_value('"a-secret-value"') == "a-secret-value"


def test_env_profile_reader_does_not_read_other_dotenv_keys(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "\n".join([
            "OTHER_API_KEY=ignored",
            "KAGGLE_USERNAME=richss777",
            "KAGGLE_KEY=opaque-value",
        ]),
        encoding="utf-8",
    )
    values = kaggle_cli._read_env_file(path)
    assert values == {"KAGGLE_USERNAME": "richss777", "KAGGLE_KEY": "opaque-value"}


def test_zigomaro_profile_uses_the_existing_rkb_env_credentials(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join([
            "KAGGLE_USERNAME=some-other-account",
            "KAGGLE_KEY=unrelated-key",
            "KAGGLE_API_TOKEN=unrelated-api-token",
            "KAGGLE_RKB_USERNAME=zigomaro",
            "KAGGLE_RKB_KEY=rkb-private-value",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setitem(
        kaggle_cli.PROFILE_SOURCES,
        "zigomaro",
        {
            "source": "env",
            "path": str(env_path),
            "alias": "zigomaro",
            "username_key": "KAGGLE_RKB_USERNAME",
            "key_key": "KAGGLE_RKB_KEY",
            "api_token_key": "KAGGLE_RKB_API_TOKEN",
        },
    )
    assert kaggle_cli._load_credentials("zigomaro") == (
        "zigomaro", "legacy_key", "rkb-private-value"
    )


def test_json_profile_reader_normalises_legacy_wrapped_values(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "kaggle.json"
    path.write_text(json.dumps({"username": '"zigomaro"', "key": '"opaque-value"'}), encoding="utf-8")
    monkeypatch.setitem(
        kaggle_cli.PROFILE_SOURCES,
        "zigomaro",
        {"source": "json", "path": str(path), "alias": "zigomaro"},
    )
    assert kaggle_cli._load_credentials("zigomaro") == ("zigomaro", "legacy_key", "opaque-value")


def test_api_token_env_takes_precedence_over_legacy_key(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join([
            "KAGGLE_USERNAME=richss777",
            "KAGGLE_KEY=legacy-value",
            "KAGGLE_API_TOKEN=api-token-value",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setitem(
        kaggle_cli.PROFILE_SOURCES,
        "richss777",
        {"source": "env", "path": str(env_path), "alias": "rich"},
    )
    assert kaggle_cli._load_credentials("richss777") == (
        "richss777", "api_token", "api-token-value"
    )


def test_json_access_token_file_takes_precedence(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "kaggle.json"
    path.write_text(json.dumps({"username": "zigomaro", "key": "stale-key"}), encoding="utf-8")
    token_path = tmp_path / "access_token"
    token_path.write_text("fresh-api-token", encoding="utf-8")
    monkeypatch.setitem(
        kaggle_cli.PROFILE_SOURCES,
        "zigomaro",
        {"source": "json", "path": str(path), "alias": "zigomaro", "api_token_path": str(token_path)},
    )
    assert kaggle_cli._load_credentials("zigomaro") == (
        "zigomaro", "api_token", "fresh-api-token"
    )


def test_profiles_output_never_contains_credential_value(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(["KAGGLE_USERNAME=richss777", "KAGGLE_KEY=very-private-value"]),
        encoding="utf-8",
    )
    json_path = tmp_path / "kaggle.json"
    json_path.write_text(json.dumps({"username": "zigomaro", "key": "other-private-value"}), encoding="utf-8")
    monkeypatch.setitem(
        kaggle_cli.PROFILE_SOURCES, "richss777",
        {"source": "env", "path": str(env_path), "alias": "rich"},
    )
    monkeypatch.setitem(
        kaggle_cli.PROFILE_SOURCES, "zigomaro",
        {"source": "json", "path": str(json_path), "alias": "zigomaro"},
    )
    payload = json.dumps(kaggle_cli.get_kaggle_profiles())
    assert "richss777" in payload and "zigomaro" in payload
    assert "very-private-value" not in payload
    assert "other-private-value" not in payload


def test_cli_forwards_argv_and_profile_environment_without_returning_secret(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(["KAGGLE_USERNAME=richss777", "KAGGLE_KEY=very-private-value"]),
        encoding="utf-8",
    )
    project_dir = tmp_path / "projects" / "events-bot-new"
    project_dir.mkdir(parents=True)
    monkeypatch.setitem(
        kaggle_cli.PROFILE_SOURCES, "richss777",
        {"source": "env", "path": str(env_path), "alias": "rich"},
    )
    monkeypatch.setattr(kaggle_cli, "PROJECTS_ROOT", tmp_path / "projects")
    monkeypatch.setattr(kaggle_cli, "KAGGLE_EXECUTABLE", Path(sys.executable))
    script = (
        "import json,os,sys;"
        "print(json.dumps({'argv':sys.argv[1:],'username':os.environ.get('KAGGLE_USERNAME'),"
        "'config_dir_exists':os.path.isdir(os.environ.get('KAGGLE_CONFIG_DIR',''))}))"
    )
    forwarded = ["kernels", "list", "--mine", "--page-size", "1"]
    result = asyncio.run(
        kaggle_cli.run_kaggle_cli({
            "project": "events-bot-new",
            "argv": ["-c", script, *forwarded],
        })
    )
    payload = json.loads(result["stdout"])
    assert result["exit_code"] == 0
    assert result["profile"] == "richss777"
    assert payload["argv"] == forwarded
    assert payload["username"] == "richss777"
    assert payload["config_dir_exists"] is True
    assert "very-private-value" not in json.dumps(result)


def test_cli_requires_explicit_project_or_profile() -> None:
    try:
        asyncio.run(kaggle_cli.run_kaggle_cli({"argv": ["kernels", "list"]}))
    except kaggle_cli.KaggleCLIError as exc:
        assert exc.category == "profile_required"
    else:
        raise AssertionError("profile routing without project/profile must fail")

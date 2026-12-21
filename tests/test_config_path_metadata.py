import asyncio
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
import direct_probe_host_runtime as runtime
from direct_probe_core import ProbeError

KEY = 'RKB_VIBEPUBLISH_GRANT_FILE'
ROOT = '/home/dev/.local/state/regional-knowledge-base'


def binding(path, opt_in=True):
    cfg = {'path': str(path), 'keys': [KEY]}
    if opt_in:
        cfg['path_metadata_keys'] = {KEY: ROOT}
    return {'config_presence': {'archive_grant_path': cfg}}


def test_path_metadata_only_opt_in_and_does_not_open_target(tmp_path):
    source = tmp_path / 'service.env'
    source.write_text(f'{KEY}="{ROOT}/nonexistent.json"\nSECRET=do-not-return\n')
    check = {'source': 'archive_grant_path', 'keys': [KEY]}
    old = asyncio.run(runtime._config_metadata(binding(source, False), check))
    assert old['keys'][0]['kind'] == 'opaque'
    result = asyncio.run(runtime._config_metadata(binding(source), check))
    assert result['keys'][0]['path'] == ROOT + '/nonexistent.json'
    assert result['path_metadata_returned'] is True
    assert result['values_returned'] is False
    assert result['hashes_returned'] is False
    assert 'do-not-return' not in json.dumps(result)
    with pytest.raises(ProbeError):
        asyncio.run(runtime._config_metadata(binding(source), {**check, 'keys': ['SECRET']}))


@pytest.mark.parametrize('value', [
    'https://host/token?secret=x', 'secret-token', '../grant.json',
    ROOT + '/../other/grant.json', ROOT + '/./grant.json',
    ROOT + '/grant.json?token=secret', ROOT + '/grant.json#secret',
    '/etc/passwd', ROOT + '-other/grant.json', ROOT + '/grant token.json',
    ROOT + '/grant.json\nSECRET=x', ROOT + '//grant.json',
])
def test_invalid_path_is_opaque(value):
    row = runtime._safe_path_metadata(KEY, value, ROOT)
    assert row['kind'] == 'opaque'
    assert 'path' not in row


def test_missing_and_invalid_opt_in(tmp_path):
    source = tmp_path / 'service.env'
    source.write_text('')
    check = {'source': 'archive_grant_path', 'keys': [KEY]}
    assert asyncio.run(runtime._config_metadata(binding(source), check))['keys'][0]['kind'] == 'missing'
    cfg = binding(source)
    cfg['config_presence']['archive_grant_path']['path_metadata_keys']['SECRET'] = ROOT
    with pytest.raises(ProbeError):
        asyncio.run(runtime._config_metadata(cfg, check))


def test_rkb_registration_is_limited_to_approved_controller_and_one_reader_target():
    config = json.loads((Path(__file__).resolve().parents[1] / 'runtime/direct_probe_config.json').read_text())
    rkb = config['projects']['regional-knowledge-base']
    # The existing controller metadata approval remains unchanged.
    # This production rollout adds only the exact MCP restart target and reader file.
    reader_path = (
        '/home/dev/.local/share/regional-knowledge-base/releases/'
        '62d9700ad41949c8612ccd3b6fb69f8ac54b7b0d/source/src/regional_knowledge/'
        'import_activity_reader.py'
    )
    assert set(rkb) == {
        'config_presence', 'github_repo', 'services', 'logs', 'runtime_files', 'host_files',
    }
    assert rkb['github_repo'] == 'onedayonemasterpiece/regional-knowledge-base'
    assert rkb['services'] == {
        'bge_controller': {
            'unit': 'regional-knowledge-bge-controller.service', 'scope': 'user',
            'safe_environment_keys': [],
        },
        'mcp': {
            'unit': 'regional-knowledge-base.service', 'scope': 'user',
            'safe_environment_keys': [
                'RKB_IMPORT_ACTIVITY_CONFIG', 'PYTHONPATH',
                'RKB_PROJECTS_HUB_READER_CONFIG', 'RKB_RELEASE_SHA',
            ],
        },
    }
    assert rkb['logs'] == {'bge_controller': {
        'type': 'journal', 'service': 'bge_controller',
    }}
    assert rkb['config_presence'] == {'archive_grant_path': {
        'path': ROOT + '/service.env', 'keys': [KEY],
        'path_metadata_keys': {KEY: ROOT},
    }}
    assert rkb['runtime_files'] == {'import_activity_reader': reader_path}
    descriptor_path = '/home/dev/.local/state/regional-knowledge-base/launcher-import-activity.json'
    service_env_path = (
        '/home/dev/.local/share/regional-knowledge-base/releases/'
        '62d9700ad41949c8612ccd3b6fb69f8ac54b7b0d/'
        'runtime959-regional-knowledge-base.service.env'
    )
    assert rkb['host_files'] == {
        'import_activity_reader': {'path': reader_path, 'mode': 0o644},
        'import_activity_descriptor': {'path': descriptor_path, 'mode': 0o600},
        'mcp_service_env': {'path': service_env_path, 'mode': 0o600},
    }


def test_launcher_relay_registration_exposes_only_nonsecret_rkb_activity_metadata():
    config = json.loads((Path(__file__).resolve().parents[1] / 'runtime/direct_probe_config.json').read_text())
    launcher = config['projects']['chatgpt-mcp-launcher']
    assert launcher == {
        'services': {
            'relay': {
                'unit': 'chatgpt-launcher.service',
                'scope': 'user',
                'safe_environment_keys': [
                    'LAUNCHER_RKB_ACTIVITY_URL',
                    'LAUNCHER_RKB_SERVICE_CREDENTIAL_ID',
                    'LAUNCHER_RKB_SERVICE_CREDENTIAL_EPOCH',
                ],
            },
        },
        'host_files': {
            'relay_release_override': {
                'path': '/home/dev/.config/systemd/user/chatgpt-launcher.service.d/zz-rkb-six-hour-work123.conf',
                'mode': 0o600,
            },
        },
    }
    assert 'LAUNCHER_RKB_ACTIVITY_TOKEN' not in launcher['services']['relay']['safe_environment_keys']

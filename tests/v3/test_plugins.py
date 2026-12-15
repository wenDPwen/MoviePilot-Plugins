import inspect
import json
import logging
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.plugin.inventory import PluginCandidateInventoryReader
from app.domain.plugin import check_plugin_system_version
from app.runtime.compat.diagnostics import (
    configure_legacy_import_diagnostics, reset_legacy_import_diagnostics, scan_plugin_legacy_imports,
)
from app.runtime.extensions.plugin.loader import PluginLoader
from app.schemas.token import TokenPayload
from app.schemas.types import MessageType
from app.sdk import scheduler
from app.sdk.plugin import _PluginBase
from app.sdk.security import verify_token


ROOT = Path(__file__).resolve().parents[2]
MARKET = json.loads((ROOT / 'package.v3.json').read_text())
LEGACY = json.loads((ROOT / 'package.v2.json').read_text())


def test_v3_market_selects_only_dedicated_versions():
    indexes = {'v3': MARKET, 'v2': LEGACY}
    reader = PluginCandidateInventoryReader(market_loader=lambda repo, generation, force: indexes.get(generation))
    inventory = reader.load(['https://github.com/wenDPwen/MoviePilot-Plugins'])
    current, legacy, base = inventory.market_reads
    assert {candidate.plugin_id for candidate in current.candidates} == set(MARKET)
    assert not legacy.candidates and not base.candidates
    for candidate in current.candidates:
        assert candidate.package_generation == 'v3'
        assert check_plugin_system_version(candidate.dto, current_version='3.3.4')[0]
        assert not check_plugin_system_version(candidate.dto, current_version='3.0.0')[0]


def test_no_legacy_imports():
    warnings = []
    configure_legacy_import_diagnostics(enabled=True, emitter=warnings.append)
    try:
        for identifier in MARKET:
            scan_plugin_legacy_imports(identifier, ROOT / 'plugins.v3' / identifier.lower())
        assert not warnings
    finally:
        reset_legacy_import_diagnostics()


@pytest.fixture(scope='session')
def classes():
    loader = PluginLoader(plugins_root=ROOT / 'plugins.v3', import_preparer=Mock(),
                          import_scanner=Mock(), log=logging.getLogger('test.plugins'))
    loaded = loader.load(None, list(MARKET), lambda candidate: issubclass(candidate, _PluginBase)
                         and not inspect.isabstract(candidate))
    plugins = {candidate.__name__: candidate for candidate in loaded}
    assert plugins.keys() == MARKET.keys() == LEGACY.keys()
    return plugins


@pytest.mark.parametrize('identifier', MARKET)
def test_market_and_lifecycle(classes, identifier):
    plugin = classes[identifier]()
    entry = MARKET[identifier]
    assert LEGACY[identifier]['v3'] is False
    assert entry['version'] == plugin.plugin_version
    assert entry['system_version'] == '>=3.1.0'
    assert entry['name'] == plugin.plugin_name
    assert entry['icon'] == plugin.plugin_icon
    assert entry['description'] == plugin.plugin_desc
    assert next(iter(entry['history'])) == f'v{plugin.plugin_version}'
    assert plugin.plugin_config_prefix == identifier.lower() + '_'
    plugin.init_plugin({'enabled': True})
    assert len(plugin.get_service()) == 1
    assert plugin.get_service()[0]['func'] == plugin.check
    form, defaults = plugin.get_form()
    assert form and not defaults['onlyonce']
    json.dumps(plugin.get_page())
    plugin.init_plugin({'enabled': False})
    assert not plugin.get_state() and not plugin.get_service()
    plugin.stop_service()


@pytest.mark.parametrize('identifier', MARKET)
def test_empty_config_disables_scheduled_jobs(classes, identifier):
    plugin = classes[identifier]()
    plugin.init_plugin({'enabled': True})
    assert plugin.get_state() and plugin.get_service()
    plugin.init_plugin({})
    assert not plugin.get_state() and not plugin.get_service()
    plugin.stop_service()


@pytest.mark.parametrize('identifier', MARKET)
def test_one_shot_schedule_and_reload(classes, identifier):
    plugin = classes[identifier]()
    with patch.object(scheduler, 'add_plugin_once_job', return_value=True, autospec=True) as add, \
            patch.object(scheduler, 'remove_plugin_once_job', autospec=True) as remove:
        plugin.init_plugin({'enabled': False, 'onlyonce': True})
        assert plugin.get_config()['onlyonce'] is False
        assert add.call_args.args[:3] == (identifier, 'check_once', plugin.check)
        assert add.call_args.kwargs['delay_seconds'] == 3
        if identifier.endswith('Sign'):
            assert add.call_args.kwargs['func_kwargs'] == {'manual': True}
        plugin.init_plugin({'enabled': True, 'cron': 'invalid'})
        assert not plugin.get_service()
        plugin.stop_service()
        remove.assert_called_once_with(identifier, 'check_once')


@pytest.mark.parametrize('identifier', ['FrameHdrSign', 'WnflbSign', 'SunnySign'])
def test_sign_notification_and_history(classes, identifier):
    plugin = classes[identifier]()
    plugin.init_plugin({'enabled': True, 'notify': True})
    with patch.object(plugin.chain, 'post_message') as send:
        result = plugin.check()
    assert result['success'] is False
    assert send.call_args.args[0].mtype == MessageType.Plugin
    assert plugin.get_data('history')[-1]['message'] == result['message']
    assert result['message'] in json.dumps(plugin.get_page(), ensure_ascii=False)
    plugin.stop_service()


@pytest.mark.parametrize('identifier', ['CinemaMovieSubscribe', 'RssMediaPicker'])
def test_history_post_requires_admin(classes, identifier):
    plugin = classes[identifier]()
    plugin.init_plugin({})
    plugin.save_data('history', [{'key': 'keep'}, {'key': 'remove'}])
    page = json.dumps(plugin.get_page())
    assert 'apikey' not in page and '"method": "post"' in page
    route, = plugin.get_api()
    assert route.pop('auth') == 'bear'
    application = FastAPI()
    application.add_api_route(**route)
    client = TestClient(application)
    application.dependency_overrides[verify_token] = lambda: TokenPayload(super_user=False)
    assert client.post('/delete_history', json={'key': 'remove'}).status_code == 403
    application.dependency_overrides[verify_token] = lambda: TokenPayload(super_user=True)
    assert client.post('/delete_history', json={'key': ''}).status_code == 422
    assert client.post('/delete_history', json={'key': 'remove'}).json()['success']
    assert plugin.get_data('history') == [{'key': 'keep'}]
    plugin.save_data('history', [])

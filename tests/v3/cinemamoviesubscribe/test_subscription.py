from unittest.mock import patch

import pytest

from app.plugins.cinemamoviesubscribe import CinemaMovieSubscribe, SubscribeChain, TmdbApi
from app.schemas.types import MediaSource, MediaType


@pytest.fixture
def cinema():
    plugin = CinemaMovieSubscribe()
    plugin.init_plugin({'enabled': True, 'notify': False, 'regions': ['CN'], 'max_pages': 1,
                        'start_date': '2026-12-01', 'end_date': '2026-12-31'})
    plugin.save_data('history', [])
    plugin.save_data('processed_keys', [])
    detail = {'id': 550, 'media_type': 'movie', 'title': 'Example', 'release_date': '2026-12-15',
              'release_dates': {'results': [{'iso_3166_1': 'CN', 'release_dates': [
                  {'type': 3, 'release_date': '2026-12-15T00:00:00.000Z'}]}]}}
    with patch.object(TmdbApi, 'discover_movies', autospec=True, return_value=[{'id': 550}]), \
            patch.object(TmdbApi, 'get_info', autospec=True, return_value=detail), \
            patch.object(plugin.chain, 'media_exists', autospec=True, return_value=None), \
            patch.object(SubscribeChain, 'add', autospec=True, return_value=(10, '')) as add:
        yield plugin, add
    plugin.save_data('history', [])
    plugin.save_data('processed_keys', [])
    plugin.stop_service()


def test_subscription_and_dedupe_after_history_clear(cinema):
    plugin, add = cinema
    plugin.check()
    record, = plugin.get_data('history')
    assert record['action'] == 'subscribed'
    assert record['key'] == 'tmdb:550'
    assert record['media_id'] == '550' and record['media_source'] == MediaSource.TMDB.value
    plugin.save_data('history', [])
    plugin.check()
    add.assert_called_once()
    options = add.call_args.kwargs
    assert options['media_source'] == MediaSource.TMDB and options['media_id'] == '550'
    assert options['mtype'] == MediaType.MOVIE and 'tmdbid' not in options


@pytest.mark.parametrize('legacy_key', ['history', 'processed_keys'])
def test_legacy_processed_movies_stay_skipped(cinema, legacy_key):
    plugin, add = cinema
    legacy = [{'key': '550', 'tmdbid': 550, 'action': 'subscribed'}] if legacy_key == 'history' else ['550']
    plugin.save_data(legacy_key, legacy)
    plugin.check()
    add.assert_not_called()
    assert plugin.get_data('processed_keys') == ['tmdb:550']

from unittest.mock import patch

import pytest

from app.plugins.rssmediapicker import DownloadChain, RssHelper, RssMediaPicker
from app.schemas.types import MediaSource, MediaType
from app.sdk.media import MediaInfo, MetaInfo


def movie(source):
    return MediaInfo(type=MediaType.MOVIE, title='Fight Club', year='1999',
                     media_source=source, media_id='550')


@pytest.fixture
def picker():
    plugin = RssMediaPicker()
    plugin.init_plugin({'enabled': True, 'rss_urls': 'https://example.org/feed', 'notify': False,
                        'use_strategy': True, 'size_strategy': 'largest'})
    plugin.save_data('history', [])
    yield plugin
    plugin.save_data('history', [])
    plugin.stop_service()


@pytest.mark.parametrize('source,expected', [(MediaSource.TMDB, 'tmdb'), (MediaSource.Douban, 'douban')])
def test_download_context_and_dedupe(picker, source, expected):
    entries = [{'title': 'Fight Club 1999 1080p', 'enclosure': f'https://example.org/{size}', 'size': size}
               for size in (100, 200)]
    with patch.object(RssHelper, 'parse', autospec=True, return_value=entries), \
            patch.object(picker.chain, 'recognize_media', autospec=True, return_value=movie(source)), \
            patch.object(picker.chain, 'media_exists', autospec=True, return_value=None), \
            patch.object(DownloadChain, 'download_single', autospec=True, return_value='download-id') as submit:
        picker.check()
        picker.check()
    submit.assert_called_once()
    context = submit.call_args.kwargs['context']
    assert context.torrent_info.size == 200
    assert context.torrent_info.media_source == context.media_info.media_source == source
    assert context.torrent_info.media_id == context.media_info.media_id == '550'
    record, = picker.get_data('history')
    assert record['key'] == f'电影|{expected}:550'
    assert record['media_source'] == source.value and record['media_id'] == '550'


def test_migrate_legacy_episode_and_separate_sources(picker):
    episode = MetaInfo('Example S02E05 1080p')
    media = MediaInfo(type=MediaType.TV, media_source=MediaSource.TMDB, media_id='15')
    key = picker._RssMediaPicker__group_key(episode, media)
    row = {'key': '电视剧|15|S2|E5', 'tmdbid': 15}
    assert picker._RssMediaPicker__history_key(row) == key == '电视剧|tmdb:15|S2|E5'
    row['tmdbid'] = None
    assert picker._RssMediaPicker__history_key(row) == '电视剧|douban:15|S2|E5'


def test_unidentified_source_is_not_downloaded(picker):
    entry = {'title': 'Fight Club 1999', 'link': 'https://example.org/file'}
    with patch.object(picker.chain, 'recognize_media', return_value=MediaInfo(type=MediaType.MOVIE)):
        assert picker._RssMediaPicker__build_candidate(entry, 'https://example.org/') is None

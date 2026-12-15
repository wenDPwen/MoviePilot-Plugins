import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.plugins.rssmediapicker import DownloadChain, RssHelper, RssMediaPicker, SubscribeChain
from app.schemas.mediaserver import ExistMediaInfo
from app.schemas.types import MediaSource, MediaType
from app.sdk import scheduler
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


def test_mode_default_and_one_shot_persistence(picker):
    form, defaults = picker.get_form()
    assert defaults['mode'] == picker._mode == 'download'
    controls = [control['props'] for row in form[0]['content'] for column in row['content']
                for control in column['content'] if control['props'].get('model') == 'mode']
    assert controls[0]['items'] == [{'title': '下载', 'value': 'download'}, {'title': '订阅', 'value': 'subscribe'}]
    with patch.object(scheduler, 'add_plugin_once_job', return_value=True), \
            patch.object(scheduler, 'remove_plugin_once_job'):
        picker.init_plugin({'mode': 'subscribe', 'onlyonce': True})
        config = picker.get_config()
        assert config['mode'] == 'subscribe' and not config['onlyonce']
        picker.init_plugin(config)
        assert picker._mode == 'subscribe'


@pytest.fixture
def subscription(picker):
    picker.init_plugin({'mode': 'subscribe', 'rss_urls': 'https://example.org/feed', 'notify': True,
                        'downloader': 'download-only', 'save_path': '/download-only', 'exclude': 'CAM'})
    with patch.object(RssHelper, 'parse', return_value=[{'title': 'Fight Club 1999 1080p'}]) as feed, \
            patch.object(picker.chain, 'recognize_media', return_value=movie(MediaSource.TMDB)) as recognize, \
            patch.object(picker.chain, 'media_exists', return_value=None) as library, \
            patch.object(SubscribeChain, 'exists', wraps=SubscribeChain.exists) as exists, \
            patch.object(SubscribeChain, 'add', autospec=True, return_value=(37, '')) as add, \
            patch.object(DownloadChain, 'download_single', autospec=True) as download, \
            patch.object(picker, 'post_message') as notify:
        yield SimpleNamespace(feed=feed, recognize=recognize, library=library, exists=exists, add=add, notify=notify)
        download.assert_not_called()


def test_movie_subscription_and_separate_history(picker, subscription):
    picker.save_data('history', [{'key': '电影|tmdb:550', 'action': 'downloaded'}])
    subscription.feed.return_value += [{'title': 'Fight Club 1999 2160p'}, {'title': 'Fight Club 1999 CAM'}]
    picker.check()
    picker.check()
    subscription.add.assert_called_once()
    options = subscription.add.call_args.kwargs
    assert options['mtype'] == MediaType.MOVIE and options['season'] is None
    assert (options['media_source'], options['media_id']) == (MediaSource.TMDB, '550')
    assert 'downloader' not in options and 'save_path' not in options
    downloaded, subscribed = picker.get_data('history')
    assert downloaded['key'] != subscribed['key'] and subscribed['candidate_count'] == 2
    assert subscribed['action'] == 'subscribed'
    assert '订阅 · 已添加订阅' in json.dumps(picker.get_page(), ensure_ascii=False)
    subscription.notify.assert_called_once()
    assert '已添加订阅：1' in subscription.notify.call_args.kwargs['text']


def test_series_subscribes_once_per_missing_season(picker, subscription):
    subscription.recognize.return_value = MediaInfo(type=MediaType.TV, title='Example', year='2024',
        media_source=MediaSource.TMDB, media_id='123', seasons={1: [1, 2], 2: [1, 2], 3: [1]})
    subscription.feed.return_value = [{'title': f'Example {suffix} 1080p'}
                                      for suffix in ('S01E02', 'S02E01', 'S02E02', 'S03E01')]
    subscription.library.return_value = ExistMediaInfo(seasons={1: [1, 2], 2: [1]})
    picker.check()
    picker.check()
    assert [call.kwargs['season'] for call in subscription.add.call_args_list] == [2, 3]
    assert [call.kwargs['meta'].begin_season for call in subscription.exists.call_args_list] == [2, 3]
    assert all(call.kwargs['mtype'] == MediaType.TV for call in subscription.add.call_args_list)
    assert [row['action'] for row in picker.get_data('history')] == ['exists', 'subscribed', 'subscribed']
    subscription.notify.assert_called_once()
    subscription.feed.return_value = [{'title': 'Example S01E03 1080p'}]
    picker.check()
    assert subscription.add.call_args.kwargs['season'] == 1


def test_multi_season_pack_and_existing_subscription(picker, subscription):
    subscription.recognize.return_value = MediaInfo(type=MediaType.TV, title='Example', year='2024',
        media_source=MediaSource.Douban, media_id='123')
    subscription.feed.return_value = [{'title': 'Example S02-S03 1080p'}]
    subscription.exists.side_effect = [True, False]
    picker.check()
    picker.check()
    subscription.add.assert_called_once()
    assert subscription.add.call_args.kwargs['season'] == 3
    assert subscription.add.call_args.kwargs['media_source'] == MediaSource.Douban
    assert [row['action'] for row in picker.get_data('history')] == ['sub_exists', 'subscribed']


@pytest.mark.parametrize('failure', [(None, '失败'), RuntimeError('offline')])
def test_subscription_failure_retries_without_direct_download(picker, subscription, failure):
    subscription.feed.return_value[0]['enclosure'] = 'https://example.org/file'
    subscription.add.side_effect = [failure, (42, '')]
    picker.check()
    assert '订阅失败：1' in subscription.notify.call_args.kwargs['text']
    picker.check()
    assert [row['action'] for row in picker.get_data('history')] == ['failed', 'subscribed']


def test_library_movie_skips_subscription(picker, subscription):
    subscription.library.return_value = ExistMediaInfo(type=MediaType.MOVIE)
    picker.check()
    subscription.exists.assert_not_called()
    subscription.add.assert_not_called()
    assert picker.get_data('history')[0]['action'] == 'exists'


def test_switch_back_to_download_keeps_subscription_history(picker):
    config = {'rss_urls': 'https://example.org/feed', 'notify': False, 'downloader': 'test', 'save_path': '/media'}
    entry = {'title': 'Fight Club 1999', 'enclosure': 'https://example.org/file'}
    with patch.object(RssHelper, 'parse', return_value=[entry]), \
            patch.object(picker.chain, 'recognize_media', return_value=movie(MediaSource.TMDB)), \
            patch.object(picker.chain, 'media_exists', return_value=None), \
            patch.object(SubscribeChain, 'add', autospec=True, return_value=(37, '')) as add, \
            patch.object(DownloadChain, 'download_single', autospec=True, return_value='download-id') as download:
        for mode in ('subscribe', 'download', 'subscribe', 'download'):
            picker.init_plugin({**config, 'mode': mode})
            picker.check()
    add.assert_called_once()
    download.assert_called_once()
    assert download.call_args.kwargs['downloader'] == 'test'
    assert download.call_args.kwargs['save_path'] == '/media'
    assert [row['action'] for row in picker.get_data('history')] == ['subscribed', 'downloaded']


@pytest.mark.parametrize('recognized,expected', [(None, 1), (4, 4)])
def test_unspecified_season(picker, subscription, recognized, expected):
    subscription.recognize.return_value = MediaInfo(type=MediaType.TV, title='Example', year='2024',
        media_source=MediaSource.TMDB, media_id='123', season=recognized)
    subscription.feed.return_value = [{'title': 'Example 2024 1080p'}]
    picker.check()
    assert subscription.exists.call_args.kwargs['meta'].begin_season == expected
    assert subscription.add.call_args.kwargs['season'] == expected

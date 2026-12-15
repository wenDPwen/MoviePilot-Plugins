import datetime
import re
import traceback
from copy import copy
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from apscheduler.triggers.cron import CronTrigger

from fastapi import Body, Depends, HTTPException

from app import schemas
from app.chain.download import DownloadChain
from app.chain.subscribe import SubscribeChain
from app.sdk import scheduler as scheduler_sdk
from app.sdk.config import settings
from app.sdk.media import Context, MediaInfo, MetaInfo, TorrentInfo, build_media_key, resolve_media_identity
from app.sdk.services import MediaServerHelper
from app.sdk.network import RssHelper
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.security import verify_token
from app.schemas.mediaserver import ExistMediaInfo
from app.schemas.token import TokenPayload
from app.schemas.types import MediaSource, MediaType, MessageType, SystemConfigKey

lock = Lock()


class RssMediaPicker(_PluginBase):
    """
    RSS资源择优下载。

    过滤 RSS 并检查媒体库后，按季集择优下载，或按电影、剧集的季创建订阅。
    """

    plugin_name = "RSS资源择优下载"
    plugin_desc = "按关键词和大小筛选 RSS 资源，跳过媒体库已有内容，择优下载或添加电影、电视剧订阅。"
    plugin_icon = "https://raw.githubusercontent.com/wenDPwen/MoviePilot-Plugins/main/icons/rss.png"
    plugin_version = "2.0.1"
    plugin_author = "wen"
    author_url = "https://github.com/wenDPwen"
    author_icon = "https://raw.githubusercontent.com/wenDPwen/MoviePilot-Plugins/main/icons/author.jpg"
    plugin_author_icon = author_icon
    plugin_config_prefix = "rssmediapicker_"
    plugin_order = 30
    auth_level = 2

    _once_pending: bool = False

    _enabled: bool = False
    _notify: bool = True
    _onlyonce: bool = False
    _clear: bool = False
    _clearflag: bool = False
    _cron: str = "*/30 * * * *"
    _rss_urls: str = ""
    _mode: str = "download"
    _include: str = ""
    _exclude: str = ""
    _size_range: str = ""
    _proxy: bool = False
    _use_strategy: bool = False
    _filter_rule: bool = False
    _size_strategy: str = "first"
    _emby_servers: List[str] = []
    _downloader: str = ""
    _save_path: str = ""

    _genre_names = {
        28: "动作",
        12: "冒险",
        16: "动漫",
        35: "喜剧",
        80: "犯罪",
        99: "纪录",
        18: "剧情",
        10751: "家庭",
        14: "奇幻",
        36: "历史",
        27: "恐怖",
        10402: "音乐",
        9648: "悬疑",
        10749: "爱情",
        878: "科幻",
        10770: "电视电影",
        53: "惊悚",
        10752: "战争",
        37: "西部",
        10759: "动作冒险",
        10762: "儿童",
        10763: "新闻",
        10764: "真人秀",
        10765: "科幻奇幻",
        10766: "肥皂剧",
        10767: "脱口秀",
        10768: "战争政治",
    }

    def init_plugin(self, config: dict = None):
        self.stop_service()

        config = dict(config or {})
        if not config:
            self._clearflag = False
        self.__validate_and_fix_config(config=config)
        self._enabled = bool(config.get("enabled"))
        self._notify = bool(config.get("notify", True))
        self._onlyonce = bool(config.get("onlyonce"))
        self._clear = bool(config.get("clear"))
        self._cron = config.get("cron") or "*/30 * * * *"
        self._rss_urls = config.get("rss_urls") or ""
        self._mode = config.get("mode") or "download"
        self._include = config.get("include") or ""
        self._exclude = config.get("exclude") or ""
        self._size_range = config.get("size_range") or ""
        self._proxy = bool(config.get("proxy"))
        self._use_strategy = bool(config.get("use_strategy"))
        self._filter_rule = bool(config.get("filter_rule"))
        self._size_strategy = config.get("size_strategy") or "first"
        self._emby_servers = self.__as_list(config.get("emby_servers"))
        self._downloader = config.get("downloader") or ""
        self._save_path = config.get("save_path") or ""

        run_once = self._onlyonce
        if run_once or self._clear:
            self._onlyonce = False
            self._clearflag = self._clear
            self._clear = False
            self.__update_config()
        if run_once:
            self._once_pending = scheduler_sdk.add_plugin_once_job(
                self.__class__.__name__, "check_once", self.check, f"{self.plugin_name}立即运行一次",
                delay_seconds=3,
            )
            if not self._once_pending:
                logger.warning(f"{self.plugin_name}：宿主调度器未运行，请稍后重新执行。")

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {
                "path": "/delete_history",
                "endpoint": self.delete_history,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "删除RSS资源择优下载历史记录",
            }
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._cron, timezone=settings.TZ)
        except (TypeError, ValueError):
            logger.error(f"{self.plugin_name}：定时表达式无效，请填写五段 Cron 表达式。")
            return []
        return [{
            "id": self.__class__.__name__,
            "name": f"{self.plugin_name}服务",
            "trigger": trigger,
            "func": self.check,
            "kwargs": {},
        }]

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            self.__col_switch("enabled", "启用插件", 4),
                            self.__col_switch("notify", "发送通知", 4),
                            self.__col_switch("onlyonce", "立即运行一次", 4),
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [{
                                    "component": "VSelect",
                                    "props": {
                                        "model": "mode",
                                        "label": "处理方式",
                                        "items": [
                                            {"title": "下载", "value": "download"},
                                            {"title": "订阅", "value": "subscribe"},
                                        ],
                                        "hint": "订阅按电影或季添加到 MoviePilot，不直接下载 RSS 种子。",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [{
                                    "component": "VCronField",
                                    "props": {
                                        "model": "cron",
                                        "label": "执行周期",
                                        "placeholder": "5位cron表达式，留空每30分钟",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [{
                                    "component": "VSelect",
                                    "props": {
                                        "model": "size_strategy",
                                        "label": "选择策略",
                                        "items": [
                                            {"title": "RSS顺序第一个", "value": "first"},
                                            {"title": "优先大体积", "value": "largest"},
                                            {"title": "优先小体积", "value": "smallest"},
                                        ],
                                    },
                                }],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [{
                                    "component": "VTextarea",
                                    "props": {
                                        "model": "rss_urls",
                                        "label": "RSS地址",
                                        "rows": 4,
                                        "placeholder": "每行一个RSS地址",
                                    },
                                }],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            self.__col_text("include", "包含", "支持正则表达式", 6),
                            self.__col_text("exclude", "排除", "支持正则表达式", 6),
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            self.__col_text("size_range", "种子大小(GB)", "如：1-50，留空不限制", 6),
                            self.__col_text("save_path", "保存目录", "留空使用下载器默认目录", 6),
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [{
                                    "component": "VSelect",
                                    "props": {
                                        "model": "emby_servers",
                                        "label": "Emby服务器",
                                        "multiple": True,
                                        "chips": True,
                                        "clearable": True,
                                        "items": self.__get_emby_server_items(),
                                        "placeholder": "留空使用MP默认媒体库存在性判断",
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [{
                                    "component": "VSelect",
                                    "props": {
                                        "model": "downloader",
                                        "label": "下载器",
                                        "clearable": True,
                                        "items": self.__get_downloader_items(),
                                        "placeholder": "留空使用默认下载器",
                                    },
                                }],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            self.__col_switch("proxy", "使用代理服务器", 3),
                            self.__col_switch("use_strategy", "使用择优规则", 3),
                            self.__col_switch("filter_rule", "使用订阅优先级规则", 3),
                            self.__col_switch("clear", "清理历史记录", 3),
                        ],
                    },
                ],
            }
        ], {
            "enabled": False,
            "notify": True,
            "onlyonce": False,
            "clear": False,
            "cron": "*/30 * * * *",
            "rss_urls": "",
            "mode": "download",
            "include": "",
            "exclude": "",
            "size_range": "",
            "proxy": False,
            "use_strategy": False,
            "filter_rule": False,
            "size_strategy": "first",
            "emby_servers": [],
            "downloader": "",
            "save_path": "",
        }

    def get_page(self) -> List[dict]:
        history = self.get_data("history") or []
        if not history:
            return [{
                "component": "div",
                "text": "暂无数据",
                "props": {"class": "text-center"},
            }]

        history = sorted(history, key=lambda item: item.get("time") or "", reverse=True)
        history_changed = False
        cards = []
        for item in history[:100]:
            title = item.get("title") or item.get("torrent_title") or "未知资源"
            mode_label = "订阅" if item.get("mode") == "subscribe" else "下载"
            result = {"downloaded": "已提交下载", "subscribed": "已添加订阅", "sub_exists": "订阅已存在",
                      "exists": "媒体库已存在", "failed": "失败"}.get(item.get("action"), "-")
            poster = self.__history_poster(item)
            if poster and not item.get("poster"):
                item["poster"] = poster
                history_changed = True
            cards.append({
                "component": "VCard",
                "props": {"variant": "tonal"},
                "content": [
                    {
                        "component": "VDialogCloseBtn",
                        "props": {"innerClass": "absolute top-0 right-0"},
                        "events": {
                            "click": {
                                "api": f"plugin/{self.__class__.__name__}/delete_history",
                                "method": "post",
                                "params": {
                                    "key": item.get("key"),
                                },
                            }
                        },
                    },
                    {
                        "component": "div",
                        "props": {"class": "d-flex justify-space-start flex-nowrap flex-row"},
                        "content": [
                            {
                                "component": "div",
                                "content": [self.__poster_view(poster)],
                            },
                            {
                                "component": "div",
                                "content": [
                                    {
                                        "component": "VCardTitle",
                                        "props": {"class": "pa-1 pe-8 break-words whitespace-break-spaces"},
                                        "text": title,
                                    },
                                    self.__history_text(f"处理结果：{mode_label} · {result}"),
                                    self.__history_text(
                                        f"媒体类型：{self.__history_type(item.get('media_type') or item.get('type') or '-', item.get('genres'))}"
                                    ),
                                    self.__history_text(f"上映地区：{item.get('region') or '-'}"),
                                    self.__history_text(f"上映时间：{item.get('release_date') or '-'}"),
                                    self.__history_text(f"加入时间：{item.get('time') or '-'}"),
                                ],
                            },
                        ],
                    },
                ],
            })

        if history_changed:
            self.save_data("history", history)

        return [{
            "component": "div",
            "props": {"class": "grid gap-3 grid-info-card"},
            "content": cards,
        }]

    def stop_service(self):
        if self._once_pending:
            scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, "check_once")
            self._once_pending = False

    def delete_history(self, key: str = Body(..., embed=True, min_length=1),
                       user: TokenPayload = Depends(verify_token)):
        if not user.super_user:
            raise HTTPException(status_code=403, detail="仅管理员可以删除历史记录")
        with lock:
            history = self.get_data("history") or []
            self.save_data("history", [item for item in history if item.get("key") != key])
        return schemas.Response(success=True, message="删除成功")

    def check(self):
        if not self._rss_urls:
            logger.info("RSS资源择优下载未设置RSS地址")
            return

        with lock:
            mode = self._mode
            if mode not in ("download", "subscribe"):
                logger.error("RSS 处理方式无效，请重新选择下载或订阅")
                return
            subscribing = mode == "subscribe"
            logger.info(f"开始执行 RSS 资源{'订阅' if subscribing else '下载'} ...")
            history: List[dict] = [] if self._clearflag else (self.get_data("history") or [])
            processed_keys = {
                self.__history_key(item) for item in history
                if item.get("key") and item.get("action") in ("downloaded", "exists", "subscribed", "sub_exists")
                and not item.get("recheck_library")
            }
            rechecks = {item["key"]: item for item in history if item.get("recheck_library") and item.get("key")}

            candidates = self.__load_candidates(subscribing)
            if not candidates:
                logger.info("RSS资源择优下载未获取到可处理候选资源")
                self._clearflag = False
                self.save_data("history", history)
                return

            grouped: Dict[str, List[dict]] = {}
            for candidate in candidates:
                grouped.setdefault(candidate["key"], []).append(candidate)

            stats = {
                "groups": len(grouped),
                "downloaded": 0,
                "subscribed": 0,
                "sub_exists": 0,
                "exists": 0,
                "failed": 0,
                "skipped": 0,
            }

            chain = SubscribeChain() if subscribing else DownloadChain()
            for key, group_items in grouped.items():
                if key in processed_keys:
                    stats["skipped"] += 1
                    continue

                selected = self.__select_candidate(group_items)
                meta: MetaInfo = selected["meta"]
                mediainfo: MediaInfo = selected["mediainfo"]
                try:
                    exists, message = self.__media_exists(meta, mediainfo, group_items if subscribing else None)
                    if exists:
                        action = "exists"
                    elif subscribing:
                        action, message = self.__subscribe(chain, meta, mediainfo)
                    else:
                        download_id = chain.download_single(
                            context=Context(meta_info=meta, media_info=mediainfo, torrent_info=selected["torrentinfo"]),
                            downloader=self._downloader or None,
                            save_path=self._save_path or None,
                            username="RSS资源择优下载",
                            source=self.plugin_name,
                        )
                        action = "downloaded" if download_id else "failed"
                        message = f"已添加下载任务：{download_id}" if download_id else "添加下载任务失败"
                except Exception as err:
                    action, message = "failed", f"处理异常：{type(err).__name__}"

                if key in rechecks:
                    if action == "exists":
                        stats["skipped"] += 1
                        continue
                    history.remove(rechecks[key])
                stats[action] += 1
                record = self.__history_item(action, key, selected, group_items, message)
                record["mode"] = mode
                if subscribing and mediainfo.type == MediaType.TV:
                    record["title"] = f"{mediainfo.title_year} {meta.season}"
                    if action == "exists":
                        # 在播剧后续可能出现新集，不能把当前已入库的集数当作整季永久完成。
                        record["recheck_library"] = True
                history.append(record)
                log = logger.error if action == "failed" else logger.info
                log(f"{record['title']}：{message}")

            self.save_data("history", history[-500:])
            self._clearflag = False
            if stats["skipped"] < stats["groups"]:
                self.__notify_summary(stats, subscribing)
            logger.info(f"RSS资源择优下载完成：{stats}")

    def __subscribe(self, chain: SubscribeChain, meta: MetaInfo, mediainfo: MediaInfo) -> Tuple[str, str]:
        if chain.exists(mediainfo=mediainfo, meta=meta):
            return "sub_exists", "订阅已存在"
        subscription_id, message = chain.add(
            title=mediainfo.title,
            year=mediainfo.year,
            mtype=mediainfo.type,
            media_source=mediainfo.media_source,
            media_id=mediainfo.media_id,
            season=meta.begin_season,
            episode_group=getattr(mediainfo, "episode_group", None),
            exist_ok=True,
            username=self.plugin_name,
            message=False,
        )
        if message == "订阅已存在":
            return "sub_exists", message
        if subscription_id:
            return "subscribed", f"已添加订阅：{subscription_id}"
        return "failed", message or "添加订阅失败"

    @staticmethod
    def __subscription_targets(candidate: dict) -> List[dict]:
        media = candidate["mediainfo"]
        meta = candidate["meta"]
        key = f"subscribe|{media.type.value}|{build_media_key(media.media_source, media.media_id)}"
        seasons = [None]
        if media.type == MediaType.TV:
            fallback_season = media.season if media.season is not None else 1
            seasons = meta.season_list if meta.begin_season is not None else [fallback_season]
        targets = []
        for season in seasons:
            target_meta = copy(meta)
            target_meta.type = media.type
            target_meta.begin_season = season
            target_meta.end_season = None
            target_key = key if season is None else f"{key}|S{season}"
            targets.append({**candidate, "key": target_key, "meta": target_meta})
        return targets

    def __load_candidates(self, subscribing: bool) -> List[dict]:
        candidates = []
        rss_urls = [url.strip() for url in self._rss_urls.splitlines() if url.strip()]
        for url in rss_urls:
            logger.info(f"开始刷新RSS：{self.__safe_url(url)}")
            results = RssHelper().parse(url, proxy=self._proxy)
            if results is None:
                logger.error(f"RSS链接已过期：{self.__safe_url(url)}")
                continue
            if results is False or not results:
                logger.error(f"未获取到RSS数据：{self.__safe_url(url)}")
                continue

            logger.info(f"RSS {self.__safe_url(url)} 获取到 {len(results)} 条资源")
            for result in results:
                try:
                    candidate = self.__build_candidate(result=result, source_url=url, subscribing=subscribing)
                    if not candidate:
                        continue
                    if subscribing:
                        candidates.extend(self.__subscription_targets(candidate))
                    else:
                        candidates.append(candidate)
                except Exception as err:
                    logger.error(f"解析RSS资源失败：{str(err)} - {traceback.format_exc()}")
        return candidates

    def __build_candidate(self, result: dict, source_url: str, subscribing: bool = False) -> Optional[dict]:
        title = result.get("title") or ""
        description = result.get("description") or ""
        enclosure = result.get("enclosure") or result.get("link") or ""
        page_url = result.get("link") or enclosure
        size = float(result.get("size") or 0)
        pubdate = result.get("pubdate")

        if not title or (not subscribing and not enclosure):
            return None

        match_text = f"{title} {description}"
        if not self.__match_rule(self._include, match_text, expected=True):
            logger.info(f"{title} 不符合包含规则")
            return None
        if not self.__match_rule(self._exclude, match_text, expected=False):
            logger.info(f"{title} 命中排除规则")
            return None
        if not self.__match_size(size):
            logger.info(f"{title} 种子大小不符合条件")
            return None

        meta = MetaInfo(title=title, subtitle=description)
        if not meta.name:
            logger.warning(f"{title} 未识别到有效标题")
            return None

        mediainfo: MediaInfo = self.chain.recognize_media(meta=meta)
        if not mediainfo or mediainfo.type not in (MediaType.MOVIE, MediaType.TV):
            logger.warning(f"未识别到媒体信息：{title}")
            return None
        media_source, media_id = resolve_media_identity(media=mediainfo)
        if not media_source:
            logger.warning(f"媒体缺少有效来源或 ID，跳过：{title}")
            return None

        torrentinfo = TorrentInfo(
            media_source=media_source,
            media_id=media_id,
            title=title,
            description=description,
            enclosure=enclosure,
            page_url=page_url,
            size=size,
            pubdate=pubdate.strftime("%Y-%m-%d %H:%M:%S") if pubdate else None,
            site_proxy=self._proxy,
        )

        if self._filter_rule:
            filter_groups = self.systemconfig.get(SystemConfigKey.SubscribeFilterRuleGroups)
            filter_result = self.chain.filter_torrents(
                rule_groups=filter_groups,
                torrent_list=[torrentinfo],
                mediainfo=mediainfo,
            )
            if not filter_result:
                logger.info(f"{title} 不匹配订阅优先级规则")
                return None

        return {
            "key": self.__group_key(meta=meta, mediainfo=mediainfo),
            "title": title,
            "description": description,
            "size": size,
            "source": self.__safe_url(source_url),
            "meta": meta,
            "mediainfo": mediainfo,
            "torrentinfo": torrentinfo,
        }

    def __select_candidate(self, candidates: List[dict]) -> dict:
        if not candidates:
            raise ValueError("候选资源为空")
        if not self._use_strategy or self._size_strategy == "first":
            return candidates[0]
        if self._size_strategy == "largest":
            return max(candidates, key=lambda item: item.get("size") or 0)
        if self._size_strategy == "smallest":
            return min(candidates, key=lambda item: item.get("size") or 0)
        return candidates[0]

    def __media_exists(self, meta: MetaInfo, mediainfo: MediaInfo,
                       subscription_items: Optional[List[dict]] = None) -> Tuple[bool, str]:
        servers = self._emby_servers or [None]
        for server in servers:
            exist_info = self.chain.media_exists(mediainfo=mediainfo, server=server)
            if not exist_info:
                continue
            if subscription_items and mediainfo.type == MediaType.TV:
                season = meta.begin_season
                library = self.__normalize_seasons(exist_info.seasons or {})
                expected = set((mediainfo.seasons or {}).get(season) or [])
                expected.update(ep for item in subscription_items for ep in item["meta"].episode_list)
                matches = bool(expected) and expected.issubset(library.get(season, []))
            else:
                matches = self.__exist_info_matches(meta=meta, mediainfo=mediainfo, exist_info=exist_info)
            if matches:
                server_name = server or "默认媒体服务器"
                return True, f"{server_name} 已存在 {build_media_key(mediainfo.media_source, mediainfo.media_id)}"
        return False, ""

    def __exist_info_matches(
            self,
            meta: MetaInfo,
            mediainfo: MediaInfo,
            exist_info: Optional[ExistMediaInfo],
    ) -> bool:
        if not exist_info:
            return False
        if mediainfo.type == MediaType.MOVIE:
            return True

        season = self.__to_int(getattr(meta, "begin_season", None) or getattr(meta, "season", None) or mediainfo.season)
        episodes = [self.__to_int(ep) for ep in (getattr(meta, "episode_list", None) or []) if self.__to_int(ep)]
        seasons = self.__normalize_seasons(exist_info.seasons or {})

        if episodes and season:
            exists_eps = set(seasons.get(season) or [])
            return set(episodes).issubset(exists_eps)

        if season:
            exists_eps = set(seasons.get(season) or [])
            total_eps = set((mediainfo.seasons or {}).get(season) or [])
            if total_eps:
                return total_eps.issubset(exists_eps)
            return bool(exists_eps)

        return True

    @staticmethod
    def __history_key(item: dict) -> str:
        """V2 的数字键优先取 TMDB，只有明确缺少 TMDB 时才来自豆瓣。"""
        parts = item["key"].split("|")
        if len(parts) >= 2 and parts[1].isdigit() and "tmdbid" in item:
            source = MediaSource.TMDB if item["tmdbid"] else MediaSource.Douban
            parts[1] = build_media_key(source, parts[1])
        return "|".join(parts)

    def __group_key(self, meta: MetaInfo, mediainfo: MediaInfo) -> str:
        parts = [mediainfo.type.value, build_media_key(mediainfo.media_source, mediainfo.media_id)]

        if mediainfo.type == MediaType.TV:
            season = self.__to_int(
                getattr(meta, "begin_season", None) or getattr(meta, "season", None) or mediainfo.season
            )
            episodes = [self.__to_int(ep) for ep in (getattr(meta, "episode_list", None) or []) if self.__to_int(ep)]
            if season:
                parts.append(f"S{season}")
            if episodes:
                parts.append("E" + ",".join(str(ep) for ep in sorted(set(episodes))))

        return "|".join(parts)

    def __history_item(self, action: str, key: str, selected: dict, group_items: List[dict], message: str) -> dict:
        mediainfo: MediaInfo = selected["mediainfo"]
        meta: MetaInfo = selected["meta"]
        return {
            "action": action,
            "key": key,
            "title": f"{mediainfo.title_year} {meta.season_episode or ''}".strip(),
            "torrent_title": selected.get("title"),
            "type": mediainfo.type.value if mediainfo.type else "",
            "media_type": mediainfo.type.value if mediainfo.type else "",
            "genres": self.__media_genres(mediainfo),
            "year": mediainfo.year,
            "media_source": mediainfo.media_source.value,
            "media_id": str(mediainfo.media_id),
            "poster": self.__poster_image(mediainfo),
            "region": self.__media_region(mediainfo),
            "release_date": getattr(mediainfo, "release_date", None) or "",
            "size": selected.get("size") or 0,
            "candidate_count": len(group_items),
            "source": selected.get("source"),
            "message": message,
            "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    @staticmethod
    def __poster_image(mediainfo: MediaInfo) -> str:
        try:
            return mediainfo.get_poster_image() or ""
        except Exception:
            return getattr(mediainfo, "poster_path", None) or ""

    def __history_poster(self, item: dict) -> str:
        poster = item.get("poster") or ""
        if poster:
            return poster

        media_source, media_id = resolve_media_identity(media=item)
        if not media_source and item.get("tmdbid"):
            media_source, media_id = resolve_media_identity(media_source=MediaSource.TMDB, media_id=item["tmdbid"])
        if not media_source:
            return ""
        mtype = self.__history_media_type(item)
        if not mtype:
            return ""
        try:
            media = self.chain.recognize_media(mtype=mtype, media_source=media_source, media_id=media_id)
            return self.__poster_image(media) if media else ""
        except Exception as err:
            logger.warning(f"获取RSS历史海报失败：{build_media_key(media_source, media_id)} - {str(err)}")
            return ""

    @staticmethod
    def __history_media_type(item: dict) -> Optional[MediaType]:
        media_type = item.get("media_type") or item.get("type")
        if not media_type and item.get("key"):
            media_type = str(item.get("key")).split("|", 1)[0]
        if media_type == MediaType.MOVIE.value:
            return MediaType.MOVIE
        if media_type == MediaType.TV.value:
            return MediaType.TV
        return None

    @staticmethod
    def __poster_view(poster: str) -> dict:
        content = [{
            "component": "VImg",
            "props": {
                "src": poster,
                "height": 120,
                "width": 80,
                "aspect-ratio": "2/3",
                "class": "object-cover shadow ring-gray-500",
                "cover": True,
            },
        }]
        if poster:
            content.append({
                "component": "VDialog",
                "props": {"activator": "parent", "max-width": 520},
                "content": [{
                    "component": "VCard",
                    "content": [
                        {"component": "VDialogCloseBtn"},
                        {
                            "component": "VImg",
                            "props": {
                                "src": poster,
                                "max-height": "80vh",
                                "width": "100%",
                            },
                        },
                    ],
                }],
            })
        return {
            "component": "div",
            "props": {"class": "cursor-pointer"},
            "content": content,
        }

    @staticmethod
    def __media_region(mediainfo: MediaInfo) -> str:
        values = getattr(mediainfo, "production_countries", None) or getattr(mediainfo, "origin_country", None) or []
        regions = []
        for item in values:
            if isinstance(item, dict):
                name = item.get("name") or item.get("iso_3166_1") or item.get("id")
            else:
                name = item
            if name:
                regions.append(str(name))
        return "、".join(regions)

    @classmethod
    def __media_genres(cls, mediainfo: MediaInfo) -> str:
        names = []
        for item in getattr(mediainfo, "genres", None) or []:
            if isinstance(item, dict):
                name = cls._genre_names.get(cls.__to_int(item.get("id"))) or item.get("name")
            else:
                name = cls._genre_names.get(cls.__to_int(item)) or item
            cls.__append_genre(names, name)

        if not names:
            for item in getattr(mediainfo, "genre_ids", None) or []:
                cls.__append_genre(names, cls._genre_names.get(cls.__to_int(item)))
        return "、".join(names)

    @classmethod
    def __history_type(cls, media_type: str, genres: str = "") -> str:
        genres = cls.__display_genres(genres)
        return f"{media_type}-{genres}" if genres else media_type

    @staticmethod
    def __display_genres(genres: str = "") -> str:
        if not genres:
            return ""
        names = []
        for item in str(genres).replace(",", "、").split("、"):
            RssMediaPicker.__append_genre(names, item)
        return "、".join(names)

    @staticmethod
    def __append_genre(names: List[str], name: Any):
        name = str(name or "").strip().replace("动画/动漫", "动漫")
        if name and name not in names:
            names.append(name)

    @staticmethod
    def __history_text(text: str) -> dict:
        return {
            "component": "VCardText",
            "props": {"class": "pa-0 px-2"},
            "text": text,
        }

    def __notify_summary(self, stats: dict, subscribing: bool):
        if not self._notify:
            return
        mode_label = "订阅" if subscribing else "下载"
        result = (f"已添加订阅：{stats['subscribed']}\n订阅已存在：{stats['sub_exists']}" if subscribing
                  else f"已下载：{stats['downloaded']}")
        text = (
            f"本次处理媒体组：{stats.get('groups', 0)}\n"
            f"{result}\n"
            f"媒体库已存在：{stats.get('exists', 0)}\n"
            f"{mode_label}失败：{stats.get('failed', 0)}\n"
            f"历史跳过：{stats.get('skipped', 0)}"
        )
        self.post_message(mtype=MessageType.Plugin, title=self.plugin_name, text=text)

    def __update_config(self):
        self.update_config({
            "enabled": self._enabled,
            "notify": self._notify,
            "onlyonce": self._onlyonce,
            "clear": self._clear,
            "cron": self._cron,
            "rss_urls": self._rss_urls,
            "mode": self._mode,
            "include": self._include,
            "exclude": self._exclude,
            "size_range": self._size_range,
            "proxy": self._proxy,
            "use_strategy": self._use_strategy,
            "filter_rule": self._filter_rule,
            "size_strategy": self._size_strategy,
            "emby_servers": self._emby_servers,
            "downloader": self._downloader,
            "save_path": self._save_path,
        })

    def __validate_and_fix_config(self, config: dict):
        size_range = config.get("size_range")
        if size_range and not self.__is_number_or_range(str(size_range)):
            self.systemmessage.put(f"种子大小设置错误：{size_range}", title=self.plugin_name)
            config["size_range"] = ""
        for field in ["include", "exclude"]:
            pattern = config.get(field)
            if pattern:
                try:
                    re.compile(pattern)
                except re.error as err:
                    self.systemmessage.put(f"{field} 正则表达式错误：{err}", title=self.plugin_name)
                    config[field] = ""

    def __match_rule(self, pattern: str, text: str, expected: bool) -> bool:
        if not pattern:
            return True
        matched = bool(re.search(pattern, text or "", re.IGNORECASE))
        return matched if expected else not matched

    def __match_size(self, size: float) -> bool:
        if not self._size_range:
            return True
        if not size:
            return False
        sizes = [float(item) * 1024 ** 3 for item in self._size_range.split("-")]
        if len(sizes) == 1:
            return size >= sizes[0]
        return sizes[0] <= size <= sizes[1]

    @staticmethod
    def __is_number_or_range(value: str) -> bool:
        return bool(re.match(r"^\d+(\.\d+)?(-\d+(\.\d+)?)?$", value))

    @staticmethod
    def __normalize_seasons(seasons: dict) -> Dict[int, List[int]]:
        normalized = {}
        for season, episodes in seasons.items():
            season_no = RssMediaPicker.__to_int(season)
            if season_no is None:
                continue
            normalized[season_no] = [
                ep for ep in [RssMediaPicker.__to_int(item) for item in (episodes or [])] if ep
            ]
        return normalized

    @staticmethod
    def __to_int(value) -> Optional[int]:
        try:
            if value is None or value == "":
                return None
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def __as_list(value) -> List[str]:
        if not value:
            return []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return [item.strip() for item in str(value).split(",") if item.strip()]

    @staticmethod
    def __safe_url(url: str) -> str:
        parsed = urlparse(url or "")
        if not parsed.netloc:
            return url or ""
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

    @staticmethod
    def __format_size(size: float) -> str:
        try:
            size = float(size or 0)
        except (TypeError, ValueError):
            size = 0
        if size >= 1024 ** 3:
            return f"{size / 1024 ** 3:.2f} GB"
        if size >= 1024 ** 2:
            return f"{size / 1024 ** 2:.2f} MB"
        return f"{size:.0f} B"

    @staticmethod
    def __col_switch(model: str, label: str, md: int) -> dict:
        return {
            "component": "VCol",
            "props": {"cols": 12, "md": md},
            "content": [{
                "component": "VSwitch",
                "props": {"model": model, "label": label},
            }],
        }

    @staticmethod
    def __col_text(model: str, label: str, placeholder: str, md: int) -> dict:
        return {
            "component": "VCol",
            "props": {"cols": 12, "md": md},
            "content": [{
                "component": "VTextField",
                "props": {"model": model, "label": label, "placeholder": placeholder},
            }],
        }

    @staticmethod
    def __get_emby_server_items() -> List[dict]:
        try:
            configs = MediaServerHelper().get_configs().values()
            return [
                {
                    "title": f"{config.name} ({config.type})",
                    "value": config.name,
                }
                for config in configs
                if config.enabled and str(config.type).lower() == "emby"
            ]
        except Exception as err:
            logger.error(f"获取Emby服务器配置失败：{str(err)}")
            return []

    def __get_downloader_items(self) -> List[dict]:
        items = [{"title": "默认下载器", "value": ""}]
        try:
            downloaders = self.systemconfig.get(SystemConfigKey.Downloaders) or []
            items.extend([
                {
                    "title": f"{downloader.get('name')} ({downloader.get('type')})",
                    "value": downloader.get("name"),
                }
                for downloader in downloaders
                if downloader.get("enabled") and downloader.get("name")
            ])
        except Exception as err:
            logger.error(f"获取下载器配置失败：{str(err)}")
        return items

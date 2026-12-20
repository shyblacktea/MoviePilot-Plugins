# 基础库
import asyncio
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

# 第三方库
from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, Field

# 项目库
from app.chain.mediaserver import MediaServerChain
from app.chain.subscribe import SubscribeChain
from app.db.oper.subscribe import SubscribeOper
from app.db.oper.subscribehistory import SubscribeHistoryOper
from app.schemas.query import (
    QueryPageRequest,
    QuerySort,
    QuerySortDirection,
    QuerySortField,
    SubscriptionHistoryFilter,
)
from app.modules.themoviedb.tmdbapi import TmdbApi
from app.schemas.types import EventType, MediaSource, MediaType, NotificationType
from app.sdk.config import global_vars
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.media import MediaInfo, normalize_media_source
from app.sdk.plugin import _PluginBase
from app.sdk.services import ServiceConfigHelper

try:  # 旧宿主没有结构化通知 SDK 时回退为纯文本发送
    from app.sdk.notification import (
        NotificationBlock,
        NotificationContent,
        NotificationField,
        NotificationLink,
        PluginNotificationSample,
        PluginNotificationType,
    )
    _RICH_AVAILABLE = True
except Exception:  # pragma: no cover - 旧宿主兼容
    NotificationBlock = NotificationContent = NotificationField = NotificationLink = None
    PluginNotificationSample = PluginNotificationType = None
    _RICH_AVAILABLE = False

NOTICE_FOLLOW_UP = "follow_up"
_PLUGIN_SOURCE = "来源：续作跟进魔改版"


def _rich_notification_kwargs(content: Any, notice_type: Optional[str] = None,
                              template_vars: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """组装结构化正文与插件通知模板身份，旧宿主返回空字典。"""
    if not _RICH_AVAILABLE or content is None:
        return {}
    kwargs: Dict[str, Any] = {"rich_content": content}
    if notice_type:
        kwargs["notice_type"] = notice_type
        if template_vars:
            kwargs["template_vars"] = template_vars
    return kwargs


def _simple_content(title: str, text: Optional[str] = None) -> Any:
    """把标题和说明文本包装成最小结构化通知。"""
    if not _RICH_AVAILABLE:
        return None
    blocks = [NotificationBlock(text=str(text))] if text else []
    return NotificationContent(title=str(title or ""), blocks=blocks, footer=_PLUGIN_SOURCE)


def _media_year(mediainfo: Any) -> str:
    """读取媒体年份，兼容 year / release_date / title_year 三种来源。"""
    year = getattr(mediainfo, "year", None)
    if year:
        return str(year)
    release = str(getattr(mediainfo, "release_date", "") or "")
    if release[:4].isdigit():
        return release[:4]
    match = re.search(r"\((\d{4})\)", str(getattr(mediainfo, "title_year", "") or ""))
    return match.group(1) if match else ""


def _tmdb_link(mediainfo: Any) -> Any:
    """按媒体类型和 TMDB ID 生成外链，无有效 ID 时返回 None。"""
    tmdb_id = getattr(mediainfo, "tmdb_id", None)
    if not tmdb_id:
        return None
    mtype = getattr(mediainfo, "type", None)
    kind = "movie" if getattr(mtype, "value", mtype) == MediaType.MOVIE.value else "tv"
    try:
        return NotificationLink(label=f"TMDB:{tmdb_id}", url=f"https://www.themoviedb.org/{kind}/{tmdb_id}")
    except Exception:
        return None


def build_follow_up_content(mediainfo: Any, title: str, prompt: Optional[str] = None,
                            extra_fields: Optional[List[tuple]] = None) -> Any:
    """构建续作发现提醒的结构化通知：媒体字段 + 提示段落 + TMDB 链接。"""
    if not _RICH_AVAILABLE:
        return None
    fields: List[Any] = []
    mtype = getattr(mediainfo, "type", None)
    mtype_value = getattr(mtype, "value", mtype)
    if mtype_value:
        fields.append(NotificationField("类型", str(mtype_value)))
    year = _media_year(mediainfo)
    if year:
        fields.append(NotificationField("年份", year))
    score = getattr(mediainfo, "vote_average", None)
    if score:
        try:
            fields.append(NotificationField("评分", f"{float(score):.1f}"))
        except (TypeError, ValueError):
            pass
    for item in extra_fields or []:
        if not item or len(item) < 2:
            continue
        label, value = item[0], item[1]
        full_width = bool(item[2]) if len(item) > 2 else False
        if value in (None, ""):
            continue
        fields.append(NotificationField(str(label), str(value), full_width=full_width))
    link = _tmdb_link(mediainfo)
    blocks = [NotificationBlock(text=str(prompt))] if prompt else []
    return NotificationContent(
        title=str(title or ""),
        fields=fields,
        links=[link] if link is not None else [],
        blocks=blocks,
        footer=_PLUGIN_SOURCE,
    )


def build_notification_types() -> List[Any]:
    """声明续作提醒通知类型与预览样本，供宿主通知模板设置页展示。"""
    if not _RICH_AVAILABLE:
        return []
    content = NotificationContent(
        title="🆕 示例剧集 (2026) S02E03 即将播出",
        fields=[
            NotificationField("类型", "电视剧"),
            NotificationField("年份", "2026"),
            NotificationField("评分", "8.4"),
            NotificationField("季集", "S02E03"),
            NotificationField("播出日期", "2026-12-25"),
            NotificationField("标题", "示例剧集标题", full_width=True),
        ],
        links=[NotificationLink(label="TMDB:12345", url="https://www.themoviedb.org/tv/12345")],
        blocks=[NotificationBlock(text="👉 是否订阅该系列的最新作品？")],
        footer=_PLUGIN_SOURCE,
    )
    return [
        PluginNotificationType(
            type=NOTICE_FOLLOW_UP,
            name="续作发现提醒",
            description="发现系列续作或新集即将播出时发送订阅确认通知。",
            sample=PluginNotificationSample(
                title="🆕 示例剧集 (2026) S02E03 即将播出",
                text="🎬 标题：示例剧集标题\n📅 播出日期：2026-12-25\n👉 是否订阅该系列的最新作品？",
                content=content,
                variables={"title": "示例剧集", "year": "2026", "season": 2, "episode": 3},
            ),
        ),
    ]


class FollowUpShyConfig(BaseModel):
    """续作跟进插件配置"""
    # 插件开关
    enabled: bool = False
    # 提前提醒天数
    after_days: int = Field(default=2, ge=1, le=30)
    # 系列检查年限
    threshold_years: int = Field(default=15, ge=2, le=50)
    # cron 表达式
    cron: str = ""
    # 单次运行开关
    onlyonce: bool = False
    # 检查订阅历史
    check_sub_history: bool = True
    # 媒体库
    libraries: List[str] = []


class FollowUpShy(_PluginBase):
    # 插件名称
    plugin_name = "续作跟进魔改版"
    # 插件描述
    plugin_desc = "根据媒体库或订阅历史检查系列续作并通知订阅，适配 MoviePilot V3。"
    # 插件图标
    plugin_icon = "https://raw.githubusercontent.com/shyblacktea/MoviePilot-Plugins/main/icons/notifytogroupshy.png"
    # 插件版本
    plugin_version = "0.0.7"
    # 插件作者
    plugin_author = "Attente,shyblacktea"
    # 作者主页
    author_url = "https://github.com/shyblacktea"
    # 插件配置项ID前缀
    plugin_config_prefix = "followupshy_"
    # 加载顺序
    plugin_order = 99
    # 可使用的用户级别
    auth_level = 2

    # 私有属性
    _last_request_time = 0
    _request_lock = asyncio.Lock()
    _min_interval = 0.025

    # 配置
    config: Optional[FollowUpShyConfig] = None

    def init_plugin(self, config: dict = None):

        # 停止现有任务
        self.stop_service()
        self.load_config(config)

        self.tmdbapi = TmdbApi()

        if self.config.onlyonce:
            self.schedule_once()
            # 关闭一次性开关
            self.config.onlyonce = False
            self.__update_config()

    def load_config(self, config: dict):
        """加载配置"""
        self.config = FollowUpShyConfig(**config) if config else FollowUpShyConfig()

    def schedule_once(self):
        logger.info("续作跟进，立即运行一次")
        return asyncio.run_coroutine_threadsafe(self.follow_up(), global_vars.loop)

    def __update_config(self):
        """更新配置"""
        self.update_config(self.config.model_dump())

    def get_form(self):
        # 获取所有启用的媒体服务器及其库信息
        mediaservers = ServiceConfigHelper.get_mediaserver_configs() or []
        libraryitems = [
            {"title": library.name, "value": library.id, "subtitle": mediaserver.name}
            for mediaserver in mediaservers
            if mediaserver and mediaserver.enabled
            for library in (MediaServerChain().librarys(mediaserver.name) or [])
        ]

        return [
            {
                'component': 'VForm',
                'content': [
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {'cols': 6, 'md': 4},
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'enabled',
                                            'label': '启用插件',
                                        },
                                    }
                                ],
                            },
                            {
                                'component': 'VCol',
                                'props': {'cols': 6, 'md': 4},
                                'content': [
                                    {
                                        # 'component': 'VTextField', # 组件替换为VCronField
                                        'component': 'VCronField',
                                        'props': {
                                            'model': 'cron',
                                            'label': '执行周期',
                                            'placeholder': '5位cron表达式，留空自动',
                                        },
                                    }
                                ],
                            },
                            {
                                'component': 'VCol',
                                'props': {'cols': 6, 'md': 4},
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'onlyonce',
                                            'label': '立即运行一次',
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {'cols': 6, 'md': 4},
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'check_sub_history',
                                            'label': '检查订阅历史',
                                        },
                                    }
                                ],
                            },
                            {
                                'component': 'VCol',
                                'props': {'cols': 6, 'md': 3},
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'after_days',
                                            'label': '提前提醒(天)',
                                            'type': 'number',
                                            'min': 1,
                                            'max': 30,
                                            'step': 1,
                                        },
                                    }
                                ],
                            },
                            {
                                'component': 'VCol',
                                'props': {'cols': 6, 'md': 5},
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'threshold_years',
                                            'label': '检查年限',
                                            'placeholder': '播出或上映时间超出年限则不再检查',
                                            'type': 'number',
                                            'min': 2,
                                            'max': 50,
                                            'step': 1,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {'cols': 12, 'md': 12},
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'model': 'libraries',
                                            'label': '选择媒体库',
                                            'chips': True,
                                            'multiple': True,
                                            'clearable': True,
                                            'items': libraryitems,
                                            'item-props': True
                                        }
                                    }
                                ],
                            },
                        ],
                    },
                ],
            },
        ], {
            "enabled": False,
            "after_days": 2,
            "threshold_years": 15,
            "cron": "",
            "onlyonce": False,
            "check_sub_history": True,
            "libraries": [],
        }

    def get_service(self) -> List[Dict[str, Any]]:
        """
        注册插件公共服务
        """
        if self.config.enabled:
            trigger = CronTrigger.from_crontab(self.config.cron) if self.config.cron else "interval"
            kwargs = {"hours": 24} if not self.config.cron else {}
            return [
                {
                    "id": "FollowUpShy",
                    "name": "续作跟进",
                    "trigger": trigger,
                    "func": self.follow_up,
                    "kwargs": kwargs,
                }
            ]
        return []

    def stop_service(self):
        """退出插件"""
        pass

    def get_api(self):
        pass

    def get_notification_types(self) -> List[Any]:
        """声明续作提醒通知类型，供宿主通知模板设置页展示与预览。"""
        return build_notification_types()

    def get_command(self):
        return [
            {
                "cmd": "/follow_up",
                "event": EventType.PluginAction,
                "desc": "续作跟进",
                "category": "",
                "data": {"action": "follow_up"}
            }
        ]

    def get_page(self):
        pass

    def get_state(self):
        return self.config.enabled

    @eventmanager.register(EventType.PluginAction)
    def action_event_handler(self, event: Event):
        """
        远程命令处理
        """
        event_data = event.event_data
        if not event_data or event_data.get("action") != "follow_up":
            return

        self.post_message(channel=event_data.get("channel"),
                          title=f"【续作跟进】开始执行 ...",
                          userid=event_data.get("user"),
                          **_rich_notification_kwargs(_simple_content("【续作跟进】开始执行 ...")))
        # 执行任务
        try:
            future = self.schedule_once()
            future.result() # 等待任务完成
            result_msg = {"title": "【续作跟进】执行完成",
                          **_rich_notification_kwargs(_simple_content("【续作跟进】执行完成"))}
        except Exception as e:
            logger.error(f"执行续作跟进任务出错: {str(e)}")
            result_msg = {"title": "【续作跟进】执行失败",
                          "text": f"错误信息: {str(e)}",
                          **_rich_notification_kwargs(_simple_content("【续作跟进】执行失败", f"错误信息: {str(e)}"))}

        # 发送消息
        self.post_message(channel=event_data.get("channel"),
                        userid=event_data.get("user"),
                        **result_msg)

    async def _fetch_tmdb_info(self, mtype: str, tmdbid: int) -> Optional[dict]:
        # 频率限制
        async with self._request_lock:
            now = time.time()
            elapsed = now - self._last_request_time
            if elapsed < self._min_interval:
                await asyncio.sleep(self._min_interval - elapsed)
            self._last_request_time = time.time()

        try:
            if mtype == MediaType.MOVIE.value:
                if details := await self.tmdbapi.movie.async_details(tmdbid):
                    return {
                        "title_year": f"{details.get('title')} ({details.get('release_date')[:4]})",
                        "type": MediaType.MOVIE,
                        "tmdb_id": tmdbid,
                        "release_date": details.get("release_date"),
                        "belongs_to_collection": details.get("belongs_to_collection")
                    }
            elif mtype == MediaType.TV.value:
                if details := await self.tmdbapi.tv.async_details(tmdbid):
                    return {
                        "title_year": f"{details.get('name')} ({details.get('first_air_date')[:4]})",
                        "type": MediaType.TV,
                        "tmdb_id": tmdbid,
                        "last_air_date": details.get("last_air_date"),
                        "next_episode_to_air": details.get("next_episode_to_air")
                    }
            return None
        except Exception as e:
            logger.debug(f"获取TMDB信息失败 ({mtype} {tmdbid}): {e}")
            return None

    async def follow_up(self):
        # 获取忽略列表
        _ignore = self.get_ignore_keys()
        # 获取系列合集
        collections = self.get_collections()
        # 获取需要跟进的媒体
        his = self._need_follow_up(_ignore, collections)
        if not his:
            logger.info("没有需要跟进的媒体项。")
            return

        await self._filter_media(his, _ignore, collections)

        if collections:
            self.collection_follow_up(collections, _ignore)

        self.save_collections(collections)
        logger.info("续作跟进执行完成。")

    async def _filter_media(self, his: set[tuple[str, int]], _ignore: set[tuple[str, int]], collections: dict[str, dict]):

        logger.info(f"开始对 {len(his)} 个条目进行预检...")

        tasks = [self._fetch_tmdb_info(mtype, tmdbid) for mtype, tmdbid in his]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        items_for_full_recognition = []
        _collection_ids = set()
        his_list = list(his)

        for i, min_info in enumerate(results):
            key = his_list[i]

            if isinstance(min_info, Exception):
                logger.debug(f"获取TMDB信息失败 ({key}): {min_info}")
                continue

            if not min_info:
                continue

            # 电视剧或非系列电影检查年限
            if not min_info.get("belongs_to_collection"):
                air_date = min_info.get("last_air_date") or min_info.get("release_date")
                if air_date and not self.is_date_in_range(air_date, datetime.now(), 365 * self.config.threshold_years):
                    logger.info(f"{key} {min_info['title_year']} 已超过设定年限: {self.config.threshold_years} 年，不再跟进")
                    _ignore.add(key)
                    self.update_ignore_keys(key)
                    continue

            # 检查具体更新
            if min_info["type"] == MediaType.TV:
                next_episode = min_info.get("next_episode_to_air")
                if next_episode and self.is_date_in_range(next_episode.get("air_date"), threshold_days=self.config.after_days):
                    items_for_full_recognition.append(key)

            elif min_info["type"] == MediaType.MOVIE:
                collection = min_info.get("belongs_to_collection")
                if collection and collection["id"] not in _collection_ids:
                    _collection_ids.add(collection["id"])
                    items_for_full_recognition.append(key)

        logger.info(f"发现 {len(items_for_full_recognition)} 个有价值的新条目。")

        if not items_for_full_recognition:
            return

        subscribed_items = self._get_subscribed_items()

        for mtype, tmdbid in items_for_full_recognition:

            mediainfo = self.chain.recognize_media(media_source=MediaSource.TMDB, media_id=str(tmdbid), mtype=MediaType(mtype))
            if not mediainfo:
                continue

            if self._is_subscribed(mediainfo, subscribed_items):
                logger.info(f"{mediainfo.title_year} 已存在订阅，跳过续作通知")
                continue

            if mediainfo.type == MediaType.MOVIE:
                self._handle_movie(mediainfo, collections)
            else:
                self._handle_tv_show(mediainfo)

    def _handle_movie(self, mediainfo: MediaInfo, collections: dict):
        """处理电影逻辑"""
        collection_id, collection_name = self._get_collection_id(mediainfo)
        if not collection_id:
            return

        if str(collection_id) not in collections:
            collections[str(collection_id)] = {"follow_up": True, "name": collection_name}
            logger.info(f"{mediainfo.tmdb_id} {mediainfo.title_year} 添加至系列合集 {collection_id} {collection_name}")

    def _handle_tv_show(self, mediainfo: MediaInfo):
        """处理电视剧逻辑"""
        next_episode = mediainfo.next_episode_to_air

        if not (air_date := next_episode.get("air_date")):
            logger.info(f"{mediainfo.tmdb_id} {mediainfo.title_year} 没有新集或播出日期")
            return

        # 获取季号和集号
        season_number = next_episode.get("season_number", 1)
        episode_number = next_episode.get("episode_number", 1)

        # 补零格式化
        season_number_str = f"S{season_number:02d}"
        episode_number_str = f"E{episode_number:02d}"

        msg_title = f"🆕 {mediainfo.title_year} {season_number_str}{episode_number_str} 即将播出"
        prompt = "👉 是否订阅该系列的最新作品？"
        msg_text = (
            f"🎬 标题：{next_episode['name'] or '暂无标题'}\n"
            f"📅 播出日期：{air_date[:10]}\n"
            f"{prompt}\n"
        )

        self._send_menu_message(
            mediainfo,
            msg_title,
            msg_text,
            prompt=prompt,
            extra_fields=[
                ("季集", f"{season_number_str}{episode_number_str}"),
                ("播出日期", air_date[:10]),
                ("标题", next_episode['name'] or "暂无标题", True),
            ],
        )

    def collection_follow_up(self, collections: dict[str, dict], ignore: set[tuple]):
        from app.chain.tmdb import TmdbChain
        tmdbchain = TmdbChain()

        logger.info(f"开始检查 {len(collections)} 个电影合集...")
        subscribed_items = self._get_subscribed_items()
        for collection_id, followinfo in collections.items():
            if not followinfo.get("follow_up"):
                continue

            collection_info = tmdbchain.tmdb_collection(collection_id=int(collection_id))
            if not collection_info:
                continue

            # 查找最新电影
            latest_part = max(collection_info, key=lambda p: p.release_date or "0000-00-00")
            media_type = latest_part.type
            tmdbid = latest_part.tmdb_id

            latest_release_date = followinfo.get("latest_release_date") or "0000-00-00"
            latest_air_date = followinfo.get("air_date")

            if latest_part.release_date > latest_release_date:
                # 更新系列信息
                followinfo["parts"] = [self.build_key(p.type.value, p.tmdb_id) for p in collection_info]
                followinfo["latest_release_date"] = latest_part.release_date

            # 判断是否仍需追踪该系列
            if not self._should_track_media(latest_part):
                followinfo["follow_up"] = False

            if latest_air_date and not self.is_date_in_range(
                latest_air_date, threshold_days=self.config.after_days
            ):
                logger.info(
                    f"{followinfo.get('name') or collection_id} 没有新的系列电影上映")
                continue

            if not followinfo["follow_up"] or (latest_part.type.value, latest_part.tmdb_id) in ignore:
                continue

            # 获取数字发行日期
            if media_type == MediaType.MOVIE:
                next_air_date, msg = self.find_earliest_date(tmdbid)
                followinfo["air_date"] = next_air_date
            else:
                next_air_date = None

            # 判断是否符合提醒时间
            if next_air_date is None or not self.is_date_in_range(next_air_date, threshold_days=self.config.after_days):
                logger.info(
                    f"{latest_part.title} 非院线发行日期: {next_air_date if next_air_date else '暂无'}，不符合提醒条件")
                continue

            if self._is_subscribed(latest_part, subscribed_items):
                logger.info(f"{latest_part.title_year} 已存在订阅，跳过续作通知")
                continue

            msg_title = f"🆕 {followinfo.get('name')} 有新的电影即将上线！"
            prompt = "👉 是否订阅该系列的最新作品？"
            msg_text = (
                f"🎬 最新电影：{latest_part.title_year}\n"
                f"{msg}\n"
                f"📅 日期：{next_air_date[:10]}\n\n"
                f"{prompt}"
                )

            self._send_menu_message(
                latest_part,
                msg_title,
                msg_text,
                prompt=prompt,
                extra_fields=[
                    ("日期", next_air_date[:10]),
                    ("最新电影", latest_part.title_year, True),
                    ("发行信息", msg, True),
                ],
            )

    def _get_collection_id(self, mediainfo: MediaInfo) -> tuple[Optional[int], Optional[str]]:
        """获取媒体的合集ID"""
        tmdb_info = mediainfo.tmdb_info

        collection_id = tmdb_info["belongs_to_collection"].get("id")
        if not collection_id:
            logger.warn(f"{mediainfo.tmdb_id} {mediainfo.title_year} 未获取到所属合集ID, 等待下次检查")

        return collection_id, tmdb_info["belongs_to_collection"].get("name")

    def _should_track_media(self, mediainfo: MediaInfo) -> bool:
        """判断是否在跟进时间范围内"""
        air_date = mediainfo.last_air_date or mediainfo.release_date
        if not air_date or not self.is_date_in_range(air_date, datetime.now(), 365 * self.config.threshold_years):
            logger.info(f"{mediainfo.title_year} 已超过设定年限: {self.config.threshold_years} 年，不再跟进")
            return False

        return True

    def find_earliest_date(self, tmdbid: int):
        results = TmdbApi().movie.release_dates(tmdbid) or []
        _release_date, iso_3166_1, note, _type = "9999-12-31T23:59:59.999Z", "", "", 4
        for result in results:
            for _d in result.get("release_dates", []):
                if _d.get("type", 0) > 3 and (_date := _d.get("release_date")) and _date < _release_date:
                    _release_date, iso_3166_1, note, _type = _date, result.get("iso_3166_1"), _d.get("note"), _d.get("type")
        return _release_date if _release_date != "9999-12-31T23:59:59.999Z" else None, self.movie_release_info(iso_3166_1, note, _type)

    def _need_follow_up(self, ignore: set[tuple[str, int]], collections: dict[str, dict]) -> set[tuple[str, int]]:
        # 订阅
        subscriptions = self._get_subscribed_items()
        # 已发送跟进通知
        notified_items = {_key for data in self.get_data() if (_key := self.parse_key(data.key))}

        # 移除已订阅
        already_subscribed_items = (ignore | notified_items) & subscriptions
        if already_subscribed_items:
            logger.debug(f"清理 {len(already_subscribed_items)} 个已订阅的忽略项")
            for item in already_subscribed_items:
                ignore.discard(item)
                self.del_data(self.build_key(*item))
            self.save_ignore_keys(ignore)

        # 排除已订阅 已发送未处理的条目
        ignore |= subscriptions | notified_items

        # 检索排除包含合集中的条目
        excluded_items = {
            _key
            for collection in collections.values()
            if (parts := collection.get("parts"))
            for k in parts
            if (_key := self.parse_key(k))
        }.union(ignore)

        # 媒体服务器
        serveritems = self.get_media_server_items(exclude=excluded_items)
        subscribehis = {(sub.type, int(sub.media_id)) for sub in self.get_subscribe_history(exclude=excluded_items) if normalize_media_source(sub.media_source) == MediaSource.TMDB and sub.media_id} if self.config.check_sub_history else set()
        return serveritems.union(subscribehis)

    @staticmethod
    def _get_subscribed_items() -> set[tuple[str, int]]:
        """返回当前所有 TMDB 订阅的媒体身份，用于统一抑制重复通知。"""
        return {
            (sub.type, int(sub.media_id))
            for sub in SubscribeOper().list()
            if str(sub.media_source) == str(MediaSource.TMDB) and sub.media_id
        }

    @staticmethod
    def _is_subscribed(mediainfo: MediaInfo, subscribed_items: set[tuple[str, int]]) -> bool:
        """按媒体类型和 TMDB ID 判断目标续作是否已经订阅。"""
        return (mediainfo.type.value, int(mediainfo.tmdb_id)) in subscribed_items

    @eventmanager.register(EventType.MessageAction)
    def message_action(self, event: Event):
        """
        处理消息按钮回调
        """
        event_data = event.event_data
        if not event_data or event_data.get("plugin_id") != self.__class__.__name__:
            return

        text_parts = (event_data.get("text") or "").split("|", 1)
        if len(text_parts) < 2:
            return
        action, _key = text_parts

        handler_map = {"add": self._handle_add, "ignore": self._handle_ignore}
        if handler := handler_map.get(action):
            handler(event_data.get("channel"), event_data.get("source"), event_data.get("userid"),
                    event_data.get("original_message_id"), event_data.get("original_chat_id"), _key)

    def _send_menu_message(self, mediainfo: MediaInfo, title: str, text: str,
                           prompt: Optional[str] = None, extra_fields: Optional[List[tuple]] = None):
        """
        发送主菜单
        """
        _key = self.build_key(mediainfo.type.value, mediainfo.tmdb_id)
        buttons = [[
            {"text": "📼 追加订阅", "callback_data": f"[PLUGIN]{self.__class__.__name__}|add|{_key}"},
            {"text": "💤 不再提醒", "callback_data": f"[PLUGIN]{self.__class__.__name__}|ignore|{_key}"}
        ]]
        content = build_follow_up_content(mediainfo, title, prompt=prompt, extra_fields=extra_fields)
        next_episode = getattr(mediainfo, "next_episode_to_air", None) or {}
        self.post_message(
            title=title,
            text=text,
            mtype=NotificationType.Plugin,
            buttons=buttons,
            **_rich_notification_kwargs(
                content,
                notice_type=NOTICE_FOLLOW_UP,
                template_vars={
                    "title": str(getattr(mediainfo, "title", "") or ""),
                    "year": _media_year(mediainfo),
                    "season": int(next_episode.get("season_number") or 0),
                    "episode": int(next_episode.get("episode_number") or 0),
                },
            ),
        )
        self.save_data(_key, self.clean_media_info(mediainfo))

    def _prepare_subscribe_payload(self, data: dict) -> dict:
        """
        规范化订阅新增参数：剔除旧版残留字段 (tmdbid/doubanid/bangumiid)，
        按 V3 媒体身份合同处理 media_source / media_id（身份不完整时两者一并移除）。
        """
        if not data:
            return {}
        payload = dict(data)
        legacy_tmdb_id = payload.pop("tmdbid", None)
        payload.pop("doubanid", None)
        payload.pop("bangumiid", None)

        media_source = normalize_media_source(payload.get("media_source"))
        media_id = str(payload.get("media_id") or "").strip()
        if not media_source and legacy_tmdb_id:
            media_source = MediaSource.TMDB
            media_id = str(legacy_tmdb_id).strip()

        if media_source and media_id and media_id != "0":
            payload["media_source"] = media_source
            payload["media_id"] = media_id
        else:
            payload.pop("media_source", None)
            payload.pop("media_id", None)

        mtype = payload.get("mtype")
        if isinstance(mtype, str):
            try:
                payload["mtype"] = MediaType(mtype)
            except Exception:
                pass
        return payload

    def _handle_add(self, channel, source, userid, original_message_id, original_chat_id, _key: str):
        data = self.get_data(_key) or {}
        if not data:
            msg, buttons = "信息已过时", None
        else:
            payload = self._prepare_subscribe_payload(data)
            sid, msg = SubscribeChain().add(**payload, username=self.plugin_name)
            if sid:
                self.del_data(_key)
                self.chain.delete_message(channel, source, original_message_id, original_chat_id)
                return
            buttons = [[
                {"text": "📼 重试", "callback_data": f"[PLUGIN]{self.__class__.__name__}|add|{_key}"},
                {"text": "💤 忽略", "callback_data": f"[PLUGIN]{self.__class__.__name__}|ignore|{_key}"}
            ]]
        self.post_message(channel=channel, title="添加订阅失败", text=f"原因: {msg}", userid=userid, buttons=buttons,
                          original_message_id=original_message_id, original_chat_id=original_chat_id,
                          **_rich_notification_kwargs(_simple_content("添加订阅失败", f"原因: {msg}")))

    def _handle_ignore(self, channel, source, userid, original_message_id, original_chat_id, _key):

        data = self.get_data(_key) or {}
        self.del_data(_key)
        self.update_ignore_keys(_key)

        title = f"已忽略订阅 {data.get('title')} ({data.get('year')})" if data and data.get('title') else f"已忽略订阅 {_key}"
        self.post_message(
            channel=channel,
            source=source,
            title=title,
            userid=userid,
            original_message_id=original_message_id,
            original_chat_id=original_chat_id,
            **_rich_notification_kwargs(_simple_content(title)),
        )

    def get_media_server_items(self, exclude: set[tuple] = set()) -> set[tuple[str, int]]:
        # 获取所有媒体服务器
        mediaservers = ServiceConfigHelper.get_mediaserver_configs()
        if not mediaservers:
            return
        items = set()
        serverchain = MediaServerChain()
        # 遍历媒体服务器
        for mediaserver in mediaservers:
            if not mediaserver:
                continue
            if not mediaserver.enabled:
                continue
            server_name = mediaserver.name
            libraries = serverchain.librarys(server_name)
            if not libraries:
                continue
            for library in libraries:
                if library.id not in self.config.libraries:
                    continue
                logger.info(f"正在获取 {server_name} 媒体库 {library.name} ...")

                for item in serverchain.items(server=server_name, library_id=library.id):
                    if not item or not item.media_id or normalize_media_source(item.media_source) != MediaSource.TMDB:
                        continue
                    # 类型
                    item_type = "电视剧" if item.item_type in ["Series", "show"] else "电影"
                    # 插入数据
                    if (_key := (item_type, item.media_id)) not in exclude:
                        items.add(_key)
        return items

    def clean_media_info(self, mediainfo: MediaInfo) -> dict:
        """
        清洗 mediainfo 对象，仅保留关键字段用于存储或传输，适配 V3 订阅字段模型
        """
        if not mediainfo:
            return {}
        season = None
        if mediainfo.type == MediaType.TV:
            if mediainfo.next_episode_to_air and isinstance(mediainfo.next_episode_to_air, dict):
                season = mediainfo.next_episode_to_air.get("season_number")
            if season is None:
                season = mediainfo.number_of_seasons or 1
        # 查询订阅历史
        history = self.get_subscribe_history(media_id=str(mediainfo.tmdb_id), type=mediainfo.type)
        total_episode = next((item.total_episode for item in history if item.season == season), 0)
        payload = {
            "title": mediainfo.title,
            "year": mediainfo.year,
            "mtype": mediainfo.type.value if mediainfo.type else None,
            "media_source": MediaSource.TMDB.value,
            "media_id": str(mediainfo.tmdb_id),
            "episode_group": mediainfo.episode_group,
        }
        if season is not None:
            payload["season"] = season
        if total_episode:
            payload["start_episode"] = total_episode + 1
        return payload

    def get_ignore_keys(self) -> set[tuple[str, int]]:
        _keys = self.get_data("ignore_keys") or []
        return {self.parse_key(key) for key in _keys}

    def save_ignore_keys(self, keys: set[tuple[str, int]]):
        _keys = [self.build_key(*key) for key in keys]
        self.save_data("ignore_keys", _keys)

    def update_ignore_keys(self, key: Union[tuple[str, int], str]):
        """将 key 添加到忽略列表中"""
        if isinstance(key, str):
            key = self.parse_key(key)
            if not key:
                return
        self.save_ignore_keys(self.get_ignore_keys().union({key}))

    def get_collections(self) -> dict[str, dict]:
        return self.get_data("collections") or {}

    def save_collections(self, collections: dict):
        self.save_data("collections", collections)

    @staticmethod
    def get_subscribe_history(media_id: str = None, type: MediaType = None, exclude: set = None) -> list:
        """通过订阅历史 Oper 分页查询 TMDB 来源记录，避免全表加载与字段类型硬编码。"""
        try:
            kwargs = {}
            if media_id:
                kwargs["media_source"] = MediaSource.TMDB
                kwargs["media_id"] = str(media_id)
            if type:
                kwargs["media_types"] = (type,)
            filters = SubscriptionHistoryFilter(**kwargs)

            page_size = 200
            page_number = 1
            histories = []
            exclude_pairs = {(str(t), str(m)) for t, m in (exclude or set())}
            while True:
                records, total = SubscribeHistoryOper().query(
                    filters=filters,
                    page=QueryPageRequest(
                        page=page_number,
                        count=page_size,
                        sort=QuerySort(field=QuerySortField.ID, direction=QuerySortDirection.ASC),
                    ),
                )
                for record in records:
                    if normalize_media_source(getattr(record, "media_source", None)) != MediaSource.TMDB:
                        continue
                    media_id_val = getattr(record, "media_id", None)
                    if not media_id_val:
                        continue
                    type_val = getattr(getattr(record, "type", None), "value", getattr(record, "type", None))
                    if exclude_pairs and (str(type_val), str(media_id_val)) in exclude_pairs:
                        continue
                    histories.append(record)
                if page_number * page_size >= total:
                    break
                page_number += 1
            return histories
        except Exception as e:
            logger.error(f"获取订阅历史失败: {e!s}")
            return []

    @staticmethod
    def build_key(mtype: str, tmdbid: int) -> str:
        return f"{mtype}.{tmdbid}"

    @staticmethod
    def parse_key(key_str: str) -> Optional[tuple[str, int]]:
        try:
            type_str, tmdbid_str = key_str.split(".", 1)
            return type_str, int(tmdbid_str)
        except ValueError:
            return None
        except Exception as e:
            logger.warn(f"解析key失败: {key_str}, 错误: {str(e)}")
            return None

    @staticmethod
    def movie_release_info(iso_code: str, note, type_id) -> str:
        type_name = {4: "数字发行", 5: "实体发行", 6: "电视播放"}
        iso_to_country_cn = {"US": "美国", "GB": "英国", "FR": "法国", "DE": "德国", "JP": "日本", "KR": "韩国", "CN": "中国", "HK": "中国香港", "TW": "中国台湾"}
        return (f"🌍 地区：{iso_to_country_cn.get(iso_code.upper(), '未知地区')}\n"
                f"📼 渠道：{note or '未知'}\n"
                f"🏷️ 类型：{type_name.get(int(type_id), '未知发行渠道')}")

    @staticmethod
    def is_date_in_range(air_date: Union[datetime, str], reference_date: Optional[Union[datetime, str]] = None, threshold_days: int = 2) -> bool:
        """
        两个日期接近或在未来指定天数内

        :param air_date: 目标日期
        :param reference_date: 参考日期
        :param threshold_days: 阈值天数
        :return: bool

        只传入 target_date 时，判断是否在未来 threshold_days 天内
        传入 target_date 和 reference_date 时，判断两个日期是否接近
        """
        try:
            # 解析目标日期
            if isinstance(air_date, datetime):
                date1 = air_date.date()
            elif isinstance(air_date, str):
                date1 = datetime.strptime(air_date[:10], "%Y-%m-%d").date()
            else:
                date1 = datetime.now().date()

            # 单日期模式：是否在未来threshold_days内
            if reference_date is None:
                today = datetime.now().date()
                delta = (date1 - today).days
                return 0 <= delta <= threshold_days

            # 双日期模式：两个日期是否接近
            if isinstance(reference_date, datetime):
                date2 = reference_date.date()
            elif isinstance(reference_date, str):
                date2 = datetime.strptime(reference_date[:10], '%Y-%m-%d').date()
            # 天数差
            delta = (date1 - date2).days
            return abs(delta) <= threshold_days

        except (ValueError, TypeError) as e:
            logger.error(f"日期格式错误: {str(e)}")
            return False

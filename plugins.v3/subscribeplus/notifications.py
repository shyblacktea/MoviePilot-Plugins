"""订阅下载增强的结构化通知。

宿主按渠道能力把 ``NotificationContent`` 渲染成表格、分节与折叠段落，
纯文本渠道和消息历史继续使用 ``telegram.py`` 里的原始正文。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .telegram import (
    CANDIDATE_PAGE_SIZE,
    _candidate_detail_lines,
    scan_summary_item_view,
)

try:  # 旧宿主没有结构化通知 SDK 时回退为纯文本发送
    from app.sdk.notification import (
        NotificationBlock,
        NotificationContent,
        NotificationField,
        NotificationLink,
        PluginNotificationSample,
        PluginNotificationType,
    )
except Exception:  # pragma: no cover - 旧宿主兼容
    NotificationBlock = NotificationContent = NotificationField = NotificationLink = None
    PluginNotificationSample = PluginNotificationType = None
    _RICH_AVAILABLE = False
else:
    _RICH_AVAILABLE = True

NOTICE_SCAN_SUMMARY = "scan_summary"
NOTICE_SHOW_DETAIL = "show_detail"


def rich_notification_kwargs(
    rich_content: Any,
    notice_type: Optional[str] = None,
    template_vars: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """把结构化正文与插件通知模板身份组装成 ``post_message`` 关键字参数。

    :param rich_content: 结构化通知；旧宿主不可用时为 None
    :param notice_type: 插件声明的通知类型，用于通知模板分支
    :param template_vars: 模板顶层变量
    :return: 可直接展开传给 ``post_message`` 的字典
    """
    if not _RICH_AVAILABLE or rich_content is None:
        return {}
    kwargs: Dict[str, Any] = {"rich_content": rich_content}
    if notice_type:
        kwargs["notice_type"] = notice_type
        if template_vars:
            kwargs["template_vars"] = template_vars
    return kwargs


def _tmdb_link(item: Dict[str, Any]) -> Optional[Any]:
    """按诊断项的媒体身份生成 TMDB 链接，无有效身份时返回 None。"""
    source = str(item.get("media_source") or "").strip().lower()
    media_id = str(item.get("media_id") or "").strip()
    if source not in {"themoviedb", "tmdb"} or not media_id.isdigit():
        return None
    category = str(item.get("category") or "").strip()
    kind = "movie" if category == "电影" else "tv"
    return NotificationLink(label=f"TMDB:{media_id}", url=f"https://www.themoviedb.org/{kind}/{media_id}")


def build_simple_content(title: str, text: Optional[str] = None) -> Any:
    """把标题和说明文本包装成最小结构化通知。

    :param title: 通知标题
    :param text: 说明文本，为空时只保留标题
    :return: ``NotificationContent``；旧宿主返回 None
    """
    if not _RICH_AVAILABLE:
        return None
    blocks = [NotificationBlock(text=str(text))] if text else []
    return NotificationContent(title=str(title or ""), blocks=blocks)


def build_scan_summary_content(
    items: List[Dict[str, Any]],
    scan_stats: Optional[Dict[str, Any]] = None,
) -> Any:
    """构建扫描汇总的结构化通知：统计字段 + 每部作品的分节条目。

    :param items: 扫描诊断项列表
    :param scan_stats: 扫描统计（total / paused）
    :return: ``NotificationContent``；旧宿主返回 None
    """
    if not _RICH_AVAILABLE:
        return None
    stats = scan_stats or {}
    fields: List[Any] = []
    if stats.get("total") is not None:
        fields.append(NotificationField("扫描", f"{stats.get('total')} 条"))
    if stats.get("paused") is not None:
        fields.append(NotificationField("暂停", f"{stats.get('paused')} 条"))
    fields.append(NotificationField("需确认", f"{len(items or [])} 部"))
    blocks: List[Any] = []
    for index, item in enumerate(items or [], start=1):
        view = scan_summary_item_view(item)
        blocks.append(
            NotificationBlock(
                title=f"{index}. {view['title']}{view['season_text']}",
                text=(
                    f"缺失集数：{view['episodes']}\n"
                    f"候选覆盖：{view['coverage']}\n"
                    f"说明：{view['reason']}"
                ),
            )
        )
    return NotificationContent(
        title="订阅下载增强：扫描结果",
        fields=fields,
        blocks=blocks,
        footer="请选择编号查看详情，或点击“关闭”删除本次扫描提示。",
    )


def build_item_content(
    item: Dict[str, Any],
    candidate_page: int = 0,
    candidate_page_size: int = CANDIDATE_PAGE_SIZE,
) -> Any:
    """构建单部作品缺失详情的结构化通知。

    :param item: 诊断项
    :param candidate_page: 候选资源页码
    :param candidate_page_size: 每页候选数量
    :return: ``NotificationContent``；旧宿主返回 None
    """
    if not _RICH_AVAILABLE:
        return None
    episodes = item.get("episodes") or []
    episode_text = ", ".join(f"E{episode.get('episode')}" for episode in episodes[:10]) or "未知"
    site_display = item.get("site_names") or item.get("sites") or []
    sites = ", ".join(str(site) for site in site_display) or "MP 默认搜索站点"
    candidates = item.get("candidates") or []
    title = str(item.get("title") or "订阅下载增强")
    fields: List[Any] = [
        NotificationField("季号", f"S{item.get('season')}"),
        NotificationField("缺失", episode_text),
        NotificationField("候选资源", f"{len(candidates)} 个"),
        NotificationField("诊断", str(item.get("message") or item.get("reason") or "未知"), full_width=True),
    ]
    if item.get("search_keyword_suggestion"):
        fields.append(
            NotificationField("建议搜索关键词", str(item.get("search_keyword_suggestion")), full_width=True)
        )
    fields.append(NotificationField("搜索站点", sites, full_width=True))

    blocks: List[Any] = []
    progress = item.get("subscription_site_progress") or []
    if progress:
        lines: List[str] = []
        for row in progress[:5]:
            site_name = row.get("site_name") or row.get("site") or "订阅站点"
            latest = int(row.get("latest_episode") or 0)
            target = int(row.get("target_episode") or 0)
            if latest and target:
                lines.append(f"{site_name}：最新疑似 E{latest:02d}，未发现 E{target:02d}")
            elif latest:
                lines.append(f"{site_name}：最新疑似 E{latest:02d}")
            else:
                lines.append(f"{site_name}：暂无已播集信息")
        if lines:
            blocks.append(NotificationBlock(title="订阅站点", text="\n".join(lines)))
    if candidates:
        detail_lines = _candidate_detail_lines(
            candidates, limit=candidate_page_size, page=candidate_page
        )
        blocks.append(NotificationBlock(title="候选资源", text="\n".join(detail_lines)))

    link = _tmdb_link(item)
    return NotificationContent(
        title=f"订阅下载增强：{title}",
        fields=fields,
        links=[link] if link is not None else [],
        blocks=blocks,
    )


def build_notification_types() -> List[Any]:
    """声明插件通知类型与预览样本，供宿主通知模板设置页展示。

    :return: ``PluginNotificationType`` 列表；旧宿主返回空列表
    """
    if not _RICH_AVAILABLE:
        return []
    sample_item = {
        "title": "示例剧集",
        "season": 2,
        "category": "电视剧",
        "media_source": "themoviedb",
        "media_id": "12345",
        "episodes": [{"episode": 7}, {"episode": 8}],
        "reason": "rule_blocked",
        "message": "存在目标集资源，但被订阅包含规则拦截",
        "candidates": [
            {
                "site_name": "示例站",
                "title": "示例剧集 S02E07 2160p WEB-DL H265-Example",
                "season": 2,
                "episodes": [7],
                "quality": "WEB-DL",
                "resolution": "2160p",
                "video_codec": "H265",
                "release_groups": ["Example"],
                "platforms": ["CR"],
                "seeders": 12,
            }
        ],
        "sites": ["1"],
        "site_names": ["示例站"],
    }
    sample_stats = {"total": 12, "paused": 2}
    return [
        PluginNotificationType(
            type=NOTICE_SCAN_SUMMARY,
            name="扫描结果汇总",
            description="订阅扫描发现缺集并需要确认时发送的汇总通知。",
            sample=PluginNotificationSample(
                title="订阅下载增强：扫描结果",
                text="本次扫描共有 1 部需确认：\n\n1. 示例剧集 S02\n• 缺失集数: E07/E08\n• 候选覆盖: E07\n• 说明: 规则拦截",
                content=build_scan_summary_content([sample_item], scan_stats=sample_stats),
                variables={"total": 12, "paused": 2, "count": 1},
            ),
        ),
        PluginNotificationType(
            type=NOTICE_SHOW_DETAIL,
            name="单部缺失详情",
            description="查看或通知单部作品缺集诊断、候选资源与订阅站点进度。",
            sample=PluginNotificationSample(
                title="订阅下载增强：示例剧集",
                text="剧名：示例剧集\n季号：S2；缺失：E7, E8\n候选资源：1 个",
                content=build_item_content(sample_item),
                variables={"title": "示例剧集", "season": 2, "episode_count": 2, "candidate_count": 1},
            ),
        ),
    ]

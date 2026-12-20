from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List


MAX_CALLBACK_BYTES = 64
CANDIDATE_PAGE_SIZE = 3
RESOURCE_PAGE_SIZE = 5


def make_token(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _default_plugin_id() -> str:
    """读取当前宿主绑定的插件实例 ID，未绑定时回退到源插件 ID。"""
    try:
        from app.runtime.log import current_plugin_instance_id

        return str(current_plugin_instance_id() or "SubscribePlus")
    except Exception:
        return "SubscribePlus"


def make_callback(action: str, token: str, plugin_id: str | None = None) -> str:
    """生成带插件命名空间的 Telegram 回调数据。"""
    callback = f"[PLUGIN]{plugin_id or _default_plugin_id()}|{action}:{token}"
    if len(callback.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError("Telegram callback_data 超过长度限制")
    return callback


def _page_count(total: int, page_size: int) -> int:
    if total <= 0:
        return 1
    return max(1, (total + page_size - 1) // page_size)


def _clamp_page(page: int, total: int, page_size: int) -> int:
    return max(0, min(int(page or 0), _page_count(total, page_size) - 1))


def build_main_menu(
    token: str,
    allow_rule_update: bool,
    can_identifier_fix: bool = False,
    candidate_count: int = 0,
    candidate_page: int = 0,
    candidate_page_size: int | None = None,
    search_keyword_suggestion: str = "",
    notification_suppression_days: int = 3,
    summary_token: str = "",
) -> List[List[Dict[str, str]]]:
    first_row = [{"text": "下载", "callback_data": make_callback("download", token)}]
    if allow_rule_update:
        first_row.append({"text": "调整规则", "callback_data": make_callback("rule", token)})
    rows = [first_row]
    candidate_page_size = max(1, int(candidate_page_size or CANDIDATE_PAGE_SIZE))
    pages = _page_count(candidate_count, candidate_page_size)
    if candidate_count > candidate_page_size and pages > 1:
        page = _clamp_page(candidate_page, candidate_count, candidate_page_size)
        pager = []
        if page > 0:
            pager.append({"text": "候选上一页", "callback_data": make_callback(f"cand{page}", token)})
        if page < pages - 1:
            pager.append({"text": "候选下一页", "callback_data": make_callback(f"cand{page + 2}", token)})
        if pager:
            rows.append(pager)
    rows.append([{"text": "搜索其他站点", "callback_data": make_callback("ptscope", token)}])
    if search_keyword_suggestion:
        rows.append([{"text": "添加搜索关键词", "callback_data": make_callback("keyword", token)}])
    suppression_days = max(0, int(notification_suppression_days or 0))
    if suppression_days > 0:
        rows.append(
            [{"text": f"{suppression_days}天内不通知", "callback_data": make_callback("suppress", token)}]
        )
    if summary_token:
        rows.append([{"text": "返回汇总", "callback_data": make_callback("summary", token)}])
    rows.append([{"text": "结束", "callback_data": make_callback("close", token)}])
    return rows


def build_keyword_confirm_menu(token: str) -> List[List[Dict[str, str]]]:
    return [
        [{"text": "确认添加", "callback_data": make_callback("keyword-confirm", token)}],
        [
            {"text": "返回", "callback_data": make_callback("open", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ],
    ]


def build_other_sites_menu(
    token: str,
    other_sites: List[Dict[str, str]],
) -> List[List[Dict[str, str]]]:
    """其他站点选择菜单：单选各站点 + 全部其他站点 + 返回。

    other_sites: [{"id": "13", "name": "春天"}, ...]，顺序即索引，回调用 pts<idx> 避免超长。
    """
    rows: List[List[Dict[str, str]]] = []
    if other_sites:
        rows.append([{"text": "全部其他站点", "callback_data": make_callback("ptsall", token)}])
    for idx, site in enumerate(other_sites[:16]):
        name = str(site.get("name") or site.get("id") or "站点")
        rows.append([{"text": name, "callback_data": make_callback(f"pts{idx}", token)}])
    if not other_sites:
        rows.append([{"text": "（无其他站点可搜）", "callback_data": make_callback("open", token)}])
    rows.append(
        [
            {"text": "返回", "callback_data": make_callback("open", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ]
    )
    return rows


def build_resource_menu(
    token: str,
    candidates: List[Dict[str, Any]],
    page: int = 0,
    page_size: int = RESOURCE_PAGE_SIZE,
) -> List[List[Dict[str, str]]]:
    buttons: List[List[Dict[str, str]]] = []
    page = _clamp_page(page, len(candidates or []), page_size)
    start = page * page_size
    end = start + page_size
    for index, item in enumerate((candidates or [])[start:end], start=start + 1):
        site = item.get("site_name") or item.get("site") or "PT"
        seeders = item.get("seeders", 0)
        groups = item.get("release_groups") or []
        platforms = item.get("platforms") or []
        reso = str(item.get("resolution") or "").strip()
        parts = [str(site)]
        if groups:
            parts.append(str(groups[0]))
        if platforms:
            parts.append(str(platforms[0]))
        if reso:
            parts.append(reso)
        parts.append(f"做种{seeders}")
        text = _short_title(f"{index}." + "｜".join(parts), limit=40)
        buttons.append(
            [
                {
                    "text": text,
                    "callback_data": make_callback(f"pick{index}", token),
                }
            ]
        )
    pages = _page_count(len(candidates or []), page_size)
    if len(candidates or []) > page_size and pages > 1:
        pager = []
        if page > 0:
            pager.append({"text": "上一页", "callback_data": make_callback(f"rpage{page}", token)})
        if page < pages - 1:
            pager.append({"text": "下一页", "callback_data": make_callback(f"rpage{page + 2}", token)})
        if pager:
            buttons.append(pager)
    buttons.append(
        [
            {"text": "返回", "callback_data": make_callback("back", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ]
    )
    return buttons


def build_scan_summary_menu(summary_token: str, count: int) -> List[List[Dict[str, str]]]:
    """构造扫描结果汇总菜单：数字进入对应详情，关闭删除汇总消息。

    :param summary_token: 汇总交互 token
    :param count: 汇总中的候选数量
    :return: Telegram inline keyboard 行列表
    """
    buttons: List[List[Dict[str, str]]] = []
    indexes = max(0, int(count or 0))
    row: List[Dict[str, str]] = []
    for index in range(1, indexes + 1):
        row.append(
            {
                "text": str(index),
                "callback_data": make_callback(f"show{index}", summary_token),
            }
        )
        if len(row) >= 5:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([{"text": "关闭", "callback_data": make_callback("close", summary_token)}])
    return buttons


def build_summary_back_menu(token: str) -> List[List[Dict[str, str]]]:
    """构造仅含返回汇总与结束的菜单，用于抑制通知或触发搜索后的确认消息。

    :param token: 详情交互 token（返回汇总时由它解析 summary_token）
    :return: Telegram inline keyboard 行列表
    """
    return [
        [
            {"text": "返回汇总", "callback_data": make_callback("summary", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ]
    ]


def build_pending_menu(items: List[tuple[str, Dict[str, Any]]]) -> List[List[Dict[str, str]]]:
    buttons: List[List[Dict[str, str]]] = []
    for token, item in items[:20]:
        title = _short_title(item.get("title") or "未命名", limit=28)
        season = int(item.get("season") or 0)
        episodes = item.get("episodes") or []
        episode_text = "/".join(
            f"E{int(episode.get('episode') or 0):02d}"
            for episode in episodes[:3]
            if int(episode.get("episode") or 0)
        )
        suffix = f" S{season:02d} {episode_text}" if season or episode_text else ""
        buttons.append([{"text": f"{title}{suffix}", "callback_data": make_callback("open", token)}])
    buttons.append([{"text": "结束", "callback_data": make_callback("close", "spmenu")}])
    return buttons


def build_ci_mode_menu(token: str) -> List[List[Dict[str, str]]]:
    return [
        [
            {"text": "自动处理", "callback_data": make_callback("ci-auto", token)},
            {"text": "手动处理", "callback_data": make_callback("ci-manual", token)},
        ],
        [{"text": "结束", "callback_data": make_callback("close", token)}],
    ]


def build_ci_manual_type_menu(token: str) -> List[List[Dict[str, str]]]:
    return [
        [
            {"text": "TV", "callback_data": make_callback("ci-tv", token)},
            {"text": "Movie", "callback_data": make_callback("ci-movie", token)},
        ],
        [
            {"text": "返回", "callback_data": make_callback("ci-back", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ],
    ]


def build_ci_wait_tmdb_menu(token: str) -> List[List[Dict[str, str]]]:
    return [
        [
            {"text": "返回", "callback_data": make_callback("ci-manual", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ]
    ]


def build_ci_done_menu(token: str) -> List[List[Dict[str, str]]]:
    return [
        [{"text": "再次识别", "callback_data": make_callback("ci-retry", token)}],
        [
            {"text": "返回", "callback_data": make_callback("ci-back", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ],
    ]


def build_identifier_candidate_menu(token: str, candidates: List[Dict[str, Any]]) -> List[List[Dict[str, str]]]:
    buttons: List[List[Dict[str, str]]] = []
    for index, item in enumerate(candidates[:8], start=1):
        site = item.get("site_name") or item.get("site") or "PT"
        seeders = item.get("seeders", 0)
        buttons.append(
            [
                {
                    "text": f"{index}. {site} 做种 {seeders}",
                    "callback_data": make_callback(f"ident{index}", token),
                }
            ]
        )
    buttons.append(
        [
            {"text": "返回", "callback_data": make_callback("back", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ]
    )
    return buttons


def build_rule_menu(
    token: str,
    suggestions: List[Dict[str, str]],
    custom_identifier_count: int = 0,
    custom_release_group_count: int = 0,
    custom_platform_count: int = 0,
) -> List[List[Dict[str, str]]]:
    """构造订阅规则调整菜单，并提供全局自定义识别词管理入口。

    :param token: 当前诊断交互 token
    :param suggestions: 从候选资源生成的订阅规则建议
    :param custom_identifier_count: 当前全局自定义识别词数量
    :return: Telegram inline keyboard 行列表
    """
    buttons = [
        [
            {
                "text": item.get("text") or item.get("value") or item.get("kind") or "规则",
                "callback_data": make_callback(f"rule{index}", token),
            }
        ]
        for index, item in enumerate(suggestions[:8], start=1)
    ]
    buttons.append(
        [
            {
                "text": (
                    f"自定义官组/平台（官组 {max(0, int(custom_release_group_count or 0))} / "
                    f"平台 {max(0, int(custom_platform_count or 0))}）"
                ),
                "callback_data": make_callback("rule-dict", token),
            }
        ]
    )
    buttons.append(
        [
            {
                "text": f"自定义识别词（{max(0, int(custom_identifier_count or 0))}条）",
                "callback_data": make_callback("rule-custom", token),
            }
        ]
    )
    buttons.append(
        [
            {"text": "返回", "callback_data": make_callback("back", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ]
    )
    return buttons


def build_rule_dictionary_menu(
    token: str,
    release_group_count: int = 0,
    platform_count: int = 0,
) -> List[List[Dict[str, str]]]:
    """构造自定义官组/平台词表管理菜单。

    :param token: 当前诊断交互 token
    :param release_group_count: 当前自定义官组数量
    :param platform_count: 当前自定义平台数量
    :return: Telegram inline keyboard 行列表
    """
    return [
        [{"text": "新增官组", "callback_data": make_callback("rule-dict-add-group", token)}],
        [{"text": "删除官组", "callback_data": make_callback("rule-dict-delete-group", token)}],
        [{"text": "新增平台", "callback_data": make_callback("rule-dict-add-platform", token)}],
        [{"text": "删除平台", "callback_data": make_callback("rule-dict-delete-platform", token)}],
        [
            {
                "text": f"刷新（官组 {max(0, int(release_group_count or 0))} / 平台 {max(0, int(platform_count or 0))}）",
                "callback_data": make_callback("rule-dict", token),
            }
        ],
        [
            {"text": "返回调整规则", "callback_data": make_callback("rule", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ],
    ]


def build_rule_custom_menu(token: str, custom_identifier_count: int = 0) -> List[List[Dict[str, str]]]:
    """构造自定义识别词增删菜单。

    增删内容通过 `/sprule <token> add|del <规则>` 传入，避免把正则文本塞进
    Telegram callback_data；操作完成后会重新显示当前数量。

    :param token: 当前诊断交互 token
    :param custom_identifier_count: 当前全局自定义识别词数量
    :return: Telegram inline keyboard 行列表
    """
    count = max(0, int(custom_identifier_count or 0))
    return [
        [{"text": "增加自定义", "callback_data": make_callback("rule-custom-add", token)}],
        [{"text": "删除自定义", "callback_data": make_callback("rule-custom-delete", token)}],
        [{"text": f"刷新（当前 {count} 条）", "callback_data": make_callback("rule-custom", token)}],
        [
            {"text": "返回调整规则", "callback_data": make_callback("rule", token)},
            {"text": "结束", "callback_data": make_callback("close", token)},
        ],
    ]


def build_rule_confirm_menu(confirm_token: str, back_token: str) -> List[List[Dict[str, str]]]:
    return [
        [{"text": "确认添加", "callback_data": make_callback("rule-confirm", confirm_token)}],
        [
            {"text": "返回", "callback_data": make_callback("rule", back_token)},
            {"text": "结束", "callback_data": make_callback("close", back_token)},
        ],
    ]


def build_rule_done_menu(back_token: str) -> List[List[Dict[str, str]]]:
    return [
        [
            {"text": "返回", "callback_data": make_callback("rule", back_token)},
            {"text": "结束", "callback_data": make_callback("close", back_token)},
        ]
    ]


def build_identifier_done_menu(back_token: str) -> List[List[Dict[str, str]]]:
    return [
        [{"text": "再次识别", "callback_data": make_callback("ident-retry", back_token)}],
        [
            {"text": "返回", "callback_data": make_callback("back", back_token)},
            {"text": "结束", "callback_data": make_callback("close", back_token)},
        ],
    ]


def render_rule_preview_text(preview: Dict[str, Any], selected_text: str = "") -> str:
    lines = []
    if selected_text:
        lines.append(f"已选择：{selected_text}")
    if preview.get("field") == "sites":
        old_sites = ", ".join(preview.get("old_site_names") or [str(item) for item in preview.get("old_sites") or []])
        new_sites = ", ".join(preview.get("new_site_names") or [str(item) for item in preview.get("new_sites") or []])
        lines.extend(
            [
                "是否添加到订阅站点？",
                f"添加前：{old_sites or 'MP 默认搜索站点'}",
                f"添加后：{new_sites or '-'}",
            ]
        )
    else:
        lines.extend(
            [
                "是否添加到订阅包含规则？",
                f"添加前：{preview.get('old_include') or '-'}",
                f"添加后：{preview.get('new_include') or '-'}",
            ]
        )
    return "\n".join(lines)


def render_identifier_fix_result_text(result: Dict[str, Any]) -> str:
    if not result.get("success"):
        return "\n".join(
            [
                "自动修正识别失败",
                f"失败原因：{result.get('message') or result.get('reason') or '未知'}",
            ]
        )

    data = result.get("data") or {}
    added = data.get("added") or []
    lines = [
        result.get("message") or "已识别并写入自定义识别词",
        "已写入识别词：",
    ]
    lines.extend(str(item) for item in added[:10])
    if not added:
        lines.append("没有新增，可能已有相同识别词。")
    return "\n".join(lines)


def _join_values(values: Any) -> str:
    if not values:
        return ""
    if isinstance(values, (list, tuple, set)):
        return " / ".join(str(item) for item in values if str(item).strip())
    return str(values).strip()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _candidate_recognition_text(candidate: Dict[str, Any]) -> str:
    season = _safe_int(candidate.get("season"), 0)
    episodes = []
    for value in candidate.get("episodes") or []:
        number = _safe_int(value, 0)
        if number > 0 and number not in episodes:
            episodes.append(number)
    episode = _safe_int(candidate.get("episode"), 0)
    if episode > 0 and episode not in episodes:
        episodes.append(episode)
    episodes.sort()
    if not episodes:
        return f"S{season:02d}（整季）" if season else ""
    episode_text = "/".join(f"E{number:02d}" for number in episodes[:8])
    return f"S{season:02d}{episode_text}" if season else episode_text

def _short_title(title: str, limit: int = 96) -> str:
    title = str(title or "").strip()
    if len(title) <= limit:
        return title
    return f"{title[:limit - 1]}…"


def _candidate_detail_lines(
    candidates: List[Dict[str, Any]],
    limit: int = CANDIDATE_PAGE_SIZE,
    page: int = 0,
) -> List[str]:
    lines = []
    total = len(candidates or [])
    page = _clamp_page(page, total, limit)
    pages = _page_count(total, limit)
    start = page * limit
    end = start + limit
    if total > limit:
        lines.append(f"候选资源第 {page + 1}/{pages} 页")
    for index, candidate in enumerate((candidates or [])[start:end], start=start + 1):
        site = candidate.get("site_name") or candidate.get("site") or "未知站点"
        title = _short_title(candidate.get("title") or "-")
        platforms = _join_values(candidate.get("platforms")) or "-"
        groups = _join_values(candidate.get("release_groups")) or "-"
        specs = [candidate.get("quality"), candidate.get("resolution"), candidate.get("video_codec")]
        spec_text = " / ".join(str(item) for item in specs if str(item or "").strip()) or "-"
        seeders = candidate.get("seeders")
        volume = candidate.get("volume_factor") or ("Free" if candidate.get("free") else "")
        meta = f"平台：{platforms}；官组：{groups}；规格：{spec_text}"
        extras = []
        if seeders not in (None, ""):
            extras.append(f"做种：{seeders}")
        if volume:
            extras.append(f"优惠：{volume}")
        lines.append(f"{index}. [{site}] {title}")
        recognition = _candidate_recognition_text(candidate)
        if recognition:
            if candidate.get("recognized"):
                lines.append(f"识别结果：{recognition}")
            else:
                lines.append(f"识别结果：{recognition}（未确认目标）")
        lines.append(meta + (f"；{'；'.join(extras)}" if extras else ""))
    if total > end:
        lines.append(f"... 还有 {total - end} 个候选，可点下一页查看")
    return lines


def render_notification_text(
    item: Dict[str, Any],
    candidate_page: int = 0,
    candidate_page_size: int = CANDIDATE_PAGE_SIZE,
) -> str:
    episodes = item.get("episodes") or []
    episode_text = ", ".join(f"E{episode.get('episode')}" for episode in episodes[:10])
    site_display = item.get("site_names") or item.get("sites") or []
    sites = ", ".join(str(s) for s in site_display) or "MP 默认搜索站点"
    candidates = item.get("candidates") or []
    lines = [
        f"剧名：{item.get('title')}",
        f"季号：S{item.get('season')}；缺失：{episode_text or '未知'}",
        f"诊断：{item.get('message') or item.get('reason')}",
        f"候选资源：{len(candidates)} 个",
    ]
    if item.get("search_keyword_suggestion"):
        lines.append(f"建议搜索关键词：{item.get('search_keyword_suggestion')}")
    progress = item.get("subscription_site_progress") or []
    if progress:
        lines.append("订阅站点：")
        for row in progress[:5]:
            site_name = row.get("site_name") or row.get("site") or "订阅站点"
            latest = int(row.get("latest_episode") or 0)
            target = int(row.get("target_episode") or 0)
            if latest and target:
                lines.append(f"- {site_name}：最新疑似 E{latest:02d}，未发现 E{target:02d}")
            elif latest:
                lines.append(f"- {site_name}：最新疑似 E{latest:02d}")
    if candidates and progress:
        lines.append("其他站点候选：")
    if candidates:
        lines.extend(_candidate_detail_lines(candidates, limit=candidate_page_size, page=candidate_page))
    lines.append(f"搜索站点：{sites}")
    return "\n".join(lines)


def _clean_summary_message(msg: Any) -> str:
    """清理扫描汇总中的冗余说明，剔除'其他 PT'及其后的废话，收束为关键原因或'待复核'。"""
    import re
    text = str(msg or "").strip()
    if not text:
        return "待复核"
    cleaned = re.split(r'[\s/；;,，]*其他\s*PT', text, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    if "本轮订阅范围" in cleaned or not cleaned:
        return "待复核"
    reason_map = {
        "search_unconfirmed": "待复核",
        "rule_blocked": "规则拦截",
        "recognition_issue": "识别异常",
        "downloadable": "可下载",
        "no_candidate": "无候选",
    }
    if cleaned in reason_map:
        return reason_map[cleaned]
    cleaned = cleaned.rstrip('；;，,/。 ')
    return cleaned or "待复核"


def scan_summary_item_view(item: Dict[str, Any]) -> Dict[str, str]:
    """提取扫描汇总单条目的展示字段，供纯文本与富文本共用。

    :param item: 单条扫描诊断项
    :return: 标题、季号文本、缺失集数、候选覆盖与说明
    """
    title = _short_title(str(item.get("title") or "未命名"), limit=48)
    season = int(item.get("season") or 0)
    episodes = item.get("episodes") or []
    episode_text = "/".join(
        f"E{int(episode.get('episode') or 0):02d}"
        for episode in episodes[:5]
        if int(episode.get("episode") or 0)
    )
    season_text = f" S{season:02d}" if season else ""
    if len(episodes) > 5:
        episode_text += f" 等，共 {len(episodes)} 集"
    covered = set()
    targets = {int(ep.get("episode") or 0) for ep in episodes}
    for candidate in item.get("candidates") or []:
        if int(candidate.get("season") or season) != season:
            continue
        values = candidate.get("episodes") or [candidate.get("episode") or 0]
        covered.update(int(ep) for ep in values if int(ep or 0) in targets)
    coverage = "/".join(f"E{ep:02d}" for ep in sorted(covered)[:10]) or "未确认"
    if len(covered) > 10:
        coverage += f" 等，共 {len(covered)} 集"
    raw_msg = item.get("message") or item.get("reason") or "待复核"
    return {
        "title": title,
        "season_text": season_text,
        "episodes": episode_text or "未知",
        "coverage": coverage,
        "reason": _clean_summary_message(raw_msg),
    }


def render_scan_summary_text(items: List[Dict[str, Any]], scan_stats: Optional[Dict[str, Any]] = None) -> str:
    """渲染扫描完成后的可处理项目汇总文本。

    :param items: 扫描诊断项列表
    :return: 汇总消息文本
    """
    stats = scan_stats or {}
    total_scanned = stats.get("total")
    paused_scanned = stats.get("paused")
    item_count = len(items or [])

    if total_scanned is not None and paused_scanned is not None:
        header = f"本次共扫描 {total_scanned} 条订阅（暂停 {paused_scanned} 条），共有 {item_count} 部需确认："
    else:
        header = f"本次扫描共有 {item_count} 部需确认："

    rows = [header]
    for index, item in enumerate(items or [], start=1):
        view = scan_summary_item_view(item)
        rows.append(f"\n{index}. {view['title']}{view['season_text']}")
        rows.append(f"• 缺失集数: {view['episodes']}")
        rows.append(f"• 候选覆盖: {view['coverage']}")
        rows.append(f"• 说明: {view['reason']}")

    rows.append("\n请选择编号查看详情，或点击“关闭”删除本次扫描提示。")
    return "\n".join(rows)

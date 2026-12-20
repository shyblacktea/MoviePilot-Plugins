"""已播进度换算的纯函数（番剧被 TMDB 合并成一季时的分季修正）。

单独成模块是为了可离线单测：插件里的网络/宿主依赖不参与这里的计算。
"""
from __future__ import annotations

from typing import Dict, Iterable, Optional, Tuple


def aired_max_and_count(episodes: Iterable[dict], today: str) -> Tuple[int, int]:
    """返回一季里 (已播出最大集号, 已播出集数)。

    ``today`` 用 ISO 日期字符串比较，播出日为空或晚于今天的集不算已播。
    """
    numbers = []
    for episode in episodes or []:
        if not isinstance(episode, dict):
            continue
        air_date = str(episode.get("air_date") or "").strip()
        try:
            number = int(episode.get("episode_number") or 0)
        except (TypeError, ValueError):
            continue
        if number > 0 and air_date and air_date <= today:
            numbers.append(number)
    return (max(numbers) if numbers else 0), len(numbers)


def preceding_episode_count(counts: Dict[int, int], season: int) -> int:
    """同一部剧里，目标分季之前各分季的集数之和。"""
    return sum(count for number, count in counts.items() if number < season and count > 0)


def ceiling_from_merged_season(aired_count: int, preceding: int) -> Optional[int]:
    """合并季已播集数减去前置集数，得到目标分季的已播集号。

    ``preceding`` 为 0 说明没有分季依据，返回 None 让调用方回落到旧逻辑。
    """
    if preceding <= 0:
        return None
    if aired_count <= preceding:
        return 0
    return aired_count - preceding


def map_merged_episode(
    candidate_season: int,
    episode: int,
    *,
    target_season: int,
    preceding: int,
    target_total: int,
    merged_season: int,
) -> Tuple[int, int]:
    """把「合并季」的绝对集号映射成分季集号，不适用时原样返回。

    药屋少女这类番剧在 TMDB 上是一整季（S01 共 60 集），分季靠 CureTMDb 修正：
    种子里写的 S01E53 实际是 S03E05（前置 48 集）。候选识别只按正则读 S01E53 时，
    会被判成「不是本季」而整条丢掉，这里按同一分季口径换算回来。
    """
    if not episode or target_total <= 0 or preceding <= 0 or merged_season <= 0:
        return candidate_season, episode
    # 案一：识别结果还停在合并季（S01E53）。
    if candidate_season == merged_season:
        relative = episode - preceding
        if 1 <= relative <= target_total:
            return target_season, relative
        return candidate_season, episode
    # 案二：季号已被分季修正成目标季，但集号仍是合并季的绝对集号（S03E53）。
    if candidate_season == target_season and episode > target_total:
        relative = episode - preceding
        if 1 <= relative <= target_total:
            return target_season, relative
    return candidate_season, episode

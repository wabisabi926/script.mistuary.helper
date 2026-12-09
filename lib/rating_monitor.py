# -*- coding: utf-8 -*-
"""首页焦点补分：跟随当前列表项，把豆瓣分写进 home property。

为什么需要这一层：详情页靠 <onload> 调 `action=rating`，但 Kodi 列表项的
focusedlayout 里 `<onfocus>` 不随焦点变化触发（皮肤 docs/handover-douban-rating-list.md
已实测）。首页/媒体库选中新片时无人补分，只能由常驻 service 轮询焦点。

只做三件事：读焦点判定 → 防抖 → 调 `douban.run_action()`。取分、Emby 优先、
三态缓存、失败冷却全在 douban.py，这里不重复实现，也不 import xbmc 到模块顶层
（纯判定函数可脱离 Kodi 单测，同 fanart_glow）。

写出的 property（除 douban.py 的四个外）：
    Mistuary.Rating.DBID     当前补分条目的 DBID —— 皮肤靠它校验，防串分

线程模式与 fanart_glow 完全一致：后台 daemon 线程 + threading.Event 停止。
"""

from __future__ import annotations

import time

from lib import log

POLL_SECONDS = 0.5
# 滚动时焦点项会连续变化，停稳一段时间再补分，避免一路触发网络请求
DEBOUNCE_SECONDS = 0.4
IDLE_SECONDS = 2.0

PROP_DBID = "Mistuary.Rating.DBID"

# 只在这两类窗口读焦点：Home 覆盖首页/媒体库/搜索（View 是 Home 里的 view），
# movieinformation 是电影/剧集/单集详情页（Kodi 22 统一这个名字）。
_RELEVANT = "Window.IsVisible(Home) | Window.IsVisible(movieinformation)"


def is_eligible(item_id: str, dbtype: str, title: str) -> bool:
    """焦点项是否值得补分。纯函数，便于单测。

    - 必须有数字 DBID：Emby 动态条目没有库 id，那种走详情页 onload 传 imdb 的路径。
    - 只认 movie/tvshow：season/episode/tag/set/genre 跳过。
      episode 的豆瓣分等于所属剧集总分，详情页 onload 本来也不给它补。
    - 必须有标题：缺 IMDbNumber 时 douban.py 要回退标题+年份搜索。
    """
    if not item_id or not item_id.isdigit() or int(item_id) <= 0:
        return False
    if dbtype not in ("movie", "tvshow"):
        return False
    return bool(title)


def should_fetch(candidate, pending, published, now):
    """防抖判定，语义与 fanart_glow.should_render 对齐。

    candidate / pending / published 都是 `(item_id, dbtype, title, year)` 元组或 None。
    返回 `(是否补分, 新的 pending)`：

    - 焦点项 == 已补分的：跳过（同一部片不重复请求，命中缓存也无意义）
    - 首次看到新项：只记录 pending 时间戳，等它停稳
    - 新项持续到超过 DEBOUNCE_SECONDS：返回 True 并清空 pending
    - 滚动途中换了项：重置 pending 计时
    """
    if candidate is None:
        return False, None
    if candidate == published:
        return False, None
    if pending is None or candidate != pending[0]:
        return False, (candidate, now)
    if now - pending[1] < DEBOUNCE_SECONDS:
        return False, pending
    return True, None


class RatingMonitor(object):
    """焦点补分线程。tick 可被单测注入时间，run 是 service 入口。"""

    def __init__(self):
        self._pending = None
        self._published = None

    def _relevant_window(self):
        import xbmc

        return bool(xbmc.getCondVisibility(_RELEVANT))

    def _read_focus(self):
        """读当前焦点项，返回四元组或 None。只取补分必需的字段。"""
        import xbmc

        item_id = (xbmc.getInfoLabel("ListItem.DBID") or "").strip()
        dbtype = (xbmc.getInfoLabel("ListItem.DBType") or "").strip()
        title = (xbmc.getInfoLabel("ListItem.Title") or "").strip()
        year = (xbmc.getInfoLabel("ListItem.Year") or "").strip()

        if not is_eligible(item_id, dbtype, title):
            return None
        return (item_id, dbtype, title, year)

    def _fetch(self, item_id, dbtype, title, year):
        from lib import douban, kodi, router

        req = router.Request(
            action="rating", type=dbtype, dbid=item_id,
            title=title, year=year,
        )
        douban.run_action(req)
        # 必须在 run_action 之后写：先有分数再放行显示条件，皮肤不会读到半套状态
        kodi.set_home_property(PROP_DBID, item_id)

    def tick(self, now=None):
        """跑一次判定。返回本次使用的轮询间隔。"""
        now = time.time() if now is None else now

        if not self._relevant_window():
            self._pending = None
            return IDLE_SECONDS

        candidate = self._read_focus()
        fetch, self._pending = should_fetch(candidate, self._pending, self._published, now)
        if not fetch:
            return POLL_SECONDS

        item_id, dbtype, title, year = candidate
        try:
            self._fetch(item_id, dbtype, title, year)
            self._published = candidate
        except Exception as exc:  # noqa: BLE001 - 后台线程不能影响服务
            log.error("rating monitor fetch failed: %s" % exc)
            # 失败不记 published，下一轮停稳后会重试（douban 有短失败缓存）
            self._published = None
        return POLL_SECONDS

    def run(self, stop):
        """服务线程入口；stop 是 threading.Event。"""
        while not stop.is_set():
            try:
                delay = self.tick()
            except Exception as exc:  # noqa: BLE001 - 后台线程不能影响服务
                log.error("rating monitor tick failed: %s" % exc)
                delay = POLL_SECONDS
            stop.wait(delay)
        try:
            from lib import kodi

            kodi.clear_home_property(PROP_DBID)
        except Exception:  # noqa: BLE001
            pass

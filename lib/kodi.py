# -*- coding: utf-8 -*-
"""Kodi 侧适配：ListItem 构造、提示项、窗口属性桥。

单独一层的原因：`xbmcgui.ListItem` 的字段名在 Kodi 19/20/21 之间改过
（`setInfo` 逐步让位给 `setInfoTag`），集中在这里改一处就够。
"""

from __future__ import annotations

MEDIATYPE = {
    "Movie": "movie",
    "Series": "tvshow",
    "Episode": "episode",
}


def apply_video_info(list_item, item: dict, douban_rating=None) -> None:
    """把规范化后的条目写进 ListItem。

    用 `setInfo("video", {...})` 而不是新的 `setInfoTag`：
    前者在 19/20/21 都工作，后者只有 20+ 才有。

    douban_rating 非空时额外挂成 `douban` 类型评分（`Rating(douban)`）：
    默认 rating 仍是 Emby 的 CommunityRating（主评分），皮肤把豆瓣当第二枚
    胶囊显示，两个分数互不覆盖。
    """
    info = {
        "title": item.get("name") or "",
        "mediatype": MEDIATYPE.get(item.get("type") or "", "video"),
    }
    if item.get("year"):
        info["year"] = int(item["year"])
    if item.get("overview"):
        info["plot"] = item["overview"]
    if item.get("rating"):
        try:
            info["rating"] = float(item["rating"])
        except (TypeError, ValueError):
            pass
    if item.get("runtime_min"):
        info["duration"] = int(item["runtime_min"]) * 60
    # IMDb / TMDb 的唯一 ID：Kodi 用它做「已看」「演员」等后续查询
    if item.get("imdb"):
        info["imdbnumber"] = item["imdb"]

    list_item.setInfo("video", info)

    if douban_rating:
        try:
            score = float(douban_rating)
        except (TypeError, ValueError):
            score = 0.0
        if score > 0:
            # 任意字符串都可作评分类型名，皮肤读 ListItem.Rating(douban)。
            # 优先走 InfoTagVideo.setRating（Kodi 21/22 原生，不刷弃用警告），
            # 老版本没有该方法时退回 ListItem.setRating(type, rating)。
            tag = None
            try:
                tag = list_item.getVideoInfoTag()
            except Exception:  # noqa: BLE001 - 兼容没有该方法的旧 ListItem
                tag = None
            if tag is not None and hasattr(tag, "setRating"):
                tag.setRating(score, 0, "douban")
            else:
                list_item.setRating("douban", score)

    # streamdetails 只能走 addStreamInfo —— setInfo 写不进去。
    # 皮肤的技术标识（4K / DV / HEVC / 声道）读的是 ListItem.VideoResolution
    # 这一组值，没有 streamdetails 就整排塌陷成空。
    video = item.get("video") or {}
    if video.get("width") or video.get("height"):
        details = {
            "codec": video.get("codec") or "",
            "width": video.get("width") or 0,
            "height": video.get("height") or 0,
        }
        if video.get("hdrtype"):
            details["hdrtype"] = video["hdrtype"]
        list_item.addStreamInfo("video", details)
    audio = item.get("audio") or {}
    if audio.get("codec") or audio.get("channels"):
        list_item.addStreamInfo("audio", {
            "codec": audio.get("codec") or "",
            "channels": audio.get("channels") or 0,
            "language": audio.get("language") or "",
        })

    # 已看 / 播放进度：Kodi 的 listitem 用 overlay 和 percent 属性
    if item.get("played"):
        list_item.setProperty("Overlay", "OverlayWatched.png")
    position = item.get("position_ticks") or 0
    runtime_ticks = (item.get("runtime_min") or 0) * 60 * 10000000
    if position and runtime_ticks:
        percent = min(100, int(position * 100 / runtime_ticks))
        if percent > 0:
            list_item.setProperty("percentplayed", str(percent))


def add_notice(handle: int, base_url: str, message: str, playable: bool = False) -> None:
    """在结果列表里放一条说明，而不是弹错误框。

    这是「失败静默降级」的具体做法：用户看到的是列表里的一句话，
    不会被对话框打断；皮肤容器也能正常结束，不会一直转圈。
    """
    import xbmcgui
    import xbmcplugin

    list_item = xbmcgui.ListItem(label=message, offscreen=True)
    list_item.setInfo("video", {"title": message, "plot": message, "mediatype": "video"})
    if not playable:
        # 不可播放：isFolder=False 且不设 path 时 Kodi 会当成死条目，
        # 用 IsPlayable=false 明确告诉它不要尝试播放
        list_item.setProperty("IsPlayable", "false")
    xbmcplugin.addDirectoryItem(handle, base_url, list_item, isFolder=False)


def end_directory(handle: int, succeeded: bool = True) -> None:
    """目录调用收尾。

    `RunScript` 的 handle 是 -1，不能调 endOfDirectory；只有通过
    `plugin://...?action=...` 进来的目录调用才需要。不补这一下，Kodi 会报
    `CGUIMediaWindow::GetDirectory(...) failed`。
    """
    if handle < 0:
        return

    import xbmcplugin

    xbmcplugin.endOfDirectory(handle, succeeded=succeeded, cacheToDisc=False)


def set_home_property(key: str, value: str) -> None:
    """写 Window(home) 属性 —— 皮肤读这个（HANDOVER §5.7）。"""
    import xbmcgui

    xbmcgui.Window(10000).setProperty(key, value or "")


def clear_home_property(key: str) -> None:
    import xbmcgui

    xbmcgui.Window(10000).clearProperty(key)


def video_uniqueid(dbid: int, kind: str = "imdb") -> str:
    """从 Kodi 媒体库取一个条目的 uniqueid。查不到返回空串，不抛异常。

    只用于 `dbid > 0` 的老调用方；Emby 动态条目通常没有 DBID，皮肤应直接传 imdb。
    """
    try:
        import json
        import xbmc

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "VideoLibrary.GetItemDetails",
            "params": {"itemid": int(dbid), "properties": ["uniqueid"]},
        }
        raw = xbmc.executeJSONRPC(json.dumps(payload))
        data = json.loads(raw)
        details = ((data.get("result") or {}).get("itemdetails") or {})
        return ((details.get("uniqueid") or {}).get(kind) or "").strip()
    except Exception:  # noqa: BLE001 - Kodi 不可用/条目不存在都按空处理
        return ""


def get_home_property(key: str) -> str:
    """读 Window(home) 属性。没有 Kodi 时返回空串。"""
    try:
        import xbmcgui

        return xbmcgui.Window(10000).getProperty(key) or ""
    except Exception:  # noqa: BLE001
        return ""


VIDEO_LIBRARY = {
    "movies": ("VideoLibrary.GetMovies", "movies", "movieid"),
    "tvshows": ("VideoLibrary.GetTVShows", "tvshows", "tvshowid"),
    "episodes": ("VideoLibrary.GetEpisodes", "episodes", "episodeid"),
}

# 皮肤传的是 ListItem.DBType（movie/tvshow/episode），这里换成查库用的复数键
LIBRARY_KIND = {"movie": "movies", "tvshow": "tvshows", "episode": "episodes"}


def video_items(kind: str) -> list:
    """枚举 Kodi 库里某类条目：`[{"id": int, "imdb": str, "title": str}]`。

    分批取（每批 1000），只为拿到「Kodi 内部 id ↔ IMDb」的对应关系。
    失败返回空列表，不抛异常。
    """
    spec = VIDEO_LIBRARY.get(kind)
    if not spec:
        return []

    method, key, id_field = spec
    items = []
    start = 0
    try:
        import json
        import xbmc

        while True:
            payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": {
                    "properties": ["uniqueid", "title"],
                    "limits": {"start": start, "end": start + 1000},
                },
            }
            raw = xbmc.executeJSONRPC(json.dumps(payload))
            rows = (((json.loads(raw).get("result") or {}).get(key)) or [])
            if not rows:
                break
            for row in rows:
                items.append({
                    "id": row.get(id_field) or 0,
                    "imdb": ((row.get("uniqueid") or {}).get("imdb") or "").strip(),
                    "title": row.get("title") or "",
                })
            if len(rows) < 1000:
                break
            start += 1000
    except Exception:  # noqa: BLE001 - Kodi 不可用/库为空都按空处理
        return items
    return items


def library_id_by_provider(kind: str, title: str, tmdb="", tvdb="") -> int:
    """按标题在 Kodi 库里定位条目，再用 tmdb/tvdb 校验，返回 Kodi 内部 id。

    只服务「搜索结果点进去」这一条路径：标题过滤通常只命中几条，
    比 `video_items()` 的全库枚举便宜得多。查不到返回 0，不抛异常。
    """
    spec = VIDEO_LIBRARY.get(kind)
    if not spec or not title:
        return 0

    method, key, id_field = spec
    try:
        import json
        import xbmc

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {
                "filter": {"field": "title", "operator": "is", "value": title},
                "properties": ["uniqueid", "title"],
                "limits": {"start": 0, "end": 50},
            },
        }
        raw = xbmc.executeJSONRPC(json.dumps(payload))
        rows = (((json.loads(raw).get("result") or {}).get(key)) or [])
    except Exception:  # noqa: BLE001 - Kodi 不可用/库为空都按未命中处理
        return 0

    tmdb = str(tmdb or "").strip()
    tvdb = str(tvdb or "").strip()

    for row in rows:
        uniqueid = row.get("uniqueid") or {}
        if tmdb and str(uniqueid.get("tmdb") or "").strip() == tmdb:
            return row.get(id_field) or 0
        if tvdb and str(uniqueid.get("tvdb") or "").strip() == tvdb:
            return row.get(id_field) or 0

    # 两边都没有 ProviderId 时无从校验，只有唯一命中才认
    if not tmdb and not tvdb and len(rows) == 1:
        return rows[0].get(id_field) or 0

    return 0


def library_uniqueids(kind: str, title: str, year: str = "") -> dict:
    """按标题查 Kodi 库，返回这条的 uniqueid（imdb / tmdb / douban…）。

    用途：皮肤详情页只传标题时，把豆瓣 subject id 和 IMDb id 补回来。
    豆瓣按 subject id 直查比按标题搜稳（译名不一致也能命中），有 IMDb 时
    还能喂给 Emby 的批量评分接口。

    同一部片可能被刮削成多行（重复入库），所以看所有行：
    ID 完全一致直接认；不一致才用年份收敛，筛完仍不唯一就返回 {}，
    宁可回退标题搜索，也不猜错条目。查不到返回 {}，不抛异常。
    """
    spec = VIDEO_LIBRARY.get(kind)
    if not spec or not title:
        return {}

    method, key, _ = spec
    try:
        import json
        import xbmc

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {
                "filter": {"field": "title", "operator": "is", "value": title},
                "properties": ["uniqueid", "title", "year"],
                "limits": {"start": 0, "end": 50},
            },
        }
        raw = xbmc.executeJSONRPC(json.dumps(payload))
        rows = (((json.loads(raw).get("result") or {}).get(key)) or [])
    except Exception:  # noqa: BLE001 - Kodi 不可用/库为空都按未命中处理
        return {}

    if not rows:
        return {}

    def _ids(row: dict) -> dict:
        uniqueid = row.get("uniqueid") or {}
        return {k: str(v).strip() for k, v in uniqueid.items() if str(v).strip()}

    first = _ids(rows[0])
    if all(_ids(row) == first for row in rows[1:]):
        return first

    year = str(year or "").strip()
    if year:
        matched = [_ids(row) for row in rows if str(row.get("year") or "") == year]
        if len(matched) == 1:
            return matched[0]
    return {}


def database_path(prefix: str = "MyVideos") -> str:
    """返回版本号最大的 `<prefix><N>.db` 路径；找不到返回空串。"""
    try:
        import os
        import re
        import xbmcvfs

        folder = xbmcvfs.translatePath("special://database/")
        best, best_no = "", -1
        for name in os.listdir(folder):
            match = re.match(r"^%s(\d+)\.db$" % prefix, name, re.IGNORECASE)
            if match and int(match.group(1)) > best_no:
                best_no = int(match.group(1))
                best = os.path.join(folder, name)
        return best
    except Exception:  # noqa: BLE001
        return ""


EMBY_TABLE = {
    "movie": "Movie",
    "movies": "Movie",
    "tvshow": "Series",
    "tvshows": "Series",
    "shows": "Series",
    "series": "Series",
    "episode": "Episode",
    "episodes": "Episode",
    "season": "Season",
}


def emby_database_path(server_id: str = "", folder: str = "") -> str:
    """E4K 的映射库 `emby_<server_id>.db`；找不到就退回最新的 `emby_*.db`。

    `folder` 只给单测用；生产环境走 `special://database/`。
    """
    try:
        import os

        if not folder:
            import xbmcvfs

            folder = xbmcvfs.translatePath("special://database/")
        sid = (server_id or "").strip()
        if sid:
            exact = os.path.join(folder, "emby_%s.db" % sid)
            if os.path.isfile(exact):
                return exact

        best, best_mtime = "", -1.0
        for name in os.listdir(folder):
            if not (name.startswith("emby_") and name.endswith(".db")):
                continue
            path = os.path.join(folder, name)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if mtime > best_mtime:
                best, best_mtime = path, mtime
        return best
    except Exception:  # noqa: BLE001 - 没有 Kodi / 目录不存在都按空处理
        return ""


def emby_item_id(dbid, kind: str = "movie", server_id: str = "",
                 db_path: str = "") -> str:
    """Kodi DBID → E4K 的 Emby item id。查不到返回空串。

    E4K 把映射写在自己的 `emby_<server>.db`：Movie / Series / Episode / Season
    表里各有一列 `KodiId` 和 `EmbyId`。比按标题去 Emby 搜索稳，也不会因为
    同名/译名不同而认错。
    """
    try:
        dbid = int(dbid)
    except (TypeError, ValueError):
        return ""
    if dbid <= 0:
        return ""

    table = EMBY_TABLE.get((kind or "").strip().lower())
    if not table:
        return ""

    path = db_path or emby_database_path(server_id)
    if not path:
        return ""

    try:
        import sqlite3

        uri = "file:%s?mode=ro" % path.replace("\\", "/")
        con = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            row = con.execute(
                "SELECT EmbyId FROM %s WHERE KodiId=? LIMIT 1" % table, (dbid,)
            ).fetchone()
        finally:
            con.close()
        return str(row[0]).strip() if row and row[0] is not None else ""
    except Exception:  # noqa: BLE001 - 库被锁 / 表不存在 / 旧版 E4K 都按空处理
        return ""


def first_episode_dbid(tvshowid) -> str:
    """取剧集的第一集 DBID（Kodi 默认剧集顺序，即详情页代表集）。失败返回空串。"""
    try:
        tvshowid = int(tvshowid)
    except (TypeError, ValueError):
        return ""
    if tvshowid <= 0:
        return ""
    try:
        import json
        import xbmc

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "VideoLibrary.GetEpisodes",
            "params": {"tvshowid": tvshowid, "properties": ["title"],
                       "limits": {"start": 0, "end": 1}},
        }
        raw = xbmc.executeJSONRPC(json.dumps(payload))
        eps = ((json.loads(raw).get("result") or {}).get("episodes") or [])
        if eps:
            return str(eps[0].get("episodeid") or "")
    except Exception:  # noqa: BLE001 - Kodi 不可用/剧集不存在都按空处理
        return ""
    return ""


def video_meta(dbid) -> dict:
    """取 Kodi 条目的标题/年份/uniqueid；失败返回 {}。

    只在 E4K 映射查不到时用于回退 Emby 标题搜索。
    """
    try:
        dbid = int(dbid)
    except (TypeError, ValueError):
        return {}
    if dbid <= 0:
        return {}
    try:
        import json
        import xbmc

        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "VideoLibrary.GetItemDetails",
            "params": {
                "itemid": dbid,
                "properties": ["title", "year", "uniqueid"],
            },
        }
        raw = xbmc.executeJSONRPC(json.dumps(payload))
        details = (((json.loads(raw).get("result") or {}).get("itemdetails")) or {})
        if not details:
            return {}
        return {
            "title": details.get("title") or "",
            "year": details.get("year") or 0,
            "uniqueid": details.get("uniqueid") or {},
        }
    except Exception:  # noqa: BLE001
        return {}


def refresh_ui() -> None:
    """让界面重读数据库（评分行改动后调用）。

    只发 Container.Refresh 不够：库目录的结果在 CDirectoryCache 里，外部直接改
    sqlite 不会让它失效，皮肤拿到的还是旧的 VideoInfoTag（评分显示不出来）。
    补一次增量扫描来清缓存——它只处理变化的文件，正常情况下几十秒内跑完。
    """
    try:
        import xbmc

        xbmc.executebuiltin("Container.Refresh")
        xbmc.executebuiltin("UpdateLibrary(video)")
    except Exception:  # noqa: BLE001
        pass

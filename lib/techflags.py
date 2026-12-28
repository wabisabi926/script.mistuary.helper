# -*- coding: utf-8 -*-
"""技术标识补全：从 Emby 读 HDR 类型（含 HDR Vivid），写 Window(10000) 属性给皮肤。

为什么需要这一层：Kodi 核心的 HdrType 只认 dolbyvision / hdr10 / hdr10plus / hlg，
E4K 同步时也不会把神医助手写在 VideoRange 里的 "HDR Vivid" 带进来（库里 strHdrType 为空）；
播放器 OSD 同样只会报 HDR10 / SDR。这里直接问 Emby 要视频流的 HDR 类型。

写出的属性：
    详情页：Mistuary.TechFlags.DBID / HdrType / HdrLabel / HdrDetail
    播放中：Mistuary.TechFlags.Playing.Dbid / HdrType / HdrLabel

皮肤用 DBID 校验防串项（同豆瓣评分机制）；播放中属性由 service 在开始/停止时维护。
"""

from __future__ import annotations

import threading

from lib import cache, config, emby, http, kodi, log

PROP_DBID = "Mistuary.TechFlags.DBID"
PROP_HDR_TYPE = "Mistuary.TechFlags.HdrType"
PROP_HDR_LABEL = "Mistuary.TechFlags.HdrLabel"
PROP_HDR_DETAIL = "Mistuary.TechFlags.HdrDetail"

PROP_PLAYING_DBID = "Mistuary.TechFlags.Playing.Dbid"
PROP_PLAYING_HDR_TYPE = "Mistuary.TechFlags.Playing.HdrType"
PROP_PLAYING_HDR_LABEL = "Mistuary.TechFlags.Playing.HdrLabel"

TTL = 24 * 3600
MISS_TTL = 600

_DETAIL_KEYS = (PROP_HDR_TYPE, PROP_HDR_LABEL, PROP_HDR_DETAIL)
_PLAYING_KEYS = (PROP_PLAYING_DBID, PROP_PLAYING_HDR_TYPE, PROP_PLAYING_HDR_LABEL)

_playing_lock = threading.Lock()
_playing_seq = 0


def pick_video_stream(item: dict) -> dict:
    """取第一条 MediaSource 的第一条 video 流。找不到返回 {}。"""
    if not isinstance(item, dict):
        return {}
    sources = item.get("MediaSources")
    if not isinstance(sources, list) or not sources:
        return {}
    first = sources[0] if isinstance(sources[0], dict) else {}
    streams = first.get("MediaStreams")
    if not isinstance(streams, list):
        return {}
    for stream in streams:
        if isinstance(stream, dict) and (stream.get("Type") or "").lower() == "video":
            return stream
    return {}


def evaluate_stream(stream: dict) -> dict:
    """视频流 → {"hdr_type", "hdr_label"}。SDR / 认不出来返回空串。"""
    hdr_type, label = emby.hdr_from_stream(stream or {})
    return {"hdr_type": hdr_type, "hdr_label": label}


def _empty() -> dict:
    return {"hdr_type": "", "hdr_label": ""}


def _server():
    try:
        return config.ratings_server()
    except Exception:  # noqa: BLE001 - 配置读取失败按不可用处理
        return None


def _fetch(server, item_id: str) -> dict:
    """查 Emby 条目的视频流 HDR。带缓存（有值 24h、空值 10 分钟复核）。"""
    key = cache.make_key("techflags", server.server_id, item_id)
    cached = cache.get(key, TTL)
    if cached is not None:
        if cached.get("hdr_type"):
            return cached
        short = cache.get(key, MISS_TTL)
        if short is not None:
            return short
    # 用 /emby/Items?Ids=...&Fields=MediaSources（返回 Items 数组，带 MediaSources/MediaStreams）。
    # 注意 /emby/Items/{id} 在 Emby 4.10 上会 404；/emby/Users/{uid}/Items/{id} 也可以但依赖 user_id，
    # 覆盖服务器（ratings_server 的 override）没有 user_id，所以统一走 Ids 查询。
    url = http.build_url(server.base_url, "emby/Items",
                         {"Ids": item_id, "Fields": "MediaSources"})
    payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
    if payload is None:
        log.debug("techflags fetch failed: item=%s status=%s error=%s" % (
            item_id, resp.status, resp.error))
        return _empty()
    items = payload.get("Items") or []
    item = items[0] if items and isinstance(items[0], dict) else {}
    result = evaluate_stream(pick_video_stream(item))
    cache.put(key, result)
    return result


def resolve_emby_id(server, kind: str, dbid: str, episode_dbid: str = "") -> str:
    """Kodi DBID → Emby item id。kind：movie / tvshow / episode。查不到返回空串。"""
    kind = (kind or "").strip().lower()
    if kind == "movie":
        return kodi.emby_item_id(dbid, "movie", server.server_id)
    if kind == "episode":
        return kodi.emby_item_id(dbid, "episode", server.server_id)
    if kind == "tvshow":
        # 剧集本身没有流信息，用代表集（皮肤传 Container(5101) 第一集；没传就退回 Kodi 第一集）
        ep = (episode_dbid or "").strip()
        if not ep:
            ep = kodi.first_episode_dbid(dbid)
        if not ep:
            return ""
        return kodi.emby_item_id(ep, "episode", server.server_id)
    return ""


def _write_detail(dbid: str, result: dict) -> None:
    kodi.set_home_property(PROP_DBID, dbid)
    kodi.set_home_property(PROP_HDR_TYPE, (result or {}).get("hdr_type", ""))
    kodi.set_home_property(PROP_HDR_LABEL, (result or {}).get("hdr_label", ""))
    kodi.set_home_property(PROP_HDR_DETAIL, "")


def run_action(req) -> None:
    """入口：action=techflags（详情页 onload）。永远不抛异常，只写属性。

    ⚠️ DBID 写的是**皮肤校验用的那个 DBID**：剧集详情页的技术标识行读的是代表集
    （Container(5101) 第一集），皮肤拿代表集 DBID 比对，所以这里也要写代表集 DBID，
    不能写剧集本身的 DBID（否则 DBID 校验永远不相等）。
    """
    dbid = str(getattr(req, "dbid", "") or "").strip()
    kind = str(getattr(req, "type", "") or "").strip().lower()
    episode_dbid = str(getattr(req, "episode_dbid", "") or "").strip()
    if not dbid:
        for key in (PROP_DBID,) + _DETAIL_KEYS:
            kodi.clear_home_property(key)
        return
    # 校验用 DBID：剧集用代表集 DBID（皮肤传的 episode_dbid；没传就查 Kodi 第一集）
    check_dbid = dbid
    if kind == "tvshow":
        if not episode_dbid:
            try:
                episode_dbid = kodi.first_episode_dbid(dbid)
            except Exception:  # noqa: BLE001
                episode_dbid = ""
        if episode_dbid:
            check_dbid = episode_dbid
    server = _server()
    if server is None:
        _write_detail(check_dbid, _empty())
        return
    emby_id = ""
    try:
        emby_id = resolve_emby_id(server, kind, dbid, episode_dbid)
    except Exception as exc:  # noqa: BLE001 - 服务不能因异常退出
        log.debug("techflags resolve failed: %s" % exc)
    if not emby_id:
        _write_detail(check_dbid, _empty())
        return
    try:
        result = _fetch(server, emby_id)
    except Exception as exc:  # noqa: BLE001
        log.debug("techflags fetch failed: %s" % exc)
        result = _empty()
    _write_detail(check_dbid, result)


# ---------- 播放中（OSD） ----------

def _clear_playing() -> None:
    global _playing_seq
    with _playing_lock:
        _playing_seq += 1
        for key in _PLAYING_KEYS:
            kodi.clear_home_property(key)


def _write_playing(seq: int, dbid: str, result: dict) -> None:
    with _playing_lock:
        if seq != _playing_seq:
            return
        kodi.set_home_property(PROP_PLAYING_DBID, dbid)
        kodi.set_home_property(PROP_PLAYING_HDR_TYPE, (result or {}).get("hdr_type", ""))
        kodi.set_home_property(PROP_PLAYING_HDR_LABEL, (result or {}).get("hdr_label", ""))


def _playing_worker(seq: int, dbid: str, kind: str) -> None:
    server = _server()
    if server is None:
        _write_playing(seq, dbid, _empty())
        return
    result = _empty()
    try:
        emby_id = resolve_emby_id(server, kind, dbid)
        if emby_id:
            result = _fetch(server, emby_id)
    except Exception as exc:  # noqa: BLE001
        log.debug("techflags playing failed: %s" % exc)
    _write_playing(seq, dbid, result)


def on_av_started() -> None:
    """service 在 onAVStarted（Kodi 主线程）调用：取当前视频 DBID 后丢后台线程查 Emby。"""
    global _playing_seq
    dbid = ""
    kind = ""
    try:
        import xbmc

        tag = xbmc.Player().getVideoInfoTag()
        if tag is not None:
            dbid = str(tag.getDbId() or "")
            kind = (tag.getMediaType() or "").strip().lower()
    except Exception:  # noqa: BLE001
        pass
    with _playing_lock:
        _playing_seq += 1
        seq = _playing_seq
    if not dbid or dbid == "0" or kind not in ("movie", "episode"):
        _clear_playing()
        return
    threading.Thread(target=_playing_worker, args=(seq, dbid, kind),
                     name="mistuary-techflags").start()


def on_playback_stopped() -> None:
    """service 在 onPlayBackStopped / onPlayBackEnded 调用：清掉播放中属性。"""
    _clear_playing()

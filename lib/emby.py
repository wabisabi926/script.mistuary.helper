# -*- coding: utf-8 -*-
"""Emby 客户端：搜索 + 结果映射。

分工：
- `search()` 纯数据，返回 list[dict]，**可以直接单测**（HTTP 用 mock 替掉）
- `render_search()` 把 dict 变成 Kodi 的 ListItem（需要 xbmcgui，惰性 import）

**缓存里不放 token**：图片 URL 带 `api_key`，所以只缓存 `PrimaryImageTag`，
渲染时再拼完整地址。否则缓存文件会泄露令牌。
"""

from __future__ import annotations

from lib import cache, config, http, i18n, log

# movies / shows 两个页签各自查什么类型
TYPE_MAP = {
    "movies": "Movie",
    "shows": "Series",
}

# 只请求渲染需要的字段，减少响应体积
FIELDS = ",".join([
    "ProductionYear",
    "PremiereDate",
    "CommunityRating",
    "CriticRating",
    "Overview",
    "RunTimeTicks",
    "PrimaryImageTag",
    "BackdropImageTags",
    "ProviderIds",
    "UserData",
    "SortName",
    "OriginalTitle",
    # 搜索结果的 hero 要显示 4K / HEVC / TRUEHD 那排技术标识，
    # 皮肤读的是 ListItem.VideoResolution / VideoCodec / AudioCodec，
    # 这些值只能来自 streamdetails —— 不请求 MediaSources 就永远是空的。
    "MediaSources",
])

TICKS_PER_MINUTE = 6000000  # Emby 的 RunTimeTicks 是 100ns 单位

# 这些类型本身不可播放，点进去要展开子项
FOLDER_TYPES = ("Series", "Season", "BoxSet", "Folder", "MusicAlbum", "MusicArtist")


class EmbyError(Exception):
    """带状态码的错误，调用方据此决定给用户看什么。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def image_url(server, item_id: str, tag: str, width: int = 400) -> str:
    """海报地址。tag 为空返回空串（调用方回退默认图）。"""
    if not tag:
        return ""
    return "%s/Items/%s/Images/Primary?tag=%s&maxWidth=%d&quality=90&api_key=%s" % (
        server.base_url, item_id, tag, width, server.token,
    )


def backdrop_url(server, item_id: str, tag: str, width: int = 1920) -> str:
    """背景图地址（取第一张 Backdrop）。tag 为空返回空串，调用方回退皮肤兜底。"""
    if not tag:
        return ""
    return "%s/Items/%s/Images/Backdrop/0?tag=%s&maxWidth=%d&quality=90&api_key=%s" % (
        server.base_url, item_id, tag, width, server.token,
    )


def play_url(server, item_id: str) -> str:
    """播放地址走 Emby 插件自己的 mode=play，避免我们处理直链鉴权。

    ⚠️ 这条路径需要在实机上验证（helper-plugin-plan.md §3.5 第 3 条）：
    如果 `plugin://plugin.service.emby-next-gen/?mode=play&item=…` 打不开，
    退路是 `{base}/Videos/{Id}/stream?static=true&api_key=…`（直链，会带 token）。
    """
    return "plugin://plugin.service.emby-next-gen/?mode=play&item=%s&server=%s" % (
        item_id, server.server_id,
    )


# HDR 归一化：键是 Kodi hdrtype 字符串（也是皮肤 NaraTechnicalHdrIconMap 的 key），值是皮肤显示文字
_HDR_KEY_LABELS = {
    "dolbyvision": "DOLBY VISION",
    "hdr10plus": "HDR10+",
    "hdr10": "HDR10",
    "hdrvivid": "HDR VIVID",
    "hlg": "HLG",
}


def _norm_hdr(value: str) -> tuple:
    """Emby 的 HDR 字段值 → (hdrtype 键, 显示文字)。认不出来返回 ("", "")。"""
    v = (value or "").strip().upper().replace("_", " ")
    if not v or v in ("SDR", "NONE", "UNKNOWN"):
        return "", ""
    if v.startswith("DOVI") or v.replace(" ", "") == "DOLBYVISION":
        return "dolbyvision", _HDR_KEY_LABELS["dolbyvision"]
    if v in ("HDR10PLUS", "HDR10+", "HDR 10+", "HDR10 PLUS"):
        return "hdr10plus", _HDR_KEY_LABELS["hdr10plus"]
    if v in ("HDRVIVID", "HDR VIVID"):
        return "hdrvivid", _HDR_KEY_LABELS["hdrvivid"]
    if v in ("HDR10", "HDR 10"):
        return "hdr10", _HDR_KEY_LABELS["hdr10"]
    if v == "HLG":
        return "hlg", _HDR_KEY_LABELS["hlg"]
    return "", ""


def hdr_from_stream(stream: dict) -> tuple:
    """从 Emby 视频流字典取 HDR：依次看 VideoRangeType → VideoRange → ExtendedVideoType。

    神医助手（StrmAssistant）把 HDR Vivid 写进 VideoRange（"HDR Vivid"），
    VideoRangeType 字段为空，所以不能只读 VideoRangeType。
    """
    if not isinstance(stream, dict):
        return "", ""
    for field in ("VideoRangeType", "VideoRange", "ExtendedVideoType"):
        hdr_type, label = _norm_hdr(stream.get(field) or "")
        if hdr_type:
            return hdr_type, label
    return "", ""


def _hdr_type(video_range_type: str) -> str:
    """Emby 的 VideoRangeType → Kodi 的 hdrtype 字符串（旧调用兼容）。"""
    return _norm_hdr(video_range_type)[0]


def normalize(raw: dict) -> dict:
    """把 Emby 的 Item 压成渲染需要的字段。不含 token、不含完整图片地址。"""
    user_data = raw.get("UserData") or {}
    runtime_ticks = raw.get("RunTimeTicks") or 0
    try:
        runtime_min = int(runtime_ticks // TICKS_PER_MINUTE)
    except (TypeError, ValueError):
        runtime_min = 0

    provider_ids = raw.get("ProviderIds") or {}
    item_type = (raw.get("Type") or "").strip()

    # 流信息：电影/单集有 MediaSources，剧集（Series）本身没有 —— 所以剧集行
    # 在搜索页仍然拿不到技术标识，这不是皮肤的问题。
    media_sources = raw.get("MediaSources")
    if not isinstance(media_sources, list):
        media_sources = []
    streams = []
    if media_sources and isinstance(media_sources[0], dict):
        streams = media_sources[0].get("MediaStreams") or []
    video_stream = next(
        (s for s in streams if (s.get("Type") or "").lower() == "video"), {})
    audio_stream = next(
        (s for s in streams if (s.get("Type") or "").lower() == "audio"), {})

    # Emby 的 /Items?searchTerm= 返回的是 ImageTags.Primary，不是 PrimaryImageTag；
    # 老版本/别的端点才给 PrimaryImageTag。两个都认，先旧后新。
    image_tags = raw.get("ImageTags")
    if not isinstance(image_tags, dict):
        image_tags = {}
    backdrop_tags = raw.get("BackdropImageTags")
    if not isinstance(backdrop_tags, list):
        backdrop_tags = []

    return {
        "id": raw.get("Id") or "",
        "name": raw.get("Name") or "",
        "sort_name": raw.get("SortName") or "",
        "original_title": raw.get("OriginalTitle") or "",
        "type": item_type,
        "is_folder": item_type in FOLDER_TYPES,
        "year": raw.get("ProductionYear") or 0,
        "rating": raw.get("CommunityRating") or 0,
        "critic_rating": raw.get("CriticRating") or 0,
        "overview": raw.get("Overview") or "",
        "runtime_min": runtime_min,
        "image_tag": raw.get("PrimaryImageTag") or image_tags.get("Primary") or "",
        # 只存 tag，不存完整地址（地址带 api_key，落盘就是泄露令牌）
        "backdrop_tag": backdrop_tags[0] if backdrop_tags else "",
        "played": bool(user_data.get("Played")),
        "position_ticks": user_data.get("PlaybackPositionTicks") or 0,
        "imdb": provider_ids.get("Imdb") or "",
        "tmdb": provider_ids.get("Tmdb") or "",
        "tvdb": provider_ids.get("Tvdb") or "",
        # 只保留渲染需要的几项，MediaStreams 原始结构不往外传
        "video": {
            "codec": (video_stream.get("Codec") or "").lower(),
            "width": int(video_stream.get("Width") or 0),
            "height": int(video_stream.get("Height") or 0),
            "hdrtype": hdr_from_stream(video_stream)[0] if video_stream else "",
        } if video_stream else {},
        "audio": {
            "codec": (audio_stream.get("Codec") or "").lower(),
            "channels": int(audio_stream.get("Channels") or 0),
            "language": audio_stream.get("Language") or "",
        } if audio_stream else {},
    }


# 首字母严格性：纯 ASCII、2–4 字看成拼音首字母（如 RZD），要求 SortName 前缀命中，
# 避免 RZD 把 JQRZDY（机器人总动员）也捞出来。更长的是全拼，交给服务端匹配，不做过滤。
STRICT_MAX_LEN = 4


def _is_strict_query(query: str) -> bool:
    query = (query or "").strip()
    return 2 <= len(query) <= STRICT_MAX_LEN and query.isascii() and query.isalnum()


def _strict_keep(item: dict, query: str) -> bool:
    q = query.strip().lower()
    name = (item.get("name") or "").lower()
    original = (item.get("original_title") or "").lower()
    sort_name = (item.get("sort_name") or "").lower()
    return q in name or q in original or sort_name.startswith(q)


def search(server, query: str, media_type: str, limit: int = 100, offset: int = 0,
           ttl: int = 300) -> list[dict]:
    """调 Emby 搜索，返回规范化后的条目列表。

    失败抛 EmbyError（带状态码），由 render_search 翻译成人话。
    """
    item_type = TYPE_MAP.get(media_type)
    if not item_type:
        raise EmbyError("unknown media type: %s" % media_type)

    key = cache.make_key("search_v2", server.server_id, media_type, query, offset, limit)
    cached = cache.get(key, ttl)
    if cached is not None:
        log.debug("search cache hit: %s / %s" % (media_type, query))
        return cached

    url = http.build_url(server.base_url, "emby/Items", {
        "searchTerm": query,
        "Recursive": "true",
        "IncludeItemTypes": item_type,
        "Fields": FIELDS,
        "ImageTypeLimit": 1,
        "EnableImageTypes": "Primary,Backdrop",
        "Limit": limit,
        "StartIndex": offset or None,
        "UserId": server.user_id,
    })

    payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
    if payload is None:
        log.error("search failed: status=%s error=%s" % (resp.status, resp.error))
        raise EmbyError(resp.error or "request failed", resp.status)

    raw_items = payload.get("Items") or []
    items = [normalize(item) for item in raw_items if item.get("Id")]
    if _is_strict_query(query):
        items = [item for item in items if _strict_keep(item, query)]
    log.debug("search %s / %r -> %d items" % (media_type, query, len(items)))

    # 空结果也缓存：用户连续打字时不必每次都打服务端
    cache.put(key, items)
    return items


# 并入演员作品 / 类型作品的判据：
# - 非 ASCII（中文人名、类型词）≥2 字就扩展；
# - 纯 ASCII 里 2–4 位连写一律看成拼音首字母（RZD / JW），**不扩展** ——
#   拿短字母查 Persons/Genres 会炸出一堆人的全部作品（单字 Z 曾命中 742 部里的 238 部）；
# - 纯 ASCII 只有「含空格」（Tom Hanks）或「≥5 位」（Nolan / sci-fi）才当真词扩展，
#   这样英文人名与类型词也能搜到作品。全拼（rangzidanfei）同样会走这条，
#   但 Persons/Genres 命中为空，只是多 4 个请求；只在第一页做且结果有缓存。
EXTRA_MIN_QUERY = 2
EXTRA_ASCII_MIN_WORD = 5
EXTRA_PERSON_LIMIT = 5
EXTRA_GENRE_LIMIT = 5
EXTRA_ITEM_LIMIT = 100


def _is_expandable_query(query: str) -> bool:
    query = (query or "").strip()
    if len(query) < EXTRA_MIN_QUERY:
        return False
    if any(ord(ch) > 127 for ch in query):
        return True
    return " " in query or len(query) >= EXTRA_ASCII_MIN_WORD


def _name_matches(name: str, query: str) -> bool:
    """Emby 的 searchTerm 是模糊匹配：`诺兰` 会命中 `诺埃尔·莱斯特·兰兹`。
    只保留 query 真的是 Name 子串的条目，避免把不相干的人/类型并进结果。"""
    name = (name or "").strip().casefold()
    query = (query or "").strip().casefold()
    return bool(name and query and query in name)


def _lookup_ids(server, path: str, query: str, limit: int) -> list:
    """查 Persons / Genres 的 Id 列表；失败返回空（扩展失败不能拖垮标题搜索）。"""
    url = http.build_url(server.base_url, path, {
        "searchTerm": query,
        "Limit": limit,
        "Fields": "Id,Name",
    })
    payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
    if payload is None:
        log.debug("extra lookup %s failed: status=%s" % (path, resp.status))
        return []
    # searchTerm 只保证模糊命中（诺兰 → 诺埃尔·莱斯特·兰兹），本地再按 Name 收一遍
    return [item.get("Id") for item in payload.get("Items") or []
            if item.get("Id") and _name_matches(item.get("Name"), query)]


def _items_by_ids(server, param: str, ids: list, item_type: str) -> list:
    if not ids:
        return []
    url = http.build_url(server.base_url, "emby/Items", {
        param: ",".join(ids),
        "Recursive": "true",
        "IncludeItemTypes": item_type,
        "Fields": FIELDS,
        "ImageTypeLimit": 1,
        "EnableImageTypes": "Primary,Backdrop",
        "Limit": EXTRA_ITEM_LIMIT,
        "UserId": server.user_id,
    })
    payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
    if payload is None:
        log.debug("extra items by %s failed: status=%s" % (param, resp.status))
        return []
    return [normalize(item) for item in payload.get("Items") or [] if item.get("Id")]


def search_page(server, query: str, media_type: str, limit: int = 100, offset: int = 0,
                ttl: int = 300) -> tuple:
    """搜索一页：返回 (条目列表, 标题命中数)。

    - 标题结果照旧分页；扩展查询（中文、英文人名/类型词）在**第一页**额外并入演员作品与类型作品；
    - 第二页起只返回标题结果（offset>0 不再扩展）；
    - 标题命中数是「加载更多」的依据，避免并入的额外条目把 offset 算错。
    """
    title_items = search(server, query, media_type, limit=limit, offset=offset, ttl=ttl)
    if offset > 0 or not _is_expandable_query(query):
        return title_items, len(title_items)

    key = cache.make_key("search_merged", server.server_id, media_type, query, limit)
    cached = cache.get(key, ttl)
    if cached is not None:
        return cached.get("items", []), cached.get("title_count", 0)

    item_type = TYPE_MAP.get(media_type)
    persons = _lookup_ids(server, "emby/Persons", query.strip(), EXTRA_PERSON_LIMIT)
    genres = _lookup_ids(server, "emby/Genres", query.strip(), EXTRA_GENRE_LIMIT)
    extras = _items_by_ids(server, "PersonIds", persons, item_type)
    extras += _items_by_ids(server, "GenreIds", genres, item_type)

    merged, seen = [], set()
    for item in title_items + extras:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        merged.append(item)

    cache.put(key, {"items": merged, "title_count": len(title_items)})
    log.debug("search merged %s / %r -> %d (+%d extras)" % (
        media_type, query, len(merged), len(merged) - len(title_items)))
    return merged, len(title_items)


RATINGS_BY_IMDB_PATH = "emby/Douban/RatingsByImdb"
RATINGS_BATCH = 80


CHILDREN_LIMIT = 500


def children(server, item_id: str, ttl: int = 300) -> list[dict]:
    """列出一个条目的直接子项：剧 → 季、季 → 集、合集 → 影片。

    只做一层、不分页：单部剧的季/集数量有限，500 条足够覆盖。
    失败抛 EmbyError，由 render_browse 翻译成人话。
    """
    if not item_id:
        return []

    key = cache.make_key("children_v1", server.server_id, item_id)
    cached = cache.get(key, ttl)
    if cached is not None:
        log.debug("children cache hit: %s" % item_id)
        return cached

    url = http.build_url(server.base_url, "emby/Items", {
        "ParentId": item_id,
        "Recursive": "false",
        "Fields": FIELDS,
        "ImageTypeLimit": 1,
        "EnableImageTypes": "Primary,Backdrop",
        "SortBy": "ParentIndexNumber,IndexNumber,SortName",
        "Limit": CHILDREN_LIMIT,
        "UserId": server.user_id,
    })

    payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
    if payload is None:
        log.error("children failed: status=%s error=%s" % (resp.status, resp.error))
        raise EmbyError(resp.error or "request failed", resp.status)

    items = [normalize(item) for item in (payload.get("Items") or []) if item.get("Id")]
    cache.put(key, items)
    log.debug("children %s -> %d items" % (item_id, len(items)))
    return items


def test_connection(server) -> tuple:
    """探测服务器是否可达、令牌是否有效。返回 (ok, 说明)。"""
    url = http.build_url(server.base_url, "emby/System/Info")
    payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
    if payload is None:
        return False, resp.error or ("HTTP %s" % resp.status)
    name = payload.get("ServerName") or payload.get("Name") or server.name
    version = payload.get("Version") or ""
    return True, ("%s %s" % (name, version)).strip()


def douban_ratings_by_keys(server, keys, ttl: int = 24 * 3600):
    """按 IMDb / TMDb / 豆瓣键批量取豆瓣分（StrmAssistant 的 `/Douban/RatingsByImdb`）。

    支持 `tt...`、`tmdb:123`、`douban:123`；
    返回 `{canonical_key: {"rating", "votes", "applied", "item_id", "subject_id", "imdb", "key_type"}}`。

    - **请求失败返回 None**：调用方据此回退直连豆瓣；
    - 返回空 dict 表示请求成功但 Emby 一条都不认识（可据此判断要不要回退）；
    - 条目存在但没豆瓣分时，`rating` 为 None（调用方应显示「无豆瓣」而不是回退）。

    TTL 默认 1 天：这里拿到的是和直连豆瓣同一份数据，而 Emby 在局域网内、
    重查只要几十毫秒。既不需要原来的 600 秒（详情页反复打开就重打），
    也不必跟着直连的 30 天一起变长——StrmAssistant 自己的同步也有滞后，
    留 1 天能及时跟上。
    """
    wanted = sorted({(k or "").strip().lower() for k in keys if (k or "").strip()})
    if not wanted:
        return {}

    result = {}
    for start in range(0, len(wanted), RATINGS_BATCH):
        batch = wanted[start:start + RATINGS_BATCH]
        cache_key = cache.make_key("emby_douban", server.server_id, *batch)
        cached = cache.get(cache_key, ttl)
        if cached is not None:
            result.update(cached)
            continue

        url = http.build_url(server.base_url, RATINGS_BY_IMDB_PATH, {"Ids": ",".join(batch)})
        payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
        if payload is None:
            log.error("douban ratings by keys failed: status=%s error=%s" % (resp.status, resp.error))
            return None

        rows = {}
        for row in payload.get("Ratings") or []:
            imdb = (row.get("Imdb") or "").strip().lower()
            key = (row.get("Key") or "").strip().lower() or imdb
            if not key:
                continue
            rows[key] = {
                "rating": row.get("Rating"),
                "votes": row.get("Votes") or 0,
                "applied": bool(row.get("Applied")),
                "item_id": row.get("ItemId") or "",
                "subject_id": row.get("SubjectId") or "",
                "imdb": imdb,
                "key_type": (row.get("KeyType") or "").strip().lower(),
            }

        cache.put(cache_key, rows)
        result.update(rows)

    return result


def douban_ratings_by_imdb(server, imdbs, ttl: int = 24 * 3600):
    """兼容旧调用：参数为 IMDb 列表，返回仍按 IMDb 小写键索引。"""
    return douban_ratings_by_keys(server, imdbs, ttl)


def _douban_keys(item: dict) -> list[str]:
    """条目的豆瓣查询键：优先 IMDb，其次 `tmdb:<id>`。"""
    keys = []
    imdb = (item.get("imdb") or "").strip().lower()
    if imdb:
        keys.append(imdb)
    tmdb = str(item.get("tmdb") or "").strip()
    if tmdb.isdigit():
        keys.append("tmdb:" + tmdb)
    return keys


def douban_ratings_for_items(server, items, ttl: int = 24 * 3600) -> dict:
    """给一批条目批量取豆瓣分，返回 `{item_id: rating}`。

    搜索 / 浏览 / 相似列表的条目是 Emby 动态条目（没有 Kodi DBID），皮肤
    拿不到 `Rating(douban)`，所以这里直接按 IMDb / TMDb 键批量问 StrmAssistant。
    任何失败都返回空 dict —— 没有豆瓣分就不挂，不影响列表正常显示。
    """
    key_map = {}
    all_keys = set()
    for item in items:
        keys = _douban_keys(item)
        if keys:
            key_map[item["id"]] = keys
            all_keys.update(keys)
    if not all_keys:
        return {}

    try:
        data = douban_ratings_by_keys(server, sorted(all_keys), ttl=ttl)
    except Exception as exc:  # noqa: BLE001 - 列表渲染不能被评分查询拖垮
        log.debug("douban ratings for items failed: %s" % exc)
        return {}
    if not data:
        return {}

    out = {}
    for item_id, keys in key_map.items():
        for key in keys:
            row = data.get(key)
            if not row:
                continue
            try:
                rating = float(row.get("rating"))
            except (TypeError, ValueError):
                continue
            if rating > 0:
                out[item_id] = rating
                break
    return out


def _human_error(exc: EmbyError) -> str:
    """把错误翻成用户能看懂的一句话（显示在结果列表里）。"""
    if exc.status in (401, 403):
        return i18n.t(32023)
    if exc.status == 0:
        return i18n.t(32024)
    return i18n.t(32025, exc.status)


def _list_item(server, item, douban_rating=None):
    """把规范化后的条目变成 ListItem（海报、背景、技术标识）。

    搜索和浏览两条路径共用：字段来源一致，样式才不会各走各的。
    """
    import xbmcgui

    from lib import kodi

    list_item = xbmcgui.ListItem(label=item["name"], offscreen=True)
    kodi.apply_video_info(list_item, item, douban_rating=douban_rating)

    art = {}
    poster = image_url(server, item["id"], item["image_tag"])
    if poster:
        art["poster"] = poster
        art["thumb"] = poster
    backdrop = backdrop_url(server, item["id"], item.get("backdrop_tag", ""))
    if backdrop:
        art["fanart"] = backdrop
    if art:
        list_item.setArt(art)
    return list_item


def render_search(handle: int, base_url: str, req) -> bool:
    """搜索模式的渲染入口。返回 True 表示目录可以正常结束。"""
    import xbmcgui
    import xbmcplugin

    from lib import kodi, router

    settings = config.read_settings()
    server = config.find_server(settings.get("server_id", ""))
    if server is None:
        kodi.add_notice(handle, base_url, i18n.t(32021))
        return True

    if not req.query:
        kodi.add_notice(handle, base_url, i18n.t(32022))
        return True

    try:
        items, title_count = search_page(server, req.query, req.type or "movies",
                                         limit=settings.get("page_size", 100),
                                         offset=req.offset,
                                         ttl=settings.get("cache_ttl", 300))
    except EmbyError as exc:
        kodi.add_notice(handle, base_url, _human_error(exc))
        return True

    ratings = douban_ratings_for_items(server, items)
    for item in items:
        if item["is_folder"]:
            # 已同步的剧集直接进 Kodi 库：有观看状态、版本和字幕设置。
            # 库里的落点走 Kodi 原生路径，不依赖任何 Emby 插件的浏览接口。
            dbid = kodi.library_id_by_provider("tvshows", item["name"],
                                               item.get("tmdb", ""), item.get("tvdb", ""))
            target = "videodb://tvshows/titles/%d/" % dbid if dbid \
                else router.build_browse_url(base_url, item["id"])
        else:
            target = play_url(server, item["id"])

        xbmcplugin.addDirectoryItem(handle, target,
                                    _list_item(server, item, ratings.get(item["id"])),
                                    isFolder=item["is_folder"])

    # 分页：标题结果这一页满了就再给一条「加载更多」；并入的额外条目不参与 offset 计算
    if title_count >= settings.get("page_size", 100):
        more = xbmcgui.ListItem(label=i18n.t(32027), offscreen=True)
        xbmcplugin.addDirectoryItem(
            handle,
            router.build_search_url(base_url, req.type or "movies", req.query,
                                    req.offset + title_count),
            more,
            isFolder=True,
        )

    if not items:
        kodi.add_notice(handle, base_url, i18n.t(32026, req.query), playable=False)
    return True


def render_browse(handle: int, base_url: str, req) -> bool:
    """浏览模式的渲染入口：列出某个 Emby 条目的子项。

    只服务「搜索命中但没同步进库」的内容：已同步的走 Kodi 媒体库，
    不必经过这里。播放仍交给 Emby 插件的 mode=play，未同步条目它会
    自己从服务端取数据。
    """
    import xbmcplugin

    from lib import kodi, router

    settings = config.read_settings()
    server = config.find_server(settings.get("server_id", ""))
    if server is None:
        kodi.add_notice(handle, base_url, i18n.t(32021))
        return True

    if not req.item_id:
        kodi.add_notice(handle, base_url, i18n.t(32022))
        return True

    try:
        items = children(server, req.item_id, ttl=settings.get("cache_ttl", 300))
    except EmbyError as exc:
        kodi.add_notice(handle, base_url, _human_error(exc))
        return True

    ratings = douban_ratings_for_items(server, items)
    for item in items:
        target = router.build_browse_url(base_url, item["id"]) if item["is_folder"] \
            else play_url(server, item["id"])
        xbmcplugin.addDirectoryItem(handle, target,
                                    _list_item(server, item, ratings.get(item["id"])),
                                    isFolder=item["is_folder"])

    if not items:
        kodi.add_notice(handle, base_url, i18n.t(32155), playable=False)
    return True


SIMILAR_LIMIT = 30
SIMILAR_TTL = 3600


def similar(server, item_id: str, limit: int = SIMILAR_LIMIT,
            ttl: int = SIMILAR_TTL) -> list[dict]:
    """Emby「相似影片」：/Items/{id}/Similar。

    返回规范化后的条目；失败抛 EmbyError，由 render_similar 翻成人话。
    结果缓存 1 小时：相似列表不随观看状态变化，没必要每次开页都打服务端。
    """
    item_id = (item_id or "").strip()
    if not item_id:
        return []

    key = cache.make_key("similar_v1", server.server_id, item_id, limit)
    cached = cache.get(key, ttl)
    if cached is not None:
        log.debug("similar cache hit: %s" % item_id)
        return cached

    url = http.build_url(server.base_url, "emby/Items/%s/Similar" % item_id, {
        "Limit": limit,
        "Fields": FIELDS,
        "ImageTypeLimit": 1,
        "EnableImageTypes": "Primary,Backdrop",
        "UserId": server.user_id,
    })

    payload, resp = http.get_json(url, headers={"X-Emby-Token": server.token})
    if payload is None:
        log.error("similar failed: status=%s error=%s" % (resp.status, resp.error))
        raise EmbyError(resp.error or "request failed", resp.status)

    # Emby 通常返回 {"Items": [...]}；少数版本直接给数组，两种都认。
    raw_items = payload.get("Items") if isinstance(payload, dict) else payload
    items = [
        normalize(item)
        for item in (raw_items or [])
        if isinstance(item, dict) and item.get("Id")
        and str(item.get("Id")) != item_id
    ]
    cache.put(key, items)
    log.debug("similar %s -> %d items" % (item_id, len(items)))
    return items


def resolve_emby_id(server, req) -> str:
    """把皮肤给的 DBID 换成 Emby item id。

    优先级：皮肤直接给的 Emby id → E4K 映射库 → 按标题搜索。
    """
    from lib import kodi

    if req.item_id:
        return req.item_id.strip()

    emby_id = kodi.emby_item_id(req.dbid, req.type, server.server_id)
    if emby_id:
        return emby_id

    meta = kodi.video_meta(req.dbid)
    title = (meta.get("title") or req.title or "").strip()
    year = meta.get("year") or req.year
    if not title:
        return ""

    media_type = "shows" if (req.type or "").strip().lower() in (
        "tvshow", "tvshows", "shows", "series") else "movies"
    try:
        results = search(server, title, media_type, limit=10, ttl=300)
    except EmbyError:
        return ""

    title_cf = title.casefold()
    exact = [x for x in results if (x.get("name") or "").strip().casefold() == title_cf]
    if year:
        matched = [x for x in exact if str(x.get("year") or "") == str(year)]
        if matched:
            exact = matched
    if len(exact) == 1:
        return exact[0]["id"]
    if not exact and len(results) == 1:
        return results[0]["id"]
    return ""


def _similar_target(server, base_url: str, item: dict) -> str:
    """相似结果的落点：已同步剧集回 Kodi 库，电影/单集直接播，未同步进 browse。"""
    from lib import kodi, router

    if item.get("type") == "Series":
        dbid = kodi.library_id_by_provider(
            "tvshows", item.get("name", ""), item.get("tmdb", ""), item.get("tvdb", ""))
        return "videodb://tvshows/titles/%d/" % dbid if dbid \
            else router.build_browse_url(base_url, item["id"])
    if item.get("is_folder"):
        return router.build_browse_url(base_url, item["id"])
    return play_url(server, item["id"])


def render_similar(handle: int, base_url: str, req) -> bool:
    """相似影片目录入口。返回 True 表示目录可正常结束。"""
    import xbmcplugin

    from lib import kodi

    settings = config.read_settings()
    server = config.find_server(settings.get("server_id", ""))
    if server is None:
        kodi.add_notice(handle, base_url, i18n.t(32021))
        return True

    emby_id = resolve_emby_id(server, req)
    if not emby_id:
        kodi.add_notice(handle, base_url, i18n.t(32156), playable=False)
        return True

    try:
        items = similar(server, emby_id)
    except EmbyError as exc:
        kodi.add_notice(handle, base_url, _human_error(exc))
        return True

    ratings = douban_ratings_for_items(server, items)
    for item in items:
        target = _similar_target(server, base_url, item)
        xbmcplugin.addDirectoryItem(handle, target,
                                    _list_item(server, item, ratings.get(item["id"])),
                                    isFolder=item["is_folder"])

    if not items:
        kodi.add_notice(handle, base_url, i18n.t(32156), playable=False)
    return True

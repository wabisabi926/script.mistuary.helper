# -*- coding: utf-8 -*-
"""把 Kodi 视频库列成「媒体库」目录项（本地源 / Emby 库节点）。

官方 Kodi 22 没有 `videodb://medialibraries/`：上游 RC2 的
`medialibraries` / `sources=local` / `library.art` 都是魔改内核能力，
不能照搬。这里按数据来源分两支：

- 本地源（`source=local`，也是旧皮肤不带 source 时的默认）：
  `sources.xml` 的 video source，过滤掉 E4K 注入的 `emby-for-kodi-next-gen-*` 源；
- Emby 源（`source=emby`）：E4K 生成的库节点目录
  `special://profile/library/video/emby_movies_<库名>/` 与
  `emby_tvshows_<库名>/`，读各自的 `index.xml` 取 label / icon / embyvieworder，
  点击进入 `library://video/emby_movies_<库名>/all.xml`；
- 自动（`source=auto`）：有 Emby 库节点就用 Emby 源，否则用本地源。
  这样 E4K 装了但库是本地刮削的情况（没有任何 emby_* 目录）不会被误判。

不读 Emby API、不碰 token、不联网；不写任何库数据；
只读 MyVideos 的 `path` 表拿本地源的内容类型；数据层不 import xbmc，可直接单测。
"""

from __future__ import annotations

import os
import re
import sqlite3
import urllib.parse
from pathlib import Path
import xml.etree.ElementTree as ET

from lib import config, library_icons, log

EMBY_SOURCE_PREFIX = "emby-for-kodi-next-gen-"
# 兼容源被改名但路径还是 E4K 注入路径的情况；普通本地源不会命中。
EMBY_PATH_MARKERS = ("/emby_addon_mode/", "127.0.0.1:57342")
# Kodi 视频源可选的内容类型里，本插件只关心这两种。
VIDEO_CONTENTS = ("movies", "tvshows")
_DB_NAME = re.compile(r"^myvideos(\d+)\.db$", re.IGNORECASE)
# E4K 生成的库节点目录前缀（见 plugin.service.emby-next-gen/emby/views.py add_nodes）
EMBY_VIEW_DIR_PREFIX = "emby_"
EMBY_VIEW_LABEL_PREFIX = "EMBY: "
_VIEW_LABEL_SUFFIX = re.compile(r"\s*\((movies|tvshows)\)\s*$", re.IGNORECASE)
_MISSING_ORDER = 10 ** 9


def video_db_path(profile: str | None = None) -> str:
    """当前版本的 MyVideos*.db；没有就返回空。"""
    folder = os.path.join(profile or config.profile_dir(), "Database")
    try:
        names = os.listdir(folder)
    except OSError:
        return ""
    best = None
    best_version = -1
    for name in names:
        match = _DB_NAME.match(name)
        if match and int(match.group(1)) > best_version:
            best, best_version = name, int(match.group(1))
    return os.path.join(folder, best) if best else ""


def normalize_source_path(path: str) -> str:
    """比较用：反斜杠转正斜杠、折叠重复斜杠、去尾斜杠、大小写归一。"""
    text = (path or "").strip().replace("\\", "/")
    if "://" in text:
        scheme, rest = text.split("://", 1)
        text = scheme.lower() + "://" + re.sub(r"/+", "/", rest)
    else:
        text = re.sub(r"/+", "/", text)
    return text.rstrip("/").casefold()


def library_content_map(profile: str | None = None) -> list[tuple[str, str]]:
    """只读 MyVideos 的 path 表，返回 [(归一化源路径, movies|tvshows)]。"""
    db_path = video_db_path(profile)
    if not db_path:
        return []
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    except (OSError, ValueError):
        return []
    try:
        con = sqlite3.connect(uri, uri=True, timeout=3.0)
        try:
            rows = con.execute(
                "SELECT strPath, strContent FROM path "
                "WHERE strContent IN ('movies','tvshows')"
            ).fetchall()
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return []
    return [(normalize_source_path(path), content)
            for path, content in rows if path]


def classify_source(path: str, rows) -> set[str]:
    """一个源包含哪些内容类型。

    优先按「源在某个已分类目录之下」找最长前缀；
    源是父目录时，收集其下所有已分类子目录的类型。
    """
    key = normalize_source_path(path)
    if not key:
        return set()
    ancestors = [(len(prefix), content) for prefix, content in rows
                 if key == prefix or key.startswith(prefix + "/")]
    if ancestors:
        longest = max(size for size, _ in ancestors)
        return {content for size, content in ancestors if size == longest}
    return {content for prefix, content in rows
            if prefix.startswith(key + "/")}


def filter_sources(items, rows, media_type: str):
    """按请求的媒体类型过滤；未设类型的源只留在 movies 行。"""
    if media_type not in VIDEO_CONTENTS:
        return list(items)
    result = []
    for item in items:
        kinds = classify_source(item.get("path", ""), rows)
        if media_type in kinds or (not kinds and media_type == "movies"):
            result.append(item)
    return result


def sources_path(profile: str | None = None) -> str:
    """Kodi 的 userdata/sources.xml。单测可传临时 profile。"""
    return os.path.join(profile or config.profile_dir(), "sources.xml")


def is_emby_source(name: str, path: str) -> bool:
    name = (name or "").strip().lower()
    path = (path or "").strip().lower()
    if name.startswith(EMBY_SOURCE_PREFIX):
        return True
    return any(marker in path for marker in EMBY_PATH_MARKERS)


def parse_sources(xml_text: str) -> list[dict]:
    """从 sources.xml 取 video source，过滤 E4K 注入项。畸形 XML 返回空。"""
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    items = []
    for node in root.findall("./video/source"):
        name = (node.findtext("name") or "").strip()
        path = (node.findtext("path") or "").strip()
        if not name or not path or is_emby_source(name, path):
            continue
        thumb = (node.findtext("thumb") or "").strip()
        items.append({"name": name, "path": path, "thumb": thumb})
    return items


def local_sources(profile: str | None = None) -> list[dict]:
    """读本机 sources.xml；文件不存在/读失败都按没有本地源处理。"""
    try:
        with open(sources_path(profile), "r", encoding="utf-8") as handle:
            return parse_sources(handle.read())
    except (OSError, UnicodeError):
        return []


def cover_path(name: str, directory: str | None = None) -> str:
    """已有 helper 同步封面时把路径交给 ListItem，Skin 也能按库名再兜底。"""
    filename = library_icons.safe_name(name) + library_icons.IMAGE_SUFFIX
    path = os.path.join(directory or library_icons.icons_dir(), filename)
    return path if os.path.isfile(path) else ""


def library_video_dir(profile: str | None = None) -> str:
    """Kodi 的 userdata/library/video（E4K 的库节点目录在这里）。"""
    return os.path.join(profile or config.profile_dir(), "library", "video")


def _clean_view_label(label: str, fallback: str) -> str:
    """E4K 的 index.xml label → 干净库名。

    实测形如 `EMBY: 华语电影 (movies)`；mixed 库会叠两层后缀
    `EMBY: 名称 (movies) (movies)`，所以循环剥。剥完为空时退回目录名。
    """
    text = (label or "").strip()
    if text.startswith(EMBY_VIEW_LABEL_PREFIX):
        text = text[len(EMBY_VIEW_LABEL_PREFIX):].strip()
    while True:
        stripped = _VIEW_LABEL_SUFFIX.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    return text or fallback


def _view_order(root) -> int:
    raw = (root.get("embyvieworder") or "").strip()
    try:
        return int(raw)
    except (TypeError, ValueError):
        return _MISSING_ORDER


def _read_view_node(index_path: str):
    """读一个库目录的 index.xml，返回 (label, icon, order)；失败返回 None。"""
    try:
        root = ET.parse(index_path).getroot()
    except (OSError, ET.ParseError):
        return None
    label = (root.findtext("label") or "").strip()
    icon = (root.findtext("icon") or "").strip()
    return label, icon, _view_order(root)


def emby_libraries(profile: str | None = None, media_type: str = "movies") -> list[dict]:
    """E4K 生成的 Emby 库节点 → 媒体库目录项（按 embyvieworder 排序）。

    目录：library/video/emby_<movies|tvshows>_<库名>/index.xml。
    点击目标用目录名（E4K 的 valid_Filename 版本）拼 `library://.../all.xml`，
    显示名用 label 剥前缀后的干净库名。
    """
    content = (media_type or "").strip().lower()
    if content not in VIDEO_CONTENTS:
        return []
    base = library_video_dir(profile)
    prefix = "%s%s_" % (EMBY_VIEW_DIR_PREFIX, content)
    try:
        names = os.listdir(base)
    except OSError:
        return []

    items = []
    for dirname in names:
        if not dirname.startswith(prefix):
            continue
        folder = os.path.join(base, dirname)
        if not os.path.isdir(folder):
            continue
        node = _read_view_node(os.path.join(folder, "index.xml"))
        if node is None:
            continue
        label, icon, order = node
        fallback = dirname[len(prefix):] or dirname
        name = _clean_view_label(label, fallback)
        if not name:
            continue
        items.append({
            "name": name,
            "path": "library://video/%s/all.xml" % dirname,
            "thumb": cover_path(name) or icon,
            "_order": order,
        })
    items.sort(key=lambda item: (item["_order"], item["name"].casefold()))
    for item in items:
        item.pop("_order", None)
    return items


def render_libraries(handle: int, base_url: str, req, profile: str | None = None) -> bool:
    """mode=libraries 的渲染入口；目录由入口统一 endOfDirectory。

    `source`：`local`（缺省，兼容旧皮肤）/ `emby` / `auto`；
    Emby 节点为空时回退本地源（auto 无 Emby 节点、或 emby 档解析不到节点）。
    """
    import xbmcgui
    import xbmcplugin

    media_type = (getattr(req, "type", "") or "").strip().lower()
    source = str(getattr(req, "source", "") or "local").strip().lower()
    if source not in ("auto", "emby", "local"):
        source = "local"

    items = []
    if source in ("auto", "emby"):
        items = emby_libraries(profile, media_type)
        if items:
            log.info("media libraries: %d Emby library node(s), type=%s"
                     % (len(items), media_type))
        else:
            log.info("media libraries: no Emby library nodes for type=%s, "
                     "falling back to local sources" % media_type)
            source = "local"

    if source == "local":
        local = local_sources(profile)
        total = len(local)
        if media_type in VIDEO_CONTENTS:
            local = filter_sources(local, library_content_map(profile), media_type)
        log.info("media libraries: %d/%d local video source(s), type=%s"
                 % (len(local), total, media_type))
        items = local

    try:
        xbmcplugin.setContent(handle, "videos")
    except AttributeError:
        pass

    for item in items:
        list_item = xbmcgui.ListItem(label=item["name"], offscreen=True)
        art = {}
        thumb = item.get("thumb") or cover_path(item["name"])
        if thumb:
            art["thumb"] = thumb
            art["poster"] = thumb
        if art:
            list_item.setArt(art)
        xbmcplugin.addDirectoryItem(handle, item["path"], list_item, isFolder=True)
    return True

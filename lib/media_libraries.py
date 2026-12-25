# -*- coding: utf-8 -*-
"""把 Kodi 视频库列成「媒体库」目录项（Emby 库节点 / 本地视频源）。

官方 Kodi 22 没有 `videodb://medialibraries/`：上游 RC2 的
`medialibraries` / `sources=local` / `library.art` 都是魔改内核能力，
不能照搬。这里按数据来源分两支，**同一时刻只出一支（不并存）**：

- Emby（`source=emby`）：E4K 生成的库节点目录
  `special://profile/library/video/emby_{movies,tvshows}_<库名>/`。
  `all.xml` 取干净名字、content 与真实标签名，`index.xml` 取封面 icon 与
  embyvieworder；用 `VideoLibrary.GetTags` 建 label→tagid，空库（标签不在表里）
  跳过；点击 `videodb://{movies,tvshows}/titles/?tagid=<id>`。JSON-RPC 不可用时
  不过滤、点击退回 `library://video/<目录名>/all.xml`。
- 本地（`source=local`）：`sources.xml` 的 video source（过滤 E4K 注入源与
  plugin:// 源，读全部 `<path>` 与 `<thumbnail>`）。每个源按电影/剧集各检查一次
  是否有已入库内容（JSON-RPC path 过滤），有才出卡；点击
  `videodb://{movies,tvshows}/titles/?xsp=<JSON>` 进原生库视图。
- 自动（`source=auto`）：有 Emby 库节点就走 Emby，否则走本地。

来源判定：请求带 `source` 参数时以参数为准（测试/显式覆盖），否则读皮肤设置
`addon_data/skin.mistuary/settings.xml` 的 `nara_libsrc_emby` / `nara_libsrc_local`
（都没设 = 自动）。

不写任何库数据；数据层不 import xbmc：JSON-RPC 统一走 `_jsonrpc()`，单测可替换。
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET

from lib import config, library_icons, log

EMBY_SOURCE_PREFIX = "emby-for-kodi-next-gen-"
# 兼容源被改名但路径还是 E4K 注入路径的情况；普通本地源不会命中。
EMBY_PATH_MARKERS = ("/emby_addon_mode/", "127.0.0.1:57342")
# Kodi 视频源可选的内容类型里，本插件只关心这两种。
VIDEO_CONTENTS = ("movies", "tvshows")
SKIN_ADDON_ID = "skin.mistuary"
SKIN_SETTING_EMBY = "nara_libsrc_emby"
SKIN_SETTING_LOCAL = "nara_libsrc_local"
# E4K 生成的库节点目录前缀（见 plugin.service.emby-next-gen/emby/views.py add_nodes）
EMBY_VIEW_DIR_PREFIX = "emby_"
EMBY_VIEW_LABEL_PREFIX = "EMBY: "
_VIEW_LABEL_SUFFIX = re.compile(r"\s*\((movies|tvshows)\)\s*$", re.IGNORECASE)
_MISSING_ORDER = 10 ** 9
# E4K 在库没有自定义封面时写的默认图标，视为「没有封面」
DEFAULT_VIEW_ICONS = ("DefaultMovies.png", "DefaultTVShows.png")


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
    """从 sources.xml 取 video source：读全部 `<path>` 与 `<thumbnail>`。

    过滤 E4K 注入源与 plugin:// 源；畸形 XML 返回空。
    返回 `{name, paths, thumb}`。
    """
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    items = []
    for node in root.findall("./video/source"):
        name = (node.findtext("name") or "").strip()
        if not name:
            continue
        paths = []
        for pnode in node.findall("path"):
            path = (pnode.text or "").strip()
            if not path or path.lower().startswith("plugin://"):
                continue
            if is_emby_source(name, path):
                continue
            paths.append(path)
        if not paths:
            continue
        # Kodi 写的是 <thumbnail>；旧写法 <thumb> 保留兼容
        thumb = (node.findtext("thumbnail") or node.findtext("thumb") or "").strip()
        items.append({"name": name, "paths": paths, "thumb": thumb})
    return items


def local_sources(profile: str | None = None) -> list[dict]:
    """读本机 sources.xml；文件不存在/读失败都按没有本地源处理。"""
    try:
        with open(sources_path(profile), "r", encoding="utf-8") as handle:
            return parse_sources(handle.read())
    except (OSError, UnicodeError):
        return []


def _dir_prefix(path: str) -> str:
    """过滤用目录前缀：补尾部分隔符，避免 Movies 匹配到 Movies2。"""
    text = (path or "").strip()
    if not text:
        return ""
    if text.endswith(("/", "\\")):
        return text
    if "://" in text:
        return text + "/"
    return text + ("\\" if "\\" in text else "/")


def _local_rules(media_type: str, paths) -> dict:
    """本地源过滤规则：path startswith 任一源路径；剧集再加 numepisodes > 0。"""
    roots = [_dir_prefix(p) for p in paths if p]
    rules = {"or": [{"field": "path", "operator": "startswith", "value": r}
                    for r in roots if r]}
    if media_type == "tvshows":
        rules = {"and": [rules, {"field": "numepisodes",
                                 "operator": "greaterthan", "value": "0"}]}
    return rules


def _xsp_url(media_type: str, rules: dict) -> str:
    """把规则作为 XSP 智能播放列表过滤条件拼进 videodb:// 链接。"""
    payload = {"type": media_type, "rules": rules}
    encoded = urllib.parse.quote(json.dumps(payload, separators=(",", ":")), safe="")
    return "videodb://%s/titles/?xsp=%s" % (media_type, encoded)


def _jsonrpc(method: str, params: dict):
    """调 Kodi JSON-RPC；无 Kodi（单测）或调用失败返回 None。"""
    try:
        import xbmc

        raw = xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1,
                                              "method": method, "params": params}))
        payload = json.loads(raw)
    except Exception:  # noqa: BLE001 - 无 Kodi 环境 / 返回畸形
        return None
    if not isinstance(payload, dict) or "error" in payload:
        return None
    result = payload.get("result")
    return result if isinstance(result, dict) else None


def _has_content(media_type: str, rules: dict):
    """本地源是否有已入库内容：True / False；JSON-RPC 不可用返回 None。"""
    method = "VideoLibrary.GetMovies" if media_type == "movies" else "VideoLibrary.GetTVShows"
    key = "movies" if media_type == "movies" else "tvshows"
    result = _jsonrpc(method, {"filter": rules, "limits": {"start": 0, "end": 1}})
    if result is None:
        return None
    return bool(result.get(key))


def _tag_ids(media_type: str):
    """VideoLibrary.GetTags → {label 小写: tagid}；失败返回 None（表示不做过滤）。"""
    rpc_type = "movie" if media_type == "movies" else "tvshow"
    result = _jsonrpc("VideoLibrary.GetTags", {"type": rpc_type})
    if result is None:
        return None
    mapping = {}
    for tag in result.get("tags") or []:
        if not isinstance(tag, dict):
            continue
        label = (tag.get("label") or "").strip()
        tagid = tag.get("tagid")
        if label and tagid is not None:
            mapping[label.casefold()] = tagid
    return mapping


def library_video_dir(profile: str | None = None) -> str:
    """Kodi 的 userdata/library/video（E4K 的库节点目录在这里）。"""
    return os.path.join(profile or config.profile_dir(), "library", "video")


def cover_path(name: str, directory: str | None = None) -> str:
    """已有 helper 同步封面时把路径交给 ListItem，Skin 也能按库名再兜底。"""
    filename = library_icons.safe_name(name) + library_icons.IMAGE_SUFFIX
    path = os.path.join(directory or library_icons.icons_dir(), filename)
    return path if os.path.isfile(path) else ""


def _clean_view_label(label: str, fallback: str) -> str:
    """库节点 label → 干净库名。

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


def _read_node_xml(path: str):
    try:
        return ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None


def _node_tag(root) -> str:
    """all.xml 里 `<rule field="tag" operator="is">标签名</rule>` 的文本。"""
    if root is None:
        return ""
    for rule in root.findall("rule"):
        if ((rule.get("field") or "").strip().lower() == "tag" and
                (rule.get("operator") or "").strip().lower() == "is"):
            return (rule.text or "").strip()
    return ""


def emby_libraries(profile: str | None = None, media_type: str = "movies") -> list[dict]:
    """E4K 生成的 Emby 库节点 → 媒体库目录项（按 embyvieworder 排序）。

    名字/标签名取 all.xml（`index.xml` 的 label 对 mixed 库会带重复后缀）；
    封面与排序取 index.xml。标签不在 `VideoLibrary.GetTags` 里（空库/未同步）跳过；
    JSON-RPC 不可用时不过滤、点击退回 `library://video/<目录名>/all.xml`。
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
    tag_map = _tag_ids(content)

    items = []
    for dirname in names:
        if not dirname.startswith(prefix):
            continue
        folder = os.path.join(base, dirname)
        if not os.path.isdir(folder):
            continue
        all_root = _read_node_xml(os.path.join(folder, "all.xml"))
        index_root = _read_node_xml(os.path.join(folder, "index.xml"))
        if all_root is None and index_root is None:
            continue

        fallback = dirname[len(prefix):] or dirname
        raw_label = ""
        if all_root is not None:
            raw_label = (all_root.findtext("label") or "").strip()
        if not raw_label and index_root is not None:
            raw_label = (index_root.findtext("label") or "").strip()
        name = _clean_view_label(raw_label, fallback)
        if not name:
            continue

        tag = _node_tag(all_root)
        tagid = None
        if tag_map is not None:
            # 有 GetTags 结果时必须命中：空库 / 未同步库的标签不在表里
            if not tag:
                continue
            tagid = tag_map.get(tag.casefold())
            if tagid is None:
                continue
        if tagid is not None:
            path = "videodb://%s/titles/?tagid=%s" % (content, tagid)
        else:
            path = "library://video/%s/all.xml" % dirname

        icon = ""
        order = _MISSING_ORDER
        if index_root is not None:
            icon = (index_root.findtext("icon") or "").strip()
            order = _view_order(index_root)
        # 优先本地同步好的封面（快、离线可用），没有再用节点 icon；默认图标算没有封面
        if icon in DEFAULT_VIEW_ICONS:
            icon = ""
        thumb = cover_path(name) or icon

        items.append({
            "name": name,
            "source": "emby",
            "path": path,
            "thumb": thumb,
            "_order": order,
        })

    items.sort(key=lambda item: (item["_order"], item["name"].casefold()))
    for item in items:
        item.pop("_order", None)
    return items


def local_libraries(profile: str | None = None, media_type: str = "movies") -> list[dict]:
    """本地视频源 → 媒体库目录项（每个源按类型各一张卡，有已入库内容才出）。

    点击 `videodb://{movies,tvshows}/titles/?xsp=<JSON>` 进原生刮削库视图。
    内容检查走 VideoLibrary.GetMovies/GetTVShows（limit 1）；JSON-RPC 不可用时
    不做检查、照样出卡。
    """
    content = (media_type or "").strip().lower()
    if content not in VIDEO_CONTENTS:
        return []
    items = []
    for source in local_sources(profile):
        paths = [p for p in (source.get("paths") or []) if p]
        if not paths:
            continue
        rules = _local_rules(content, paths)
        has = _has_content(content, rules)
        if has is False:
            continue
        items.append({
            "name": source.get("name") or "",
            "source": "local",
            "path": _xsp_url(content, rules),
            "thumb": source.get("thumb") or "",
        })
    return items


def skin_settings_path(profile: str | None = None) -> str:
    return os.path.join(profile or config.profile_dir(), "addon_data",
                        SKIN_ADDON_ID, "settings.xml")


def skin_library_source(profile: str | None = None) -> str:
    """皮肤「媒体库来源」三档 → auto / emby / local（读不到按 auto）。

    两个都开着时 local 优先（与皮肤侧条件一致）。
    """
    try:
        root = ET.parse(skin_settings_path(profile)).getroot()
    except (OSError, ET.ParseError):
        return "auto"
    values = {}
    for node in root.findall("setting"):
        key = node.get("id") or ""
        if key in (SKIN_SETTING_EMBY, SKIN_SETTING_LOCAL):
            values[key] = (node.text or "").strip().lower() == "true"
    if values.get(SKIN_SETTING_LOCAL):
        return "local"
    if values.get(SKIN_SETTING_EMBY):
        return "emby"
    return "auto"


def render_libraries(handle: int, base_url: str, req, profile: str | None = None) -> bool:
    """mode=libraries 的渲染入口；目录由入口统一 endOfDirectory。

    `source`：请求参数优先（auto / emby / local），缺省读皮肤设置；
    同一时刻只出一支：emby 仅 Emby（无节点则空）、local 仅本地、
    auto 有 Emby 库节点走 Emby 否则走本地。
    """
    import xbmcgui
    import xbmcplugin

    media_type = (getattr(req, "type", "") or "").strip().lower()
    source = str(getattr(req, "source", "") or "").strip().lower()
    if source not in ("auto", "emby", "local"):
        source = skin_library_source(profile)

    items = []
    if source in ("auto", "emby"):
        items = emby_libraries(profile, media_type)
        if items:
            log.info("media libraries: %d Emby library node(s), type=%s"
                     % (len(items), media_type))
        elif source == "auto":
            source = "local"
        else:
            log.info("media libraries: no Emby library nodes for type=%s" % media_type)

    if source == "local" and not items:
        items = local_libraries(profile, media_type)
        log.info("media libraries: %d local video source(s), type=%s"
                 % (len(items), media_type))

    try:
        xbmcplugin.setContent(handle, "videos")
    except AttributeError:
        pass

    for item in items:
        list_item = xbmcgui.ListItem(label=item["name"], offscreen=True)
        list_item.setProperty("library.source", item.get("source", ""))
        thumb = item.get("thumb") or ""
        if thumb:
            list_item.setProperty("library.art", "true")
            list_item.setArt({"thumb": thumb, "poster": thumb})
        xbmcplugin.addDirectoryItem(handle, item["path"], list_item, isFolder=True)
    return True

# -*- coding: utf-8 -*-
"""Mistuary Helper —— 入口，只做分发，不写业务。

Kodi 每次调用插件都会重新执行这个脚本，所以这里保持极薄：
解析 sys.argv → 交给 lib.router → 由对应模块处理。
调试时一眼能分清是"路由错了"还是"业务错了"。

两种调用形态：
  1. 目录：plugin://script.mistuary.helper/?mode=search&type=movies&query=...
     → 必须调用 endOfDirectory()，否则 Kodi 一直转圈
  2. 动作：RunScript(script.mistuary.helper,action=rating,dbid=...)
     或 plugin://...?action=rating
     → 不产生界面，只写窗口属性；plugin:// 形态也要补 endOfDirectory()
"""

import sys

import xbmcaddon
import xbmcgui
import xbmcplugin

from lib import i18n, kodi, log, router

ADDON = xbmcaddon.Addon()
# RunScript 调脚本 addon 时没有 handle（argv 从第一个参数开始），
# plugin:// 调用时 argv[1] 才是 handle —— 交给 router 统一判断。
HANDLE, ARGS = router.argv_to_args(sys.argv)
BASE_URL = sys.argv[0] if sys.argv else ""


def main():
    req = router.parse(ARGS)
    log.debug("dispatch mode=%s action=%s type=%s dbid=%s imdb=%s raw=%s" % (
        req.mode, req.action, req.type, req.dbid, req.imdb, ARGS))

    if req.mode == "search":
        # 搜索是唯一会返回目录的模式。
        from lib import emby

        emby.render_search(HANDLE, BASE_URL, req)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=True, cacheToDisc=False)
        return

    if req.mode == "browse":
        # 未同步内容的季/集列表：搜索命中库里没有的条目时才走这里。
        from lib import emby

        emby.render_browse(HANDLE, BASE_URL, req)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=True, cacheToDisc=False)
        return

    if req.mode == "similar":
        # 相似影片：皮肤传 DBID（或 Emby id），这里返回一个可播放目录。
        from lib import emby

        emby.render_similar(HANDLE, BASE_URL, req)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=True, cacheToDisc=False)
        return

    if req.mode == "libraries":
        # 电影/电视剧页的「媒体库」行：Emby 读 E4K 库节点、本地读 sources.xml，
        # 同一时刻只出一支（来源由皮肤设置决定，见 media_libraries.render_libraries）。
        from lib import media_libraries

        media_libraries.render_libraries(HANDLE, BASE_URL, req)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=True, cacheToDisc=False)
        return

    if req.action == "rating":
        # M2：写豆瓣评分窗口属性。
        from lib import douban

        douban.run_action(req)
        kodi.end_directory(HANDLE)
        return

    if req.action == "techflags":
        # 详情页：从 Emby 读 HDR 类型（含 HDR Vivid），写窗口属性给皮肤。
        from lib import techflags

        techflags.run_action(req)
        kodi.end_directory(HANDLE)
        return

    if req.action == "test_connection":
        from lib import config, emby

        server = config.find_server(config.read_settings().get("server_id", ""))
        if server is None:
            xbmcgui.Dialog().notification(
                ADDON.getAddonInfo("name"), i18n.t(32021),
                xbmcgui.NOTIFICATION_WARNING, 4000
            )
        else:
            ok, detail = emby.test_connection(server)
            message = i18n.t(32047, detail) if ok else i18n.t(32048, detail)
            xbmcgui.Dialog().notification(
                ADDON.getAddonInfo("name"), message,
                xbmcgui.NOTIFICATION_INFO if ok else xbmcgui.NOTIFICATION_WARNING, 4000
            )
        kodi.end_directory(HANDLE)
        return

    if req.action in ("file_resume_clean", "file_resume_clear", "file_resume_status"):
        from lib import file_resume

        file_resume.maintenance_action(req.action)
        kodi.end_directory(HANDLE)
        return

    if req.action == "library_icons_sync":
        from lib import library_icons

        library_icons.run_action()
        kodi.end_directory(HANDLE)
        return

    if req.action == "actor_info":
        # 详情页演员头像下键：名字由皮肤用 $ESCINFO 作为 query 参数直接传入，
        # helper 从 Emby 取简介/生日/头像/作品，写回属性并打开皮肤窗口。
        from lib import actor_info

        actor_info.run(req)
        kodi.end_directory(HANDLE)
        return

    if req.action == "settings_snapshot":
        from lib import skin_bridge

        skin_bridge.snapshot()
        return

    if req.action == "toggle_setting":
        from lib import skin_bridge

        skin_bridge.toggle(req.key)
        return

    if req.action == "video_item_action":
        from lib import video_action

        video_action.run_action()
        kodi.end_directory(HANDLE)
        return

    if req.action == "clear_cache":
        from lib import cache

        removed = cache.clear()
        log.info("cache cleared: %d files" % removed)
        xbmcgui.Dialog().notification(
            ADDON.getAddonInfo("name"), i18n.t(32028), xbmcgui.NOTIFICATION_INFO, 3000
        )
        kodi.end_directory(HANDLE)
        return

    # 无参数 / 无法识别：给出人话提示，不要静默什么都不做。
    xbmcgui.Dialog().ok(ADDON.getAddonInfo("name"), i18n.t(32020))
    kodi.end_directory(HANDLE)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - 任何异常都不能把 Kodi 弹框炸出来
        log.error("unhandled: %s" % exc)
        # 目录模式下必须收尾，否则界面卡在加载状态
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=False, cacheToDisc=False)
            except Exception:  # noqa: BLE001
                pass

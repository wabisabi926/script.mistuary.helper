# -*- coding: utf-8 -*-
"""按 Kodi 原生「默认选择动作 / 默认播放操作」执行当前视频条目。"""

from __future__ import annotations

import json

from lib import log

SELECT_SETTING = "myvideos.selectaction"
PLAY_SETTING = "myvideos.playaction"
SELECT_CHOOSE = 0
SELECT_PLAY = 8
SELECT_INFO = 3
SELECT_QUEUE = 7
PLAY_ASK = 1
PLAY_RESUME = 2
PLAY_START = 4
HOME_PATH_PROPERTY = "Mistuary.VideoAction.Path"
HOME_DBID_PROPERTY = "Mistuary.VideoAction.DBID"
HOME_CANCEL_PROPERTY = "Mistuary.VideoAction.Cancel"


def _jsonrpc(method: str, params=None) -> dict:
    try:
        import xbmc

        payload = {"jsonrpc": "2.0", "id": 1, "method": method,
                   "params": params or {}}
        return json.loads(xbmc.executeJSONRPC(json.dumps(payload))) or {}
    except Exception:  # noqa: BLE001
        return {}


def _setting_int(name: str, default: int) -> int:
    value = _jsonrpc("Settings.GetSettingValue", {"setting": name})
    try:
        return int(value.get("result", {}).get("value"))
    except (TypeError, ValueError):
        return default


def resolve_action(select_action: int, play_action: int):
    if select_action == SELECT_INFO:
        return "info", ""
    if select_action == SELECT_QUEUE:
        return "queue", ""
    if select_action == SELECT_CHOOSE:
        return "choose", ""
    if play_action == PLAY_START:
        return "play", "start"
    if play_action == PLAY_RESUME:
        return "play", "resume"
    return "play", "ask"


def choose_action(index: int) -> str:
    return {0: "play", 1: "info", 2: "queue"}.get(index, "")


def _choose() -> str:
    import xbmc
    import xbmcgui

    labels = [xbmc.getLocalizedString(208),
              xbmc.getLocalizedString(22081),
              xbmc.getLocalizedString(13347)]
    index = xbmcgui.Dialog().select(xbmc.getLocalizedString(22079), labels)
    log.info("video action choose index=%d" % index)
    return choose_action(index)


def _current_path() -> str:
    try:
        import xbmc
        import xbmcgui

        path = xbmcgui.Window(10000).getProperty(HOME_PATH_PROPERTY)
        if path:
            return path
        return (xbmc.getInfoLabel("ListItem.Path")
                or xbmc.getInfoLabel("ListItem.FolderPath")
                or xbmc.getInfoLabel("ListItem.FilenameAndPath"))
    except Exception:  # noqa: BLE001
        return ""


def _current_dbid() -> int:
    try:
        import xbmc
        import xbmcgui

        value = xbmcgui.Window(10000).getProperty(HOME_DBID_PROPERTY)
        if value:
            return int(value)
        if xbmc.getInfoLabel("ListItem.DBType") == "tvshow":
            return int(xbmc.getInfoLabel("ListItem.DBID") or 0)
    except (TypeError, ValueError):
        pass
    except Exception:  # noqa: BLE001
        pass
    return 0


def _current_cancelled() -> bool:
    try:
        import xbmcgui

        return xbmcgui.Window(10000).getProperty(HOME_CANCEL_PROPERTY) == "true"
    except Exception:  # noqa: BLE001
        return False


def _show_info() -> None:
    _jsonrpc("Input.ExecuteAction", {"action": "info"})


def _open() -> bool:
    _jsonrpc("Input.ExecuteAction", {"action": "play"})
    return True


def run_action() -> bool:
    """按 Kodi 原生选择动作执行；续播策略与询问框交给 Kodi/E4K。"""
    try:
        import xbmc
        import xbmcgui

        path = _current_path()
        if not path:
            xbmc.executebuiltin("Action(Info)")
            return False
        log.info("video action path: scheme=%s dbid=%d"
                 % (path.split(":", 1)[0], _current_dbid()))
        if _current_cancelled():
            log.info("video action cancelled before start")
            return False

        select_action = _setting_int(SELECT_SETTING, SELECT_PLAY)
        play_action = _setting_int(PLAY_SETTING, PLAY_ASK)
        action, mode = resolve_action(select_action, play_action)
        consented = False
        if action == "choose":
            choice = _choose()
            if choice == "play":
                action, mode = resolve_action(SELECT_PLAY, play_action)
                consented = True
            elif choice == "info":
                action = "info"
            elif choice == "queue":
                action = "queue"
            else:
                return True

        if action == "info":
            _show_info()
        elif action == "queue":
            _jsonrpc("Playlist.Add", {"playlistid": 1, "item": {"file": path}})
        else:
            if not consented:
                if not xbmc.getCondVisibility("Window.IsActive(home)") or _current_cancelled():
                    log.info("video action cancelled: home inactive or cancelled")
                    return False
                xbmc.sleep(250)
                if not xbmc.getCondVisibility("Window.IsActive(home)") or _current_cancelled():
                    log.info("video action cancelled: home inactive or cancelled")
                    return False
            _open()
        log.info("video action: %s/%s" % (action, mode))
        return True
    except Exception as exc:  # noqa: BLE001
        log.error("video action failed: %s" % exc)
        try:
            import xbmc

            xbmc.executebuiltin("Action(Info)")
        except Exception:  # noqa: BLE001
            pass
        return False

# -*- coding: utf-8 -*-
"""演员信息：从 Emby 取生平 / 生日 / 头像 / 参演作品，写进 Window(home) 属性给皮肤画窗口。

数据源（实测 Emby 4.10 / 2026-12-14）：
    搜索：/emby/Persons?searchTerm=..&Limit=..
    详情：/Users/{UserId}/Items/{Id}          ← 必须用这条，/emby/Items/{id} 是 404
    作品：/emby/Items?PersonIds={Id}&Limit=..
    头像：/Items/{Id}/Images/Primary?tag=..

不依赖 TMDB —— 用户机器连不上 api.themoviedb.org，Emby 在内网可达。
查询/组装函数是纯逻辑（不 import xbmc），可脱离 Kodi 单测；只有 run() 碰 Kodi。
"""

from __future__ import annotations

from lib import config, http, log, kodi

# 窗口属性前缀：皮肤 Custom_XXXX_ActorInfo.xml 读这些
PROP = "Mistuary.ActorInfo."

PERSON_LIMIT = 8
CREDIT_LIMIT = 20
FIELDS = "Overview,PremiereDate,EndOfLifeDate,ProductionLocality,ImageTags"


def _headers(server) -> dict:
    return {"X-Emby-Token": server.token}


def search_persons(server, name: str, limit: int = PERSON_LIMIT) -> list[dict]:
    """按名字搜 Emby 演员，返回 [{id,name}]；失败返回空列表，不抛异常。"""
    if not server or not server.usable or not name.strip():
        return []
    url = http.build_url(server.base_url, "emby/Persons", {
        "searchTerm": name.strip(),
        "Limit": limit,
        "UserId": server.user_id,
    })
    payload, resp = http.get_json(url, headers=_headers(server))
    if payload is None:
        log.debug("actor search failed: %s" % (resp.error,))
        return []
    items = payload.get("Items") or []
    return [
        {"id": str(item.get("Id") or ""), "name": item.get("Name") or ""}
        for item in items if item.get("Id")
    ]


def person_detail(server, person_id: str) -> dict:
    """取演员详情。返回规范化字典；失败返回空字典。"""
    if not server or not server.usable or not person_id:
        return {}
    url = http.build_url(
        server.base_url,
        "Users/%s/Items/%s" % (server.user_id, person_id),
        {"Fields": FIELDS},
    )
    payload, resp = http.get_json(url, headers=_headers(server))
    if payload is None:
        log.debug("actor detail failed: %s" % (resp.error,))
        return {}
    return {
        "id": str(payload.get("Id") or person_id),
        "name": payload.get("Name") or "",
        "overview": payload.get("Overview") or "",
        "premiere": (payload.get("PremiereDate") or "")[:10],  # YYYY-MM-DD
        "end_of_life": (payload.get("EndOfLifeDate") or "")[:10],
        "birthplace": payload.get("ProductionLocality") or "",
        "thumb_tag": (payload.get("ImageTags") or {}).get("Primary") or "",
    }


def person_credits(server, person_id: str, limit: int = CREDIT_LIMIT) -> list[dict]:
    """取参演作品，返回 [{id,name,year,type,thumb_tag}]；失败返回空列表。"""
    if not server or not server.usable or not person_id:
        return []
    url = http.build_url(server.base_url, "emby/Items", {
        "PersonIds": person_id,
        "UserId": server.user_id,
        "Limit": limit,
        "Fields": "ProductionYear,ImageTags",
        "ImageTypeLimit": 1,
        "EnableImageTypes": "Primary",
        "SortBy": "ProductionYear",
        "SortOrder": "Descending",
        # 不加 Recursive 时 Emby 会返回根目录的媒体库文件夹（华语电影/国产剧…），
        # 不是演员作品。实测 2026-12-14：淳于珊珊 24906 加 Recursive 后才是
        # 《杯雪·一战成名》《战狼2》两部真实条目。
        "Recursive": "true",
        # 只取电影/剧集，避免把单集也铺成作品列表。
        "IncludeItemTypes": "Movie,Series",
    })
    payload, resp = http.get_json(url, headers=_headers(server))
    if payload is None:
        log.debug("actor credits failed: %s" % (resp.error,))
        return []
    out = []
    for item in payload.get("Items") or []:
        item_id = str(item.get("Id") or "")
        if not item_id:
            continue
        out.append({
            "id": item_id,
            "name": item.get("Name") or "",
            "year": str(item.get("ProductionYear") or ""),
            "type": item.get("Type") or "",
            "thumb_tag": (item.get("ImageTags") or {}).get("Primary") or "",
        })
    return out


def image_url(server, item_id: str, tag: str, width: int = 400) -> str:
    """Emby 头像 / 海报 URL（带 token，皮肤 texture 可直接用）。"""
    if not server or not server.usable or not item_id or not tag:
        return ""
    return "%s/Items/%s/Images/Primary?tag=%s&maxWidth=%d&quality=90&api_key=%s" % (
        server.base_url, item_id, tag, width, server.token,
    )


def build_birth_line(detail: dict) -> str:
    """生日行：有出生地才加分隔符，避免出现「1988-12-28:」这种空冒号。"""
    birth = detail.get("premiere", "")
    death = detail.get("end_of_life", "")
    place = detail.get("birthplace", "")
    if birth and death:
        life = "%s – %s" % (birth, death)
    else:
        life = birth or death
    if life and place:
        return "%s · %s" % (life, place)
    return life or place


def build_properties(detail: dict, credits: list, server=None) -> dict:
    """把详情+作品组装成窗口属性字典（纯函数，便于单测）。"""
    props = {
        PROP + "Status": "ok" if detail else "empty",
        PROP + "Name": detail.get("name", ""),
        PROP + "Bio": detail.get("overview", ""),
        PROP + "Birthday": detail.get("premiere", ""),
        PROP + "Deathday": detail.get("end_of_life", ""),
        PROP + "Birthplace": detail.get("birthplace", ""),
        PROP + "BirthLine": build_birth_line(detail),
        PROP + "Count": str(len(credits)),
    }
    thumb = image_url(server, detail.get("id", ""), detail.get("thumb_tag", ""), 400)
    props[PROP + "Thumb"] = thumb
    # 作品：每项拼成 "id|name|year|type|thumburl"，皮肤用 Container 或直接 label 都可
    rows = []
    for item in credits:
        art = image_url(server, item["id"], item.get("thumb_tag", ""), 300)
        rows.append("|".join((
            item["id"], item.get("name", ""), item.get("year", ""),
            item.get("type", ""), art,
        )))
    props[PROP + "Credits"] = ";;".join(rows)
    # 纯文本展示用：窗口是双栏，每栏 4 行，共 8 部「年份 名字」。
    # 不做可点击项，避免造不存在的 plugin mode。
    lines = [
        "%s %s" % (c.get("year", ""), c.get("name", ""))
        for c in credits[:8]
    ]
    props[PROP + "CreditsText"] = "\n".join(lines[:4])
    props[PROP + "CreditsTextRight"] = "\n".join(lines[4:8])
    return props


def run(req) -> bool:
    """Kodi 入口：从 RunScript 的 query 参数读演员名 → Emby 查询 → 写回属性 → 开窗。

    皮肤写的是 `RunScript(...,action=actor_info,query=$ESCINFO[...])`：
    $ESCINFO 保证名字里的逗号/引号仍是一个参数，router.parse() 会把 query
    放到最后整段取值（中文不需要解码）。
    返回 True 表示已发出开窗动作；失败时写 Status 属性让皮肤提示，不弹框。
    """
    name = (getattr(req, "query", "") or "").strip()
    if not name:
        kodi.set_home_property(PROP + "Status", "noquery")
        return False

    server = None
    try:
        servers = config.load_servers()
        server = servers[0] if servers else None
    except Exception as exc:  # noqa: BLE001
        log.error("actor_info: load servers failed: %s" % exc)

    if server is None or not server.usable:
        kodi.set_home_property(PROP + "Status", "noserver")
        return False

    persons = search_persons(server, name)
    if not persons:
        kodi.set_home_property(PROP + "Status", "notfound")
        return False

    # 多个同名：全部写入候选属性，窗口可让玩家选择；先展示第一个
    if len(persons) > 1:
        choices = ";;".join("%s|%s" % (p["id"], p["name"]) for p in persons)
        kodi.set_home_property(PROP + "Candidates", choices)
    else:
        kodi.clear_home_property(PROP + "Candidates")

    person = persons[0]
    detail = person_detail(server, person["id"])
    if not detail:
        kodi.set_home_property(PROP + "Status", "nodetail")
        return False
    # 以 Emby 返回的规范名字为准
    detail.setdefault("name", person["name"])

    credits = person_credits(server, person["id"])
    for key, value in build_properties(detail, credits, server).items():
        kodi.set_home_property(key, value)

    import xbmc

    xbmc.executebuiltin("ActivateWindow(1117)")
    return True

# -*- coding: utf-8 -*-
"""媒体库目录项测试（Emby 库节点 / 本地视频源）。

不碰 Kodi/Emby：sources.xml、library/video 节点用临时目录喂，JSON-RPC 走
mock `_jsonrpc`，ListItem / xbmcplugin 用 fake。
"""

import json
import os
import sys
import tempfile
import types
import unittest
import urllib.parse
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import library_icons, media_libraries  # noqa: E402

SOURCES = """<?xml version="1.0" encoding="UTF-8"?>
<sources>
  <video>
    <source><name>电影</name><path pathversion="1">D:\\Movies\\</path></source>
    <source><name>剧集</name><path pathversion="1">D:\\TV\\</path><thumbnail>D:\\tv.png</thumbnail></source>
    <source><name>emby-for-kodi-next-gen-addon-video</name><path pathversion="1">http://127.0.0.1:57342/</path></source>
    <source><name>改名过的 E4K</name><path pathversion="1">/emby_addon_mode/</path></source>
  </video>
  <music>
    <source><name>音乐</name><path pathversion="1">D:\\Music\\</path></source>
  </music>
</sources>
"""


class ParseSourcesTest(unittest.TestCase):
    def test_keeps_only_local_video_sources(self):
        items = media_libraries.parse_sources(SOURCES)
        self.assertEqual([item["name"] for item in items], ["电影", "剧集"])
        self.assertEqual(items[0]["paths"], ["D:\\Movies\\"])
        self.assertEqual(items[1]["thumb"], "D:\\tv.png")

    def test_reads_all_paths_and_thumbnail(self):
        """Kodi 支持一个源多个 <path>，缩略图节点是 <thumbnail>。"""
        xml = """<sources><video>
          <source><name>家庭影院</name>
            <path pathversion="1">D:\\Movies\\</path>
            <path pathversion="1">E:\\Kids\\</path>
            <thumbnail>D:\\cover.png</thumbnail>
          </source>
        </video></sources>"""
        items = media_libraries.parse_sources(xml)
        self.assertEqual(items[0]["paths"], ["D:\\Movies\\", "E:\\Kids\\"])
        self.assertEqual(items[0]["thumb"], "D:\\cover.png")

    def test_legacy_thumb_element_still_works(self):
        xml = """<sources><video>
          <source><name>旧</name><path pathversion="1">D:\\Old\\</path>
          <thumb>D:\\old.png</thumb></source>
        </video></sources>"""
        self.assertEqual(media_libraries.parse_sources(xml)[0]["thumb"], "D:\\old.png")

    def test_plugin_sources_are_excluded(self):
        xml = """<sources><video>
          <source><name>插件</name><path pathversion="1">plugin://plugin.video.foo/</path></source>
          <source><name>本地</name><path pathversion="1">D:\\Local\\</path></source>
        </video></sources>"""
        self.assertEqual([i["name"] for i in media_libraries.parse_sources(xml)], ["本地"])

    def test_webdav_http_source_is_kept(self):
        """只按 E4K 标记过滤，不按协议过滤：WebDAV 库就是 http(s) 路径。"""
        xml = """<sources><video>
          <source><name>WebDAV</name><path pathversion="1">https://nas.example/media/</path></source>
          <source><name>dav</name><path pathversion="1">dav://nas/media/</path></source>
        </video></sources>"""
        self.assertEqual([item["name"] for item in media_libraries.parse_sources(xml)],
                         ["WebDAV", "dav"])

    def test_source_without_name_or_path_is_skipped(self):
        xml = """<sources><video>
          <source><name>无路径</name></source>
          <source><path>/tmp/movies</path></source>
        </video></sources>"""
        self.assertEqual(media_libraries.parse_sources(xml), [])

    def test_broken_xml_returns_empty(self):
        self.assertEqual(media_libraries.parse_sources("<sources><video>"), [])

    def test_local_sources_reads_profile_file(self):
        with tempfile.TemporaryDirectory() as profile:
            with open(os.path.join(profile, "sources.xml"), "w", encoding="utf-8") as handle:
                handle.write(SOURCES)
            items = media_libraries.local_sources(profile)
        self.assertEqual([item["name"] for item in items], ["电影", "剧集"])

    def test_missing_sources_file_is_empty(self):
        with tempfile.TemporaryDirectory() as profile:
            self.assertEqual(media_libraries.local_sources(profile), [])


class LocalRulesTest(unittest.TestCase):
    def test_dir_prefix_adds_separator(self):
        self.assertEqual(media_libraries._dir_prefix("D:\\Movies"), "D:\\Movies\\")
        self.assertEqual(media_libraries._dir_prefix("D:\\Movies\\"), "D:\\Movies\\")
        self.assertEqual(media_libraries._dir_prefix("smb://nas/media"), "smb://nas/media/")
        self.assertEqual(media_libraries._dir_prefix("/media/tv/"), "/media/tv/")
        self.assertEqual(media_libraries._dir_prefix(""), "")

    def test_movies_rules_are_or_of_path_prefixes(self):
        rules = media_libraries._local_rules("movies", ["D:\\Movies", "E:\\Kids\\"])
        self.assertEqual(rules, {"or": [
            {"field": "path", "operator": "startswith", "value": "D:\\Movies\\"},
            {"field": "path", "operator": "startswith", "value": "E:\\Kids\\"},
        ]})

    def test_tvshows_rules_add_numepisodes(self):
        rules = media_libraries._local_rules("tvshows", ["D:\\TV"])
        self.assertEqual(rules["and"][0], {"or": [
            {"field": "path", "operator": "startswith", "value": "D:\\TV\\"}]})
        self.assertEqual(rules["and"][1], {"field": "numepisodes",
                                           "operator": "greaterthan", "value": "0"})

    def test_xsp_url_roundtrips(self):
        rules = media_libraries._local_rules("movies", ["D:\\Movies\\"])
        url = media_libraries._xsp_url("movies", rules)
        self.assertTrue(url.startswith("videodb://movies/titles/?xsp="))
        decoded = json.loads(urllib.parse.unquote(url.split("?xsp=", 1)[1]))
        self.assertEqual(decoded, {"type": "movies", "rules": rules})


class FakeListItem(object):
    def __init__(self, label, offscreen=False):
        self.label = label
        self.offscreen = offscreen
        self.art = {}
        self.properties = {}

    def setArt(self, art):
        self.art.update(art)

    def setProperty(self, key, value):
        self.properties[key] = value


class FakePlugin(object):
    def __init__(self):
        self.content = ""
        self.items = []

    def setContent(self, handle, content):
        self.content = content

    def addDirectoryItem(self, handle, path, item, isFolder=False):
        self.items.append((path, item, isFolder))


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class EmbyLibrariesTest(unittest.TestCase):
    """E4K 生成的库节点目录 → 媒体库目录项（不联网、不读 Emby API）。"""

    def _write_node(self, profile, dirname, label, tag=None, content="movies",
                    order=None, icon="image://cover"):
        folder = os.path.join(profile, "library", "video", dirname)
        order_attr = ' embyvieworder="%s"' % order if order is not None else ""
        index = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
                 '<node order="0"%s>\n'
                 '    <label>%s</label>\n'
                 '    <icon>%s</icon>\n'
                 '</node>' % (order_attr, label, icon))
        _write(os.path.join(folder, "index.xml"), index)
        if tag is not None:
            all_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
                       '<node order="29" type="filter">\n'
                       '    <label>%s</label>\n'
                       '    <icon>DefaultMovies.png</icon>\n'
                       '    <content>%s</content>\n'
                       '    <rule field="tag" operator="is">%s</rule>\n'
                       '</node>' % (label, content, tag))
            _write(os.path.join(folder, "all.xml"), all_xml)
        return folder

    def _tags(self, mapping):
        """mock 用的 GetTags 返回：{type: {label: tagid}}。"""
        def rpc(method, params):
            if method != "VideoLibrary.GetTags":
                return None
            table = mapping.get(params.get("type")) or {}
            return {"tags": [{"label": k, "tagid": v} for k, v in table.items()]}
        return rpc

    def test_uses_all_xml_label_and_tagid_link_sorted_by_view_order(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_外语电影", "EMBY: 外语电影 (movies)",
                             tag="外语电影", order=2)
            self._write_node(profile, "emby_movies_华语电影", "EMBY: 华语电影 (movies)",
                             tag="华语电影", order=1)
            self._write_node(profile, "emby_tvshows_国产剧", "EMBY: 国产剧 (tvshows)",
                             tag="国产剧", content="tvshows", order=4)
            rpc = self._tags({"movie": {"华语电影": 1, "外语电影": 3}})
            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc), \
                    mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual([i["name"] for i in items], ["华语电影", "外语电影"])
        self.assertEqual(items[0]["path"], "videodb://movies/titles/?tagid=1")
        self.assertEqual(items[1]["path"], "videodb://movies/titles/?tagid=3")
        self.assertEqual(items[0]["source"], "emby")
        self.assertEqual(items[0]["thumb"], "image://cover")

    def test_mixed_label_cleaned_via_all_xml(self):
        """mixed 库 index.xml label 是 `EMBY: 名称 (movies) (movies)`，all.xml 是 `名称 (movies)`。"""
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_家庭收藏", "EMBY: 家庭收藏 (movies) (movies)",
                             tag="家庭收藏", order=1)
            rpc = self._tags({"movie": {"家庭收藏": 7}})
            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc), \
                    mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual([i["name"] for i in items], ["家庭收藏"])
        self.assertEqual(items[0]["path"], "videodb://movies/titles/?tagid=7")

    def test_empty_library_tag_missing_from_gettags_is_skipped(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_有内容", "EMBY: 有内容 (movies)",
                             tag="有内容", order=1)
            self._write_node(profile, "emby_movies_空库", "EMBY: 空库 (movies)",
                             tag="空库", order=2)
            rpc = self._tags({"movie": {"有内容": 2}})
            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc), \
                    mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual([i["name"] for i in items], ["有内容"])

    def test_jsonrpc_unavailable_falls_back_to_library_node(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_华语电影", "EMBY: 华语电影 (movies)",
                             tag="华语电影", order=1)
            with mock.patch.object(media_libraries, "_jsonrpc", return_value=None), \
                    mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual(items[0]["path"], "library://video/emby_movies_华语电影/all.xml")

    def test_default_icon_falls_back_to_synced_cover(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_华语电影", "EMBY: 华语电影 (movies)",
                             tag="华语电影", order=1, icon="DefaultMovies.png")
            cover = os.path.join(profile, "华语电影.png")
            with open(cover, "wb") as handle:
                handle.write(b"PNG")
            rpc = self._tags({"movie": {"华语电影": 1}})
            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc), \
                    mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual(items[0]["thumb"].replace("\\", "/"), cover.replace("\\", "/"))

    def test_tvshows_only_lists_tvshow_nodes(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_华语电影", "EMBY: 华语电影 (movies)",
                             tag="华语电影", order=1)
            self._write_node(profile, "emby_tvshows_国产剧", "EMBY: 国产剧 (tvshows)",
                             tag="国产剧", content="tvshows", order=2)
            rpc = self._tags({"tvshow": {"国产剧": 5}})
            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc), \
                    mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "tvshows")
        self.assertEqual([i["name"] for i in items], ["国产剧"])
        self.assertEqual(items[0]["path"], "videodb://tvshows/titles/?tagid=5")

    def test_missing_order_sorts_last(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_乙", "EMBY: 乙 (movies)", tag="乙", order=None)
            self._write_node(profile, "emby_movies_甲", "EMBY: 甲 (movies)", tag="甲", order=5)
            rpc = self._tags({"movie": {"甲": 1, "乙": 2}})
            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc), \
                    mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual([i["name"] for i in items], ["甲", "乙"])

    def test_ignores_broken_or_missing_nodes(self):
        with tempfile.TemporaryDirectory() as profile:
            os.makedirs(os.path.join(profile, "library", "video", "emby_movies_坏节点"))
            with mock.patch.object(media_libraries, "_jsonrpc", return_value=None):
                self.assertEqual(media_libraries.emby_libraries(profile, "movies"), [])
                self.assertEqual(media_libraries.emby_libraries(profile, "tvshows"), [])
                self.assertEqual(media_libraries.emby_libraries(profile, "music"), [])
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(media_libraries.emby_libraries(empty, "movies"), [])


class LocalLibrariesTest(unittest.TestCase):
    def _profile(self, tmp, sources_xml):
        _write(os.path.join(tmp, "sources.xml"), sources_xml)
        return tmp

    def test_lists_source_with_content_and_builds_xsp_link(self):
        sources = """<sources><video>
          <source><name>家庭影院</name>
            <path pathversion="1">D:\\Movies\\</path>
            <path pathversion="1">E:\\Kids\\</path>
            <thumbnail>D:\\cover.png</thumbnail>
          </source>
        </video></sources>"""
        with tempfile.TemporaryDirectory() as profile:
            self._profile(profile, sources)
            calls = []

            def rpc(method, params):
                calls.append((method, params))
                return {"movies": [{"movieid": 1}]}

            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc):
                items = media_libraries.local_libraries(profile, "movies")
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["name"], "家庭影院")
        self.assertEqual(item["source"], "local")
        self.assertEqual(item["thumb"], "D:\\cover.png")
        self.assertTrue(item["path"].startswith("videodb://movies/titles/?xsp="))
        decoded = json.loads(urllib.parse.unquote(item["path"].split("?xsp=", 1)[1]))
        self.assertEqual(decoded["type"], "movies")
        self.assertEqual(decoded["rules"], {"or": [
            {"field": "path", "operator": "startswith", "value": "D:\\Movies\\"},
            {"field": "path", "operator": "startswith", "value": "E:\\Kids\\"},
        ]})
        self.assertEqual(calls[0][0], "VideoLibrary.GetMovies")
        self.assertEqual(calls[0][1]["limits"], {"start": 0, "end": 1})

    def test_tvshows_require_episodes_and_use_gettvshows(self):
        sources = """<sources><video>
          <source><name>剧集库</name><path pathversion="1">D:\\TV\\</path></source>
        </video></sources>"""
        with tempfile.TemporaryDirectory() as profile:
            self._profile(profile, sources)
            calls = []

            def rpc(method, params):
                calls.append((method, params))
                return {"tvshows": [{"tvshowid": 1}]}

            with mock.patch.object(media_libraries, "_jsonrpc", side_effect=rpc):
                items = media_libraries.local_libraries(profile, "tvshows")
        self.assertEqual(len(items), 1)
        self.assertEqual(calls[0][0], "VideoLibrary.GetTVShows")
        decoded = json.loads(urllib.parse.unquote(items[0]["path"].split("?xsp=", 1)[1]))
        self.assertEqual(decoded["rules"]["and"][1],
                         {"field": "numepisodes", "operator": "greaterthan", "value": "0"})

    def test_empty_source_is_skipped(self):
        sources = """<sources><video>
          <source><name>空源</name><path pathversion="1">D:\\Empty\\</path></source>
        </video></sources>"""
        with tempfile.TemporaryDirectory() as profile:
            self._profile(profile, sources)
            with mock.patch.object(media_libraries, "_jsonrpc",
                                   return_value={"movies": []}):
                items = media_libraries.local_libraries(profile, "movies")
        self.assertEqual(items, [])

    def test_jsonrpc_unavailable_keeps_card(self):
        sources = """<sources><video>
          <source><name>电影</name><path pathversion="1">D:\\Movies\\</path></source>
        </video></sources>"""
        with tempfile.TemporaryDirectory() as profile:
            self._profile(profile, sources)
            with mock.patch.object(media_libraries, "_jsonrpc", return_value=None):
                items = media_libraries.local_libraries(profile, "movies")
        self.assertEqual([i["name"] for i in items], ["电影"])


class SkinSourceTest(unittest.TestCase):
    def _settings(self, profile, **values):
        body = "".join('<setting id="%s" type="bool">%s</setting>' % (k, v)
                       for k, v in values.items())
        _write(os.path.join(profile, "addon_data", "skin.mistuary", "settings.xml"),
               "<settings>%s</settings>" % body)

    def test_defaults_to_auto_without_file(self):
        with tempfile.TemporaryDirectory() as profile:
            self.assertEqual(media_libraries.skin_library_source(profile), "auto")

    def test_reads_emby_and_local_flags(self):
        with tempfile.TemporaryDirectory() as profile:
            self._settings(profile, nara_libsrc_emby="true", nara_libsrc_local="false")
            self.assertEqual(media_libraries.skin_library_source(profile), "emby")
        with tempfile.TemporaryDirectory() as profile:
            self._settings(profile, nara_libsrc_emby="false", nara_libsrc_local="true")
            self.assertEqual(media_libraries.skin_library_source(profile), "local")
        with tempfile.TemporaryDirectory() as profile:
            self._settings(profile, nara_libsrc_emby="true", nara_libsrc_local="true")
            self.assertEqual(media_libraries.skin_library_source(profile), "local")


class RenderLibrariesTest(unittest.TestCase):
    def _render(self, req, emby=(), local=(), skin="auto"):
        plugin = FakePlugin()
        fake_modules = {
            "xbmcgui": types.SimpleNamespace(ListItem=FakeListItem),
            "xbmcplugin": plugin,
        }
        with mock.patch.dict(sys.modules, fake_modules), \
                mock.patch.object(media_libraries, "emby_libraries", return_value=list(emby)), \
                mock.patch.object(media_libraries, "local_libraries", return_value=list(local)), \
                mock.patch.object(media_libraries, "skin_library_source", return_value=skin):
            media_libraries.render_libraries(12, "plugin://helper/", req)
        return plugin

    EMBY = [{"name": "华语电影", "source": "emby",
             "path": "videodb://movies/titles/?tagid=1", "thumb": "image://cover"}]
    LOCAL = [{"name": "电影", "source": "local",
              "path": "videodb://movies/titles/?xsp=abc", "thumb": ""}]

    def test_auto_prefers_emby_and_falls_back_to_local(self):
        plugin = self._render(mock.Mock(type="movies", source="auto"), emby=self.EMBY, local=self.LOCAL)
        self.assertEqual([p for p, _, _ in plugin.items], [self.EMBY[0]["path"]])
        plugin = self._render(mock.Mock(type="movies", source="auto"), emby=[], local=self.LOCAL)
        self.assertEqual([p for p, _, _ in plugin.items], [self.LOCAL[0]["path"]])

    def test_explicit_emby_without_nodes_does_not_fall_back(self):
        plugin = self._render(mock.Mock(type="movies", source="emby"), emby=[], local=self.LOCAL)
        self.assertEqual(plugin.items, [])

    def test_local_ignores_emby_nodes(self):
        plugin = self._render(mock.Mock(type="movies", source="local"), emby=self.EMBY, local=self.LOCAL)
        self.assertEqual([p for p, _, _ in plugin.items], [self.LOCAL[0]["path"]])

    def test_missing_source_reads_skin_setting(self):
        plugin = self._render(mock.Mock(type="movies"), emby=self.EMBY, local=self.LOCAL, skin="local")
        self.assertEqual([p for p, _, _ in plugin.items], [self.LOCAL[0]["path"]])
        plugin = self._render(mock.Mock(type="movies"), emby=self.EMBY, local=self.LOCAL, skin="auto")
        self.assertEqual([p for p, _, _ in plugin.items], [self.EMBY[0]["path"]])

    def test_sets_properties_and_art(self):
        plugin = self._render(mock.Mock(type="movies", source="auto"), emby=self.EMBY, local=self.LOCAL)
        path, item, is_folder = plugin.items[0]
        self.assertTrue(is_folder)
        self.assertEqual(plugin.content, "videos")
        self.assertEqual(item.properties.get("library.source"), "emby")
        self.assertEqual(item.properties.get("library.art"), "true")
        self.assertEqual(item.art.get("thumb"), "image://cover")

    def test_no_thumb_no_art_property(self):
        plugin = self._render(mock.Mock(type="movies", source="local"), emby=[], local=self.LOCAL)
        _, item, _ = plugin.items[0]
        self.assertEqual(item.properties.get("library.source"), "local")
        self.assertNotIn("library.art", item.properties)
        self.assertEqual(item.art, {})


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""本地 video source → 媒体库目录项测试。

不碰 Kodi/Emby：sources.xml 用字符串喂，ListItem / xbmcplugin 用 fake。
重点锁两件事：E4K 注入源必须过滤；目录项必须 isFolder=True。
"""

import os
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import library_icons, media_libraries  # noqa: E402

SOURCES = """<?xml version="1.0" encoding="UTF-8"?>
<sources>
  <video>
    <source><name>电影</name><path pathversion="1">D:\\Movies\\</path></source>
    <source><name>剧集</name><path pathversion="1">D:\\TV\\</path><thumb>D:\\tv.png</thumb></source>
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
        self.assertEqual(items[0]["path"], "D:\\Movies\\")
        self.assertEqual(items[1]["thumb"], "D:\\tv.png")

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


class FakeListItem(object):
    def __init__(self, label, offscreen=False):
        self.label = label
        self.offscreen = offscreen
        self.art = {}

    def setArt(self, art):
        self.art.update(art)


class FakePlugin(object):
    def __init__(self):
        self.content = ""
        self.items = []

    def setContent(self, handle, content):
        self.content = content

    def addDirectoryItem(self, handle, path, item, isFolder=False):
        self.items.append((path, item, isFolder))


class LibraryContentTest(unittest.TestCase):
    def _make_db(self, profile, version, rows):
        dbdir = os.path.join(profile, "Database")
        os.makedirs(dbdir, exist_ok=True)
        path = os.path.join(dbdir, "MyVideos%d.db" % version)
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE path (idPath INTEGER PRIMARY KEY, "
                    "strPath TEXT, strContent TEXT)")
        con.executemany("INSERT INTO path (strPath, strContent) VALUES (?, ?)", rows)
        con.commit()
        con.close()
        return path

    def test_normalizes_windows_and_trailing_slash(self):
        self.assertEqual(media_libraries.normalize_source_path("D:\\Movies\\"), "d:/movies")
        self.assertEqual(media_libraries.normalize_source_path("smb://NAS//Media/"),
                         "smb://nas/media")

    def test_reads_content_map_from_highest_db(self):
        with tempfile.TemporaryDirectory() as profile:
            self._make_db(profile, 149, [("D:/old", "movies")])
            self._make_db(profile, 150, [("D:/Movies", "movies"), ("D:/TV", "tvshows"),
                                         ("D:/sub", None)])
            rows = media_libraries.library_content_map(profile)
        self.assertEqual(rows, [("d:/movies", "movies"), ("d:/tv", "tvshows")])

    def test_missing_database_is_empty(self):
        with tempfile.TemporaryDirectory() as profile:
            self.assertEqual(media_libraries.library_content_map(profile), [])

    def test_classify_exact_and_parent(self):
        rows = [("d:/movies", "movies"), ("d:/tv", "tvshows")]
        self.assertEqual(media_libraries.classify_source("D:\\Movies\\", rows), {"movies"})
        self.assertEqual(media_libraries.classify_source("d:/movies/4K", rows), {"movies"})
        self.assertEqual(media_libraries.classify_source("d:/other", rows), set())

    def test_classify_shared_parent_lists_both(self):
        rows = [("/media/movies", "movies"), ("/media/tv", "tvshows")]
        self.assertEqual(media_libraries.classify_source("/media", rows),
                         {"movies", "tvshows"})

    def test_classify_prefers_longest_prefix(self):
        rows = [("smb://nas/media", "tvshows"), ("smb://nas/media/movies", "movies")]
        self.assertEqual(
            media_libraries.classify_source("smb://nas/media/movies", rows), {"movies"})

    def test_filter_sources_by_type(self):
        items = [{"name": "电影", "path": "D:/Movies", "thumb": ""},
                 {"name": "剧集", "path": "D:/TV", "thumb": ""},
                 {"name": "未设类型", "path": "D:/Other", "thumb": ""}]
        rows = [("d:/movies", "movies"), ("d:/tv", "tvshows")]
        self.assertEqual(
            [i["name"] for i in media_libraries.filter_sources(items, rows, "movies")],
            ["电影", "未设类型"])
        self.assertEqual(
            [i["name"] for i in media_libraries.filter_sources(items, rows, "tvshows")],
            ["剧集"])


class RenderLibrariesTest(unittest.TestCase):
    def test_renders_folders_with_optional_cover(self):
        plugin = FakePlugin()
        with tempfile.TemporaryDirectory() as icons:
            cover = os.path.join(icons, "电影.png")
            with open(cover, "wb") as handle:
                handle.write(b"PNG")
            fake_modules = {
                "xbmcgui": types.SimpleNamespace(ListItem=FakeListItem),
                "xbmcplugin": plugin,
            }
            with mock.patch.dict(sys.modules, fake_modules), \
                    mock.patch.object(media_libraries, "local_sources",
                                      return_value=[
                                          {"name": "电影", "path": "D:\\Movies\\", "thumb": ""},
                                          {"name": "剧集", "path": "D:\\TV\\", "thumb": "D:\\tv.png"},
                                      ]), \
                    mock.patch.object(media_libraries, "library_content_map", return_value=[]), \
                    mock.patch.object(library_icons, "icons_dir", return_value=icons):
                ok = media_libraries.render_libraries(12, "plugin://helper/", mock.Mock(type="movies"))

        self.assertTrue(ok)
        self.assertEqual(plugin.content, "videos")
        self.assertEqual(len(plugin.items), 2)
        self.assertTrue(all(is_folder for _, _, is_folder in plugin.items))
        self.assertEqual(plugin.items[0][0], "D:\\Movies\\")
        self.assertEqual(plugin.items[0][1].art["thumb"].replace("\\", "/"), cover.replace("\\", "/"))
        self.assertEqual(plugin.items[1][1].art["thumb"], "D:\\tv.png")

    def test_render_filters_by_request_type(self):
        plugin = FakePlugin()
        fake_modules = {
            "xbmcgui": types.SimpleNamespace(ListItem=FakeListItem),
            "xbmcplugin": plugin,
        }
        sources = [{"name": "电影", "path": "D:/Movies", "thumb": ""},
                   {"name": "剧集", "path": "D:/TV", "thumb": ""}]
        rows = [("d:/movies", "movies"), ("d:/tv", "tvshows")]
        with mock.patch.dict(sys.modules, fake_modules), \
                mock.patch.object(media_libraries, "local_sources", return_value=sources), \
                mock.patch.object(media_libraries, "library_content_map", return_value=rows), \
                mock.patch.object(library_icons, "icons_dir", return_value=tempfile.gettempdir()):
            media_libraries.render_libraries(12, "plugin://helper/", mock.Mock(type="tvshows"))
        self.assertEqual([path for path, _, _ in plugin.items], ["D:/TV"])


class EmbyLibrariesTest(unittest.TestCase):
    """E4K 生成的库节点目录 → 媒体库目录项（不联网、不读 Emby API）。"""

    def _write_node(self, profile, dirname, label, order=None, icon="image://cover"):
        folder = os.path.join(profile, "library", "video", dirname)
        os.makedirs(folder, exist_ok=True)
        order_attr = ' embyvieworder="%s"' % order if order is not None else ""
        xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
               '<node order="0"%s>\n'
               '    <label>%s</label>\n'
               '    <icon>%s</icon>\n'
               '</node>' % (order_attr, label, icon))
        with open(os.path.join(folder, "index.xml"), "w", encoding="utf-8") as handle:
            handle.write(xml)
        return folder

    def test_reads_movies_nodes_sorted_by_view_order(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_外语电影", "EMBY: 外语电影 (movies)", order=2)
            self._write_node(profile, "emby_movies_华语电影", "EMBY: 华语电影 (movies)", order=1)
            self._write_node(profile, "emby_tvshows_国产剧", "EMBY: 国产剧 (tvshows)", order=4)
            with mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual([item["name"] for item in items], ["华语电影", "外语电影"])
        self.assertEqual(items[0]["path"], "library://video/emby_movies_华语电影/all.xml")
        self.assertEqual(items[0]["thumb"], "image://cover")

    def test_tvshows_only_lists_tvshow_nodes(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_华语电影", "EMBY: 华语电影 (movies)", order=1)
            self._write_node(profile, "emby_tvshows_国产剧", "EMBY: 国产剧 (tvshows)", order=2)
            with mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "tvshows")
        self.assertEqual([item["name"] for item in items], ["国产剧"])
        self.assertEqual(items[0]["path"], "library://video/emby_tvshows_国产剧/all.xml")

    def test_cleans_double_suffix_and_falls_back_to_dirname(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_混合", "EMBY: 混合 (movies) (movies)", order=1)
            self._write_node(profile, "emby_movies_无标签", "", order=2)
            with mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual([item["name"] for item in items], ["混合", "无标签"])

    def test_missing_order_sorts_last(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_乙", "EMBY: 乙 (movies)", order=None)
            self._write_node(profile, "emby_movies_甲", "EMBY: 甲 (movies)", order=5)
            with mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual([item["name"] for item in items], ["甲", "乙"])

    def test_uses_synced_cover_when_present(self):
        with tempfile.TemporaryDirectory() as profile:
            self._write_node(profile, "emby_movies_华语电影", "EMBY: 华语电影 (movies)", order=1)
            cover = os.path.join(profile, "华语电影.png")
            with open(cover, "wb") as handle:
                handle.write(b"PNG")
            with mock.patch.object(library_icons, "icons_dir", return_value=profile):
                items = media_libraries.emby_libraries(profile, "movies")
        self.assertEqual(items[0]["thumb"].replace("\\", "/"), cover.replace("\\", "/"))

    def test_ignores_broken_or_missing_nodes(self):
        with tempfile.TemporaryDirectory() as profile:
            os.makedirs(os.path.join(profile, "library", "video", "emby_movies_坏节点"))
            self.assertEqual(media_libraries.emby_libraries(profile, "movies"), [])
            self.assertEqual(media_libraries.emby_libraries(profile, "tvshows"), [])
            self.assertEqual(media_libraries.emby_libraries(profile, "music"), [])
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(media_libraries.emby_libraries(empty, "movies"), [])


class RenderLibrariesSourceTest(unittest.TestCase):
    def _render(self, req, emby=(), local=(), rows=()):
        plugin = FakePlugin()
        fake_modules = {
            "xbmcgui": types.SimpleNamespace(ListItem=FakeListItem),
            "xbmcplugin": plugin,
        }
        with mock.patch.dict(sys.modules, fake_modules), \
                mock.patch.object(media_libraries, "emby_libraries", return_value=list(emby)), \
                mock.patch.object(media_libraries, "local_sources", return_value=list(local)), \
                mock.patch.object(media_libraries, "library_content_map", return_value=list(rows)), \
                mock.patch.object(library_icons, "icons_dir", return_value=tempfile.gettempdir()):
            media_libraries.render_libraries(12, "plugin://helper/", req)
        return [path for path, _, _ in plugin.items]

    def test_auto_prefers_emby_nodes(self):
        emby = [{"name": "华语电影", "path": "library://video/emby_movies_华语电影/all.xml",
                 "thumb": ""}]
        paths = self._render(mock.Mock(type="movies", source="auto"),
                             emby=emby, local=[{"name": "电影", "path": "D:/Movies", "thumb": ""}])
        self.assertEqual(paths, ["library://video/emby_movies_华语电影/all.xml"])

    def test_auto_without_emby_nodes_uses_local_sources(self):
        paths = self._render(mock.Mock(type="movies", source="auto"), emby=[],
                             local=[{"name": "电影", "path": "D:/Movies", "thumb": ""}])
        self.assertEqual(paths, ["D:/Movies"])

    def test_emby_falls_back_to_local_when_nodes_empty(self):
        paths = self._render(mock.Mock(type="tvshows", source="emby"), emby=[],
                             local=[{"name": "剧集", "path": "D:/TV", "thumb": ""}],
                             rows=[("d:/tv", "tvshows")])
        self.assertEqual(paths, ["D:/TV"])

    def test_local_source_ignores_emby_nodes(self):
        emby = [{"name": "华语电影", "path": "library://video/emby_movies_华语电影/all.xml",
                 "thumb": ""}]
        paths = self._render(mock.Mock(type="movies", source="local"),
                             emby=emby, local=[{"name": "电影", "path": "D:/Movies", "thumb": ""}])
        self.assertEqual(paths, ["D:/Movies"])

    def test_missing_source_defaults_to_local(self):
        paths = self._render(mock.Mock(type="movies"),
                             emby=[{"name": "华语电影", "path": "x", "thumb": ""}],
                             local=[{"name": "电影", "path": "D:/Movies", "thumb": ""}])
        self.assertEqual(paths, ["D:/Movies"])


if __name__ == "__main__":
    unittest.main()

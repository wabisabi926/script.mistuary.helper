# -*- coding: utf-8 -*-
"""技术标识补全（HDR Vivid）测试：Emby 字段归一化、目标解析、属性写入。

不依赖 Kodi / 网络：HTTP、缓存、kodi 属性全部 mock。
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import emby, router, techflags  # noqa: E402


class FakeServer(object):
    server_id = "srv1"
    name = "test"
    base_url = "http://emby:8096"
    token = "SECRET-TOKEN"
    user_id = "USER1"


class HdrFromStreamTest(unittest.TestCase):
    def test_vivid_in_video_range(self):
        # 神医助手：HDR Vivid 写在 VideoRange，VideoRangeType 为空，ExtendedVideoType 仍是 Hdr10
        stream = {"Type": "Video", "Codec": "hevc", "VideoRange": "HDR Vivid",
                  "ExtendedVideoType": "Hdr10"}
        self.assertEqual(emby.hdr_from_stream(stream), ("hdrvivid", "HDR VIVID"))

    def test_hdr10_in_video_range(self):
        self.assertEqual(emby.hdr_from_stream({"VideoRange": "HDR 10"}), ("hdr10", "HDR10"))

    def test_dolby_vision(self):
        self.assertEqual(emby.hdr_from_stream({"VideoRange": "DolbyVision"}),
                         ("dolbyvision", "DOLBY VISION"))

    def test_video_range_type_wins(self):
        stream = {"VideoRangeType": "HDR10Plus", "VideoRange": "HDR Vivid"}
        self.assertEqual(emby.hdr_from_stream(stream), ("hdr10plus", "HDR10+"))

    def test_sdr_and_unknown(self):
        self.assertEqual(emby.hdr_from_stream({"VideoRange": "SDR", "ExtendedVideoType": "None"}),
                         ("", ""))
        self.assertEqual(emby.hdr_from_stream({"VideoRange": "Weird"}), ("", ""))
        self.assertEqual(emby.hdr_from_stream(None), ("", ""))
        self.assertEqual(emby.hdr_from_stream({}), ("", ""))

    def test_extended_fallback(self):
        self.assertEqual(emby.hdr_from_stream({"ExtendedVideoType": "DolbyVision"}),
                         ("dolbyvision", "DOLBY VISION"))

    def test_normalize_reads_video_range(self):
        raw = {"Id": "x", "Name": "n", "Type": "Episode",
               "MediaSources": [{"MediaStreams": [{"Type": "Video", "VideoRange": "HDR Vivid"}]}]}
        self.assertEqual(emby.normalize(raw)["video"]["hdrtype"], "hdrvivid")


class PickStreamTest(unittest.TestCase):
    def test_pick_first_video(self):
        item = {"MediaSources": [{"MediaStreams": [
            {"Type": "Audio", "Codec": "aac"},
            {"Type": "Video", "VideoRange": "HDR Vivid"}]}]}
        self.assertEqual(techflags.pick_video_stream(item)["VideoRange"], "HDR Vivid")

    def test_missing_shapes(self):
        for bad in (None, {}, {"MediaSources": []}, {"MediaSources": [{}]},
                    {"MediaSources": "x"}, {"MediaSources": [{"MediaStreams": "x"}]}):
            self.assertEqual(techflags.pick_video_stream(bad), {})

    def test_evaluate_stream(self):
        self.assertEqual(
            techflags.evaluate_stream({"VideoRange": "HDR Vivid"}),
            {"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"})
        self.assertEqual(techflags.evaluate_stream({}), {"hdr_type": "", "hdr_label": ""})


class RunActionTest(unittest.TestCase):
    def setUp(self):
        self.props = {}
        self.patches = [
            mock.patch.object(techflags.kodi, "set_home_property",
                              side_effect=lambda k, v: self.props.__setitem__(k, v)),
            mock.patch.object(techflags.kodi, "clear_home_property",
                              side_effect=lambda k: self.props.pop(k, None)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_movie_writes_props(self):
        req = router.parse("action=techflags&type=movie&dbid=17168")
        with mock.patch.object(techflags, "_server", return_value=FakeServer()), \
                mock.patch.object(techflags.kodi, "emby_item_id", return_value="emby-1"), \
                mock.patch.object(techflags, "_fetch",
                                  return_value={"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"}):
            techflags.run_action(req)
        self.assertEqual(self.props[techflags.PROP_DBID], "17168")
        self.assertEqual(self.props[techflags.PROP_HDR_TYPE], "hdrvivid")
        self.assertEqual(self.props[techflags.PROP_HDR_LABEL], "HDR VIVID")

    def test_tvshow_uses_episode_dbid(self):
        req = router.parse("action=techflags&type=tvshow&dbid=100&episode_dbid=17168")
        calls = []

        def fake_item_id(dbid, kind, server_id=""):
            calls.append((dbid, kind))
            return "ep-1"

        with mock.patch.object(techflags, "_server", return_value=FakeServer()), \
                mock.patch.object(techflags.kodi, "emby_item_id", side_effect=fake_item_id), \
                mock.patch.object(techflags, "_fetch",
                                  return_value={"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"}):
            techflags.run_action(req)
        self.assertEqual(calls, [("17168", "episode")])
        # DBID 写代表集 DBID（皮肤拿 Container(5101) 第一集的 DBID 比对）
        self.assertEqual(self.props[techflags.PROP_DBID], "17168")
        self.assertEqual(self.props[techflags.PROP_HDR_TYPE], "hdrvivid")

    def test_tvshow_falls_back_to_first_episode(self):
        req = router.parse("action=techflags&type=tvshow&dbid=100")
        with mock.patch.object(techflags, "_server", return_value=FakeServer()), \
                mock.patch.object(techflags.kodi, "first_episode_dbid", return_value="555"), \
                mock.patch.object(techflags.kodi, "emby_item_id", return_value="ep-2") as m, \
                mock.patch.object(techflags, "_fetch",
                                  return_value={"hdr_type": "", "hdr_label": ""}):
            techflags.run_action(req)
        m.assert_called_once_with("555", "episode", "srv1")
        self.assertEqual(self.props[techflags.PROP_DBID], "555")
        self.assertEqual(self.props[techflags.PROP_HDR_TYPE], "")

    def test_no_server_writes_empty_for_dbid(self):
        req = router.parse("action=techflags&type=movie&dbid=7")
        with mock.patch.object(techflags, "_server", return_value=None):
            techflags.run_action(req)
        self.assertEqual(self.props[techflags.PROP_DBID], "7")
        self.assertEqual(self.props[techflags.PROP_HDR_TYPE], "")

    def test_no_dbid_clears(self):
        self.props[techflags.PROP_DBID] = "1"
        self.props[techflags.PROP_HDR_TYPE] = "hdrvivid"
        techflags.run_action(router.parse("action=techflags&type=movie"))
        self.assertEqual(self.props, {})


class FetchTest(unittest.TestCase):
    def test_cache_hit_skips_http(self):
        with mock.patch.object(techflags.cache, "get",
                               return_value={"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"}), \
                mock.patch.object(techflags.http, "get_json") as gj:
            r = techflags._fetch(FakeServer(), "emby-1")
        self.assertEqual(r["hdr_type"], "hdrvivid")
        gj.assert_not_called()

    def test_fetch_parses_item(self):
        payload = {"Items": [{"MediaSources": [{"MediaStreams": [
            {"Type": "Video", "VideoRange": "HDR Vivid"}]}]}]}
        resp = mock.Mock(status=200, error="")
        with mock.patch.object(techflags.cache, "get", return_value=None), \
                mock.patch.object(techflags.cache, "put") as cp, \
                mock.patch.object(techflags.http, "get_json", return_value=(payload, resp)) as gj:
            r = techflags._fetch(FakeServer(), "emby-1")
        self.assertEqual(r, {"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"})
        url = gj.call_args[0][0]
        self.assertIn("emby/Items?", url)
        self.assertIn("Ids=emby-1", url)
        self.assertIn("Fields=MediaSources", url)
        cp.assert_called_once()

    def test_fetch_error_returns_empty(self):
        resp = mock.Mock(status=500, error="boom")
        with mock.patch.object(techflags.cache, "get", return_value=None), \
                mock.patch.object(techflags.http, "get_json", return_value=(None, resp)):
            r = techflags._fetch(FakeServer(), "emby-1")
        self.assertEqual(r, {"hdr_type": "", "hdr_label": ""})


class PlayingTest(unittest.TestCase):
    def setUp(self):
        self.props = {}
        techflags._playing_seq = 0
        self.patches = [
            mock.patch.object(techflags.kodi, "set_home_property",
                              side_effect=lambda k, v: self.props.__setitem__(k, v)),
            mock.patch.object(techflags.kodi, "clear_home_property",
                              side_effect=lambda k: self.props.pop(k, None)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_stale_seq_ignored(self):
        techflags._playing_seq = 1
        techflags._write_playing(1, "10", {"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"})
        self.assertEqual(self.props[techflags.PROP_PLAYING_HDR_TYPE], "hdrvivid")
        techflags._clear_playing()  # seq 递增
        self.assertEqual(self.props, {})
        techflags._write_playing(1, "10", {"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"})
        self.assertEqual(self.props, {})

    def test_stop_clears(self):
        techflags._playing_seq = 1
        techflags._write_playing(1, "10", {"hdr_type": "hdrvivid", "hdr_label": "HDR VIVID"})
        techflags.on_playback_stopped()
        self.assertEqual(self.props, {})


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""演员信息模块单测：Emby 接口解析 + 属性组装（不依赖 Kodi）。"""

import os
import sys
import types
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import actor_info  # noqa: E402


class FakeServer(object):
    usable = True
    base_url = "http://192.168.50.250:8096"
    token = "TOKEN"
    user_id = "UID"
    server_id = "SID"


class Response(object):
    def __init__(self, payload, error=""):
        self.ok = payload is not None
        self.error = error
        self._payload = payload

    def json(self):
        return self._payload


class ActorInfoTest(unittest.TestCase):

    def setUp(self):
        self.server = FakeServer()

    def test_search_persons_parses_ids(self):
        payload = {"Items": [
            {"Id": "841", "Name": "张国荣"},
            {"Id": "842", "Name": "张敏"},
            {"Id": "", "Name": "无 id"},
        ]}
        with mock.patch.object(actor_info.http, "get_json", return_value=(payload, Response(payload))):
            got = actor_info.search_persons(self.server, "张")
        self.assertEqual(got, [
            {"id": "841", "name": "张国荣"},
            {"id": "842", "name": "张敏"},
        ])

    def test_search_persons_failure_returns_empty(self):
        with mock.patch.object(actor_info.http, "get_json", return_value=(None, Response(None, "timeout"))):
            self.assertEqual(actor_info.search_persons(self.server, "张"), [])

    def test_person_detail_uses_user_items_endpoint(self):
        payload = {
            "Id": "841", "Name": "张国荣",
            "Overview": "简介文字", "PremiereDate": "1956-09-11T16:00:00.000Z",
            "EndOfLifeDate": None, "ProductionLocality": "香港",
            "ImageTags": {"Primary": "TAG1"},
        }
        with mock.patch.object(actor_info.http, "get_json", return_value=(payload, Response(payload))) as m:
            got = actor_info.person_detail(self.server, "841")
        url = m.call_args[0][0]
        # 关键回归：详情必须走 /Users/{uid}/Items/{id}，不是 /emby/Items/{id}
        self.assertIn("/Users/UID/Items/841", url)
        self.assertEqual(got["overview"], "简介文字")
        self.assertEqual(got["premiere"], "1956-09-11")
        self.assertEqual(got["birthplace"], "香港")
        self.assertEqual(got["thumb_tag"], "TAG1")

    def test_person_detail_missing_fields_degrade(self):
        payload = {"Id": "1", "Name": "某人"}
        with mock.patch.object(actor_info.http, "get_json", return_value=(payload, Response(payload))):
            got = actor_info.person_detail(self.server, "1")
        self.assertEqual(got["overview"], "")
        self.assertEqual(got["premiere"], "")
        self.assertEqual(got["thumb_tag"], "")

    def test_person_credits(self):
        payload = {"Items": [
            {"Id": "10", "Name": "霸王别姬", "ProductionYear": 1993,
             "Type": "Movie", "ImageTags": {"Primary": "P1"}},
            {"Id": "", "Name": "无 id"},
        ]}
        with mock.patch.object(actor_info.http, "get_json", return_value=(payload, Response(payload))) as m:
            got = actor_info.person_credits(self.server, "841")
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["year"], "1993")
        self.assertEqual(got[0]["thumb_tag"], "P1")
        # 回归：不加 Recursive 会返回根目录的媒体库文件夹，不是演员作品
        query = parse_qs(urlparse(m.call_args[0][0]).query)
        self.assertEqual(query["Recursive"], ["true"])
        self.assertEqual(query["IncludeItemTypes"], ["Movie,Series"])

    def test_build_properties_empty_detail(self):
        props = actor_info.build_properties({}, [])
        self.assertEqual(props[actor_info.PROP + "Status"], "empty")
        self.assertEqual(props[actor_info.PROP + "Count"], "0")

    def test_build_properties_full(self):
        detail = {
            "id": "841", "name": "张国荣", "overview": "简介",
            "premiere": "1956-09-11", "end_of_life": "", "birthplace": "香港",
            "thumb_tag": "TAG1",
        }
        credits = [{"id": "10", "name": "霸王别姬", "year": "1993",
                    "type": "Movie", "thumb_tag": "P1"}]
        props = actor_info.build_properties(detail, credits, self.server)
        self.assertEqual(props[actor_info.PROP + "Status"], "ok")
        self.assertEqual(props[actor_info.PROP + "Name"], "张国荣")
        self.assertEqual(props[actor_info.PROP + "Bio"], "简介")
        self.assertEqual(props[actor_info.PROP + "BirthLine"], "1956-09-11 · 香港")
        self.assertIn("api_key=TOKEN", props[actor_info.PROP + "Thumb"])
        self.assertIn("霸王别姬", props[actor_info.PROP + "Credits"])
        self.assertIn("霸王别姬", props[actor_info.PROP + "CreditsText"])
        self.assertEqual(props[actor_info.PROP + "CreditsTextRight"], "")
        self.assertEqual(props[actor_info.PROP + "Count"], "1")

    def test_credits_split_into_two_columns(self):
        detail = {"id": "1", "name": "某人"}
        credits = [
            {"id": str(i), "name": "作品%d" % i, "year": str(2000 + i),
             "type": "Movie", "thumb_tag": ""}
            for i in range(6)
        ]
        props = actor_info.build_properties(detail, credits)
        left = props[actor_info.PROP + "CreditsText"].splitlines()
        right = props[actor_info.PROP + "CreditsTextRight"].splitlines()
        self.assertEqual(len(left), 4)
        self.assertEqual(len(right), 2)
        self.assertIn("作品0", left[0])
        self.assertIn("作品4", right[0])

    def test_credits_cap_at_eight(self):
        detail = {"id": "1", "name": "某人"}
        credits = [
            {"id": str(i), "name": "作品%d" % i, "year": str(2000 + i),
             "type": "Movie", "thumb_tag": ""}
            for i in range(12)
        ]
        props = actor_info.build_properties(detail, credits)
        self.assertEqual(len(props[actor_info.PROP + "CreditsText"].splitlines()), 4)
        self.assertEqual(len(props[actor_info.PROP + "CreditsTextRight"].splitlines()), 4)
        self.assertEqual(props[actor_info.PROP + "Count"], "12")

    def test_birth_line_omits_empty_place(self):
        self.assertEqual(
            actor_info.build_birth_line({"premiere": "1988-12-28", "birthplace": ""}),
            "1988-12-28",
        )

    def test_birth_line_with_place_and_death(self):
        self.assertEqual(
            actor_info.build_birth_line({
                "premiere": "1956-09-11", "end_of_life": "2003-04-01",
                "birthplace": "香港",
            }),
            "1956-09-11 – 2003-04-01 · 香港",
        )

    def test_image_url_no_tag(self):
        self.assertEqual(actor_info.image_url(self.server, "841", "", 400), "")

    def test_run_without_query_writes_noquery(self):
        req = types.SimpleNamespace(query="")
        with mock.patch.object(actor_info.kodi, "set_home_property") as setter:
            self.assertFalse(actor_info.run(req))
        setter.assert_called_once_with(actor_info.PROP + "Status", "noquery")

    def test_run_uses_query_param_and_opens_window(self):
        fake_xbmc = types.ModuleType("xbmc")
        fake_xbmc.executebuiltin = mock.Mock()
        detail = {"id": "841", "name": "张国荣", "overview": "简介"}
        with mock.patch.object(actor_info.config, "load_servers", return_value=[self.server]), \
                mock.patch.object(actor_info, "search_persons",
                                  return_value=[{"id": "841", "name": "张国荣"}]) as search, \
                mock.patch.object(actor_info, "person_detail", return_value=detail), \
                mock.patch.object(actor_info, "person_credits", return_value=[]), \
                mock.patch.object(actor_info.kodi, "set_home_property"), \
                mock.patch.object(actor_info.kodi, "clear_home_property"), \
                mock.patch.dict(sys.modules, {"xbmc": fake_xbmc}):
            self.assertTrue(actor_info.run(types.SimpleNamespace(query="  张国荣  ")))
        search.assert_called_once_with(self.server, "张国荣")
        fake_xbmc.executebuiltin.assert_called_once_with("ActivateWindow(1117)")


if __name__ == "__main__":
    unittest.main()

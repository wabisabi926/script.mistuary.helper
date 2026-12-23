# -*- coding: utf-8 -*-
"""Emby 客户端测试：结果映射、缓存命中、错误映射。

HTTP 全部 mock，不依赖网络、不依赖 Emby。
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from urllib.parse import parse_qs, urlparse  # noqa: E402

from lib import emby, http, kodi  # noqa: E402


class FakeServer(object):
    server_id = "srv1"
    name = "test"
    base_url = "http://emby:8096"
    token = "SECRET-TOKEN"
    user_id = "USER1"


RAW_ITEM = {
    "Id": "item-1",
    "Name": "让子弹飞",
    "Type": "Movie",
    "ProductionYear": 2010,
    "CommunityRating": 8.9,
    "CriticRating": 90,
    "Overview": "民国年间，马邦德买官上任。",
    "RunTimeTicks": 132 * 6000000,
    # Emby 的 /Items?searchTerm= 实际返回 ImageTags.Primary，不是 PrimaryImageTag
    "ImageTags": {"Primary": "tag-abc"},
    "BackdropImageTags": ["bd-1"],
    "ProviderIds": {"Imdb": "tt1340507", "Tmdb": "44719"},
    "UserData": {"Played": False, "PlaybackPositionTicks": 0},
}


class NormalizeTest(unittest.TestCase):
    def test_basic_fields(self):
        item = emby.normalize(RAW_ITEM)
        self.assertEqual(item["id"], "item-1")
        self.assertEqual(item["name"], "让子弹飞")
        self.assertEqual(item["year"], 2010)
        self.assertEqual(item["runtime_min"], 132)
        self.assertEqual(item["imdb"], "tt1340507")
        self.assertFalse(item["is_folder"])

    def test_series_is_folder(self):
        item = emby.normalize(dict(RAW_ITEM, Type="Series"))
        self.assertTrue(item["is_folder"])

    def test_missing_fields_do_not_crash(self):
        item = emby.normalize({"Id": "x"})
        self.assertEqual(item["name"], "")
        self.assertEqual(item["year"], 0)
        self.assertEqual(item["runtime_min"], 0)
        self.assertEqual(item["image_tag"], "")
        self.assertEqual(item["backdrop_tag"], "")
        self.assertEqual(item["imdb"], "")

    def test_none_userdata(self):
        item = emby.normalize(dict(RAW_ITEM, UserData=None))
        self.assertFalse(item["played"])

    def test_normalized_dict_has_no_token(self):
        """缓存会把这个 dict 落盘，绝不能带令牌。"""
        item = emby.normalize(RAW_ITEM)
        self.assertNotIn("SECRET-TOKEN", repr(item))
        self.assertNotIn("api_key", repr(item))


class ImageTagTest(unittest.TestCase):
    def test_reads_image_tags_primary(self):
        item = emby.normalize(dict(RAW_ITEM))
        self.assertEqual(item["image_tag"], "tag-abc")

    def test_prefers_legacy_primary_image_tag(self):
        raw = dict(RAW_ITEM, PrimaryImageTag="legacy-tag")
        self.assertEqual(emby.normalize(raw)["image_tag"], "legacy-tag")

    def test_image_tags_not_a_dict_does_not_crash(self):
        for bad in (None, "x", 3):
            item = emby.normalize(dict(RAW_ITEM, ImageTags=bad))
            self.assertEqual(item["image_tag"], "")

    def test_backdrop_tag_takes_first(self):
        item = emby.normalize(dict(RAW_ITEM, BackdropImageTags=["bd-1", "bd-2"]))
        self.assertEqual(item["backdrop_tag"], "bd-1")

    def test_backdrop_tag_empty_and_not_a_list(self):
        self.assertEqual(emby.normalize(dict(RAW_ITEM, BackdropImageTags=[]))["backdrop_tag"], "")
        self.assertEqual(emby.normalize(dict(RAW_ITEM, BackdropImageTags=None))["backdrop_tag"], "")

    def test_cached_dict_has_no_url(self):
        """缓存落盘的是 tag，不能是带 api_key 的地址。"""
        item = emby.normalize(dict(RAW_ITEM))
        self.assertNotIn("Images/", repr(item))
        self.assertNotIn("api_key", repr(item))


class ImageUrlTest(unittest.TestCase):
    def test_builds_url(self):
        url = emby.image_url(FakeServer(), "item-1", "tag-abc", width=400)
        self.assertIn("/Items/item-1/Images/Primary", url)
        self.assertIn("tag=tag-abc", url)
        self.assertIn("maxWidth=400", url)

    def test_empty_tag_returns_empty(self):
        self.assertEqual(emby.image_url(FakeServer(), "item-1", ""), "")


class BackdropUrlTest(unittest.TestCase):
    def test_builds_url(self):
        url = emby.backdrop_url(FakeServer(), "item-1", "bd-1")
        self.assertIn("/Items/item-1/Images/Backdrop/0", url)
        self.assertIn("tag=bd-1", url)
        self.assertIn("maxWidth=1920", url)

    def test_empty_tag_returns_empty(self):
        self.assertEqual(emby.backdrop_url(FakeServer(), "item-1", ""), "")


class SearchTest(unittest.TestCase):
    def setUp(self):
        patcher_get = mock.patch.object(emby.cache, "get", return_value=None)
        patcher_put = mock.patch.object(emby.cache, "put", return_value=True)
        self.mock_get = patcher_get.start()
        self.mock_put = patcher_put.start()
        self.addCleanup(patcher_get.stop)
        self.addCleanup(patcher_put.stop)

    def test_search_maps_items(self):
        payload = {"Items": [RAW_ITEM, dict(RAW_ITEM, Id="item-2", Name="让子弹飞2")]}
        with mock.patch.object(emby.http, "get_json",
                               return_value=(payload, http.Response(ok=True, status=200))):
            items = emby.search(FakeServer(), "让子弹飞", "movies")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1]["name"], "让子弹飞2")

    def test_search_sends_token_header(self):
        captured = {}

        def fake_get_json(url, headers=None, timeout=6):
            captured["url"] = url
            captured["headers"] = headers
            return {"Items": []}, http.Response(ok=True, status=200)

        with mock.patch.object(emby.http, "get_json", side_effect=fake_get_json):
            emby.search(FakeServer(), "x", "movies")

        self.assertEqual(captured["headers"].get("X-Emby-Token"), "SECRET-TOKEN")
        self.assertIn("searchTerm=x", captured["url"])
        self.assertIn("IncludeItemTypes=Movie", captured["url"])

    def test_series_uses_series_type(self):
        captured = {}

        def fake_get_json(url, headers=None, timeout=6):
            captured["url"] = url
            return {"Items": []}, http.Response(ok=True, status=200)

        with mock.patch.object(emby.http, "get_json", side_effect=fake_get_json):
            emby.search(FakeServer(), "x", "shows")
        self.assertIn("IncludeItemTypes=Series", captured["url"])

    def test_cache_hit_skips_http(self):
        self.mock_get.return_value = [{"id": "cached"}]
        with mock.patch.object(emby.http, "get_json") as fake:
            items = emby.search(FakeServer(), "x", "movies")
        fake.assert_not_called()
        self.assertEqual(items, [{"id": "cached"}])

    def test_empty_result_is_cached(self):
        with mock.patch.object(emby.http, "get_json",
                               return_value=({"Items": []}, http.Response(ok=True, status=200))):
            emby.search(FakeServer(), "x", "movies")
        self.mock_put.assert_called_once()
        self.assertEqual(self.mock_put.call_args[0][1], [])

    def test_http_failure_raises_emby_error(self):
        with mock.patch.object(emby.http, "get_json",
                               return_value=(None, http.Response(ok=False, status=401))):
            with self.assertRaises(emby.EmbyError) as ctx:
                emby.search(FakeServer(), "x", "movies")
        self.assertEqual(ctx.exception.status, 401)

    def test_unreachable_raises_with_status_zero(self):
        with mock.patch.object(emby.http, "get_json",
                               return_value=(None, http.Response(ok=False, status=0))):
            with self.assertRaises(emby.EmbyError) as ctx:
                emby.search(FakeServer(), "x", "movies")
        self.assertEqual(ctx.exception.status, 0)

    def test_initials_are_prefix_strict(self):
        payload = {"Items": [
            dict(RAW_ITEM, Id="a", Name="让子弹飞", SortName="RZD"),
            dict(RAW_ITEM, Id="b", Name="机器人总动员", SortName="JQRZDY"),
        ]}
        with mock.patch.object(emby.http, "get_json",
                               return_value=(payload, http.Response(ok=True, status=200))):
            items = emby.search(FakeServer(), "RZD", "movies")
        self.assertEqual([i["id"] for i in items], ["a"])

    def test_full_pinyin_is_not_filtered(self):
        payload = {"Items": [
            dict(RAW_ITEM, Id="a", Name="让子弹飞", SortName="RZD"),
            dict(RAW_ITEM, Id="b", Name="让子弹飞2", SortName="RZD2"),
        ]}
        with mock.patch.object(emby.http, "get_json",
                               return_value=(payload, http.Response(ok=True, status=200))):
            items = emby.search(FakeServer(), "rangzidanfei", "movies")
        self.assertEqual(len(items), 2)

    def test_ascii_title_substring_still_matches(self):
        payload = {"Items": [
            dict(RAW_ITEM, Id="a", Name="Toy Story 5", SortName="Toy Story 5"),
        ]}
        with mock.patch.object(emby.http, "get_json",
                               return_value=(payload, http.Response(ok=True, status=200))):
            items = emby.search(FakeServer(), "toy", "movies")
        self.assertEqual([i["id"] for i in items], ["a"])

    def test_unknown_media_type_raises(self):
        with self.assertRaises(emby.EmbyError):
            emby.search(FakeServer(), "x", "episodes")

    def test_invalid_json_raises(self):
        with mock.patch.object(emby.http, "get_json",
                               return_value=(None, http.Response(ok=False, status=200,
                                                                 error="invalid json"))):
            with self.assertRaises(emby.EmbyError):
                emby.search(FakeServer(), "x", "movies")


class SearchPageTest(unittest.TestCase):
    """M1d：第一页并入演员作品与类型作品；拼音首字母和分页不扩展。"""

    def setUp(self):
        patcher_get = mock.patch.object(emby.cache, "get", return_value=None)
        patcher_put = mock.patch.object(emby.cache, "put", return_value=True)
        self.mock_get = patcher_get.start()
        self.mock_put = patcher_put.start()
        self.addCleanup(patcher_get.stop)
        self.addCleanup(patcher_put.stop)
        self.calls = []

    def _fake(self, url, headers=None, timeout=6):
        self.calls.append(url)
        ok = http.Response(ok=True, status=200)
        query = parse_qs(urlparse(url).query).get("searchTerm", [""])[0]
        if "emby/Persons" in url:
            return {"Items": [{"Id": "p1", "Name": query + " 演员"}]}, ok
        if "emby/Genres" in url:
            return {"Items": [{"Id": "g1", "Name": query}]}, ok
        if "PersonIds=" in url:
            return {"Items": [RAW_ITEM]}, ok
        if "GenreIds=" in url:
            return {"Items": [dict(RAW_ITEM, Id="item-2")]}, ok
        return {"Items": [dict(RAW_ITEM, Name="Toy Story 5", SortName="Toy Story 5")]}, ok

    def test_non_ascii_query_merges_people_and_genre_items(self):
        with mock.patch.object(emby.http, "get_json", side_effect=self._fake):
            items, title_count = emby.search_page(FakeServer(), "科幻", "movies")
        self.assertEqual([i["id"] for i in items], ["item-1", "item-2"])
        self.assertEqual(title_count, 1)
        self.assertTrue(any("emby/Persons" in u for u in self.calls))
        self.assertTrue(any("emby/Genres" in u for u in self.calls))
        self.assertTrue(any("PersonIds=p1" in u for u in self.calls))
        self.assertTrue(any("GenreIds=g1" in u for u in self.calls))

    def test_ascii_query_does_not_expand(self):
        with mock.patch.object(emby.http, "get_json", side_effect=self._fake):
            items, title_count = emby.search_page(FakeServer(), "toy", "movies")
        self.assertEqual(len(items), 1)
        self.assertEqual(title_count, 1)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("emby/Persons", self.calls[0])

    def test_expandable_query_matrix(self):
        """2–4 位 ASCII 连写是拼音首字母，不扩展；含空格或 ≥5 位当真词扩展。"""
        cases = {
            "": False,
            "Z": False,            # 单字：Z 曾命中 742 部里的 238 部
            "科": False,
            "JW": False,
            "RZD": False,
            "toy": False,
            "Nolan": True,         # 5 位英文人名
            "sci-fi": True,        # 类型词
            "Tom Hanks": True,     # 含空格的英文人名
            "rangzidanfei": True,  # 全拼：会扩展，但 Persons/Genres 命中为空
            "科幻": True,
            "克里斯托弗": True,
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(emby._is_expandable_query(query), expected)

    def test_ascii_person_name_expands(self):
        """英文人名也要能带出演员作品（原判据只认非 ASCII，这条一直够不着）。"""
        for query in ("Tom Hanks", "Nolan"):
            with self.subTest(query=query):
                self.calls.clear()
                with mock.patch.object(emby.http, "get_json", side_effect=self._fake):
                    items, title_count = emby.search_page(FakeServer(), query, "movies")
                self.assertEqual([i["id"] for i in items], ["item-1", "item-2"])
                self.assertEqual(title_count, 1)
                self.assertTrue(any("emby/Persons" in u for u in self.calls))
                self.assertTrue(any("emby/Genres" in u for u in self.calls))

    def test_person_name_must_contain_query(self):
        """Emby 的 searchTerm 是模糊匹配：'诺兰' 命中'诺埃尔·莱斯特·兰兹'时必须丢掉。"""
        def fake(url, headers=None, timeout=6):
            self.calls.append(url)
            ok = http.Response(ok=True, status=200)
            if "emby/Persons" in url:
                return {"Items": [{"Id": "p9", "Name": "诺埃尔·莱斯特·兰兹"}]}, ok
            if "emby/Genres" in url:
                return {"Items": []}, ok
            if "PersonIds=" in url:
                return {"Items": [dict(RAW_ITEM, Id="wrong-person-item")]}, ok
            return {"Items": [RAW_ITEM]}, ok

        with mock.patch.object(emby.http, "get_json", side_effect=fake):
            items, title_count = emby.search_page(FakeServer(), "诺兰", "movies")

        self.assertEqual([i["id"] for i in items], ["item-1"])
        self.assertEqual(title_count, 1)
        self.assertFalse(any("PersonIds=" in u for u in self.calls))

    def test_single_character_query_does_not_expand(self):
        with mock.patch.object(emby.http, "get_json", side_effect=self._fake):
            emby.search_page(FakeServer(), "科", "movies")
        self.assertEqual(len(self.calls), 1)

    def test_second_page_does_not_expand(self):
        with mock.patch.object(emby.http, "get_json", side_effect=self._fake):
            items, title_count = emby.search_page(FakeServer(), "科幻", "movies", offset=100)
        self.assertEqual(len(items), 1)
        self.assertEqual(title_count, 1)
        self.assertEqual(len(self.calls), 1)

    def test_extra_lookup_failure_keeps_title_results(self):
        def fake(url, headers=None, timeout=6):
            if "emby/Persons" in url:
                return None, http.Response(ok=False, status=500)
            if "emby/Genres" in url:
                return {"Items": []}, http.Response(ok=True, status=200)
            return {"Items": [RAW_ITEM]}, http.Response(ok=True, status=200)

        with mock.patch.object(emby.http, "get_json", side_effect=fake):
            items, title_count = emby.search_page(FakeServer(), "科幻", "movies")
        self.assertEqual([i["id"] for i in items], ["item-1"])
        self.assertEqual(title_count, 1)


class DoubanRatingsKeysTest(unittest.TestCase):
    def setUp(self):
        patcher_get = mock.patch.object(emby.cache, "get", return_value=None)
        patcher_put = mock.patch.object(emby.cache, "put", return_value=True)
        self.mock_get = patcher_get.start()
        self.mock_put = patcher_put.start()
        self.addCleanup(patcher_get.stop)
        self.addCleanup(patcher_put.stop)

    def test_maps_multi_keys_and_legacy_imdb(self):
        payload = {"Ratings": [
            {
                "Key": "douban:1292052",
                "KeyType": "douban",
                "Imdb": "tt0111161",
                "ItemId": "1",
                "SubjectId": "1292052",
                "Rating": 9.7,
                "Votes": 100,
                "Applied": True,
            },
            {
                "Imdb": "tt0068646",
                "ItemId": "2",
                "SubjectId": "1292053",
                "Rating": 9.2,
                "Votes": 50,
            },
        ]}

        captured = {}

        def fake_get_json(url, headers=None, timeout=6):
            captured["url"] = url
            return payload, http.Response(ok=True, status=200)

        with mock.patch.object(emby.http, "get_json", side_effect=fake_get_json):
            rows = emby.douban_ratings_by_keys(FakeServer(), ["douban:1292052", "tt0068646"])

        self.assertIn("Douban/RatingsByImdb", captured["url"])
        self.assertEqual(9.7, rows["douban:1292052"]["rating"])
        self.assertEqual("douban", rows["douban:1292052"]["key_type"])
        self.assertEqual("tt0111161", rows["douban:1292052"]["imdb"])
        # 旧版插件没有 Key 字段时按 Imdb 回退
        self.assertEqual(9.2, rows["tt0068646"]["rating"])

    def test_http_failure_returns_none(self):
        with mock.patch.object(emby.http, "get_json",
                               return_value=(None, http.Response(ok=False, status=401))):
            rows = emby.douban_ratings_by_keys(FakeServer(), ["douban:1292052"])
        self.assertIsNone(rows)

    def test_empty_keys_skip_http(self):
        with mock.patch.object(emby.http, "get_json") as fake:
            rows = emby.douban_ratings_by_keys(FakeServer(), ["", "  "])
        fake.assert_not_called()
        self.assertEqual({}, rows)


class HumanErrorTest(unittest.TestCase):
    def test_401_message_mentions_reconnect(self):
        text = emby._human_error(emby.EmbyError("x", 401))
        self.assertIn("登录", text)

    def test_zero_status_mentions_unreachable(self):
        text = emby._human_error(emby.EmbyError("x", 0))
        self.assertIn("不可达", text)

    def test_other_status_has_code(self):
        text = emby._human_error(emby.EmbyError("x", 500))
        self.assertIn("500", text)


class TestConnectionTest(unittest.TestCase):
    def test_success_reports_server_name(self):
        payload = {"ServerName": "OECT-fnOS", "Version": "4.10.2.0"}
        with mock.patch.object(emby.http, "get_json", return_value=(payload, None)):
            ok, detail = emby.test_connection(FakeServer())
        self.assertTrue(ok)
        self.assertIn("OECT-fnOS", detail)

    def test_failure_returns_reason(self):
        resp = http.Response(ok=False, status=401, error="HTTP 401")
        with mock.patch.object(emby.http, "get_json", return_value=(None, resp)):
            ok, detail = emby.test_connection(FakeServer())
        self.assertFalse(ok)
        self.assertIn("401", detail)


class DoubanForItemsTest(unittest.TestCase):
    def test_maps_imdb_and_tmdb_and_skips_missing(self):
        items = [
            {"id": "a", "imdb": "tt111", "tmdb": "10"},
            {"id": "b", "imdb": "", "tmdb": "20"},
            {"id": "c", "imdb": "", "tmdb": ""},
            {"id": "d", "imdb": "tt444", "tmdb": ""},
        ]
        seen = {}

        def fake_keys(server, keys, ttl=0):
            seen["keys"] = sorted(keys)
            return {"tt111": {"rating": 8.5}, "tmdb:20": {"rating": "7.1"},
                    "tt444": {"rating": None}}

        with mock.patch.object(emby, "douban_ratings_by_keys", side_effect=fake_keys):
            out = emby.douban_ratings_for_items(FakeServer(), items)

        self.assertEqual(seen["keys"], ["tmdb:10", "tmdb:20", "tt111", "tt444"])
        self.assertEqual(out, {"a": 8.5, "b": 7.1})

    def test_failure_returns_empty(self):
        items = [{"id": "a", "imdb": "tt1", "tmdb": ""}]
        with mock.patch.object(emby, "douban_ratings_by_keys", return_value=None):
            self.assertEqual(emby.douban_ratings_for_items(FakeServer(), items), {})
        with mock.patch.object(emby, "douban_ratings_by_keys",
                               side_effect=RuntimeError("boom")):
            self.assertEqual(emby.douban_ratings_for_items(FakeServer(), items), {})

    def test_no_keys_skips_lookup(self):
        with mock.patch.object(emby, "douban_ratings_by_keys") as fake:
            out = emby.douban_ratings_for_items(
                FakeServer(), [{"id": "x", "imdb": "", "tmdb": ""}])
        fake.assert_not_called()
        self.assertEqual(out, {})


class ApplyDoubanRatingTest(unittest.TestCase):
    class _Item(object):
        def __init__(self):
            self.ratings = {}

        def setInfo(self, *a, **k):
            pass

        def addStreamInfo(self, *a, **k):
            pass

        def setProperty(self, *a, **k):
            pass

        def setRating(self, kind, value):
            self.ratings[kind] = value

    def test_sets_douban_rating_without_overwriting_default(self):
        li = self._Item()
        kodi.apply_video_info(li, {"name": "x", "type": "Movie", "rating": 7.8},
                              douban_rating=8.2)
        self.assertEqual(li.ratings, {"douban": 8.2})

    def test_missing_rating_is_ignored(self):
        li = self._Item()
        kodi.apply_video_info(li, {"name": "x", "type": "Movie"})
        self.assertEqual(li.ratings, {})


if __name__ == "__main__":
    unittest.main()

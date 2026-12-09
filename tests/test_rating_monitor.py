# -*- coding: utf-8 -*-
"""焦点补分：只测不依赖 Kodi 的判定逻辑。

真正出分留给实机 JSON-RPC 验证（见 skin.mistuary docs 交接）。
"""

from __future__ import annotations

import unittest

from lib import rating_monitor


class EligibleTests(unittest.TestCase):
    def test_library_movie_ok(self):
        self.assertTrue(rating_monitor.is_eligible("151", "movie", "风声"))

    def test_library_tvshow_ok(self):
        self.assertTrue(rating_monitor.is_eligible("91", "tvshow", "可能的爱"))

    def test_no_dbid_skipped(self):
        """Emby 动态条目没有库 id，走详情页 onload 传 imdb 的路径。"""
        self.assertFalse(rating_monitor.is_eligible("", "movie", "某片"))

    def test_non_numeric_dbid_skipped(self):
        self.assertFalse(rating_monitor.is_eligible("tt123", "movie", "某片"))

    def test_zero_dbid_skipped(self):
        self.assertFalse(rating_monitor.is_eligible("0", "movie", "某片"))

    def test_episode_skipped(self):
        self.assertFalse(rating_monitor.is_eligible("12", "episode", "第1集"))

    def test_season_skipped(self):
        self.assertFalse(rating_monitor.is_eligible("12", "season", "第1季"))

    def test_tag_skipped(self):
        self.assertFalse(rating_monitor.is_eligible("12", "tag", "动作"))

    def test_no_title_skipped(self):
        self.assertFalse(rating_monitor.is_eligible("12", "movie", ""))


class DebounceTests(unittest.TestCase):
    A = ("151", "movie", "风声", "2020")
    B = ("746", "movie", "可能的爱", "2024")

    def test_first_seen_only_records_pending(self):
        fetch, pending = rating_monitor.should_fetch(self.A, None, None, 100.0)
        self.assertFalse(fetch)
        self.assertEqual(pending[0], self.A)

    def test_fetches_after_settle(self):
        fetch, pending = rating_monitor.should_fetch(
            self.A, (self.A, 100.0), None, 100.41
        )
        self.assertTrue(fetch)
        self.assertIsNone(pending)

    def test_does_not_fetch_during_scroll(self):
        fetch, pending = rating_monitor.should_fetch(
            self.A, (self.A, 100.0), None, 100.1
        )
        self.assertFalse(fetch)
        self.assertEqual(pending[0], self.A)

    def test_focus_change_restarts_settle(self):
        fetch, pending = rating_monitor.should_fetch(
            self.B, (self.A, 100.0), None, 100.9
        )
        self.assertFalse(fetch)
        self.assertEqual(pending[0], self.B)

    def test_already_published_is_skipped(self):
        fetch, pending = rating_monitor.should_fetch(self.A, None, self.A, 200.0)
        self.assertFalse(fetch)
        self.assertIsNone(pending)

    def test_refocus_after_other_item_fetches_again(self):
        """切走再切回：published 还是 B，A 要重新补（命中缓存不发网络）。"""
        fetch, pending = rating_monitor.should_fetch(
            self.A, (self.A, 100.0), self.B, 100.41
        )
        self.assertTrue(fetch)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
import sys
import types
import unittest
from unittest import mock

from lib import video_action


class ResolveActionTest(unittest.TestCase):
    def test_play_modes(self):
        self.assertEqual(video_action.resolve_action(8, 1), ("play", "ask"))
        self.assertEqual(video_action.resolve_action(8, 2), ("play", "resume"))
        self.assertEqual(video_action.resolve_action(8, 4), ("play", "start"))

    def test_non_play_modes(self):
        self.assertEqual(video_action.resolve_action(3, 1), ("info", ""))
        self.assertEqual(video_action.resolve_action(7, 1), ("queue", ""))
        self.assertEqual(video_action.resolve_action(0, 1), ("choose", ""))

    def test_unknown_defaults_to_play_ask(self):
        self.assertEqual(video_action.resolve_action(99, 99), ("play", "ask"))


class ChooseActionTest(unittest.TestCase):
    def test_maps_dialog_choices(self):
        self.assertEqual(video_action.choose_action(0), "play")
        self.assertEqual(video_action.choose_action(1), "info")
        self.assertEqual(video_action.choose_action(2), "queue")
        self.assertEqual(video_action.choose_action(-1), "")


class RunActionTest(unittest.TestCase):
    def setUp(self):
        self.builtins = []
        self.rpc_calls = []
        self.choice = -1
        self.dialog_calls = []
        self.select = 8
        self.play = 1
        self.home_active = True
        self.cancelled = False
        self.dbid = 0

        fake_xbmc = types.SimpleNamespace(
            executebuiltin=self.builtins.append,
            getInfoLabel=lambda label: "D:/Movies/a.mkv" if label == "ListItem.Path" else "",
            getLocalizedString=lambda string_id: str(string_id),
            getCondVisibility=lambda condition: self.home_active,
            sleep=lambda milliseconds: None,
        )

        class Window:
            def __init__(self, window_id):
                self.window_id = window_id

            def getProperty(inner, name):
                if name == video_action.HOME_CANCEL_PROPERTY:
                    return "true" if self.cancelled else ""
                if name == video_action.HOME_DBID_PROPERTY:
                    return str(self.dbid) if self.dbid else ""
                return ""

            def clearProperty(inner, name):
                if name == video_action.HOME_CANCEL_PROPERTY:
                    self.cancelled = False

        class Dialog:
            def select(inner, heading, labels):
                self.dialog_calls.append((heading, labels))
                return self.choice

        fake_xbmcgui = types.SimpleNamespace(Window=Window, Dialog=Dialog)

        def fake_rpc(method, params=None):
            self.rpc_calls.append((method, params))
            if method == "Settings.GetSettingValue":
                value = self.select if params["setting"] == "myvideos.selectaction" else self.play
                return {"result": {"value": value}}
            return {"result": "OK"}

        self.patches = [
            mock.patch.dict(sys.modules, {"xbmc": fake_xbmc, "xbmcgui": fake_xbmcgui}),
            mock.patch.object(video_action, "_jsonrpc", side_effect=fake_rpc),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()

    def _play_calls(self):
        return [params for method, params in self.rpc_calls
                if method == "Input.ExecuteAction" and params == {"action": "play"}]

    def test_info_uses_current_focused_item_without_dbid(self):
        self.select = 3
        self.assertTrue(video_action.run_action())
        self.assertEqual(self.builtins, [])
        self.assertIn(("Input.ExecuteAction", {"action": "info"}), self.rpc_calls)

    def test_info_uses_current_focused_item_with_dbid(self):
        self.select = 3
        self.dbid = 42
        self.assertTrue(video_action.run_action())
        self.assertEqual(self.builtins, [])
        self.assertIn(("Input.ExecuteAction", {"action": "info"}), self.rpc_calls)

    def test_queue_uses_video_playlist(self):
        self.select = 7
        self.assertTrue(video_action.run_action())
        self.assertIn(("Playlist.Add", {"playlistid": 1,
                                       "item": {"file": "D:/Movies/a.mkv"}}), self.rpc_calls)

    def test_choose_opens_selection_dialog(self):
        self.select = 0
        self.choice = 1
        self.assertTrue(video_action.run_action())
        self.assertEqual(self.builtins, [])
        self.assertIn(("Input.ExecuteAction", {"action": "info"}), self.rpc_calls)

    def test_choose_play_requests_native_play_action(self):
        self.select = 0
        self.choice = 0
        self.play = 2
        self.assertTrue(video_action.run_action())
        self.assertEqual(self._play_calls(), [{"action": "play"}])

    def test_native_play_action_handles_all_play_actions(self):
        for play_action in (1, 2, 4):
            with self.subTest(play_action=play_action):
                self.rpc_calls.clear()
                self.play = play_action
                self.assertTrue(video_action.run_action())
                self.assertEqual(self._play_calls(), [{"action": "play"}])
                self.assertEqual(self.dialog_calls, [])

    def test_tvshow_uses_native_play_action(self):
        path = "videodb://tvshows/titles/42/"
        with mock.patch.object(video_action, "_current_path", return_value=path):
            self.assertTrue(video_action.run_action())
        self.assertEqual(self._play_calls(), [{"action": "play"}])
        self.assertEqual(self.dialog_calls, [])

    def test_play_cancels_when_home_is_not_active(self):
        self.home_active = False
        self.play = 2
        self.assertFalse(video_action.run_action())
        self.assertEqual(self._play_calls(), [])

    def test_play_cancelled_before_start(self):
        self.cancelled = True
        self.play = 2
        self.assertTrue(video_action._current_cancelled())
        self.assertFalse(video_action.run_action())
        self.assertEqual(self._play_calls(), [])


if __name__ == "__main__":
    unittest.main()

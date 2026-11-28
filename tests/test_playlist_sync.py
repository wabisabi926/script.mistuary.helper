# -*- coding: utf-8 -*-
import os
import sys
import types
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from lib import playlist_sync


class FollowingEpisodesTest(unittest.TestCase):
    def test_picks_after_current_in_order(self):
        episodes = [
            {"episodeid": 3, "episode": 3},
            {"episodeid": 1, "episode": 1},
            {"episodeid": 2, "episode": 2},
        ]
        picked = playlist_sync.following_episodes(episodes, 1)
        self.assertEqual([e["episodeid"] for e in picked], [2, 3])

    def test_unknown_current_returns_empty(self):
        self.assertEqual(playlist_sync.following_episodes(
            [{"episodeid": 2, "episode": 2}], 0), [])

    def test_bad_episode_numbers_are_skipped(self):
        episodes = [{"episodeid": 1, "episode": "x"}, {"episodeid": 2}, {"episodeid": 3, "episode": 2}]
        picked = playlist_sync.following_episodes(episodes, 1)
        self.assertEqual([e["episodeid"] for e in picked], [3])


class FollowingFilesTest(unittest.TestCase):
    def test_picks_after_current_and_filters_sidecars(self):
        files = ["/m/a.mkv", "/m/a.srt", "/m/b.mp4", "/m/c.nfo"]
        self.assertEqual(playlist_sync.following_files(files, "/m/a.mkv"), ["/m/b.mp4"])

    def test_current_not_found_returns_empty(self):
        self.assertEqual(playlist_sync.following_files(["/m/a.mkv", "/m/b.mp4"], "/m/z.mkv"), [])

    def test_paths_are_normalized(self):
        files = ["D:\\m\\a.mkv", "D:\\m\\b.mp4"]
        self.assertEqual(playlist_sync.following_files(files, "d:/m/a.mkv"), ["D:\\m\\b.mp4"])

    def test_plugin_paths_without_extension_are_playable(self):
        files = ["plugin://video/?id=1", "plugin://video/?id=2"]
        self.assertEqual(playlist_sync.following_files(files, "plugin://video/?id=1"), ["plugin://video/?id=2"])

    def test_audio_files_are_not_added_to_video_folders(self):
        files = ["/m/a.mkv", "/m/b.mp3", "/m/c.flac"]
        self.assertEqual(playlist_sync.following_files(files, "/m/a.mkv"), [])

    def test_audio_folder_picks_only_audio(self):
        files = ["/m/a.mp3", "/m/cover.jpg", "/m/b.flac", "/m/list.m3u", "/m/c.mkv"]
        self.assertEqual(
            playlist_sync.following_files(files, "/m/a.mp3", "audio"),
            ["/m/b.flac"],
        )

    def test_natural_order(self):
        files = ["/m/E10.mkv", "/m/E2.mkv", "/m/E1.mkv"]
        self.assertEqual(
            playlist_sync.following_files(files, "/m/E1.mkv"),
            ["/m/E2.mkv", "/m/E10.mkv"],
        )

    def test_skips_trailers_samples_and_extras(self):
        files = [
            "/m/Movie.mkv",
            "/m/Movie-trailer.mkv",
            "/m/sample.mkv",
            "/m/Behind the Scenes.mkv",
            "/m/Movie.part2.mkv",
        ]
        self.assertEqual(
            playlist_sync.following_files(files, "/m/Movie.mkv"),
            ["/m/Movie.part2.mkv"],
        )

    def test_duplicate_paths_are_kept_once(self):
        files = ["/m/a.mkv", "/m/B.mkv", "/m/b.mkv", "/m/C.mkv"]
        self.assertEqual(
            playlist_sync.following_files(files, "/m/a.mkv"),
            ["/m/B.mkv", "/m/C.mkv"],
        )

    def test_audio_folder_does_not_filter_sample_word(self):
        files = ["/m/01.mp3", "/m/02 sample.mp3"]
        self.assertEqual(
            playlist_sync.following_files(files, "/m/01.mp3", "audio"),
            ["/m/02 sample.mp3"],
        )


    def test_episode_only_filters_movies(self):
        files = [
            "/tv/Show.S01E01.mkv",
            "/tv/Show.S01E02.mkv",
            "/tv/Movie.mkv",
            "/tv/Show.S01E03.mkv",
        ]
        self.assertEqual(
            playlist_sync.following_files(
                files, "/tv/Show.S01E01.mkv", episode_only=True),
            ["/tv/Show.S01E02.mkv", "/tv/Show.S01E03.mkv"],
        )


class LooksLikeEpisodeFileTest(unittest.TestCase):
    def test_common_episode_names(self):
        for path in ("/tv/Show.S01E02.mkv", "/tv/Show - 1x03.mkv",
                     "/tv/第 4 集.mkv"):
            self.assertTrue(playlist_sync.looks_like_episode_file(path), path)

    def test_movie_names_are_not_episodes(self):
        for path in ("/movies/Movie.2024.2160p.mkv", "/movies/1917.mkv",
                     "/movies/Show.mkv"):
            self.assertFalse(playlist_sync.looks_like_episode_file(path), path)


class AddEpisodesTest(unittest.TestCase):
    def test_dedupes_episode_ids_files_and_current_file(self):
        calls = []
        old = playlist_sync._rpc
        playlist_sync._rpc = lambda method, params: (calls.append(params["item"]) or "OK")
        try:
            episodes = [
                {"episodeid": 2, "file": "/tv/e02.mkv"},
                {"episodeid": 2, "file": "/tv/e02.mkv"},
                {"episodeid": 3, "file": "/tv/e02.mkv"},
                {"episodeid": 4, "file": "/tv/e01.mkv"},
                {"episodeid": 5, "file": "/tv/e05.mkv"},
            ]
            added = playlist_sync._add_episodes(0, episodes, "/tv/e01.mkv")
        finally:
            playlist_sync._rpc = old
        self.assertEqual(added, 2)
        self.assertEqual(calls, [{"episodeid": 2}, {"episodeid": 5}])


class NextSeasonTest(unittest.TestCase):
    def test_first_unwatched_episode_of_next_season(self):
        old_details, old_eps = playlist_sync.episode_details, playlist_sync.season_episodes
        playlist_sync.episode_details = lambda eid: {"tvshowid": 7, "season": 1}
        playlist_sync.season_episodes = lambda tvshowid, season: [
            {"episodeid": 9, "episode": 1, "playcount": 1},
            {"episodeid": 10, "episode": 2, "playcount": 0},
            {"episodeid": 11, "episode": 3, "playcount": 0},
        ]
        try:
            item = {"type": "episode", "id": 5, "season": 1, "episode": 10, "file": "/tv/e10.mkv"}
            picked = playlist_sync.next_season_targets(item)
        finally:
            playlist_sync.episode_details, playlist_sync.season_episodes = old_details, old_eps
        self.assertEqual([e["episodeid"] for e in picked], [10])

    def test_all_watched_next_season_returns_empty(self):
        old_details, old_eps = playlist_sync.episode_details, playlist_sync.season_episodes
        playlist_sync.episode_details = lambda eid: {"tvshowid": 7, "season": 1}
        playlist_sync.season_episodes = lambda tvshowid, season: [
            {"episodeid": 9, "episode": 1, "playcount": 2},
            {"episodeid": 10, "episode": 2, "playcount": 1},
        ]
        try:
            picked = playlist_sync.next_season_targets(
                {"type": "episode", "id": 5, "season": 1, "episode": 10})
        finally:
            playlist_sync.episode_details, playlist_sync.season_episodes = old_details, old_eps
        self.assertEqual(picked, [])

    def test_no_next_season_returns_empty(self):
        old_details, old_eps = playlist_sync.episode_details, playlist_sync.season_episodes
        playlist_sync.episode_details = lambda eid: {"tvshowid": 7, "season": 1}
        playlist_sync.season_episodes = lambda tvshowid, season: []
        try:
            picked = playlist_sync.next_season_targets(
                {"type": "episode", "id": 5, "season": 1, "episode": 10})
        finally:
            playlist_sync.episode_details, playlist_sync.season_episodes = old_details, old_eps
        self.assertEqual(picked, [])


class SeasonEpisodesRequestTest(unittest.TestCase):
    def test_requests_playcount_for_next_unwatched(self):
        seen = {}
        old = playlist_sync._rpc
        playlist_sync._rpc = lambda method, params: (seen.update(params) or {"episodes": []})
        try:
            playlist_sync.season_episodes(7, 2)
        finally:
            playlist_sync._rpc = old
        self.assertIn("playcount", seen["properties"])


class SettingsDependencyTest(unittest.TestCase):
    def test_next_season_depends_on_season_completion(self):
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                            "resources", "settings.xml")
        root = ET.parse(path).getroot()
        setting = root.find(".//setting[@id='playlist_completion_next_season']")
        self.assertIsNotNone(setting)
        dependency = setting.find("./dependencies/dependency[@setting='playlist_completion_season']")
        self.assertIsNotNone(dependency)


class ShouldExtendTest(unittest.TestCase):
    def test_only_single_item_and_any_switch(self):
        self.assertFalse(playlist_sync.should_extend(False, False, 1))
        self.assertTrue(playlist_sync.should_extend(True, False, 1))
        self.assertTrue(playlist_sync.should_extend(False, True, 1))
        self.assertTrue(playlist_sync.should_extend(True, True, 1))
        self.assertFalse(playlist_sync.should_extend(True, True, 2))
        self.assertFalse(playlist_sync.should_extend(True, True, "x"))


class ChooseModeTest(unittest.TestCase):
    def test_library_episode_uses_season(self):
        self.assertEqual(
            playlist_sync.choose_mode("video", {"type": "episode"}, True, True),
            "season",
        )

    def test_library_episode_does_not_fall_back_to_folder(self):
        self.assertIsNone(
            playlist_sync.choose_mode("video", {"type": "episode"}, False, True),
        )

    def test_filemanager_episode_uses_folder(self):
        self.assertEqual(
            playlist_sync.choose_mode(
                "video", {"type": "unknown", "file": "/tv/Show.S01E02.mkv"},
                False, True, from_filemanager=True),
            "folder_episodes",
        )

    def test_filemanager_movie_does_not_use_folder(self):
        self.assertIsNone(
            playlist_sync.choose_mode(
                "video", {"type": "unknown", "file": "/movies/Movie.mkv"},
                False, True, from_filemanager=True),
        )

    def test_filemanager_audio_uses_folder(self):
        self.assertEqual(
            playlist_sync.choose_mode(
                "audio", {"type": "song", "file": "/music/01.flac"},
                False, True, from_filemanager=True),
            "folder",
        )

    def test_library_audio_does_not_use_folder(self):
        self.assertIsNone(
            playlist_sync.choose_mode("audio", {"type": "song"}, False, True),
        )

    def test_nothing_enabled(self):
        self.assertIsNone(playlist_sync.choose_mode("video", {"type": "episode"}, False, False))


class FolderFilesTest(unittest.TestCase):
    def test_lists_files_with_xbmcvfs(self):
        fake = types.SimpleNamespace(
            listdir=lambda path: (["subdir"], ["a.mkv", "b.mp3"]))
        with mock.patch.dict(sys.modules, {"xbmcvfs": fake}):
            self.assertEqual(
                playlist_sync.folder_files("D:/media"),
                ["D:/media/a.mkv", "D:/media/b.mp3"],
            )

    def test_list_error_returns_empty(self):
        fake = types.SimpleNamespace(
            listdir=lambda path: (_ for _ in ()).throw(OSError("offline")))
        with mock.patch.dict(sys.modules, {"xbmcvfs": fake}):
            self.assertEqual(playlist_sync.folder_files("dav://nas/media"), [])


class FolderPathTest(unittest.TestCase):
    def test_uses_folderpath_first(self):
        item = {"folderpath": "/m/", "file": "/m/a.mkv"}
        self.assertEqual(playlist_sync.folder_path_for(item), "/m")

    def test_falls_back_to_local_file_directory(self):
        self.assertEqual(playlist_sync.folder_path_for({"file": "D:\\m\\a.mkv"}), "D:/m")

    def test_falls_back_to_dav_directory(self):
        self.assertEqual(
            playlist_sync.folder_path_for({"file": "dav://nas/music/01.m4a"}),
            "dav://nas/music",
        )

    def test_plugin_path_without_folder_is_ignored(self):
        self.assertEqual(playlist_sync.folder_path_for({"file": "plugin://video/?id=1"}), "")

    def test_http_stream_is_not_listed_as_folder(self):
        self.assertEqual(playlist_sync.folder_path_for({"file": "http://x/video.mkv"}), "")


class ItemMediaKindTest(unittest.TestCase):
    def test_item_type_wins(self):
        self.assertEqual(playlist_sync.item_media_kind({"type": "song", "file": "/m/a.mkv"}), "audio")
        self.assertEqual(playlist_sync.item_media_kind({"type": "episode", "file": "/m/a.mp3"}), "video")

    def test_unknown_type_falls_back_to_extension(self):
        self.assertEqual(playlist_sync.item_media_kind({"type": "unknown", "file": "/m/a.m4a"}), "audio")
        self.assertEqual(playlist_sync.item_media_kind({"type": "unknown", "file": "/m/a.mkv"}), "video")

    def test_plugin_path_falls_back_to_player_type(self):
        self.assertEqual(playlist_sync.item_media_kind({"file": "plugin://x/?id=1"}, "audio"), "audio")
        self.assertEqual(playlist_sync.item_media_kind({"file": "plugin://x/?id=1"}, "video"), "video")


class IsEpisodeTest(unittest.TestCase):
    def test_type_or_season_episode(self):
        self.assertTrue(playlist_sync.is_episode({"type": "episode"}))
        self.assertTrue(playlist_sync.is_episode({"season": 1, "episode": 2}))
        self.assertFalse(playlist_sync.is_episode({"season": 1, "episode": 0}))
        self.assertFalse(playlist_sync.is_episode({"type": "movie"}))

    def test_movie_minus_one_values_are_not_episodes(self):
        self.assertFalse(playlist_sync.is_episode({"type": "unknown", "season": -1, "episode": -1}))
        self.assertFalse(playlist_sync.is_episode({"season": -1, "episode": 3}))


class _Log:
    def debug(self, *args):
        pass

    def error(self, *args):
        pass


class ExtendPlaylistTest(unittest.TestCase):
    def _patch(self, **kwargs):
        self._old = {name: getattr(playlist_sync, name) for name in kwargs}
        for name, value in kwargs.items():
            setattr(playlist_sync, name, value)

    def tearDown(self):
        for name, value in getattr(self, "_old", {}).items():
            setattr(playlist_sync, name, value)

    def test_current_item_requests_only_allowed_fields(self):
        seen = {}

        def fake_rpc(method, params):
            seen["method"] = method
            seen.update(params)
            return {"item": {"id": 7, "type": "song", "file": "/m/a.m4a"}}

        self._patch(_rpc=fake_rpc)
        item = playlist_sync.current_item(0)
        self.assertEqual(seen["method"], "Player.GetItem")
        self.assertEqual(seen["playerid"], 0)
        self.assertEqual(set(seen["properties"]), {"title", "season", "episode", "file"})
        self.assertEqual(item["file"], "/m/a.m4a")

    def test_audio_folder_completion_adds_following_tracks(self):
        calls = []

        self._patch(
            player_context=lambda: (0, 0, "audio"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {"type": "song", "file": "dav://nas/music/01.m4a"},
            folder_files=lambda folder: [
                "dav://nas/music/01.m4a",
                "dav://nas/music/02.m4a",
                "dav://nas/music/cover.jpg",
            ],
            _rpc=lambda method, params: (calls.append((method, params)) or "OK"),
            log=_Log(),
        )
        added = playlist_sync.extend_playlist(False, True, from_filemanager=True)
        self.assertEqual(added, 1)
        self.assertEqual(calls, [(
            "Playlist.Add",
            {"playlistid": 0, "item": {"file": "dav://nas/music/02.m4a"}},
        )])

    def test_last_episode_adds_next_season_first(self):
        calls = []
        self._patch(
            player_context=lambda: (1, 1, "video"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {
                "id": 5, "type": "episode", "season": 1, "episode": 10, "file": "/tv/e10.mkv",
            },
            season_targets=lambda item: [],
            next_season_targets=lambda item: [{"episodeid": 9, "file": "/tv/s02e01.mkv"}],
            folder_files=lambda folder: (_ for _ in ()).throw(AssertionError("no folder fallback")),
            _rpc=lambda method, params: (calls.append((method, params)) or "OK"),
            log=_Log(),
        )
        added = playlist_sync.extend_playlist(True, False, True)
        self.assertEqual(added, 1)
        self.assertEqual(calls, [(
            "Playlist.Add",
            {"playlistid": 1, "item": {"episodeid": 9}},
        )])

    def test_last_episode_does_not_add_next_season_when_disabled(self):
        self._patch(
            player_context=lambda: (1, 1, "video"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {
                "id": 5, "type": "episode", "season": 1, "episode": 10, "file": "/tv/e10.mkv",
            },
            season_targets=lambda item: [],
            next_season_targets=lambda item: (_ for _ in ()).throw(AssertionError("must not run")),
            _rpc=lambda method, params: "OK",
            log=_Log(),
        )
        self.assertEqual(playlist_sync.extend_playlist(True, False), 0)

    def test_episode_prefers_season_over_folder(self):
        calls = []

        def fail_folder(folder):
            raise AssertionError("folder completion must not run for a season episode")

        self._patch(
            player_context=lambda: (1, 1, "video"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {
                "id": 5, "type": "episode", "season": 1, "episode": 2, "file": "/tv/s01e02.mkv",
            },
            season_targets=lambda item: [{"episodeid": 6}],
            folder_files=fail_folder,
            _rpc=lambda method, params: (calls.append((method, params)) or "OK"),
            log=_Log(),
        )
        added = playlist_sync.extend_playlist(True, True)
        self.assertEqual(added, 1)
        self.assertEqual(calls, [(
            "Playlist.Add",
            {"playlistid": 1, "item": {"episodeid": 6}},
        )])

    def test_filemanager_episode_without_library_data_uses_folder(self):
        calls = []

        self._patch(
            player_context=lambda: (1, 1, "video"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {
                "type": "unknown", "season": -1, "episode": -1,
                "file": "/tv/Show.S01E02.mkv",
            },
            folder_files=lambda folder: [
                "/tv/Show.S01E02.mkv", "/tv/Show.S01E03.mkv", "/tv/Movie.mkv",
            ],
            _rpc=lambda method, params: (calls.append((method, params)) or "OK"),
            log=_Log(),
        )
        added = playlist_sync.extend_playlist(False, True, from_filemanager=True)
        self.assertEqual(added, 1)
        self.assertEqual(calls, [(
            "Playlist.Add",
            {"playlistid": 1, "item": {"file": "/tv/Show.S01E03.mkv"}},
        )])

    def test_library_episode_without_season_data_does_not_use_folder(self):
        calls = []

        def fail_folder(folder):
            raise AssertionError("library episode must not use folder fallback")

        self._patch(
            player_context=lambda: (1, 1, "video"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {
                "type": "episode", "season": None, "episode": None,
                "file": "/tv/s01e02.mkv",
            },
            folder_files=fail_folder,
            _rpc=lambda method, params: (calls.append((method, params)) or "OK"),
            log=_Log(),
        )
        self.assertEqual(playlist_sync.extend_playlist(True, True), 0)
        self.assertEqual(calls, [])

    def test_movie_with_minus_one_season_does_not_use_folder(self):
        calls = []

        def fail_folder(folder):
            raise AssertionError("movie folder completion must not run")

        self._patch(
            player_context=lambda: (1, 1, "video"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {
                "type": "movie", "season": -1, "episode": -1, "file": "/movies/a.mkv",
            },
            folder_files=fail_folder,
            _rpc=lambda method, params: (calls.append((method, params)) or "OK"),
            log=_Log(),
        )
        self.assertEqual(playlist_sync.extend_playlist(True, True), 0)
        self.assertEqual(calls, [])

    def test_unknown_video_does_not_queue_folder(self):
        calls = []

        def fail_folder(folder):
            raise AssertionError("unknown video folder completion must not run")

        self._patch(
            player_context=lambda: (1, 1, "video"),
            playlist_length=lambda playlistid: 1,
            current_item=lambda playerid: {
                "type": "unknown", "season": -1, "episode": -1, "file": "/movies/a.mkv",
            },
            folder_files=fail_folder,
            _rpc=lambda method, params: (calls.append((method, params)) or "OK"),
            log=_Log(),
        )
        self.assertEqual(playlist_sync.extend_playlist(False, True), 0)
        self.assertEqual(calls, [])


class LooksLikeVideoTest(unittest.TestCase):
    def test_extensions(self):
        self.assertTrue(playlist_sync.looks_like_video("/m/a.mkv"))
        self.assertTrue(playlist_sync.looks_like_video("/m/a.MP4"))
        self.assertFalse(playlist_sync.looks_like_video("/m/a.srt"))
        self.assertFalse(playlist_sync.looks_like_video("/m/a.nfo"))
        self.assertFalse(playlist_sync.looks_like_video("/m/a.mp3"))
        self.assertFalse(playlist_sync.looks_like_video(""))
        self.assertTrue(playlist_sync.looks_like_video("plugin://video/?id=1"))
        self.assertTrue(playlist_sync.looks_like_video("/m/a.mkv?dl=1"))


class LooksLikeAudioTest(unittest.TestCase):
    def test_extensions(self):
        self.assertTrue(playlist_sync.looks_like_audio("/m/a.mp3"))
        self.assertTrue(playlist_sync.looks_like_audio("/m/a.FLAC"))
        self.assertTrue(playlist_sync.looks_like_audio("/m/a.m4a?token=1"))
        self.assertFalse(playlist_sync.looks_like_audio("/m/a.mkv"))
        self.assertFalse(playlist_sync.looks_like_audio("/m/a.jpg"))
        self.assertFalse(playlist_sync.looks_like_audio(""))
        self.assertTrue(playlist_sync.looks_like_audio("plugin://music/?id=1"))


if __name__ == "__main__":
    unittest.main()

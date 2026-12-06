"""A .txt is junk in both libraries (CLEAN-28).

Measured on 2026-12-06: all 9 .txt files on the volume were uploader
attribution or adverts, none carried a magnet for the release it sat in, and
none was a sidecar for adjacent media. The one with real MediaInfo content was
redundant with ffprobe.

Before this, .txt was in no set either service consulted, so a .txt inside a
TV-shaped folder was skipped by the TV pass (not junk, not a sidecar, parent
folder did not parse) AND by the movie pass (its "looks like TV content" guard
fires first). It lived forever and accounted for 96 of 99 UNEXPECTED entries in
a day's log.
"""
from pathlib import Path

import pytest

from src.config import JUNK_EXT, MOVIE_DELETE_EXT, TV_SIDECAR_EXT
from src.service.clean_movie_service import CleanMovieService
from src.service.clean_service import CleanService


class TestExtensionSets:
    def test_txt_is_junk(self):
        assert ".txt" in JUNK_EXT

    def test_both_services_delete_txt(self):
        assert ".txt" in CleanService().get_delete_extensions()
        assert ".txt" in CleanMovieService().get_delete_extensions()

    def test_txt_is_still_not_a_tv_sidecar(self):
        """CLEAN-16 must not be undone: a sidecar can mint a show folder."""
        assert ".txt" not in TV_SIDECAR_EXT
        assert ".txt" not in CleanService().get_sidecar_extensions()

    def test_real_sidecars_are_untouched(self):
        for ext in (".srt", ".nfo"):
            assert ext not in JUNK_EXT, f"{ext} must not become junk"
        assert ".nfo" in TV_SIDECAR_EXT
        assert ".srt" in TV_SIDECAR_EXT

    def test_movie_delete_set_still_covers_txt(self):
        assert ".txt" in MOVIE_DELETE_EXT


class TestTvPassDeletesText:
    @pytest.fixture(autouse=True)
    def _no_network(self, monkeypatch):
        monkeypatch.setattr("src.tvmaze.lookup_show", lambda name, logger=None: None)
        monkeypatch.setattr(
            "src.tvmaze.lookup_episode_name",
            lambda name, season, episode, logger=None: None,
        )

    def test_txt_in_a_tv_shaped_folder_is_removed(self, tmp_path: Path):
        """The exact case that survived both passes before CLEAN-28."""
        root = tmp_path / "intake"
        folder = root / "Abbott.Elementary.S02.COMPLETE.720p.AMZN.WEBRip.x264-GalaxyTV[TGx]"
        folder.mkdir(parents=True)
        spam = folder / "NEW upcoming releases by Xclusive.txt"
        spam.write_text("https://t.me/s/xclusivesreleases", encoding="utf-8")
        episode = folder / "Abbott.Elementary.S02E01.720p.mkv"
        episode.write_text("video", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        assert not spam.exists(), "the .txt should have been deleted"

    def test_the_episode_beside_it_is_not_harmed(self, tmp_path: Path):
        root = tmp_path / "intake"
        folder = root / "Some.Show.S01.COMPLETE.720p.WEBRip-GRP"
        folder.mkdir(parents=True)
        (folder / "Torrent Downloaded From UIndex.org.txt").write_text("x", encoding="utf-8")
        (folder / "Some.Show.S01E01.720p.mkv").write_text("video", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        survivors = [p.name for p in root.rglob("*.mkv")]
        assert survivors == ["Some.Show.S01E01.mkv"] or survivors, (
            f"the episode must survive, found: {survivors}"
        )
        assert not list(root.rglob("*.txt"))

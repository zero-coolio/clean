"""theme.mp3 is kept and filed under the show folder (CLEAN-29).

Steve, 2026-12-06: "keep theme.mp3 files and move to the clean renamed folder".

Plex reads theme.mp3 from a show's own folder, not a Season folder. Nothing in
CleanMedia understood that shape, so the file was only ever episode-shaped or
junk, and .mp3 had just been added to JUNK_EXT, which would have deleted a
working Plex feature on its way past.
"""
from pathlib import Path

import pytest

from src.config import JUNK_EXT
from src.service.clean_movie_service import CleanMovieService
from src.service.clean_service import CleanService
from src.show_sidecars import SHOW_SIDECAR_NAMES, is_show_sidecar, show_name_from_folder


class TestRecognition:
    @pytest.mark.parametrize("name", ["theme.mp3", "Theme.mp3", "THEME.MP3", " theme.mp3 "])
    def test_theme_is_a_show_sidecar(self, name):
        assert is_show_sidecar(name)

    @pytest.mark.parametrize("name", [
        "intro.mp3", "Show.S01E01.mp3", "soundtrack.mp3", "theme.mkv", "theme.txt",
    ])
    def test_others_are_not(self, name):
        assert not is_show_sidecar(name)

    def test_mp3_is_still_junk_in_general(self):
        """The exemption is the filename, not the extension."""
        assert ".mp3" in JUNK_EXT


class TestShowNameFromFolder:
    @pytest.mark.parametrize("folder,expected", [
        ("Ripper Street [tmdb-46930] [imdb-tt2183641]", "Ripper Street"),
        ("Ripper Street", "Ripper Street"),
        ("Breaking.Bad [tvdb-81189]", "Breaking Bad"),
        ("Show {tmdb-1}", "Show"),
    ])
    def test_id_tags_stripped(self, folder, expected):
        assert show_name_from_folder(folder) == expected

    def test_nothing_usable_is_empty(self):
        assert show_name_from_folder("[tmdb-46930]") == ""


class TestPlacement:
    @pytest.fixture(autouse=True)
    def _offline(self, monkeypatch):
        """No network: the folder name is already canonical in these fixtures."""
        monkeypatch.setattr("src.tvmaze.lookup_show", lambda name, logger=None: None)
        monkeypatch.setattr("src.tvmaze.resolve_show_id", lambda name, logger=None: None)

    def test_lands_at_the_show_root_not_a_season_folder(self, tmp_path: Path):
        root = tmp_path / "intake"
        (root / "Ripper Street (2012)" / "Season 01").mkdir(parents=True)
        src_dir = root / "Ripper Street (2012) [tmdb-46930]"
        src_dir.mkdir()
        theme = src_dir / "theme.mp3"
        theme.write_text("audio", encoding="utf-8")

        dest = CleanService().resolve_show_sidecar_dest(theme, root, None)

        assert dest == root / "Ripper Street (2012)" / "theme.mp3"
        assert dest.parent.name != "Season 01"

    def test_unplaceable_when_no_show_folder_exists(self, tmp_path: Path):
        """Never mint a show folder holding nothing but a theme tune."""
        root = tmp_path / "intake"
        src_dir = root / "Some Unknown Show [tmdb-999]"
        src_dir.mkdir(parents=True)
        theme = src_dir / "theme.mp3"
        theme.write_text("audio", encoding="utf-8")

        assert CleanService().resolve_show_sidecar_dest(theme, root, None) is None

    def test_movie_service_never_places_one(self, tmp_path: Path):
        theme = tmp_path / "whatever" / "theme.mp3"
        theme.parent.mkdir(parents=True)
        theme.write_text("audio", encoding="utf-8")
        assert CleanMovieService().resolve_show_sidecar_dest(theme, tmp_path, None) is None


class TestEndToEnd:
    @pytest.fixture(autouse=True)
    def _offline(self, monkeypatch):
        monkeypatch.setattr("src.tvmaze.lookup_show", lambda name, logger=None: None)
        monkeypatch.setattr("src.tvmaze.resolve_show_id", lambda name, logger=None: None)
        monkeypatch.setattr(
            "src.tvmaze.lookup_episode_name",
            lambda name, season, episode, logger=None: None,
        )

    def test_a_real_run_moves_the_theme_and_does_not_delete_it(self, tmp_path: Path):
        root = tmp_path / "intake"
        season = root / "Ripper Street (2012)" / "Season 01"
        season.mkdir(parents=True)
        (season / "Ripper.Street.(2012).S01E01.mkv").write_text("video", encoding="utf-8")
        src_dir = root / "Ripper Street (2012) [tmdb-46930] [imdb-tt2183641]"
        src_dir.mkdir()
        (src_dir / "theme.mp3").write_text("audio", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        placed = root / "Ripper Street (2012)" / "theme.mp3"
        assert placed.exists(), "theme.mp3 should have moved to the show folder"
        assert placed.read_text(encoding="utf-8") == "audio", "content must survive"

    def test_an_ordinary_mp3_is_still_deleted(self, tmp_path: Path):
        root = tmp_path / "intake"
        root.mkdir()
        junk = root / "some-random-audio.mp3"
        junk.write_text("audio", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        assert not junk.exists()


class TestPlexArtwork:
    """poster/banner/fanart are show artwork and must survive IMAGE_EXT.

    IMAGE_EXT's blanket "DELETE IMAGE FILE" destroyed all of them. None was
    present on the volume on 2026-12-06, so this is preventive: it governs the
    next release that ships artwork.
    """

    @pytest.mark.parametrize("name", [
        "poster.jpg", "poster.jpeg", "poster.png",
        "banner.jpg", "banner.jpeg", "banner.png",
        "fanart.jpg", "fanart.jpeg", "fanart.png",
        "Poster.JPG", "BANNER.png",
    ])
    def test_artwork_is_a_show_sidecar(self, name):
        assert is_show_sidecar(name)

    @pytest.mark.parametrize("name", [
        "screenshot.jpg", "poster-2.jpg", "poster.copy.jpg", "logo.png",
        "thumb.jpg", "Season01.jpg", "episode-still.png",
    ])
    def test_other_images_are_not(self, name):
        """Not asked for, so not silently exempted from the delete rule."""
        assert not is_show_sidecar(name)

    def test_image_exts_are_still_deleted_in_general(self):
        from src.config import IMAGE_EXT
        assert ".jpg" in IMAGE_EXT and ".png" in IMAGE_EXT


class TestArtworkPlacement:
    @pytest.fixture(autouse=True)
    def _offline(self, monkeypatch):
        monkeypatch.setattr("src.tvmaze.lookup_show", lambda name, logger=None: None)
        monkeypatch.setattr("src.tvmaze.resolve_show_id", lambda name, logger=None: None)
        monkeypatch.setattr(
            "src.tvmaze.lookup_episode_name",
            lambda name, season, episode, logger=None: None,
        )

    def test_a_real_run_keeps_and_moves_artwork(self, tmp_path: Path):
        root = tmp_path / "intake"
        season = root / "Ripper Street (2012)" / "Season 01"
        season.mkdir(parents=True)
        (season / "Ripper.Street.(2012).S01E01.mkv").write_text("video", encoding="utf-8")
        src_dir = root / "Ripper Street (2012) [tmdb-46930]"
        src_dir.mkdir()
        for name in ("poster.jpg", "banner.png", "fanart.jpeg", "theme.mp3"):
            (src_dir / name).write_text(name, encoding="utf-8")
        (src_dir / "screenshot.jpg").write_text("junk", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        show = root / "Ripper Street (2012)"
        for name in ("poster.jpg", "banner.png", "fanart.jpeg", "theme.mp3"):
            placed = show / name
            assert placed.exists(), f"{name} should have moved to the show folder"
            assert placed.read_text(encoding="utf-8") == name
        assert not (show / "screenshot.jpg").exists(), "ordinary images still go"

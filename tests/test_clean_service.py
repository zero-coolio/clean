#!/usr/bin/env python3
"""Tests for CleanService (TV)."""
import os
import time
import pytest
from pathlib import Path

from src.service.clean_service import (
    CleanService,
    parse_episode_from_string,
    episode_title_suffix,
    _has_real_show_text,
)
from src.utils import is_english_subtitle, touch_folder, safe_move


class TestParseEpisodeFromString:
    """Tests for episode parsing."""

    def test_sxxeyy_format(self) -> None:
        """Standard SxxExx format."""
        result = parse_episode_from_string("Letterkenny.S05E01.1080p.HULU.WEBRip.AAC2.0.x264-monkee")
        assert result == ("Letterkenny", "05", "01")

    def test_x_pattern(self) -> None:
        """Alternative 1x01 format."""
        result = parse_episode_from_string("Letterkenny - 5x2 - Super Soft Birthday")
        assert result == ("Letterkenny", "05", "02")

    def test_with_noise_prefix(self) -> None:
        """Handles torrent site prefixes."""
        result = parse_episode_from_string("[rartv]Letterkenny.S05E01.1080p.mkv")
        assert result == ("Letterkenny", "05", "01")

    def test_lowercase_season_episode(self) -> None:
        """Case-insensitive parsing."""
        result = parse_episode_from_string("show.name.s01e01.720p.mkv")
        assert result == ("Show Name", "01", "01")

    def test_no_match_returns_none(self) -> None:
        """Returns None for unparseable strings."""
        result = parse_episode_from_string("random_file.mkv")
        assert result is None

    def test_season_episode_spelled_out(self) -> None:
        """Handles 'Season X Episode Y' format."""
        result = parse_episode_from_string("The Artful Dodger (2023) Season 2 Episode 5- TBA - PrimeWir")
        # The year is present in the input, so it is correctly carried into the
        # canonical show name.
        assert result == ("The Artful Dodger (2023)", "02", "05")

    def test_season_episode_with_dots(self) -> None:
        """Handles dotted 'Season.X.Episode.Y' format."""
        result = parse_episode_from_string("Some.Show.Season.3.Episode.7.720p.mkv")
        assert result == ("Some Show", "03", "07")

    def test_compact_code_three_digit(self) -> None:
        """Handles scene compact code: 3-digit token = season + 2-digit episode."""
        result = parse_episode_from_string("hawaii.five-0.2010.713.hdtv-lol")
        assert result == ("Hawaii Five 0 (2010)", "07", "13")

    def test_compact_code_four_digit(self) -> None:
        """Handles scene compact code: 4-digit token = 2-digit season + episode."""
        result = parse_episode_from_string("South.Park.1314.HDTV.x264-GROUP")
        assert result == ("South Park", "13", "14")

    def test_compact_code_does_not_match_year_or_resolution(self) -> None:
        """A year + resolution (no episode code) must not be parsed as an episode."""
        assert parse_episode_from_string("The.Dark.Knight.2008.1080p.BluRay.x264-GROUP") is None

    def test_explicit_sxxeyy_wins_over_compact(self) -> None:
        """Explicit SxxExx is preferred even when a year is present."""
        result = parse_episode_from_string("Hawaii.Five-0.2010.S07E13.HDTV.x264-LOL")
        assert result == ("Hawaii Five 0 (2010)", "07", "13")

    def test_a_spaced_codec_is_not_an_episode_code(self) -> None:
        """The real one. F1 (2025) was filed as S02E65 of a show named after
        its own release string, because the uploader wrote the codec as "H 265"
        with a space instead of "H.265" or "x265", leaving "265" standalone.
        The delimiter test already rejected x264/x265, where the digits are
        glued to the x; one space walked straight past it."""
        assert parse_episode_from_string(
            "F1 2025 1080p BluRay DDP 5 1 10bit H 265-iVy.mkv"
        ) is None

    @pytest.mark.parametrize("name", [
        "Sinners 2025 1080p BluRay DDP 5 1 10bit H 265-iVy.mkv",
        "Heat 1995 1080p BluRay DDP 5 1 10bit H 264-GRP.mkv",
        "Dune 2021 2160p UHD BluRay DDP 7 1 HDR x 265-GRP.mkv",
    ])
    def test_no_digit_run_after_release_noise_is_an_episode(self, name: str) -> None:
        """Not codec-specific: everything from the first quality marker onward
        is packaging, so no digit run in there is episode numbering."""
        assert parse_episode_from_string(name) is None

    def test_a_compact_code_BEFORE_the_noise_still_parses(self) -> None:
        """The guard is positional, not a blanket ban. These are the releases
        the compact-code rule exists for, and the code precedes the noise."""
        assert parse_episode_from_string("hawaii.five-0.2010.713.hdtv-lol") == \
            ("Hawaii Five 0 (2010)", "07", "13")
        assert parse_episode_from_string("South.Park.1314.HDTV.x264-GROUP") == \
            ("South Park", "13", "14")

    def test_bare_episode_number_seasonless(self) -> None:
        """Seasonless miniseries with a leading-zero episode number -> S01Exx."""
        result = parse_episode_from_string("Horatio Hornblower 03 The Duchess And The Devil 480P H")
        assert result == ("Horatio Hornblower", "01", "03")

    def test_bare_episode_requires_leading_zero(self) -> None:
        """A non-zero-padded number in a title must NOT be read as an episode."""
        assert parse_episode_from_string("Studio 60 on the Sunset Strip 1080p") is None
        assert parse_episode_from_string("Apollo 13 1995 1080p") is None


class TestBuildDest:
    """Tests for destination path building."""

    def test_build_dest(self, tmp_path: Path) -> None:
        """Video files placed in correct structure."""
        dest = CleanService.build_dest(tmp_path, "Letterkenny", "05", "01", ".mkv")
        expected = tmp_path / "Letterkenny" / "Season 05" / "Letterkenny.S05E01.mkv"
        assert dest == expected

    def test_build_sidecar_target(self, tmp_path: Path) -> None:
        """Sidecar files use same naming pattern."""
        sidecar = CleanService.build_sidecar_target(tmp_path, "Letterkenny", "05", "01", "subtitle.srt")
        expected = tmp_path / "Letterkenny" / "Season 05" / "Letterkenny.S05E01.srt"
        assert sidecar == expected

    def test_empty_show_name(self, tmp_path: Path) -> None:
        """Handles empty show name gracefully."""
        dest = CleanService.build_dest(tmp_path, "", "01", "01", ".mkv")
        assert "Unknown Show" in str(dest)


class TestCleanServiceIntegration:
    """Integration tests for the TV cleaning process."""

    def test_moves_media_to_expected_dest(self, tmp_path: Path) -> None:
        """Media files are moved to clean structure."""
        root = tmp_path / "intake"
        root.mkdir()

        # Wrapper-style folder
        wrapper = root / "Letterkenny.S05.1080p.HULU.WEBRip.AAC2.0.x264-monkee[rartv]"
        wrapper.mkdir()

        src_file = wrapper / "Letterkenny.S05E01.1080p.HULU.WEBRip.AAC2.0.x264-monkee.mkv"
        src_file.write_text("FAKE_DATA", encoding="utf-8")

        service = CleanService()
        service.run(root=root, commit=True, plan=False, quarantine=None)

        expected_dest = CleanService.build_dest(root, "Letterkenny", "05", "01", ".mkv")

        assert not src_file.exists()
        assert expected_dest.exists()
        assert expected_dest.read_text(encoding="utf-8") == "FAKE_DATA"

    def test_dry_run_does_not_modify_files(self, tmp_path: Path) -> None:
        """Commit=False doesn't change anything."""
        root = tmp_path / "intake"
        root.mkdir()

        wrapper = root / "Letterkenny.S05.1080p.HULU.WEBRip.AAC2.0.x264-monkee[rartv]"
        wrapper.mkdir()

        src_file = wrapper / "Letterkenny.S05E01.1080p.HULU.WEBRip.AAC2.0.x264-monkee.mkv"
        src_file.write_text("FAKE_DATA", encoding="utf-8")

        service = CleanService()
        service.run(root=root, commit=False, plan=True, quarantine=None)

        expected_dest = CleanService.build_dest(root, "Letterkenny", "05", "01", ".mkv")

        assert src_file.exists()
        assert not expected_dest.exists()

    def test_non_english_subtitles_in_wrapper_are_deleted(self, tmp_path: Path) -> None:
        """Non-English subtitles in release folders are deleted."""
        root = tmp_path / "intake"
        root.mkdir()

        wrapper = root / "Letterkenny.S05.1080p.HULU.WEBRip.AAC2.0.x264-monkee[rartv]"
        wrapper.mkdir()

        video = wrapper / "Letterkenny.S05E01.1080p.HULU.WEBRip.AAC2.0.x264-monkee.mkv"
        video.write_text("VIDEO", encoding="utf-8")

        eng_sub = wrapper / "Letterkenny.S05E01.en.srt"
        eng_sub.write_text("ENGLISH SUB", encoding="utf-8")

        fr_sub = wrapper / "Letterkenny.S05E01.fr.srt"
        fr_sub.write_text("FRENCH SUB", encoding="utf-8")

        rar_file = wrapper / "SomeArchive.rar"
        rar_file.write_text("RAR DATA", encoding="utf-8")

        service = CleanService()
        service.run(root=root, commit=True, plan=False, quarantine=None)

        # Video moved
        dest_video = CleanService.build_dest(root, "Letterkenny", "05", "01", ".mkv")
        assert dest_video.exists()
        assert dest_video.read_text(encoding="utf-8") == "VIDEO"

        # English subtitle moved
        dest_eng = CleanService.build_sidecar_target(root, "Letterkenny", "05", "01", eng_sub.name)
        assert dest_eng.exists()
        assert dest_eng.read_text(encoding="utf-8") == "ENGLISH SUB"

        # French subtitle deleted
        assert not fr_sub.exists()

        # Only one .srt in destination
        season_dir = root / "Letterkenny" / "Season 05"
        srt_files = sorted(p.name for p in season_dir.glob("*.srt"))
        assert srt_files == ["Letterkenny.S05E01.srt"]

        # RAR deleted
        assert not rar_file.exists()

    def test_deletes_samples(self, tmp_path: Path) -> None:
        """Sample files are deleted."""
        root = tmp_path / "intake"
        root.mkdir()

        wrapper = root / "Fringe.S01E01.720p.WEB"
        wrapper.mkdir()

        sample = wrapper / "sample-show.s01e01.mkv"
        sample.write_text("SAMPLE", encoding="utf-8")

        video = wrapper / "Fringe.S01E01.mkv"
        video.write_text("VIDEO", encoding="utf-8")

        service = CleanService()
        service.run(root=root, commit=True)

        assert not sample.exists()

    def test_quarantine_moves_samples(self, tmp_path: Path) -> None:
        """Samples moved to quarantine instead of deleted."""
        root = tmp_path / "intake"
        root.mkdir()
        quarantine = tmp_path / "quarantine"

        wrapper = root / "Fringe.S01E01.720p.WEB"
        wrapper.mkdir()

        sample = wrapper / "sample-show.mkv"
        sample.write_text("SAMPLE", encoding="utf-8")
        
        # Add a real episode file so the root doesn't get deleted
        video = wrapper / "Fringe.S01E01.720p.WEB.mkv"
        video.write_text("VIDEO", encoding="utf-8")

        service = CleanService()
        service.run(root=root, commit=True, quarantine=quarantine)

        assert not sample.exists()
        assert (quarantine / "sample-show.mkv").exists()
        # Video should be moved to clean structure
        assert (root / "Fringe" / "Season 01" / "Fringe.S01E01.mkv").exists()


class TestPlaceholderShowName:
    """A show name that is only a structural word is not a real show name.

    Regression for 2026-08-19: files named "Episode 06 - Cajun Spice.avi"
    parse via the bare-episode rule to show="Episode", which is real text but
    names nothing — the show lives in the parent folder. That query went to
    TVMaze, matched "Itazura na Kiss - Love in Tokyo (2013)", and four seasons
    of X-Men Evolution were filed under it.
    """

    @pytest.mark.parametrize(
        "name",
        ["Episode", "episode", "Season", "Part", "Disc", "Vol", "CD", "Untitled",
         "Show", "show", "SHOW"],
    )
    def test_placeholder_rejected(self, name: str) -> None:
        assert not _has_real_show_text(name)

    @pytest.mark.parametrize(
        "name",
        ["Episodes", "Episode Three", "The Chapter", "Studio 60", "Letterkenny (2016)",
         # "show" as a WHOLE name is a placeholder; as a word inside one it is
         # ordinary. The residue comparison is what keeps these apart, and these
         # are the cases that would break if it ever became a substring test.
         "The Tonight Show", "Regular Show", "The Show Must Go On", "Show Name"],
    )
    def test_real_names_accepted(self, name: str) -> None:
        assert _has_real_show_text(name)

    def test_year_only_still_rejected(self) -> None:
        assert not _has_real_show_text("(2016)")

    def test_bare_episode_file_yields_placeholder_show(self) -> None:
        """The parse itself still fires — it's the show name that must be refused."""
        show, season, episode = parse_episode_from_string("Episode 06 - Cajun Spice.avi")
        assert (show, season, episode) == ("Episode", "01", "06")
        assert not _has_real_show_text(show)

    def test_a_placeholder_release_is_left_alone_and_reported(self, tmp_path) -> None:
        """What rejecting a placeholder actually DOES, end to end.

        The file is not filed at all: it stays where it is and its folder is
        reported as unconsumed, for a human to name. That is the whole trade.
        Filing it would mean filing it under a guess, and the guess is what
        cost 27 episodes on 2026-08-19 ("Episode" matched "Itazura na Kiss").
        With "show" added, a search for "Show" returns the real series "Regular
        Show (2010)", which is the same trap wearing a different word.
        """
        root = tmp_path / "intake"
        wrapper = root / "Show.S01E01.720p.WEB"
        wrapper.mkdir(parents=True)
        video = wrapper / "Show.S01E01.720p.WEB.mkv"
        video.write_text("VIDEO", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        assert video.exists(), "a placeholder-named release must not be moved"
        assert not (root / "Show").exists()
        assert not (root / "Regular Show (2010)").exists(), \
            "and must certainly not be filed under whatever the search returned"


class TestSameNameDifferentShows:
    """Two shows sharing a name and differing only by year stay separate.

    Regression for 2026-09-16: `_canonical_show` keyed its per-run cache on the
    year-STRIPPED name, so "Dark Matter (2015)" (TVMaze id 1819) and "Dark
    Matter (2024)" (id 61315) both keyed "dark matter". Whichever resolved
    first won, and a file deliberately renamed to Dark.Matter.(2015).S02E04
    was filed under `Dark Matter (2024)/`, where it collided with the real 2024
    S02E04 and was queued for deletion.
    """

    SHOWS = {
        "dark matter (2015)": (("Dark Matter", "2015"), 1819),
        "dark matter (2024)": (("Dark Matter", "2024"), 61315),
        "dark matter": (("Dark Matter", "2024"), 61315),
    }

    @pytest.fixture(autouse=True)
    def _fake_tvmaze(self, monkeypatch):
        monkeypatch.setattr(
            "src.tvmaze.lookup_show",
            lambda name, logger=None: self.SHOWS.get(name.strip().lower(), (None, None))[0],
        )
        monkeypatch.setattr(
            "src.tvmaze.resolve_show_id",
            lambda name, logger=None: self.SHOWS.get(name.strip().lower(), (None, None))[1],
        )

    def test_years_are_not_collapsed(self) -> None:
        svc = CleanService()
        # 2024 resolves first, exactly as the failing run saw them.
        assert svc._canonical_show("Dark Matter (2024)", "02", "04") == "Dark Matter (2024)"
        assert svc._canonical_show("Dark Matter (2015)", "02", "04") == "Dark Matter (2015)"

    def test_order_independent(self) -> None:
        svc = CleanService()
        assert svc._canonical_show("Dark Matter (2015)", "02", "04") == "Dark Matter (2015)"
        assert svc._canonical_show("Dark Matter (2024)", "02", "04") == "Dark Matter (2024)"

    def test_yearless_name_still_unifies_via_show_id(self) -> None:
        """The behaviour the year-stripped key existed to provide must survive."""
        svc = CleanService()
        assert svc._canonical_show("Dark Matter (2024)", "02", "04") == "Dark Matter (2024)"
        assert svc._canonical_show("Dark Matter", "02", "04") == "Dark Matter (2024)"

    def test_the_two_shows_get_different_destinations(self, tmp_path: Path) -> None:
        svc = CleanService()
        a = svc.build_dest(tmp_path, svc._canonical_show("Dark Matter (2024)", "02", "04"),
                           "02", "04", ".mkv")
        b = svc.build_dest(tmp_path, svc._canonical_show("Dark Matter (2015)", "02", "04"),
                           "02", "04", ".mkv")
        assert a != b
        assert a.parent.parent.name == "Dark Matter (2024)"
        assert b.parent.parent.name == "Dark Matter (2015)"


class TestCollisionResolution:
    """Two different files mapping to one destination, judged by mtime.

    These fixtures are text files with no probeable video stream, so they
    exercise the unknown-resolution fallback: newer wins, larger breaks a tie.
    The resolution-first half of the rule is covered in test_conflict_policy.py,
    which tests `choose_winner` directly rather than building fake media.
    """

    @staticmethod
    def _no_tvmaze(monkeypatch) -> None:
        """Stop the canonical-show and episode-title lookups from hitting the network."""
        monkeypatch.setattr("src.tvmaze.lookup_show", lambda name, logger=None: None)
        monkeypatch.setattr(
            "src.tvmaze.lookup_episode_name",
            lambda name, season, episode, logger=None: None,
        )

    def test_newer_source_replaces_older_dest(self, tmp_path: Path, monkeypatch) -> None:
        """A colliding source that is newer than the dest wins."""
        self._no_tvmaze(monkeypatch)
        root = tmp_path / "intake"
        root.mkdir()

        # Pre-existing (older) destination
        dest = CleanService.build_dest(root, "Fringe", "01", "01", ".mkv")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("OLD", encoding="utf-8")
        old_time = time.time() - 10_000
        os.utime(dest, (old_time, old_time))

        # Newer source with different content (different size -> not a dup)
        wrapper = root / "Fringe.S01.1080p.WEB-GROUP"
        wrapper.mkdir()
        src = wrapper / "Fringe.S01E01.1080p.WEB-GROUP.mkv"
        src.write_text("NEWER-CONTENT", encoding="utf-8")  # newer by default mtime

        CleanService().run(root=root, commit=True, quarantine=None)

        assert not src.exists()
        assert dest.read_text(encoding="utf-8") == "NEWER-CONTENT"
        assert not dest.with_name(f"{dest.stem} (alt){dest.suffix}").exists()

    def test_older_source_discarded_for_newer_dest(self, tmp_path: Path, monkeypatch) -> None:
        """A colliding source that is older than the dest is discarded."""
        self._no_tvmaze(monkeypatch)
        root = tmp_path / "intake"
        root.mkdir()

        # Pre-existing (newer) destination
        dest = CleanService.build_dest(root, "Fringe", "01", "01", ".mkv")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("NEWER-DEST", encoding="utf-8")

        # Older source with different content
        wrapper = root / "Fringe.S01.1080p.WEB-GROUP"
        wrapper.mkdir()
        src = wrapper / "Fringe.S01E01.1080p.WEB-GROUP.mkv"
        src.write_text("OLD", encoding="utf-8")
        old_time = time.time() - 10_000
        os.utime(src, (old_time, old_time))

        CleanService().run(root=root, commit=True, quarantine=None)

        assert not src.exists()
        assert dest.read_text(encoding="utf-8") == "NEWER-DEST"
        assert not dest.with_name(f"{dest.stem} (alt){dest.suffix}").exists()


    def test_existing_alt_file_is_resolved_by_the_same_rule(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A leftover "(alt)" file from the old keep-both policy is not special.

        It re-parses to the same season/episode as its incumbent, so the newer
        of the two wins and the other is trashed — which is how the three
        Neagley (alt) pairs on disk get collapsed.
        """
        self._no_tvmaze(monkeypatch)
        root = tmp_path / "intake"
        root.mkdir()

        dest = CleanService.build_dest(root, "Fringe", "01", "01", ".mkv")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("INCUMBENT", encoding="utf-8")
        old_time = time.time() - 10_000
        os.utime(dest, (old_time, old_time))

        alt = dest.with_name(f"{dest.stem} (alt){dest.suffix}")
        alt.write_text("NEWER-ALT", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        assert dest.read_text(encoding="utf-8") == "NEWER-ALT"
        assert not alt.exists()


class TestEpisodeTitleSuffix:
    """Tests for formatting an episode title into a filename segment."""

    def test_basic(self) -> None:
        assert episode_title_suffix("We Don't Fight at Weddings") == "We.Don't.Fight.at.Weddings"

    def test_strips_illegal_chars(self) -> None:
        assert episode_title_suffix("Part 1: The End?") == "Part.1.The.End"

    def test_empty(self) -> None:
        assert episode_title_suffix("") == ""


class TestEpisodeTitleInDest:
    """The episode title (when available) is appended after SxxExx."""

    def test_build_dest_appends_title(self, tmp_path: Path) -> None:
        dest = CleanService.build_dest(
            tmp_path, "Letterkenny (2016)", "05", "01", ".mkv", "We Don't Fight at Weddings"
        )
        expected = (
            tmp_path / "Letterkenny (2016)" / "Season 05"
            / "Letterkenny.(2016).S05E01.We.Don't.Fight.at.Weddings.mkv"
        )
        assert dest == expected

    def test_build_dest_without_title_unchanged(self, tmp_path: Path) -> None:
        dest = CleanService.build_dest(tmp_path, "Letterkenny", "05", "01", ".mkv")
        assert dest == tmp_path / "Letterkenny" / "Season 05" / "Letterkenny.S05E01.mkv"

    def test_title_flows_into_rename(self, tmp_path: Path, monkeypatch) -> None:
        """End-to-end: a resolved title lands in the renamed file."""
        monkeypatch.setattr("src.tvmaze.lookup_show", lambda name, logger=None: None)
        monkeypatch.setattr(
            "src.tvmaze.lookup_episode_name",
            lambda name, season, episode, logger=None: "The Pilot",
        )
        root = tmp_path / "intake"
        root.mkdir()
        wrapper = root / "Fringe.S01.1080p.WEB-GROUP"
        wrapper.mkdir()
        src = wrapper / "Fringe.S01E01.1080p.WEB-GROUP.mkv"
        src.write_text("DATA", encoding="utf-8")

        CleanService().run(root=root, commit=True, quarantine=None)

        expected = root / "Fringe" / "Season 01" / "Fringe.S01E01.The.Pilot.mkv"
        assert expected.exists()
        assert not src.exists()


class TestIsEnglishSubtitle:
    """Tests for English subtitle detection."""

    def test_eng_suffix(self) -> None:
        assert is_english_subtitle("movie.eng.srt") is True

    def test_en_suffix(self) -> None:
        assert is_english_subtitle("movie.en.srt") is True

    def test_spanish_suffix(self) -> None:
        assert is_english_subtitle("movie.spa.srt") is False

    def test_no_language_tag(self) -> None:
        """Untagged means KEEP (CLEAN-29). The caller deletes on
        `not is_english_subtitle(...)`, and an untagged .srt is the normal
        shape of a release's own English subtitles. Asserting False here is
        what let 15 English Hell's Kitchen subtitles be trashed."""
        assert is_english_subtitle("movie.srt") is True

    def test_non_subtitle_file(self) -> None:
        assert is_english_subtitle("movie.eng.txt") is False


class TestTouchFolder:
    """Tests for folder timestamp updates."""

    def test_touch_folder_updates_mtime(self, tmp_path: Path) -> None:
        """touch_folder updates the folder's modification time."""
        folder = tmp_path / "test_folder"
        folder.mkdir()

        # Set an old timestamp
        old_time = time.time() - 3600  # 1 hour ago
        os.utime(folder, (old_time, old_time))

        original_mtime = folder.stat().st_mtime
        time.sleep(0.01)  # Ensure time passes

        touch_folder(folder)

        new_mtime = folder.stat().st_mtime
        assert new_mtime > original_mtime

    def test_touch_folder_nonexistent_does_nothing(self, tmp_path: Path) -> None:
        """touch_folder on nonexistent path doesn't raise."""
        nonexistent = tmp_path / "does_not_exist"
        # Should not raise
        touch_folder(nonexistent)

    def test_touch_folder_on_file_does_nothing(self, tmp_path: Path) -> None:
        """touch_folder on a file (not directory) doesn't update it."""
        file_path = tmp_path / "test_file.txt"
        file_path.write_text("test")

        old_time = time.time() - 3600
        os.utime(file_path, (old_time, old_time))
        original_mtime = file_path.stat().st_mtime

        touch_folder(file_path)

        # File mtime should be unchanged since touch_folder only works on dirs
        assert file_path.stat().st_mtime == original_mtime


class TestSafeMoveTimestampUpdate:
    """Tests for safe_move updating parent folder timestamps."""

    def test_safe_move_updates_show_folder_timestamp(self, tmp_path: Path) -> None:
        """Moving a file updates the show folder (2 levels up) timestamp."""
        root = tmp_path / "media"
        root.mkdir()

        # Create source file
        src = tmp_path / "source.mkv"
        src.write_text("VIDEO DATA")

        # Create destination structure
        show_folder = root / "Show Name"
        season_folder = show_folder / "Season 01"
        season_folder.mkdir(parents=True)

        # Set old timestamps on the show folder
        old_time = time.time() - 3600
        os.utime(show_folder, (old_time, old_time))
        original_mtime = show_folder.stat().st_mtime

        time.sleep(0.01)

        # Move file
        dst = season_folder / "Show.Name.S01E01.mkv"
        journal: list[dict] = []
        safe_move(src, dst, commit=True, journal=journal)

        # Show folder timestamp should be updated
        new_mtime = show_folder.stat().st_mtime
        assert new_mtime > original_mtime

    def test_safe_move_respects_touch_parent_depth(self, tmp_path: Path) -> None:
        """touch_parent_depth controls which folder gets touched."""
        root = tmp_path / "media"
        root.mkdir()

        # Create source file
        src = tmp_path / "source.mkv"
        src.write_text("VIDEO DATA")

        # Create destination structure
        show_folder = root / "Show Name"
        season_folder = show_folder / "Season 01"
        season_folder.mkdir(parents=True)

        # Set old timestamps
        old_time = time.time() - 3600
        os.utime(show_folder, (old_time, old_time))
        os.utime(season_folder, (old_time, old_time))

        show_original_mtime = show_folder.stat().st_mtime
        season_original_mtime = season_folder.stat().st_mtime

        time.sleep(0.01)

        # Move file with depth=1 (touch season folder, not show)
        dst = season_folder / "Show.Name.S01E01.mkv"
        journal: list[dict] = []
        safe_move(src, dst, commit=True, journal=journal, touch_parent_depth=1)

        # Season folder should be updated (depth=1)
        assert season_folder.stat().st_mtime > season_original_mtime
        # Show folder should NOT be updated
        assert show_folder.stat().st_mtime == show_original_mtime

    def test_safe_move_no_touch_when_depth_zero(self, tmp_path: Path) -> None:
        """touch_parent_depth=0 disables explicit folder timestamp updates.

        Note: The filesystem itself will still update the parent directory's
        mtime when a file is added, so we test by checking that we DON'T
        additionally touch a grandparent folder.
        """
        root = tmp_path / "media"
        root.mkdir()
        subdir = root / "subdir"
        subdir.mkdir()

        src = tmp_path / "source.mkv"
        src.write_text("VIDEO DATA")

        dst = subdir / "dest.mkv"

        # Set old timestamps on root (grandparent of file)
        old_time = time.time() - 3600
        os.utime(root, (old_time, old_time))
        original_root_mtime = root.stat().st_mtime

        time.sleep(0.01)

        journal: list[dict] = []
        # With depth=0, we shouldn't touch any parent folders explicitly
        safe_move(src, dst, commit=True, journal=journal, touch_parent_depth=0)

        # Root folder (grandparent) should NOT be touched
        # (filesystem updates immediate parent, but our code shouldn't touch grandparent)
        assert root.stat().st_mtime == original_root_mtime

    def test_safe_move_dry_run_no_touch(self, tmp_path: Path) -> None:
        """Dry run (commit=False) doesn't touch folders."""
        root = tmp_path / "media"
        root.mkdir()

        src = tmp_path / "source.mkv"
        src.write_text("VIDEO DATA")

        dst = root / "dest.mkv"

        old_time = time.time() - 3600
        os.utime(root, (old_time, old_time))
        original_mtime = root.stat().st_mtime

        time.sleep(0.01)

        journal: list[dict] = []
        safe_move(src, dst, commit=False, journal=journal)

        # Folder timestamp should NOT be updated (dry run)
        assert root.stat().st_mtime == original_mtime
        # File should still exist at source
        assert src.exists()


class TestCleanServiceTimestampIntegration:
    """Integration tests for timestamp updates during TV cleaning."""

    def test_cleaning_updates_show_folder_timestamp(self, tmp_path: Path) -> None:
        """Running CleanService updates the show folder's timestamp."""
        root = tmp_path / "intake"
        root.mkdir()

        # Create wrapper folder with episode
        wrapper = root / "Letterkenny.S05.1080p.HULU.WEBRip[rartv]"
        wrapper.mkdir()

        src_file = wrapper / "Letterkenny.S05E01.mkv"
        src_file.write_text("FAKE_DATA")

        # Run service to create the show folder structure
        service = CleanService()
        service.run(root=root, commit=True)

        # Show folder should exist
        show_folder = root / "Letterkenny"
        assert show_folder.exists()

        # Add another episode
        wrapper2 = root / "Letterkenny.S05E02.720p.WEB"
        wrapper2.mkdir()
        src_file2 = wrapper2 / "Letterkenny.S05E02.mkv"
        src_file2.write_text("FAKE_DATA_2")

        # Set show folder timestamp to past
        old_time = time.time() - 3600
        os.utime(show_folder, (old_time, old_time))

        time.sleep(0.01)

        # Run service again
        service.run(root=root, commit=True)

        # Show folder timestamp should be updated
        new_mtime = show_folder.stat().st_mtime
        assert new_mtime > old_time


class TestParseDuration:
    """Tests for the human-duration parser used by --since / --recent."""

    def test_seconds_bare_number(self) -> None:
        from src.config import parse_duration
        assert parse_duration("3600") == 3600

    def test_minutes(self) -> None:
        from src.config import parse_duration
        assert parse_duration("30m") == 1800

    def test_hours(self) -> None:
        from src.config import parse_duration
        assert parse_duration("1h") == 3600

    def test_days(self) -> None:
        from src.config import parse_duration
        assert parse_duration("2d") == 2 * 24 * 3600

    def test_explicit_seconds_suffix(self) -> None:
        from src.config import parse_duration
        assert parse_duration("90s") == 90

    def test_decimal_value(self) -> None:
        from src.config import parse_duration
        assert parse_duration("1.5h") == 5400

    def test_whitespace_and_case(self) -> None:
        from src.config import parse_duration
        assert parse_duration(" 2H ") == 7200

    def test_default_window_is_an_hour(self) -> None:
        from src.config import DEFAULT_RECENT_WINDOW, parse_duration
        assert parse_duration(DEFAULT_RECENT_WINDOW) == 3600

    @pytest.mark.parametrize("bad", ["", "abc", "10x", "h", "-5m", None])
    def test_invalid_raises(self, bad) -> None:
        from src.config import parse_duration
        with pytest.raises(ValueError):
            parse_duration(bad)


class TestIsRecent:
    """Tests for the file-mtime cutoff predicate."""

    def test_no_cutoff_accepts_everything(self, tmp_path: Path) -> None:
        f = tmp_path / "anything.mkv"
        f.write_text("x")
        os.utime(f, (0, 0))  # ancient
        assert CleanService._is_recent(f, None) is True

    def test_recent_file_within_window(self, tmp_path: Path) -> None:
        f = tmp_path / "new.mkv"
        f.write_text("x")
        now = time.time()
        os.utime(f, (now, now))
        cutoff = now - 3600
        assert CleanService._is_recent(f, cutoff) is True

    def test_old_file_outside_window(self, tmp_path: Path) -> None:
        f = tmp_path / "old.mkv"
        f.write_text("x")
        now = time.time()
        os.utime(f, (now - 7200, now - 7200))  # 2h old
        cutoff = now - 3600
        assert CleanService._is_recent(f, cutoff) is False

    def test_missing_file_fails_open(self, tmp_path: Path) -> None:
        f = tmp_path / "gone.mkv"  # never created
        cutoff = time.time() - 3600
        assert CleanService._is_recent(f, cutoff) is True


class TestIncrementalRun:
    """run(since_seconds=...) processes only recent files, keyed on FILE mtime."""

    def _build_library(self, tmp_path: Path) -> Path:
        """Create a library mixing old/new files in old/new folders.

        Layout (mtimes relative to now):
          OldShow (2010)/Season 01/OldShow.S01E01.mp4         old file, old folder
          OldShow (2010)/Season 01/OldShow.S01E02.mp4         NEW file, OLD folder  <- must process
          New.Release.1080p.x264-GRP/New.S02E03.mp4           NEW file, NEW folder  <- must process
          Stale.Release.1080p.x264-GRP/Stale.S04E05.mp4       old file, new-ish folder
        """
        root = tmp_path / "lib"
        now = time.time()
        old = now - 7200   # 2h ago
        new = now - 60     # 1m ago

        def mk(rel: str, mtime: float) -> None:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("DATA")
            os.utime(p, (mtime, mtime))

        mk("OldShow (2010)/Season 01/OldShow.S01E01.mp4", old)
        mk("OldShow (2010)/Season 01/OldShow.S01E02.mp4", new)
        mk("New.Release.1080p.x264-GRP/New.Show.S02E03.mp4", new)
        mk("Stale.Release.1080p.x264-GRP/Stale.Show.S04E05.mp4", old)
        return root

    def _run_and_collect(self, root: Path, since_seconds, monkeypatch) -> set[str]:
        """Run with process_file/audio stubbed; return names process_file saw."""
        service = CleanService()
        seen: set[str] = set()

        def fake_process_file(path, *args, **kwargs):
            seen.add(path.name)

        monkeypatch.setattr(service, "process_file", fake_process_file)
        # Avoid mkvtoolnix + filesystem churn unrelated to the filter under test.
        monkeypatch.setattr(service, "_process_audio_tracks", lambda *a, **k: None)
        monkeypatch.setattr(service, "_report_large_files", lambda *a, **k: None)

        service.run(root=root, commit=False, since_seconds=since_seconds)
        return seen

    def test_incremental_skips_old_keeps_new(self, tmp_path: Path, monkeypatch) -> None:
        root = self._build_library(tmp_path)
        seen = self._run_and_collect(root, 3600, monkeypatch)

        # New file in an OLD folder must be processed (filter is per-file).
        assert "OldShow.S01E02.mp4" in seen
        # New file in a new release folder must be processed.
        assert "New.Show.S02E03.mp4" in seen
        # Old files must be skipped regardless of their folder's age.
        assert "OldShow.S01E01.mp4" not in seen
        assert "Stale.Show.S04E05.mp4" not in seen

    def test_full_run_processes_everything(self, tmp_path: Path, monkeypatch) -> None:
        root = self._build_library(tmp_path)
        seen = self._run_and_collect(root, None, monkeypatch)

        assert seen == {
            "OldShow.S01E01.mp4",
            "OldShow.S01E02.mp4",
            "New.Show.S02E03.mp4",
            "Stale.Show.S04E05.mp4",
        }


class TestCanonicalLayoutWithTVMaze:
    """The layout a real run produces, with TVMaze stubbed deterministically.

    conftest keeps the suite offline, which is what made the four integration
    tests above honest again. But those four then only cover the fallback path,
    and the canonical path was previously exercised only by accident, over the
    network, in tests that asserted the wrong thing anyway. It is the path
    every real run takes, so it gets a test of its own that cannot flake.
    """

    EPISODES = [
        {"season": 5, "episode": 1, "title": "We Don't Fight at Weddings",
         "airdate": "2018-02-04"},
        {"season": 5, "episode": 2, "title": "Holy Sh*t", "airdate": "2018-02-04"},
    ]

    @pytest.fixture
    def letterkenny(self, monkeypatch):
        """TVMaze answering for Letterkenny, with no socket involved."""
        monkeypatch.setattr(
            "src.tvmaze.lookup_show",
            lambda name, logger=None: ("Letterkenny", "2016"),
        )
        monkeypatch.setattr("src.tvmaze.resolve_show_id", lambda name, logger=None: 30770)
        monkeypatch.setattr(
            "src.tvmaze.get_show_episodes", lambda name, logger=None: self.EPISODES
        )
        monkeypatch.setattr(
            "src.tvmaze.lookup_episode_name",
            lambda name, season, episode, logger=None: next(
                (e["title"] for e in self.EPISODES
                 if e["season"] == int(season) and e["episode"] == int(episode)),
                None,
            ),
        )

    def _run(self, tmp_path: Path) -> Path:
        root = tmp_path / "intake"
        root.mkdir()
        wrapper = root / "Letterkenny.S05.1080p.HULU.WEBRip.AAC2.0.x264-monkee[rartv]"
        wrapper.mkdir()
        src_file = wrapper / "Letterkenny.S05E01.1080p.HULU.WEBRip.AAC2.0.x264-monkee.mkv"
        src_file.write_text("FAKE_DATA", encoding="utf-8")

        CleanService().run(root=root, commit=True, plan=False, quarantine=None)
        return root

    def test_show_folder_carries_the_year(self, tmp_path, letterkenny):
        root = self._run(tmp_path)
        assert (root / "Letterkenny (2016)").is_dir()
        assert not (root / "Letterkenny").exists(), \
            "the bare name would split one show across two folders"

    def test_filename_carries_year_and_episode_title(self, tmp_path, letterkenny):
        root = self._run(tmp_path)
        dest = (root / "Letterkenny (2016)" / "Season 05"
                / "Letterkenny.(2016).S05E01.We.Don't.Fight.at.Weddings.mkv")
        assert dest.exists()
        assert dest.read_text(encoding="utf-8") == "FAKE_DATA"

    def test_release_wrapper_is_consumed(self, tmp_path, letterkenny):
        root = self._run(tmp_path)
        assert not (root / "Letterkenny.S05.1080p.HULU.WEBRip.AAC2.0.x264-monkee[rartv]").exists()

    def test_offline_falls_back_to_the_bare_name(self, tmp_path):
        """No stub, so conftest's offline default applies: the run still files
        the episode, just without the year or the title. Asserted so the
        difference between the two paths is visible in one place."""
        root = self._run(tmp_path)
        assert (root / "Letterkenny" / "Season 05" / "Letterkenny.S05E01.mkv").exists()


class TestTvRefusesMovieShape:
    """The arbitration the TV parser never had.

    The movie service refuses TV-looking content (_RE_TV_IN_NAME). Nothing
    refused the reverse, so TV claimed whatever its regexes matched and won
    every tie. CLEAN-8 stopped a digit run INSIDE the release-noise tail from
    reading as an episode; it could not help when the digits come before the
    noise, which is any film with a number in its title.
    """

    @pytest.mark.parametrize("name,would_have_been", [
        ("The.355.2022.1080p.BluRay.x264-GROUP.mkv", "The (2022) S03E55"),
        ("Room.237.2012.1080p.BluRay.x264.mkv", "Room (2012) S02E37"),
        ("Area.407.2012.720p.WEB.mkv", "Area (2012) S04E07"),
    ])
    def test_a_film_with_a_number_in_its_title(self, name, would_have_been):
        """Each of these was filed under a nonsense show folder, and landing
        under a Season folder made it unrecoverable by the movie pass."""
        assert parse_episode_from_string(name) is None, \
            f"would have parsed as {would_have_been}"

    @pytest.mark.parametrize("name", [
        "F1 2025 1080p BluRay DDP 5 1 10bit H 265-iVy.mkv",
        "Flight.7500.2014.1080p.BluRay.mkv",
        "Apollo.13.1995.1080p.BluRay.x264.mkv",
        "The.Dark.Knight.2008.1080p.BluRay.x264-GROUP.mkv",
    ])
    def test_title_year_then_packaging_is_a_film(self, name):
        assert parse_episode_from_string(name) is None

    @pytest.mark.parametrize("name,expected", [
        # A TV release puts its episode code BETWEEN the year and the noise.
        # That gap is the whole discriminator, so these must keep working.
        ("hawaii.five-0.2010.713.hdtv-lol", ("Hawaii Five 0 (2010)", "07", "13")),
        ("South.Park.1314.HDTV.x264-GROUP", ("South Park", "13", "14")),
        ("Horatio Hornblower 03 The Duchess And The Devil 480p",
         ("Horatio Hornblower", "01", "03")),
    ])
    def test_a_real_tv_release_still_parses(self, name, expected):
        assert parse_episode_from_string(name) == expected

    @pytest.mark.parametrize("name,expected", [
        # An explicit marker is unambiguous and is never second-guessed, even
        # when the name also carries a year and heavy packaging.
        ("Dark.Matter.(2015).S02E04.1080p.WEB-DL.mkv", ("Dark Matter (2015)", "02", "04")),
        ("Hawaii.Five-0.2010.S07E13.HDTV.x264-LOL", ("Hawaii Five 0 (2010)", "07", "13")),
        ("Avenue 5 - 1x02 - Pilot.mkv", ("Avenue 5", "01", "02")),
        ("Some.Show.2019.Season.3.Episode.7.720p.mkv", ("Some Show (2019)", "03", "07")),
    ])
    def test_an_explicit_marker_still_wins(self, name, expected):
        assert parse_episode_from_string(name) == expected

    def test_no_year_means_no_opinion(self):
        """The guard keys on a year. Without one it stays out of the way and
        the last-resort parsers behave exactly as before."""
        assert parse_episode_from_string("South.Park.1314.HDTV.x264-GROUP") is not None

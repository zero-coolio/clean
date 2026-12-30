"""The movie path must not write reserved characters into a folder name (CLEAN-30).

Two halves. The first pins `safe_path_component` itself, moved out of tvmaze.py.
The second is the one that matters: it asserts the MOVIE destination builders
call it, because that is what was broken. The function was always correct; it
simply had one caller, on the TV side.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.safe_name import safe_path_component
from src.service.clean_movie_service import CleanMovieService


# ---------------------------------------------------------------------------
# The helper itself
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    # The reported case. On disk the colon is a real colon; the Finder is what
    # renders it as a slash, which is how this was first noticed.
    ("Kingsman: The Secret Service", "Kingsman - The Secret Service"),
    ("Alien: Romulus", "Alien - Romulus"),
    ("Tron: Legacy", "Tron - Legacy"),
    # Spacing around the colon is absorbed, not doubled.
    ("Mission:Impossible", "Mission - Impossible"),
    ("Mission : Impossible", "Mission - Impossible"),
    # A title that already uses the dash form is left exactly as it is, which
    # is what keeps an existing folder from being renamed on every run.
    ("Alien - Earth", "Alien - Earth"),
    # Windows-reserved characters go.
    ('What?', "What"),
    ('A "quoted" title', "A quoted title"),
    ("Who|What", "WhoWhat"),
    ("<Angle>", "Angle"),
    ("back\\slash", "backslash"),
    # Nothing reserved: untouched.
    ("Blade Runner 2049", "Blade Runner 2049"),
    ("Wallace & Gromit", "Wallace & Gromit"),
])
def test_safe_path_component(raw, expected):
    assert safe_path_component(raw) == expected


def test_result_is_idempotent():
    """Sanitizing an already-sanitized name must not keep changing it.

    Every run re-derives the destination from the title, so a function that
    drifted would rename the same folder forever.
    """
    once = safe_path_component("Kingsman: The Secret Service")
    assert safe_path_component(once) == once


def test_no_reserved_character_survives():
    """Assert the property, not a hand-computed string.

    The colon becomes " - " while the rest are deleted, so spelling the answer
    out by hand just tests the author's arithmetic. What matters is that none
    of them reaches the filesystem.
    """
    out = safe_path_component('a:b/c\\d?e*f|g"h<i>j')
    assert not set(out) & set(':/\\?*|"<>'), out
    assert out == "a - bcdefghij"


# ---------------------------------------------------------------------------
# The movie builders, which is where the bug actually lived
# ---------------------------------------------------------------------------

ROOT = Path("/library")
COLON_TITLE = ("Kingsman: The Secret Service", "2014")
SAFE_FOLDER = "Kingsman - The Secret Service (2014)"


def test_video_dest_has_no_colon():
    svc = CleanMovieService()
    dest = svc.build_video_dest(ROOT, COLON_TITLE, ".mkv")
    assert dest == ROOT / SAFE_FOLDER / f"{SAFE_FOLDER}.mkv"
    assert ":" not in str(dest)


def test_sidecar_dest_has_no_colon():
    svc = CleanMovieService()
    dest = svc.build_sidecar_dest(ROOT, COLON_TITLE, "something.eng.srt")
    assert dest == ROOT / SAFE_FOLDER / f"{SAFE_FOLDER}.eng.srt"
    assert ":" not in str(dest)


def test_legacy_build_dest_has_no_colon():
    """The static back-compat builder is a third copy of the same format.

    It is still exported, so leaving it unsanitized would leave a live way to
    write a colon back into the library.
    """
    dest = CleanMovieService.build_dest(ROOT, *COLON_TITLE, ".mp4")
    assert dest == ROOT / SAFE_FOLDER / f"{SAFE_FOLDER}.mp4"
    assert ":" not in str(dest)


def test_folder_and_filename_always_agree():
    """`is_placed_movie_file` compares a file's stem to its folder name.

    If the two builders sanitized differently, every file in the folder would
    read as misfiled and be re-processed on every run. Assert they agree for a
    video and for a sidecar, which are built by separate methods.
    """
    from src.intake_filter import is_placed_movie_file

    svc = CleanMovieService()
    video = svc.build_video_dest(ROOT, COLON_TITLE, ".mkv")
    sidecar = svc.build_sidecar_dest(ROOT, COLON_TITLE, "x.eng.srt")

    assert video.parent.name == sidecar.parent.name
    assert is_placed_movie_file(video.parent.name, video.name)
    assert is_placed_movie_file(sidecar.parent.name, sidecar.name)

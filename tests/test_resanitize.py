"""The CLEAN-30 repair pass: rename unsafe library folders, refuse the unsafe cases.

This pass moves files on a real media volume, so the refusals matter as much as
the moves. Each one is tested here against a temporary library rather than being
trusted to the code review.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.resanitize import _renamed_file, plan, run, safe_folder_name


def _library(tmp_path: Path, layout: dict[str, list[str]]) -> Path:
    root = tmp_path / "movies"
    root.mkdir()
    for folder, files in layout.items():
        d = root / folder
        d.mkdir()
        for f in files:
            (d / f).write_text("x")
    return root


# ---------------------------------------------------------------------------
# Name mapping
# ---------------------------------------------------------------------------

def test_safe_folder_name_leaves_the_year_alone():
    assert safe_folder_name("Kingsman: The Secret Service (2014)") == \
        "Kingsman - The Secret Service (2014)"


def test_safe_folder_name_returns_input_when_already_safe():
    assert safe_folder_name("Blade Runner 2049 (2017)") == "Blade Runner 2049 (2017)"


def test_safe_folder_name_is_none_for_a_non_library_folder():
    """A release folder is not this module's business."""
    assert safe_folder_name("Runner.2026.1080p.WEBRip.x265-KONTRAST") is None
    assert safe_folder_name("Season 01") is None


def test_renamed_file_rewrites_the_video_and_the_sidecar_chain():
    old, new = "A: B (2014)", "A - B (2014)"
    assert _renamed_file(old, new, "A: B (2014).mkv") == "A - B (2014).mkv"
    assert _renamed_file(old, new, "A: B (2014).eng.srt") == "A - B (2014).eng.srt"
    assert _renamed_file(old, new, "A: B (2014).eng.sdh.hi.srt") == \
        "A - B (2014).eng.sdh.hi.srt"


def test_renamed_file_leaves_an_unrelated_name_alone():
    """A file not named after the folder moves across untouched, not rewritten.

    Renaming it would be a guess, and this pass is not an identifier.
    """
    assert _renamed_file("A: B (2014)", "A - B (2014)", "poster.jpg") == "poster.jpg"


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def test_plan_skips_folders_that_are_already_safe(tmp_path):
    root = _library(tmp_path, {"Heat (1995)": ["Heat (1995).mkv"]})
    moves, refusals = plan(root)
    assert moves == []
    assert refusals == []


def test_plan_covers_every_file_in_an_unsafe_folder(tmp_path):
    root = _library(tmp_path, {
        "Tron: Legacy (2010)": [
            "Tron: Legacy (2010).mkv",
            "Tron: Legacy (2010).eng.srt",
        ],
    })
    moves, refusals = plan(root)
    assert refusals == []
    assert {dst.name for _, dst in moves} == {
        "Tron - Legacy (2010).mkv", "Tron - Legacy (2010).eng.srt"}
    assert {dst.parent.name for _, dst in moves} == {"Tron - Legacy (2010)"}


def test_plan_refuses_when_the_target_folder_already_exists(tmp_path):
    """Never merge two folders. This is the case that could lose a file."""
    root = _library(tmp_path, {
        "Tron: Legacy (2010)": ["Tron: Legacy (2010).mkv"],
        "Tron - Legacy (2010)": ["Tron - Legacy (2010).mkv"],
    })
    moves, refusals = plan(root)
    assert moves == []
    assert len(refusals) == 1 and "already exists" in refusals[0]


def test_plan_refuses_a_folder_with_a_subdirectory(tmp_path):
    root = _library(tmp_path, {"Tron: Legacy (2010)": ["Tron: Legacy (2010).mkv"]})
    (root / "Tron: Legacy (2010)" / "Subs").mkdir()
    moves, refusals = plan(root)
    assert moves == []
    assert len(refusals) == 1 and "subdirectory" in refusals[0]


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------

def test_dry_run_changes_nothing(tmp_path):
    root = _library(tmp_path, {"Tron: Legacy (2010)": ["Tron: Legacy (2010).mkv"]})
    journal: list[dict] = []
    assert run(root, commit=False, journal=journal) == 1
    assert (root / "Tron: Legacy (2010)" / "Tron: Legacy (2010).mkv").exists()
    assert not (root / "Tron - Legacy (2010)").exists()
    assert journal == []


def test_commit_moves_the_files_and_removes_the_old_folder(tmp_path):
    root = _library(tmp_path, {
        "Tron: Legacy (2010)": [
            "Tron: Legacy (2010).mkv",
            "Tron: Legacy (2010).eng.srt",
        ],
    })
    journal: list[dict] = []
    assert run(root, commit=True, journal=journal) == 2

    assert not (root / "Tron: Legacy (2010)").exists()
    new = root / "Tron - Legacy (2010)"
    assert sorted(p.name for p in new.iterdir()) == [
        "Tron - Legacy (2010).eng.srt", "Tron - Legacy (2010).mkv"]


def test_commit_is_undoable_from_its_journal(tmp_path):
    """The whole reason this moves files instead of renaming the directory."""
    from src.utils import undo_from_journal

    root = _library(tmp_path, {"Tron: Legacy (2010)": ["Tron: Legacy (2010).mkv"]})
    journal: list[dict] = []
    run(root, commit=True, journal=journal)

    journal_path = tmp_path / "j.jsonl"
    journal_path.write_text("".join(__import__("json").dumps(e) + "\n" for e in journal))
    undo_from_journal(journal_path)

    assert (root / "Tron: Legacy (2010)" / "Tron: Legacy (2010).mkv").exists()


def test_the_result_is_what_the_builders_would_now_produce(tmp_path):
    """Repair and fresh-filing must agree, or the next run re-files everything.

    The pass is only correct if the name it lands on is byte-identical to the
    one build_video_dest would choose for the same title today.
    """
    from src.service.clean_movie_service import CleanMovieService

    root = _library(tmp_path, {
        "Kingsman: The Secret Service (2014)": [
            "Kingsman: The Secret Service (2014).mkv"],
    })
    run(root, commit=True, journal=[])

    fresh = CleanMovieService().build_video_dest(
        root, ("Kingsman: The Secret Service", "2014"), ".mkv")
    assert fresh.exists(), f"repair landed somewhere else than {fresh}"


def test_rerunning_is_a_no_op(tmp_path):
    root = _library(tmp_path, {"Tron: Legacy (2010)": ["Tron: Legacy (2010).mkv"]})
    run(root, commit=True, journal=[])
    second: list[dict] = []
    assert run(root, commit=True, journal=second) == 0
    assert second == []

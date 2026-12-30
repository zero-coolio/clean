"""Repair library folders whose names were written before CLEAN-30.

One job: find organized "Title (Year)" folders whose name holds a character that
is unsafe in a path component, and move their contents to the safe name.

WHY THIS CANNOT RIDE ALONG WITH A NORMAL RUN. Incremental selection asks whether
a path's SHAPE says there is work left (see intake_filter). A folder named
"Kingsman: The Secret Service (2014)" passes `is_organized_dir`, and the file
inside it passes `is_placed_movie_file`, because that test compares a file's stem
against its own parent folder's name. Both agree the folder is finished. They are
right about everything except the folder's name, so nothing in the ordinary pass
will ever revisit it and the 22 affected folders would sit there forever.

WHY IT MOVES FILES RATHER THAN RENAMING THE DIRECTORY. Every move goes through
`safe_move`, so each one is journaled as a `move` op and `undo_from_journal`
reverses it file by file, recreating the original folder on the way. A bare
`os.rename` of the directory would be faster and completely unrecoverable
through the existing undo path, on a volume where that path is the only
recovery there is: `safe_delete` uses send2trash's `mac.legacy` backend, which
writes no Finder put-back metadata.

SCOPE, deliberately narrow. Only immediate children of the library root, only
those matching "Title (Year)", and a folder containing a subdirectory is
refused rather than guessed at. A target name that already exists is refused
too, so this can never merge two libraries' folders into one.
"""
from __future__ import annotations

import re
from pathlib import Path

from .safe_name import safe_path_component
from .utils import safe_move

# Same shape as intake_filter._RE_ORGANIZED_DIR, but capturing, because the
# title has to be sanitized without disturbing the "(Year)" suffix. Sanitizing
# the whole folder name would work today, but it would silently depend on the
# year suffix never containing anything reserved.
_RE_ORGANIZED_DIR = re.compile(r"^(?P<title>.+) \((?P<year>(?:19|20)\d{2})\)$")


def safe_folder_name(folder_name: str) -> str | None:
    """The filesystem-safe form of `folder_name`, or None if it is not a library folder.

    Returns the name unchanged when it is already safe, so a caller can compare
    and skip. None means the name is not an organized "Title (Year)" folder and
    this module has no opinion about it.
    """
    m = _RE_ORGANIZED_DIR.match(folder_name)
    if not m:
        return None
    return f"{safe_path_component(m['title'])} ({m['year']})"


def _renamed_file(old_folder: str, new_folder: str, name: str) -> str:
    """`name` with the folder stem it is built from swapped for the new one.

    A movie file is "<folder><ext>" and a sidecar is "<folder>.<suffixes><ext>"
    (see is_placed_movie_file). Anything else in the folder is not named after
    it, so it moves across untouched rather than being rewritten on a guess.
    """
    stem = Path(name).stem
    if stem == old_folder:
        return new_folder + Path(name).suffix
    if stem.startswith(f"{old_folder}."):
        return new_folder + name[len(old_folder):]
    return name


def plan(library_root: Path) -> tuple[list[tuple[Path, Path]], list[str]]:
    """Work out every file move needed, without touching anything.

    Args:
        library_root: The movie library root.

    Returns:
        (moves, refusals). `moves` is (src, dst) file pairs. `refusals` is one
        human-readable line per folder that needs repair but was not safe to
        repair automatically.
    """
    moves: list[tuple[Path, Path]] = []
    refusals: list[str] = []

    for folder in sorted(p for p in library_root.iterdir() if p.is_dir()):
        new_name = safe_folder_name(folder.name)
        if new_name is None or new_name == folder.name:
            continue

        target = library_root / new_name
        if target.exists():
            refusals.append(
                f"{folder.name}: target {new_name!r} already exists, "
                "refusing to merge two folders"
            )
            continue
        if any(child.is_dir() for child in folder.iterdir()):
            refusals.append(
                f"{folder.name}: contains a subdirectory, refusing to guess at its layout"
            )
            continue

        for f in sorted(child for child in folder.iterdir() if child.is_file()):
            moves.append((f, target / _renamed_file(folder.name, new_name, f.name)))

    return moves, refusals


def run(
    library_root: Path,
    commit: bool,
    journal: list[dict],
    logger=None,
) -> int:
    """Apply (or, with commit False, preview) the repair. Returns the move count.

    Args:
        library_root: The movie library root.
        commit: False previews and changes nothing.
        journal: Journal list; `safe_move` appends a `move` op per file, which
            is what makes this undoable with --undo.
        logger: Optional logger.

    Returns:
        How many file moves were planned or performed.
    """
    moves, refusals = plan(library_root)

    for line in refusals:
        if logger:
            logger.warning("RESANITIZE REFUSED: %s", line)

    if not moves:
        if logger:
            logger.info("RESANITIZE: no folder names need repair")
        return 0

    folders = {src.parent for src, _ in moves}
    if logger:
        logger.info(
            "RESANITIZE: %d folder(s), %d file(s)%s",
            len(folders), len(moves), "" if commit else " (DRY RUN, nothing written)",
        )

    for src, dst in moves:
        if logger:
            logger.info("RESANITIZE MOVE: %s -> %s", src, dst)
        if commit:
            dst.parent.mkdir(parents=True, exist_ok=True)
        safe_move(src, dst, commit, journal, logger)

    # The old folders are empty now. Remove them here rather than leaving it to
    # cleanup_empty_dirs, so a run scoped to this repair finishes the job.
    for folder in sorted(folders):
        if not commit:
            if logger:
                logger.info("RESANITIZE RMDIR: %s", folder)
            continue
        leftovers = list(folder.iterdir())
        if leftovers:
            if logger:
                logger.warning(
                    "RESANITIZE: %s not empty after moves, leaving it: %s",
                    folder, [p.name for p in leftovers],
                )
            continue
        folder.rmdir()
        if logger:
            logger.info("RESANITIZE RMDIR: %s", folder)

    return len(moves)

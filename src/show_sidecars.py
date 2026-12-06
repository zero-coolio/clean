"""Files that belong to a SHOW rather than to any one episode.

Plex reads a handful of files from a show's own folder, not from a Season
folder: `theme.mp3` is its local theme music. Nothing in CleanMedia understood
that shape, so such a file was only ever episode-shaped or junk, and `.mp3`
being junk would have deleted a working Plex feature (CLEAN-29).

Pure naming logic: given a file's name and the folder it arrived in, say whether
it is a show sidecar and what show folder it belongs under. No filesystem, no
network, so the rule is testable on its own.

Steve, 2026-12-06: "keep theme.mp3 files and move to the clean renamed folder".
"""
from __future__ import annotations

import re

# Names Plex reads from the show folder itself. Deliberately a small, explicit
# set rather than a pattern: every entry here is an exception to a delete rule,
# so each one should be a decision someone made, not a side effect.
#
# theme.mp3 is local theme music, and the three image stems are Plex's show
# artwork. All five were being destroyed: .mp3 by JUNK_EXT and the images by
# IMAGE_EXT's blanket "DELETE IMAGE FILE". Steve asked to keep them on
# 2026-12-06. None was present on the volume at the time, so this is
# preventive: it changes what happens to the NEXT release that ships artwork.
#
# Still not included: logo, clearart, thumb, background, and the season-level
# forms such as "Season01.jpg". Plex reads those too, but they were not asked
# for, and each is an exception to a delete rule that someone should choose
# deliberately rather than inherit.
_SHOW_IMAGE_STEMS = ("poster", "banner", "fanart")
_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")

SHOW_SIDECAR_NAMES = frozenset(
    {"theme.mp3"}
    | {f"{stem}{suffix}" for stem in _SHOW_IMAGE_STEMS for suffix in _IMAGE_SUFFIXES}
)

# Metadata-agent id tags that live in a folder name: "[tmdb-46930]",
# "[imdb-tt2183641]", "{tvdb-1234}". They identify the show but are not part of
# its title, and a lookup has to see the title alone.
_RE_ID_TAG = re.compile(r"[\[\{][^\]\}]*[\]\}]")


def is_show_sidecar(filename: str) -> bool:
    """True when `filename` belongs to a show rather than to an episode."""
    return filename.strip().lower() in SHOW_SIDECAR_NAMES


def show_name_from_folder(folder_name: str) -> str:
    """The show title carried by a source folder name, stripped of id tags.

    "Ripper Street [tmdb-46930] [imdb-tt2183641]" -> "Ripper Street"

    Returns "" when nothing usable is left, which the caller must treat as
    "cannot place this", never as a show called "".
    """
    cleaned = _RE_ID_TAG.sub(" ", folder_name)
    cleaned = re.sub(r"[._]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -")
    return cleaned

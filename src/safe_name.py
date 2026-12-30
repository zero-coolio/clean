"""Make a title safe to use as one filesystem path component.

One job: take a human title and return a string usable as a folder or file name
on every filesystem this library might be copied to, without changing what the
title says.

Extracted from tvmaze.py (CLEAN-30) because it was reachable from exactly one
call site: the canonical-name write inside `lookup_show`. So only TVMaze-resolved
TV shows were ever sanitized. Movie titles come from `imdb.resolve_movie`, which
returns IMDb's display title verbatim, and `clean_movie_title` only strips
release-name noise (dots, release tags, group suffixes), never reserved
characters. Nothing on the movie path touched them. Measured 2026-12-30:

    TV library     0 folders containing a colon
    Movie library  21 of 159

among them "Kingsman: The Secret Service (2014)" and "Tron: Legacy (2010)".

A colon is legal on APFS, so those folders work locally and the cost is
deferred: it is reserved on NTFS, exFAT and most SMB shares, so copying or
backing the library up to one of those mangles the name or fails outright.

WHAT THE FINDER SHOWS, and what the old comment here had backwards. The colon is
stored as a colon at the POSIX layer. The Finder is what swaps it, displaying a
POSIX ':' as '/' because ':' was the classic HFS path separator. So
"Kingsman: The Secret Service" on disk reads as "Kingsman/ The Secret Service"
in a Finder window, which is how this was first reported. The previous docstring
claimed "HFS+ stores colons as '/' internally" and that a colon "creates nested
directories". Neither is true: the storage is the other way round, nothing
nests, and the POSIX path stays one component throughout.

KNOWN LIMITATION, carried over deliberately rather than fixed here: a slash is
deleted, not replaced, so the real title "Face/Off" would become "FaceOff"
rather than "Face - Off". Changing that would alter TV naming too, which this
ticket is not about. A slash cannot reach us from a path read off disk; it can
only arrive from a database's display title.
"""
from __future__ import annotations

import re

# Colon -> " - ". The most common culprit from both databases, and the one that
# the Finder renders as a slash.
_RE_COLON = re.compile(r"\s*:\s*")

# Path separator. Cannot appear in a component read from the filesystem, but a
# database display title can carry one. See KNOWN LIMITATION above.
_RE_SLASH = re.compile(r"/")

# Broadly reserved elsewhere: Windows forbids all of these outright.
_RE_RESERVED = re.compile(r'[\\?*|"<>]')

_RE_DOUBLE_SPACE = re.compile(r"  +")


def safe_path_component(name: str) -> str:
    """Return `name` with characters that are unsafe in a path component removed.

    Rewrites a colon to " - ", drops the path separator and the characters
    Windows reserves, then collapses the double spaces those removals leave
    behind.

    Args:
        name: A show or movie title, as a database or a parser produced it.

    Returns:
        The title, safe to use as a single folder or file name. Not guaranteed
        non-empty: a title made only of reserved characters collapses to "".
    """
    name = _RE_COLON.sub(" - ", name)
    name = _RE_SLASH.sub("", name)
    name = _RE_RESERVED.sub("", name)
    return _RE_DOUBLE_SPACE.sub(" ", name).strip()
